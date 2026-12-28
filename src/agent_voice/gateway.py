"""Opt-in, loopback-only synthesis gateway for a private HTTPS reverse proxy."""

from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from filelock import FileLock

from .audio import PLAYBACK_SAMPLE_RATE, PCM16Blocks, write_audio
from .config import FORMATS
from .media import CONTENT_TYPES
from .model import NamedVoice, StreamingModel, SynthesisRequest
from .paths import project_root
from .remote import JOB_ID, origin_url, remote_token, validate_recipe
from .service import InferenceQueue, _stream_pcm
from .viewer import _write_text
from .viewer_server import MediaHandler, _streaming_wav_header, render_player

MAX_BODY = 64 * 1024
MAX_RECIPES = 10_000
MAX_PCM = 24 * 1024 * 1024
CACHE_BYTES = 256 * 1024 * 1024
MAX_JOBS = 8


class TooLong(ValueError):
    pass


class Busy(RuntimeError):
    pass


@dataclass
class Job:
    key: str
    recipe: dict
    replay: bool = False
    blocks: list[bytes] = field(default_factory=list)
    done: bool = False
    cancelled: bool = False
    failed: bool = False
    too_long: bool = False


def _request(recipe: dict) -> SynthesisRequest:
    return SynthesisRequest(
        recipe["input"], NamedVoice(recipe["voice"]), recipe["speed"], recipe["lang"]
    )


