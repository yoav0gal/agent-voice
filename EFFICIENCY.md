# Agent Voice performance review

## What the working branch delivers

The measurements compare development snapshots of 0.11.0. The reference
(`87e4d23`) already includes the private gateway and bilingual pilot.
The lab includes the later delivery and worker changes. These local hashes
identify historical runs and may be absent from a release checkout. The
comparison with published 0.10.0 is in [PERFORMANCE.md](PERFORMANCE.md).

A desktop spoken reply starts with the existing skill. It prepares the
spoken text, submits once on standard input and keeps the written answer
under the player. All six recording and spoken-response skills have
delivery guidance for remote requests. The controls variants keep local
playback actions on the local host. The desktop variants add T3 delivery.

1. The regular CLI keeps local generation available. On a configured Mac,
   `agent-voice speak --t3` delegates to the private pilot client. An explicit
   remote origin or an isolated home bypasses that profile. Use `--local`
   on the full CLI to force local synthesis.
2. The client authenticates to the mini over private HTTPS. The gateway
   accepts recording jobs and cancellation. Local service lifecycle controls
   stay on loopback. The private viewer and gateway use separate origins.
3. The mini reads the text in short windows. Latin letters select the English
   voice, Hebrew selects Noa. Digits and punctuation follow nearby text.
   ReNikud supplies Hebrew pronunciation. Toby uses Phonon 31M Q8, one of
   42 styles sharing weights. Noa uses Piper. The pilot groups same-engine
   work and restores the original order. Natural speech gets pitch-preserving
   tempo adjustment to 1.5×. Kokoro Heart remains available for local use.
4. A short completed MP3 can travel inside the HTML player, so a phone can
   replay it without a shared filesystem or another call to the mini.
   The MacBook-to-mini test returned identical audio on both hosts, and
   the user confirmed the HTML-only player works on the phone. The lab
   requests one HTML player by default. Native audio is a fallback.
5. Automatic copying waits up to two seconds after submission. The current
   limit is 12 MiB and explicit recovery can wait up to 120 seconds.
   A longer request can fall back to a private stream or HTTPS player.
   A busy or unavailable gateway must never trigger duplicate local synthesis.
   A private link can replay a completed file, including byte ranges. When
   audio is evicted, the mini can synthesize it again from the saved recipe.
   Reproduction may vary with model changes. Anyone with the private link
   and network access can retrieve that narration. Embedded copies in chat
   survive deletion of the original file.

### Original performance work

On the M4, the original local Kokoro 1.5× comparison improved median first
PCM from 4.20 to 0.87 seconds for six warm short replies. A runtime upgrade
accounted for most of that gain. Adaptive chunks and a fair inference queue
helped longer replies, short openings and overlapping work. A 31-second
stall test showed one synthesis per request. [Original measurements](PERFORMANCE.md)
cover 2×, quality checks, CPU, stalls and limitations. The separate
[voice auditions](benchmarks/AUDITION.md) compare engines. These numbers
cannot predict time to audible speech or be compounded with the results below.

## Efficiency branch measurements

The following [isolated measurements](benchmarks/results/efficiency.json)
compare `87e4d23` with `3db1779` on the same 16 GB M4, Python 3.13.13.
The client cases use synthetic responses without model inference or network
access. They include process startup and exit. The Mac profile case exercises
the launcher, a second Python process and a 36,000-byte inline fixture.
Timings are medians of nine trials after one initial run. CPU means include
the initial run. Memory is peak RSS for a process, never a sum across hosts.

| Work measured | Reference | Lab |
|---|---:|---:|
| Mac profile command and HTML preparation | 360 ms | 228 ms |
| Mac profile command mean CPU time | 314 ms | 180 ms |
| Mac profile peak child RSS | 42.4 MiB | 26.1 MiB |
| Explicit remote CLI with stream receipt | 215 ms | 108 ms |
| Replay cache maintenance after saving one file, 2,000 entries | 41.5 ms | 0.0065 ms |
| Cache startup with 2,000 entries, single run | 44 ms | 31 ms |
| 24 MiB PCM fixture to WAV, peak process RSS | 242.5 MiB | 74.1 MiB |
| Same fixture, CPU time | 84.9 ms | 59.3 ms |
| Same fixture, elapsed time | 85.3 ms | 60.3 ms |

