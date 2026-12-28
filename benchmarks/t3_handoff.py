"""Synthetic micro-benchmark for T3 inline handoff memory, disk, and latency.

Runs completely offline with deterministic synthetic MP3 payloads and isolated
temporary AGENT_VOICE_HOME directories. Compares the current checkout against
a trusted git baseline ref (default: HEAD) without inference, network, or live pilot
access.
"""

from __future__ import annotations

import argparse
import gc
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import tracemalloc
import types

ORIGIN = "https://mini.example"
KEY = "a" * 48


def synthetic_mp3(size: int) -> bytes:
    header = b"ID3\x03\x00\x00\x00\x00\x00\x00"
    pattern = bytes((i * 73 + 19) % 256 for i in range(4096))
    return (header + pattern * ((size // len(pattern)) + 1))[:size]


def load_ref_modules(ref: str, repo_root: Path):
    """Load `remote.py` and `t3.py` from a git ref into an isolated package."""
    from agent_voice import config, paths

    pkg_name = f"_agent_voice_ref_{ref.replace('/', '_')}"
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = [str(repo_root / "src" / "agent_voice")]
    sys.modules[pkg_name] = pkg
    sys.modules[f"{pkg_name}.config"] = config
    sys.modules[f"{pkg_name}.paths"] = paths

    loaded = {}
    for mod_name in ("remote", "t3"):
        source = subprocess.check_output(
            ["git", "show", f"{ref}:src/agent_voice/{mod_name}.py"],
            cwd=repo_root,
            text=True,
        )
        full_name = f"{pkg_name}.{mod_name}"
        spec = importlib.util.spec_from_loader(full_name, loader=None)
        module = importlib.util.module_from_spec(spec)
        module.__package__ = pkg_name
        sys.modules[full_name] = module
        exec(
            compile(source, f"{ref}:src/agent_voice/{mod_name}.py", "exec"),
            module.__dict__,
        )
        setattr(pkg, mod_name, module)
        loaded[mod_name] = module
    return loaded["remote"], loaded["t3"]


def _fake_https_factory(payload: bytes):
    view = memoryview(payload)

    class FakeHTTPS:
        def __init__(self, host, port, timeout):
            self.offset = 0

        def request(self, method, path):
            pass

        def getresponse(self):
            return self

        status = 200

        def getheader(self, name, default=None):
            return {
                "Content-Type": "audio/mpeg",
                "Content-Length": str(len(payload)),
            }.get(name, default)

        def read(self, limit=-1):
            if self.offset >= len(payload):
                return b""
            step = len(payload) - self.offset if limit is None or limit < 0 else limit
            # Always allocate fresh bytes like socket.recv / HTTPResponse.read.
            chunk = bytes(view[self.offset : self.offset + step])
            self.offset += len(chunk)
            return chunk

        def close(self):
            pass

    return FakeHTTPS


def measure_handoff(
    remote_mod,
    t3_mod,
    mp3: bytes,
    *,
    native_audio: bool | None,
    runs: int = 7,
) -> dict:
    orig_https = remote_mod.http.client.HTTPSConnection
    remote_mod.http.client.HTTPSConnection = _fake_https_factory(mp3)
    times_ms: list[float] = []
    peaks_b: list[int] = []
    mat_cold_ms: list[float] = []
    mat_cold_peaks: list[int] = []
    mat_warm_ms: list[float] = []
    html_bytes = 0
    mp3_bytes = 0
    try:
        with tempfile.TemporaryDirectory() as td:
            for i in range(runs):
                os.environ["AGENT_VOICE_HOME"] = str(Path(td) / f"run-{i}")
                receipt = {
                    "id": KEY,
                    "delivery": remote_mod.delivery_urls(ORIGIN, KEY),
                }
                gc.collect()
                tracemalloc.start()
                t0 = time.perf_counter()
                if native_audio is None:
                    t3_mod.attach_receipt(receipt, "Short reply", inline=True)
                else:
                    t3_mod.attach_receipt(
                        receipt, "Short reply", inline=True, native_audio=native_audio
                    )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()

                html_path = Path(receipt["t3_html_path"])
                html_bytes = html_path.stat().st_size
                mp3_bytes = (
                    Path(receipt["t3_audio_path"]).stat().st_size
                    if "t3_audio_path" in receipt
                    else 0
                )
                times_ms.append(elapsed_ms)
                peaks_b.append(peak)

                if native_audio is False and hasattr(t3_mod, "materialize_t3_audio"):
                    gc.collect()
                    tracemalloc.start()
                    t0 = time.perf_counter()
                    out = t3_mod.materialize_t3_audio(html_path)
                    cold_ms = (time.perf_counter() - t0) * 1000.0
                    _, cold_peak = tracemalloc.get_traced_memory()
                    tracemalloc.stop()
                    assert out.read_bytes() == mp3
                    mat_cold_ms.append(cold_ms)
                    mat_cold_peaks.append(cold_peak)

                    t0 = time.perf_counter()
                    out2 = t3_mod.materialize_t3_audio(html_path)
                    warm_ms = (time.perf_counter() - t0) * 1000.0
                    assert out2 == out
                    mat_warm_ms.append(warm_ms)
    finally:
        remote_mod.http.client.HTTPSConnection = orig_https

    mid = runs // 2
    result = {
        "mp3_kib": len(mp3) // 1024,
        "wall_ms": round(sorted(times_ms)[mid], 2),
        "peak_heap_kib": round(sorted(peaks_b)[mid] / 1024.0, 1),
        "heap_ratio": round(sorted(peaks_b)[mid] / len(mp3), 2),
        "html_kib": round(html_bytes / 1024.0, 1),
        "mp3_kib_disk": round(mp3_bytes / 1024.0, 1),
        "disk_kib": round((html_bytes + mp3_bytes) / 1024.0, 1),
    }
    if mat_cold_ms:
        result["materialize_cold_ms"] = round(sorted(mat_cold_ms)[mid], 2)
        result["materialize_peak_kib"] = round(sorted(mat_cold_peaks)[mid] / 1024.0, 1)
        result["materialize_warm_ms"] = round(sorted(mat_warm_ms)[mid], 3)
    return result


def measure_inline_delivery(remote_mod, mp3: bytes, *, runs: int = 7) -> dict:
    orig_https = remote_mod.http.client.HTTPSConnection
    remote_mod.http.client.HTTPSConnection = _fake_https_factory(mp3)
    times_ms: list[float] = []
    peaks_b: list[int] = []
    try:
        for _ in range(runs):
            gc.collect()
            tracemalloc.start()
            t0 = time.perf_counter()
            links = remote_mod.inline_delivery(KEY)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            _, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            assert links["stream_url"].startswith("data:audio/mpeg;base64,")
            del links
            times_ms.append(elapsed_ms)
            peaks_b.append(peak)
    finally:
        remote_mod.http.client.HTTPSConnection = orig_https
    mid = runs // 2
    return {
        "mp3_kib": len(mp3) // 1024,
        "wall_ms": round(sorted(times_ms)[mid], 2),
        "peak_heap_kib": round(sorted(peaks_b)[mid] / 1024.0, 1),
    }


def measure_cache_growth(
    remote_mod, t3_mod, mp3: bytes, *, count: int = 64, native_audio: bool | None
) -> dict:
    orig_https = remote_mod.http.client.HTTPSConnection
    remote_mod.http.client.HTTPSConnection = _fake_https_factory(mp3)
    try:
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            os.environ["AGENT_VOICE_HOME"] = str(home)
            t0 = time.perf_counter()
            for i in range(count):
                receipt = {
                    "id": KEY,
                    "delivery": remote_mod.delivery_urls(ORIGIN, KEY),
                }
                if native_audio is None:
                    t3_mod.attach_receipt(receipt, f"Clip {i}", inline=True)
                else:
                    t3_mod.attach_receipt(
                        receipt, f"Clip {i}", inline=True, native_audio=native_audio
                    )
            wall_ms = (time.perf_counter() - t0) * 1000.0
            cache = home / "t3"
            html_files = list(cache.glob("embed-*.html"))
            mp3_files = list(cache.glob("embed-*.mp3"))
            total_bytes = sum(p.stat().st_size for p in cache.iterdir() if p.is_file())
            return {
                "clips": count,
                "mp3_kib": len(mp3) // 1024,
                "html_files": len(html_files),
                "mp3_files": len(mp3_files),
                "total_mib": round(total_bytes / (1024 * 1024), 2),
                "wall_ms": round(wall_ms, 1),
            }
    finally:
        remote_mod.http.client.HTTPSConnection = orig_https


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-ref", default="HEAD")
    parser.add_argument("--runs", type=int, default=7)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[1]
    os.environ["AGENT_VOICE_REMOTE_URL"] = ORIGIN
    os.environ.pop("AGENT_VOICE_REMOTE_TOKEN", None)

    from agent_voice import remote as cand_remote, t3 as cand_t3

    base_remote, base_t3 = load_ref_modules(args.baseline_ref, repo_root)
    sizes = [32, 128, 256, 512]
    fixtures = {kb: synthetic_mp3(kb * 1024) for kb in sizes}

    report = {
        "baseline_ref": args.baseline_ref,
        "single_handoff": {
            "baseline_dual": [
                measure_handoff(
                    base_remote,
                    base_t3,
                    fixtures[kb],
                    native_audio=None,
                    runs=args.runs,
                )
                for kb in sizes
            ],
            "candidate_dual": [
                measure_handoff(
                    cand_remote,
                    cand_t3,
                    fixtures[kb],
                    native_audio=True,
                    runs=args.runs,
                )
                for kb in sizes
            ],
            "candidate_html_only": [
                measure_handoff(
                    cand_remote,
                    cand_t3,
                    fixtures[kb],
                    native_audio=False,
                    runs=args.runs,
                )
                for kb in sizes
            ],
        },
        "inline_delivery_api": {
            "baseline": [
                measure_inline_delivery(base_remote, fixtures[kb], runs=args.runs)
                for kb in sizes
            ],
            "candidate": [
                measure_inline_delivery(cand_remote, fixtures[kb], runs=args.runs)
                for kb in sizes
            ],
        },
        "cache_growth_64_clips": {
            "baseline_dual": [
                measure_cache_growth(
                    base_remote, base_t3, fixtures[kb], native_audio=None
                )
                for kb in (128, 512)
            ],
            "candidate_dual": [
                measure_cache_growth(
                    cand_remote, cand_t3, fixtures[kb], native_audio=True
                )
                for kb in (128, 512)
            ],
            "candidate_html_only": [
                measure_cache_growth(
                    cand_remote, cand_t3, fixtures[kb], native_audio=False
                )
                for kb in (128, 512)
            ],
        },
    }

    if args.json:
        print(json.dumps(report, indent=2))
        return

    print(
        f"T3 Handoff Synthetic Benchmark (baseline {args.baseline_ref} vs candidate, median of {args.runs} runs)"
    )
    print("\n1. Single inline handoff (attach_receipt):")
    for mode in ("baseline_dual", "candidate_dual", "candidate_html_only"):
        print(f"  [{mode}]")
        for row in report["single_handoff"][mode]:
            extra = ""
            if "materialize_cold_ms" in row:
                extra = (
                    f" | lazy MP3 cold={row['materialize_cold_ms']:.2f} ms "
                    f"({row['materialize_peak_kib']:.1f} KiB peak), "
                    f"warm={row['materialize_warm_ms']:.3f} ms"
                )
            print(
                f"    {row['mp3_kib']:3d} KiB: wall={row['wall_ms']:5.2f} ms | "
                f"peak_heap={row['peak_heap_kib']:6.1f} KiB ({row['heap_ratio']:.2f}x) | "
                f"disk={row['disk_kib']:6.1f} KiB (html={row['html_kib']:.1f}, mp3={row['mp3_kib_disk']:.1f})"
                f"{extra}"
            )

    print("\n2. Standalone remote.inline_delivery(key):")
    for mode in ("baseline", "candidate"):
        print(f"  [{mode}]")
        for row in report["inline_delivery_api"][mode]:
            print(
                f"    {row['mp3_kib']:3d} KiB: wall={row['wall_ms']:5.2f} ms | "
                f"peak_heap={row['peak_heap_kib']:6.1f} KiB"
            )

    print("\n3. 64-clip cache growth:")
    for mode in ("baseline_dual", "candidate_dual", "candidate_html_only"):
        print(f"  [{mode}]")
        for row in report["cache_growth_64_clips"][mode]:
            print(
                f"    64 x {row['mp3_kib']:3d} KiB: {row['html_files']:2d} html + "
                f"{row['mp3_files']:2d} mp3 = {row['total_mib']:5.2f} MiB | "
                f"wall={row['wall_ms']:.1f} ms"
            )


if __name__ == "__main__":
    main()
