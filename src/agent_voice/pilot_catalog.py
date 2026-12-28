"""Voice selectors shared by the local gateway and remote clients."""

from __future__ import annotations

from importlib import resources
import json

# Use stable lower-case selectors on the wire and exact catalog names in ptts.
_PHONON = json.loads(
    resources.files("agent_voice")
    .joinpath("phonon_voices.json")
    .read_text(encoding="utf-8")
)
PHONON_NAMES = {name.lower().replace(" ", "-"): name for name in _PHONON}
VOICES = {
    "kokoro": ("af_heart",),
    "phonon": (
        "everly",
        "juniper",
        *(k for k in PHONON_NAMES if k not in ("everly", "juniper")),
    ),
    "piper": ("noa",),
}


ENGINE = {v: engine for engine, voices in VOICES.items() for v in voices}


def select_voice(engine: str | None, voice: str | None) -> str:
    if voice is None:
        voice = VOICES[engine][0] if engine else "af_heart"
    if voice not in ENGINE or (engine and ENGINE[voice] != engine):
        raise ValueError("Choose a matching engine and voice from 'models'")
    return voice