- The full CLI now loads model metadata without NumPy, miniaudio or the
  local engine. That helps every explicit remote request and avoids loading
  the audio runtime twice when the profile forwards a T3 request.
- The gateway rebuilds its size and recency index once on startup. Updates
  touch the current file and any evictions. This assumes the existing single
  writer lock and a dedicated directory. The small index stays in memory.
  The 256 MiB audio and 10,000 recipe limits remain. At recipe capacity new
  submissions are refused so old replay links survive.
- Gateway and local background encoding convert bounded blocks. The 24 MiB
  case is deliberately a stress test at the remote PCM limit. It exercises
  a generated ramp and the real WAV path, with three fresh processes per
  build. Output hashes match. Separate tests cover every signed 16-bit value,
  irregular chunk boundaries, an existing local sidecar, WAV and MP3.
  The claim is about peak processing memory. Live readers still need buffered
  PCM and compressed formats still use FFmpeg.

## Installation size and trade-offs

The full CLI environment on this mini occupies about 228 MiB by `du`, before
model weights. The pilot client archive was already about 14 KiB. The new
`--client-only` installation exposes the usual `agent-voice speak --t3`
command without adding the full CLI environment on a fresh remote-only Mac.
It needs a Python installation and private profile. Keep the full installation
on machines that also need local generation, controls or offline use.

The English engine and all styles occupy about 73 MiB. Hebrew adds about
93 MiB. The lean setup therefore uses about 166 MiB of assets. Installing
Kokoro adds 115 MiB. This mini also holds about 101 MiB of retired Supertonic
assets for historical replay. No existing assets or personal recordings were
removed. These sizes exclude the Python environment, chat copies and caches.

## Reproduce on macOS

Run from this checkout with the same Python environment for each side.
The four overhead cases do not contact a service. For the profile case,
use a Mac. The last step uses private temporary homes, synthetic text and a
loopback HTTPS fixture. It needs the preinstalled Phonon and Piper models.

```sh
work=$(mktemp -d)
# With only a release checkout, measure the current implementation.
# To also profile the earlier pilot, set BASE_REF to that trusted local revision.
if [ -n "${BASE_REF:-}" ]; then
  git archive "$BASE_REF" src tools/build_pilot_client.py | tar -x -C "$work"
fi
py="$HOME/Library/Application Support/Agent Voice Pilot/env/bin/python"
models="$HOME/Library/Application Support/Agent Voice Pilot/data/models"
for source in "$work" "$PWD"; do
  [ -d "$source/src" ] || continue
  for test in cli pilot cache encode encode encode; do
    PYTHONPATH="$source/src" "$py" tools/measure_overhead.py "$test"
  done
  "$py" "$source/tools/build_pilot_client.py" "$work/client.pyz"
  PYTHONPATH="$source/src" "$py" tools/verify_remote.py --models "$models" --inline-client "$work/client.pyz"
done
```

With a built wheel, run the tests in a fresh environment so the optional
pilot dependencies and package resources are exercised together.

```sh
uv build --wheel --out-dir dist/lab/wheel
uv run --no-project --python 3.13 --with dist/lab/wheel/*.whl --with-requirements tools/pilot-requirements.txt --with pytest python -m pytest -q
uv run --frozen ruff check src tests tools benchmarks .github/scripts
```

## One copy of the T3 recording

The lab incorporates the streaming and cache ideas from Gemini's
`278cf7e` experiment with a smaller writer and no special test execution
path. The regular pilot request now asks for HTML only. The client
writes base64 from short HTTPS reads into a private temporary file and
publishes the page atomically once complete. Native MP3 delivery decodes
that page locally on request. It never sends the text again. The client
archive is now 16,935 bytes before the launcher and settings.

[Seven-run median measurements](benchmarks/results/t3-handoff.json)
use generated byte sequences, simulated HTTPS reads and temporary homes.
Peak heap is the Python allocation traced during handoff only. It excludes
the transport, model, T3 render and browser memory.

| Clip | Saved files, before → HTML only | Peak heap, before → HTML only | Time, before → HTML only |
|---|---:|---:|---:|
| 32 KiB | 76 → 44 KiB | 144 → 86 KiB | 2.32 → 1.72 ms |
| 128 KiB | 300 → 172 KiB | 528 → 87 KiB | 2.87 → 1.84 ms |
| 512 KiB | 1,196 → 684 KiB | 2,063 → 86 KiB | 6.32 → 3.02 ms |

