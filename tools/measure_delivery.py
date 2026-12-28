"""Time a fresh CLI, warm viewer and cold/warm service. No speakers or user data."""

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

SHORT = [
    "Yes. The new recording is ready, and you can play it again from this conversation.",
    "I checked the changes and all twelve tests passed.",
    "The train leaves in ten minutes. Take the north exit and turn left at the clock tower.",
]
LONG = (
    "Yes. The morning train follows the river through the valley and stops at a small village. "
    "When you reach the station, take the path across the bridge and follow the blue signs. "
    "There is a quiet garden behind the library where you can sit and read. "
    "If it rains, the cafe next door has a covered terrace with a view of the hills. "
    "On the way back, leave enough time to visit the market and pick up some fresh bread. "
    "The last train leaves at six, so check the time before you walk down to the river. "
    "You can buy your ticket at the station or use the ticket you purchased online earlier this week."
)


def resources():
    """Include native runtime memory and CPU on macOS and Linux."""
    if sys.platform not in ("darwin", "linux"):
        return {}
    import resource

    usage = resource.getrusage(resource.RUSAGE_SELF)
    scale = 2**20 if sys.platform == "darwin" else 1024
    rss = subprocess.check_output(["ps", "-o", "rss=", "-p", str(os.getpid())])
    return {
        "rss_mib": int(rss) / 1024,
        "peak_mib": usage.ru_maxrss / scale,
        "load1": os.getloadavg()[0],
    }


def run(args, home):
    os.environ["AGENT_VOICE_HOME"] = str(home)
    os.environ["AGENT_VOICE_MODEL_DIR"] = str(args.models.resolve())
    os.environ.pop("AGENT_VOICE_RECORDING_DIR", None)
    os.environ.pop("AGENT_VOICE_REMOTE_URL", None)
    from agent_voice import service, viewer_server
    from agent_voice.registry import MODEL_REGISTRY

    root = home / "recordings"
    root.mkdir()
    model = MODEL_REGISTRY.create(MODEL_REGISTRY.select())
    with (
        service.create_server(model, "127.0.0.1", 0) as api,
        viewer_server.Server(root) as viewer,
    ):
        for server in (api, viewer):
            threading.Thread(target=server.serve_forever, daemon=True).start()
        (home / "viewer.json").write_text(
            json.dumps(
                {
                    "port": viewer.server_port,
                    "pid": os.getpid(),
                    "recordings_dir": str(root),
                }
            )
        )
        os.environ["AGENT_VOICE_SERVICE_URL"] = f"http://127.0.0.1:{api.server_port}"
        try:
            for speed in (1.5,) if args.quick else (1.5, 2.0):
                cases = (
                    ([SHORT[0]] if speed == 1.5 else [])
                    + SHORT * args.rounds
                    + ([LONG] if args.quick else [LONG, LONG + " " + LONG])
                )
                for i, text in enumerate(cases):
                    cpu = time.process_time()
                    start = time.monotonic()
                    process = subprocess.Popen(
                        [
                            sys.executable,
                            "-m",
                            "agent_voice",
                            "speak",
                            "--speed",
                            str(speed),
                            text,
                        ],
                        stdout=subprocess.PIPE,
                    )
                    first = complete = received = None
                    buffered = deficit = 0.0
                    while complete is None:
                        now = time.monotonic()
                        pcm = next(root.glob(".*.pcm"), None)
                        if pcm and (size := pcm.stat().st_size) > buffered:
                            first = first or now
                            deficit = max(deficit, now - first - buffered / 48000)
                            buffered = size
                        if process.poll() is not None:
                            if process.returncode:
                                raise RuntimeError("CLI failed")
                            if not next(root.glob(".*.pending"), None):
                                complete = now
                        if now - start > 120:
                            process.kill()
                            raise TimeoutError()
                        time.sleep(0.005)
                        if (
                            received is None
                            and process.poll() is not None
                            and not process.returncode
                        ):
                            receipt = json.loads(process.stdout.read())
                            assert receipt["backend"] == "service"
                            received = time.monotonic()
                            with urllib.request.urlopen(
                                receipt["delivery"]["browser_url"], timeout=3
                            ) as player:
                                assert b"<audio" in player.read()
                            page = time.monotonic()
                    dest = Path(receipt["path"])
                    assert dest.stat().st_size and first
                    row = dict(
                        speed=speed,
                        words=len(text.split()),
                        cold=speed == 1.5 and i == 0,
                        receipt=received - start,
                        page=page - start,
                        pcm=first - start,
                        stream_deficit=deficit,
                        complete=max(complete, first) - start,
                        bytes=dest.stat().st_size,
                        server_cpu_seconds=time.process_time() - cpu,
                        **resources(),
                    )
                    print(json.dumps(row), flush=True)
                    if args.samples and text in (SHORT[0], LONG) and not row["cold"]:
                        args.samples.mkdir(parents=True, exist_ok=True)
                        (
                            args.samples / f"{len(text.split())}w-{speed}x.mp3"
                        ).write_bytes(dest.read_bytes())
                    dest.with_name("." + dest.name + ".pcm").unlink(missing_ok=True)
            time.sleep(1)
            print(json.dumps(dict(idle_seconds=1, **resources())), flush=True)
        finally:
            for server in (api, viewer):
                server.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", required=True, type=Path)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--samples", type=Path)
    parser.add_argument(
        "--quick", action="store_true", help="1.5x and one long case only"
    )
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        run(args, Path(tmp).resolve())
