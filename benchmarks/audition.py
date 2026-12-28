"""Generate matched synthetic voice auditions from local weights. See AUDITION.md."""

import argparse
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
from time import perf_counter

import numpy as np
import soundfile as sf

from agent_voice.pilot_engines import fetch, load

TEXT = {
    "en": (
        "Good news! The train to Haifa leaves in ten minutes. Would you like a seat by the window?",
        "I found the problem. The first recording was still running when the second one started.",
        "Wait, did you say Thursday or Friday? I'll check the calendar again.",
    ),
    "he": (
        "חדשות טובות! הרכבת לחיפה יוצאת בעוד עשר דקות. רוצה לשבת ליד החלון?",
        "מצאתי את הבעיה. ההקלטה הראשונה עדיין הייתה פעילה כשהתחילה ההקלטה השנייה.",
        "רגע, אמרת יום חמישי או יום שישי? אני אבדוק שוב ביומן.",
    ),
}
VOICES = ("heart", "everly", "juniper", "super-F1", "noa")


def worker(name, root):
    np.random.seed(42)
    start = perf_counter()
    rate, synth = load({"heart": "af_heart", "super-F1": "F1"}.get(name, name), root)
    setup = perf_counter() - start
    prompts = TEXT["he" if name == "noa" else "en"]
    for i, text in enumerate((prompts[0], *prompts)):
        start = perf_counter()
        audio = []
        for block in synth(text):
            if not audio:
                first = perf_counter() - start
            audio.append(np.asarray(block, dtype=np.float32).copy())
        wave = np.concatenate(audio)
        elapsed = perf_counter() - start
        assert np.isfinite(wave).all() and np.max(np.abs(wave)) > 0.01
        if i:
            sf.write(root / "clips" / f"{name}-{i}.wav", wave, rate, subtype="FLOAT")
        scale = 2**20 if sys.platform == "darwin" else 1024
        print(
            json.dumps(
                dict(
                    voice=name,
                    case=i,
                    setup=setup,
                    first=first,
                    complete=elapsed,
                    duration=len(wave) / rate,
                    peak_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / scale,
                )
            ),
            flush=True,
        )


def match_levels(root):
    """Adjust gain only after tempo conversion. No dynamic compression."""
    target = root / "listen"
    target.mkdir(exist_ok=True)
    for voice in VOICES:
        for i in range(1, 4):
            source = root / "clips" / f"{voice}-{i}.wav"
            cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-i", str(source), "-af"]
            for speed in (1, 2):
                pre = "" if speed == 1 else "atempo=2,"
                result = subprocess.run(
                    cmd + [pre + "loudnorm=print_format=json", "-f", "null", "-"],
                    text=True,
                    capture_output=True,
                    check=True,
                )
                stats = json.loads(
                    re.search(r'\{[^}]*"input_i"[^}]*\}', result.stderr).group()
                )
                gain = min(-23 - float(stats["input_i"]), -2 - float(stats["input_tp"]))
                dest = target / f"{voice}-{i}-{speed}x.mp3"
                subprocess.run(
                    cmd
                    + [
                        pre + f"volume={gain}dB",
                        "-ac",
                        "1",
                        "-ar",
                        "24000",
                        "-b:a",
                        "96k",
                        str(dest),
                    ],
                    check=True,
                    stderr=subprocess.PIPE,
                )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--voice", choices=VOICES)
    action.add_argument(
        "--fetch", action="store_true", help="Download only the benchmark alternatives"
    )
    action.add_argument(
        "--match-only",
        action="store_true",
        help="Encode existing WAVs as matched 1× and 2× MP3 samples with FFmpeg",
    )
    args = parser.parse_args()
    root = args.root.resolve()
    if args.fetch:
        fetch(root)
        return
    (root / "clips").mkdir(parents=True, exist_ok=True)
    os.environ.update(
        AGENT_VOICE_HOME=str(root / "home"),
        AGENT_VOICE_MODEL_DIR=str(root / "models"),
        HF_HUB_OFFLINE="1",
    )
    if args.match_only:
        match_levels(root)
    elif args.voice:
        worker(args.voice, root)
    else:
        for voice in VOICES:
            subprocess.run(
                [sys.executable, __file__, str(root), "--voice", voice], check=True
            )


if __name__ == "__main__":
    main()
