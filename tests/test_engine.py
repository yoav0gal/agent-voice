from __future__ import annotations

import sys
import types
import zipfile
from pathlib import Path

import numpy as np
import pytest

from agent_voice import kokoro as kokoro_module
from agent_voice.chunking import PhonemeChunk
from agent_voice.kokoro import (
    KOKORO_MAX_PHONEMES,
    KokoroAdapter,
    _append_pause,
    _cpu_intra_op_threads,
    _split_phonemes,
)
from agent_voice.model import (
    ModelSelection,
    NamedVoice,
    ReferenceVoice,
    SetupReceipt,
    SynthesisRequest,
    UnsupportedCapability,
)


class FakeKokoro:
    def __init__(self):
        self.speed = None
        self.text = None

    def get_voices(self):
        return ["af_heart"]

    def create(self, text, voice, speed, lang):
        self.text = text
        self.speed = speed
        return np.zeros(24_000, dtype=np.float32), 24_000

    def create_chunks(self, text, voice, speed, lang):
        self.text = text
        self.speed = speed
        yield np.zeros(240, dtype=np.float32), 24_000
        yield np.ones(480, dtype=np.float32), 24_000


def fake_model(monkeypatch):
    runtime = FakeKokoro()
    model = KokoroAdapter(
        ModelSelection("kokoro", "int8"),
        runtime_factory=lambda model_path, voices_path: runtime,
    )
    monkeypatch.setattr(model, "setup", lambda **kwargs: SetupReceipt(()))
    return model, runtime


@pytest.mark.parametrize("speed", [0.5, 0.75, 1.0, 1.5, 2.0, 4.0])
def test_speed_uses_natural_synthesis_then_post_processing(monkeypatch, speed):
    model, runtime = fake_model(monkeypatch)
    tempo_factors = []

    def change_tempo(samples, sample_rate, factor):
        tempo_factors.append(factor)
        return samples

    monkeypatch.setattr(kokoro_module, "change_tempo", change_tempo)

    speech = model.synthesize(
        SynthesisRequest(
            "Tempo-adjusted speech",
            voice=NamedVoice("af_heart"),
            speed=speed,
            language="en-us",
        )
    )

    assert runtime.speed == 1.0
    assert tempo_factors == [speed]
    assert speech.duration_seconds == 1.0


def test_streaming_preserves_model_chunks_and_post_processes_each(monkeypatch):
    model, runtime = fake_model(monkeypatch)
    tempo_factors = []

    def change_tempo(samples, _sample_rate, factor):
        tempo_factors.append(factor)
        return samples

    monkeypatch.setattr(kokoro_module, "change_tempo", change_tempo)

    chunks = list(model.synthesize_stream(SynthesisRequest("Stream me", speed=1.5)))

    assert [len(chunk.samples) for chunk in chunks] == [240, 480]
    assert runtime.speed == 1.0
    assert tempo_factors == [1.5, 1.5]


@pytest.mark.parametrize("speed", [0.49, 4.01])
def test_speed_outside_supported_range_is_rejected(monkeypatch, speed):
    model, _ = fake_model(monkeypatch)
    with pytest.raises(ValueError, match="between 0.5 and 4.0"):
        model.synthesize(SynthesisRequest("Invalid speed", speed=speed))


def test_kokoro_accepts_up_to_50_000_characters(monkeypatch):
    model, runtime = fake_model(monkeypatch)
    text = "a" * 50_000

    model.synthesize(SynthesisRequest(text))

    assert runtime.text == text
    with pytest.raises(ValueError, match="maximum 50,000 characters"):
        model.synthesize(SynthesisRequest(text + "a"))


def test_phoneme_splitter_preserves_long_spans_at_the_batch_boundary():
    phonemes = "a" * (KOKORO_MAX_PHONEMES - 1) + "." + "b" * (KOKORO_MAX_PHONEMES + 17)

    chunks = _split_phonemes(phonemes)

    assert "".join(chunks) == phonemes
    assert all(0 < len(chunk) <= KOKORO_MAX_PHONEMES for chunk in chunks)


