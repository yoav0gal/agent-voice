from __future__ import annotations

import http.client
import json
import threading
import time
from contextlib import contextmanager
from urllib.parse import urlsplit

import numpy as np
import pytest

from agent_voice import cli, gateway, remote
from agent_voice.model import Speech

ORIGIN = "https://mini.example:12345"
TOKEN = "test" * 12
RECIPE = dict(
    input="Hi <script>!",
    voice="af_heart",
    speed=1.5,
    lang="en-us",
    response_format="wav",
    label="Report <&>",
)


class Model:
    def __init__(self):
        self.requests = []
        self.gate = threading.Event()

    def validate(self, request):
        if request.voice.name != "af_heart":
            raise ValueError("Unknown voice")

    def synthesize_stream(self, request):
        self.requests.append(request)
        yield Speech(np.full(2400, 0.5), 24000, 0.1)
        assert self.gate.wait(5)
        yield Speech(np.full(2400, -0.5), 24000, 0.1)


@contextmanager
def running(tmp_path):
    model = Model()
    with gateway.Gateway(tmp_path, model, ORIGIN, 0) as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        try:
            yield server
        finally:
            model.gate.set()
            server.shutdown()
            thread.join()


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setenv("AGENT_VOICE_REMOTE_URL", ORIGIN)
    monkeypatch.setenv("AGENT_VOICE_REMOTE_TOKEN", TOKEN)


def call(server, path, *, method="GET", body=None, token=None, headers=None):
    conn = http.client.HTTPConnection(*server.server_address, timeout=5)
    request_headers = {
        "Host": urlsplit(ORIGIN).netloc,
        "Content-Type": "application/json",
    }
    if token:
        request_headers["Authorization"] = "Bearer " + token
    request_headers.update(headers or {})
    conn.request(
        method, path, body=json.dumps(body) if body else None, headers=request_headers
    )
    return conn.getresponse()


def submit(server, recipe=RECIPE):
    response = call(server, "/v1/recordings", method="POST", body=recipe, token=TOKEN)
    assert response.status == 202
    data = json.load(response)
    assert set(data) == {"id", "state"} and data["state"] == "accepted"
    assert remote.JOB_ID.fullmatch(data["id"])
    return data["id"]


def test_live_then_seek_and_replay_after_restart_and_eviction(tmp_path, monkeypatch):
    with running(tmp_path) as server:
        key = submit(server)
        page = call(server, f"/player/{key}.html").read().decode()
        assert f'src="/stream/{key}"' in page and "Hi &lt;script&gt;!" in page
        assert "Report &lt;&amp;&gt;" in page and TOKEN not in page
        assert "127.0.0.1" not in page and str(tmp_path) not in page
        with call(server, f"/stream/{key}") as live:
            assert live.read(44).startswith(b"RIFF")
            assert live.read(4800) == b"\x00@" * 2400
            assert len(server.store.model.requests) == 1
            server.store.model.gate.set()
            assert live.read() == b"\x00\xc0" * 2400
        completed = call(server, f"/recordings/{key}").read()
        assert len(completed) == 9644
        assert call(server, f"/stream/{key}").read() == completed
        seek = call(server, f"/recordings/{key}", headers={"Range": "bytes=50-59"})
        assert seek.status == 206 and seek.read() == completed[50:60]
        assert call(server, f"/recordings/{key}", method="HEAD").read() == b""
        assert len(server.store.model.requests) == 1
        monkeypatch.setattr(gateway, "CACHE_BYTES", len(completed))
        next_id = submit(server, dict(RECIPE, speed=2.0))
        assert call(server, f"/recordings/{next_id}").read() == completed
        assert not (tmp_path / f"{key}.wav").exists()
        assert len(list(tmp_path.glob("*.json"))) == 2
    with running(tmp_path) as server:
        server.store.model.gate.set()
        assert call(server, f"/recordings/{key}").read() == completed
        (request,) = server.store.model.requests
        assert (request.voice.name, request.speed, request.language) == (
            "af_heart",
            1.5,
            "en-us",
        )
        assert request.text == RECIPE["input"]


