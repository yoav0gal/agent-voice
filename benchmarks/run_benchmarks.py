"""Reproducible Agent Voice engine benchmark suite.

Coordinates all real model runs under fcntl.flock(LOCK_EX) on a shared timing
lock file and isolates every run in fresh child processes and temporary homes.

Important metric distinction:
- ``engine_first_bytes_ms`` measures when the speech engine yields its first
  PCM-ready chunk (after synthesis and tempo post-processing). It is NOT
  audible playback time (which also includes HTTP/IPC delivery, audio device
  startup, and client buffering).
"""

from __future__ import annotations

import argparse
import fcntl
import gc
import json
import os
import platform
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmarks.alternatives import (  # noqa: E402
    ALTERNATIVES,
    alternative_disk_bytes,
    ensure_alternative_cached,
    load_alternative_runner,
)
from benchmarks.corpus import (  # noqa: E402
    DEFAULT_LANGUAGE,
    DEFAULT_SPEEDS,
    DEFAULT_VOICE,
    SAMPLES,
)

DEFAULT_BENCHMARK_DIR = REPO_ROOT / "dist" / "benchmarks"
DEFAULT_LOCK_FILE = DEFAULT_BENCHMARK_DIR / "timing.lock"
DEFAULT_MODEL_CACHE = DEFAULT_BENCHMARK_DIR / "cache"


def _rss_mb() -> float:
    out = subprocess.check_output(
        ["ps", "-o", "rss=", "-p", str(os.getpid())], text=True
    ).strip()
    return round(int(out) / 1024.0, 1)


def _max_rss_mb() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return round(usage / (1024.0 * 1024.0), 1)
    return round(usage / 1024.0, 1)


def _cpu_times() -> tuple[float, float]:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime, usage.ru_stime


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def _environment_info(model_cache: Path) -> dict[str, Any]:
    import onnxruntime as ort

    cpu_brand = platform.processor()
    perf_cores = None
    eff_cores = None
    mem_gb = None
    low_power_mode = None
    if sys.platform == "darwin":
        for key in ("machdep.cpu.brand_string",):
            try:
                cpu_brand = subprocess.check_output(
                    ["sysctl", "-n", key], text=True
                ).strip()
            except Exception:
                pass
        for attr, key in (
            ("perf", "hw.perflevel0.physicalcpu"),
            ("eff", "hw.perflevel1.physicalcpu"),
            ("mem", "hw.memsize"),
        ):
            try:
                val = int(
                    subprocess.check_output(["sysctl", "-n", key], text=True).strip()
                )
                if attr == "perf":
                    perf_cores = val
                elif attr == "eff":
                    eff_cores = val
                else:
                    mem_gb = round(val / (1024**3), 1)
            except Exception:
                pass
        try:
            pm = subprocess.check_output(["pmset", "-g"], text=True)
            for line in pm.splitlines():
                if "lowpowermode" in line:
                    low_power_mode = int(line.split()[-1])
                    break
        except Exception:
            pass

    git_head = subprocess.check_output(
        ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"], text=True
    ).strip()

    return {
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "cpu": cpu_brand,
        "logical_cpus": os.cpu_count(),
        "perf_cores": perf_cores,
        "eff_cores": eff_cores,
        "ram_gb": mem_gb,
        "low_power_mode": low_power_mode,
        "python": platform.python_version(),
        "onnxruntime": ort.__version__,
        "ort_providers": ort.get_available_providers(),
        "git_head": git_head,
        "venv_size_mb": round(_dir_size_bytes(REPO_ROOT / ".venv") / 1e6, 1),
        "model_cache_dir": str(model_cache),
    }


def _seed_kokoro_cache(model_cache: Path, variants: list[str]) -> None:
    """Verify or fetch only the selected assets in the benchmark cache."""
    model_cache.mkdir(parents=True, exist_ok=True)
    os.environ["AGENT_VOICE_MODEL_DIR"] = str(model_cache)
    from agent_voice.kokoro import KokoroAdapter
    from agent_voice.model import ModelSelection

    for variant in variants:
        KokoroAdapter(ModelSelection("kokoro", variant)).setup()


