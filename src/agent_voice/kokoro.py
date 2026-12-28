from __future__ import annotations

import hashlib
import math
import os
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import Protocol

import numpy as np
from filelock import FileLock
from numpy.typing import NDArray

from .audio import change_tempo
from .chunking import plan_chunks
from .config import DEFAULT_VOICE, MAX_SPEED, MIN_SPEED
from .kokoro_catalog import (
    DEFAULT_KOKORO_VARIANT,
    KOKORO_DISPLAY_NAME,
    KOKORO_MODEL_ID,
    KOKORO_VARIANTS,
    RELEASE_BASE,
    _MODEL_ASSETS,
    _VOICES_ASSET,
)
from .model import (
    LanguageCatalog,
    ModelCapability,
    ModelCheck,
    ModelDescriptor,
    ModelSelection,
    ModelStatus,
    NamedVoice,
    PreparedArtifact,
    SetupReceipt,
    Speech,
    SynthesisRequest,
    UnsupportedCapability,
    VoiceCatalog,
)
from .paths import model_dir
from .pronunciation import espeak_options

KOKORO_RUNTIME_NAME = "kokoro-onnx"
KOKORO_NATURAL_SPEED = 1.0
KOKORO_MAX_TEXT_CHARACTERS = 50_000
# Voice styles are indexed by token count, so the 510-row table ends at 509.
KOKORO_MAX_PHONEMES = 509
KOKORO_LANGUAGES = (
    ("American English", "en-us", "a"),
    ("British English", "en-gb", "b"),
    ("Japanese", "ja", "j"),
    ("Mandarin Chinese", "cmn", "z"),
    ("Spanish", "es", "e"),
    ("French", "fr-fr", "f"),
    ("Hindi", "hi", "h"),
    ("Italian", "it", "i"),
    ("Brazilian Portuguese", "pt-br", "p"),
)

_CATALOG_TAGS = frozenset(tag for _, tag, _ in KOKORO_LANGUAGES)
_ESPEAK_INIT_LOCK = threading.Lock()

Asset = tuple[str, int, str]


class _KokoroRuntime(Protocol):
    def get_voices(self) -> list[str]: ...

    def create(
        self, text: str, *, voice: str, speed: float, lang: str
    ) -> tuple[NDArray[np.floating], int]: ...

    def create_chunks(
        self, text: str, *, voice: str, speed: float, lang: str
    ) -> Iterator[tuple[NDArray[np.floating], int]]: ...


RuntimeFactory = Callable[[Path, Path], _KokoroRuntime]