def test_kokoro_rejects_reference_audio_through_the_model_interface(
    monkeypatch, tmp_path
):
    model, _ = fake_model(monkeypatch)

    with pytest.raises(UnsupportedCapability, match="named voices"):
        model.synthesize(
            SynthesisRequest(
                "Reference audio is not a Kokoro capability",
                voice=ReferenceVoice(Path(tmp_path / "voice.wav")),
            )
        )


def test_descriptor_separates_model_identity_from_variant():
    descriptor = KokoroAdapter(ModelSelection("kokoro", "fp16")).descriptor

    assert descriptor.selection.model_id == "kokoro"
    assert descriptor.selection.variant == "fp16"
    assert descriptor.display_name == "Kokoro-82M"
    assert descriptor.runtime == "kokoro-onnx"


def test_voice_catalog_groups_voices_under_supported_language_tags(monkeypatch):
    model, _ = fake_model(monkeypatch)

    catalog = model.voice_catalog()

    assert catalog.languages[0].tag == "en-us"
    assert catalog.languages[0].voices == (NamedVoice("af_heart"),)
    assert [language.tag for language in catalog.languages] == [
        "en-us",
        "en-gb",
        "ja",
        "cmn",
        "es",
        "fr-fr",
        "hi",
        "it",
        "pt-br",
    ]


def test_validate_rejects_invalid_requests_and_does_not_wait_on_inference_lock(
    monkeypatch, tmp_path
):
    model, _ = fake_model(monkeypatch)
    # Warm voice cache and hold the inference lock as if synthesis is active.
    model.validate(SynthesisRequest("Warm up", voice=NamedVoice("af_heart")))

    with model._inference_lock:
        model.validate(
            SynthesisRequest(
                "Valid while inference runs",
                voice=NamedVoice("af_heart"),
                speed=1.5,
                language="en-us",
            )
        )
        with pytest.raises(ValueError, match="empty"):
            model.validate(SynthesisRequest("   "))
        with pytest.raises(ValueError, match="maximum 50,000 characters"):
            model.validate(SynthesisRequest("a" * 50_001))
        with pytest.raises(ValueError, match="between 0.5 and 4.0"):
            model.validate(SynthesisRequest("Too fast", speed=5.0))
        with pytest.raises(ValueError, match="Unknown voice"):
            model.validate(SynthesisRequest("Missing", voice=NamedVoice("af_missing")))
        with pytest.raises(ValueError, match="Language tag"):
            model.validate(SynthesisRequest("No lang", language="   "))
        with pytest.raises(UnsupportedCapability, match="named voices"):
            model.validate(
                SynthesisRequest("Ref", voice=ReferenceVoice(tmp_path / "voice.wav"))
            )


