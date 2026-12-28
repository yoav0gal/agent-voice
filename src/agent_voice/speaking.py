from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from .audio import write_audio
from .client import (
    DEFAULT_SERVICE_URL,
    ServiceUnavailable,
    ensure_service,
    request_speech,
    request_speech_background,
)
from .config import FORMATS, SpeechDefaults, load_defaults
from .delivery import Delivery, prepare_delivery
from .model import (
    ModelSelection,
    NamedVoice,
    Recording,
    SpeechModel,
    SynthesisRequest,
)
from .paths import resolved_recording_dir
from .registry import MODEL_REGISTRY
from .remote import _speech_ready_text as _speech_ready_text
from .viewer import language_path, start_playback


@dataclass(frozen=True)
class SpeakRequest:
    text: str
    selection: ModelSelection
    output: Path | None = None
    label: str | None = None
    output_dir: Path | None = None
    format: str | None = None
    voice: str | None = None
    speed: float | None = None
    language: str = "en-us"
    play_after: float | None = None
    no_service: bool = False
    service_url: str = DEFAULT_SERVICE_URL
    controls: bool = False
    wait: bool = False


@dataclass(frozen=True)
class SpeakReceipt:
    recording: Recording
    selection: ModelSelection
    delivery: Delivery
    playback: dict[str, object] | None = None
    service_fallback: bool = False
    generation: dict[str, object] | None = None

    def to_dict(self) -> dict[str, object]:
        payload = self.recording.to_dict()
        payload["model_id"] = self.selection.model_id
        payload["variant"] = self.selection.variant
        if self.playback is not None:
            payload["playback"] = self.playback
        if self.service_fallback:
            payload["service_fallback"] = True
        if self.generation is not None:
            payload["generation"] = self.generation
        payload["file_uri"] = self.recording.path.resolve().as_uri()
        delivery: dict[str, object] = {}
        if self.delivery.browser_url is not None:
            delivery["browser_url"] = self.delivery.browser_url
            if self.generation is not None:
                if self.delivery.stream_url is not None:
                    delivery["stream_url"] = self.delivery.stream_url
            else:
                delivery.update(
                    {
                        "audio_url": self.delivery.audio_url,
                        "recording_path": str(self.delivery.recording_path),
                    }
                )
            if self.delivery.controls is not None:
                delivery["controls"] = self.delivery.controls
        payload["delivery"] = delivery
        return payload


@dataclass(frozen=True)
class _OutputPlan:
    destination: Path
    audio_format: str
    recording_root: Path
    reserved: bool


@dataclass(frozen=True)
class _ResolvedSpeakRequest:
    text: str
    selection: ModelSelection
    output: _OutputPlan
    voice: str
    speed: float
    language: str
    play_after: float | None
    no_service: bool
    service_timeout_minutes: float
    service_url: str
    controls: bool
    wait: bool


class _RecordingGenerator(Protocol):
    def generate(self, request: _ResolvedSpeakRequest) -> Recording: ...


class _ServiceRecordingGenerator(_RecordingGenerator, Protocol):
    def generate_background(self, request: _ResolvedSpeakRequest) -> Recording: ...


class _DeliveryPreparer(Protocol):
    def __call__(
        self,
        recording: Path,
        text: str,
        *,
        language: str,
        audio_format: str,
        recordings_dir: Path,
        controls: bool,
    ) -> Delivery: ...


class _EmbeddedGenerator:
    def __init__(
        self,
        model_factory: Callable[[ModelSelection], SpeechModel],
    ) -> None:
        self._model_factory = model_factory

    def generate(self, request: _ResolvedSpeakRequest) -> Recording:
        speech = self._model_factory(request.selection).synthesize(
            SynthesisRequest(
                text=request.text,
                voice=NamedVoice(request.voice),
                speed=request.speed,
                language=request.language,
            )
        )
        path = write_audio(
            speech.samples,
            speech.sample_rate,
            request.output.destination,
            request.output.audio_format,
        )
        return Recording(
            path=path,
            format=request.output.audio_format,
            voice=request.voice,
            speed=request.speed,
            sample_rate=speech.sample_rate,
            duration_seconds=round(speech.duration_seconds, 3),
            generation_seconds=round(speech.elapsed_seconds, 3),
            backend="local",
        )