def _extract_git_ref(ref: str, destination: Path) -> Path:
    archive_cmd = ["git", "-C", str(REPO_ROOT), "archive", ref, "src"]
    tar_cmd = ["tar", "-x", "-C", str(destination)]
    p1 = subprocess.Popen(archive_cmd, stdout=subprocess.PIPE)
    assert p1.stdout is not None
    p2 = subprocess.Popen(tar_cmd, stdin=p1.stdout)
    p1.stdout.close()
    rc2 = p2.wait()
    rc1 = p1.wait()
    if rc1 != 0 or rc2 != 0:
        raise RuntimeError(f"Failed to extract git ref '{ref}' (rc={rc1},{rc2})")
    return destination / "src"


def _worker_kokoro(args: argparse.Namespace) -> dict[str, Any]:
    """Run one isolated Kokoro benchmark inside a fresh child process."""
    sample_names = [s for s in args.samples.split(",") if s]
    speeds = [float(s) for s in args.speeds.split(",") if s]
    sample_map = {s.name: s for s in SAMPLES}
    selected_samples = [sample_map[name] for name in sample_names]

    rss_initial = _rss_mb()
    t0 = time.perf_counter()
    from agent_voice.kokoro import KokoroAdapter
    from agent_voice.model import ModelSelection, NamedVoice, SynthesisRequest

    import_ms = (time.perf_counter() - t0) * 1000.0
    rss_after_import = _rss_mb()

    model = KokoroAdapter(ModelSelection("kokoro", args.variant))

    # Measure cold validate() before ORT session loads, if supported.
    validate_fn = getattr(model, "validate", None)
    cold_validate_ms: float | None = None
    if validate_fn is not None:
        t0 = time.perf_counter()
        validate_fn(
            SynthesisRequest(
                selected_samples[0].text,
                voice=NamedVoice(DEFAULT_VOICE),
                speed=1.0,
                language=DEFAULT_LANGUAGE,
            )
        )
        cold_validate_ms = (time.perf_counter() - t0) * 1000.0

    t0 = time.perf_counter()
    receipt = model.setup()
    setup_ms = (time.perf_counter() - t0) * 1000.0
    asset_bytes = sum(
        art.path.stat().st_size for art in receipt.artifacts if art.path.is_file()
    )

    t0 = time.perf_counter()
    runtime = model._get_runtime()
    load_ms = (time.perf_counter() - t0) * 1000.0
    rss_after_load = _rss_mb()

    warm_validate_ms: float | None = None
    if validate_fn is not None:
        t0 = time.perf_counter()
        validate_fn(
            SynthesisRequest(
                selected_samples[0].text,
                voice=NamedVoice(DEFAULT_VOICE),
                speed=1.0,
                language=DEFAULT_LANGUAGE,
            )
        )
        warm_validate_ms = (time.perf_counter() - t0) * 1000.0

    so = runtime.sess.get_session_options()
    session_info = {
        "intra_op_num_threads": so.intra_op_num_threads,
        "inter_op_num_threads": so.inter_op_num_threads,
        "enable_cpu_mem_arena": so.enable_cpu_mem_arena,
        "providers": runtime.sess.get_providers(),
    }

    runs: list[dict[str, Any]] = []
    for sample in selected_samples:
        for speed in speeds:
            for phase in ("cold", "warm"):
                # Only run cold once on the very first (sample, speed) pair unless requested.
                if phase == "cold" and not (
                    sample is selected_samples[0] and speed == speeds[0]
                ):
                    continue
                req = SynthesisRequest(
                    text=sample.text,
                    voice=NamedVoice(DEFAULT_VOICE),
                    speed=speed,
                    language=DEFAULT_LANGUAGE,
                )
                u0, s0 = _cpu_times()
                t_start = time.perf_counter()
                first_bytes_ms: float | None = None
                chunk_durations: list[float] = []
                chunk_times_ms: list[float] = []
                prev_t = t_start
                total_samples = 0
                sample_rate = 24_000
                for speech in model.synthesize_stream(req):
                    now = time.perf_counter()
                    if first_bytes_ms is None:
                        first_bytes_ms = (now - t_start) * 1000.0
                    chunk_times_ms.append(round((now - prev_t) * 1000.0, 1))
                    prev_t = now
                    sample_rate = speech.sample_rate
                    total_samples += len(speech.samples)
                    chunk_durations.append(round(speech.duration_seconds, 3))
                total_ms = (time.perf_counter() - t_start) * 1000.0
                u1, s1 = _cpu_times()
                cpu_s = (u1 - u0) + (s1 - s0)
                audio_dur_s = total_samples / sample_rate if sample_rate else 0.0
                rtf = (total_ms / 1000.0) / audio_dur_s if audio_dur_s > 0 else 0.0

                runs.append(
                    {
                        "sample": sample.name,
                        "chars": len(sample.text),
                        "speed": speed,
                        "phase": phase,
                        "chunks": len(chunk_durations),
                        "engine_first_bytes_ms": round(first_bytes_ms or 0.0, 1),
                        "engine_completion_ms": round(total_ms, 1),
                        "audio_duration_s": round(audio_dur_s, 3),
                        "rtf_vs_output": round(rtf, 3),
                        "cpu_seconds": round(cpu_s, 3),
                        "cpu_utilization_cores": round(
                            cpu_s / max(total_ms / 1000.0, 1e-6), 2
                        ),
                        "chunk_times_ms": chunk_times_ms,
                        "chunk_durations_s": chunk_durations,
                    }
                )

    gc.collect()
    rss_idle_after = _rss_mb()
    peak_rss = _max_rss_mb()

    return {
        "engine": "kokoro",
        "code_label": args.label,
        "variant": args.variant,
        "license_evidence": "Apache-2.0 (Kokoro-82M weights) + MIT (kokoro-onnx)",
        "asset_size_mb": round(asset_bytes / 1e6, 2),
        "import_ms": round(import_ms, 1),
        "cold_validate_ms": round(cold_validate_ms, 2)
        if cold_validate_ms is not None
        else None,
        "warm_validate_ms": round(warm_validate_ms, 3)
        if warm_validate_ms is not None
        else None,
        "setup_ms": round(setup_ms, 1),
        "load_ms": round(load_ms, 1),
        "rss_initial_mb": rss_initial,
        "rss_after_import_mb": rss_after_import,
        "rss_after_load_mb": rss_after_load,
        "rss_idle_after_mb": rss_idle_after,
        "peak_rss_mb": peak_rss,
        "session": session_info,
        "runs": runs,
    }


