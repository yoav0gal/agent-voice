

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/agent-voice-logo-voiceprint-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/brand/agent-voice-logo-voiceprint.svg">
    <img src="assets/brand/agent-voice-logo-voiceprint.svg" alt="Agent Voice logo" width="420">
  </picture>
  <br/>
  <img src="assets/agent-voice-launch.gif" alt="Agent Voice launch video" width="560">
</p>

---

Agent Voice lets AI agents turn replies into replayable speech on your own hardware.

**Version 0.11.0 is in review.** [Release notes](CHANGELOG.md) cover private
generation, [English and Hebrew voices](PILOT.md), T3 playback and the
[performance measurements](EFFICIENCY.md). The public package and skills
commands below install the published versions. To test this branch before
release, use a separate environment as described in the release notes.

AI agents produce useful work, but they still communicate mostly through text.
Every response competes for a developer's visual attention, so valuable work is
often skimmed or missed.

My initial use case was listening alongside the text: text-to-speech for coding
agents such as Codex and Claude Code.

The larger idea is simple: audio should be a first-class medium for agents.

Agent Voice runs locally, uses
[Kokoro-82M](https://huggingface.co/hexgrad/Kokoro-82M), and requires no API
key. English is the best-supported language. The bundled 54-voice catalog also
covers Japanese, Mandarin Chinese, Spanish, French, Hindi, Italian, and
Brazilian Portuguese, though quality varies.

[Listen to the voice catalog](https://rewind.ai/voices/).

## Install and setup

Install the CLI with `uv`:

```sh
uv tool install agent-voice
```

Or with `pipx`:

```sh
pipx install agent-voice
```

Then download the speech model:

```sh
agent-voice setup
```

For setup with terminal playback controls, see
[Terminal playback controls](#terminal-playback-controls).

Test the CLI directly:

```sh
agent-voice speak "Hello from Agent Voice." -p
```

### Choose a skill

> [!NOTE]
> **The skills are starting points. Copy them to customize delivery wording,
> recording defaults, playback behavior, and when audio should be offered.**

Agent Voice provides two skill types:

- **`create-speech-recording`** turns supplied text into audio. Use it to create
  a recording or read something aloud.
- **`spoken-response`** creates the spoken semantic twin of an assistant
  response. It can speak the current response, the previous response, or later
  responses in the thread.

<p align="center">
  <img src="assets/diagrams/skill-choice.png" alt="Choose the Agent Voice desktop, terminal controls, or normal skill variant" width="900">
</p>

#### Choose the variant based on where you run your agent

| Where you use your agent | Recommended variant | What you get |
| --- | --- | --- |
| ChatGPT Desktop (Codex), OpenCode Desktop, Antigravity 2.0, and T3 Code | Use the `-desktop` skills | Embedded native or HTML audio player |
| A terminal | Try `-controls` skills first | Clickable `agent-voice://` playback controls with a web-player fallback |
| Any other setup, or when desktop delivery or terminal controls do not work | Use the normal skills | Portable Markdown links to the web player, media app, and web audio |

> [!NOTE]
> Other apps may also support `-desktop` or `-controls`. If your app is not
> listed, try the matching variant. Use the normal skills if neither works.

> [!TIP]
> Terminal controls should work in many terminals. Depending on your terminal
> and operating system, you may be asked to approve opening `agent-voice://`
> links. If the links are not clickable or do not open, use the normal skills.

> [!TIP]
> Normal and controls delivery is asynchronous by default: it returns live
> links while generation continues. OpenCode Desktop and T3 Code delivery is
> asynchronous too. Other desktop delivery waits for the completed recording,
> so it appears more slowly but provides a better embedded experience. If speed
> matters, use the normal skills in desktop apps too.

#### Normal skills (most portable)

```sh
npx skills add yoav0gal/agent-voice -g --skill create-speech-recording
npx skills add yoav0gal/agent-voice -g --skill spoken-response
```

<p align="center">
  <img src="assets/screenshots/portable-delivery.png" alt="Portable Agent Voice delivery with listening links and a terminal playback command" width="900">
</p>

#### Desktop skills (best experience for desktop app users)

```sh
npx skills add yoav0gal/agent-voice -g --skill create-speech-recording-desktop
npx skills add yoav0gal/agent-voice -g --skill spoken-response-desktop
```

<p align="center">
  <img src="assets/screenshots/desktop-delivery.png" alt="Agent Voice audio embedded natively inside a desktop conversation" width="720">
</p>

#### Controls skills (best experience in supported terminals)

```sh
agent-voice controls install
npx skills add yoav0gal/agent-voice -g --skill create-speech-recording-controls
npx skills add yoav0gal/agent-voice -g --skill spoken-response-controls
```

<p align="center">
  <img src="assets/screenshots/controls-delivery.png" alt="Agent Voice playback controls with a web-player fallback" width="800">
</p>

Remove the handler with `agent-voice controls uninstall`.

## CLI

The CLI provides small primitives that agents can combine. Run
`agent-voice COMMAND --help` for the full options of any command.

| Command | What it does |
| --- | --- |
| `setup` | Download and verify speech model assets. |
| `update` | Upgrade Agent Voice through its `uv` or `pipx` installer. |
| `speak` | Turn text or stdin into a recording. |
| `play` | Play an existing local recording. |
| `voices` | List supported language tags and voices. |
| `models` | List speech models and variants. |
| `config` | View or change persistent defaults. |
| `doctor` | Check that Agent Voice is ready. |
| `service start\|stop` | Manage the background speech service. |
| `viewer start\|stop` | Manage the local recording viewer. |
| `controls install\|uninstall` | Install or remove the `agent-voice://` protocol handler. |
| `serve` | Start the localhost speech API. |
| `gateway` | Accept shared synthesis jobs behind a private HTTPS proxy. |
| `cancel ID` | Cancel a pending gateway submission. |

### Speak

```sh
# Positional text
agent-voice speak "The build is finished."

# Agent output through stdin
printf '%s' "$TEXT" | agent-voice speak --label build-summary

# Use a file for a long spoken response
agent-voice speak --label response < "$RESPONSE_AS_TEXT_FILE"

# Choose the output and delivery
agent-voice speak "Here is your summary." \
  --voice bf_emma --speed 1.2 --format mp3 -p
```

| Option | Purpose |
| --- | --- |
| `-o, --output PATH` | Write to an exact path. |
| `--label TEXT` | Set the managed filename prefix. |
| `--output-dir DIR` | Choose the managed output directory. |
| `-f, --format FORMAT` | Use `wav`, `mp3`, `opus`, or `m4a`. |
| `-v, --voice NAME` | Select a voice. |
| `--lang TAG` | Set the language tag (default: `en-us`). |
| `--speed NUMBER` | Set pitch-preserving playback speed. |
| `-p, --play` | Start local playback after creation, without waiting for it to finish. |
| `--play-after SECONDS` | Schedule local playback after creation, without waiting. |
| `--controls` | Include `agent-voice://` playback control links. |
| `--wait` | Wait for the completed recording instead of returning live links. |
| `--local` | Override the optional remote generator for this request. |
| `--t3` | Prepare the existing T3 embed for direct rendering. |
| `--no-service` | Run the same Agent Voice model inside this command, then unload it. |
| `--model-id ID`, `--variant NAME` | Select a model and build. |

Local `speak` prints one JSON receipt with the absolute recording path, generation
state, audio metadata, playback state (`started` or `scheduled`), and available
delivery links. By default it returns live links while generation continues;
pass `--wait` when the completed file is required before the command returns.

Speech text and the viewer transcript collapse whitespace, literal `\n`, `\r`,
and `\t` escapes, and HTML space entities to spaces. Paragraph breaks are
flattened. Write code and paths in their spoken form when needed; a lowercase
escape in a path such as `C:\new` is also treated as whitespace.

### Configure defaults

```sh
# Show current defaults
agent-voice config

# Set your preferred voice, speed, format, service timeout, and output directory
agent-voice config --voice bf_emma --speed 1.15 --format mp3 \
  --service-timeout 10 --output-dir ./recordings

# Restore built-in defaults
agent-voice config --reset
```

Voice, speed, format, and output directory can be overridden per recording with
`speak`.

Use `AGENT_VOICE_REMOTE_URL` to submit jobs to another machine. The separate
`--viewer-base-url` setting changes local viewer links only. `--reset` clears
saved settings but leaves environment variables in effect.

### Manage the Agent Voice service

By default, `speak` starts the Agent Voice background service when needed. Once
the model weights are loaded, the service keeps them warm between requests to
avoid another cold startup. It stops after 10 idle minutes by default, and each
completed speech request restarts that timer. Automatic startup reuses a running
service without changing its timeout; `service start` uses the saved timeout or
an explicit `--idle-timeout` value.

```sh
agent-voice service start                    # stops after 10 idle minutes
agent-voice service start --idle-timeout 30  # set this process to 30 minutes
agent-voice service stop
```

Use `agent-voice serve` for a foreground service while debugging.

### Discover and diagnose

```sh
agent-voice voices
agent-voice models
agent-voice doctor
agent-voice doctor --json
```

`voices` groups each installed voice under its supported `--lang` tag. Select a
pair with `agent-voice speak --lang TAG --voice VOICE "Text"`.

Use `--json` with `voices`, `models`, `config`, or `doctor` when another tool or
agent will consume the result.

### Play and view recordings

```sh
agent-voice play "/absolute/path/recording.mp3"
agent-voice play "/absolute/path/recording.mp3" --after 10
agent-voice viewer start
agent-voice viewer stop
```

The lightweight viewer starts automatically when needed and serves only local
recordings. It prefers `http://127.0.0.1:8779` and selects a free port if that
port is unavailable. Each managed recording keeps an editable `.txt` source
beside it. At startup and every hour, the viewer removes temporary live-stream
audio older than one hour and owned recordings older than four days and 18
hours; files without Agent Voice source, transcript, and language metadata are
left alone. Opening a player or audio URL regenerates missing audio from its
source with the original language and current voice and speed.

Playback commands return as soon as local playback starts, or immediately with
`scheduled` when a delay is requested; they never wait for the recording to end.

> [!NOTE]
> 🗒️ The viewer is a workaround for agent surfaces that do not support embedded
> audio. I expect native text-to-speech to become common across these platforms,
> which would be a better solution. For now, the viewer keeps playback and the
> written response together in a local page. 🗒️

### Generate on one computer and listen on another

For selectable CPU voices and automatic English and Hebrew switching, see
the [private pilot](PILOT.md).

The optional gateway runs a shared speech service on the generating computer.
Each client sends text and its voice, language, speed, format and label over
HTTPS. The receiving device needs access to the private player URL. It needs
neither the CLI nor a shared folder. Keep the existing viewer route for older
links. Use a **separate private origin** for the gateway.

Install the same build on the client and generator. Generate a random token
once with `python -c 'import secrets; print(secrets.token_urlsafe(36))'` in a
private terminal. Set it as `AGENT_VOICE_REMOTE_TOKEN` in both processes
through your secret manager. Keep it out of URLs, command arguments and
conversation transcripts.

On the generator, choose a private HTTPS origin and a free loopback port.
Configure a private TLS reverse proxy to preserve Host and Authorization and
forward the origin root to that loopback port with response buffering off.
Limit network access to trusted peers. Keep the local speech API, viewer,
playback controls and lifecycle endpoints off this route.

```sh
agent-voice setup
agent-voice gateway --origin https://voice.example:9443 --port 8780
```

On a client, set the matching origin in the agent process. The client needs
no model download. Sending a reply from the generator itself works the same
way.

```sh
export AGENT_VOICE_REMOTE_URL=https://voice.example:9443
printf '%s' 'The recording is ready to share.' | agent-voice speak --t3 --speed 1.5
agent-voice cancel "$RECORDING_ID"  # only for an unfinished submission
agent-voice speak --local 'Use this machine for this request.'
unset AGENT_VOICE_REMOTE_URL         # return to local generation
```

- An `accepted` receipt means the gateway saved the job. Share
  `delivery.browser_url` for playback and replay. The stream URL serves live
  WAV while generating and the encoded file afterward. The audio URL waits
  for the final file and supports byte ranges. Reload the player to seek in
  the completed recording. Anyone with private network access and a link can
  read that recording's narration and audio. Treat these links as sensitive.
- The CLI gives up on submission after two seconds. An ambiguous timeout
  can leave a job running. Send the written answer immediately and avoid
  automatic retries. Busy or offline clients never start local synthesis.
  `--local` selects the existing local workflow for files, speaker playback,
  controls, model overrides and `--wait`. Remote submissions use the gateway's
  model. With `--controls` they return only HTTPS links, so a terminal skill
  cannot accidentally start playback on the generator.
- In T3, `--t3` writes the existing embed to a small cache on the CLI
  computer. Preview and render one HTML player on desktop and phone,
  with the written reply underneath. See the [T3 delivery instructions](skills/spoken-response-desktop/references/delivery/t3-code.md)
  for threads that require a string instead of a path. The [Mac pilot](PILOT.md)
  can embed a completed MP3 up to 12 MiB for replay without a gateway connection.
  Its HTML player includes the orange Agent Voice mark. Native attachments
  use the receiving app’s controls. For an unreachable stream, recover
  the accepted MP3 once with `agent-voice embed "$RECORDING_ID"` on the
  same explicit remote origin, or `agent-voice-pilot embed "$RECORDING_ID"`
  for a Mac pilot profile. This read can wait up to 120 seconds for encoding.
  It sends no speech text. Use the existing private link if the host is
  unavailable, the recording uses another format or the host app rejects
  the attachment.
- The gateway accepts up to eight outstanding jobs, 8,000 characters and
  64 KiB of JSON per request. Live audio is limited to 24 MiB of mono
  24 kHz PCM (about 8 minutes 44 seconds). Split longer narrations.
  Requests exceeding the audio limit are marked `.too-long` to avoid
  repeating failed generation on playback. Split the source into shorter
  recordings. Cancellation stops between inference chunks and invalidates that job's
  link. Disconnecting a listener leaves the recording available for replay.
- The dedicated `remote` directory under the Agent Voice home holds up to
  256 MiB of encoded audio plus temporary in-flight files. Evicted audio is
  regenerated from the original text, voice, speed, language and format with
  the gateway's current model. Protect and back up these plaintext recipes.
  At 10,000 recipes the gateway declines new jobs to preserve existing links.
  To reclaim space, stop the gateway and archive selected recipes and matching
  audio outside the directory. Those links need their recipes restored to work.
  Keep the origin, data directory and model stable across updates.

### Listen through the existing viewer

Use Agent Voice 0.10.0 or newer. Run `agent-voice update` to upgrade an existing
installation. Run Agent Voice on the remote machine and expose its recording viewer through
a private HTTPS reverse proxy, such as Tailscale Serve. Configure one origin:

```sh
agent-voice config --viewer-base-url https://mini.your-tailnet.ts.net:8443
agent-voice viewer start --json
```

The viewer report includes its actual localhost `port` and its `delivery_url`.
Proxy that port, preserving the viewer's root paths. For example, if the report
says port `8779` and HTTPS port `8443` is unused:

```sh
tailscale serve --bg --https=8443 http://127.0.0.1:8779
agent-voice speak --label "Remote update" --wait "The remote recording is ready."
```

Use the returned `delivery.browser_url` as a Listen link in Codex, T3 Code, or
another chat. The browser plays on the device opening the link. Remote file
paths, `agent-voice://` controls, and `--play` target the generating machine.
The skills use the browser link when generation is remote.

The configured origin must use HTTPS, with no credentials, path prefix, query,
or fragment. It controls returned player/audio/stream links and the exact Host
accepted for GET/HEAD requests. The viewer still binds to localhost. Speech
generation and local playback stay on localhost. The proxy must preserve the
original Host header or add `X-Forwarded-For` so proxied requests cannot start
playback on the host's speakers. Tailscale Serve meets this requirement.
Changes to this setting apply to the running
viewer without restarting it.

The setting applies to every recording on that machine, including local chats.

Serve restricts access to your tailnet; the viewer has no separate login. Anyone
allowed to reach this route can read its recordings and narration text. Use a
dedicated private Serve port, not a public Funnel route, and preserve existing
routes. The setting does not configure Tailscale or verify remote access. Check
the player link from your receiving device. If the viewer chooses a new port
after a restart because its usual port is busy, update the proxy target.

Restore localhost delivery with:

```sh
agent-voice config --viewer-base-url default
```

### Local speech API

```sh
agent-voice serve

curl http://127.0.0.1:8765/v1/audio/speech \
  -H 'Content-Type: application/json' \
  -d '{"input":"The task is complete.","voice":"af_heart","response_format":"mp3"}' \
  --output speech.mp3
```

The API binds to localhost. `speak` uses it when available and falls back to
embedded inference.

### Platform limitations

Prebuilt dependencies support macOS arm64/x64, Linux x64, and Windows x64.
The Apple Silicon build requires macOS 14 or later for ONNX Runtime 1.32.
The CPU session uses up to six threads for int8 on machines with eight or
more logical cores. Set `AGENT_VOICE_ORT_THREADS` to a positive integer to
override the automatic choice. See [performance checks](PERFORMANCE.md).
Linux arm64 requires a C build toolchain for miniaudio. On Windows arm64, use
x64 Python under emulation.
