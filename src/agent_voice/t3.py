"""Self-contained T3 delivery, shared with the model-free MacBook client."""

from __future__ import annotations

import base64
import html
import os
import re
import secrets
import tempfile
import threading
import time
from contextlib import contextmanager
from functools import lru_cache
from importlib import resources
from pathlib import Path
from string import Template

from . import remote
from .paths import _write_text, project_root

MAX_CACHE_FILES = 64
MAX_CACHE_BYTES = 8 * 1024 * 1024
MAX_ACTIVE_BYTES = 64 * 1024 * 1024
HANDOFF_NS = 5 * 60 * 1_000_000_000

_INLINE_SRC_MARKER = b'src="data:audio/mpeg;base64,'
_DECODE_CHUNK_BYTES = 24 * 1024  # Multiple of 4 bytes for streaming base64 decode
_TEMP_PREFIX = ".tmp-embed-"
_STALE_TEMP_NS = 60 * 1_000_000_000
_CACHE_FILE = re.compile(r"embed-[a-f0-9]{32}\.(html|mp3)")


@lru_cache(maxsize=1)
def _template_parts() -> tuple[Template, Template]:
    raw = (
        resources.files("agent_voice")
        .joinpath("templates")
        .joinpath("t3.html")
        .read_text(encoding="utf-8")
    )
    before, after = raw.split("$AUDIO_SOURCE", 1)
    return Template(before), Template(after)


def _render_frame(title: str, browser_url: str) -> tuple[str, str]:
    before, after = _template_parts()
    values = {
        "RECORDING_NAME": html.escape(title),
        "PLAYER_URL": html.escape(browser_url),
    }
    return before.substitute(values), after.substitute(values)


def _create_temp(directory: Path) -> tuple[int, Path]:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temp_name = tempfile.mkstemp(prefix=_TEMP_PREFIX, dir=directory)
    return fd, Path(temp_name)