class KokoroAdapter:
    """Kokoro model lifecycle and inference behind the speech-model seam."""

    def __init__(
        self,
        selection: ModelSelection | None = None,
        *,
        runtime_factory: RuntimeFactory | None = None,
        local_only: bool = False,
    ) -> None:
        requested = selection or ModelSelection(KOKORO_MODEL_ID, DEFAULT_KOKORO_VARIANT)
        if requested.model_id != KOKORO_MODEL_ID:
            raise ValueError(
                f"Kokoro adapter cannot load model identity '{requested.model_id}'"
            )
        variant = requested.variant or DEFAULT_KOKORO_VARIANT
        if variant not in _MODEL_ASSETS:
            choices = ", ".join(KOKORO_VARIANTS)
            raise ValueError(
                f"Unknown Kokoro variant '{variant}'. Choose one of: {choices}"
            )
        self._selection = ModelSelection(KOKORO_MODEL_ID, variant)
        self._runtime_factory = runtime_factory or _load_runtime
        self._uses_default_runtime = runtime_factory is None
        self._runtime: _KokoroRuntime | None = None
        self._voice_names: frozenset[str] | None = None
        self._local_only = local_only
        self._prepared = False
        self._setup_lock = threading.Lock()
        self._load_lock = threading.Lock()
        self._inference_lock = threading.Lock()

    @property
    def descriptor(self) -> ModelDescriptor:
        return ModelDescriptor(
            selection=self._selection,
            display_name=KOKORO_DISPLAY_NAME,
            runtime=KOKORO_RUNTIME_NAME,
            capabilities=frozenset(
                {ModelCapability.NAMED_VOICES, ModelCapability.LANGUAGE_TAGS}
            ),
        )

    def setup(self, *, force: bool = False) -> SetupReceipt:
        model, voices = self._asset_paths()
        with self._setup_lock:
            if self._local_only and not self._prepared:
                if not self.assets_ready():
                    raise RuntimeError(
                        "Install the Kokoro assets before starting the pilot"
                    )
                self._prepared = True
            if not self._local_only and (not self._prepared or force):
                model.parent.mkdir(parents=True, exist_ok=True)
                _download_asset(_MODEL_ASSETS[self.variant], model, force)
                _download_asset(_VOICES_ASSET, voices, force)
                self._prepared = True
                if force:
                    with self._load_lock:
                        self._runtime = None
                        self._voice_names = None
            return SetupReceipt(
                (
                    PreparedArtifact("Ready", model),
                    PreparedArtifact("Voices", voices),
                )
            )

    def status(self) -> ModelStatus:
        runtime_check = self._runtime_check()
        assets_ready = self.assets_ready()
        model_path, _ = self._asset_paths()
        model_check = ModelCheck(
            "model",
            "pass" if assets_ready else "warn",
            (
                f"{self.variant} verified in {model_path.parent}"
                if assets_ready
                else (
                    f"{self.variant} not ready; run "
                    "agent-voice setup --model-id kokoro "
                    f"--variant {self.variant}"
                )
            ),
        )
        return ModelStatus(
            ready=runtime_check.status == "pass" and assets_ready,
            checks=(runtime_check, model_check),
            setup_hint=(
                None
                if assets_ready
                else (f"agent-voice setup --model-id kokoro --variant {self.variant}")
            ),
        )

    def voice_catalog(self) -> VoiceCatalog:
        self.setup()
        voices = tuple(NamedVoice(name) for name in sorted(self._known_voices()))
        return VoiceCatalog(
            named=voices,
            default=NamedVoice(DEFAULT_VOICE),
            accepts_reference_audio=False,
            languages=tuple(
                LanguageCatalog(
                    name,
                    tag,
                    tuple(voice for voice in voices if voice.name.startswith(prefix)),
                )
                for name, tag, prefix in KOKORO_LANGUAGES
            ),
        )

    def preload(self) -> None:
        """Prepare the runtime before serving, without generating throwaway audio."""
        self.setup()
        self._get_runtime()

    def validate(self, request: SynthesisRequest) -> None:
        """Validate a request without waiting on inference or loading ORT when possible."""
        self._validate_request(request)

    def synthesize(self, request: SynthesisRequest) -> Speech:
        text, runtime, voice, language = self._prepare_request(request)
        started = time.perf_counter()
        with self._inference_lock:
            samples, sample_rate = runtime.create(
                text,
                voice=voice,
                speed=KOKORO_NATURAL_SPEED,
                lang=language,
            )
        samples = change_tempo(samples, sample_rate, float(request.speed))
        return Speech(samples, sample_rate, time.perf_counter() - started)

    def synthesize_stream(self, request: SynthesisRequest) -> Iterator[Speech]:
        text, runtime, voice, language = self._prepare_request(request)
        with self._inference_lock:
            chunks = iter(
                runtime.create_chunks(
                    text,
                    voice=voice,
                    speed=KOKORO_NATURAL_SPEED,
                    lang=language,
                )
            )
        while True:
            started = time.perf_counter()
            with self._inference_lock:
                try:
                    samples, sample_rate = next(chunks)
                except StopIteration:
                    break
            samples = change_tempo(samples, sample_rate, float(request.speed))
            yield Speech(samples, sample_rate, time.perf_counter() - started)

    def _validate_request(self, request: SynthesisRequest) -> tuple[str, str, str]:
        text = request.text.strip()
        if not text:
            raise ValueError("Text cannot be empty")
        if len(text) > KOKORO_MAX_TEXT_CHARACTERS:
            raise ValueError(
                "Text is too long "
                f"(maximum {KOKORO_MAX_TEXT_CHARACTERS:,} characters per request)"
            )
        if (
            isinstance(request.speed, bool)
            or not isinstance(request.speed, (int, float))
            or not math.isfinite(request.speed)
            or not MIN_SPEED <= request.speed <= MAX_SPEED
        ):
            raise ValueError(f"Speed must be between {MIN_SPEED} and {MAX_SPEED}")

        if request.voice is None:
            voice = DEFAULT_VOICE
        elif isinstance(request.voice, NamedVoice):
            voice = request.voice.name
        else:
            raise UnsupportedCapability(
                "Kokoro supports named voices, not reference audio"
            )
        language = "en-us" if request.language is None else request.language.strip()
        if not language:
            raise ValueError("Language tag must not be empty")

        if (
            self._uses_default_runtime
            and language not in _CATALOG_TAGS
            and language not in _espeak_languages()
        ):
            raise ValueError(f"Unsupported language '{language}'")
        if voice not in self._known_voices():
            raise ValueError(f"Unknown voice '{voice}'")

        return text, voice, language

    def _prepare_request(
        self, request: SynthesisRequest
    ) -> tuple[str, _KokoroRuntime, str, str]:
        text, voice, language = self._validate_request(request)
        self.setup()
        runtime = self._get_runtime()
        return text, runtime, voice, language

    def _known_voices(self) -> frozenset[str]:
        cached = self._voice_names
        if cached is not None:
            return cached
        runtime = self._runtime
        if runtime is not None:
            voices = frozenset(runtime.get_voices())
            self._voice_names = voices
            return voices
        if self._uses_default_runtime:
            _, voices_path = self._asset_paths()
            if not voices_path.is_file():
                self.setup()
            if voices_path.is_file():
                names = _read_voice_names(voices_path)
                if names:
                    self._voice_names = names
                    return names
        self.setup()
        voices = frozenset(self._get_runtime().get_voices())
        self._voice_names = voices
        return voices

    @property
    def variant(self) -> str:
        variant = self._selection.variant
        assert variant is not None
        return variant

    def _runtime_check(self) -> ModelCheck:
        if not self._uses_default_runtime:
            return ModelCheck("runtime", "pass", "injected runtime available")
        try:
            import kokoro_onnx  # noqa: F401
        except ImportError as error:
            return ModelCheck("runtime", "fail", str(error))
        return ModelCheck("runtime", "pass", "kokoro-onnx importable")

    def _get_runtime(self) -> _KokoroRuntime:
        if self._runtime is None:
            with self._load_lock:
                if self._runtime is None:
                    model, voices = self._asset_paths()
                    if self._uses_default_runtime:
                        # Complete process-wide eSpeak setup before any inference.
                        _espeak_languages()
                    self._runtime = self._runtime_factory(model, voices)
        return self._runtime

    def _asset_paths(self) -> tuple[Path, Path]:
        directory = model_dir()
        return (
            directory / _MODEL_ASSETS[self.variant][0],
            directory / _VOICES_ASSET[0],
        )

    def assets_ready(self) -> bool:
        model, voices = self._asset_paths()
        return _valid_asset(model, _MODEL_ASSETS[self.variant]) and _valid_asset(
            voices, _VOICES_ASSET
        )


