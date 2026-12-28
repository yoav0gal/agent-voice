# Engine benchmarks

Use the same Python environment for both source trees. The default comparison
uses the candidate's ONNX Runtime for both. See [delivery measurements](../PERFORMANCE.md)
for the separate runtime comparison, CLI timing, overlap and receiving-device checks.

```sh
uv run --frozen python benchmarks/run_benchmarks.py \
  --compare-ref dfadf89 --variants int8,fp16,full \
  --samples short,short_lead,long --speeds 1.0,1.5,2.0 \
  --include-alternatives --output dist/benchmarks/results.json
```

This macOS/Linux tool uses fresh worker processes, temporary Agent Voice homes
and a timing lock. It caches verified model assets under `dist/benchmarks/cache`.
Use `--model-cache DIR` and `--lock-file PATH` for shared benchmark runs.
Omit `--include-alternatives` and specify `--variants int8` for the smaller run.
The optional alternatives are confined to this tool. Their downloads are
checked against the sizes and SHA-256 digests in [alternatives.py](alternatives.py).

The [corpus](corpus.py) contains 14, 45 and 117 words. The 45-word case opens
with “Done.”. Load and setup run separately. Cold inference means the first
call after loading. Each warm cell below comes from one run. First bytes
measure the first PCM-ready chunk after tempo adjustment. A receiving device
also needs time to download, buffer and start playback. Real-time factor (RTF)
is wall time divided by output duration at the selected speed. A low average
RTF alone cannot establish gap-free playback.

## M4 results during tuning

The mini had 16 GB of RAM, 4 performance cores, 6 efficiency cores and Low
Power Mode enabled. These measurements used Python 3.11.15 and the CPU provider.
The tuning build used the engine at `73f4e7f` with work in progress, before
the final 240-phoneme limit. The delivery report covers the integrated build.

| Engine at 1.5× | Runtime | Assets, MB | Load, ms | Short, ms | Long first / complete, ms | Long CPU, s | Idle / peak RSS, MiB |
|---|---|---:|---:|---:|---:|---:|---:|
| Original int8 | 1.27 | 120.6 | 435 | 3980 | 19663 / 35651 | 72.4 | 871 / 1109 |
| Original int8 | 1.32 | 120.6 | 449 | 780 | 4004 / 7400 | 32.4 | 1294 / 1294 |
| Tuned int8 | 1.32 | 120.6 | 438 | 726 | 817 / 7665 | 28.7 | 1192 / 1192 |
| Tuned fp16 | 1.32 | 205.7 | 589 | 949 | 1095 / 9674 | 55.3 | 1334 / 1334 |
| Tuned full | 1.32 | 353.8 | 550 | 1117 | 1252 / 11552 | 67.3 | 1425 / 1425 |

- On 1.27, a profile attributed 3,307 ms (78%) to `ConvInteger`. On 1.32
  the smallest Kokoro model was also the fastest tested Kokoro model.
- On 1.32, the 45-word reply went from 2,923 to 798 ms to first chunk at
  1.5×. Total generation went from 2,923 to 2,976 ms. The short reply at 2×
  went from 792 to 730 ms. Voice validation took 1.13 ms cold and 0.084 ms warm.
- Core ML trials with MLProgram on all three variants failed at a dynamic
  zero-element slice during inference after 10–21 seconds of compilation.
  Keep the CPU provider on this configuration.

## Smaller engines

The following trials use 1× and ONNX Runtime 1.32. The alternative adapters
return a whole waveform. All times in this table measure completion.

| Engine | Assets, MB | Rate, kHz | Load, ms | Short, ms | Long, ms | Peak RSS, MiB |
|---|---:|---:|---:|---:|---:|---:|
| Kokoro int8 | 120.6 | 24 | 438 | 700 | 7466 | 1192 |
| KittenTTS Nano 0.2 | 23.8 | 24 | 1016 | 465 | 3877 | 659 |
| Piper LJ Speech medium | 63.5 | 22.05 | 1041 | 116 | 1412 | 568 |
| Piper Amy low | 63.1 | 16 | 816 | 87 | 994 | 552 |

Kitten produced unusually long waveforms, 8.0 and 77.85 seconds compared with
about 4.5 and 49–51 seconds for the others. Its adapter needs calibration.
Both Piper voices are English-only and need resampling for 24 kHz streaming.
None of these alternatives reproduces `af_heart`. There was no blind listening
test. Keep Kokoro int8 and consider LJ Speech for a future opt-in speed trial.

The [Kokoro model card](https://huggingface.co/hexgrad/Kokoro-82M) and
[Kitten model card](https://huggingface.co/KittenML/kitten-tts-nano-0.2)
list Apache-2.0. The [LJ Speech card](https://huggingface.co/rhasspy/piper-voices/blob/main/en/en_US/ljspeech/medium/MODEL_CARD)
identifies its dataset as public domain. The [Amy card](https://huggingface.co/rhasspy/piper-voices/blob/main/en/en_US/amy/low/MODEL_CARD)
references a prior voice. Verify rights to the actual Piper weights before
redistributing either voice. No alternative weights ship with Agent Voice.
