"""Hold a synthetic engine past the old 30 s timeout and check for duplicates."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from agent_voice import service, viewer_server
from agent_voice.kokoro import KokoroAdapter
from agent_voice.model import Speech

started = threading.Event()
release = threading.Event()
calls = []


class StalledModel(KokoroAdapter):
    def validate(self, r):
        pass

    def synthesize_stream(self, r):
        calls.append(r.text)
        started.set()
        assert release.wait(45)
        yield Speech(np.ones(2400, dtype=np.float32) * 0.2, 24000, 0.1)


def main():
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp).resolve()
        root = home / "recordings"
        root.mkdir()
        os.environ["AGENT_VOICE_HOME"] = str(home)
        os.environ.pop("AGENT_VOICE_RECORDING_DIR", None)
        os.environ.pop("AGENT_VOICE_REMOTE_URL", None)
        with (
            service.create_server(StalledModel(), "127.0.0.1", 0) as server,
            viewer_server.Server(root) as viewer,
        ):
            os.environ["AGENT_VOICE_SERVICE_URL"] = (
                f"http://127.0.0.1:{server.server_port}"
            )
            (home / "viewer.json").write_text(
                json.dumps(
                    dict(
                        pid=os.getpid(),
                        port=viewer.server_port,
                        recordings_dir=str(root),
                    )
                )
            )
            for srv in [server, viewer]:
                threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                for phrase in ("first", "second"):
                    before = time.perf_counter()
                    output = subprocess.check_output(
                        [sys.executable, "-m", "agent_voice", "speak", phrase, "--t3"],
                        timeout=5,
                    )
                    receipt = json.loads(output)
                    assert receipt["backend"] == "service" and not receipt.get(
                        "service_fallback"
                    )
                    print(phrase, time.perf_counter() - before, flush=True)
                    assert started.wait(1)
                time.sleep(31)
                assert calls == ["first"] and len(list(root.glob(".*.pending"))) == 2
                release.set()
                deadline = time.monotonic() + 5
                while list(root.glob(".*.pending")) and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert (
                    calls == ["first", "second"] and len(list(root.glob("*.mp3"))) == 2
                )
                print(
                    "Verified: one generation per submission after a 31 s blocked engine.",
                    flush=True,
                )
            finally:
                release.set()
                for srv in [server, viewer]:
                    srv.shutdown()


if __name__ == "__main__":
    main()
