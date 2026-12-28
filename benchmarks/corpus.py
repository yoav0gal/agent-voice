"""Synthetic public-domain speech corpus for reproducible benchmarking."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BenchmarkSample:
    name: str
    description: str
    text: str


SAMPLES: tuple[BenchmarkSample, ...] = (
    BenchmarkSample(
        name="short",
        description="Single sentence (14 words)",
        text=(
            "The build finished cleanly and all twenty-one engine tests passed "
            "on the first run."
        ),
    ),
    BenchmarkSample(
        name="short_lead",
        description="Very short opening sentence followed by multi-sentence detail (45 words)",
        text=(
            "Done. "
            "The local verification suite finished without regressions across "
            "streaming delivery, request validation, and model setup. "
            "First-chunk delivery now merges a short opening sentence with the "
            "following clause so listeners at faster playback speeds do not hit "
            "an audible gap before the next chunk arrives."
        ),
    ),
    BenchmarkSample(
        name="long",
        description="Multi-sentence technical summary (117 words)",
        text=(
            "Here is the summary of this morning's release verification across "
            "the local speech pipeline. "
            "First, the core runtime starts on demand, checks the verified model "
            "weights on disk, and loads the acoustic model into memory before "
            "handling incoming synthesis requests. "
            "Second, streaming delivery converts each phoneme segment into native "
            "twenty-four kilohertz audio and applies pitch-preserving tempo "
            "scaling whenever the listener selects faster playback. "
            "Third, keeping the first chunk responsive while avoiding an audible "
            "stall before the second chunk requires balancing phoneme batch size "
            "against actual synthesis speed and playback rate. "
            "Finally, we recorded memory usage at startup, during active "
            "synthesis, and at idle so we can compare the original baseline "
            "directly against every optimization we test today."
        ),
    ),
)

DEFAULT_SPEEDS: tuple[float, ...] = (1.0, 1.5, 2.0)
DEFAULT_VOICE = "af_heart"
DEFAULT_LANGUAGE = "en-us"