def _espeak_languages() -> frozenset[str]:
    # Validation can overlap preload or another validator. Serialize cache
    # misses because Tokenizer configures process-wide native library paths.
    with _ESPEAK_INIT_LOCK:
        return _load_espeak_languages()


@cache
def _load_espeak_languages() -> frozenset[str]:
    from kokoro_onnx.tokenizer import Tokenizer
    from phonemizer.backend import EspeakBackend

    Tokenizer(**espeak_options())
    return frozenset(EspeakBackend.supported_languages())


def _cpu_intra_op_threads(model_path: Path | None = None) -> int:
    """Choose CPU intra-op thread count tuned for Kokoro ONNX inference."""
    override = os.environ.get("AGENT_VOICE_ORT_THREADS")
    if override is not None:
        try:
            parsed = int(override)
        except ValueError:
            parsed = 0
        if parsed > 0:
            return parsed
    cpu_count = os.cpu_count() or 4
    is_int8 = model_path is not None and ".int8." in model_path.name
    if is_int8:
        if cpu_count >= 8:
            return min(6, cpu_count - 2)
        return max(1, cpu_count)
    if cpu_count >= 8:
        return min(8, cpu_count - 2)
    return max(1, cpu_count)


def _read_voice_names(voices_path: Path) -> frozenset[str]:
    try:
        with zipfile.ZipFile(voices_path) as archive:
            names = [
                name[:-4] if name.endswith(".npy") else name
                for name in archive.namelist()
                if name and not name.endswith("/")
            ]
    except (OSError, zipfile.BadZipFile):
        return frozenset()
    return frozenset(names)


def _append_pause(
    samples: NDArray[np.floating], sample_rate: int, pause_seconds: float
) -> NDArray[np.float32]:
    audio = np.asarray(samples, dtype=np.float32).reshape(-1)
    if pause_seconds <= 0:
        return audio
    pause_samples = int(round(pause_seconds * sample_rate))
    if pause_samples <= 0:
        return audio
    return np.concatenate((audio, np.zeros(pause_samples, dtype=np.float32)))