def _worker_alternative(args: argparse.Namespace) -> dict[str, Any]:
    """Run one isolated alternative ONNX engine inside a fresh child process."""
    sample_names = [s for s in args.samples.split(",") if s]
    speeds = [float(s) for s in args.speeds.split(",") if s]
    sample_map = {s.name: s for s in SAMPLES}
    selected_samples = [sample_map[name] for name in sample_names]

    rss_initial = _rss_mb()
    t0 = time.perf_counter()
    from agent_voice.audio import change_tempo

    import_ms = (time.perf_counter() - t0) * 1000.0
    rss_after_import = _rss_mb()

    cache_dir = Path(args.model_cache)
    t0 = time.perf_counter()
    spec, synth_natural = load_alternative_runner(args.alt_id, cache_dir)
    load_ms = (time.perf_counter() - t0) * 1000.0
    rss_after_load = _rss_mb()
    asset_bytes = alternative_disk_bytes(spec, cache_dir)

    runs: list[dict[str, Any]] = []
    for sample in selected_samples:
        for speed in speeds:
            for phase in ("cold", "warm"):
                if phase == "cold" and not (
                    sample is selected_samples[0] and speed == speeds[0]
                ):
                    continue
                u0, s0 = _cpu_times()
                t_start = time.perf_counter()
                samples, sr = synth_natural(sample.text)
                samples = change_tempo(samples, sr, speed)
                total_ms = (time.perf_counter() - t_start) * 1000.0
                u1, s1 = _cpu_times()
                cpu_s = (u1 - u0) + (s1 - s0)
                audio_dur_s = len(samples) / sr if sr else 0.0
                rtf = (total_ms / 1000.0) / audio_dur_s if audio_dur_s > 0 else 0.0
                runs.append(
                    {
                        "sample": sample.name,
                        "chars": len(sample.text),
                        "speed": speed,
                        "phase": phase,
                        "chunks": 1,
                        "engine_first_bytes_ms": round(total_ms, 1),
                        "engine_completion_ms": round(total_ms, 1),
                        "audio_duration_s": round(audio_dur_s, 3),
                        "rtf_vs_output": round(rtf, 3),
                        "cpu_seconds": round(cpu_s, 3),
                        "cpu_utilization_cores": round(
                            cpu_s / max(total_ms / 1000.0, 1e-6), 2
                        ),
                    }
                )

    gc.collect()
    return {
        "engine": spec.model_id,
        "code_label": spec.display_name,
        "variant": f"{spec.sample_rate}Hz",
        "license_evidence": spec.license_evidence,
        "notes": spec.notes,
        "asset_size_mb": round(asset_bytes / 1e6, 2),
        "import_ms": round(import_ms, 1),
        "load_ms": round(load_ms, 1),
        "rss_initial_mb": rss_initial,
        "rss_after_import_mb": rss_after_import,
        "rss_after_load_mb": rss_after_load,
        "rss_idle_after_mb": _rss_mb(),
        "peak_rss_mb": _max_rss_mb(),
        "runs": runs,
    }


