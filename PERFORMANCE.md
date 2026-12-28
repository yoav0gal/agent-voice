# Agent Voice delivery checks

On this M4 mini, warm short replies reached the first local PCM samples
**79% sooner at 1.5× and 80% sooner at 2×**. That clears the provisional
halving target at the generator. Audible latency, perceived quality, visible
chat text and player paint still need a receiving-device test.

Keep Kokoro int8, `af_heart`, natural synthesis and pitch-preserving FFmpeg
tempo adjustment. Use the private gateway for shared generation only after
checking the intended clients. Keep local mode as the default. This branch keeps the existing player and does not add Hermes integration.

## Measured results

The mini had 16 GB of memory, ten logical cores and Low Power Mode enabled.
The baseline was an isolated reconstruction of the installed Agent Voice
0.10.0 source (`dfadf89`, ONNX Runtime 1.30.0). The candidate used 1.32.0.
Both ran on Python 3.11.15. Heavy runs were serialized. Other workloads
remained active. One-minute load averages ranged from 2.62 to 5.78 before
and 2.51 to 3.47 after. These are small-sample measurements on one machine.

Times below are seconds from CLI launch. Each pair gives **before → after**.
Warm short rows are medians of six requests at each speed. Other rows are
single observations. The [raw delivery data](benchmarks/results/delivery.csv)
also include the original lockfile (`baseline`) and updated runtime alone
(`updated-base`). Use `mini-before` and `final` for the main comparison.

| Input | Receipt | HTML fetched | First PCM | Complete |
|---|---:|---:|---:|---:|
| Cold 15 words, 1.5× | 7.77 → 0.19 | 7.78 → 0.20 | 7.74 → 2.28 | 7.78 → 2.31 |
| Warm 9–17 words, 1.5× | 4.22 → 0.18 | 4.23 → 0.19 | 4.20 → 0.87 | 4.23 → 0.91 |
| Warm 9–17 words, 2× | 4.48 → 0.18 | 4.48 → 0.18 | 4.45 → 0.87 | 4.48 → 0.90 |
| 115 words, 1.5× | 19.01 → 0.19 | 19.01 → 0.19 | 18.99 → 0.91 | 26.06 → 5.53 |
| 230 words, 1.5× | 17.77 → 0.19 | 17.77 → 0.19 | 17.74 → 0.94 | 49.81 → 10.88 |
| 115 words, 2× | 18.35 → 0.18 | 18.36 → 0.18 | 18.32 → 0.91 | 25.59 → 5.52 |
| 230 words, 2× | 19.04 → 0.19 | 19.04 → 0.19 | 19.01 → 0.93 | 50.41 → 10.88 |

The prior busy M3 Pro result for 125 words (11.3 seconds to stream and 17.5
to finish) used different hardware and text. It was excluded from speedup
calculations. Both playback rates above ran on the mini.

### What changed the timings

- The runtime upgrade accounts for most of the short-reply gain. On the
  original lockfile (1.27), warm short first PCM was 4.15 and 4.19 seconds.
  On the original code with 1.32 it was 0.96 and 0.92 seconds. The same
  15-word engine call on alternating 1.27 and 1.32 environments took
  3.80/4.28 and 0.78/0.76 seconds respectively with default thread settings.
- For an installation already using 1.32, the main benefits are earlier
  receipts and the first chunk of a longer reply. At 2×, 115 words on old
  code with 1.32 took 3.89 seconds to return and 3.86 to first PCM. Completion
  was slightly faster than the candidate at 5.28 seconds. Smaller chunks
  reduce queue delay and retained memory at a cost to long-job throughput.
- In the [final engine run](benchmarks/results/engine.json), model load took
  565 ms. At 2× the warm engine alone returned the first chunk in 742 ms
  for 14 words, 825 ms for 45 words starting with “Done.” and 830 ms for
  117 words. See the [CPU, Core ML and alternative trials](benchmarks/README.md).
- A [clean Python 3.13 installation](benchmarks/results/startup.json) starting
  both service and viewer on demand returned a T3 receipt in 0.75 seconds,
  fetched HTML by 0.77 and delivered the first 2 KiB of PCM by 2.29.
  The warm repeat took 0.24, 0.24 and 0.93 seconds. Both used 15 words at 2×.
- Desktop T3 delivery takes one spoken-text submission and one render call.
  The CLI prepares the existing embed, removing a reference lookup and
  manual HTML assembly. The embed contains links and a label. The agent
  still supplies the narration on stdin and the complete written reply
  under the recording. These are workflow steps, not measured chat latency.

### Continuity and sound

