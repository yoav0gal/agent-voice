"""Test the private HTTPS client, streamed audio and replay with isolated homes.

Uses a temporary certificate, in-process TLS termination and a process-local
DNS mapping. No system trust changes, network listener beyond loopback or player.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import re
import secrets
import shlex
import socket
import ssl
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import numpy as np

from measure_delivery import LONG, SHORT, resources

RESOLVE_TEST_HOST = """
import socket
resolve = socket.getaddrinfo
def local(name, *args, **kwargs):
    assert name == "mini.test", name
    return resolve("127.0.0.1", *args, **kwargs)
socket.getaddrinfo = local
"""

CLIENT = (
    RESOLVE_TEST_HOST
    + """
from agent_voice.cli import main
main()
"""
)


def check_inline(root, env, read, storage, archive, playback_fixture=None):
    """Exercise the real macOS profile and zipapp with an isolated test origin."""
    if sys.platform != "darwin":
        raise SystemExit("--inline-client requires a Mac profile")
    profile = root / "Library/Application Support/Agent Voice Pilot"
    data = profile / "data"
    data.mkdir(parents=True)
    (data / "config.json").write_text(
        json.dumps(dict(voice="toby", speed=1.5, format="mp3"))
    )
    (profile / "enable-t3").touch()
    # The launcher passes disposable credentials only to the client process.
    # Use a process-local host mapping so TLS is verified without DNS changes.
    child = (
        RESOLVE_TEST_HOST
        + """
