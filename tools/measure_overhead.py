"""Profile client startup, gateway cache maintenance and encoding without inference.

Run in a fresh process with PYTHONPATH set to the desired checkout's src.
No network, real recordings, model assets or installed settings are used.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import resource
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Mock only the submission response. The regular CLI still parses, validates,
# imports the client, creates the T3 page and exits on each invocation.
CLIENT = """
from agent_voice import cli, remote
remote._post = lambda *args: {"state":"accepted", "id":"a"*48}
cli.main(["speak","--t3","--label","Test","Good morning."])
"""


def memory_mib(who=resource.RUSAGE_SELF):
    return round(
        resource.getrusage(who).ru_maxrss
        / (1048576 if sys.platform == "darwin" else 1024),
        2,
    )


# Route through the real Mac profile marker and launcher boundary. The child
# creates a self-contained page using a fixed, synthetic MP3-shaped payload.
PILOT = """
import os, sys
os.environ["AGENT_VOICE_HOME"] = os.path.join(os.environ["HOME"], "data")
from agent_voice import pilot_client, remote
remote.request_remote = lambda recipe: {"backend":"remote","id":"a"*48,"delivery":{"browser_url":"https://mini.test/player/fixture.html"}}
remote.stream_inline_audio = lambda key, consume, **opts: consume(b"ID3"*12000)
remote.inline_delivery = lambda key: {
    "stream_url": "data:audio/mpeg;base64," + "SUQz"*12000,
    "browser_url": "https://mini.test/player/fixture.html",
}
pilot_client.main()
"""


def cli(root, runs, pilot=False):
    env = dict(
        os.environ,
        AGENT_VOICE_HOME=str(root),
        AGENT_VOICE_REMOTE_URL="https://mini.test:10010",
        AGENT_VOICE_REMOTE_TOKEN="a" * 48,
    )
    command = [sys.executable, "-c", CLIENT]
    if pilot:
        if sys.platform != "darwin":
            raise SystemExit("The Mac profile requires macOS")
        for k in list(env):
            if k.startswith("AGENT_VOICE_"):
                del env[k]
        env["HOME"] = str(root)
        profile = root / "Library/Application Support/Agent Voice Pilot"
        profile.mkdir(parents=True)
        (profile / "enable-t3").touch()
        launcher = profile / "launcher"
        launcher.write_text(
            "#!/bin/sh\nexec "
            + shlex.join([sys.executable, "-S", "-c", PILOT])
            + ' "$@"\n'
        )
        launcher.chmod(0o700)
        command = [
            sys.executable,
            "-m",
            "agent_voice",
            "speak",
            "--t3",
            "--label",
            "Test",
            "Hello.",
        ]
    elapsed = []
    for i in range(runs + 1):
        start = time.perf_counter()
        result = json.loads(subprocess.check_output(command, env=env))
        elapsed.append((time.perf_counter() - start) * 1000)
        if pilot:
            assert result["t3_mode"] == "inline"
        assert result["backend"] == "remote" and Path(result["t3_html_path"]).exists()
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return dict(
        first_ms=round(elapsed[0], 2),
        median_ms=round(statistics.median(elapsed[1:]), 2),
        mean_cpu_ms=round(1000 * (usage.ru_utime + usage.ru_stime) / len(elapsed), 2),
        peak_child_mib=memory_mib(resource.RUSAGE_CHILDREN),
    )


def cache(root, runs, count):
    from agent_voice.gateway import Recordings

    for n in range(count):
        (root / f"{n:048x}.json").write_text("{}")
        (root / f"{n:048x}.mp3").write_bytes(b"audio")
    start = time.perf_counter()
    store = Recordings(root, None)
    startup = (time.perf_counter() - start) * 1000
    try:
        times = []
        for n in range(count, count + runs):
            path = root / f"{n:048x}.mp3"
            path.write_bytes(b"audio")
            start = time.perf_counter()
            with store.changed:
                store._prune(path)
            times.append(1000 * (time.perf_counter() - start))
        return dict(
            items=count,
            startup_ms=round(startup, 2),
            median_finish_ms=round(statistics.median(times), 4),
            peak_mib=memory_mib(),
        )
    finally:
        store.close()


def encode(root, mib):
    from agent_voice.gateway import Recordings, Job
    from agent_voice.model import Speech
    import numpy as np

    class Fixture:
        def synthesize_stream(self, request):
            # 128 KiB of 16-bit audio per emitted block.
            for _ in range(mib * 8):
                yield Speech(np.linspace(-1, 1, 65536, dtype=np.float32), 24000, 0)

    store = Recordings(root, Fixture())
    try:
        recipe = dict(
            input="Synthetic",
            label="Fixture",
            voice="af_heart",
            lang="en-us",
            speed=1.5,
            response_format="wav",
        )
        job = Job("a" * 48, recipe)
        start = time.perf_counter()
        cpu = time.process_time()
        store._generate(job)
        result = dict(
            pcm_mib=mib,
            wall_ms=round(1000 * (time.perf_counter() - start), 2),
            cpu_ms=round(1000 * (time.process_time() - cpu), 2),
            peak_mib=memory_mib(),
        )
        with (root / (job.key + ".wav")).open("rb") as stream:
            result["sha256"] = hashlib.file_digest(stream, "sha256").hexdigest()
        return result
    finally:
        store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=("cli", "pilot", "cache", "encode"))
    parser.add_argument("--runs", type=int, default=9)
    parser.add_argument("--items", type=int, default=2000)
    parser.add_argument("--mib", type=int, choices=range(1, 25), default=24)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        folder = Path(directory)
        os.environ["AGENT_VOICE_HOME"] = directory
        if args.case in ("cli", "pilot"):
            result = cli(folder, args.runs, pilot=args.case == "pilot")
        elif args.case == "cache":
            result = cache(folder, args.runs, args.items)
        else:
            result = encode(folder, args.mib)
        print(json.dumps(dict(case=args.case, **result)))