def test_busy_cancel_and_no_automatic_recreation(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "MAX_JOBS", 2)
    with running(tmp_path) as server:
        first = submit(server)
        second = submit(server)
        full = call(server, "/v1/recordings", method="POST", body=RECIPE, token=TOKEN)
        assert full.status == 503
        for key in (second, first):
            path = f"/v1/recordings/{key}/cancel"
            assert call(server, path, method="POST").status == 403
            result = call(server, path, method="POST", token=TOKEN)
            assert json.load(result) == {"id": key, "state": "cancelled"}
            assert call(server, f"/stream/{key}").status == 404
        assert not list(tmp_path.glob("*"))


def test_recipe_budget_protects_old_links(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "MAX_RECIPES", 1)
    with running(tmp_path) as server:
        key = submit(server)
        assert (
            call(
                server, "/v1/recordings", method="POST", body=RECIPE, token=TOKEN
            ).status
            == 503
        )
        assert call(server, f"/player/{key}.html").status == 200


def test_gateway_rejects_local_api_and_untrusted_calls(tmp_path):
    with running(tmp_path) as server:
        for route in (
            "/shutdown",
            "/health",
            "/lifecycle",
            "/play/x",
            "/control/x",
            "/v1/audio/speech",
            "/recordings/../other.wav",
            "/player/hello.html",
        ):
            for method in ("GET", "POST"):
                assert call(server, route, method=method, token=TOKEN).status == 404
        for headers in ({"Host": "evil.example"}, {"Host": "localhost:8780"}):
            assert (
                call(
                    server,
                    "/v1/recordings",
                    headers=headers,
                    method="POST",
                    token=TOKEN,
                ).status
                == 403
            )
        for token in (None, "wrong"):
            assert (
                call(
                    server, "/v1/recordings", method="POST", body=RECIPE, token=token
                ).status
                == 403
            )
        for invalid in (
            dict(play=True),
            dict(background={}),
            dict(speed=True),
            dict(voice="missing"),
            dict(input=" "),
            dict(input="x" * 8001),
            dict(response_format="../x"),
            dict(speed=float("nan")),
        ):
            response = call(
                server,
                "/v1/recordings",
                method="POST",
                body=RECIPE | invalid,
                token=TOKEN,
            )
            assert response.status == 400
        assert server.store.count == 0


@pytest.mark.parametrize(
    "value",
    [
        "http://mini",
        "https://localhost:1234",
        "https://127.0.0.1",
        "https://[::1]",
        "https://user:secret@mini",
        "https://mini/api",
    ],
)
def test_client_requires_remote_origin(value):
    with pytest.raises(ValueError):
        remote.origin_url(value)


def test_remote_cli_no_local_files_or_server_supplied_links(
    tmp_path, monkeypatch, capsys
):
    key = "a" * 48

    def post(origin, path, body, token):
        assert origin == ORIGIN and token == TOKEN
        if path.endswith("/cancel"):
            return {"id": key, "state": "cancelled"}
        assert json.loads(body)["input"] == "First. Second."
        return {
            "id": key,
            "state": "accepted",
            "browser_url": "http://localhost/attack",
        }

    monkeypatch.setattr(remote, "_post", post)
    cli.main(["speak", "First.\\nSecond.", "--controls"])
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["delivery"]["browser_url"] == f"{ORIGIN}/player/{key}.html"
    assert all(url.startswith(ORIGIN) for url in receipt["delivery"].values())
    assert "path" not in receipt and "file_uri" not in receipt
    assert "--local" in receipt["warning"]
    assert not (tmp_path / "agent-home").exists()
    cli.main(["cancel", key])
    assert json.loads(capsys.readouterr().out)["state"] == "cancelled"


