"""CPU backends shared by the private gateway and matched voice auditions."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import importlib
import json
import os
from pathlib import Path
import platform
import queue
import re
import struct
import subprocess
import sys
import threading
from concurrent.futures import Future

import numpy as np

from .paths import project_root
from .pilot_catalog import _PHONON, PHONON_NAMES as PHONON_NAMES, VOICES as VOICES

FOLDERS = {
    "phonon": ("phonon", "catalog"),
    "supertonic": ("super",),
    "piper": ("noa", "renikud"),
}
RUNTIMES = {
    "kokoro": ("kokoro_onnx",),
    "phonon": ("ptts",),
    "supertonic": ("supertonic",),
    "piper": ("onnxruntime", "renikud_onnx", "num2words"),
}


def runtime_ready(engine: str) -> bool:
    try:
        for package in RUNTIMES[engine]:
            importlib.import_module(package)
    except (ImportError, OSError, RuntimeError):
        return False
    return True


def phonon_voices(root: Path) -> set[str]:
    # Older pilots may only have two voices. A missing style should not
    # disable the existing voices or break their stored replay recipes.
    ready = set()
    for key, name in PHONON_NAMES.items():
        voice_id, digest = _PHONON[name]
        try:
            with (root / "catalog" / "voices" / f"{voice_id}.safetensors").open(
                "rb"
            ) as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == digest:
                    ready.add(key)
        except OSError:
            continue
    return ready


def verified(root: Path, engine: str) -> bool:
    if engine == "kokoro":
        from .kokoro import KokoroAdapter

        return KokoroAdapter().assets_ready()
    manifest = json.loads(
        Path(__file__).with_name("pilot_assets.json").read_text(encoding="utf-8")
    )
    for relative, digest in manifest.items():
        if relative.split("/")[0] in FOLDERS[engine]:
            try:
                with (root / relative).open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                        return False
            except OSError:
                return False
    return True


def fetch(root, engine=None):
    """Download only the requested public, revision-pinned pilot assets."""
    from huggingface_hub import snapshot_download

    assets = (
        (
            "phonon",
            "gradium/phonon-31m-en",
            "a924866d9e6e2ad91fc3c797d3ef28587f021026",
            [
                "model.q8.gguf",
                "config.json",
                "default-voice.safetensors",
                "tokenizer.model",
                "tokenizer.json",
                "tokenizer_config.json",
                "LICENSE",
            ],
        ),
        (
            "catalog",
            "gradium/phonon-voices",
            "6eb682034a8b7ddf8b0cc14664975b93f1bcb403",
            [
                "voices.jsonl",
                *(f"voices/{voice_id}.safetensors" for voice_id, _ in _PHONON.values()),
            ],
        ),
        (
            "super",
            "askurios8/supertonic-3-int8",
            "95618f5d61cef4923c3b802a332fd603723718f7",
            ["onnx/*", "voice_styles/F1.json", "LICENSE"],
        ),
        (
            "noa",
            "thewh1teagle/piper-he-noa",
            "23f8e06909e9a1e562a50f99df63e3785451379a",
            ["he_IL-noa-medium.onnx", "he_IL-noa-medium.onnx.json"],
        ),
        (
            "renikud",
            "renikud/renikud",
            "a59c632c8cbac0f8c63f298cad77ef3a3a2547c9",
            ["model.onnx"],
        ),
    )
    for folder, repo, revision, files in assets:
        if engine and folder not in FOLDERS[engine]:
            continue
        snapshot_download(
            repo,
            revision=revision,
            local_dir=root / folder,
            allow_patterns=files,
            token=False,
        )


HEBREW_GRAPHS = ("noa/he_IL-noa-medium.onnx", "renikud/model.onnx")


def _digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def compiled_path(relative: str) -> Path:
    """Name derived graphs by source, runtime and machine so stale ones are ignored."""
    import onnxruntime as ort

    manifest = json.loads(
        Path(__file__).with_name("pilot_assets.json").read_text(encoding="utf-8")
    )
    key = "\0".join(
        (manifest[relative], ort.__version__, platform.machine(), platform.release())
    )
    name = hashlib.sha256(key.encode()).hexdigest()[:24]
    return project_root() / "pilot-compiled" / f"{name}.ort"


def compile_graphs(root: Path) -> None:
    """Save ONNX Runtime's own optimized graphs, which load by memory mapping.

    These are the graphs the stock session would build in memory on every load, so
    the audio is the same. Run this in a short-lived process: it needs both copies.
    """
    import onnxruntime as ort

    if not verified(root, "piper"):
        raise ValueError("Verify Piper assets before compiling")
    for relative in HEBREW_GRAPHS:
        target = compiled_path(relative)
        seal = target.with_suffix(".sha256")
        if _sealed(target):
            continue
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        seal.unlink(missing_ok=True)
        temporary = target.with_name(f"{target.stem}.{os.getpid()}.tmp")
        try:
            opts = ort.SessionOptions()
            opts.log_severity_level = 3
            opts.optimized_model_filepath = str(temporary)
            opts.add_session_config_entry("session.save_model_format", "ORT")
            ort.InferenceSession(
                str(root / relative),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
            temporary.chmod(0o600)
            digest = _digest(temporary)
            temporary.replace(target)
            seal.write_text(digest)
        finally:
            temporary.unlink(missing_ok=True)
    current = {compiled_path(relative).stem for relative in HEBREW_GRAPHS}
    for old in (project_root() / "pilot-compiled").iterdir():
        if (
            re.fullmatch(r"[0-9a-f]{24}\.(ort|sha256)", old.name)
            and old.stem not in current
            and old.is_file()
            and not old.is_symlink()
        ):
            old.unlink(missing_ok=True)


def _sealed(target: Path) -> bool:
    seal = target.with_suffix(".sha256")
    try:
        return (
            not target.is_symlink()
            and not seal.is_symlink()
            and seal.read_text(encoding="utf-8") == _digest(target)
        )
    except (OSError, UnicodeError):
        return False


def _child_environment():
    env = os.environ.copy()
    env.pop("AGENT_VOICE_REMOTE_TOKEN", None)
    return env


def prepare(root: Path) -> bool:
    """Build missing compiled graphs in a child. Failure only costs the speedup."""
    try:
        return (
            subprocess.run(
                _worker_command("compile", root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=120,
                env=_child_environment(),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def _session(root: Path, relative: str, threads: int, *, use_cache=False):
    import onnxruntime as ort

    def options():
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        # Spinning threads burn CPU between operators without finishing sooner.
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        return opts

    compiled = compiled_path(relative)
    if use_cache and _sealed(compiled):
        opts = options()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
        for key in (
            "use_memory_mapped_ort_model",
            "use_ort_model_bytes_directly",
            "use_ort_model_bytes_for_initializers",
        ):
            opts.add_session_config_entry(f"session.{key}", "1")
        try:
            return ort.InferenceSession(
                str(compiled), sess_options=opts, providers=["CPUExecutionProvider"]
            )
        except Exception:
            pass  # The verified source graph below is always sufficient.
    return ort.InferenceSession(
        str(root / relative),
        sess_options=options(),
        providers=["CPUExecutionProvider"],
    )


@contextmanager
def _g2p_session(session):
    """G2P has no session argument, so hand it one while it is constructed."""
    import renikud_onnx

    class Runtime:
        InferenceSession = staticmethod(lambda path: session)

    original = renikud_onnx.ort
    renikud_onnx.ort = Runtime
    try:
        yield renikud_onnx.G2P
    finally:
        renikud_onnx.ort = original


def load(name, root, *, tuned=False, use_cache=False):
    if name == "af_heart":
        from agent_voice.kokoro import KokoroAdapter
        from agent_voice.model import NamedVoice, SynthesisRequest

        model = KokoroAdapter(local_only=True)
        model.preload()

        def generate(text, voice=None):
            for chunk in model.synthesize_stream(
                SynthesisRequest(text, NamedVoice("af_heart"), 1.0, "en-us")
            ):
                yield chunk.samples

        return 24000, generate
    if name in PHONON_NAMES:
        import ptts

        # Four threads use about a third more CPU to save under a tenth of the time.
        ptts.set_num_threads(2 if tuned else 4)
        model = ptts.TTS(
            str(root / "phonon"),
            lang="en",
            device="cpu",
            quant="q8",
            voice_catalog=str(root / "catalog"),
            voice=PHONON_NAMES[name],
        )

        def generate(text, voice=None):
            with model.stream(
                text, voice=PHONON_NAMES[voice] if voice else None
            ) as stream:
                yield from stream

        return model.sample_rate, generate
    if name == "F1":
        from supertonic import TTS

        model = TTS(
            model_dir=root / "super",
            auto_download=False,
            intra_op_num_threads=4,
            inter_op_num_threads=1,
        )
        style = model.get_voice_style(voice_name="F1")

        def generate(text, voice=None):
            samples, _ = model.synthesize(
                text, voice_style=style, lang="en", speed=1.0, total_steps=8
            )
            yield samples.ravel()

        return model.sample_rate, generate
    if name == "noa":
        import onnxruntime as ort

        run_options = None
        if tuned:
            # The ReNikud override is confined to a single-threaded engine child.
            with _g2p_session(
                _session(root, HEBREW_GRAPHS[1], 2, use_cache=use_cache)
            ) as G2P:
                g2p = G2P(root / HEBREW_GRAPHS[1])
            session = _session(root, HEBREW_GRAPHS[0], 6, use_cache=use_cache)
            run_options = ort.RunOptions()
            run_options.add_run_config_entry(
                "memory.enable_memory_arena_shrinkage", "cpu:0"
            )
        else:
            from renikud_onnx import G2P

            g2p = G2P(root / HEBREW_GRAPHS[1])
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 4
            session = ort.InferenceSession(
                str(root / HEBREW_GRAPHS[0]),
                sess_options=opts,
                providers=["CPUExecutionProvider"],
            )
        cfg = json.loads(
            (root / "noa/he_IL-noa-medium.onnx.json").read_text(encoding="utf-8")
        )
        ids = cfg["phoneme_id_map"]
        scales = [
            cfg["inference"][k] for k in ("noise_scale", "length_scale", "noise_w")
        ]

        def generate(text, voice=None):
            phones = g2p.phonemize(text)
            tokens = list(ids["^"])
            for phone in phones:
                tokens.extend(ids[phone])
                tokens.extend(ids["_"])
            tokens.extend(ids["$"])
            yield session.run(
                None,
                {
                    "input": np.array([tokens], np.int64),
                    "input_lengths": np.array([len(tokens)], np.int64),
                    "sid": np.array([cfg["speaker_id_map"]["noa"]], np.int64),
                    "scales": np.array(scales, np.float32),
                },
                run_options,
            )[0].ravel()

        return cfg["audio"]["sample_rate"], generate
    raise ValueError(name)


IDLE_SECONDS = 60.0
JOB_SECONDS = 120.0
_FRAME = struct.Struct("<cI")  # kind, payload bytes
_MAX_FRAME = 1 << 28


def _worker_command(*args) -> list[str]:
    # -P keeps the working directory off the import path.
    return [sys.executable, "-P", "-m", "agent_voice.pilot_engines", *map(str, args)]


def _send(stream, kind: bytes, payload: bytes | memoryview) -> None:
    stream.write(_FRAME.pack(kind, len(payload)))
    stream.write(payload)
    stream.flush()


def _receive(stream) -> tuple[bytes, bytes]:
    header = stream.read(_FRAME.size)
    if len(header) != _FRAME.size:
        raise EOFError
    kind, size = _FRAME.unpack(header)
    if size > _MAX_FRAME:
        raise EOFError
    payload = stream.read(size)
    if len(payload) != size:
        raise EOFError
    return kind, payload


def _serve(engine: str, root: Path) -> None:
    """Child side: load one voice, then answer until the parent closes stdin."""
    source = sys.stdin.buffer
    # Native libraries may print. Keep the audio pipe to ourselves.
    sink = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    runtime_ready(engine)  # Import first, so a standby only has weights to load.
    try:
        _, voice = _receive(source)
    except EOFError:
        return
    try:
        rate, generate = load(
            voice.decode(),
            root,
            tuned=True,
            use_cache=os.environ.get("AGENT_VOICE_PILOT_COMPILE") == "1",
        )
    except Exception as error:
        _send(sink, b"E", type(error).__name__.encode())
        return
    _send(sink, b"R", struct.pack("<I", rate))
    while True:
        try:
            _, payload = _receive(source)
        except EOFError:
            return
        request = json.loads(payload)
        try:
            samples = np.concatenate(
                [
                    np.asarray(block, dtype="<f4").ravel().copy()
                    for block in generate(request["text"], request["voice"])
                ]
            )
        except Exception as error:
            # Never send the message: it can quote the listener's text.
            _send(sink, b"E", type(error).__name__.encode())
        else:
            _send(sink, b"A", memoryview(samples).cast("B"))
            del samples
        del request, payload


class EngineWorker:
    """One engine in its own process, used by one thread, gone when idle.

    Dropping a model inside a process returns little memory to macOS. Exiting
    returns all of it, and lets each engine have the allocator policy it needs.
    With standby, a fresh process without weights waits to hide the startup time.
    """

    def __init__(
        self,
        engine: str,
        root: Path,
        *,
        idle: float | None = None,
        standby: bool = False,
        use_cache: bool = False,
    ):
        self.engine = engine
        self.root = root
        self.idle = IDLE_SECONDS if idle is None else idle
        self.process: subprocess.Popen | None = None
        self.standby = standby
        self.use_cache = use_cache
        self._lock = threading.Lock()
        self._closed = False
        self.rate = 0  # Zero until weights are loaded.
        self._jobs: queue.SimpleQueue = queue.SimpleQueue()
        self._thread = threading.Thread(
            target=self._loop, name=f"engine-{engine}", daemon=True
        )
        self._thread.start()

    def prestart(self) -> Future:
        """Start the process without loading weights."""
        return self._put(lambda: self.process or self._spawn())

    def warm(self, voice: str) -> Future:
        return self._put(lambda: self._ensure(voice))

    def generate(self, voice: str, text: str) -> Future:
        """Resolve to (sample rate, samples)."""
        return self._put(lambda: self._generate(voice, text))

    def stop(self) -> Future:
        """Release the process after queued work. The next job starts a new one."""
        return self._put(self._stop)

    def close(self):
        with self._lock:
            if not self._closed:
                self._closed = True
                self._jobs.put(None)
        self._thread.join()

    def _put(self, work) -> Future:
        future: Future = Future()
        with self._lock:
            if self._closed:
                raise RuntimeError("Speech worker closed")
            self._jobs.put((future, work))
        return future

    def _loop(self):
        while True:
            try:
                job = self._jobs.get(timeout=self.idle if self.rate else None)
                if job is None:
                    self._stop()
                    return
                future, work = job
                del job
            except queue.Empty:
                self._stop()
                if self.standby:
                    try:
                        self._spawn()
                    except OSError:
                        pass  # The next job tries again and reports it.
                continue
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(work())
                except BaseException as error:
                    future.set_exception(error)
            del future, work  # Do not pin the last recording while idle.

    def _environment(self) -> dict[str, str]:
        env = _child_environment()
        env["AGENT_VOICE_PILOT_COMPILE"] = "1" if self.use_cache else "0"
        # macOS keeps freed large blocks unless told otherwise at launch. Hebrew runs
        # as fast without them. Phonon slows by half, so that saving is opt-in.
        if self.engine == "piper" or env.get("AGENT_VOICE_PILOT_RUNTIME") == "lean":
            env["MallocLargeCache"] = "0"
        return env

    def _exchange(self, kind: bytes, message: bytes) -> tuple[bytes, bytes]:
        process = self.process
        assert process and process.stdin and process.stdout
        watchdog = threading.Timer(JOB_SECONDS, process.kill)
        watchdog.daemon = True
        watchdog.start()
        try:
            _send(process.stdin, kind, message)
            return _receive(process.stdout)
        except (OSError, EOFError):
            self._stop()
            raise RuntimeError("Speech engine stopped") from None
        finally:
            watchdog.cancel()

    def _spawn(self) -> None:
        self.process = subprocess.Popen(
            _worker_command("serve", self.engine, self.root),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=self._environment(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def _ensure(self, voice: str) -> None:
        if self.process and self.process.poll() is not None:
            self._stop()
        if self.rate:
            return
        if not self.process:
            self._spawn()
        kind, payload = self._exchange(b"L", voice.encode())
        if kind != b"R":
            self._stop()
            raise RuntimeError(f"Speech engine could not load ({payload.decode()})")
        self.rate = struct.unpack("<I", payload)[0]

    def _generate(self, voice: str, text: str):
        self._ensure(voice)
        kind, payload = self._exchange(
            b"T", json.dumps({"voice": voice, "text": text}).encode()
        )
        if kind != b"A":
            raise RuntimeError(f"Speech engine failed ({payload.decode()})")
        return self.rate, np.frombuffer(payload, dtype="<f4")

    def _stop(self) -> None:
        process, self.process, self.rate = self.process, None, 0
        if not process:
            return
        for stream in (process.stdin, process.stdout):
            try:
                stream.close()
            except OSError:
                pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


if __name__ == "__main__":
    if sys.argv[1] == "compile":
        compile_graphs(Path(sys.argv[2]))
    else:
        _serve(sys.argv[2], Path(sys.argv[3]))