import os, runpy, sys
os.environ["AGENT_VOICE_HOME"] = sys.argv.pop(1)
os.environ["AGENT_VOICE_REMOTE_URL"] = os.environ.pop("TEST_ORIGIN")
os.environ["AGENT_VOICE_REMOTE_TOKEN"] = os.environ.pop("TEST_TOKEN")
runpy.run_path(sys.argv.pop(1), run_name="__main__")
"""
    )
    launcher = profile / "launcher"
    command = [
        sys.executable,
        "-I",
        "-S",
        "-X",
        "utf8",
        "-c",
        child,
        str(data),
        str(archive.resolve()),
    ]
    launcher.write_text("#!/bin/sh\nexec " + shlex.join(command) + ' "$@"\n')
    launcher.chmod(0o700)
    clean = {k: v for k, v in env.items() if not k.startswith("AGENT_VOICE_")}
    clean.update(
        HOME=str(root),
        TEST_ORIGIN=env["AGENT_VOICE_REMOTE_URL"],
        TEST_TOKEN=env["AGENT_VOICE_REMOTE_TOKEN"],
    )
    mixed = "One tap worked. שלום מהמק מיני. And now we are back in English."
    for index, text in enumerate([SHORT[0], *SHORT, *SHORT, mixed, mixed, LONG]):
        start = time.perf_counter()
        cpu = time.process_time()
        receipt = json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    "-m",
                    "agent_voice",
                    "speak",
                    "--t3",
                    "--label",
                    "Test",
                ],
                input=text,
                text=True,
                env=clean,
                timeout=10,
            )
        )
        elapsed = time.perf_counter() - start
        assert receipt["backend"] == "remote"
        page = Path(receipt["t3_html_path"])
        assert page.parent == data / "t3"
        markup = page.read_text(encoding="utf-8")
        assert markup.count("<audio controls") == 1
        assert "<svg " in markup and 'aria-label="Agent Voice"' in markup
        assert env["AGENT_VOICE_REMOTE_TOKEN"] not in markup
        audio = read(receipt["delivery"]["audio_url"]).read()
        if receipt["t3_mode"] == "inline":
            encoded = re.search(
                'src="data:audio/mpeg;base64,([^"]+)"', page.read_text()
            )[1]
            assert base64.b64decode(encoded, validate=True) == audio
        else:
            assert (
                receipt["t3_mode"] == "stream"
                and receipt["delivery"]["stream_url"] in page.read_text()
            )
        assert len(list(storage.glob("*.json"))) == index + 1
        recipe = json.loads((storage / (receipt["id"] + ".json")).read_text())
        assert (recipe["voice"], recipe["speed"], recipe["lang"]) == (
            "toby",
            1.5,
            "auto",
        )
        assert (
            read(receipt["delivery"]["audio_url"], {"Range": "bytes=10-39"}).read()
            == audio[10:40]
        )
        print(
            json.dumps(
                dict(
                    case="cold"
                    if index == 0
                    else "mixed"
                    if text == mixed
                    else "long"
                    if text == LONG
                    else "warm",
                    words=len(text.split()),
                    ready=round(elapsed, 4),
                    mode=receipt["t3_mode"],
                    server_cpu=round(time.process_time() - cpu, 4),
                    bytes=len(audio),
                    **resources(),
                )
            ),
            flush=True,
        )
    if playback_fixture:
        # Exercise the same job beyond the automatic inline deadline.
        before = len(list(storage.glob("*.json")))
        text = (
            "The morning train is approaching the station. "
            "We will take the next train home after a walk along the river. "
        ) * 38
        text += "עכשיו אנחנו חוזרים הביתה. Back to English."
        receipt = json.loads(
            subprocess.check_output(
                [
                    sys.executable,
                    "-m",
                    "agent_voice",
                    "speak",
                    "--t3",
                    "--label",
                    "Long reply",
                ],
                input=text,
                text=True,
                env=clean,
                timeout=10,
            )
        )
        assert receipt["backend"] == "remote"
        result = receipt
        if receipt["t3_mode"] == "stream":
            result = json.loads(
                subprocess.check_output(
                    [launcher, "embed", receipt["id"], "--label", "Long reply"],
                    env=clean,
                    timeout=130,
                )
            )
        assert result["t3_mode"] == "inline"
        markup = Path(result["t3_html_path"]).read_bytes()
        audio = base64.b64decode(
            re.search(rb'src="data:audio/mpeg;base64,([^"]+)"', markup)[1],
            validate=True,
        )
        assert (
            len(audio) > 1024 * 1024
            and read(receipt["delivery"]["audio_url"]).read() == audio
        )
        assert len(list(storage.glob("*.json"))) == before + 1
        assert env["AGENT_VOICE_REMOTE_TOKEN"].encode() not in markup
        with playback_fixture.open("xb") as output:
            output.write(markup)
        print(
            json.dumps(
                dict(
                    case="heavy",
                    words=len(text.split()),
                    bytes=len(audio),
                    initial=receipt["t3_mode"],
                    final=result["t3_mode"],
                )
            ),
            flush=True,
        )
    time.sleep(1)
    print(json.dumps(dict(case="idle", **resources())), flush=True)


def run(root, models, pilot=False, inline_client=None, playback_fixture=None):
    from agent_voice.gateway import Gateway
    from agent_voice.registry import MODEL_REGISTRY

    client = root / "client"
    client.mkdir()
    os.environ["AGENT_VOICE_HOME"] = str(root / "server")
    os.environ["AGENT_VOICE_MODEL_DIR"] = str(models.resolve())
    os.environ["AGENT_VOICE_REMOTE_TOKEN"] = secrets.token_urlsafe(36)
    os.environ.pop("AGENT_VOICE_RECORDING_DIR", None)
    cert, key = root / "test.pem", root / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=mini.test",
            "-addext",
            "subjectAltName=DNS:mini.test",
            "-keyout",
            key,
            "-out",
            cert,
        ],
        check=True,
        capture_output=True,
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    if pilot:
        from agent_voice import pilot as runtime

        os.environ["HF_HUB_OFFLINE"] = "1"
        model = (
            runtime.gateway_model()
            if hasattr(runtime, "gateway_model")
            else runtime.Pilot(runtime.installed())
        )
    else:
        model = MODEL_REGISTRY.create(MODEL_REGISTRY.select())
    storage = root / "server" / "remote"
    started = time.perf_counter()
    model.preload()
    print(json.dumps({"preload": time.perf_counter() - started}), flush=True)
    # CPU/RSS fields here are for the gateway parent only. For the sum across
    # engines use benchmarks/pilot_runtime.py.
    lifecycle = closing(model) if hasattr(model, "close") else nullcontext()
    with lifecycle, Gateway(storage, model, "https://mini.test", 0) as server:
        server.authority = f"mini.test:{server.server_port}"
        origin = "https://" + server.authority
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        env = dict(
            os.environ,
            AGENT_VOICE_HOME=str(client),
            AGENT_VOICE_MODEL_DIR=str(client / "no-models"),
            SSL_CERT_FILE=str(cert),
            AGENT_VOICE_REMOTE_URL=origin,
        )
        context = ssl.create_default_context(cafile=str(cert))

        def read(url, headers=None):
            assert url.startswith(origin + "/")
            conn = http.client.HTTPSConnection(
                "mini.test", server.server_port, context=context, timeout=120
            )
            conn.sock = context.wrap_socket(
                socket.create_connection(server.server_address, timeout=120),
                server_hostname="mini.test",
            )
            conn.request("GET", urlsplit(url).path, headers=headers or {})
            response = conn.getresponse()
            assert response.status in (200, 206)
            return response

        def command(*args, text="", voice="everly"):
            if pilot and args[0] == "speak":
                args = (*args, "--lang", "auto", "--voice", voice)
            result = subprocess.run(
                [sys.executable, "-c", CLIENT, *args],
                env=env,
                input=text,
                check=True,
                text=True,
                stdout=subprocess.PIPE,
                timeout=10,
            )
            return json.loads(result.stdout)

        try:
            if inline_client:
                return check_inline(
                    root, env, read, storage, inline_client, playback_fixture
                )
            cases = [(text, "everly") for text in [SHORT[0], *SHORT, LONG]]
            if pilot:
                cases += [
                    (SHORT[0], "juniper"),
                    ("הרכבת לחיפה יוצאת בשעה 12:30. מחיר הנסיעה 25 ₪.", "noa"),
                    ("Hello! הרכבת לחיפה יוצאת בעוד עשר דקות. Take a seat.", "everly"),
                    (SHORT[0], "harper"),
                ]
                if "kokoro" in model.available:
                    cases.append((SHORT[0], "af_heart"))
                if "toby" in (getattr(model, "styles", None) or set()):
                    cases.append(
                        ("Back to Toby. עכשיו בעברית. Back to English.", "toby")
                    )
            for i, (text, voice) in enumerate(cases):
                start = time.perf_counter()
                receipt = command(
                    "speak", "--t3", "--speed", "2", text=text, voice=voice
                )
                accepted = time.perf_counter()
                assert "path" not in receipt and receipt["backend"] == "remote"
                links = receipt["delivery"]
                embed = Path(receipt["t3_html_path"])
                assert embed.parent == client / "t3"
                assert links["stream_url"] in embed.read_text()
                assert text.encode() in read(links["browser_url"]).read()
                page = time.perf_counter()
                first, signal, underrun, pcm = None, None, 0, 0
                previous = b""
                with read(links["stream_url"]) as response:
                    if response.headers["Content-Type"] == "audio/wav":
                        assert response.read(44)[:4] == b"RIFF"
                        while block := response.read1(65536):
                            now = time.perf_counter()
                            first = first or now
                            if signal is None:
                                packet = previous + block
                                even = len(packet) - len(packet) % 2
                                previous = packet[even:]
                                values = np.frombuffer(packet[:even], dtype="<i2")
                                if np.any((values > 327) | (values < -327)):
                                    signal = time.perf_counter()
                            underrun = max(underrun, now - first - pcm / 48000)
                            pcm += len(block)
                        assert pcm > 0 and first and signal
                    else:
                        assert response.read()
                audio = read(links["audio_url"]).read()
                end = time.perf_counter()
                with read(links["stream_url"], {"Range": "bytes=0-63"}) as response:
                    assert response.status == 206 and response.read() == audio[:64]
                assert read(links["audio_url"]).read() == audio
                print(
                    json.dumps(
                        dict(
                            cold=i == 0,
                            voice=voice if pilot else "af_heart",
                            words=len(text.split()),
                            receipt=accepted - start,
                            page=page - start,
                            first_pcm=first and first - start,
                            get_to_signal=signal and signal - page,
                            complete=end - start,
                            bytes=len(audio),
                            stream_deficit=underrun,
                        )
                    ),
                    flush=True,
                )
            print(
                json.dumps(
                    {
                        "cache_audio_bytes": sum(
                            p.stat().st_size for p in storage.glob("*.mp3")
                        ),
                        "recipe_bytes": sum(
                            p.stat().st_size for p in storage.glob("*.json")
                        ),
                        "embed_bytes": sum(
                            p.stat().st_size for p in (client / "t3").glob("*.html")
                        ),
                    }
                )
            )

            def track(text):
                start = time.perf_counter()
                receipt = command("speak", "--speed", "2", text=text)
                accepted = time.perf_counter()
                links = receipt["delivery"]
                first = None
                buffered = deficit = 0
                with read(links["stream_url"]) as response:
                    assert response.read(44)[:4] == b"RIFF"
                    while block := response.read1(65536):
                        now = time.perf_counter()
                        first = first or now
                        deficit = max(deficit, now - first - buffered / 48000)
                        buffered += len(block)
                assert first and read(links["audio_url"]).read()
                return dict(
                    overlap_words=len(text.split()),
                    receipt=accepted - start,
                    first_pcm=first - start,
                    stream_deficit=deficit,
                    complete=time.perf_counter() - start,
                )

            with ThreadPoolExecutor(max_workers=2) as pool:
                long = pool.submit(track, LONG)
                time.sleep(0.35)
                short = pool.submit(track, SHORT[1])
                for future in (long, short):
                    print(json.dumps(future.result()), flush=True)
            long_job = command("speak", text=LONG + " " + LONG)
            short_job = command("speak", text=SHORT[1])
            start = time.perf_counter()
            assert command("cancel", long_job["id"])["state"] == "cancelled"
            print(json.dumps({"cancel_receipt": time.perf_counter() - start}))
            assert not (storage / (long_job["id"] + ".json")).exists()
            assert read(short_job["delivery"]["audio_url"]).read()
            assert list(client.iterdir()) == [client / "t3"]
            print(
                "Verified overlap, cancellation, independent client and HTTPS replay."
            )
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument(
        "--pilot",
        action="store_true",
        help="exercise the active pilot engines, including language switches",
    )
    parser.add_argument(
        "--inline-client",
        type=Path,
        help="test a built client.pyz with Toby and Noa at 1.5× on macOS",
    )
    parser.add_argument(
        "--playback-fixture",
        type=Path,
        help="save a long synthetic offline HTML file for verify_playback.py",
    )
    args = parser.parse_args()
    if args.playback_fixture and not args.inline_client:
        parser.error("--playback-fixture requires --inline-client")
    with TemporaryDirectory() as directory:
        run(
            Path(directory).resolve(),
            args.models,
            args.pilot or bool(args.inline_client),
            args.inline_client,
            args.playback_fixture,
        )