def test_timeout_has_no_local_fallback_or_retry(monkeypatch, capsys):
    calls = []

    def stuck(*args):
        calls.append(1)
        time.sleep(0.3)

    monkeypatch.setattr(remote, "_post", stuck)
    monkeypatch.setattr(remote, "TIMEOUT", 0.04)
    monkeypatch.setattr(
        "agent_voice.speaking.Speaker", lambda: pytest.fail("local fallback")
    )
    start = time.monotonic()
    with pytest.raises(SystemExit):
        cli.main(["speak", "Hi"])
    assert time.monotonic() - start < 0.25 and calls == [1]
    assert "Acceptance unknown" in capsys.readouterr().err


def test_t3_embed_is_local_to_cli_and_contains_only_private_links(monkeypatch, capsys):
    from pathlib import Path

    key = "a" * 48
    monkeypatch.setattr(remote, "_post", lambda *_: {"id": key, "state": "accepted"})
    cli.main(["speak", "--t3", "--label", "Report <script>", "Private words"])
    receipt = json.loads(capsys.readouterr().out)
    page = Path(receipt["t3_html_path"]).read_text(encoding="utf-8")
    assert f'src="{ORIGIN}/stream/{key}"' in page
    assert f'href="{ORIGIN}/player/{key}.html"' in page
    assert "Report &lt;script&gt;" in page
    for forbidden in (TOKEN, "Private words", "localhost", "127.0.0.1", "<script>"):
        assert forbidden not in page


def test_local_override_keeps_file_and_speaker_workflow(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    def local(request):
        assert request.wait and request.play_after == 0
        return SimpleNamespace(to_dict=lambda: {"path": str(tmp_path / "ok.mp3")})

    monkeypatch.setattr(
        "agent_voice.speaking.Speaker", lambda: SimpleNamespace(speak=local)
    )
    monkeypatch.setattr(remote, "_post", lambda *_: pytest.fail("remote generation"))
    cli.main(["speak", "Local", "--local", "--wait", "-p"])
    assert json.loads(capsys.readouterr().out)["path"].endswith("ok.mp3")


@pytest.mark.parametrize(
    "options",
    [
        ["--wait"],
        ["-p"],
        ["--output", "x.wav"],
        ["--no-service"],
        ["--model-id", "kokoro"],
        ["--service-url", "http://localhost:8765"],
    ],
)
def test_remote_refuses_local_side_effects(options, monkeypatch, capsys):
    monkeypatch.setattr(remote, "_post", lambda *_: pytest.fail("remote generation"))
    with pytest.raises(SystemExit):
        cli.main(["speak", "Local file", *options])
    assert "--local" in capsys.readouterr().err


def test_gateway_failure_is_visible_and_does_not_restart_on_get(tmp_path, caplog):
    with running(tmp_path) as server:

        def fail(request):
            raise RuntimeError("private narration")

        server.store.model.synthesize_stream = fail
        key = submit(server)
        assert call(server, f"/recordings/{key}").status == 503
        assert call(server, f"/stream/{key}").status == 503
        assert call(server, f"/player/{key}.html").status == 503
        assert key not in caplog.text and "private narration" not in caplog.text
        assert not server.store.active


def test_offline_error_never_logs_token_or_text(monkeypatch, capsys):
    def offline(*args):
        raise OSError(f"{TOKEN} private narration")

    monkeypatch.setattr(remote, "_post", offline)
    monkeypatch.setattr("agent_voice.speaking.Speaker", lambda: pytest.fail("fallback"))
    with pytest.raises(SystemExit):
        cli.main(["speak", "private narration"])
    assert capsys.readouterr().err == "Error: Remote speech unavailable\n"


def test_third_job_enters_scheduler_before_first_two_finish(tmp_path):
    with running(tmp_path) as server:
        waiting = {name: threading.Event() for name in ("first", "second", "short")}

        def stream(model, request, cancelled):
            waiting[request.text].set()
            assert model.gate.wait(5)
            yield Speech(np.full(2400, 0.5), 24000, 0.1)

        server.store.inference.stream = stream
        for name, ready in waiting.items():
            submit(server, dict(RECIPE, input=name))
            assert ready.wait(2)


def test_paused_listener_can_resume_after_request_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway.GatewayHandler, "timeout", 0.25)
    with running(tmp_path) as server:

        def large_block(request):
            yield Speech(np.full(2_400_000, 0.5, dtype=np.float32), 24000, 0.1)
            assert server.store.model.gate.wait(5)

        server.store.model.synthesize_stream = large_block
        key = submit(server)
        with call(server, f"/stream/{key}") as live:
            assert live.read(44).startswith(b"RIFF")
            time.sleep(0.6)
            server.store.model.gate.set()
            assert len(live.read()) == 4_800_000