class Recordings:
    """Keep small immutable recipes for replay. Only encoded audio is evictable."""

    def __init__(self, root: Path, model: StreamingModel):
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root = root
        self.model = model
        self.changed = threading.Condition()
        self.active: dict[str, Job] = {}
        self.retry_after: dict[str, float] = {}
        self.inference = InferenceQueue()
        self.pool = ThreadPoolExecutor(
            max_workers=MAX_JOBS, thread_name_prefix="speech"
        )
        self.closed = False
        # One writer owns the gateway directory under gateway.lock. Rebuild
        # recency from disk on startup, then update it under self.changed.
        self.count = 0
        self.cache: OrderedDict[str, int] = OrderedDict()
        self.cache_bytes = 0
        existing = []
        for path in root.iterdir():
            if path.suffix == ".json":
                self.count += 1
            elif path.suffix[1:] in FORMATS and JOB_ID.fullmatch(path.stem):
                stat = path.stat()
                existing.append((stat.st_mtime_ns, path.name, stat.st_size))
        for _, name, size in sorted(existing):
            self.cache[name] = size
            self.cache_bytes += size
        self._prune()

    def close(self):
        with self.changed:
            self.closed = True
            for job in self.active.values():
                job.cancelled = True
            self.changed.notify_all()
        self.pool.shutdown()

    def submit(self, recipe: dict) -> str:
        self.model.validate(_request(recipe))
        with self.changed:
            if self.closed or self.count >= MAX_RECIPES or len(self.active) >= MAX_JOBS:
                raise Busy()
            key = secrets.token_hex(24)
            _write_text(
                self.root / f"{key}.json", json.dumps(recipe, ensure_ascii=False)
            )
            self.count += 1
            self._enqueue(key, recipe)
            return key

    def _enqueue(self, key: str, recipe: dict, *, replay: bool = False) -> Job:
        if self.closed or len(self.active) >= MAX_JOBS:
            raise Busy()
        job = self.active[key] = Job(key, recipe, replay)
        self.pool.submit(self._work, job)
        return job

    def cancel(self, key: str) -> bool:
        with self.changed:
            job = self.active.get(key)
            if not job or job.done or job.cancelled or job.replay:
                return False
            (self.root / f"{key}.json").unlink()
            (self.root / f"{key}.too-long").unlink(missing_ok=True)
            self.count -= 1
            job.cancelled = True
            self.changed.notify_all()
            return True

    def resolve(self, key: str) -> tuple[dict, Path, Job | None]:
        with self.changed:
            job = self.active.get(key)
            if job and job.cancelled:
                raise FileNotFoundError()
            recipe = (
                job.recipe
                if job
                else validate_recipe(
                    json.loads((self.root / f"{key}.json").read_text(encoding="utf-8"))
                )
            )
            path = self.root / f"{key}.{recipe['response_format']}"
            if not job:
                if path.is_file():
                    # Update mtime for restart without creating an empty file.
                    os.utime(path)
                    if path.name in self.cache:
                        self.cache.move_to_end(path.name)
                    else:
                        self._prune(path)
                else:
                    self.cache_bytes -= self.cache.pop(path.name, 0)
                    if (self.root / f"{key}.too-long").exists():
                        raise TooLong()
                    if self.retry_after.get(key, 0) > time.monotonic():
                        raise Busy()
                    job = self._enqueue(key, recipe, replay=True)
            return recipe, path, job

    def _work(self, job: Job):
        try:
            if not job.cancelled:
                self._generate(job)
        except Exception as exc:
            job.failed = True
            if not job.cancelled:
                # Do not log the request, exception message or capability URL.
                logging.warning("Remote speech failed (%s)", type(exc).__name__)
        finally:
            with self.changed:
                if job.failed and not job.cancelled:
                    self.retry_after[job.key] = time.monotonic() + 30
                else:
                    self.retry_after.pop(job.key, None)
                self.active.pop(job.key)
                job.done = True
                self.changed.notify_all()

    def _generate(self, job: Job):
        recipe = job.recipe
        request = _request(recipe)
        total = 0
        for speech in self.inference.stream(self.model, request, lambda: job.cancelled):
            if job.cancelled:
                return
            block = _stream_pcm(speech)
            if not block:
                continue
            total += len(block)
            if total > MAX_PCM:
                # A replay cannot fix a recording that exceeds the PCM budget.
                with self.changed:
                    if not job.cancelled:
                        job.too_long = True
                        (self.root / f"{job.key}.too-long").touch(mode=0o600)
                raise TooLong("Recording exceeds the remote audio limit")
            with self.changed:
                job.blocks.append(block)
                self.changed.notify_all()
        if not total or job.cancelled:
            raise ValueError("No audio")
        samples = PCM16Blocks(job.blocks)
        fmt = recipe["response_format"]
        path = self.root / f"{job.key}.{fmt}"
        write_audio(samples, PLAYBACK_SAMPLE_RATE, path, fmt)
        with self.changed:
            if job.cancelled:
                path.unlink(missing_ok=True)
            else:
                job.done = True
                self._prune(path)

    def _prune(self, current: Path | None = None):
        if current is not None:
            size = current.stat().st_size
            self.cache_bytes -= self.cache.pop(current.name, 0)
            self.cache[current.name] = size
            self.cache_bytes += size
        while self.cache_bytes > CACHE_BYTES and self.cache:
            name = next(iter(self.cache))
            if current is not None and name == current.name:
                break
            (self.root / name).unlink(missing_ok=True)
            self.cache_bytes -= self.cache.pop(name)


class Gateway(ThreadingHTTPServer):
    def __init__(self, root: Path, model: StreamingModel, origin: str, port: int):
        self.authority = urlsplit(origin_url(origin)).netloc
        self.token = remote_token()
        super().__init__(("127.0.0.1", port), GatewayHandler)
        self.store = Recordings(root, model)

    def server_close(self):
        super().server_close()
        if hasattr(self, "store"):
            self.store.close()