class _ServiceGenerator:
    def generate(self, request: _ResolvedSpeakRequest) -> Recording:
        ensure_service(
            request.service_url,
            request.selection,
            request.service_timeout_minutes,
        )
        return request_speech(
            request.service_url,
            request.text,
            request.output.destination,
            request.output.audio_format,
            request.voice,
            request.speed,
            request.language,
            selection=request.selection,
        )

    def generate_background(self, request: _ResolvedSpeakRequest) -> Recording:
        ensure_service(
            request.service_url,
            request.selection,
            request.service_timeout_minutes,
            required_feature="streaming",
        )
        return request_speech_background(
            request.service_url,
            request.text,
            request.output.destination,
            request.output.audio_format,
            request.voice,
            request.speed,
            request.language,
            selection=request.selection,
        )


class Speaker:
    """Resolve and execute one complete speaking request."""

    def __init__(
        self,
        *,
        defaults_loader: Callable[[], SpeechDefaults] = load_defaults,
        embedded: _RecordingGenerator | None = None,
        service: _ServiceRecordingGenerator | None = None,
        playback: Callable[[Path, float | None], dict[str, object]] = (
            lambda path, delay: start_playback(path, after=delay)
        ),
        delivery: _DeliveryPreparer = prepare_delivery,
        now: Callable[[], datetime] = datetime.now,
        notice: Callable[[str], None] | None = None,
    ) -> None:
        self._defaults_loader = defaults_loader
        self._embedded = (
            embedded
            if embedded is not None
            else _EmbeddedGenerator(MODEL_REGISTRY.create)
        )
        self._service = service if service is not None else _ServiceGenerator()
        self._playback = playback
        self._delivery = delivery
        self._now = now
        self._notice = notice or (lambda message: print(message, file=sys.stderr))

    def speak(self, request: SpeakRequest) -> SpeakReceipt:
        defaults = self._defaults_loader()
        resolved = self._resolve(request, defaults)
        fallback = False
        background = _background_generation(resolved)
        try:
            if background:
                try:
                    recording = self._service.generate_background(resolved)
                except ServiceUnavailable as error:
                    fallback = True
                    background = False
                    self._notice(
                        "Agent Voice streaming unavailable; using embedded inference "
                        f"({error})"
                    )
                    recording = self._embedded.generate(resolved)
            elif resolved.no_service:
                recording = self._embedded.generate(resolved)
            else:
                try:
                    recording = self._service.generate(resolved)
                except ServiceUnavailable as error:
                    fallback = True
                    self._notice(
                        "Agent Voice service unavailable; using embedded inference "
                        f"({error})"
                    )
                    recording = self._embedded.generate(resolved)
            _require_planned_recording(recording, resolved.output)
        except BaseException:
            if resolved.output.reserved:
                resolved.output.destination.unlink(missing_ok=True)
            raise

        delivery = self._delivery(
            recording.path,
            resolved.text,
            language=resolved.language,
            audio_format=recording.format,
            recordings_dir=resolved.output.recording_root,
            controls=resolved.controls,
        )
        if background and not recording.path.is_file():
            # It was cancelled or failed while delivery wrote its files. Without a
            # language the viewer will not generate the recording again.
            language_path(recording.path).unlink(missing_ok=True)
            raise RuntimeError(
                "Speech generation was cancelled or failed before delivery finished"
            )
        if delivery.warning is not None:
            self._notice(f"Warning: {delivery.warning}")
        playback = None
        if resolved.play_after is not None:
            if delivery.recording_path is None:
                raise RuntimeError(
                    "Could not start playback because viewer delivery failed"
                )
            playback = self._playback(delivery.recording_path, resolved.play_after)
        return SpeakReceipt(
            recording=recording,
            selection=resolved.selection,
            delivery=delivery,
            playback=playback,
            service_fallback=fallback,
            generation={"state": "started"} if background else None,
        )

    def _resolve(
        self,
        request: SpeakRequest,
        defaults: SpeechDefaults,
    ) -> _ResolvedSpeakRequest:
        return _ResolvedSpeakRequest(
            text=_speech_ready_text(request.text),
            selection=request.selection,
            output=self._plan_output(request, defaults),
            voice=request.voice if request.voice is not None else defaults.voice,
            speed=request.speed if request.speed is not None else defaults.speed,
            language=request.language,
            play_after=request.play_after,
            no_service=request.no_service,
            service_timeout_minutes=defaults.service_timeout_minutes,
            service_url=request.service_url,
            controls=request.controls,
            wait=request.wait,
        )

    def _plan_output(
        self,
        request: SpeakRequest,
        defaults: SpeechDefaults,
    ) -> _OutputPlan:
        audio_format = request.format if request.format is not None else defaults.format
        if audio_format not in FORMATS:
            raise ValueError(f"Output format must be one of: {', '.join(FORMATS)}")
        recording_root = resolved_recording_dir(defaults.output_dir)
        if request.output is not None:
            ignored = [
                option
                for option, supplied in (
                    ("--label", bool(request.label)),
                    ("--output-dir", request.output_dir is not None),
                )
                if supplied
            ]
            if ignored:
                self._notice(
                    "Warning: --output specifies the exact destination; ignoring "
                    f"{' and '.join(ignored)}"
                )
            suffix = request.output.suffix.lower().lstrip(".")
            if suffix:
                if suffix not in FORMATS:
                    raise ValueError(
                        f"Output extension must be one of: {', '.join(FORMATS)}"
                    )
                audio_format = suffix
            return _OutputPlan(
                request.output,
                audio_format,
                recording_root,
                False,
            )

        directory = (
            request.output_dir.expanduser().resolve()
            if request.output_dir is not None
            else recording_root
        )
        timestamp = self._now().strftime("%m-%d-%y-at-%H-%M")
        label = _filename_label(request.label) if request.label else "agent-voice"
        return _OutputPlan(
            _reserve_recording_path(label, timestamp, audio_format, directory),
            audio_format,
            recording_root,
            True,
        )


