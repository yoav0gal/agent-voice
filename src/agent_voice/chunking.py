from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass

# Phonemes in the first chunk. It is small so audio starts early, but long enough
# that a one-word sentence does not leave the listener waiting for the next chunk.
FIRST_CHUNK = 110
# Limit memory retained by the CPU arena and how long a new job must wait.
LARGEST_CHUNK = 240
# A chunk may be split anywhere after this share of its limit.
MINIMUM_SHARE = 0.4
# Use only part of the buffered audio time, because chunk timings vary.
BUFFER_SHARE = 0.75
LARGEST_GROWTH = 2.5
# Assume listeners at 2x. Slower playback then only has more time to spare.
AUDIO_SECONDS_PER_PHONEME = 0.052 / 2
# A shorter remainder joins the chunk before it.
MINIMUM_TAIL = 30

# Close to the pauses the model makes inside one chunk (about 0.6s and 0.4s),
# allowing for the quiet edges that trimming keeps.
SENTENCE_PAUSE_SECONDS = 0.5
CLAUSE_PAUSE_SECONDS = 0.3

_SENTENCE_END = re.compile(r"[.!?…]+[\"”»)]*(?=\s|$)")
_CLAUSE_END = re.compile(r"[,;:—]+[\"”»)]*(?=\s|$)")
_WORD_END = re.compile(r"(?=\s)")


@dataclass(frozen=True)
class PhonemeChunk:
    phonemes: str
    # Trimming each chunk removes the silence at its end; this restores it.
    pause_seconds: float


def plan_chunks(
    phonemes: str,
    max_phonemes: int,
    *,
    clock: Callable[[], float] = time.perf_counter,
) -> Iterator[PhonemeChunk]:
    """Split phonemes into chunks that keep ahead of playback.

    Synthesize each chunk before asking for the next one. The time between the two
    shows how fast the engine is, including any wait for other recordings, and the
    next chunk is sized to be ready before the audio already made runs out. An
    engine slower than playback keeps getting small chunks, so gaps stay short.
    """
    if max_phonemes < 1:
        raise ValueError("Maximum phonemes must be at least 1")
    remaining = phonemes.strip()
    limit = FIRST_CHUNK
    buffered_until = None
    while remaining:
        limit = min(limit, max_phonemes)
        if len(remaining) <= min(limit + MINIMUM_TAIL, max_phonemes):
            yield PhonemeChunk(remaining, 0.0)
            return
        split_at, pause = _split_point(
            remaining,
            max(1, int(limit * MINIMUM_SHARE)),
            limit,
            earliest=buffered_until is None,
        )
        chunk = PhonemeChunk(remaining[:split_at].strip(), pause)
        remaining = remaining[split_at:].strip()

        started = clock()
        yield chunk
        now = clock()

        size = len(chunk.phonemes)
        audio_seconds = size * AUDIO_SECONDS_PER_PHONEME + pause / 2
        buffered_until = max(buffered_until or now, now) + audio_seconds
        seconds_per_phoneme = max(now - started, 1e-6) / size
        affordable = (buffered_until - now) * BUFFER_SHARE / seconds_per_phoneme
        limit = int(
            min(
                max(affordable, FIRST_CHUNK),
                max(size, FIRST_CHUNK) * LARGEST_GROWTH,
                LARGEST_CHUNK,
            )
        )


def _split_point(
    text: str, minimum: int, limit: int, *, earliest: bool
) -> tuple[int, float]:
    for boundary, pause in (
        (_SENTENCE_END, SENTENCE_PAUSE_SECONDS),
        (_CLAUSE_END, CLAUSE_PAUSE_SECONDS),
        (_WORD_END, 0.0),
    ):
        ends = [
            match.end()
            for match in boundary.finditer(text, 0, limit + 1)
            if minimum <= match.end() <= limit
        ]
        if ends:
            # A word split sounds best as late as possible, even in the first chunk.
            return (ends[0] if earliest and pause else ends[-1]), pause
    return limit, 0.0
