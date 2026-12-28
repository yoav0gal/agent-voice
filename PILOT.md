# Private CPU voice pilot

The pilot is opt-in. The normal Agent Voice CLI, local Kokoro service, desktop
controls and viewer still work independently. Only the synthesis host needs
additional packages or weights. For the listening prompts, model sources and
license terms see [the audition notes](benchmarks/AUDITION.md).

## Try it on the mini

These commands assume the optional client launcher below. On a generation
host use `"$P/env/bin/python" -m agent_voice.pilot` in place of
`agent-voice-pilot` with the environment from the setup section.
Only the generation host has the `models`, `fetch` and `gateway` commands. Use stdin for private text. These examples use
synthetic prompts. For a fair comparison, keep the words and speed constant.

```sh
agent-voice-pilot models
agent-voice-pilot speak --engine phonon --voice everly --speed 1.5 --t3 'Good morning! הרכבת יוצאת בשעה 12:30. Take a seat.'
agent-voice-pilot speak --voice juniper 'The train leaves in ten minutes.'
agent-voice-pilot speak --engine kokoro 'The train leaves in ten minutes.'
agent-voice-pilot speak --voice hadley 'The train leaves in ten minutes.'
agent-voice-pilot speak --engine piper 'הרכבת יוצאת בעוד עשר דקות.'
agent-voice-pilot cancel "$PENDING_ID"
```

The setup below configures Toby at 1.5× on both Macs. Pick a voice per request.
Kokoro uses `af_heart` and Piper uses `noa`. Phonon has 42 English voices
in the pinned catalog (15 US, 15 UK and 12 character voices). Run
`agent-voice-pilot models` for installed selectors. Switching between Phonon
voices reuses the same model. Earlier installations with just Everly and
Juniper can run `agent-voice-pilot fetch phonon` to add the remaining styles.
Supertonic F1 is retired from new requests. Keep existing Supertonic weights
for regenerating old F1 recordings after eviction.

A voice uniquely identifies its engine. This keeps the
existing recording schema and preserves the choice for replay. Never remap a
saved voice to another engine. Give future voices distinct names.

The pilot looks at the written script before generation. In auto mode it
assigns Hebrew to Noa and Latin letters to the selected English voice.
When explicitly choosing Noa in mixed text, English uses Heart if installed,
then Toby or the older Everly style on a Phonon-only English setup.
For consistent English replay, select an English voice and leave language
detection on auto.
Use `--lang en` or `--lang he` to reject text that mixes scripts. Digits
and punctuation follow the preceding words, or the first words at the start.
ReNikud expects unpointed Hebrew, so supplied vowel marks are stripped.
The pilot expands common numbers, clock times, percentages and prices. Spell out
ambiguous names, dates, gendered counts, abbreviations and technical notation.
Latin transliterations are read as English. A change of language changes the
speaker. This is not a multilingual clone of one voice.

## Installation and operations

Keep the pilot in a separate directory with private permissions. From the
checkout, use Python 3.13 on Apple silicon. Install only on machines intended
to generate speech. No model weights are bundled.

```sh
umask 077
P="$HOME/Library/Application Support/Agent Voice Pilot"
export AGENT_VOICE_HOME="$P/data" AGENT_VOICE_MODEL_DIR="$P/data/models"
export HF_HOME="$P/hf" HF_HUB_DISABLE_TELEMETRY=1 HF_HUB_DISABLE_XET=1
mkdir -p "$AGENT_VOICE_HOME"
uv build --wheel --out-dir dist/pilot
uv venv --python 3.13 "$P/env"
uv pip install --python "$P/env/bin/python" dist/pilot/*.whl -r tools/pilot-requirements.txt
"$P/env/bin/python" -m agent_voice.pilot fetch phonon
"$P/env/bin/python" -m agent_voice.pilot fetch piper
"$P/env/bin/python" -m agent_voice.pilot models
"$P/env/bin/agent-voice" config --voice toby --speed 1.5 --format mp3
```

