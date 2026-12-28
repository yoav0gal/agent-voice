---
name: create-speech-recording-desktop
description: Create and embed a speech recording in ChatGPT Desktop (Codex), Antigravity App, OpenCode Desktop, or T3 Code.
---

# Create Speech Recording Desktop

Agent Voice works best in English. For another supported language, choose a
matching voice with `agent-voice voices` and pass `--voice` and `--lang`.

## Prepare

Set `RESPONSE_AS_TEXT` to the text's spoken form.

- Use speech-ready plain text, not serialized text. Convert literal `\n`, `\r`,
  `\t`, `&#x20;`, `&#32;`, and `&nbsp;` to normal spacing. To discuss one
  intentionally, write its spoken form, such as "backslash n".

- For supplied text, preserve every word and punctuation mark in order while
  translating presentation syntax into speech.
- For a requested summary or explanation, write natural speech with the same
  meaning.
- For tables, state the headers once and read each row as labeled values.

## Record

```sh
agent-voice speak "$RESPONSE_AS_TEXT" --wait
```

For long text, create a unique file in the system temporary directory. The
operating system handles cleanup.

```sh
agent-voice speak --label "$LABEL" --wait < "$RESPONSE_AS_TEXT_FILE"
```

On T3 Code, use `agent-voice speak --t3 --label "$LABEL"` once with text
on stdin and follow the T3 delivery reference. The configured bilingual
pilot selects the English and Hebrew voices automatically. On OpenCode
Desktop, omit `--wait`. On Antigravity App, follow the special
[recording and delivery instructions](references/delivery/antigravity.md).

Set `LABEL` to a short subject. For an exact requested filename, replace
`--label "$LABEL"` with `--output "$PATH"`.

Use the matching delivery reference. For speaker playback, add `-p`; continue
after the result reports `playback.state: "started"`. Add
`--play-after SECONDS` to schedule it without blocking.

## Deliver

Use the first matching delivery reference:

- Antigravity App: [antigravity.md](references/delivery/antigravity.md)
- OpenCode Desktop: [opencode-desktop.md](references/delivery/opencode-desktop.md)
- T3 Code: [t3-code.md](references/delivery/t3-code.md)
- Other (ChatGPT Desktop, formerly Codex): [default.md](references/delivery/default.md)

## Remote delivery

For T3 Code, follow the T3 reference above. In other apps, when
`AGENT_VOICE_REMOTE_URL` is configured, use asynchronous `speak`
without `--wait`, local output options or speaker playback. Never print the
token. A receipt with state `accepted` is enough to deliver the link.
For an HTTPS `delivery.browser_url`, put [Listen](URL) above the response.
Omit machine paths, loopback links and desktop controls for remote listeners.
If there is no usable HTTPS link for a remote listener, mention that audio is
unavailable and proceed with the text. Do not poll, retry or start another
generation on failure.

## Setup

If the command is unavailable:

```sh
uv tool install agent-voice
agent-voice setup
```

## Resources

- CLI help: `agent-voice --help`
- Source and docs: [Agent Voice on GitHub](https://github.com/yoav0gal/agent-voice)