@contextmanager
def _temporary(directory: Path):
    fd, path = _create_temp(directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            yield path, stream
    finally:
        path.unlink(missing_ok=True)


def _prune_cache(root: Path, *, keep: Path) -> None:
    """Count each HTML and optional MP3 together. Only prune our own names."""
    files = {}
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if not entry.is_file(follow_symlinks=False):
                    continue
                try:
                    if _CACHE_FILE.fullmatch(entry.name):
                        files[entry.name] = entry.stat(follow_symlinks=False)
                    elif entry.name.startswith(_TEMP_PREFIX):
                        age = (
                            time.time_ns()
                            - entry.stat(follow_symlinks=False).st_mtime_ns
                        )
                        if age > _STALE_TEMP_NS:
                            Path(entry.path).unlink(missing_ok=True)
                except FileNotFoundError:
                    continue
        pages = []
        for name, stat in files.items():
            if name.endswith(".html"):
                pages.append((name == keep.name, stat.st_mtime_ns, name))
            elif name[:-4] + ".html" not in files:
                # Another writer may have published its page during scandir.
                if not (root / (name[:-4] + ".html")).exists():
                    (root / name).unlink(missing_ok=True)
        count = used = 0
        recent = time.time_ns() - HANDOFF_NS
        for pinned, modified, name in sorted(pages, reverse=True):
            page = root / name
            audio = page.with_suffix(".mp3")
            size = files[name].st_size
            if audio.name in files:
                size += files[audio.name].st_size
            # Keep a second recent handoff through preview and render, even
            # if the two long pages exceed the ordinary retention budget.
            budget = (
                MAX_ACTIVE_BYTES
                if count < 2 and modified >= recent
                else MAX_CACHE_BYTES
            )
            if pinned or (count < MAX_CACHE_FILES and used + size <= budget):
                count += 1
                used += size
            else:
                page.unlink(missing_ok=True)
                if audio.name in files:
                    audio.unlink(missing_ok=True)
    except OSError:
        # The current player remains usable if an older file can't be removed.
        pass


def _page_path() -> Path:
    return project_root() / "t3" / f"embed-{secrets.token_hex(16)}.html"


def prepare_t3_embed(title: str, delivery: dict[str, str]) -> Path:
    prefix, suffix = _render_frame(title, delivery["browser_url"])
    source = html.escape(delivery.get("stream_url") or delivery["audio_url"])
    page = _write_text(_page_path(), prefix + source + suffix)
    _prune_cache(page.parent, keep=page)
    return page


def _extract_audio(reader, writer):
    # Locate the attribute, then read aligned groups of four base64 bytes.
    marker = _INLINE_SRC_MARKER
    tail = b""
    while block := reader.read(_DECODE_CHUNK_BYTES):
        data = tail + block
        pos = data.find(marker)
        if pos >= 0:
            reader.seek(pos + len(marker) - len(data), os.SEEK_CUR)
            break
        tail = data[1 - len(marker) :]
    else:
        raise ValueError("T3 embed does not contain inline MP3 audio")

    total = 0
    padded = False
    while block := reader.read(_DECODE_CHUNK_BYTES):
        encoded, quote, _ = block.partition(b'"')
        if encoded:
            if (
                padded
                or len(encoded) % 4
                or b"=" in encoded.rstrip(b"=")
                or encoded.endswith(b"===")
            ):
                raise ValueError("Invalid inline audio data")
            padded = encoded.endswith(b"=")
            try:
                audio = base64.b64decode(encoded, validate=True)
            except ValueError as exc:
                raise ValueError("Invalid inline audio data") from exc
            total += len(audio)
            if total > remote.MAX_INLINE_BYTES:
                raise ValueError("Inline audio exceeds size limit")
            writer.write(audio)
        if quote and total:
            return
        if quote:
            break
    raise ValueError("Missing or incomplete T3 audio")


def materialize_t3_audio(html_path: str | os.PathLike[str]) -> Path:
    """Recover a native attachment from a cached player without using the network."""
    source = Path(html_path)
    if source.suffix != ".html":
        raise ValueError("T3 embed path must end with .html")
    destination = source.with_suffix(".mp3")
    if source.is_symlink() or destination.is_symlink():
        raise ValueError("Refusing symlinked T3 files")
    if not source.is_file():
        raise FileNotFoundError("T3 embed not found")
    if source.stat().st_size > ((remote.MAX_INLINE_BYTES + 2) // 3) * 4 + 65536:
        raise ValueError("T3 embed exceeds maximum inline size")
    if destination.exists():
        if not destination.is_file():
            raise ValueError("Audio destination must be a regular file")
        if 0 < destination.stat().st_size <= remote.MAX_INLINE_BYTES:
            return destination
    with _temporary(source.parent) as (temp, output):
        with source.open("rb") as reader:
            _extract_audio(reader, output)
        output.close()
        temp.replace(destination)
    if source.parent == project_root() / "t3":
        _prune_cache(source.parent, keep=source)
    return destination


def cached_audio(page: str) -> Path:
    """CLI entry point: restrict extraction to the active profile's own cache."""
    source = Path(page)
    root = project_root() / "t3"
    if (
        source.parent != root
        or root.is_symlink()
        or source.suffix != ".html"
        or not _CACHE_FILE.fullmatch(source.name)
    ):
        raise ValueError("Expected an HTML player from this T3 cache")
    return materialize_t3_audio(source)


def _inline_page(
    receipt: dict, title: str, *, wait_for_completion=False
) -> Path | None:
    """Publish a complete page or abandon the temporary file on timeout."""
    page = _page_path()
    prefix, suffix = _render_frame(title, receipt["delivery"]["browser_url"])
    cancelled = threading.Event()
    commit = threading.Lock()
    saved = False
    failure = None

    def fetch():
        nonlocal saved, failure
        try:
            with _temporary(page.parent) as (temp, output):
                output.write(prefix.encode())
                remote.write_inline_source(
                    receipt["id"],
                    output.write,
                    cancel_event=cancelled,
                    wait_for_completion=wait_for_completion,
                )
                output.write(suffix.encode())
                output.close()
                with commit:
                    if not cancelled.is_set():
                        temp.replace(page)
                        saved = True
        except OSError as exc:
            failure = exc
        except (ValueError, RuntimeError):
            pass

    worker = threading.Thread(target=fetch, daemon=True)
    worker.start()
    worker.join(remote.RECOVERY_TIMEOUT if wait_for_completion else remote.TIMEOUT)
    with commit:
        cancelled.set()
        if failure:
            raise failure
        return page if saved else None


def embed_recording(key: str, title: str) -> dict:
    """Fetch an existing recording without submitting text again."""
    if not remote.JOB_ID.fullmatch(key):
        raise ValueError("Invalid recording ID")
    origin = remote.origin_url(os.environ.get("AGENT_VOICE_REMOTE_URL", ""))
    links = remote.delivery_urls(origin, key)
    page = _inline_page({"id": key, "delivery": links}, title, wait_for_completion=True)
    if page is None:
        raise RuntimeError("Could not copy the MP3. Use the private player link.")
    _prune_cache(page.parent, keep=page)
    return {
        "t3_html_path": str(page),
        "t3_html_bytes": page.stat().st_size,
        "t3_mode": "inline",
        "browser_url": links["browser_url"],
    }


def attach_receipt(
    receipt: dict, title: str, *, inline: bool, native_audio: bool = True
) -> None:
    """Preserve the accepted job when a short inline copy is unavailable."""
    try:
        page = _inline_page(receipt, title) if inline else None
        if page is None:
            if inline:
                receipt["warning"] = (
                    "Audio unavailable for inline copy. Use the private player."
                )
            page = prepare_t3_embed(title, receipt["delivery"])
            receipt["t3_mode"] = "stream"
        else:
            receipt["t3_mode"] = "inline"
            if native_audio:
                try:
                    receipt["t3_audio_path"] = str(materialize_t3_audio(page))
                except (OSError, ValueError):
                    _prune_cache(page.parent, keep=page)
            else:
                _prune_cache(page.parent, keep=page)
        receipt["t3_html_bytes"] = page.stat().st_size
        receipt["t3_html_path"] = str(page)
    except OSError:
        receipt["t3_mode"] = "link"
        receipt["warning"] = "Could not save T3 audio. Use the private player."