The 230-word baseline needed an estimated 3.27 seconds of extra buffering at
1.5× and 7.95 at 2×. The candidate showed zero estimated deficit across the
measured streams. It combines very short openings with more speech and sizes
later chunks using observed synthesis time. Timing can change the joins.

The 15-word MP3s were byte-identical to the mini baseline at each speed.
[Offline transcription](benchmarks/results/quality.json) had zero word edits
on those samples. For 115 words, edits went from 1 to 1 at 1.5× and 4 to 2
at 2×. The longest internal quiet interval (20 ms frames below −45 dBFS RMS)
went from 380 to 420 ms and 300 to 300 ms respectively. Long recordings grew
from 21.73 to 23.11 seconds and 16.28 to 17.33 seconds. Listen for extra
pauses and prosody changes before release. Neither transcription nor buffer
accounting establishes perceptual parity.

### Private delivery and failure cases

[HTTPS test results](benchmarks/results/https.json) came from different
processes and data homes on one mini, using a temporary TLS certificate and
loopback. The gateway preloaded in 0.69 seconds. At 2×, three warm short
requests had median receipt, HTML fetch, first PCM and complete-file fetch
times of 0.177, 0.180, 0.866 and 0.897 seconds. Median stream GET to the first
packet with signal was 0.686 seconds. This excludes any click, rendering,
network between hosts, decoding, output buffer or speaker delay.

- A 9-word job submitted 350 ms into a 115-word job reached first PCM in
  1.07 seconds, completing in 1.83 while the long job took 5.94. Neither
  stream had an estimated deficit. A separate cancellation returned in
  0.18 seconds and removed the recipe. Active inference stops between chunks.
- During a 31-second synthetic engine stall, the two local T3 receipts took
  0.19 and 0.18 seconds. Each submission generated once. Tests also cover
  ambiguous timeouts, slow or paused readers, invalid requests, queue
  saturation, cancellation, byte ranges and replay after eviction and restart.
