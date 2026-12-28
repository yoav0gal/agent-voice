"""Opt-in model selection and bilingual synthesis for the private recording gateway."""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from functools import partial
import gc
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
import time
import unicodedata

import numpy as np

from .audio import change_tempo, PLAYBACK_SAMPLE_RATE
from .pilot_catalog import ENGINE, VOICES, select_voice
from . import pilot_client
from .model import NamedVoice, Speech, SynthesisRequest
from .paths import model_dir, project_root
from .pilot_engines import (
    EngineWorker,
    fetch,
    load,
    phonon_voices,
    prepare,
    runtime_ready,
    verified,
)
from .pilot_text import hebrew_text, check_supertonic

# Old F1 recipes remain replayable even after the encoded file is evicted.
REPLAY_ENGINES = {**ENGINE, "F1": "supertonic"}
MAX_SWITCHES = 64
MAX_CHARS = 180
MIN_FIRST_SECONDS = 1.5  # Buffer enough speech to cover a cold second engine.


def runs(request: SynthesisRequest) -> list[tuple[str, str]]:
    """Neutral characters follow the preceding script, including punctuation."""
    if not isinstance(request.voice, NamedVoice):
        raise ValueError("Choose a named voice")
    voice = request.voice.name
    if voice not in REPLAY_ENGINES:
        raise ValueError("Unknown voice")
    lang = request.language or "auto"
    if lang not in ("auto", "en", "en-us", "he", "he-il"):
        raise ValueError("Choose auto, en or he")
    text = unicodedata.normalize("NFC", request.text.strip())
    result = []
    previous = None
    start = 0
    for index, char in enumerate(text):
        if not char.isalpha():
            continue
        if "א" <= char <= "ת":
            current = "noa"
            if lang in ("en", "en-us"):
                raise ValueError("Choose auto or he for Hebrew text")
        elif "LATIN" in unicodedata.name(char, ""):
            if lang in ("he", "he-il"):
                raise ValueError("Choose auto or en for English text")
            current = "af_heart" if voice == "noa" else voice
        else:
            raise ValueError("The pilot supports Hebrew and English letters")
        if previous is not None and previous != current:
            result.append((previous, text[start:index].strip()))
            if len(result) > MAX_SWITCHES:
                raise ValueError("Too many language switches in one recording")
            start = index
        previous = current
    if previous is None:
        raise ValueError("Include words in the recording")
    result.append((previous, text[start:]))
    if voice == "noa" and len(result) == 1 and previous != "noa":
        raise ValueError("Choose an English voice for English text")
    return result


def windows(parts: list[tuple[str, str]]) -> Iterator[list[tuple[str, str]]]:
    """Keep language switches inside a bounded playback buffer where possible."""
    window = []
    size = 0
    for voice, text in parts:
        while text:
            if len(text) > MAX_CHARS:
                cut = max(
                    (
                        m.end()
                        for m in re.finditer(r"[.!?…]\s+", text[:MAX_CHARS])
                        if m.end() >= MAX_CHARS // 3
                    ),
                    default=0,
                )
                if not cut:
                    cut = text.rfind(" ", 0, MAX_CHARS)
                if cut <= 0:
                    cut = MAX_CHARS
            else:
                cut = len(text)
            phrase = text[:cut].strip()
            text = text[cut:].lstrip()
            if not any(c.isalnum() for c in phrase):
                continue
            if window and (size + cut > MAX_CHARS or len(window) >= 4):
                yield window
                window, size = [], 0
            window.append((voice, phrase))
            size += cut
    if window:
        yield window


