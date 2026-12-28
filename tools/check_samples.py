"""Optional offline intelligibility check on the synthetic delivery samples."""

import argparse
import json
import re
from pathlib import Path

import numpy as np
from faster_whisper import WhisperModel
from faster_whisper.audio import decode_audio
from measure_delivery import LONG, SHORT


def words(text):
    return re.findall("[a-z]+", text.lower())


def distance(reference, hypothesis):
    row = list(range(len(reference) + 1))
    for index, token in enumerate(hypothesis, 1):
        result = [index]
        for j, expected in enumerate(reference, 1):
            result.append(
                min(result[-1] + 1, row[j] + 1, row[j - 1] + (token != expected))
            )
        row = result
    return row[-1]


def longest_pause_ms(path):
    """Longest internal run of quiet 20 ms frames below -45 dBFS RMS."""
    audio = decode_audio(str(path), sampling_rate=16000)
    frames = audio[: len(audio) // 320 * 320].reshape(-1, 320)
    active = np.flatnonzero(np.mean(frames**2, axis=1) >= 10 ** (-45 / 10))
    if not active.size:
        raise ValueError(f"No speech signal in {path}")
    return 20 * int((np.diff(active) - 1).max(initial=0))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model", type=Path, required=True, help="local faster-whisper base model"
    )
    parser.add_argument("samples", type=Path, nargs="+")
    args = parser.parse_args()
    model = WhisperModel(
        str(args.model),
        device="cpu",
        compute_type="int8",
        cpu_threads=3,
        local_files_only=True,
    )
    for folder in args.samples:
        for text in (SHORT[0], LONG):
            for sample in sorted(folder.glob(f"{len(text.split())}w-*.mp3")):
                segments, info = model.transcribe(
                    str(sample), language="en", beam_size=3, temperature=0
                )
                transcript = " ".join(s.text.strip() for s in segments)
                errors = distance(words(text), words(transcript))
                print(
                    json.dumps(
                        dict(
                            sample=sample.name,
                            run=folder.name,
                            duration=info.duration,
                            edits=errors,
                            longest_pause_ms=longest_pause_ms(sample),
                            reference_words=len(words(text)),
                            transcript=transcript,
                        )
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
