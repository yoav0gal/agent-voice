from __future__ import annotations

from concurrent.futures import Future
import json
import os
from pathlib import Path
import struct
import sys
import threading
import time

import numpy as np
import pytest

from agent_voice import pilot, pilot_engines
from agent_voice.model import NamedVoice, SynthesisRequest


def request(text, voice="everly", speed=1.0):
    return SynthesisRequest(text, NamedVoice(voice), speed, "auto")


# A real child process speaking the worker protocol without any model.
CHILD = """
import json, os, sys, time
from agent_voice import pilot_engines as e
import numpy as np
def load(voice, root, **kwargs):
    print("native library noise")
    if voice == "juniper": raise RuntimeError("secret path")
    def generate(text, voice):
        if text == "die": os._exit(3)
        if text == "hang": time.sleep(60)
        if text == "bad": raise ValueError("private words")
        yield np.full(3, len(text), np.float32)
        yield np.array([os.getpid() % 1000], np.float32)
    return 24000, generate
e.load = load
e._serve(sys.argv[1], sys.argv[2])
"""


@pytest.fixture
def worker(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", str(Path(pilot.__file__).parents[1]))
    monkeypatch.setattr(
        pilot_engines,
        "_worker_command",
        lambda mode, *args: [sys.executable, "-c", CHILD, *map(str, args)],
    )
    made = []

    def make(engine="phonon", **kwargs):
        made.append(pilot_engines.EngineWorker(engine, Path("."), **kwargs))
        return made[-1]

    yield make
    for item in made:
        item.close()


def test_worker_reuses_one_process_and_ignores_native_prints(worker):
    w = worker()
    w.warm("everly").result(10)
    pid = w.process.pid
    rate, samples = w.generate("everly", "שלום").result(10)
    assert rate == 24000
    np.testing.assert_array_equal(samples[:3], [4, 4, 4])
    assert w.generate("hadley", "x").result(10)[1][3] == pid % 1000
    assert w.process.pid == pid


def test_worker_exits_when_idle_and_restarts(worker):
    w = worker(idle=0.1)
    w.generate("everly", "a").result(10)
    process = w.process
    process.wait(5)
    deadline = time.monotonic() + 5
    while w.process and time.monotonic() < deadline:
        time.sleep(0.01)
    assert w.process is None
    assert w.generate("everly", "ab").result(10)[1][0] == 2


def test_standby_holds_no_weights_and_returns_after_idle(worker):
    w = worker(idle=0.1, standby=True)
    w.prestart().result(10)
    first = w.process
    time.sleep(0.3)
    assert w.process is first and first.poll() is None and not w.rate
    assert w.generate("everly", "a").result(10)[1][3] == first.pid % 1000
    deadline = time.monotonic() + 5
    while w.process in (first, None) and time.monotonic() < deadline:
        time.sleep(0.01)
    second = w.process
    assert second.pid != first.pid and not w.rate
    second.kill()
    second.wait()
    assert w.generate("everly", "ab").result(10)[1][0] == 2


def test_worker_recovers_from_a_crash_and_from_outside_kills(worker):
    w = worker()
    with pytest.raises(RuntimeError, match="stopped"):
        w.generate("everly", "die").result(10)
    assert w.generate("everly", "abc").result(10)[1][0] == 3
    w.process.kill()
    w.process.wait()
    assert w.generate("everly", "abcd").result(10)[1][0] == 4


def test_worker_kills_a_hung_engine(worker, monkeypatch):
    w = worker()
    w.warm("everly").result(10)
    monkeypatch.setattr(pilot_engines, "JOB_SECONDS", 0.2)
    with pytest.raises(RuntimeError, match="stopped"):
        w.generate("everly", "hang").result(10)


def test_worker_errors_name_the_type_and_never_the_text(worker):
    w = worker()
    with pytest.raises(RuntimeError) as failed:
        w.generate("everly", "bad").result(10)
    assert "ValueError" in str(failed.value) and "private" not in str(failed.value)
    assert w.generate("everly", "ok").result(10)[1][0] == 2
    other = worker()
    with pytest.raises(RuntimeError) as failed:
        other.warm("juniper").result(10)
    assert "secret" not in str(failed.value) and other.process is None


def test_worker_exits_with_its_parent(worker):
    w = worker()
    w.warm("everly").result(10)
    w.process.stdin.close()  # What the kernel does when the gateway dies.
    assert w.process.wait(5) == 0


def test_allocator_policy_is_per_engine(worker, monkeypatch):
    monkeypatch.delenv("AGENT_VOICE_PILOT_RUNTIME", raising=False)
    monkeypatch.delenv("MallocLargeCache", raising=False)
    monkeypatch.setenv("AGENT_VOICE_REMOTE_TOKEN", "x" * 32)
    assert "AGENT_VOICE_REMOTE_TOKEN" not in worker("phonon")._environment()
    assert worker("piper")._environment()["MallocLargeCache"] == "0"
    assert "MallocLargeCache" not in worker("phonon")._environment()
    monkeypatch.setenv("AGENT_VOICE_PILOT_RUNTIME", "lean")
    assert worker("phonon")._environment()["MallocLargeCache"] == "0"
    assert "MallocLargeCache" not in os.environ


class FakeWorker:
    """Futures the test resolves by hand, to pin down ordering."""

    made: dict = {}

    def __init__(self, engine, root, *, standby=False):
        self.engine, self.jobs, self.warmed, self.stops = engine, [], [], 0
        self.standby = standby
        FakeWorker.made[engine] = self

    def warm(self, voice):
        self.warmed.append(voice)

    def generate(self, voice, text):
        future = Future()
        self.jobs.append((voice, text, future))
        return future

    def close(self):
        self.stop()

    def stop(self):
        self.stops += 1
        future = Future()
        future.set_result(None)
        return future


@pytest.fixture
def fake():
    FakeWorker.made = {}
    p = pilot.WorkerPilot(set(pilot.VOICES), worker=FakeWorker)
    yield p, FakeWorker.made
    p.close()


def seconds(n, value):
    return 24000, np.full(int(24000 * n), value, np.float32)


def test_first_phrase_is_delivered_before_the_second_engine_finishes(fake):
    p, made = fake
    stream = p.synthesize_stream(request("First שני Last"))
    got = []
    thread = threading.Thread(target=lambda: got.append(next(stream)))
    thread.start()
    while "piper" not in made or not made["piper"].jobs or len(made["phonon"].jobs) < 2:
        time.sleep(0.001)
    # Both engines have work at once, and the last phrase may finish early.
    made["phonon"].jobs[1][2].set_result(seconds(0.5, 0.3))
    made["phonon"].jobs[0][2].set_result(seconds(2, 0.1))
    thread.join(5)
    assert got[0].samples.size == 48000 and np.allclose(got[0].samples, 0.1)
    made["piper"].jobs[0][2].set_result(seconds(0.5, 0.2))
    rest = list(stream)
    assert len(rest) == 1
    np.testing.assert_allclose(rest[0].samples, [0.2] * 12000 + [0.3] * 12000)
    assert made["piper"].warmed == ["noa"]


def test_short_opening_waits_for_enough_audio(fake):
    p, made = fake
    stream = p.synthesize_stream(request("Hi שלום"))
    got = []
    thread = threading.Thread(target=lambda: got.append(next(stream)))
    thread.start()
    while "piper" not in made or not made["piper"].jobs:
        time.sleep(0.001)
    made["phonon"].jobs[0][2].set_result(seconds(0.4, 0.1))
    thread.join(0.1)
    assert not got
    made["piper"].jobs[0][2].set_result(seconds(1, 0.2))
    thread.join(5)
    assert got[0].samples.size == int(24000 * 1.4)


def test_abandoned_stream_cancels_unstarted_phrases(fake):
    p, made = fake
    stream = p.synthesize_stream(request("First שני Last"))
    threading.Timer(
        0.05, lambda: made["phonon"].jobs[0][2].set_result(seconds(2, 0.1))
    ).start()
    next(stream)
    stream.close()
    assert made["piper"].jobs[0][2].cancelled()
    assert made["phonon"].jobs[1][2].cancelled()


def test_engine_failure_reaches_the_caller(fake):
    p, made = fake
    stream = p.synthesize_stream(request("First שני"))
    threading.Timer(
        0.05,
        lambda: made["phonon"].jobs[0][2].set_exception(RuntimeError("Speech engine")),
    ).start()
    with pytest.raises(RuntimeError, match="Speech engine"):
        list(stream)
    assert made["piper"].jobs[0][2].cancelled()


def test_preload_starts_only_the_english_standby(fake, monkeypatch):
    p, made = fake
    started = []
    monkeypatch.setattr(
        FakeWorker, "prestart", lambda self: started.append(self), raising=False
    )
    p.preload()
    assert [(w.engine, w.standby) for w in started] == [("phonon", True)]
    assert not made["phonon"].warmed
    assert not p._worker("piper").standby


def test_only_one_english_engine_stays_loaded(fake):
    p, made = fake
    p._worker("piper")
    p._worker("phonon")
    p._worker("kokoro")
    assert (made["phonon"].stops, made["piper"].stops) == (1, 0)


def test_interleaved_english_engines_do_not_both_stay_loaded(fake):
    p, made = fake
    long = p.synthesize_stream(request("Words here. " * 25))
    answers = []

    def answer():
        while len(answers) < 3:
            for w in list(made.values()):
                for _, _, future in list(w.jobs):
                    if not future.done():
                        future.set_result(seconds(2, 0.1))
                        answers.append(w.engine)
            time.sleep(0.001)

    thread = threading.Thread(target=answer)
    thread.start()
    next(long)
    list(p.synthesize_stream(request("Hello", "af_heart")))
    assert made["phonon"].stops and not made["kokoro"].stops
    next(long)
    thread.join(5)
    assert made["kokoro"].stops
    long.close()


def test_missing_language_starts_nothing(fake):
    p, made = fake
    p.available = {"phonon"}
    with pytest.raises(ValueError):
        list(p.synthesize_stream(request("Hi שלום")))
    assert not made


def test_truncated_frames_are_rejected():
    import io

    with pytest.raises(EOFError):
        pilot_engines._receive(io.BytesIO(b"A"))
    with pytest.raises(EOFError):
        pilot_engines._receive(io.BytesIO(struct.pack("<cI", b"A", 8) + b"1234"))


def test_compiled_graphs_are_exact_sealed_and_rebuilt(tmp_path, monkeypatch):
    ort = pytest.importorskip("onnxruntime")
    root = os.environ.get("AGENT_VOICE_PILOT_TEST_MODELS")
    if not root:
        pytest.skip("Set AGENT_VOICE_PILOT_TEST_MODELS to verified pilot models")
    root = Path(root)
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    relative = pilot_engines.HEBREW_GRAPHS[0]
    config = json.loads((root / f"{relative}.json").read_text(encoding="utf-8"))
    tokens = np.arange(1, 60, dtype=np.int64)[None] % 40 + 1
    feed = {
        "input": tokens,
        "input_lengths": np.array([tokens.size], np.int64),
        "sid": np.array([config["speaker_id_map"]["noa"]], np.int64),
        "scales": np.array([0, 1, 0], np.float32),  # No sampling noise.
    }
    stock = ort.InferenceSession(
        str(root / relative), providers=["CPUExecutionProvider"]
    ).run(None, feed)[0]
    pilot_engines.compile_graphs(root)
    fast = pilot_engines._session(root, relative, 6, use_cache=True)
    np.testing.assert_array_equal(stock, fast.run(None, feed)[0])
    del fast
    compiled = pilot_engines.compiled_path(relative)
    size, stamp = compiled.stat().st_size, compiled.stat().st_mtime_ns
    pilot_engines.compile_graphs(root)
    assert compiled.stat().st_mtime_ns == stamp
    compiled.write_bytes(b"damaged")
    # A damaged graph falls back to the source, and startup repairs it.
    again = pilot_engines._session(root, relative, 6, use_cache=True)
    np.testing.assert_array_equal(stock, again.run(None, feed)[0])
    pilot_engines.compile_graphs(root)
    assert compiled.stat().st_size == size


def test_close_exits_worker_and_rejects_new_requests(worker):
    w = worker(standby=True)
    w.prestart().result(10)
    proc = w.process
    w.close()
    assert proc.poll() is not None and not w._thread.is_alive()
    with pytest.raises(RuntimeError, match="closed"):
        w.warm("everly")


def test_parallel_and_cache_are_separate_opt_ins(monkeypatch, tmp_path):
    monkeypatch.setattr(pilot, "model_dir", lambda: tmp_path)
    monkeypatch.setattr(pilot, "installed", lambda **kw: {"phonon", "piper"})
    calls = []
    monkeypatch.setattr(pilot, "prepare", lambda root: calls.append(root) or False)
    monkeypatch.delenv("AGENT_VOICE_PILOT_RUNTIME", raising=False)
    monkeypatch.delenv("AGENT_VOICE_PILOT_COMPILE", raising=False)
    assert type(pilot.gateway_model()) is pilot.Pilot
    monkeypatch.setenv("AGENT_VOICE_PILOT_RUNTIME", "parallel")
    model = pilot.gateway_model()
    assert isinstance(model, pilot.WorkerPilot) and not calls
    model.close()
    monkeypatch.setenv("AGENT_VOICE_PILOT_COMPILE", "1")
    model = pilot.gateway_model()
    try:
        assert calls == [tmp_path]
        assert model._worker("piper")._environment()["AGENT_VOICE_PILOT_COMPILE"] == "0"
    finally:
        model.close()
    monkeypatch.setenv("AGENT_VOICE_PILOT_RUNTIME", "paralell")
    with pytest.raises(ValueError):
        pilot.gateway_model()


def test_invalid_seal_ignored(tmp_path):
    graph = tmp_path / "model.ort"
    seal = graph.with_suffix(".sha256")
    graph.write_bytes(b"data")
    seal.write_bytes(b"\xff")
    assert not pilot_engines._sealed(graph)
    seal.write_text(pilot_engines._digest(graph))
    assert pilot_engines._sealed(graph)
    graph.write_bytes(b"changed")
    assert not pilot_engines._sealed(graph)
