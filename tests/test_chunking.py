import pytest

from agent_voice.chunking import (
    AUDIO_SECONDS_PER_PHONEME,
    CLAUSE_PAUSE_SECONDS,
    FIRST_CHUNK,
    LARGEST_CHUNK,
    MINIMUM_TAIL,
    SENTENCE_PAUSE_SECONDS,
    plan_chunks,
)

SENTENCE = "ðə bˈɪld fˈɪnɪʃt ænd ˈɛvɹi tˈɛst pˈæst ɔnðə fˈɜːst ɐtˈɛmpt. "


def _simulate(text, seconds_per_phoneme):
    """Play the chunks at 2x while an engine of a known speed generates them."""
    now = 0.0
    played_until = None
    gap = 0.0
    sizes = []
    for chunk in plan_chunks(text, 509, clock=lambda: now):
        now += len(chunk.phonemes) * seconds_per_phoneme
        if played_until is None:
            played_until = now
        gap += max(0.0, now - played_until)
        played_until = max(played_until, now)
        played_until += len(chunk.phonemes) * AUDIO_SECONDS_PER_PHONEME
        sizes.append(len(chunk.phonemes))
    return sizes, gap


def _joined(chunks):
    return "".join("".join(chunk.phonemes.split()) for chunk in chunks)


@pytest.mark.parametrize(
    "text",
    ["", "hˈaɪ.", SENTENCE * 30, "wˈɜːd " * 400, "a" * 2_000, "dˈʌn. " * 200],
)
def test_chunks_keep_every_phoneme_within_the_model_limit(text):
    chunks = list(plan_chunks(text, 509))

    assert _joined(chunks) == "".join(text.split())
    assert all(0 < len(chunk.phonemes) <= 509 for chunk in chunks)


def test_short_text_stays_in_one_chunk_without_a_trailing_pause():
    chunks = list(plan_chunks(SENTENCE, 509))

    assert [chunk.phonemes for chunk in chunks] == [SENTENCE.strip()]
    assert chunks[0].pause_seconds == 0


def test_a_short_first_sentence_is_joined_with_what_follows():
    chunks = list(plan_chunks("dˈʌn. " + SENTENCE * 5, 509))

    assert chunks[0].phonemes == "dˈʌn. " + SENTENCE.strip()


def test_fast_engine_grows_chunks_without_a_playback_gap():
    sizes, gap = _simulate(SENTENCE * 60, AUDIO_SECONDS_PER_PHONEME * 0.5)

    assert sizes[0] <= FIRST_CHUNK
    assert max(sizes) > 2 * FIRST_CHUNK
    assert max(sizes) <= LARGEST_CHUNK + MINIMUM_TAIL
    assert gap == 0


def test_engine_slower_than_playback_keeps_chunks_and_gaps_small():
    slowness = AUDIO_SECONDS_PER_PHONEME * 1.4
    sizes, gap = _simulate(SENTENCE * 20, slowness)

    assert max(sizes) <= FIRST_CHUNK + MINIMUM_TAIL
    # Only the part the engine is slower by is audible, not whole chunks.
    assert gap / len(sizes) < FIRST_CHUNK * slowness / 2


def test_pause_matches_the_boundary():
    sentence = next(plan_chunks(SENTENCE * 5, 509))
    clause = next(plan_chunks(SENTENCE.replace(".", ",") * 5, 509))
    word = next(plan_chunks("wˈɜːd " * 100, 509))

    assert sentence.pause_seconds == SENTENCE_PAUSE_SECONDS
    assert clause.pause_seconds == CLAUSE_PAUSE_SECONDS
    assert word.pause_seconds == 0


def test_a_smaller_model_limit_is_respected():
    assert all(len(c.phonemes) <= 20 for c in plan_chunks(SENTENCE * 5, 20))