def _require_planned_recording(
    recording: Recording,
    output: _OutputPlan,
) -> None:
    if recording.path.resolve() != output.destination.expanduser().resolve():
        raise RuntimeError("Speech backend returned an unexpected recording path")
    if recording.format != output.audio_format:
        raise RuntimeError("Speech backend returned an unexpected recording format")


def _background_generation(request: _ResolvedSpeakRequest) -> bool:
    return (
        not request.wait
        and request.output.reserved
        and request.output.destination.parent == request.output.recording_root
        and request.play_after is None
        and not request.no_service
    )


def _filename_label(value: str) -> str:
    label = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-")
    label = label[:48].rstrip("-")
    if not label:
        raise ValueError("Label must contain at least one ASCII letter or number")
    return label


def _reserve_recording_path(
    label: str,
    timestamp: str,
    audio_format: str,
    directory: Path,
) -> Path:
    try:
        directory.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise RuntimeError(
            f"Could not create output directory {directory}: {error}"
        ) from error
    if not directory.is_dir():
        raise ValueError(f"Output directory is not a directory: {directory}")
    stem = f"{label}-{timestamp}"
    collision = 2
    output = directory / f"{stem}.{audio_format}"
    while True:
        try:
            descriptor = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            output = directory / f"{stem}-{collision}.{audio_format}"
            collision += 1
        else:
            os.close(descriptor)
            return output