def test_t3_cache_keeps_recent_embeds_and_unrelated_files():
    from agent_voice.delivery import prepare_t3_embed
    from agent_voice.paths import project_root

    folder = project_root() / "t3"
    folder.mkdir(parents=True, exist_ok=True)
    unrelated = folder / "readme.html"
    unrelated.write_text("keep")
    links = {"browser_url": ORIGIN + "/player", "audio_url": ORIGIN + "/audio"}
    for i in range(66):
        latest = prepare_t3_embed(str(i), links)
    assert latest.is_file() and len(list(folder.glob("embed-*.html"))) == 64
    assert unrelated.read_text() == "keep"


def test_cache_updates_recency_without_scanning_after_startup(tmp_path, monkeypatch):
    from pathlib import Path
    import os

    keys = [str(i) * 48 for i in range(3)]
    files = [tmp_path / f"{key}.wav" for key in keys]
    for i, key in enumerate(keys[:2]):
        (tmp_path / f"{key}.json").write_text(json.dumps(RECIPE))
        files[i].write_bytes(b"audio")
        os.utime(files[i], (i + 1, i + 1))
    monkeypatch.setattr(gateway, "CACHE_BYTES", 10)
    store = gateway.Recordings(tmp_path, Model())
    try:
        with monkeypatch.context() as guard:
            guard.setattr(Path, "iterdir", lambda _: pytest.fail("directory scan"))
            store.resolve(keys[0])
            files[2].write_bytes(b"audio")
            store._prune(files[2])
            assert store.cache_bytes == 10
            assert files[0].exists() and not files[1].exists()
            assert (tmp_path / f"{keys[1]}.json").exists()
            # A replaced item must only count once.
            files[2].write_bytes(b"new")
            store._prune(files[2])
            assert store.cache_bytes == 8
    finally:
        store.close()
    monkeypatch.setattr(gateway, "CACHE_BYTES", 3)
    restarted = gateway.Recordings(tmp_path, Model())
    try:
        assert restarted.cache_bytes == 3
        assert files[2].exists() and not files[0].exists()
    finally:
        restarted.close()


def test_oversize_replay_never_restarts_inference(tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "MAX_PCM", 100)
    with running(tmp_path) as server:
        key = server.store.submit(RECIPE)
        assert call(server, "/recordings/" + key).status == 413
        assert len(server.store.model.requests) == 1
    with running(tmp_path) as restarted:
        assert call(restarted, "/recordings/" + key).status == 413
        assert call(restarted, "/stream/" + key).status == 413
        assert not restarted.store.model.requests


def test_explicit_remote_invalid_input_never_submits_and_disk_error_keeps_id(
    monkeypatch, capsys
):
    calls = []

    def submit_once(payload):
        calls.append(payload)
        return {
            "backend": "remote",
            "id": "a" * 48,
            "delivery": remote.delivery_urls(ORIGIN, "a" * 48),
        }

    monkeypatch.setattr(remote, "request_remote", submit_once)
    with pytest.raises(SystemExit):
        cli.main(["speak", "--t3", " "])
    assert not calls

    def disk_full(*args):
        raise OSError("Disk full")

    monkeypatch.setattr("agent_voice.t3.prepare_t3_embed", disk_full)
    cli.main(["speak", "--t3", "hello"])
    result = json.loads(capsys.readouterr().out)
    assert len(calls) == 1 and result["t3_mode"] == "link"
    assert result["warning"] and result["id"] == "a" * 48
