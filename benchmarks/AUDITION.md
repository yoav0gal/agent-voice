# Compact CPU voice auditions

The goal is to choose a voice by listening. These benchmark adapters also power
the [optional private pilot](../PILOT.md). The regular installation and
default voice are unchanged.

## What to listen for

Compare the same passage at 1× and 2× before looking at the voice names.
Would you want this voice reading a longer answer? In the train prompt,
listen for “Haifa” and the rise into the question. In the recording prompt,
listen for skipped words and the transition between sentences. In the
calendar prompt, listen for the difference between Thursday and Friday.
The Hebrew prompts cover the same ideas. Pay particular attention to the
stress in לחיפה and the word פעילה at 2×. Noa reads unpointed Hebrew.
The test does not cover mixed-language sentences, abbreviations or digits.

On the [Artificial Analysis provider-voice leaderboard](https://artificialanalysis.ai/text-to-speech/leaderboard/provider-voice?tab=Leaderboard)
on December 28, 2026, English Phonon 31M scored 1107 ±12 (2,415 comparisons)
and Kokoro 82M v1.0 scored 1062 ±10 (5,813). Both rows pooled eight voices.
These are blind listener preferences across models. They do not compare
Everly, Juniper and Heart individually, or establish a winner at 2× or in
Hebrew. I found no comparable entries there for Supertonic or Piper.

## Local results

Apple M4, CPU only, Python 3.13, one fresh process per voice. Three warm
prompts per voice after one cold request. Times are medians for synthesis
of the **whole** natural-speed waveform. Downloads, setup, tempo conversion,
encoding, delivery and playback are excluded. Memory is process peak RSS
across these short cases only. See [all runs](results/audition.json).
Case zero is the warm-up. First yield can include silence.

| Model and voice | Model assets, MB | Completion, ms | Peak, MiB |
|---|---:|---:|---:|
| Phonon 31M Q8, Everly | 65.7 | 125 | 323 |
| Phonon 31M Q8, Juniper | 65.7 | 130 | 319 |
| Kokoro int8, af_heart | 120.6 | 710 | 461 |
| Supertonic 3 int8, F1 | 105.6 | 1,835 | 338 |
| Piper Noa + ReNikud, Hebrew | 97.7 | 197 | 393 |

The two Phonon voices share a model. Sizes include the selected voice data
and tokenizer or pronunciation files, excluding runtime packages. Noa has
different input text, so its time is not a direct comparison with English.
Kokoro used the branch's default CPU settings. Phonon used four threads,
Supertonic used four and eight denoising steps, and Piper used four with
ReNikud's default settings. Phonon emitted 80 ms blocks. In this test the
other adapters returned one block per prompt. Supertonic took 7.45 seconds
to say the first prompt compared with 4.91 for Heart, 5.76 for Juniper and
6.00 for Everly. Matching playback speed still leaves differences in phrasing.

Every 2× clip uses FFmpeg atempo on the original take. Gain was adjusted
individually toward −23 LUFS before MP3 encoding at 24 kHz mono, 96 kbps.
The 30 decoded clips measured −23.47 to −23.41 LUFS. No speaker playback,
human panel, or subjective quality score was part of this run.

### Transcription checks

The offline [Whisper Base](https://huggingface.co/Systran/faster-whisper-base)
check recovered the words of all 12 English clips at 1× after normalizing
punctuation and “10”. At 2×, errors clustered in the train prompt. Both
Phonon voices yielded “to see” for “a seat”, and the baseline and Supertonic
yielded incorrect readings of “Haifa”. Listen for those sounds. Transcription
errors can also come from the recognizer.

Whisper Base struggled with Hebrew. A second offline pass using
[ivrit.ai Whisper Turbo](https://huggingface.co/ivrit-ai/whisper-large-v3-turbo-ct2)
recovered the words of all three Hebrew clips at 1×. At 2×, one word came
back as קהילה instead of פעילה. Both checks used faster-whisper 1.2.1 on
CPU with int8, beam size 4, temperature zero and the language specified.
These recognizers are evaluation tools only and are excluded from the
synthesis package and its size figures.

## Sources and constraints

- [Gradium Phonon 31M English](https://huggingface.co/gradium/phonon-31m-en)
  and [catalogue voices](https://huggingface.co/gradium/phonon-voices)
  list Apache-2.0. The official CPU runtime uses a separate native extension.
- [Supertonic 3](https://huggingface.co/Supertone/supertonic-3) lists
  31 languages, excluding Hebrew. The [community int8 quality conversion](https://huggingface.co/askurios8/supertonic-3-int8)
  retains the model's OpenRAIL-M use restrictions.
- [Piper Noa by thewh1teagle](https://huggingface.co/thewh1teagle/piper-he-noa)
  and [ReNikud](https://huggingface.co/renikud/renikud) list
  [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
  The Hebrew speaker was trained on synthetic speech. ReNikud adds vowels
  and stress. Its 20.6 MB ONNX model is included in the total. The test
  uses speaker 0. Keep attribution with samples.
- [Pitput](https://huggingface.co/useless-ai/pitput) was screened out
  because its card restricts redistribution and commercial use. No Pitput
  audio or weights are included.

## Reproduce on macOS

Use Python 3.13, FFmpeg on PATH and an isolated environment. Run from the
repository root. The fetch action uses pinned public revisions, takes no
user text and downloads about 269 MB. Kokoro setup adds about 121 MB.
The regular Agent Voice install does not require any alternative model.

```sh
D=$(mktemp -d)
export AGENT_VOICE_HOME="$D/home" AGENT_VOICE_MODEL_DIR="$D/models"
export HF_HOME="$D/hf" PYTHONPATH="$PWD/src"
unset AGENT_VOICE_REMOTE_URL AGENT_VOICE_RECORDING_DIR AGENT_VOICE_SERVICE_URL
uv venv --python 3.13 "$D/env"
P="$D/env/bin/python"
uv pip install --python "$P" . ptts==0.10.2 supertonic==1.3.1 \
  renikud-onnx==0.1.1 soundfile==0.14.0 onnxruntime==1.32.0
"$P" -m agent_voice setup
"$P" benchmarks/audition.py "$D" --fetch
"$P" benchmarks/audition.py "$D" > "$D/timings.jsonl"
"$P" benchmarks/audition.py "$D" --match-only
```

Natural WAVs appear in `$D/clips` and both speeds in `$D/listen`. The
numbers 1, 2 and 3 correspond to the prompts in [audition.py](audition.py).
Some models sample noise so separate runs can differ. Do not use elapsed
time, ASR edits or a single speaker's performance as a naturalness score.
