"""Dedicated tests for streaming T3 inline handoff, lazy MP3, and bounded cache."""

from __future__ import annotations

import base64
import gc
import html as html_lib
from importlib import resources
import json
import os
from pathlib import Path
import re
import stat
from string import Template
import subprocess
import sys
import threading
import time
import tracemalloc

import pytest

from agent_voice import remote, t3

ORIGIN = "https://mini.example:8443"
KEY = "a" * 48


def _synthetic_mp3(size: int) -> bytes:
    header = b"ID3\x03\x00\x00\x00\x00\x00\x00"
    pattern = bytes((i * 73 + 19) % 256 for i in range(4096))
    return (header + pattern * ((size // len(pattern)) + 1))[:size]


def _reference_html(title: str, browser_url: str, audio_source: str) -> str:
    raw = (
        resources.files("agent_voice")
        .joinpath("templates")
        .joinpath("t3.html")
        .read_text(encoding="utf-8")
    )
    return Template(raw).substitute(
        RECORDING_NAME=html_lib.escape(title),
        AUDIO_SOURCE=html_lib.escape(audio_source),
        PLAYER_URL=html_lib.escape(browser_url),
    )


def _install_fake_https(
    monkeypatch,
    payload: bytes,
    *,
    content_length: int | None = None,
    content_type: str = "audio/mpeg",
    status: int = 200,
    max_read: int | None = None,
    delay_per_read: float = 0.0,
    gate: threading.Event | None = None,
):
    length = len(payload) if content_length is None else content_length
    calls: list[tuple[str, str]] = []

    class FakeHTTPS:
        sock = None

        def __init__(self, host, port, timeout):
            self.offset = 0
            self.closed = False

        def request(self, method, path):
            calls.append((method, path))

        def getresponse(self):
            return self

        @property
        def status(self):
            return status

        def getheader(self, name, default=None):
            return {
                "Content-Type": content_type,
                "Content-Length": str(length),
            }.get(name, default)

        def read(self, limit=-1):
            if gate is not None:
                gate.wait(timeout=5)
            if delay_per_read > 0:
                time.sleep(delay_per_read)
            if self.offset >= len(payload):
                return b""
            step = len(payload) - self.offset if limit is None or limit < 0 else limit
            if max_read is not None:
                step = min(step, max_read)
            chunk = payload[self.offset : self.offset + step]
            self.offset += len(chunk)
            return chunk

        def close(self):
            self.closed = True

    monkeypatch.setenv("AGENT_VOICE_REMOTE_URL", ORIGIN)
    monkeypatch.delenv("AGENT_VOICE_REMOTE_TOKEN", raising=False)
    monkeypatch.setattr(remote.http.client, "HTTPSConnection", FakeHTTPS)
    return calls


def _receipt(key: str = KEY) -> dict:
    return {"id": key, "delivery": remote.delivery_urls(ORIGIN, key)}


@pytest.mark.parametrize(
    ("size", "max_read"),
    [
        (1, 1),
        (2, 1),
        (3, 2),
        (4, 3),
        (5, 2),
        (17, 7),
        (24 * 1024 + 1, 1024),
        (24 * 1024 + 2, 24 * 1024),
        (65537, 4096),
    ],
)
def test_streaming_inline_matches_reference_html_byte_for_byte(
    monkeypatch, size, max_read
):
    mp3 = _synthetic_mp3(size)
    _install_fake_https(monkeypatch, mp3, max_read=max_read)
    title = 'Reply <1> & "שלום" $AUDIO_SOURCE'
    expected_uri = "data:audio/mpeg;base64," + base64.b64encode(mp3).decode("ascii")
    expected_html = _reference_html(title, f"{ORIGIN}/player/{KEY}.html", expected_uri)

    # 1) HTML-only streaming path
    receipt_html_only = _receipt()
    t3.attach_receipt(receipt_html_only, title, inline=True, native_audio=False)
    assert receipt_html_only["t3_mode"] == "inline"
    assert "t3_audio_path" not in receipt_html_only
    html_path = Path(receipt_html_only["t3_html_path"])
    assert re.search(r"/t3/embed-[a-f0-9]{32}\.html$", html_path.as_posix())
    assert html_path.read_text(encoding="utf-8") == expected_html
    assert not html_path.with_suffix(".mp3").exists()
    if os.name == "posix":
        assert stat.S_IMODE(html_path.stat().st_mode) == 0o600
    if os.name == "posix":
        assert stat.S_IMODE(html_path.parent.stat().st_mode) == 0o700

    # 2) On-demand materialization recovers exact MP3 bytes with zero network calls
    monkeypatch.setattr(
        remote.http.client, "HTTPSConnection", lambda *a, **kw: pytest.fail("network")
    )
    mp3_path = t3.materialize_t3_audio(html_path)
    assert mp3_path == html_path.with_suffix(".mp3")
    assert mp3_path.read_bytes() == mp3
    if os.name == "posix":
        assert stat.S_IMODE(mp3_path.stat().st_mode) == 0o600

    # 3) Dual streaming path (preserved native_audio=True default)
    _install_fake_https(monkeypatch, mp3, max_read=max_read)
    receipt_dual = _receipt()
    t3.attach_receipt(receipt_dual, title, inline=True)
    assert receipt_dual["t3_mode"] == "inline"
    dual_html = Path(receipt_dual["t3_html_path"])
    dual_mp3 = Path(receipt_dual["t3_audio_path"])
    assert dual_html.read_text(encoding="utf-8") == expected_html
    assert dual_mp3.read_bytes() == mp3
    if os.name == "posix":
        assert stat.S_IMODE(dual_mp3.stat().st_mode) == 0o600

    # 4) Legacy remote.inline_delivery + prepare_t3_embed still match identically
    links = remote.inline_delivery(KEY)
    assert links["stream_url"] == expected_uri
    legacy_html = t3.prepare_t3_embed(title, links)
    assert legacy_html.read_text(encoding="utf-8") == expected_html


def test_materialize_is_idempotent(monkeypatch):
    mp3 = _synthetic_mp3(12 * 1024 + 5)
    _install_fake_https(monkeypatch, mp3)
    receipt = _receipt()
    t3.attach_receipt(receipt, "Short reply", inline=True, native_audio=False)
    html_path = Path(receipt["t3_html_path"])

    first = t3.materialize_t3_audio(html_path)
    first_stat = first.stat()
    second = t3.materialize_t3_audio(html_path)
    assert second == first
    assert second.stat().st_ino == first_stat.st_ino
    assert second.read_bytes() == mp3


def test_materialize_handles_marker_straddling_chunk_boundary(monkeypatch):
    mp3 = _synthetic_mp3(1024 + 2)
    _install_fake_https(monkeypatch, mp3)
    monkeypatch.setattr(t3, "_DECODE_CHUNK_BYTES", 64)
    # Long title pushes src="data:audio/mpeg;base64, across multiple 64-byte reads.
    receipt = _receipt()
    t3.attach_receipt(receipt, "A" * 200, inline=True, native_audio=False)
    html_path = Path(receipt["t3_html_path"])
    assert t3.materialize_t3_audio(html_path).read_bytes() == mp3


def test_materialize_rejects_invalid_stream_corrupt_symlink_and_oversize(
    monkeypatch, tmp_path
):
    # Stream embed (no inline audio)
    stream_html = t3.prepare_t3_embed("Stream", remote.delivery_urls(ORIGIN, KEY))
    with pytest.raises(ValueError, match="does not contain inline MP3"):
        t3.materialize_t3_audio(stream_html)

    # Missing file & wrong extension
    with pytest.raises(FileNotFoundError):
        t3.materialize_t3_audio(tmp_path / "missing.html")
    not_html = tmp_path / "clip.txt"
    not_html.write_text('src="data:audio/mpeg;base64,SUQz"', encoding="utf-8")
    with pytest.raises(ValueError, match=r"\.html"):
        t3.materialize_t3_audio(not_html)

    valid_html = tmp_path / "valid.html"
    valid_html.write_text(
        '<audio src="data:audio/mpeg;base64,SUQz"></audio>', encoding="utf-8"
    )
    # Directory destination
    dir_dest = valid_html.with_suffix(".mp3")
    dir_dest.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        t3.materialize_t3_audio(valid_html)

    # Corrupted / malformed / mid-padding / unterminated / empty payloads
    for name, body in (
        ("empty.html", '<audio src="data:audio/mpeg;base64,"></audio>'),
        ("badchar.html", '<audio src="data:audio/mpeg;base64,S!Qz"></audio>'),
        ("unpadded.html", '<audio src="data:audio/mpeg;base64,SUQ"></audio>'),
        ("midpad.html", '<audio src="data:audio/mpeg;base64,SUQ=AAAA"></audio>'),
        ("unterm.html", '<audio src="data:audio/mpeg;base64,SUQz'),
    ):
        bad = tmp_path / name
        bad.write_text(body, encoding="utf-8")
        with pytest.raises(ValueError):
            t3.materialize_t3_audio(bad)
        assert not bad.with_suffix(".mp3").exists()

    # Mid-stream padding split across decode chunks
    monkeypatch.setattr(t3, "_DECODE_CHUNK_BYTES", 8)
    split_pad = tmp_path / "split_pad.html"
    split_pad.write_text(
        '<audio src="data:audio/mpeg;base64,AAA=BBBBCCCC"></audio>', encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Invalid inline audio"):
        t3.materialize_t3_audio(split_pad)
    assert not split_pad.with_suffix(".mp3").exists()

    # Forged HTML exceeding MAX_INLINE_BYTES
    monkeypatch.setattr(remote, "MAX_INLINE_BYTES", 16)
    oversize_b64 = base64.b64encode(b"x" * 20).decode("ascii")
    oversize_html = tmp_path / "oversize.html"
    oversize_html.write_text(
        f'<audio src="data:audio/mpeg;base64,{oversize_b64}"></audio>',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="size limit"):
        t3.materialize_t3_audio(oversize_html)
    assert not oversize_html.with_suffix(".mp3").exists()


def test_truncated_stream_and_timeout_leave_no_orphan_files(monkeypatch):
    # 1) Truncated stream (server sends fewer bytes than Content-Length)
    mp3 = _synthetic_mp3(40 * 1024)
    _install_fake_https(monkeypatch, mp3[: 24 * 1024], content_length=len(mp3))
    receipt = _receipt()
    t3.attach_receipt(receipt, "Truncated", inline=True, native_audio=True)
    assert receipt["t3_mode"] == "stream"
    assert "warning" in receipt
    assert "t3_audio_path" not in receipt
    cache = Path(receipt["t3_html_path"]).parent
    assert list(cache.glob("*.mp3")) == []
    assert list(cache.glob(".tmp-embed-*")) == []

    # 2) Slow stream exceeding remote.TIMEOUT cancels cleanly without orphans
    release = threading.Event()
    _install_fake_https(monkeypatch, mp3, max_read=8 * 1024, gate=release)
    monkeypatch.setattr(remote, "TIMEOUT", 0.08)
    receipt2 = _receipt()
    try:
        t3.attach_receipt(receipt2, "Slow", inline=True, native_audio=True)
    finally:
        release.set()
    time.sleep(0.05)
    assert receipt2["t3_mode"] == "stream"
    assert "warning" in receipt2
    assert list(cache.glob("*.mp3")) == []
    assert list(cache.glob(".tmp-embed-*")) == []


def test_streaming_disk_errors_preserve_fallback_contracts(monkeypatch):
    mp3 = _synthetic_mp3(16 * 1024)
    _install_fake_https(monkeypatch, mp3)

    # Full disk failure when creating HTML temp file -> link mode, no crash
    def fail_create(_directory):
        raise OSError("disk full")

    monkeypatch.setattr(t3, "_create_temp", fail_create)
    receipt = _receipt()
    t3.attach_receipt(receipt, "Disk full", inline=True, native_audio=True)
    assert receipt["t3_mode"] == "link"
    assert "t3_html_path" not in receipt
    assert "t3_audio_path" not in receipt
    assert "Could not save T3 audio" in receipt["warning"]


def test_mp3_disk_error_keeps_inline_html(monkeypatch):
    mp3 = _synthetic_mp3(16 * 1024)
    _install_fake_https(monkeypatch, mp3)
    real_create = t3._create_temp
    calls = 0

    def fail_second(directory):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("mp3 write blocked")
        return real_create(directory)

    monkeypatch.setattr(t3, "_create_temp", fail_second)
    receipt = _receipt()
    t3.attach_receipt(receipt, "HTML ok", inline=True, native_audio=True)
    assert receipt["t3_mode"] == "inline"
    assert Path(receipt["t3_html_path"]).is_file()
    assert "t3_audio_path" not in receipt
    cache = Path(receipt["t3_html_path"]).parent
    assert list(cache.glob("*.mp3")) == []
    assert list(cache.glob(".tmp-embed-*")) == []


def test_cache_byte_budget_orphan_mp3_and_stale_temp_cleanup(monkeypatch):
    mp3 = _synthetic_mp3(128 * 1024)
    _install_fake_https(monkeypatch, mp3)
    # 512 KiB budget holds ~2 HTML-only clips (172 KiB each) or 1 dual clip (300 KiB)
    monkeypatch.setattr(t3, "MAX_CACHE_BYTES", 512 * 1024)

    cache = t3.project_root() / "t3"
    cache.mkdir(parents=True, exist_ok=True)
    unrelated = cache / "embed-my-recording.mp3"
    unrelated.write_text("unrelated", encoding="utf-8")
    orphan_mp3 = cache / f"embed-{'f' * 32}.mp3"
    orphan_mp3.write_bytes(b"orphan")
    stale_tmp = cache / ".tmp-embed-stale"
    stale_tmp.write_bytes(b"stale")
    old_time = time.time() - 3600
    os.utime(stale_tmp, (old_time, old_time))
    fresh_tmp = cache / ".tmp-embed-fresh"
    fresh_tmp.write_bytes(b"active")

    html_paths = []
    for i in range(6):
        r = _receipt()
        t3.attach_receipt(r, f"Clip {i}", inline=True, native_audio=False)
        html_paths.append(Path(r["t3_html_path"]))

    assert unrelated.read_text(encoding="utf-8") == "unrelated"
    assert not orphan_mp3.exists()
    assert not stale_tmp.exists()
    assert fresh_tmp.exists()
    assert html_paths[-1].is_file()
    embed_bytes = sum(p.stat().st_size for p in cache.glob("embed-*") if p.is_file())
    assert embed_bytes <= 512 * 1024

    # Materializing the oldest surviving HTML pins it so it is never evicted,
    # while total cache stays within budget.
    surviving = sorted(cache.glob("embed-*.html"), key=lambda p: p.stat().st_mtime_ns)
    oldest_surviving = surviving[0]
    materialized = t3.materialize_t3_audio(oldest_surviving)
    assert oldest_surviving.is_file()
    assert materialized.is_file()
    assert materialized.read_bytes() == mp3
    embed_bytes_after = sum(
        p.stat().st_size for p in cache.glob("embed-*") if p.is_file()
    )
    assert embed_bytes_after <= 512 * 1024


def test_peak_memory_stays_bounded_at_max_inline_size(monkeypatch):
    mp3 = _synthetic_mp3(remote.MAX_INLINE_BYTES)
    _install_fake_https(monkeypatch, mp3)

    # HTML-only streaming
    r1 = _receipt()
    gc.collect()
    tracemalloc.start()
    t3.attach_receipt(r1, "Max clip", inline=True, native_audio=False)
    _, peak_html = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert peak_html < 256 * 1024, f"HTML-only peak too high: {peak_html}"

    # On-demand MP3 materialization
    gc.collect()
    tracemalloc.start()
    out = t3.materialize_t3_audio(r1["t3_html_path"])
    _, peak_mat = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert out.read_bytes() == mp3
    assert peak_mat < 256 * 1024, f"materialize peak too high: {peak_mat}"

    # Dual streaming (HTML + MP3)
    r2 = _receipt()
    gc.collect()
    tracemalloc.start()
    t3.attach_receipt(r2, "Max clip dual", inline=True, native_audio=True)
    _, peak_dual = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert Path(r2["t3_audio_path"]).read_bytes() == mp3
    assert peak_dual < 256 * 1024, f"dual peak too high: {peak_dual}"


def test_prepare_t3_embed_escapes_special_chars_in_urls_and_title():
    links = {
        "browser_url": f'{ORIGIN}/player/{KEY}.html?a=1&b="x"',
        "stream_url": f"{ORIGIN}/stream/{KEY}?q=1&k=<tag>",
    }
    title = 'Note <script> & "quote"'
    path = t3.prepare_t3_embed(title, links)
    expected = _reference_html(title, links["browser_url"], links["stream_url"])
    assert path.read_text(encoding="utf-8") == expected


@pytest.mark.parametrize("bad_len", ["0", "-5", "not-a-number"])
def test_stream_inline_audio_rejects_bad_content_length(monkeypatch, bad_len):
    _install_fake_https(monkeypatch, b"ID3", content_length=bad_len)
    with pytest.raises(ValueError):
        remote.stream_inline_audio(KEY, lambda _: None)


def test_stream_inline_audio_rejects_oversize_chunk_and_cancellation(monkeypatch):
    # Broken server/mock returns more bytes than Content-Length in a single read
    class OversizeReadHTTPS:
        def __init__(self, host, port, timeout):
            pass

        def request(self, method, path):
            pass

        def getresponse(self):
            return self

        status = 200

        def getheader(self, name, default=None):
            return {"Content-Type": "audio/mpeg", "Content-Length": "3"}.get(
                name, default
            )

        def read(self, limit=-1):
            return b"ID3EXTRA"

        def close(self):
            pass

    monkeypatch.setenv("AGENT_VOICE_REMOTE_URL", ORIGIN)
    monkeypatch.setattr(remote.http.client, "HTTPSConnection", OversizeReadHTTPS)
    seen = []
    with pytest.raises(RuntimeError, match="Incomplete recording"):
        remote.stream_inline_audio(KEY, seen.append, chunk_size=16)
    assert seen == []

    # Cooperative cancel stops before finishing transfer
    _install_fake_https(monkeypatch, _synthetic_mp3(64 * 1024), max_read=8 * 1024)
    cancel = threading.Event()
    chunks = 0

    def stop_after_one(_chunk):
        nonlocal chunks
        chunks += 1
        cancel.set()

    with pytest.raises(RuntimeError, match="cancelled"):
        remote.stream_inline_audio(
            KEY, stop_after_one, chunk_size=8 * 1024, cancel_event=cancel
        )
    assert chunks == 1


def test_zipapp_isolated_streaming_and_on_demand_materialize(tmp_path):
    root = Path(__file__).resolve().parents[1]
    target = tmp_path / "client.pyz"
    subprocess.run(
        [sys.executable, str(root / "tools/build_pilot_client.py"), str(target)],
        check=True,
    )
    script = """import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from agent_voice import remote, t3

payload = b"ID3" + b"\\x55" * 4096
class FakeHTTPS:
    def __init__(self, host, port, timeout): self.off = 0
    def request(self, m, p): pass
    def getresponse(self): return self
    status = 200
    def getheader(self, k, d=None):
        return {"Content-Type": "audio/mpeg", "Content-Length": str(len(payload))}.get(k, d)
    def read(self, n=-1):
        c = payload[self.off:self.off + n] if n and n > 0 else payload[self.off:]
        self.off += len(c)
        return c
    def close(self): pass

remote.http.client.HTTPSConnection = FakeHTTPS
key = "b" * 48
receipt = {"id": key, "delivery": remote.delivery_urls("https://mini.test", key)}
t3.attach_receipt(receipt, "Zipapp clip", inline=True, native_audio=False)
assert "t3_audio_path" not in receipt
page = Path(receipt["t3_html_path"]).read_text(encoding="utf-8")
assert '<svg ' in page and 'aria-label="Agent Voice"' in page
assert page.count("<audio controls") == 1 and "<path " in page
mp3_path = t3.materialize_t3_audio(receipt["t3_html_path"])
assert mp3_path.read_bytes() == payload
print(json.dumps({"html": receipt["t3_html_path"], "mp3": str(mp3_path)}))
"""
    env = dict(
        os.environ,
        AGENT_VOICE_HOME=str(tmp_path / "home"),
        AGENT_VOICE_REMOTE_URL="https://mini.test",
        AGENT_VOICE_REMOTE_TOKEN="x" * 40,
    )
    result = subprocess.check_output(
        [sys.executable, "-I", "-S", "-c", script, str(target)], env=env
    )
    info = json.loads(result)
    assert Path(info["html"]).is_file()
    assert Path(info["mp3"]).is_file()


def test_two_heavy_players_survive_overlapping_handoffs(monkeypatch):
    monkeypatch.setattr(t3, "MAX_CACHE_BYTES", 100)
    monkeypatch.setattr(t3, "MAX_ACTIVE_BYTES", 20000)
    _install_fake_https(monkeypatch, b"ID3" * 500)
    pages = []
    for _ in range(3):
        receipt = _receipt()
        t3.attach_receipt(receipt, "Speech", inline=True, native_audio=False)
        page = Path(receipt["t3_html_path"])
        assert receipt["t3_html_bytes"] == page.stat().st_size
        pages.append(page)
    assert not pages[0].exists() and all(p.is_file() for p in pages[1:])


def test_explicit_embed_uses_only_the_recording_get(monkeypatch, capsys):
    from agent_voice import cli

    calls = _install_fake_https(monkeypatch, b"ID3" * 200000)
    cli.main(["embed", KEY, "--label", "SR"])
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["t3_mode"] == "inline"
    assert receipt["t3_html_bytes"] > 512000
    assert calls == [("GET", "/recordings/" + KEY)]
    cli.main(["audio", receipt["t3_html_path"]])
    audio = Path(json.loads(capsys.readouterr().out)["t3_audio_path"])
    assert audio.read_bytes() == b"ID3" * 200000
    assert len(calls) == 1


def test_reject_symlinked_players(tmp_path):
    valid_html = tmp_path / "valid.html"
    valid_html.write_text(
        '<audio src="data:audio/mpeg;base64,SUQz"></audio>', encoding="utf-8"
    )
    linked_html = tmp_path / "linked.html"
    try:
        linked_html.symlink_to(valid_html)
    except OSError as error:
        if getattr(error, "winerror", None) == 1314:
            pytest.skip("Windows account cannot create symlinks")
        raise
    with pytest.raises(ValueError, match="symlink"):
        t3.materialize_t3_audio(linked_html)

    real_target = tmp_path / "target.mp3"
    real_target.write_bytes(b"keep")
    linked_mp3 = valid_html.with_suffix(".mp3")
    linked_mp3.symlink_to(real_target)
    with pytest.raises(ValueError, match="symlink"):
        t3.materialize_t3_audio(valid_html)
    assert real_target.read_bytes() == b"keep"
    linked_mp3.unlink()
