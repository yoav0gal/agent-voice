---
name: spoken-response-controls
description: Read an assistant response aloud with clickable Agent Voice playback controls. Use when the user explicitly requests controlled playback on a compatible desktop renderer.
---

# Spoken Response Controls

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
3. Record first. Submit the text once using stdin, with a short label
   such as `SR` or `<thread title> - SR`. A quoted here-document works for
   long replies too.

   ```sh
   agent-voice speak --label "SR" --controls <<'SPEECH'
   Replace this line with the read-aloud text.
   SPEECH
   ```

4. Put the recording first and retain the **complete written answer**
   underneath, including code, tables and links. In Previous mode a brief
   confirmation is enough. Send the text immediately if audio fails and
   mention the failure briefly.

Use [default delivery](references/delivery/default.md) for local playback.

For requested local speaker playback, add `-p` or `--play-after SECONDS`
and continue when playback starts or is scheduled.

## Remote delivery

When `AGENT_VOICE_REMOTE_URL` is configured, use asynchronous `speak`
without `--wait`, local output options or speaker playback. Never print the
token. A receipt with state `accepted` is enough to deliver the link.
For an HTTPS `delivery.browser_url`, put [Listen](URL) above the response.
Omit machine paths, loopback links and desktop controls for remote listeners.
If there is no usable HTTPS link for a remote listener, mention that audio is
unavailable and proceed with the text. Do not poll, retry or start another
generation on failure.

## Setup

If `agent-voice` is unavailable:

```sh
uv tool install agent-voice
agent-voice setup
agent-voice controls install
```

## Resources

- CLI help: `agent-voice --help`
- Source and docs: [Agent Voice on GitHub](https://github.com/yoav0gal/agent-voice)
