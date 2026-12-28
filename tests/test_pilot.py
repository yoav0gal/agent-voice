from __future__ import annotations

import json
import weakref

import numpy as np
import pytest

from agent_voice import pilot, remote
from agent_voice.audio import change_tempo
from agent_voice.kokoro import KokoroAdapter
from agent_voice.model import NamedVoice, SynthesisRequest


def request(text, voice="everly", language="auto"):
    return SynthesisRequest(text, NamedVoice(voice), 1.0, language)


def test_script_detection_with_punctuation_digits_and_vowels():
    assert pilot.runs(request("Next, רכבת 12. Back to T3!")) == [
        ("everly", "Next,"),
        ("noa", "רכבת 12."),
        ("everly", "Back to T3!"),
    ]
    assert pilot.runs(request("שָׁלוֹם! בוקר טוב.", "F1")) == [("noa", "שָׁלוֹם! בוקר טוב.")]
    assert pilot.runs(request("שלום, Hello", "noa"))[-1] == ("af_heart", "Hello")


@pytest.mark.parametrize(
    "r",
    [
        request("hello", "noa"),
        request("hello", "unknown"),
        request("שלום", language="en"),
        request("hello", language="he"),
        request("😀"),
        request("日本語"),
        request("aא" * 40),
        request("Hello", language="fr"),
    ],
)
def test_unsupported_requests_fail_before_queueing(r):
    with pytest.raises(ValueError):
        pilot.runs(r)


def test_long_windows_are_bounded_and_preserve_words():
    text = ("Here are some words. " * 45 + "שלום לכולם. " * 34).strip()
    windows = list(pilot.windows(pilot.runs(request(text))))
    assert len(windows) > 2
    assert all(sum(len(t) for _, t in w) <= pilot.MAX_CHARS for w in windows)
    assert " ".join(t for w in windows for _, t in w) == text


def fake():
    loaded = []
    calls = []

    def loader(name, root):
        assert not loaded or loaded[-1][1]() is None, "two live runtimes"

        def generate(text, voice):
            calls.append((voice, text))
            yield np.array([{"First": 0.1, "שני": 0.2, "Last": 0.3}.get(text, 0.5)])

        loaded.append((name, weakref.ref(generate)))
        return 24000, generate

    return pilot.Pilot(set(pilot.VOICES), loader), loaded, calls


def test_one_hot_model_reuses_voice_and_restores_audio_order():
    p, loaded, calls = fake()
    first = request("First שני Last")
    p.validate(first)
    assert not loaded
    audio = list(p.synthesize_stream(first))
    assert calls == [("everly", "First"), ("everly", "Last"), ("noa", "שני")]
    np.testing.assert_allclose(audio[0].samples, [0.1, 0.2, 0.3])
    audio = list(p.synthesize_stream(first))
    np.testing.assert_allclose(audio[0].samples, [0.1, 0.2, 0.3])
    list(p.synthesize_stream(request("Hi", "juniper")))
    assert calls[-1] == ("juniper", "Hi")
    assert [name for name, _ in loaded] == ["everly", "noa", "everly"]


def test_interleaved_and_cancelled_streams_do_not_hold_old_engine():
    p, loaded, calls = fake()
    stream = p.synthesize_stream(request("Words. " * 110))
    next(stream)
    list(p.synthesize_stream(request("שלום")))
    stream.close()
    assert len(calls) == 2
    assert [name for name, _ in loaded] == ["everly", "noa"]


def test_missing_language_does_not_start_partial_recording():
    p, loaded, _ = fake()
    p.available.remove("piper")
    with pytest.raises(ValueError):
        list(p.synthesize_stream(request("Hi שלום")))
    assert not loaded


