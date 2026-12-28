# T3 Code

Use the single receipt from `agent-voice speak --t3`. Prefer one HTML
player on desktop and phone. Keep the generated HTML intact so the
orange Agent Voice mark stays next to the controls.

1. For `t3_mode: inline`, use the returned player directly. For a remote
   MP3 in `stream` mode, a phone may be unable to reach the stream even
   when preview succeeds. Prefer a portable copy. Use the original
   recording ID and label once with the matching command:
   - Mac pilot (`t3_client: agent-voice-pilot`):
     `agent-voice-pilot embed "$RECORDING_ID" --label "$LABEL"`
   - Explicit gateway (`t3_client: agent-voice`):
     `agent-voice embed "$RECORDING_ID" --label "$LABEL"`

   This only fetches the existing audio and may wait for it to finish.
   Keep the initial receipt for fallback. Skip this step for explicit
   streaming or link-only requests, an offline host or an urgent written
   reply. Never resubmit the text, change hosts or poll. For local
   recordings, use the original HTML on the machine that produced it.
   Use `t3_html_path` and `t3_html_bytes` from the **same inline receipt**.
   After `embed`, use its new HTML path for preview, render and MP3 recovery.
   If `speak` was already inline, use its path. Never extract audio from
   the original stream page. Keep the original `t3_client` for routing.
2. Prefer `html_preview` with the returned `t3_html_path` as `path`, then
   `html_render` with that path and the preview height. Check the preview
   for a working player and the orange mark. Use the submitting machine.
3. If T3 only accepts `html`, pass the page directly between tools when
   `t3_html_bytes` is at most 512000. For larger pages use the native MP3
   fallback. Respect tool denials. Never paste base64 into the chat,
   command arguments or model context.

For an oversized string, failed HTML playback or a native audio request, use
`![audio](<absolute MP3 path>)` with the returned `t3_audio_path` if available.
For an inline pilot player without that path, run
`agent-voice-pilot audio "$T3_HTML_PATH"` with the inline path
to extract the same MP3 locally. For an explicit gateway use
  `agent-voice audio "$T3_HTML_PATH"` instead. If neither works, give [Listen](URL) with the HTTPS `delivery.browser_url`.
Never give a remote listener localhost or a machine-local download link.
Keep any requested written content below the recording. Never regenerate
on a delivery failure or wait on a failed request before sending the text.