- The five HTTPS cases used 257,212 bytes of encoded audio, 1,467 bytes of
  plaintext recipes and 7,855 bytes of client embed HTML. The gateway keeps
  up to 256 MiB of encoded audio, 10,000 recipes and eight outstanding jobs
  with up to 24 MiB PCM each. Temporary encoding copies add memory. With a
  full recipe store it declines new jobs. Evicted audio needs a working
  model to regenerate and can sound different after an upgrade. Protect
  recipe files and opaque links. See the [gateway instructions](README.md#generate-on-one-computer-and-listen-on-another).

### Resource cost

Warm short server CPU seconds fell from 9.87 to 2.50 at 1.5× and 10.08 to
2.49 at 2×. At 2×, 230 words used 96.72 versus 39.38 CPU seconds. Peak and
one-second idle RSS went from about 1,344 MiB to 734 MiB in the delivery run.
The separate engine corpus reached 874 MiB. These are observations, not caps.
Disabling the CPU arena or requesting shrinkage reached 2,172 and 1,547 MiB
in trials. A 240-phoneme target with a short-tail allowance was more effective.
With six threads, disabling spinning cut CPU from 18.5 to 11.3 seconds over
five calls at similar elapsed time. Eight threads took 3.04 seconds versus
3.29 with six but used 12.52 CPU seconds. Six leaves more room for other work.

The wheel was about 436 KiB. The clean environment with runtime dependencies
occupied 225 MiB before first use and 232 MiB after verification. The installed
mini environment measured 222 MiB with a different Python version. Model and
voice files add 115 MiB on the generator. A remote client needs the CLI and
its dependencies but no model assets. A listener only needs the private link.


## Reproduce locally

Use synthetic text and an empty data home. Run these commands sequentially.
Use Python 3.11 on macOS arm64 to reproduce the mini comparison. The old
source comes from a Git archive. The same interpreter, model files and inputs
are used throughout. The mini baseline was run using a fresh environment with
the installed 0.10.0 dependencies, including ONNX Runtime 1.30.0. The commands
below use the [mini dependency snapshot](benchmarks/mini-0.10.0.txt) for
1.30.0 and the frozen development dependencies for the 1.27.0 versus 1.32.0
runtime comparison.

```sh
uv sync --frozen --python 3.11
uv run --frozen ruff check src tests tools benchmarks .github/scripts
uv run --frozen pytest -q
D=$(mktemp -d)
export AGENT_VOICE_HOME="$D/home" AGENT_VOICE_MODEL_DIR="$D/models"
unset AGENT_VOICE_REMOTE_URL AGENT_VOICE_RECORDING_DIR AGENT_VOICE_SERVICE_URL
.venv/bin/agent-voice setup
mkdir "$D/base"
git archive dfadf89 src | tar -xf - -C "$D/base"
uv pip freeze --python .venv/bin/python | grep -Ev '^(-e|agent-voice|onnxruntime)' > "$D/other.txt"
for ver in 1.27.0 1.30.0; do
  uv venv --python 3.11 "$D/v-$ver"
  deps="$D/other.txt"
  if [ "$ver" = 1.30.0 ]; then deps=benchmarks/mini-0.10.0.txt; fi
  uv pip install --python "$D/v-$ver/bin/python" -r "$deps" "onnxruntime==$ver"
  PYTHONPATH="$D/base/src" "$D/v-$ver/bin/python" tools/measure_delivery.py \
    --models "$D/models" --samples "$D/before-$ver" > "$D/before-$ver.log"
done
PYTHONPATH="$D/base/src" .venv/bin/python tools/measure_delivery.py \
  --models "$D/models" --samples "$D/runtime-only" > "$D/runtime-only.log"
PYTHONPATH="$PWD/src" .venv/bin/python tools/measure_delivery.py \
  --models "$D/models" --samples "$D/after" > "$D/after.log"
.venv/bin/python tools/verify_remote.py --models "$D/models"
.venv/bin/python tools/verify_stall.py
uv build --out-dir "$D/pkg"
uv venv --python 3.13 "$D/wheel"
uv pip install --python "$D/wheel/bin/python" "$D"/pkg/*.whl
```

On a Mac with loopback port 18765 free, verify the clean install in an
isolated home. This test starts and stops a private service. The viewer
belongs to the test home. On Linux and Windows the package script also tests
desktop registration, so use a disposable CI environment on those platforms.

```sh
export AGENT_VOICE_HOME="$D/wheel-home" RUNNER_TEMP="$D/wheel-home"
"$D/wheel/bin/python" .github/scripts/verify_package.py "$D/wheel/bin/agent-voice"
"$D/wheel/bin/agent-voice" viewer stop --json
```

The delivery harness launches a fresh CLI for each reply. A viewer and speech
service are already listening on ephemeral loopback ports. The first request
includes model load. Each speed has six warm short requests (three phrases
repeated twice) and one request each for 115 and 230 words. The long sample opens
with “Yes.” to exercise the short-first-sentence case. Look for JSON lines
starting with `{` in the logs.

- `receipt` runs from CLI launch through process exit and receipt parsing.
  `page` includes fetching the player HTML. Chat model writing, tool dispatch
  and rendering on a receiving device add time outside this measurement.
- `pcm` records the first nonempty local PCM sidecar. `complete` requires
  both CLI exit and a completed recording. The monitor samples every 5 ms.
- `stream_deficit` estimates how much extra startup buffer a perfect consumer
  would need to keep playing at the configured rate. It cannot detect awkward
  prosody, silence within the waveform or browser stalls.
- Server CPU time and RSS include the in-process viewer and monitor. The peak
  is cumulative. The idle reading is taken one second after the last job.
  This excludes the CLI subprocess and FFmpeg.
- The HTTPS check needs OpenSSL with `-addext`. It creates an ephemeral
  certificate, maps a test host to loopback inside a separate client process
  and terminates TLS in the gateway test fixture. It checks the embed,
  transfer, cancellation and byte ranges with no client model files.
  `get_to_signal` ends at the first received PCM packet containing a sample
  above 1% full scale. This is a transport measurement, not speaker output.
- Optional intelligibility check with a local faster-whisper base model and
  a separate Python environment containing faster-whisper.
  Run `python tools/check_samples.py --model "$WHISPER_BASE" "$D/before-1.30.0" "$D/after"`.
  It counts word edits after lowercasing and stripping punctuation. Numerals
  and contractions can score differently. Listen to the files too.

## Receiving-device check

With a test gateway behind an authorized private HTTPS proxy, use independent
client and gateway homes. Submit a short reply with `agent-voice speak --t3`
and open the returned HTTPS player from another computer and a phone. Check
the complete answer stays in the conversation, the generator stays silent,
and the player works before completion. Replay and seek after completion.
Repeat with the long input at both speeds, then start another job and cancel
it using its receipt ID. Restart the test gateway and replay the original
link. Test an offline client and confirm the written response still appears.

For audible timing, capture the receiving screen and speaker output together
using a second device. Mark the reply-ready event, visible text, visible player,
play tap, first audible phoneme and any unintended silence. Record cold and warm
runs separately. Compare the median with the same device, voice, rate, network
and input on the old build. Report any pauses at chunk boundaries separately
from deliberate punctuation pauses.