def test_pilot_cli_uses_existing_wire_and_t3(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    submitted = []

    def submit(recipe):
        submitted.append(recipe)
        return {
            "delivery": {
                "browser_url": "https://mini.example/player/test",
                "stream_url": "https://mini.example/stream/test",
                "audio_url": "https://mini.example/audio/test",
            }
        }

    monkeypatch.setattr(remote, "request_remote", submit)
    pilot.main(
        ["speak", "--engine", "phonon", "--voice", "juniper", "--t3", "Hello שלום!"]
    )
    assert submitted == [
        dict(
            input="Hello שלום!",
            voice="juniper",
            lang="auto",
            speed=1.0,
            response_format="mp3",
            label="Agent Voice",
        )
    ]
    from pathlib import Path

    html = Path(json.loads(capsys.readouterr().out)["t3_html_path"]).read_text(
        encoding="utf-8"
    )
    assert "https://mini.example/stream/test" in html
    assert "localhost" not in html
    with pytest.raises(SystemExit):
        pilot.main(["speak", "--engine", "kokoro", "--voice", "juniper", "Hi"])
    assert len(submitted) == 1


def test_local_only_never_fetches_missing_assets(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_VOICE_MODEL_DIR", str(tmp_path))
    monkeypatch.setattr(
        "agent_voice.kokoro._download_asset", lambda *a: pytest.fail("download")
    )
    with pytest.raises(RuntimeError):
        KokoroAdapter(local_only=True).preload()


@pytest.mark.parametrize("factor", [1.0, 2.0])
def test_stream_rate_conversion_and_tempo(factor):
    audio = np.sin(np.arange(22050) * 0.1).astype(np.float32)
    out = change_tempo(audio, 22050, factor, output_rate=24000)
    assert len(out) == pytest.approx(24000 / factor, rel=0.04)
    assert np.max(np.abs(out)) > 0.5


def test_ignores_unspeakable_tail_and_limits_work_per_turn():
    p, _, calls = fake()
    list(p.synthesize_stream(request("Good news. " * 16 + "🎉" * 200)))
    assert all(any(c.isalpha() for c in t) for _, t in calls)
    assert all(len(w) <= 4 for w in pilot.windows(pilot.runs(request("yes כן " * 18))))


def test_missing_runtime_never_queues_or_loads(monkeypatch):
    monkeypatch.setattr(pilot, "verified", lambda *args: True)
    monkeypatch.setattr(pilot, "runtime_ready", lambda engine: engine == "phonon")
    p = pilot.Pilot(pilot.installed(), lambda *_: pytest.fail("load"))
    assert p.available == {"phonon"}
    with pytest.raises(ValueError):
        p.validate(request("Hi שלום"))


def test_f1_replay_only(monkeypatch):
    monkeypatch.setattr(pilot, "check_supertonic", lambda *args: None)
    p, loaded, calls = fake()
    p.available.add("supertonic")
    with pytest.raises(ValueError):
        p.validate(request("Hello", "F1"))
    assert not loaded and "F1" not in pilot.ENGINE
    assert list(p.synthesize_stream(request("Hello", "F1")))
    assert calls == [("F1", "Hello")]


def test_phonon_catalog_reuses_one_engine_and_checks_styles():
    from agent_voice.pilot_engines import PHONON_NAMES

    assert len(PHONON_NAMES) == 42
    assert PHONON_NAMES["morwenna-of-the-deep"] == "Morwenna of the Deep"
    assert pilot.select_voice("phonon", None) == "everly"
    p, loaded, calls = fake()
    p.styles = {"juniper", "hadley"}
    for v in p.styles:
        list(p.synthesize_stream(request("Hello", v)))
    assert len(loaded) == 1
    with pytest.raises(ValueError, match="not installed"):
        p.validate(request("Hello", "harper"))


def test_isolated_pilot_recipe_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_VOICE_HOME", str(tmp_path))
    monkeypatch.setattr(pilot, "installed", lambda **kwargs: {"kokoro"})
    roots = []
    monkeypatch.setattr(
        "agent_voice.gateway.serve_gateway", lambda *args, root: roots.append(root)
    )
    pilot.main(["gateway", "--origin", "https://mini.example"])
    assert roots == [tmp_path / "pilot-remote"]


def test_hebrew_numbers_when_pilot_dependencies_are_present():
    pytest.importorskip("num2words")
    from agent_voice.pilot_text import hebrew_text

    t = hebrew_text("בּוֹקֶר טוב! בשעה 12:30, מחיר 25 ₪ והנחה של 10%. קוד 007.")
    assert "בוקר טוב" in t and "שתים עשרה ושלושים" in t
    assert "עשרים וחמישה שקלים" in t and "עשרה אחוזים" in t
    assert "אפס אפס שבע" in t and not any(c.isdigit() for c in t)
    p, _, calls = fake()
    list(p.synthesize_stream(request("יש 5 apples")))
    assert calls == [("noa", "יש חמש"), ("everly", "apples")]


def test_hebrew_hyphens_are_not_all_minus_signs():
    pytest.importorskip("num2words")
    from agent_voice.pilot_text import hebrew_text

    assert "מינוס" not in hebrew_text("נפגש ב-10, בתאריך 2026-12-28.")
    assert "חמש עד עשר" in hebrew_text("יש 5-10 אנשים")
    assert "מינוס חמש" in hebrew_text("בחוץ -5 מעלות")
    assert "אפס חמש אפס אחת שתיים שלוש" in hebrew_text("טלפון 050-1234567")


def test_inline_mp3_uses_fixed_origin_and_rejects_redirect_and_oversize(monkeypatch):
    calls = []

    class Client:
        status = 200
        size = 3

        def __init__(self, host, port, timeout):
            assert host == "mini.example" and timeout == remote.TIMEOUT

        def request(self, method, path):
            calls.append((method, path))

        def getresponse(self):
            return self

        def getheader(self, key, default=None):
            return {"Content-Type": "audio/mpeg", "Content-Length": str(self.size)}[key]

        def read(self, limit):
            return b"ID3"

        def close(self):
            pass

    monkeypatch.setenv("AGENT_VOICE_REMOTE_URL", "https://mini.example")
    monkeypatch.delenv("AGENT_VOICE_REMOTE_TOKEN", raising=False)
    monkeypatch.setattr(remote.http.client, "HTTPSConnection", Client)
    key = "a" * 48
    assert remote.inline_delivery(key)["stream_url"] == "data:audio/mpeg;base64,SUQz"
    with pytest.raises(ValueError):
        remote.inline_delivery("../other")
    assert calls == [("GET", "/recordings/" + key)]
    Client.status = 302
    with pytest.raises(RuntimeError):
        remote.inline_delivery(key)
    Client.status = 200
    Client.size = remote.MAX_INLINE_BYTES + 1
    with pytest.raises(ValueError):
        remote.inline_delivery(key)


def test_noa_mixed_works_with_two_installed_engines():
    for styles, english in (({"toby"}, "toby"), ({"everly"}, "everly")):
        model = pilot.Pilot({"piper", "phonon"}, styles=styles)
        assert model._plan(request("שלום. Welcome.", "noa"))[-1] == (
            english,
            "Welcome.",
        )
        with pytest.raises(ValueError, match="unavailable"):
            model._plan(request("Explicit Kokoro.", "af_heart"))
