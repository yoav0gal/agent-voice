import json
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest

from agent_voice import audio as audio_module
from agent_voice import client, service
from agent_voice.client import (
    ServiceUnavailable,
    ensure_service,
    health_check,
    request_speech,
    request_speech_background,
    set_service_timeout,
    stop_service,
    validate_service_url,
)
from agent_voice.media import generating_audio
from agent_voice.paths import pending_generation_path, streaming_pcm_path
from agent_voice.config import update_defaults
from agent_voice.model import (
    ModelDescriptor,
    ModelSelection,
    NamedVoice,
    Speech,
    VoiceCatalog,
)
from agent_voice.viewer import language_path, publish_language, publish_source
from agent_voice.service import create_server, serve, validate_payload


@contextmanager
def _running_server(model):
    server = create_server(model, "127.0.0.1", 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_openai_shaped_payload_is_validated():
    request = validate_payload(
        {"input": "hello", "voice": "af_heart", "speed": 1, "response_format": "MP3"}
    )
    assert request.text == "hello"
    assert request.speed == 1.0
    assert request.audio_format == "mp3"
    assert request.play is False


def test_payload_uses_saved_defaults(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    update_defaults(voice="bf_emma", speed=1.15, format="m4a")

    request = validate_payload({"input": "hello"})

    assert request.voice == "bf_emma"
    assert request.speed == 1.15
    assert request.audio_format == "m4a"


def test_legacy_payload_aliases_are_not_used(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    update_defaults(format="m4a")

    with pytest.raises(ValueError, match="input must be a string"):
        validate_payload({"text": "hello"})

    request = validate_payload({"input": "hello", "format": "wav"})
    assert request.audio_format == "m4a"


@pytest.mark.parametrize(
    "payload,message",
    [
        ({"input": None}, "input must be a string"),
        ({"input": "hello", "speed": None}, "speed must be a number"),
        ({"input": "hello", "play": "false"}, "play must be a boolean"),
        ({"input": "hello", "response_format": "flac"}, "response_format must be"),
    ],
)
def test_bad_payloads_are_rejected(payload, message):
    with pytest.raises(ValueError, match=message):
        validate_payload(payload)


def test_remote_bind_is_rejected():
    with pytest.raises(ValueError, match="only binds to localhost"):
        serve(object(), "0.0.0.0", 8765)


@pytest.mark.parametrize("port", (-1, 65_536, True, 1.5))
def test_server_rejects_invalid_ports(port):
    with pytest.raises(ValueError, match="Port must be an integer"):
        create_server(object(), "127.0.0.1", port)


def test_serve_reports_the_actual_bound_port_and_recovers_interrupted_generation(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    events = []
    recordings = tmp_path / "recordings"
    recordings.mkdir()
    abandoned = recordings / "abandoned.mp3"
    completed = recordings / "completed.mp3"
    abandoned.write_bytes(generating_audio("mp3"))
    completed.write_bytes(b"completed")
    for recording in (abandoned, completed):
        pending_generation_path(recording).touch()
        streaming_pcm_path(recording).write_bytes(b"pcm")

    class FakeServer:
        server_port = 49_123

        def serve_until_idle(self):
            events.append("serve")

        def server_close(self):
            events.append("close")

    monkeypatch.setattr(service, "create_server", lambda *args: FakeServer())

    service.serve(object(), "127.0.0.1", 0)

    assert "http://127.0.0.1:49123" in capsys.readouterr().out
    assert events == ["serve", "close"]
    assert not abandoned.exists()
    assert completed.read_bytes() == b"completed"
    for recording in (abandoned, completed):
        assert not pending_generation_path(recording).exists()
        assert not streaming_pcm_path(recording).exists()


@pytest.mark.parametrize(
    "service_url",
    [
        "https://localhost:8765",
        "http://example.com:8765",
        "http://user@localhost:8765",
        "http://localhost:8765/path",
        "http://localhost:8765?query",
        "http://localhost:8765#fragment",
        "http://localhost:8765:extra",
        "http://localhost:70000",
    ],
)
def test_service_url_rejects_non_local_or_ambiguous_syntax(service_url):
    with pytest.raises(ValueError, match="Agent Voice service URL"):
        validate_service_url(service_url)


@pytest.mark.parametrize(
    "host_template",
    [
        "localhost:{port}?extra",
        "localhost:{port}#fragment",
        "user@localhost:{port}",
        "localhost:{port}/path",
        "localhost:{port}:extra",
        "localhost:{port},attacker.example",
        "localhost",
        "localhost:{wrong_port}",
    ],
)
def test_host_header_rejects_extra_or_mismatched_syntax(host_template):
    with _running_server(object()) as (server, url):
        port = server.server_port
        request = urllib.request.Request(
            f"{url}/health",
            headers={
                "Host": host_template.format(port=port, wrong_port=port + 1),
            },
        )
        with pytest.raises(urllib.error.HTTPError) as rejected:
            urllib.request.urlopen(request, timeout=1)
        assert rejected.value.code == 403
        assert json.loads(rejected.value.read())["error"] == "Host must be localhost"


def test_legacy_speak_endpoint_is_not_available():
    with _running_server(object()) as (_, url):
        request = urllib.request.Request(
            f"{url}/speak",
            data=b'{"input":"hello"}',
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as rejected:
            urllib.request.urlopen(request, timeout=1)
        assert rejected.value.code == 404
        assert json.loads(rejected.value.read())["error"] == "Not found"


def test_health_and_speech_contract(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))

    class FakeModel:
        descriptor = ModelDescriptor(
            selection=ModelSelection("test-model", "test-variant"),
            display_name="Test Model",
            runtime="test-runtime",
            capabilities=frozenset(),
        )

        def voice_catalog(self):
            return VoiceCatalog(
                named=(NamedVoice("af_heart"),),
                default=NamedVoice("af_heart"),
                accepts_reference_audio=False,
            )

        def synthesize_stream(self, request):
            assert request.text == "hello from the client"
            yield Speech(np.zeros(2_400, dtype=np.float32), 24_000, 0.01)

    with _running_server(FakeModel()) as (server, url):
        health = health_check(url)
        hostile_host = urllib.request.Request(
            f"{url}/health",
            headers={"Host": f"attacker.example:{server.server_port}"},
        )
        with pytest.raises(urllib.error.HTTPError) as hostile:
            urllib.request.urlopen(hostile_host, timeout=1)
        ensure_service(
            url,
            ModelSelection("test-model", "test-variant"),
            None,
        )
        assert server.idle_timeout_seconds is None
        ensure_service(
            url,
            ModelSelection("test-model", "test-variant"),
            2.5,
        )
        assert server.idle_timeout_seconds is None
        set_service_timeout(url, 2.5)
        assert server.idle_timeout_seconds == 150
        unsafe_request = urllib.request.Request(
            f"{url}/v1/audio/speech",
            data=b'{"input":"browser request"}',
            headers={"Content-Type": "text/plain"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as unsafe:
            urllib.request.urlopen(unsafe_request, timeout=1)
        result = request_speech(
            url,
            "hello from the client",
            tmp_path / "service.wav",
            "wav",
            "af_heart",
            1.0,
            "en-us",
        )

    assert health["service"] == "agent-voice"
    assert health["engine"] == "test-runtime"
    assert health["model"] == "Test Model"
    assert health["model_id"] == "test-model"
    assert health["variant"] == "test-variant"
    assert health["recording_root"] == str(tmp_path / "recordings")
    assert health["service_timeout_minutes"] is None
    assert hostile.value.code == 403
    assert json.loads(hostile.value.read())["error"] == "Host must be localhost"
    assert unsafe.value.code == 400
    assert (
        json.loads(unsafe.value.read())["error"]
        == "Content-Type must be application/json"
    )
    assert result.backend == "service"
    assert result.speed == 1.0
    assert result.sample_rate == 24_000
    assert result.duration_seconds == 0.1
    assert (tmp_path / "service.wav").stat().st_size > 44


def test_service_accepts_50_000_unicode_characters(tmp_path):
    text = "א" * 50_000

    class FakeModel:
        def synthesize_stream(self, request):
            assert request.text == text
            yield Speech(np.zeros(240, dtype=np.float32), 24_000, 0.01)

    with _running_server(FakeModel()) as (_, url):
        result = request_speech(
            url,
            text,
            tmp_path / "unicode.wav",
            "wav",
            "af_heart",
            1.0,
            "en-us",
        )

    assert result.path.exists()


@pytest.mark.parametrize("audio_format", ("wav", "mp3", "opus", "m4a"))
def test_background_speech_returns_before_generation_finishes(
    tmp_path, monkeypatch, audio_format
):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    destination = tmp_path / "recordings" / f"live.{audio_format}"
    destination.parent.mkdir()
    destination.touch()
    generation_waiting = threading.Event()
    finish_generation = threading.Event()

    class StreamingModel:
        descriptor = ModelDescriptor(
            selection=ModelSelection("test-model", "test-variant"),
            display_name="Test Model",
            runtime="test-runtime",
            capabilities=frozenset(),
        )

        def synthesize_stream(self, request):
            assert request.text == "stream this"
            yield Speech(np.ones(240, dtype=np.float32) * 0.25, 24_000, 0.01)
            generation_waiting.set()
            assert finish_generation.wait(timeout=2)
            yield Speech(np.ones(240, dtype=np.float32) * 0.5, 24_000, 0.01)

    with _running_server(StreamingModel()) as (_, url):
        recording = request_speech_background(
            url,
            "stream this",
            destination,
            audio_format,
            "af_heart",
            1.0,
            "en-us",
            selection=ModelSelection("test-model", "test-variant"),
        )
        assert generation_waiting.wait(timeout=1)
        assert recording.path == destination.resolve()
        assert pending_generation_path(destination).is_file()
        assert streaming_pcm_path(destination).stat().st_size == 480
        assert audio_module._decode_for_playback(destination)

        finish_generation.set()
        deadline = time.monotonic() + 2
        while (
            pending_generation_path(destination).is_file()
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)

    assert not pending_generation_path(destination).exists()
    assert audio_module._decode_for_playback(destination)


def test_background_speech_rejects_a_different_client_recording_root(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path / "service"))
    destination = tmp_path / "client" / "mismatch.mp3"

    class StreamingModel:
        descriptor = ModelDescriptor(
            selection=ModelSelection("test-model", "test-variant"),
            display_name="Test Model",
            runtime="test-runtime",
            capabilities=frozenset(),
        )

    with _running_server(StreamingModel()) as (_, url):
        with pytest.raises(ServiceUnavailable, match="recording directory mismatch"):
            request_speech_background(
                url,
                "do not start",
                destination,
                "mp3",
                "af_heart",
                1.0,
                "en-us",
                selection=ModelSelection("test-model", "test-variant"),
            )

    assert not destination.exists()


def test_failed_background_generation_releases_the_reserved_recording(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    destination = tmp_path / "recordings" / "failed.mp3"
    destination.parent.mkdir()
    destination.touch()
    generation_waiting = threading.Event()
    fail_generation = threading.Event()

    class FailingModel:
        descriptor = ModelDescriptor(
            selection=ModelSelection("test-model", "test-variant"),
            display_name="Test Model",
            runtime="test-runtime",
            capabilities=frozenset(),
        )

        def synthesize_stream(self, _request):
            yield Speech(np.ones(240, dtype=np.float32) * 0.25, 24_000, 0.01)
            generation_waiting.set()
            assert fail_generation.wait(timeout=2)
            raise RuntimeError("generation failed")

    with _running_server(FailingModel()) as (_, url):
        request_speech_background(
            url,
            "fail",
            destination,
            "mp3",
            "af_heart",
            1.0,
            "en-us",
            selection=ModelSelection("test-model", "test-variant"),
        )
        assert generation_waiting.wait(timeout=1)
        fail_generation.set()
        deadline = time.monotonic() + 1
        while (
            pending_generation_path(destination).is_file()
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)

    assert not destination.exists()
    assert not pending_generation_path(destination).exists()


def test_background_speech_rejects_invalid_input_before_started_receipt(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    destination = tmp_path / "recordings" / "invalid.mp3"
    destination.parent.mkdir()
    destination.touch()

    class InvalidModel:
        descriptor = ModelDescriptor(
            selection=ModelSelection("test-model", "test-variant"),
            display_name="Test Model",
            runtime="test-runtime",
            capabilities=frozenset(),
        )

        def synthesize_stream(self, _request):
            raise ValueError("invalid voice")
            yield

    with _running_server(InvalidModel()) as (_, url):
        with pytest.raises(ValueError, match="invalid voice"):
            request_speech_background(
                url,
                "fail before start",
                destination,
                "mp3",
                "missing",
                1.0,
                "en-us",
                selection=ModelSelection("test-model", "test-variant"),
            )

    assert not destination.exists()
    assert not pending_generation_path(destination).exists()
    assert not streaming_pcm_path(destination).exists()


def test_health_remains_available_while_speech_is_running(tmp_path):
    synthesis_started = threading.Event()
    finish_synthesis = threading.Event()
    speech_errors = []

    class BlockingModel:
        descriptor = ModelDescriptor(
            selection=ModelSelection("test-model", "test-variant"),
            display_name="Test Model",
            runtime="test-runtime",
            capabilities=frozenset(),
        )

        def synthesize_stream(self, request):
            synthesis_started.set()
            assert finish_synthesis.wait(timeout=2)
            yield Speech(np.zeros(2_400, dtype=np.float32), 24_000, 0.01)

    with _running_server(BlockingModel()) as (_, url):

        def speak():
            try:
                request_speech(
                    url,
                    "hello from the client",
                    tmp_path / "service.wav",
                    "wav",
                    "af_heart",
                    1.0,
                    "en-us",
                )
            except Exception as error:  # pragma: no cover - asserted below
                speech_errors.append(error)

        worker = threading.Thread(target=speak, daemon=True)
        worker.start()
        try:
            assert synthesis_started.wait(timeout=1)
            health = health_check(url, timeout=0.5)
            assert health["status"] == "ok"
        finally:
            finish_synthesis.set()
            worker.join(timeout=2)

    assert not speech_errors
    assert not worker.is_alive()


def test_idle_server_waits_for_an_active_request():
    request_started = threading.Event()
    finish_request = threading.Event()

    class BlockingModel:
        descriptor = ModelDescriptor(
            selection=ModelSelection("test-model", "test-variant"),
            display_name="Test Model",
            runtime="test-runtime",
            capabilities=frozenset(),
        )

        def voice_catalog(self):
            request_started.set()
            assert finish_request.wait(timeout=2)
            return VoiceCatalog(
                named=(NamedVoice("af_heart"),),
                default=NamedVoice("af_heart"),
                accepts_reference_audio=False,
            )

    server = create_server(BlockingModel(), "127.0.0.1", 0, idle_timeout_seconds=0.05)
    thread = threading.Thread(target=server.serve_until_idle, daemon=True)
    thread.start()
    request = threading.Thread(
        target=lambda: urllib.request.urlopen(
            f"http://127.0.0.1:{server.server_port}/voices", timeout=2
        ).read(),
        daemon=True,
    )
    request.start()
    try:
        assert request_started.wait(timeout=1)
        time.sleep(0.1)
        assert thread.is_alive()
    finally:
        finish_request.set()
        request.join(timeout=2)
        thread.join(timeout=2)
        server.server_close()

    assert not request.is_alive()
    assert not thread.is_alive()


def test_health_rejects_a_non_agent_voice_service(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self):
            return b'{"status":"ok"}'

    monkeypatch.setattr("urllib.request.urlopen", lambda *args, **kwargs: Response())
    with pytest.raises(ServiceUnavailable, match="invalid response"):
        health_check("http://127.0.0.1:8765")


def test_idle_server_stops_after_timeout():
    class FakeModel:
        pass

    server = create_server(FakeModel(), "127.0.0.1", 0, idle_timeout_seconds=0.05)
    thread = threading.Thread(target=server.serve_until_idle, daemon=True)
    thread.start()
    thread.join(timeout=1)
    server.server_close()

    assert not thread.is_alive()


def test_service_stop_is_idempotent():
    model = SimpleNamespace(
        descriptor=ModelDescriptor(
            selection=ModelSelection("test-model", "test-variant"),
            display_name="Test Model",
            runtime="test-runtime",
            capabilities=frozenset(),
        )
    )
    server = create_server(model, "127.0.0.1", 0)
    url = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_until_idle)
    thread.start()
    try:
        assert stop_service(url) is True
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert stop_service(url) is False
    finally:
        server.server_close()


@pytest.mark.parametrize(
    ("idle_timeout", "message"),
    [
        (2.5, "2.5 minute idle timeout"),
        (None, "no idle timeout"),
    ],
)
def test_service_starts_without_a_window_and_waits_for_health(
    tmp_path, monkeypatch, capsys, idle_timeout, message
):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    monkeypatch.setattr(client, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(client.subprocess, "CREATE_NO_WINDOW", 123, raising=False)
    checks = 0
    captured = {}

    def check(*args, **kwargs):
        nonlocal checks
        checks += 1
        if checks == 1:
            raise ServiceUnavailable("not running")
        return {
            "status": "ok",
            "service": "agent-voice",
            "model_id": "kokoro",
            "variant": "int8",
        }

    class Process:
        returncode = None

        def poll(self):
            return None

    def popen(command, **options):
        captured["command"] = command
        captured["options"] = options
        return Process()

    monkeypatch.setattr(client, "health_check", check)
    monkeypatch.setattr(client.subprocess, "Popen", popen)
    monkeypatch.setattr(client.time, "sleep", lambda _: None)

    result = ensure_service(
        "http://127.0.0.1:9876",
        ModelSelection("kokoro", "int8"),
        idle_timeout,
        startup_timeout=1,
    )

    assert result["status"] == "ok"
    assert message in capsys.readouterr().err
    expected_command = [
        captured["command"][0],
        "-m",
        "agent_voice",
        "serve",
        "--host",
        "127.0.0.1",
        "--port",
        "9876",
        "--model-id",
        "kokoro",
        "--variant",
        "int8",
    ]
    if idle_timeout is not None:
        expected_command.extend(["--idle-timeout", str(idle_timeout)])
    assert captured["command"] == expected_command
    assert captured["options"]["stdin"] is subprocess.DEVNULL
    assert captured["options"]["stdout"] is subprocess.DEVNULL
    assert captured["options"]["stderr"] is subprocess.DEVNULL
    assert captured["options"]["creationflags"] == 123
    assert "start_new_session" not in captured["options"]


def test_failed_service_startup_terminates_the_detached_process(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    monkeypatch.setattr(
        client,
        "health_check",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            ServiceUnavailable("not running")
        ),
    )
    times = iter((0.0, 2.0))
    monkeypatch.setattr(client.time, "monotonic", lambda: next(times))
    events = []

    class Process:
        returncode = None

        def poll(self):
            return None

        def terminate(self):
            events.append("terminate")

        def wait(self, timeout):
            events.append(("wait", timeout))
            return 0

    monkeypatch.setattr(client.subprocess, "Popen", lambda *args, **kwargs: Process())

    with pytest.raises(ServiceUnavailable, match="did not become ready"):
        ensure_service(
            "http://127.0.0.1:9876",
            ModelSelection("kokoro", "int8"),
            2.5,
            startup_timeout=1,
        )

    assert events == ["terminate", ("wait", 2)]


def test_hung_service_process_is_killed_after_termination_timeout():
    events = []

    class Process:
        def poll(self):
            return None

        def terminate(self):
            events.append("terminate")

        def wait(self, timeout):
            events.append(("wait", timeout))
            if events.count(("wait", timeout)) == 1:
                raise subprocess.TimeoutExpired("agent-voice", timeout)
            return 0

        def kill(self):
            events.append("kill")

    client._terminate_process(Process())

    assert events == [
        "terminate",
        ("wait", 2),
        "kill",
        ("wait", 2),
    ]


def test_running_service_with_another_model_is_not_reused(monkeypatch):
    monkeypatch.setattr(
        client,
        "health_check",
        lambda *args, **kwargs: {
            "status": "ok",
            "service": "agent-voice",
            "model_id": "kokoro",
            "variant": "int8",
        },
    )
    monkeypatch.setattr(
        client.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail("mismatched service must not be reused"),
    )

    with pytest.raises(ServiceUnavailable, match="requested kokoro/fp16"):
        ensure_service(
            "http://127.0.0.1:9876",
            ModelSelection("kokoro", "fp16"),
            2.5,
            startup_timeout=1,
        )


def test_speech_request_rejects_a_mismatched_running_model(tmp_path, monkeypatch):
    monkeypatch.setattr(
        client,
        "health_check",
        lambda *args, **kwargs: {
            "status": "ok",
            "service": "agent-voice",
            "model_id": "kokoro",
            "variant": "int8",
        },
    )
    monkeypatch.setattr(
        client.urllib.request,
        "urlopen",
        lambda *args, **kwargs: pytest.fail("mismatch must fail before synthesis"),
    )

    with pytest.raises(ServiceUnavailable, match="requested kokoro/fp16"):
        request_speech(
            "http://127.0.0.1:9876",
            "hello",
            tmp_path / "speech.wav",
            "wav",
            "af_heart",
            1.0,
            "en-us",
            selection=ModelSelection("kokoro", "fp16"),
        )


SELECTION = ModelSelection("test-model", "test-variant")
DESCRIPTOR = ModelDescriptor(
    selection=SELECTION,
    display_name="Test Model",
    runtime="test-runtime",
    capabilities=frozenset(),
)


def _speech(seconds=0.01):
    return Speech(np.ones(int(24_000 * seconds), dtype=np.float32) / 4, 24_000, 0.01)


def _reservation(tmp_path, monkeypatch, name="live.wav"):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    destination = tmp_path / "recordings" / name
    destination.parent.mkdir(exist_ok=True)
    destination.touch()
    return destination


def _start(url, destination, text="text", **options):
    return request_speech_background(
        url,
        text,
        destination,
        "wav",
        "af_heart",
        1.0,
        "en-us",
        selection=SELECTION,
        **options,
    )


def _wait_until(condition, timeout=3):
    deadline = time.monotonic() + timeout
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert condition()


def test_short_request_gets_audio_while_a_long_recording_generates(
    tmp_path, monkeypatch
):
    long = _reservation(tmp_path, monkeypatch, "long.wav")
    short = _reservation(tmp_path, monkeypatch, "short.wav")
    finish_long = threading.Event()
    active = []
    overlaps = []

    class Model:
        descriptor = DESCRIPTOR

        def synthesize_stream(self, request):
            count = 1 if request.text == "short" else 500
            for _ in range(count):
                if finish_long.is_set():
                    return
                active.append(request.text)
                overlaps.append(len(active))
                time.sleep(0.01)
                active.pop()
                yield _speech(1)

    with _running_server(Model()) as (_, url):
        _start(url, long, "long")
        _start(url, short, "short", timeout=2)
        _wait_until(lambda: not pending_generation_path(short).exists())
        assert pending_generation_path(long).is_file()
        finish_long.set()
        _wait_until(lambda: not pending_generation_path(long).exists())

    assert max(overlaps) == 1
    assert audio_module._decode_for_playback(short)


def test_queue_runs_the_recording_that_is_due_first():
    queue = service.InferenceQueue()
    release = threading.Event()
    running = threading.Event()
    order = []

    def block():
        running.set()
        assert release.wait(timeout=2)

    def never():
        return False

    threads = [threading.Thread(target=queue.run, args=(0, block, never))]
    threads[0].start()
    assert running.wait(timeout=1)
    for due in (30, 10, 20):
        thread = threading.Thread(
            target=queue.run, args=(due, lambda due=due: order.append(due), never)
        )
        thread.start()
        threads.append(thread)
    _wait_until(lambda: len(queue._waiting) == 3)
    release.set()
    for thread in threads:
        thread.join(timeout=2)

    assert order == [10, 20, 30]


def test_queue_continues_after_failure_and_cancellation():
    queue = service.InferenceQueue()

    with pytest.raises(RuntimeError, match="broken"):
        queue.run(
            0, lambda: (_ for _ in ()).throw(RuntimeError("broken")), lambda: False
        )
    with pytest.raises(service.GenerationCancelled):
        queue.run(0, lambda: None, lambda: True)

    assert queue.run(0, lambda: "next", lambda: False) == "next"


def test_busy_service_accepts_background_speech_before_audio_exists(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(service, "BACKGROUND_ACCEPT_SECONDS", 0.05)
    destination = _reservation(tmp_path, monkeypatch)
    release = threading.Event()

    class Model:
        descriptor = DESCRIPTOR

        def synthesize_stream(self, _request):
            assert release.wait(timeout=3)
            yield _speech()

    with _running_server(Model()) as (_, url):
        recording = _start(url, destination, timeout=2)
        assert recording.path == destination.resolve()
        assert pending_generation_path(destination).is_file()
        assert streaming_pcm_path(destination).stat().st_size == 0
        release.set()
        _wait_until(lambda: not pending_generation_path(destination).exists())

    assert audio_module._decode_for_playback(destination)


def test_client_timeout_keeps_the_generation_the_service_owns(tmp_path, monkeypatch):
    destination = _reservation(tmp_path, monkeypatch)
    release = threading.Event()
    generations = []

    class Model:
        descriptor = DESCRIPTOR

        def synthesize_stream(self, request):
            generations.append(request.text)
            assert release.wait(timeout=3)
            yield _speech()

    with _running_server(Model()) as (_, url):
        recording = _start(url, destination, timeout=0.2)
        assert recording.backend == "service"
        release.set()
        _wait_until(lambda: not pending_generation_path(destination).exists())

    assert generations == ["text"]
    assert audio_module._decode_for_playback(destination)


def test_dead_service_releases_its_files_for_the_fallback(tmp_path, monkeypatch):
    destination = _reservation(tmp_path, monkeypatch)
    pending_generation_path(destination).touch()
    streaming_pcm_path(destination).touch()
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{unused.getsockname()[1]}"

    assert client._service_owns_generation(url, destination) is False
    assert not pending_generation_path(destination).exists()
    assert not streaming_pcm_path(destination).exists()


def test_slow_health_check_does_not_release_a_running_generation(tmp_path, monkeypatch):
    destination = _reservation(tmp_path, monkeypatch)
    pending_generation_path(destination).touch()

    def slow(*_args, **_kwargs):
        raise ServiceUnavailable("slow") from TimeoutError("timed out")

    monkeypatch.setattr(client, "health_check", slow)

    assert client._service_owns_generation("http://127.0.0.1:1", destination) is True
    assert pending_generation_path(destination).is_file()


def test_deleting_the_recording_cancels_its_generation(tmp_path, monkeypatch):
    destination = _reservation(tmp_path, monkeypatch)
    generated = []

    class Model:
        descriptor = DESCRIPTOR

        def synthesize_stream(self, _request):
            for index in range(500):
                generated.append(index)
                time.sleep(0.01)
                yield _speech()

    with _running_server(Model()) as (_, url):
        _start(url, destination)
        publish_source(destination, "text")
        publish_language(destination, "en-us")
        destination.unlink()
        _wait_until(lambda: not pending_generation_path(destination).exists())

    assert len(generated) < 500
    # Without a language the viewer does not generate the recording again.
    assert not language_path(destination).exists()
    assert not destination.exists()
    assert not streaming_pcm_path(destination).exists()


def test_disconnected_client_cancels_waiting_speech():
    generated = []
    closed = threading.Event()

    class Model:
        descriptor = DESCRIPTOR

        def synthesize_stream(self, _request):
            try:
                for index in range(500):
                    generated.append(index)
                    time.sleep(0.01)
                    yield _speech()
            finally:
                closed.set()

    body = b'{"input":"text","response_format":"wav"}'
    with _running_server(Model()) as (server, _):
        with socket.create_connection(("127.0.0.1", server.server_port)) as connection:
            connection.sendall(
                b"POST /v1/audio/speech HTTP/1.1\r\n"
                + f"Host: 127.0.0.1:{server.server_port}\r\n".encode()
                + b"Content-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\n\r\n".encode()
                + body
            )
            _wait_until(lambda: generated)
        assert closed.wait(timeout=2)

    assert len(generated) < 500


def test_stopping_the_service_cleans_up_running_generations(tmp_path, monkeypatch):
    destination = _reservation(tmp_path, monkeypatch)

    class Model:
        descriptor = DESCRIPTOR

        def synthesize_stream(self, _request):
            while True:
                time.sleep(0.01)
                yield _speech()

    with _running_server(Model()) as (_, url):
        _start(url, destination)

    assert not destination.exists()
    assert not pending_generation_path(destination).exists()
    assert not streaming_pcm_path(destination).exists()


def test_validated_background_speech_gets_its_receipt_before_audio(
    tmp_path, monkeypatch
):
    destination = _reservation(tmp_path, monkeypatch)
    release = threading.Event()

    class Model:
        descriptor = DESCRIPTOR

        def validate(self, request):
            assert request.voice == NamedVoice("af_heart")

        def synthesize_stream(self, _request):
            assert release.wait(timeout=5)
            yield _speech()

    with _running_server(Model()) as (_, url):
        started = time.monotonic()
        _start(url, destination)
        # Generous for busy CI machines; far below any wait for audio.
        assert time.monotonic() - started < 1
        # A player that opens the recording now must wait for the live stream.
        assert pending_generation_path(destination).is_file()
        assert streaming_pcm_path(destination).stat().st_size == 0
        release.set()
        _wait_until(lambda: not pending_generation_path(destination).exists())

    assert destination.read_bytes() != generating_audio("wav")
    assert audio_module._decode_for_playback(destination)


def test_validation_failure_is_reported_instead_of_a_receipt(tmp_path, monkeypatch):
    destination = _reservation(tmp_path, monkeypatch)

    class Model:
        descriptor = DESCRIPTOR

        def validate(self, _request):
            raise ValueError("Unknown voice 'missing'")

        def synthesize_stream(self, _request):
            pytest.fail("an invalid request must not be generated")

    with _running_server(Model()) as (_, url):
        with pytest.raises(ValueError, match="Unknown voice"):
            _start(url, destination)

    assert not destination.exists()
    assert not pending_generation_path(destination).exists()
    assert not streaming_pcm_path(destination).exists()


def test_recording_deleted_during_encoding_is_not_recreated(tmp_path, monkeypatch):
    destination = _reservation(tmp_path, monkeypatch)
    write_audio = service.write_audio

    def delete_while_encoding(*args):
        destination.unlink()
        return write_audio(*args)

    monkeypatch.setattr(service, "write_audio", delete_while_encoding)

    class Model:
        descriptor = DESCRIPTOR

        def synthesize_stream(self, _request):
            yield _speech()

    with _running_server(Model()) as (_, url):
        try:
            _start(url, destination)
        except ServiceUnavailable:
            pass  # Deleted before the client checked its receipt.
        _wait_until(lambda: not pending_generation_path(destination).exists())

    assert [path.name for path in destination.parent.glob("*live*")] == []
    assert [path.name for path in destination.parent.glob(".*live*")] == []


def test_duplicate_background_claim_preserves_the_owner(tmp_path, monkeypatch):
    destination = _reservation(tmp_path, monkeypatch)
    pending = pending_generation_path(destination)
    pending.touch()
    pcm = streaming_pcm_path(destination)
    pcm.write_bytes(b"owned")
    with _running_server(SimpleNamespace(descriptor=DESCRIPTOR)) as (_, url):
        with pytest.raises(ValueError, match="already in progress"):
            _start(url, destination)
    assert pending.is_file() and destination.is_file()
    assert pcm.read_bytes() == b"owned"


def test_reset_health_check_does_not_start_a_duplicate(tmp_path, monkeypatch):
    destination = _reservation(tmp_path, monkeypatch)
    pending_generation_path(destination).touch()

    def reset(*args, **kwargs):
        raise ServiceUnavailable("reset") from ConnectionResetError()

    monkeypatch.setattr(client, "health_check", reset)
    assert client._service_owns_generation("http://127.0.0.1:1", destination)
    assert pending_generation_path(destination).exists()
