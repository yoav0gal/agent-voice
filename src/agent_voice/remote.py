"""Small HTTPS client for opt-in generation on a trusted private host."""

from __future__ import annotations

import base64
import http.client
import ipaddress
import json
import math
import os
import re
import threading
from urllib.parse import urlsplit

from .config import FORMATS, MAX_SPEED, MIN_SPEED, _viewer_base_url

JOB_ID = re.compile(r"[a-f0-9]{48}")
TIMEOUT = 2.0


def origin_url(value: str) -> str:
    origin = _viewer_base_url(value)
    if not origin:
        raise ValueError("Set AGENT_VOICE_REMOTE_URL to a private HTTPS origin")
    host = urlsplit(origin).hostname.rstrip(".")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if not host or host == "localhost" or host.endswith(".localhost"):
            raise ValueError("Remote origin cannot be localhost")
    else:
        address = getattr(address, "ipv4_mapped", None) or address
        if address.is_loopback or address.is_unspecified:
            raise ValueError("Remote origin cannot be localhost")
    return origin


def remote_token() -> str:
    token = os.environ.get("AGENT_VOICE_REMOTE_TOKEN", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token):
        raise ValueError(
            "Set AGENT_VOICE_REMOTE_TOKEN to a random URL-safe token (32–256 characters)"
        )
    return token