The disk savings per clip are about 42–43%. Additional savings come
from earlier eviction. The new 8 MiB limit kept 11 of 64 maximum-size
players, compared with 64 previously. The original rendered inline players
remain self-contained. Unrendered pages and native attachments referring
to evicted local files can expire. Direct requests for both files still
work, but measured about 0.8 ms slower on 32 KiB clips.

The packaged client also reconstructed an existing 78,812-byte bilingual
test recording exactly from its HTML. T3 preview at 390 and 728 pixels
reported no console errors. This was an isolated replay test with a
simulated transfer. The live MacBook and phone still use the earlier build.

Run `PYTHONPATH=src python benchmarks/t3_handoff.py --json` in a checkout
to measure the current dual-file and HTML-only modes. Supply
`--baseline-ref` to compare with a trusted earlier pilot checkout.
The integrated package raises the per-recording ceiling from 512 KiB
to 12 MiB. The release candidate reserves space for two concurrent handoffs above the usual 8 MiB budget. Update the staged zipapp
before switching a profile to the new CLI. On a generation host with a
custom launcher, route the new `audio` command to the zipapp alongside
`speak`, `embed` and `cancel`.

### Ideas to evaluate separately

- Compare speech encoding rates in a blind listening test with sibilants,
  Hebrew names and mixed language at 1.5×. The current experiment preserves
  the encoded audio. A lower bitrate could fit longer replies inside the
  inline limit, but it can degrade those sounds.
- Measure how much of a T3 turn is spent passing the same HTML to preview
  and render. An API that reuses a verified attachment could help without
  weakening preview checks.

## Bilingual synthesis

My recommendation for the next Mac mini pilot is **parallel without
compiled graphs**. It improves repeated bilingual work while using the
existing assets. Keep the current installation until a listening test
checks rhythm, especially very short introductions before a language
switch. The lab still defaults to the original single engine.

The [integrated results](benchmarks/results/bilingual-lab.json) use the
same M4 mini, CPU models, voices, synthetic texts and 1.5× tempo. Runs were
serial. The independent [compiled worker experiment](benchmarks/PILOT_RUNTIME.md)
used a different sequence and seven warm renders. Its memory numbers
depend on earlier prompts, especially long Hebrew paragraphs.

### User-facing handoff

The stopwatch starts when launching the regular CLI and stops when the
complete HTML and its receipt are available. It includes a real packaged
client, private test TLS on loopback, synthesis, encoding and download.
It excludes server startup, agent steps, network transit between devices,
T3 render, the click and sound at the speaker. Every request in this
comparison produced one recipe and an inline player. Decoding the inline
MP3 matched the replay download. Range reads matched the same bytes.

| Case | Reference | Lab single | Lab parallel | Parallel with disk cache |
|---|---:|---:|---:|---:|
| First English | 1,013 ms | 761 ms | 876 ms | 759 ms |
| Warm English | 547 ms | 438 ms | 411 ms | 405 ms |
| First mixed after English | 1,013 ms | 862 ms | 877 ms | 702 ms |
| Repeated mixed | 775 ms | 646 ms | 409 ms | 403 ms |
| 115 words in English | 1,417 ms | 1,297 ms | 1,308 ms | 1,277 ms |

Warm English is a median of six calls across three short texts. Other
rows are individual observations. The parallel profile saves 25% on
warm English against the reference. The single profile already saves
20%. The disk cache helped the first Hebrew load in this sequence and
costs about 93 MB, with little evidence of a warm benefit.

The separate HTTPS streaming check at 2× exercised English voices,
Hebrew, mixed speech, 115 words overlapping a nine-word request and
cancellation. Neither overlapping response exhausted its buffered PCM
at the test reader. Cancellation took 146 ms, removed the cancelled
recipe and preserved replay of the other job. This cannot establish
gapless playback on a phone.

### Engine and memory

Five warm renders per case, in table order, without compiled graphs.
Times are medians. Peak physical footprint is sampled every 10 ms across
the harness and engine processes, including the initial render. CPU
includes finished FFmpeg children. The harness omits the HTTP server,
model inventory, network buffers and playback. The gateway-only RSS in
`verify_remote.py` excludes workers and should never be used for this
comparison.