class GatewayHandler(MediaHandler):
    """Allow only authenticated submission/cancellation and opaque playback links."""

    server: Gateway
    timeout = 15

    def _host_ok(self) -> bool:
        hosts = self.headers.get_all("Host", [])
        return len(hosts) == 1 and hosts[0].lower() == self.server.authority

    def do_POST(self):
        auth = self.headers.get_all("Authorization", [])
        if (
            not self._host_ok()
            or len(auth) != 1
            or not auth[0].isascii()
            or not hmac.compare_digest(auth[0], "Bearer " + self.server.token)
        ):
            self.send_error(403)
            return
        cancel = re.fullmatch(r"/v1/recordings/([a-f0-9]{48})/cancel", self.path)
        if cancel:
            key = cancel[1]
            if not self.server.store.cancel(key):
                self.send_error(409)
                return
            self._receipt(key, "cancelled")
            return
        if self.path != "/v1/recordings":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if (
                not 0 < length <= MAX_BODY
                or self.headers.get_content_type() != "application/json"
                or self.headers.get("Transfer-Encoding")
                or len(self.headers.get_all("Content-Length")) != 1
            ):
                raise ValueError()
            recipe = validate_recipe(json.loads(self.rfile.read(length)))
            key = self.server.store.submit(recipe)
        except (ValueError, RecursionError):
            self.send_error(400)
        except (Busy, OSError):
            self.send_error(503)
        else:
            self._receipt(key, "accepted")

    def _receipt(self, key: str, state: str):
        body = json.dumps({"id": key, "state": state}).encode()
        self.send_response(202 if state == "accepted" else 200)
        self._headers(len(body), "application/json")
        self.wfile.write(body)

    def _get(self, *, head: bool):
        if not self._host_ok():
            self.send_error(403)
            return
        match = re.fullmatch(
            r"/(player|stream|recordings)/([a-f0-9]{48})(\.html)?", self.path
        )
        if not match or (match[1] == "player") != bool(match[3]):
            self.send_error(404)
            return
        route, key, _ = match.groups()
        store = self.server.store
        try:
            recipe, path, job = store.resolve(key)
        except TooLong:
            self.send_error(413)
            return
        except FileNotFoundError:
            self.send_error(404)
            return
        except (Busy, OSError, ValueError):
            self.send_error(503)
            return
        # The request deadline protects slow headers. A player may pause reads
        # for minutes while the user is away, even when the network is healthy.
        self.connection.settimeout(600)
        mime = CONTENT_TYPES[recipe["response_format"]]
        if route == "player":
            page = render_player(
                recipe["label"],
                recipe["input"],
                f"/stream/{key}" if job else f"/recordings/{key}",
                "audio/wav" if job else mime,
            )
            self._send(page, "text/html; charset=utf-8", head)
            return
        if job and route == "stream":
            self._stream(job, head)
            return
        if job:
            with store.changed:
                store.changed.wait_for(lambda: job.done or job.cancelled, timeout=120)
                if not job.done or job.failed or job.cancelled:
                    self.send_error(413 if job.too_long else 503)
                    return
        try:
            if not self._send_file(path, mime, head):
                self.send_error(503)
        except (ConnectionError, TimeoutError):
            # A fast inline reader may have already handed off to a stream.
            # Its disconnect does not affect the saved audio or other readers.
            return

    def _stream(self, job: Job, head: bool):
        changed = self.server.store.changed
        if not head:
            with changed:
                changed.wait_for(
                    lambda: job.blocks or job.done or job.cancelled, timeout=120
                )
                if not job.blocks or job.cancelled:
                    self.send_error(503)
                    return
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if head:
            return
        try:
            self.wfile.write(_streaming_wav_header())
            index = 0
            while True:
                with changed:
                    changed.wait_for(
                        lambda: job.cancelled or job.done or index < len(job.blocks),
                        timeout=120,
                    )
                    if job.cancelled or index >= len(job.blocks):
                        return
                    block = job.blocks[index]
                    index += 1
                self.wfile.write(block)
        except OSError:
            return


def serve_gateway(
    model: StreamingModel, origin: str, port: int, *, root: Path | None = None
):
    root = root or project_root() / "remote"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (
        FileLock(root / "gateway.lock", timeout=0),
        Gateway(root, model, origin, port) as server,
    ):
        model.preload()
        print(
            f"Private recording gateway on 127.0.0.1:{server.server_port}", flush=True
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