This fresh setup covers Toby, all other Phonon styles and Hebrew Noa.
Add `fetch kokoro` for Heart or use `fetch all` for all current models.
Existing hosts should keep any assets required for replay, including
retired voices. Check the model terms before downloading. Downloads use
pinned revisions. Startup checks the hashes and Python imports. Restart the
pilot after installing additional assets. The gateway runs offline for model
access. It only binds to loopback. Use the private HTTPS proxy instructions
in [the README](README.md#generate-on-one-computer-and-listen-on-another) and a separate port.

For a fresh manual setup, generate a unique random token with at least 32
URL-safe characters. Supply it as AGENT_VOICE_REMOTE_TOKEN to the gateway and
approved clients only. Keep it out of arguments, chat, URLs, logs and git.

```sh
"$P/env/bin/python" -m agent_voice.pilot gateway --origin "$AGENT_VOICE_REMOTE_URL" --port 18780
```

For persistent use, run this gateway under your own process manager.
Keep the gateway, regular local service and recording viewer separate.
For example, route a dedicated private HTTPS port to loopback port 18780
and leave existing viewer links alone. The repository installer does
not create a launch agent, configure a proxy or change network settings.

## MacBook client and T3

Use the existing spoken-response desktop skill or submit directly from the
T3 thread. On either configured Mac the standard command sends the request
to the mini. No model runs on the MacBook.

```sh
agent-voice speak --t3 --label "SR" <<'SPEECH'
The first test passed. הבדיקה הראשונה הצליחה. Should I run the next one?
SPEECH
```

The client sends the text once over private HTTPS. It defaults to Toby at
1.5× and automatic Hebrew switching to Noa. Override with `--voice juniper`
or `--speed 1` on an individual request. A new request never starts local
synthesis when the mini is unavailable.

The pilot only intercepts `speak --t3` on macOS when the private profile
contains an `enable-t3` file. An explicit `AGENT_VOICE_REMOTE_URL` takes
precedence and a custom `AGENT_VOICE_HOME` skips the pilot. Plain
`agent-voice speak` keeps the regular configuration. Use
`agent-voice speak --t3 --local` to force generation on the calling Mac.
The skill submits once, presents the result and keeps the written answer.
It needs no host, voice, credentials or language rules.

- In `inline` mode the receipt's `t3_html_path` points to a self-contained
  player with the MP3. Use the path on the **submitting machine** with
  `html_preview` and then `html_render`. Keep the written answer below the
  recording. When T3 requests a string, pass the generated page between
  tools as described in [T3 delivery](skills/spoken-response-desktop/references/delivery/t3-code.md).
  Offer one player on desktop and phone. Use native MP3 only as a fallback
  or by request.
  The receiver needs access to the T3 conversation, and inline HTML playback
  can work even when the frame cannot connect to the mini. Anyone who can
  read the conversation may retain the audio. Deleting the source recording
  cannot revoke that copy.
- In `stream` mode the frame uses the private stream. Use
  `agent-voice-pilot speak --t3` to request that mode explicitly without
  copying audio into T3. The inline option
  also falls back to this mode if audio isn't available in two seconds or
  the MP3 exceeds 12 MiB. Submission has its own two-second deadline.
- In `link` mode, or when the frame cannot reach the stream, use the existing
  `delivery.browser_url` on a private network peer. The link grants access
  to the recording and narration to anyone on the network who has it. If
  the text needs to go out immediately, send it even when audio fails.
  Never submit a duplicate request after an ambiguous timeout.
- For a portable copy of a pending or long MP3 from an existing receipt, run
  `agent-voice-pilot embed "$RECORDING_ID"` to create an inline player. The
  copy uses one HTTPS read with a two-second connection timeout and a
  120-second overall deadline. It can wait while the original job finishes.
  Regular submissions keep their short deadlines. The client cache keeps
  up to 64 players within an 8 MiB budget including native MP3s. The two newest players can use up to 64 MiB
  together for five minutes to avoid evicting a concurrent handoff.
  Pruning happens on the next cache write. Older rendered HTML players already contain the audio.
  Run `agent-voice-pilot audio "$T3_HTML_PATH"` on a cached inline player
  to recover its exact MP3 locally without a new request. Native
  attachments that reference a cached path may expire when that file is
  evicted. Keep the private player URL for replay. Never send the token,
  a localhost link or a machine-local file path as a download link.

### Provision a MacBook

The pilot uses a trusted SSH alias **only during installation**. Replace
`voice-host` in the examples with that alias. At runtime
the client needs private HTTPS connectivity to the mini and Python 3.9 or
later. Keep the regular Agent Voice command and local configuration intact.

On the mini in this checkout, build and stage the client in the private
pilot directory. Provision `$P/origin` with the private Tailscale HTTPS
origin including any nonstandard port and `$P/token` with the same secret used by the
gateway. Use owner-only files. The installer expects a `.ts.net` origin.

```sh
P="$HOME/Library/Application Support/Agent Voice Pilot"
python3 tools/build_pilot_client.py dist/client.pyz
install -m 600 dist/client.pyz "$P/client.pyz"
```

On the client run `sh tools/install_pilot_client.sh voice-host` from a
trusted copy of the code. The installer refuses to replace an existing
pilot. It installs a separate launcher in ~/.local/bin and keeps the
archive, origin, credential, settings and handoff files under the user's
private Agent Voice Pilot directory. The credential is shared with the
mini, so a credential rotation requires updating both copies. The client
archive contains no weights or credentials. Update it by copying just the
new archive into place over trusted SSH.

### Small install for a new remote-only client

On a fresh Mac without a local Agent Voice installation, run
`sh tools/install_pilot_client.sh --client-only voice-host` instead of the
regular provisioning command. This adds `agent-voice speak --t3` as a shortcut
to the isolated Python archive. The first two arguments must be `speak --t3`.
Local synthesis, local controls, custom homes and alternate gateways require
the full CLI. The installer refuses to shadow an existing Agent Voice command.
No additional virtual environment, model assets or enable marker are needed.
The original `agent-voice-pilot` command remains available.

### Enable the regular T3 command

Update the client archive before enabling the new CLI. The regular command
calls `agent-voice-pilot speak --t3-html` to cache only the player.
Direct callers of `agent-voice-pilot speak --t3-inline` still get both files.
Use matching 0.11.0 builds for the CLI and client archive. Earlier archives
may reject `--t3-html`. On a newly provisioned Mac with this checkout, run the
following in a fresh shell without project-specific Agent Voice variables.

```sh
P="$HOME/Library/Application Support/Agent Voice Pilot"
test -x "$P/launcher" || exit 1
uv build --wheel --out-dir dist/mac-client
uv venv --python 3.13 "$P/cli-env"
uv pip install --python "$P/cli-env/bin/python" dist/mac-client/*.whl
uv pip check --python "$P/cli-env/bin/python"
touch "$P/enable-t3"
printf '%s\n' 'The first test passed.' | "$P/cli-env/bin/agent-voice" speak --t3
```

Check for `backend: remote` and `t3_mode: inline` on a short warm reply.
To use this build by default, put its bin directory first on the agent's
PATH or back up the existing command symlink and point it at the tested
executable. To disable routing, remove only the `enable-t3` marker. To
return to the original build, restore the previous symlink or PATH before
updating the uv tool. The pilot client and recordings remain intact.

The pilot uses the same authenticated submission, cancellation and playback
handlers as the standard gateway. It stores recipes separately in
AGENT_VOICE_HOME/pilot-remote. Cache eviction removes encoded audio above
256 MiB. Up to 10,000 recipes remain for regeneration. At capacity the gateway
refuses new work. Regenerated samples can differ from the original take.
Keep the same model assets installed for replay.

## Checks and limitations

```sh
uv run --frozen pytest -q
uv run --frozen ruff check src tests benchmarks tools .github/scripts
"$P/env/bin/python" tools/verify_remote.py --models "$AGENT_VOICE_MODEL_DIR" --pilot
```

The last command uses isolated client and server homes, an ephemeral TLS
certificate, synthetic prompts and no speakers. It exercises representative voices,
mixed speech, a long reply, T3 handoff, byte ranges, overlap and cancellation.
Run during a quiet interval since it creates its own model instance.

On the M4 mini a clean wheel run at 2× produced first PCM in a median 0.376 s
for three warm short Everly requests, measured from launching the client.
A mixed request after Noa took 0.598 s. The 115-word Everly recording completed
in 1.29 s. These are isolated loopback TLS measurements. They exclude actual
speaker playback and phone network latency. See [the run](benchmarks/results/pilot.jsonl).
The cold flag marks the first request to the server. Later engine changes
can also require loading weights.

The default gateway caches one speech engine at a time. Noa also loads its pronunciation
component. Within each window of up to 180 characters and four phrases the
server groups phrases by engine and restores reading order before streaming.
This trades a little initial buffering for fewer loads. Each completed window
lets another job start or cancellation take effect. Simultaneous long jobs in
different languages can still cause repeated reloads. ReNikud uses its own
default ONNX thread settings. The last engine stays warm while idle, and
native libraries may retain memory after switching. In a separate run through
all models and ten additional mixed prompts, process peak RSS reached 723 MiB.
Check voice changes, pauses, numbers and pronunciation by listening before
choosing a default. Check real phone playback and live seeking separately.

### Experimental gateway settings

The pilot accepts `AGENT_VOICE_PILOT_RUNTIME` on the generation host. Leave
it unset or use `single` for the original behavior. No client setting or
skill change is needed to try a different runtime.

- `parallel` lets the English and Hebrew engines produce speech concurrently.
  Output stays in reading order. A window flushes after 1.5 seconds of audio
  or at its end. Workers exit after 60 seconds without work. A Phonon
  process waits without weights to reduce the next English startup cost.
  This can increase peak memory for short clips.
- `lean` also disables the macOS large allocation cache for English. It
  reduces retained memory at the cost of slower English replies.
- With either worker setting, `AGENT_VOICE_PILOT_COMPILE=1` opts into
  storing about 93 MB of additional Hebrew graphs under `pilot-compiled`.
  The gateway can use verified source models if compilation fails. Turning
  this setting off bypasses existing cached graphs and leaves them on disk.

See [the measurements and isolated test commands](EFFICIENCY.md#bilingual-synthesis).

### Offline playback check

On macOS, build the lightweight client and use the installed pilot environment.
The test generates synthetic speech in temporary homes. It verifies a long
MP3 against replay and saves a self-contained test page. Choose a fresh
output location each time. Use a separate Python environment with Playwright
and Chrome for the muted checks. Omit `--channel chrome` for Playwright's
bundled Chromium. The test opens no personal browser profile.

```sh
scratch=$(mktemp -d)
python3 tools/build_pilot_client.py "$scratch/client.pyz"
"$P/env/bin/python" tools/verify_remote.py --models "$P/data/models" \
  --inline-client "$scratch/client.pyz" --playback-fixture "$scratch/long.html"
python3 tools/verify_playback.py --channel chrome "$scratch/long.html"
```

The check taps or clicks the native play button, verifies elapsed time,
pauses, seeks near the end, waits for completion and replays while offline.
It exercises phone widths and touch input in Chromium. It cannot measure
physical speaker output or mobile T3 permissions. To test the WebKit media
API, run the same check with `--webkit` instead of `--channel chrome`.
The headless WebKit run uses programmatic play and replay because its native
control did not respond to simulated taps.