def _invoke_worker(
    worker_args: list[str],
    *,
    pythonpath: Path | None,
    model_cache: Path,
    extra_env: dict[str, str] | None = None,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="av-bench-home-") as tmp_home:
        env = os.environ.copy()
        env["AGENT_VOICE_HOME"] = tmp_home
        env["AGENT_VOICE_MODEL_DIR"] = str(model_cache)
        if pythonpath is not None:
            env["PYTHONPATH"] = f"{pythonpath}{os.pathsep}{REPO_ROOT}"
        else:
            env["PYTHONPATH"] = f"{REPO_ROOT / 'src'}{os.pathsep}{REPO_ROOT}"
        if extra_env:
            env.update(extra_env)

        cmd = [sys.executable, str(Path(__file__).resolve()), *worker_args]
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(
                f"Benchmark worker failed ({proc.returncode}):\n"
                f"CMD: {' '.join(cmd)}\nSTDERR:\n{proc.stderr}\nSTDOUT:\n{proc.stdout}"
            )
        for line in reversed(proc.stdout.splitlines()):
            if line.startswith("BENCH_JSON:"):
                return json.loads(line[len("BENCH_JSON:") :])
        raise RuntimeError(f"Worker produced no BENCH_JSON payload:\n{proc.stdout}")


def _print_summary(report: dict[str, Any]) -> None:
    env = report["environment"]
    print(
        f"\nEnvironment: {env['cpu']} ({env['logical_cpus']} logical, "
        f"{env['perf_cores']}P/{env['eff_cores']}E), {env['ram_gb']} GB RAM, "
        f"lowpowermode={env['low_power_mode']}, ORT {env['onnxruntime']}, "
        f".venv={env['venv_size_mb']} MB"
    )
    print(
        "\nNOTE: Engine First-Bytes != Audible Playback "
        "(excludes HTTP/IPC, file write/encoding, device startup, and client buffering).\n"
    )
    print(
        "| Engine / Code | Variant | Size (MB) | Load (ms) | Validate (ms) | "
        "Idle RSS (MB) | Peak RSS (MB) | Sample | Speed | Phase | "
        "First-Bytes (ms) | Completion (ms) | Audio (s) | RTF | CPU (s) |"
    )
    print("|---|---|---:|---:|---:|---:|---:|---|---:|---|---:|---:|---:|---:|---:|")
    for entry in report["results"]:
        val_str = (
            f"{entry.get('cold_validate_ms')}/{entry.get('warm_validate_ms')}"
            if entry.get("cold_validate_ms") is not None
            else "n/a"
        )
        for run in entry["runs"]:
            print(
                f"| {entry['code_label']} | {entry['variant']} | {entry['asset_size_mb']:.1f} | "
                f"{entry['load_ms']:.0f} | {val_str} | {entry['rss_idle_after_mb']:.0f} | "
                f"{entry['peak_rss_mb']:.0f} | {run['sample']} | {run['speed']:g}x | "
                f"{run['phase']} | {run['engine_first_bytes_ms']:.0f} | "
                f"{run['engine_completion_ms']:.0f} | {run['audio_duration_s']:.2f} | "
                f"{run['rtf_vs_output']:.3f} | {run['cpu_seconds']:.2f} |"
            )


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Run reproducible Agent Voice benchmarks."
    )
    parser.add_argument(
        "--worker", choices=("kokoro", "alternative"), help=argparse.SUPPRESS
    )
    parser.add_argument("--label", default="HEAD", help=argparse.SUPPRESS)
    parser.add_argument("--variant", default="int8", help=argparse.SUPPRESS)
    parser.add_argument("--alt-id", default="", help=argparse.SUPPRESS)
    parser.add_argument(
        "--lock-file",
        type=Path,
        default=DEFAULT_LOCK_FILE,
        help="Path for fcntl.flock(LOCK_EX) coordination across heavy timing runs.",
    )
    parser.add_argument(
        "--model-cache",
        type=Path,
        default=DEFAULT_MODEL_CACHE,
        help="Isolated directory for cached benchmark model weights.",
    )
    parser.add_argument(
        "--compare-ref",
        default="dfadf89",
        help="Git ref for baseline comparison (pass empty string to skip).",
    )
    parser.add_argument(
        "--variants",
        default="int8,fp16,full",
        help="Comma-separated Kokoro variants to measure on HEAD.",
    )
    parser.add_argument(
        "--samples",
        default="short,short_lead,long",
        help="Comma-separated corpus sample names.",
    )
    parser.add_argument(
        "--speeds",
        default=",".join(str(s) for s in DEFAULT_SPEEDS),
        help="Comma-separated playback speeds.",
    )
    parser.add_argument(
        "--include-alternatives",
        action="store_true",
        help="Also benchmark small alternative ONNX engines.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path to write full JSON results.",
    )
    args = parser.parse_args(argv)

    if args.worker == "kokoro":
        payload = _worker_kokoro(args)
        print("BENCH_JSON:" + json.dumps(payload), flush=True)
        return
    if args.worker == "alternative":
        payload = _worker_alternative(args)
        print("BENCH_JSON:" + json.dumps(payload), flush=True)
        return

    variants = [v.strip() for v in args.variants.split(",") if v.strip()]

    # Stage 1 (no timing lock): download/cache all model assets into isolated temp cache.
    _seed_kokoro_cache(args.model_cache, list(dict.fromkeys(["int8", *variants])))
    if args.include_alternatives:
        for spec in ALTERNATIVES:
            ensure_alternative_cached(spec, args.model_cache)

    env_info = _environment_info(args.model_cache)
    results: list[dict[str, Any]] = []

    # Stage 2 (strictly lock-coordinated): run bounded isolated timing workers.
    args.lock_file.parent.mkdir(parents=True, exist_ok=True)
    with args.lock_file.open("a+") as lock_fd:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
        try:
            if args.compare_ref:
                with tempfile.TemporaryDirectory(prefix="av-bench-ref-") as ref_tmp:
                    ref_src = _extract_git_ref(args.compare_ref, Path(ref_tmp))
                    results.append(
                        _invoke_worker(
                            [
                                "--worker",
                                "kokoro",
                                "--label",
                                f"baseline:{args.compare_ref}",
                                "--variant",
                                "int8",
                                "--samples",
                                args.samples,
                                "--speeds",
                                args.speeds,
                            ],
                            pythonpath=ref_src,
                            model_cache=args.model_cache,
                        )
                    )

            for variant in variants:
                results.append(
                    _invoke_worker(
                        [
                            "--worker",
                            "kokoro",
                            "--label",
                            f"HEAD:{env_info['git_head']}",
                            "--variant",
                            variant,
                            "--samples",
                            args.samples,
                            "--speeds",
                            args.speeds,
                        ],
                        pythonpath=None,
                        model_cache=args.model_cache,
                    )
                )

            if args.include_alternatives:
                for spec in ALTERNATIVES:
                    results.append(
                        _invoke_worker(
                            [
                                "--worker",
                                "alternative",
                                "--alt-id",
                                spec.model_id,
                                "--model-cache",
                                str(args.model_cache),
                                "--samples",
                                args.samples,
                                "--speeds",
                                args.speeds,
                            ],
                            pythonpath=None,
                            model_cache=args.model_cache,
                        )
                    )
        finally:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)

    report = {
        "environment": env_info,
        "notes": {
            "first_bytes_vs_audible": (
                "engine_first_bytes_ms measures when synthesize_stream yields the "
                "first PCM-ready Speech chunk (post-tempo). It does NOT equal "
                "audible playback latency."
            ),
            "tempo_pipeline": (
                "All Kokoro runs preserve natural 1.0x af_heart synthesis followed "
                "by pitch-preserving change_tempo scaling for 1.5x and 2.0x."
            ),
        },
        "results": results,
    }
    _print_summary(report)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"\nWrote benchmark report to {args.output}")


if __name__ == "__main__":
    main()
