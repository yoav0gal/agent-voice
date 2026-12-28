# Parallel speech workers compared with 87e4d23

These are Opus’s initial results for the compiled variant at `41a2ed2`.
[The integrated lab measurements](../EFFICIENCY.md#bilingual-synthesis) cover
all three settings, including the version without a disk cache.

Phonon Toby with Piper Noa, speed 1.5, on the 16 GB M4 mini, 2026-12-28. Same
Python, assets and script for both. Runs were serial. Values are medians of 7 warm
renders. The physical footprint metric adds up the parent and engine workers.
CPU also includes completed FFmpeg processes. The machine
was in normal light use, so treat differences under about 10% as noise.

| Case (audio length) | First audio | Total | CPU | Held memory | Peak memory |
|---|---|---|---|---|---|
| English (3.4 s) | 162 → 160 ms | 162 → 160 ms | 0.44 → 0.31 s | 323 → 339 MB | 323 → 339 MB |
| Hebrew (3.3 s) | 192 → 165 ms | 192 → 165 ms | 0.80 → 0.67 s | 443 → 428 MB | 443 → 537 MB |
| Mixed E/H/E (8 s) | 563 → 193 ms | 563 → 251 ms | 1.57 → 1.35 s | 451 → 459 MB | 451 → 561 MB |
| Long Hebrew (10 s) | 462 → 383 ms | 586 → 488 ms | 2.41 → 2.08 s | 775 → 484 MB | 775 → 765 MB |
| Long mixed (26 s) | 466 → 177 ms | 2.37 → 0.84 s | 6.13 → 4.54 s | 876 → 494 MB | 876 → 604 MB |
| Cold mixed | 965 → 300 ms | 965 → 488 ms | 2.14 → 1.64 s | | |
| Cold English | 285 → 330 ms | 285 → 330 ms | 0.57 → 0.45 s | | |
| Idle for 60 s | | | about 0 | 451 (876 after long text) → 60 MB | |

The mixed, cold mixed and idle rows come from a fresh process per version. The other
rows ran in one process in the order English, Hebrew, mixed, long Hebrew, long mixed,
so held memory builds up down the table. In that order mixed took 796 → 258 ms.

## What changed

- One process per engine, so English and Hebrew stay loaded and render together.
  The old one-hot-model rule reloaded weights but did not save memory: macOS kept
  the freed blocks in its malloc cache.
- Within each window, emit after buffering 1.5 s or reaching the end of the window.
- Workers exit after 60 s idle. One Phonon process with no weights stays on standby.
- Hebrew graphs are saved once in ONNX Runtime's optimized format and memory mapped.
  Piper loads in about 56 ms instead of 282 ms.
- Piper runs without the malloc cache and shrinks its arena after each phrase.
- Phonon uses two threads instead of four. Piper uses six without spinning.

## Quality

No model, voice, precision, step count, text split or tempo filter changed.

- English: same length, largest sample difference 8e-7. Repeat runs at the old
  thread count also differ, by up to 4e-7.
- Hebrew: the compiled Piper graph is bit-identical with sampling noise set to zero.
  ReNikud phonemes were identical on the two texts compared. Normal Piper output is
  random in both versions, so it cannot be compared sample by sample.
- Nobody has done a listening test.

## Costs

- Cold English is about 45 ms slower.
- Peak memory is about 110 MB higher for short mixed text, because both engines run
  at once.
- Compiled graphs use 93 MB in `pilot-compiled` under the data root. They take
  about 0.7 s to build at the first gateway start and 0.3 s to check at later ones.
- `MallocLargeCache` is an undocumented macOS setting. If it stops working, memory
  use rises but audio is unaffected.

## Lean option, off by default

`AGENT_VOICE_PILOT_RUNTIME=lean` also turns off Phonon's malloc cache. Held memory after
long mixed text drops from 494 to 301 MB and peak from 604 to 456 MB. English slows
from 160 to 239 ms, still about 14 times faster than playback.

## Reproduce

See the docstring in `pilot_runtime.py`. Pass `--compile` to try the optional disk cache with the integrated lab. The current code also verifies each graph at load, which can affect cold timings. Use `--idle` only with `--only`: a short
idle limit lets workers exit between cases and distorts the rest.