def _load_runtime(model: Path, voices: Path) -> _KokoroRuntime:
    import onnxruntime as ort
    from kokoro_onnx import Kokoro

    class AgentVoiceKokoro(Kokoro):
        _style_cache: dict[str, NDArray[np.float32]]

        def _init_optimizations(self) -> None:
            self._style_cache = {}

        @staticmethod
        def _split_phonemes(phonemes: str) -> list[str]:
            return _split_phonemes(phonemes)

        def get_voice_style(self, name: str) -> NDArray[np.float32]:
            cached = self._style_cache.get(name)
            if cached is None:
                cached = np.asarray(self.voices[name], dtype=np.float32)
                self._style_cache[name] = cached
            return cached

        def create_chunks(self, text: str, *, voice: str, speed: float, lang: str):
            phonemes = self.tokenizer.phonemize(text, lang)
            if not phonemes:
                return
            for chunk in plan_chunks(phonemes, KOKORO_MAX_PHONEMES):
                samples, sample_rate = self.create(
                    chunk.phonemes,
                    voice=voice,
                    speed=speed,
                    lang=lang,
                    is_phonemes=True,
                )
                yield (
                    _append_pause(samples, sample_rate, chunk.pause_seconds),
                    sample_rate,
                )

    session_options = ort.SessionOptions()
    session_options.intra_op_num_threads = _cpu_intra_op_threads(model)
    session_options.inter_op_num_threads = 1
    session_options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    session_options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    session_options.enable_mem_pattern = True
    session_options.enable_cpu_mem_arena = True
    session_options.add_session_config_entry("session.set_denormal_as_zero", "1")
    session_options.add_session_config_entry("session.intra_op.allow_spinning", "0")

    env_provider = os.getenv("ONNX_PROVIDER")
    providers = [env_provider] if env_provider else ["CPUExecutionProvider"]
    session = ort.InferenceSession(
        str(model), sess_options=session_options, providers=providers
    )
    runtime = AgentVoiceKokoro.from_session(session, str(voices), **espeak_options())
    runtime._init_optimizations()
    return runtime


def _split_phonemes(phonemes: str) -> list[str]:
    """Keep every phoneme while preferring natural batch boundaries."""
    chunks: list[str] = []
    remaining = phonemes.strip()
    while len(remaining) > KOKORO_MAX_PHONEMES:
        window = remaining[:KOKORO_MAX_PHONEMES]
        split_at = max(window.rfind(mark) for mark in ".,!?;:") + 1
        if split_at <= 1:
            split_at = window.rfind(" ")
        if split_at <= 0:
            split_at = KOKORO_MAX_PHONEMES
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks


def _valid_asset(path: Path, asset: Asset) -> bool:
    _, expected_size, expected_sha256 = asset
    return (
        path.is_file()
        and path.stat().st_size == expected_size
        and _sha256(path) == expected_sha256
    )


def _download_asset(asset: Asset, destination: Path, force: bool) -> None:
    name, expected_size, expected_sha256 = asset
    lock_path = destination.with_suffix(destination.suffix + ".lock")
    with FileLock(lock_path):
        if not force and _valid_asset(destination, asset):
            print(f"✓ {name} already downloaded and verified", file=sys.stderr)
            return

        handle, partial_name = tempfile.mkstemp(
            prefix=f".{name}.", suffix=".part", dir=destination.parent
        )
        os.close(handle)
        partial = Path(partial_name)
        url = f"{RELEASE_BASE}/{name}"
        print(
            f"↓ Downloading {name} ({expected_size / 1_000_000:.1f} MB)",
            file=sys.stderr,
        )

        try:
            request = urllib.request.Request(
                url, headers={"User-Agent": "agent-voice/0.5"}
            )
            with (
                urllib.request.urlopen(request, timeout=30) as response,
                partial.open("wb") as output,
            ):
                downloaded = 0
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    downloaded += len(chunk)
                    print(
                        f"\r  {downloaded / expected_size:6.1%}",
                        end="",
                        file=sys.stderr,
                        flush=True,
                    )
            print(file=sys.stderr)
            actual_size = partial.stat().st_size
            if actual_size != expected_size:
                raise RuntimeError(
                    f"Download size mismatch for {name}: "
                    f"got {actual_size}, expected {expected_size}"
                )
            actual_sha256 = _sha256(partial)
            if actual_sha256 != expected_sha256:
                raise RuntimeError(
                    f"Checksum mismatch for {name}: "
                    f"got {actual_sha256}, expected {expected_sha256}"
                )
            partial.replace(destination)
        finally:
            partial.unlink(missing_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()