def test_validate_checks_voice_archive_without_loading_ort_runtime(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("AGENT_VOICE_MODEL_DIR", str(tmp_path))
    voices_path = tmp_path / "voices-v1.0.bin"
    with zipfile.ZipFile(voices_path, "w") as archive:
        archive.writestr("af_heart.npy", b"")
        archive.writestr("bf_emma.npy", b"")

    def fail_runtime_load(_model, _voices):
        raise AssertionError("ORT session must not load during validate()")

    monkeypatch.setattr(kokoro_module, "_load_runtime", fail_runtime_load)
    model = KokoroAdapter(ModelSelection("kokoro", "int8"))

    model.validate(SynthesisRequest("Fast receipt", voice=NamedVoice("af_heart")))
    with pytest.raises(ValueError, match="Unknown voice 'af_unknown'"):
        model.validate(SynthesisRequest("Bad voice", voice=NamedVoice("af_unknown")))


def test_synthesize_stream_releases_inference_lock_between_chunks_and_for_tempo(
    monkeypatch,
):
    model, _ = fake_model(monkeypatch)
    lock_states = []

    def change_tempo(samples, _sample_rate, _factor):
        lock_states.append(model._inference_lock.locked())
        return samples

    monkeypatch.setattr(kokoro_module, "change_tempo", change_tempo)

    first = model.synthesize_stream(SynthesisRequest("First stream", speed=1.5))
    second = model.synthesize_stream(SynthesisRequest("Second stream", speed=2.0))

    # Interleaving two active streams must never deadlock on _inference_lock.
    c1a = next(first)
    assert not model._inference_lock.locked()
    c2a = next(second)
    assert not model._inference_lock.locked()
    c1b = next(first)
    c2b = next(second)

    with pytest.raises(StopIteration):
        next(first)
    with pytest.raises(StopIteration):
        next(second)

    assert [len(c1a.samples), len(c1b.samples)] == [240, 480]
    assert [len(c2a.samples), len(c2b.samples)] == [240, 480]
    assert lock_states == [False, False, False, False]


def test_append_pause_adds_native_rate_silence():
    audio = np.ones(100, dtype=np.float32)

    unchanged = _append_pause(audio, 24_000, 0.0)
    padded = _append_pause(audio, 24_000, 0.25)

    assert len(unchanged) == 100
    assert len(padded) == 100 + 6_000
    assert np.all(padded[:100] == 1.0)
    assert np.all(padded[100:] == 0.0)
    assert padded.dtype == np.float32


def test_load_runtime_wires_session_options_espeak_and_lazy_plan_chunks(
    monkeypatch, tmp_path
):
    captured: dict[str, object] = {}

    class FakeSessionOptions:
        def __init__(self):
            self.intra_op_num_threads = 0
            self.inter_op_num_threads = 0
            self.execution_mode = None
            self.graph_optimization_level = None
            self.enable_mem_pattern = False
            self.enable_cpu_mem_arena = False
            self.entries: dict[str, str] = {}

        def add_session_config_entry(self, key, value):
            self.entries[key] = value

    class FakeInferenceSession:
        def __init__(self, model_path, sess_options=None, providers=None):
            captured["model_path"] = model_path
            captured["sess_options"] = sess_options
            captured["providers"] = providers

    fake_ort = types.SimpleNamespace(
        SessionOptions=FakeSessionOptions,
        ExecutionMode=types.SimpleNamespace(ORT_SEQUENTIAL="seq"),
        GraphOptimizationLevel=types.SimpleNamespace(ORT_ENABLE_ALL="all"),
        InferenceSession=FakeInferenceSession,
    )

    class FakeTokenizer:
        def phonemize(self, text, lang):
            return f"ph:{text}:{lang}"

    class FakeVoices(dict):
        def __init__(self):
            super().__init__({"af_heart": np.ones((512, 1, 256), dtype=np.float32)})
            self.reads = 0

        def __getitem__(self, key):
            self.reads += 1
            return super().__getitem__(key)

    class FakeKokoroBase:
        @classmethod
        def from_session(cls, session, voices_path, **kwargs):
            inst = cls.__new__(cls)
            inst.sess = session
            inst.voices = FakeVoices()
            inst.tokenizer = FakeTokenizer()
            captured["voices_path"] = voices_path
            captured["from_session_kwargs"] = kwargs
            return inst

        def create(self, text, voice, speed, lang, is_phonemes=False):
            captured.setdefault("created", []).append(
                (text, voice, speed, lang, is_phonemes)
            )
            return np.full(10, 0.5, dtype=np.float32), 24_000

    fake_kokoro_pkg = types.SimpleNamespace(Kokoro=FakeKokoroBase)
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    monkeypatch.setitem(sys.modules, "kokoro_onnx", fake_kokoro_pkg)
    monkeypatch.setattr(
        kokoro_module, "espeak_options", lambda: {"espeak_config": "short-path"}
    )

    events: list[str] = []

    def fake_plan_chunks(phonemes, max_phonemes):
        assert max_phonemes == KOKORO_MAX_PHONEMES
        events.append("yield-1")
        yield PhonemeChunk("chunk-one", 0.5)
        events.append("yield-2")
        yield PhonemeChunk("chunk-two", 0.0)

    monkeypatch.setattr(kokoro_module, "plan_chunks", fake_plan_chunks)
    monkeypatch.setenv("AGENT_VOICE_ORT_THREADS", "6")

    runtime = kokoro_module._load_runtime(
        tmp_path / "kokoro-v1.0.fp16.onnx", tmp_path / "voices-v1.0.bin"
    )

    assert captured["from_session_kwargs"] == {"espeak_config": "short-path"}
    assert captured["providers"] == ["CPUExecutionProvider"]
    opts = captured["sess_options"]
    assert opts.intra_op_num_threads == 6
    assert opts.inter_op_num_threads == 1
    assert opts.entries["session.set_denormal_as_zero"] == "1"

    # Voice styles are cached in memory after first load.
    _ = runtime.get_voice_style("af_heart")
    _ = runtime.get_voice_style("af_heart")
    assert runtime.voices.reads == 1

    # Chunks are consumed lazily so plan_chunks sees synthesis time per chunk.
    stream = runtime.create_chunks("Hello", voice="af_heart", speed=1.0, lang="en-us")
    first_samples, first_sr = next(stream)
    assert events == ["yield-1"]
    assert first_sr == 24_000
    assert len(first_samples) == 10 + 12_000
    assert np.all(first_samples[10:] == 0.0)

    second_samples, second_sr = next(stream)
    assert events == ["yield-1", "yield-2"]
    assert second_sr == 24_000
    assert len(second_samples) == 10


def test_cpu_intra_op_threads_respects_override_and_variant(monkeypatch):
    monkeypatch.setenv("AGENT_VOICE_ORT_THREADS", "5")
    assert _cpu_intra_op_threads(Path("kokoro-v1.0.fp16.onnx")) == 5

    monkeypatch.delenv("AGENT_VOICE_ORT_THREADS", raising=False)
    monkeypatch.setattr(kokoro_module.os, "cpu_count", lambda: 10)
    assert _cpu_intra_op_threads(Path("kokoro-v1.0.int8.onnx")) == 6
    assert _cpu_intra_op_threads(Path("kokoro-v1.0.fp16.onnx")) == 8
    assert _cpu_intra_op_threads(Path("kokoro-v1.0.onnx")) == 8

    monkeypatch.setattr(kokoro_module.os, "cpu_count", lambda: 4)
    assert _cpu_intra_op_threads(Path("kokoro-v1.0.int8.onnx")) == 4
    assert _cpu_intra_op_threads(Path("kokoro-v1.0.fp16.onnx")) == 4


def test_validate_language_before_background_acceptance(monkeypatch):
    model = KokoroAdapter()
    monkeypatch.setattr(model, "_known_voices", lambda: {"af_heart"})
    monkeypatch.setattr(kokoro_module, "_espeak_languages", lambda: {"de"})
    model.validate(SynthesisRequest("Normal", language="en-us"))
    model.validate(SynthesisRequest("Hallo", language="de"))
    with pytest.raises(ValueError, match="Unsupported language"):
        model.validate(SynthesisRequest("Invalid", language="zz-bad"))


def test_custom_runtime_can_supply_its_own_languages(monkeypatch):
    model, _ = fake_model(monkeypatch)
    monkeypatch.setattr(
        kokoro_module, "_espeak_languages", lambda: pytest.fail("eSpeak")
    )
    model.validate(SynthesisRequest("Custom", language="custom"))


def test_espeak_initialization_serializes_preload_and_validation(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from functools import cache
    import threading

    started = threading.Event()
    release = threading.Event()
    calls = []

    @cache
    def load():
        calls.append("load")
        started.set()
        assert release.wait(2)
        return frozenset({"de"})

    model = KokoroAdapter()
    monkeypatch.setattr(kokoro_module, "_load_espeak_languages", load)
    monkeypatch.setattr(model, "_known_voices", lambda: {"af_heart"})
    monkeypatch.setattr(model, "setup", lambda: None)
    monkeypatch.setattr(model, "_runtime_factory", lambda *_: object())
    with ThreadPoolExecutor(max_workers=2) as pool:
        preload = pool.submit(model.preload)
        assert started.wait(2)
        validation = pool.submit(
            model.validate, SynthesisRequest("Hallo", language="de")
        )
        release.set()
        preload.result()
        validation.result()
    assert calls == ["load"]
