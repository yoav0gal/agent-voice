# T3 Code

Run `agent-voice speak --t3` once via stdin without `--wait`. If submission
fails, send the written answer immediately. Never poll, retry synthesis or
print credentials. For link-only requests, give just the HTTPS player link
above the answer. Anyone who can read the conversation can keep embedded audio.

## One player for desktop and phone

Use the exact generated HTML so the orange Agent Voice mark stays beside
the controls. Do not rebuild the player. Native attachments use the host
app's appearance.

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

On macOS or Linux, inside a single functions.exec call, bind `path` to the receipt's
actual `t3_html_path` and run the following. This passes the prepared HTML
directly between tools. If the output is incomplete, use native playback.

```js
if (!/\/t3\/embed-[a-f0-9]{32}\.html$/.test(path)) throw Error("Unexpected page")
const quoted = "'" + path.replaceAll("'", "'\\''") + "'"
const file = await tools.exec_command({
  cmd: "cat " + quoted, login: false, max_output_tokens: 550000
})
const html = file.output.trim()
if (html.length > 512000 || file.exit_code !== 0 || !html.startsWith("<!doctype html>") ||
    !html.endsWith("</html>") || !html.includes("<audio controls") || !html.includes('aria-label="Agent Voice"') ||
    html.includes("tokens truncated")) throw Error("Incomplete player")
const preview = await tools.mcp__t3_code__html_preview({html})
if (preview.isError) throw Error("Player unavailable")
const info = JSON.parse(preview.content.find(item => item.type === "text").text)
if (!info.contentHeight || info.consoleMessages?.length) throw Error("Check preview")
const result = await tools.mcp__t3_code__html_render({
  html, height: info.contentHeight, title: "Spoken response"
})
if (result.isError) throw Error("Player unavailable")
```

## Fallbacks

- When the player works, omit the native attachment and extra links.
- For an oversized string, failed HTML playback or a native audio request, attach
  `![audio](<absolute MP3 path>)` on its own line using `t3_audio_path`
  when present. For an inline pilot player without it, use
  `agent-voice-pilot audio "$T3_HTML_PATH"` with the inline path
  to recover the same MP3 locally. For an explicit gateway use
  `agent-voice audio "$T3_HTML_PATH"` instead. If neither works, give [Listen](URL) with the HTTPS
  `delivery.browser_url`. A `stream` player needs private network access.
  Never give a remote listener localhost, desktop controls or a
  machine-local download link.
- Keep the complete written reply below the audio.
