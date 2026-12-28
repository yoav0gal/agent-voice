---
name: spoken-response-desktop
description: Read and embed an assistant response aloud in ChatGPT Desktop (Codex), Antigravity App, OpenCode Desktop, or T3 Code.
---

# Spoken Response Desktop

A spoken response reads the assistant response aloud without rewriting it.

## Mode

Choose the mode from the user's request:

- `Single` — create audio for the current response. This is the default.
- `Previous` — create audio for the most recent assistant response and return a
  brief confirmation.
- `Thread` — create audio for the current and later responses until disabled or
  the thread ends.

## Respond

1. Select the response:
   - For `Single` and `Thread`, finalize the current response.
   - For `Previous`, use the most recent assistant response.
2. Set `RESPONSE_AS_TEXT` to a read-aloud copy:

   - **Speech-ready:** use plain text, not serialized text. Convert literal `\n`,
     `\r`, `\t`, `&#x20;`, `&#32;`, and `&nbsp;` to normal spacing. To discuss
     one intentionally, write its spoken form, such as "backslash n".
   - **Fidelity:** preserve wording and order; do not summarize or rephrase.
   - **Non-prose:** translate formatting and read tables naturally. Explain code
     or visuals when useful; otherwise briefly introduce them ("Here is the
     code" or "See the diagram below") and continue.
3. Record first. Submit the text once via stdin. In **T3 Code**, use the
   command below. The CLI chooses the configured synthesis host, voice and
   speed. For other apps follow the delivery instructions below.

   ```sh
   agent-voice speak --t3 --label "SR" <<'SPEECH'
   Replace this line with the read-aloud text.
   SPEECH
   ```

4. Put the recording first and retain the **complete written answer**
   underneath, including code, tables and links. In Previous mode a brief
   confirmation is enough. If speech fails, send the written answer now.
   Mention the failure briefly. Never submit the same text again on a timeout.

## Delivery

**T3 Code.** Follow [T3 delivery](references/delivery/t3-code.md).
Show one inline HTML player for desktop and phone. If the thread requires
the HTML string, pass it directly between tools. Use native MP3 only on
request or when the player fails. Reuse the same recording throughout.

**Other apps.** Omit `--t3`. Follow the instructions for
[OpenCode](references/delivery/opencode-desktop.md) or
[Antigravity](references/delivery/antigravity.md). For a local desktop
attachment add `--wait` and use [default delivery](references/delivery/default.md).
For remote generation, omit `--wait` and share the private HTTPS player link.

For explicitly requested local speaker playback, omit `--t3` and use
`-p` or `--play-after SECONDS`. Add `--local` on a remote-enabled CLI.
Never play on the generating host unless the user requests it.

## Setup

If `agent-voice` is unavailable:

```sh
uv tool install agent-voice
agent-voice setup
```

## Resources

- CLI help: `agent-voice --help`
- Source and docs: [Agent Voice on GitHub](https://github.com/yoav0gal/agent-voice)