class Pilot:
    """One hot model per server. Never suspend an engine iterator across queue turns."""

    def __init__(
        self, available: set[str], loader=load, *, styles: set[str] | None = None
    ):
        self.styles = styles
        self.available = available
        self.loader = loader
        self.current = None
        self.generate = None
        self.lock = threading.Lock()

    def preload(self):
        # Startup checks the files and runtime imports. Weights load on first use.
        if not self.available:
            raise RuntimeError("Fetch at least one engine first")

    def validate(self, request: SynthesisRequest):
        if isinstance(request.voice, NamedVoice):
            select_voice(None, request.voice.name)
        self._plan(request)

    def _plan(self, request):
        parts = []
        for voice, text in runs(request):
            # Noa carries no English style. Prefer its historical Heart
            # pairing, but support the two-model Phonon/Piper installation.
            if (
                request.voice.name == "noa"
                and voice == "af_heart"
                and "kokoro" not in self.available
                and "phonon" in self.available
            ):
                voice = (
                    "toby" if self.styles is None or "toby" in self.styles else "everly"
                )
            if (
                voice in VOICES["phonon"]
                and self.styles is not None
                and voice not in self.styles
            ):
                raise ValueError("Phonon voice is not installed")
            if REPLAY_ENGINES[voice] not in self.available:
                raise ValueError("Required pilot model is unavailable")
            if voice == "noa":
                text = hebrew_text(text)
            elif voice == "F1":
                check_supertonic(text, model_dir())
            parts.append((voice, text))
        if sum(len(t) for _, t in parts) > 12000:
            raise ValueError("Expanded recording is too long")
        return parts

    def _render(self, voice: str, text: str, speed: float):
        engine = REPLAY_ENGINES[voice]
        if engine != self.current:
            if self.current is not None:
                self.generate = self.current = None
                gc.collect()
            self.rate, self.generate = self.loader(voice, model_dir())
            self.current = engine
        samples = np.concatenate(
            [
                np.asarray(block, dtype=np.float32).ravel().copy()
                for block in self.generate(text, voice)
            ]
        )
        if not samples.size or not np.isfinite(samples).all():
            raise RuntimeError("Invalid engine audio")
        return change_tempo(samples, self.rate, speed, output_rate=PLAYBACK_SAMPLE_RATE)

    def synthesize_stream(self, request: SynthesisRequest) -> Iterator[Speech]:
        for window in windows(self._plan(request)):
            started = time.perf_counter()
            with self.lock:
                # Render every phrase for a given engine in one visit. Reassemble
                # in reading order, so E/H/E costs one switch instead of two.
                voices = list(dict.fromkeys(v for v, _ in window))
                voices.sort(key=lambda v: REPLAY_ENGINES[v] != self.current)
                chunks = {}
                for voice in voices:
                    for index, (v, text) in enumerate(window):
                        if v == voice:
                            chunks[index] = self._render(voice, text, request.speed)
            audio = np.concatenate([chunks[i] for i in range(len(window))])
            yield Speech(audio, PLAYBACK_SAMPLE_RATE, time.perf_counter() - started)


class WorkerPilot(Pilot):
    """Keep each language in its own process and render them at the same time.

    The first phrase is delivered while later ones render. Workers finish a phrase
    once started, so an abandoned stream cannot leave an engine half way through.
    """

    def __init__(self, available, *, styles=None, worker=EngineWorker):
        super().__init__(available, styles=styles)
        self.worker = worker
        self.workers = {}
        # Tempo is a separate process per phrase. Let it overlap synthesis.
        self.tempo = ThreadPoolExecutor(2, thread_name_prefix="tempo")

    def preload(self):
        super().preload()
        if "phonon" in self.available:
            self._worker("phonon").prestart()

    def _worker(self, engine):
        with self.lock:
            if engine not in self.workers:
                # Phonon loads faster than its process starts, so keep one started.
                self.workers[engine] = self.worker(
                    engine, model_dir(), standby=engine == "phonon"
                )
            if engine != "piper":
                # At most one non-Hebrew engine holds memory.
                for other, worker in self.workers.items():
                    if other not in (engine, "piper"):
                        worker.stop()
            return self.workers[engine]

    def _finish(self, future, speed):
        rate, samples = future.result()
        if not samples.size or not np.isfinite(samples).all():
            raise RuntimeError("Invalid engine audio")
        return change_tempo(samples, rate, speed, output_rate=PLAYBACK_SAMPLE_RATE)

    def synthesize_stream(self, request: SynthesisRequest) -> Iterator[Speech]:
        parts = self._plan(request)
        for voice in dict.fromkeys(voice for voice, _ in parts):
            self._worker(REPLAY_ENGINES[voice]).warm(voice)
        for window in windows(parts):
            started = time.perf_counter()
            raw = [
                # Look up again: another request may have changed the English engine.
                self._worker(REPLAY_ENGINES[voice]).generate(voice, text)
                for voice, text in window
            ]
            done = [self.tempo.submit(self._finish, f, request.speed) for f in raw]
            try:
                ready, seconds = [], 0.0
                for index, future in enumerate(done):
                    ready.append(future.result())
                    seconds += ready[-1].size / PLAYBACK_SAMPLE_RATE
                    if seconds < MIN_FIRST_SECONDS and index + 1 < len(done):
                        continue
                    yield Speech(
                        np.concatenate(ready),
                        PLAYBACK_SAMPLE_RATE,
                        time.perf_counter() - started,
                    )
                    ready, seconds = [], 0.0
                    started = time.perf_counter()
            finally:
                for future in (*raw, *done):
                    future.cancel()

    def close(self):
        for worker in self.workers.values():
            worker.close()
        self.tempo.shutdown()


