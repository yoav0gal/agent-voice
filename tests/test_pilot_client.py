"""Mac client packaging and single-submission T3 handoff."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import threading
import zipfile

import pytest

from agent_voice import pilot_client, remote, t3
from agent_voice.config import update_defaults


@pytest.fixture
def submitted(monkeypatch):
    requests = []
    key = "e" * 48
    monkeypatch.setenv("AGENT_VOICE_REMOTE_URL", "https://private.example:1234")
    monkeypatch.setenv("AGENT_VOICE_REMOTE_TOKEN", "unit_test_token_" * 3)

    def post(origin, path, data, token):
        assert path == "/v1/recordings"
        requests.append(json.loads(data))
        return {"state": "accepted", "id": key}

    monkeypatch.setattr(remote, "_post", post)
    update_defaults(voice="toby", speed=1.5)
    return requests


def test_client_inline_single_submission(submitted, monkeypatch, capsys):
    def complete(key, consume, **kwargs):
        consume(b"ID3")
        return {}

    monkeypatch.setattr(remote, "stream_inline_audio", complete)
    pilot_client.main(
        ["speak", "--t3-inline", "--label", "<label>", "Good morning. שלום!"]
    )
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["t3_mode"] == "inline"
    assert Path(receipt["t3_audio_path"]).read_bytes() == b"ID3"
    assert len(submitted) == 1
    assert submitted[0] == dict(
        input="Good morning. שלום!",
        voice="toby",
        speed=1.5,
        lang="auto",
        label="<label>",
        response_format="mp3",
    )
    page = Path(receipt["t3_html_path"]).read_text(encoding="utf-8")
    assert 'src="data:audio/mpeg;base64,SUQz"' in page
    assert "&lt;label&gt;" in page
    assert "base64" not in json.dumps(receipt)
    assert "unit_test_token" not in page and "Good morning" not in page


def test_client_slow_audio_reuses_existing_recording(submitted, monkeypatch, capsys):
    release = threading.Event()

    def stuck(key, consume, **kwargs):
        release.wait(timeout=5)
        raise RuntimeError("gone")

    monkeypatch.setattr(remote, "stream_inline_audio", stuck)
    monkeypatch.setattr(remote, "TIMEOUT", 0.15)
    try:
        pilot_client.main(["speak", "--t3-inline", "one request"])
    finally:
        release.set()
    receipt = json.loads(capsys.readouterr().out)
    assert len(submitted) == 1
    assert receipt["t3_mode"] == "stream" and "warning" in receipt
    page = Path(receipt["t3_html_path"]).read_text(encoding="utf-8")
    assert receipt["delivery"]["stream_url"] in page
    assert receipt["delivery"]["browser_url"] in page


def test_stream_mode_never_fetches_audio(submitted, monkeypatch, capsys):
    monkeypatch.setattr(
        remote, "stream_inline_audio", lambda *a, **kw: pytest.fail("download")
    )
    pilot_client.main(["speak", "--t3", "Hi"])
    assert json.loads(capsys.readouterr().out)["t3_mode"] == "stream"
    assert len(submitted) == 1


def test_disk_failure_keeps_private_link(submitted, monkeypatch, capsys):
    def fail(*args):
        raise OSError("no disk space")

    monkeypatch.setattr(t3, "_write_text", fail)
    pilot_client.main(["speak", "--t3", "Test"])
    receipt = json.loads(capsys.readouterr().out)
    assert len(submitted) == 1 and receipt["t3_mode"] == "link"
    assert "t3_html_path" not in receipt and receipt["delivery"][
        "browser_url"
    ].startswith("https://")


def test_zipapp_without_site_packages(tmp_path):
    root = Path(__file__).resolve().parents[1]
    target = tmp_path / "client.pyz"
    subprocess.run(
        [sys.executable, str(root / "tools/build_pilot_client.py"), str(target)],
        check=True,
    )
    with zipfile.ZipFile(target) as z:
        assert not any(
            name.endswith((".onnx", ".safetensors", "token")) for name in z.namelist()
        )
    # Exercise actual resource loading from the archive in the isolated runtime.
    script = """import sys
