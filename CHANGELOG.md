# Agent Voice 0.11.0 (unreleased)

### What changes

- Keep the ordinary local Kokoro workflow, CLI and playback controls. Shorter
  opening chunks, a shared inference queue and bounded encoding buffers
  reduce latency and memory use. A slow background job no longer starts a
  duplicate local generation when it passes 30 seconds.
- Generate on a trusted computer over private HTTPS. The gateway supports
  cancellation, live audio, byte ranges and replay from a bounded cache.
  A saved recipe can regenerate evicted audio. An unavailable gateway leaves
  the client free to deliver the written reply.
- The optional [CPU pilot](PILOT.md) switches between 42 Phonon English
  voices, Kokoro Heart and Piper Noa. Its Mac profile selects Toby at 1.5×
  and routes Hebrew to Noa automatically. Models are separate downloads.
  Review the [third-party terms](THIRD_PARTY_NOTICES.md) before use.
- The six repository skills describe local and remote delivery. The desktop
  pair prefers one branded HTML player in T3. Spoken responses keep the
  complete written answer below it. A long or unreachable stream can be recovered
  from its existing recording ID without generating the speech a second time.
- The lightweight Mac profile stores HTML alone for T3 by default. An MP3 can be
  extracted locally on demand. A completed MP3 up to 12 MiB fits inline.
  Use a file path for large players. In threads limited to 512,000 HTML characters,
  use native audio or the private link for larger replies. The `embed` and
  `audio` commands work with an existing recording ID and cached player,
  respectively. Neither submits speech text.
  Anyone with the conversation can retain a copy of inline audio.

### Test before upgrading

Run from this branch in a fresh directory or checkout. The wheel includes
the templates and model catalogs. The optional client and skills live
alongside the package in this repository.

```sh
uv lock --check
uv run --frozen pytest -q
uv build --out-dir dist/0.11.0
uv venv --python 3.13 dist/test-env
uv pip install --python dist/test-env/bin/python dist/0.11.0/*.whl
dist/test-env/bin/agent-voice --version
python3 tools/build_pilot_client.py dist/client.pyz
```

Existing local installations need no gateway. For remote use, configure
the [private origin](README.md#generate-on-one-computer-and-listen-on-another).
On a Mac using the pilot, upgrade the client archive **before** switching
the CLI, then update the desktop skill and its delivery references together.
Keep the old archive and CLI for rollback. No installed skills are changed
by building or installing the Python package.

The single-engine runtime remains the default. The optional parallel runtime
speeds up bilingual replies and releases loaded workers after a minute idle.
It can raise peak memory while speaking. The lean alternative trades some
English speed for lower memory. Compiled Hebrew graphs are independently
opt-in. See the [test results and limitations](EFFICIENCY.md#bilingual-synthesis).