def installed(*, replay: bool = False) -> set[str]:
    return {
        engine
        for engine in (*VOICES, "supertonic")
        if replay or engine in VOICES
        if verified(model_dir(), engine) and runtime_ready(engine)
    }


def gateway_model() -> Pilot:
    runtime = os.environ.get("AGENT_VOICE_PILOT_RUNTIME", "single")
    if runtime not in {"single", "parallel", "lean"}:
        raise ValueError(
            "Choose single, parallel or lean for AGENT_VOICE_PILOT_RUNTIME"
        )
    available = installed(replay=True)
    styles = phonon_voices(model_dir())
    if runtime == "single":
        return Pilot(available, styles=styles)
    use_cache = (
        "piper" in available
        and os.environ.get("AGENT_VOICE_PILOT_COMPILE") == "1"
        and prepare(model_dir())
    )
    return WorkerPilot(
        available, styles=styles, worker=partial(EngineWorker, use_cache=use_cache)
    )


def main(argv=None):
    from .cli import _port

    parser = argparse.ArgumentParser(prog="agent-voice-pilot")
    commands = parser.add_subparsers(dest="cmd", required=True)
    commands.add_parser("models", help="verify installed assets and list voices")
    get = commands.add_parser("fetch", help="install a model on the synthesis host")
    get.add_argument("engine", choices=[*VOICES, "all"])
    gateway = commands.add_parser("gateway", help="serve behind a private HTTPS proxy")
    gateway.add_argument("--origin", required=True)
    gateway.add_argument("--port", type=_port, default=18780)
    pilot_client.add_commands(commands)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "gateway":
            from .gateway import serve_gateway

            os.environ["HF_HUB_OFFLINE"] = "1"
            model = gateway_model()
            try:
                serve_gateway(
                    model,
                    args.origin,
                    args.port,
                    root=project_root() / "pilot-remote",
                )
            finally:
                if isinstance(model, WorkerPilot):
                    model.close()
        elif args.cmd == "models":
            ready = installed()
            styles = phonon_voices(model_dir())
            for name, voices in VOICES.items():
                if name == "phonon":
                    voices = tuple(v for v in voices if v in styles)
                    if not voices:
                        ready.discard(name)
                print(name, "ready" if name in ready else "missing", ", ".join(voices))
        elif args.cmd == "fetch":
            from .kokoro import KokoroAdapter

            for name in VOICES if args.engine == "all" else (args.engine,):
                if name == "kokoro":
                    KokoroAdapter().setup()
                else:
                    fetch(model_dir(), name)
                    if name == "phonon" and phonon_voices(model_dir()) != set(
                        VOICES[name]
                    ):
                        raise RuntimeError("Could not verify all Phonon voices")
                if not runtime_ready(name):
                    raise RuntimeError(f"Install the pilot runtime for {name}")
                if not verified(model_dir(), name):
                    raise RuntimeError(f"Could not verify {name}")
                print(name, "ready")
        else:
            pilot_client.run(args)
    except (OSError, ValueError, RuntimeError, ImportError) as error:
        parser.error(str(error) or "Invalid recording parameters")


if __name__ == "__main__":
    main()