| Case | First PCM, reference → parallel | Completion, reference → parallel | CPU seconds | Peak MB | MB retained |
|---|---:|---:|---:|---:|---:|
| English, 3.4 s | 162 → 160 ms | 162 → 160 ms | 0.435 → 0.310 | 321 → 360 | 321 → 360 |
| Mixed, 8 s | 547 → 196 ms | 547 → 253 ms | 1.528 → 1.342 | 436 → 583 | 436 → 478 |
| Mixed, 26 s | 721 → 175 ms | 2,350 → 831 ms | 6.109 → 4.491 | 516 → 605 | 516 → 493 |

A separate parallel run retained 470 MB after mixed speech, then 56 MB
after the 60-second idle timeout. It used 0.0003 CPU seconds over the
following second. The lean profile held 276 MB after long mixed speech
with a 438 MB peak and 1.042 s render time. Short English slowed to
237 ms. Reserve lean for systems under memory pressure.

In the saved cold samples, English duration was identical, with a maximum
absolute float difference below 0.0000004. All six samples were finite
and none reached full scale. The longest internal interval below 0.003
amplitude in the long mixed sample was 436 ms before and 457 ms after.
Normal Hebrew synthesis varies between runs. The no-noise Piper test
compares the compiled and original graph exactly. Listening and real
click-to-audio timings remain outstanding for this lab build.

### Reproduce the worker comparison

Use the previous macOS setup for `work`, `py` and `models`. The engine
benchmark automatically selects workers when the tested tree includes
them. The HTTPS test uses the same gateway selection as the executable.
These commands use scratch data, read the installed model assets and
leave the running gateway alone.

```sh
export HF_HUB_OFFLINE=1 AGENT_VOICE_HOME="$work/scratch"
unset AGENT_VOICE_PILOT_RUNTIME AGENT_VOICE_PILOT_COMPILE
for source in "$work" "$PWD"; do
  [ -d "$source/src" ] || continue
  PYTHONPATH="$source/src" "$py" benchmarks/pilot_runtime.py "$models" --only en,mixed,long --rounds 5
done
export PYTHONPATH="$PWD/src"
AGENT_VOICE_PILOT_RUNTIME=lean "$py" benchmarks/pilot_runtime.py "$models" --only en,mixed,long --rounds 5
"$py" benchmarks/pilot_runtime.py "$models" --only mixed --rounds 5 --idle 60
"$py" tools/build_pilot_client.py "$work/client.pyz"
export AGENT_VOICE_PILOT_RUNTIME=parallel
for cache in 0 1; do
  AGENT_VOICE_PILOT_COMPILE="$cache" "$py" tools/verify_remote.py --models "$models" --inline-client "$work/client.pyz"
done
"$py" tools/verify_remote.py --models "$models" --pilot
```

For the optional real-graph test, set `AGENT_VOICE_PILOT_TEST_MODELS`
to the verified model directory when running the wheel tests.

## 0.11.0 release checks

The integrated candidate was exercised across a MacBook Pro and the M4
mini through an isolated HTTPS gateway over an SSH tunnel. The temporary
MacBook profile ran the candidate CLI and model-free client. The two hosts
agreed on audio hashes for bilingual Toby/Noa, Heart, Hebrew Noa and a
roughly three-minute bilingual recording. Full downloads and byte ranges
matched. The 1,577,564-byte long file started as a stream. Recovery used
the existing ID. The MP3 extracted from the HTML matched byte for byte.

On the MacBook, all four played, paused, sought and replayed offline in
muted Chromium. The long recording played through at 4× without a reported
stall. The MacBook T3 thread accepted short HTML strings but disallowed
file paths. It could not accept the long page as a string. Use native
audio there. A full-access T3 preview on the mini loaded a separate
767-word, roughly 150-second self-contained player with its orange mark.

The [automated playback check](tools/verify_playback.py) tested that
767-word case at 360, 390 and 728 pixels. Chromium used the native play
control. WebKit decoded, sought and replayed via its media API. Native taps
in headless WebKit did not start playback. These tests cover neither
physical phone playback nor audible timing. They ran with test certificates
and isolated data, without switching the live deployment.