sys.path.insert(0,sys.argv[1])
from agent_voice import pilot_client,remote
remote._post=lambda *a: {"id":"a"*48,"state":"accepted"}
pilot_client.main(["speak","--t3","--voice","toby","Hello"])
"""
    import os

    env = dict(
        os.environ,
        AGENT_VOICE_HOME=str(tmp_path / "home"),
        AGENT_VOICE_REMOTE_URL="https://mini.test",
        AGENT_VOICE_REMOTE_TOKEN="x" * 40,
    )
    result = subprocess.check_output(
        [sys.executable, "-I", "-S", "-c", script, str(target)], env=env
    )
    assert "https://mini.test/stream/" in Path(
        json.loads(result)["t3_html_path"]
    ).read_text(encoding="utf-8")


def test_standard_t3_speak_routes_once_and_preserves_stdin(monkeypatch, tmp_path):
    from agent_voice import cli
    import io
    import types

    calls = []
    launcher = tmp_path / "launcher"
    launcher.touch(mode=0o700)
    monkeypatch.setattr(pilot_client, "configured_t3_client", lambda: tmp_path)
    monkeypatch.delenv("AGENT_VOICE_REMOTE_URL", raising=False)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Hello. שלום."))

    def launch(command, **options):
        calls.append((command, options))
        return types.SimpleNamespace(returncode=0)

    monkeypatch.setattr(subprocess, "run", launch)
    cli.main(["speak", "--t3", "--label", "SR"])
    assert calls == [
        (
            [str(launcher), "speak", "--t3-html", "--label=SR"],
            dict(input="Hello. שלום.".encode(), timeout=6),
        )
    ]


def test_pilot_t3_opt_in_respects_local_mode_and_explicit_remote(
    monkeypatch, tmp_path, capsys
):
    from agent_voice import cli
    from types import SimpleNamespace

    monkeypatch.setattr(
        pilot_client, "configured_t3_client", lambda: pytest.fail("pilot routing")
    )
    monkeypatch.setattr(
        "agent_voice.speaking.Speaker",
        lambda: SimpleNamespace(
            speak=lambda req: SimpleNamespace(to_dict=lambda: {"backend": "local"})
        ),
    )
    monkeypatch.delenv("AGENT_VOICE_REMOTE_URL", raising=False)
    cli.main(["speak", "--local", "--t3", "Hi"])
    assert json.loads(capsys.readouterr().out)["backend"] == "local"
    cli.main(["speak", "Hi"])
    assert json.loads(capsys.readouterr().out)["backend"] == "local"
    monkeypatch.setenv("AGENT_VOICE_REMOTE_URL", "https://explicit.example")
    monkeypatch.setattr(remote, "request_remote", lambda data: {"backend": "explicit"})
    cli.main(["speak", "--t3", "Hi"])
    assert json.loads(capsys.readouterr().out)["backend"] == "explicit"


def test_standard_remote_command_needs_no_local_runtime(tmp_path):
    """An isolated interpreter has no site packages or installed audio engine."""
    root = Path(__file__).resolve().parents[1] / "src"
    script = """
import os, sys
sys.path.insert(0, sys.argv[1])
os.environ.update(AGENT_VOICE_REMOTE_URL="https://mini.test",
                  AGENT_VOICE_REMOTE_TOKEN="x" * 40, AGENT_VOICE_HOME=sys.argv[2])