def _post(origin: str, path: str, body: bytes, token: str) -> dict:
    # Direct HTTPS, no redirects, environment proxies or automatic retries.
    url = urlsplit(origin)
    conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=TIMEOUT)
    try:
        conn.request(
            "POST",
            path,
            body,
            {"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        response = conn.getresponse()
        if response.status not in (200, 202):
            raise RuntimeError(f"Remote speech unavailable (HTTP {response.status})")
        result = json.loads(response.read(4096))
        if (
            not isinstance(result, dict)
            or not isinstance(result.get("id"), str)
            or not JOB_ID.fullmatch(result["id"])
        ):
            raise ValueError("Invalid remote speech receipt")
        return result
    finally:
        conn.close()


def request_remote(payload: dict, *, cancel: str | None = None) -> dict:
    origin = origin_url(os.environ.get("AGENT_VOICE_REMOTE_URL", ""))
    token = remote_token()
    path = "/v1/recordings"
    if cancel is not None:
        if not JOB_ID.fullmatch(cancel):
            raise ValueError("Invalid recording ID")
        path += f"/{cancel}/cancel"
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode()
    # Socket timeouts alone do not bound DNS resolution or a trickling response.
    result = None
    error = None

    def send():
        nonlocal result, error
        try:
            result = _post(origin, path, body, token)
        except (OSError, http.client.HTTPException, ValueError, RuntimeError) as exc:
            error = exc

    worker = threading.Thread(target=send, daemon=True)
    worker.start()
    worker.join(TIMEOUT)
    if worker.is_alive():
        raise RuntimeError("Remote speech submission timed out. Acceptance unknown.")
    if error or not result:
        if isinstance(error, RuntimeError):
            raise error
        raise RuntimeError("Remote speech unavailable") from error
    key = result["id"]
    if cancel is not None:
        if result.get("state") != "cancelled" or key != cancel:
            raise RuntimeError("Cancellation was not confirmed")
        return {"id": key, "state": "cancelled"}
    if result.get("state") not in ("accepted", "ready"):
        raise RuntimeError("Remote speech was not accepted")
    # Build URLs only from the configured origin and a validated opaque ID.
    return {
        "backend": "remote",
        "id": key,
        "generation": {"state": result["state"]},
        "delivery": delivery_urls(origin, key),
    }


def delivery_urls(origin: str, key: str) -> dict[str, str]:
    return {
        "browser_url": f"{origin}/player/{key}.html",
        "stream_url": f"{origin}/stream/{key}",
        "audio_url": f"{origin}/recordings/{key}",
    }


# 24 MiB of gateway PCM is at most 525 s. At 24 kHz MPEG-2 Layer III
# tops out at 160 kb/s (~10.5 MB). Allow room for headers and metadata.
MAX_INLINE_BYTES = 12 * 1024 * 1024
RECOVERY_TIMEOUT = 120.0  # Only an explicit GET for an existing recording.
INLINE_CHUNK_BYTES = 24 * 1024  # Multiple of 3 bytes -> 32 KiB base64 chunks
_DATA_URI_PREFIX = b"data:audio/mpeg;base64,"


def stream_inline_audio(
    key: str,
    consumer,
    *,
    chunk_size: int = INLINE_CHUNK_BYTES,
    cancel_event: threading.Event | None = None,
    wait_for_completion: bool = False,
) -> dict[str, str]:
    """Stream one MP3 from the fixed private origin in bounded chunks."""
    if not JOB_ID.fullmatch(key):
        raise ValueError("Invalid recording ID")
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    origin = origin_url(os.environ.get("AGENT_VOICE_REMOTE_URL", ""))
    url = urlsplit(origin)
    conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=TIMEOUT)
    try:
        # No submission credentials, redirects, arbitrary URLs or retries.
        try:
            conn.request("GET", f"/recordings/{key}")
            # Keep the connect deadline short on an offline network. A live
            # gateway may need time to finish an already accepted long job.
            if wait_for_completion and conn.sock is not None:
                conn.sock.settimeout(RECOVERY_TIMEOUT)
            response = conn.getresponse()
        except (http.client.HTTPException, OSError) as exc:
            raise RuntimeError(
                "Could not copy the MP3. Use the private player link."
            ) from exc
        if response.status != 200 or response.getheader("Content-Type") != "audio/mpeg":
            raise RuntimeError(
                "Use the private player link. No completed MP3 available."
            )
        size = int(response.getheader("Content-Length", "0") or "0")
        if not 0 < size <= MAX_INLINE_BYTES:
            raise ValueError("Use the private player link for large recordings")
        remaining = size
        total = 0
        while remaining > 0:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Inline copy cancelled")
            try:
                chunk = response.read(min(chunk_size, remaining))
            except (http.client.HTTPException, OSError) as exc:
                raise RuntimeError(
                    "Could not copy the MP3. Use the private player link."
                ) from exc
            if not chunk:
                break
            total += len(chunk)
            if total > size:
                raise RuntimeError("Incomplete recording")
            consumer(chunk)
            remaining = size - total
        if total != size:
            raise RuntimeError("Incomplete recording")
    finally:
        conn.close()
    return delivery_urls(origin, key)


def write_inline_source(key, write, *, cancel_event=None, wait_for_completion=False):
    """Encode each byte once, even across short reads in the HTTPS response."""
    carry = b""
    write(_DATA_URI_PREFIX)

    def consume(chunk):
        nonlocal carry
        data = carry + chunk
        end = len(data) - len(data) % 3
        if end:
            write(base64.b64encode(memoryview(data)[:end]))
        carry = data[end:]

    links = stream_inline_audio(
        key, consume, cancel_event=cancel_event, wait_for_completion=wait_for_completion
    )
    if carry:
        write(base64.b64encode(carry))
    return links


def inline_delivery(key: str) -> dict[str, str]:
    """Explicitly copy one short MP3 to T3 when a frame cannot reach private HTTPS."""
    encoded = bytearray()
    links = write_inline_source(key, encoded.extend)
    links["stream_url"] = encoded.decode("ascii")
    return links


_SPEECH_WHITESPACE = re.compile(
    r"(?:\s|\\[nrt]|&(?i:nbsp|#0*32|#x0*20);)+",
)


def _speech_ready_text(text: str) -> str:
    return _SPEECH_WHITESPACE.sub(" ", text).strip()


def validate_recipe(data: object) -> dict:
    if not isinstance(data, dict) or set(data) != {
        "input",
        "voice",
        "speed",
        "lang",
        "response_format",
        "label",
    }:
        raise ValueError()
    for name, limit in (("input", 8000), ("voice", 80), ("lang", 32), ("label", 128)):
        value = data[name]
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError(f"Expected 1 to {limit} characters for {name}")
        value.encode("utf-8")
    speed = data["speed"]
    if (
        type(speed) not in (float, int)
        or not MIN_SPEED <= speed <= MAX_SPEED
        or not math.isfinite(speed)
        or data["response_format"] not in FORMATS
    ):
        raise ValueError("Invalid speed or audio format")
    return data