from agent_voice import cli, remote
remote._post = lambda *a: {"id": "a" * 48, "state": "accepted"}
cli.main(["speak", "--t3", "Isolated request"])
assert not {"numpy", "onnxruntime", "miniaudio", "agent_voice.kokoro"} & sys.modules.keys()
"""
    output = subprocess.check_output(
        [sys.executable, "-I", "-S", "-c", script, str(root), str(tmp_path)]
    )
    result = json.loads(output)
    assert result["backend"] == "remote"
    assert Path(result["t3_html_path"]).is_file()


def test_html_player_recovers_native_audio_from_cache_only(
    submitted, monkeypatch, capsys, tmp_path
):
    def stream(key, consume, **opts):
        consume(b"ID")
        consume(b"3")

    monkeypatch.setattr(remote, "stream_inline_audio", stream)
    pilot_client.main(["speak", "--t3-html", "Hello. שלום!"])
    receipt = json.loads(capsys.readouterr().out)
    page = Path(receipt["t3_html_path"])
    assert receipt["t3_mode"] == "inline" and "t3_audio_path" not in receipt
    assert not page.with_suffix(".mp3").exists()
    assert 'src="data:audio/mpeg;base64,SUQz"' in page.read_text(encoding="utf-8")
    pilot_client.main(["embed", receipt["id"]])
    assert (
        Path(json.loads(capsys.readouterr().out)["t3_html_path"]).read_bytes()
        == page.read_bytes()
    )
    monkeypatch.setattr(
        remote, "stream_inline_audio", lambda *a, **k: pytest.fail("no fetch")
    )
    monkeypatch.delenv("AGENT_VOICE_REMOTE_URL")
    monkeypatch.delenv("AGENT_VOICE_REMOTE_TOKEN")
    pilot_client.main(["audio", str(page)])
    assert (
        Path(json.loads(capsys.readouterr().out)["t3_audio_path"]).read_bytes()
        == b"ID3"
    )
    assert len(submitted) == 1
    other = tmp_path / page.name
    other.write_bytes(page.read_bytes())
    with pytest.raises(SystemExit):
        pilot_client.main(["audio", str(other)])
    assert not other.with_suffix(".mp3").exists()


def test_slow_stream_recovers_long_branded_player_without_resubmitting(
    submitted, monkeypatch, capsys
):
    # A 102-second spoken update exceeded the former 512 KiB ceiling.
    recording = b"ID3" + b"a" * 2100000
    assert len(recording) <= remote.MAX_INLINE_BYTES
    reads = []

    def copy(key, consume, **kwargs):
        assert kwargs["wait_for_completion"] == bool(reads)
        reads.append(key)
        if len(reads) == 1:
            raise RuntimeError("still rendering")
        consume(recording)
        return {}

    monkeypatch.setattr(remote, "stream_inline_audio", copy)
    pilot_client.main(["speak", "--t3-html", "--label", "SR", "Hello. שלום"])
    stream = json.loads(capsys.readouterr().out)
    assert stream["t3_mode"] == "stream"
    pilot_client.main(["embed", stream["id"], "--label", "SR"])
    recovered = json.loads(capsys.readouterr().out)
    assert len(submitted) == 1 and reads == [stream["id"]] * 2
    for receipt in (stream, recovered):
        page = Path(receipt["t3_html_path"])
        markup = page.read_text(encoding="utf-8")
        assert markup.count("<audio controls") == 1
        assert "<svg " in markup and 'aria-label="Agent Voice"' in markup
        assert ">SR</a>" in markup
        assert not page.with_suffix(".mp3").exists()
    assert t3.cached_audio(recovered["t3_html_path"]).read_bytes() == recording


@pytest.mark.parametrize(
    "lang,voice,text", [("en-US", "toby", "Yes"), ("he-IL", "noa", "כן")]
)
def test_standard_language_and_voice_flags(submitted, capsys, lang, voice, text):
    update_defaults(format="wav")
    pilot_client.main(["speak", "-v", voice, "--lang", lang, "--format", "mp3", text])
    capsys.readouterr()
    assert submitted[0]["lang"] == lang.lower()
    assert submitted[0]["voice"] == voice
    assert submitted[0]["response_format"] == "mp3"
