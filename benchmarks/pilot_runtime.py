"""Isolated bilingual benchmark for the pilot runtime. Prints one JSON object.

Set PYTHONPATH to the source tree under test and AGENT_VOICE_HOME to a scratch
directory, then run with the pilot Python (macOS only):

    python benchmarks/pilot_runtime.py MODEL_DIR [--only en,mixed] [--idle SECONDS]

Physical footprint covers this process and its engine workers. CPU also includes reaped ffmpeg.
It never talks to a running gateway.
"""

import argparse
import ctypes
import json
import os
import resource
import statistics
import threading
import time
from pathlib import Path

import numpy as np

EN = "The build finished and every test passed. I will review the report before we merge."
HE = "הבנייה הסתיימה וכל הבדיקות עברו. אבדוק את הדוח לפני המיזוג."
CASES = {
    "en": EN,
    "he": HE,
    "mixed": f"{EN} {HE} Thank you, that is all for now.",
    "he_long": " ".join([HE] * 3)[:-1] + ", ואז נמשיך.",
    "long": " ".join([EN, HE] * 4),
}

_libc = ctypes.CDLL(None)


class _Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


_tb = _Timebase()
_libc.mach_timebase_info(ctypes.byref(_tb))


def usage(pid):
    """(CPU seconds, physical footprint MB) from rusage_info_v4."""
    buf = (ctypes.c_uint64 * 64)()
    if _libc.proc_pid_rusage(pid, 4, buf):
        return 0.0, 0.0
    return (buf[2] + buf[3]) * _tb.numer / _tb.denom / 1e9, buf[9] / 1e6


def pids(model):
    workers = getattr(model, "workers", {}).values()
    return [os.getpid()] + [w.process.pid for w in workers if w.process]


def memory(model):
    return sum(usage(pid)[1] for pid in pids(model))


def cpu(model):
    reaped = resource.getrusage(resource.RUSAGE_CHILDREN)
    return reaped.ru_utime + reaped.ru_stime + sum(usage(p)[0] for p in pids(model))


class Peak(threading.Thread):
    def __init__(self, model):
        super().__init__(daemon=True)
        self.model, self.value, self.on = model, 0.0, True

    def run(self):
        while self.on:
            try:
                self.value = max(self.value, memory(self.model))
            except (AttributeError, RuntimeError):
                pass  # A worker started or stopped while being sampled.
            time.sleep(0.01)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models", type=Path)
    ap.add_argument("--voice", default="toby")
    ap.add_argument("--rounds", type=int, default=7)
    ap.add_argument("--only", default=",".join(CASES))
    ap.add_argument("--idle", type=float, default=0, help="worker idle limit to test")
    ap.add_argument("--save", type=Path)
    ap.add_argument(
        "--compile", action="store_true", help="build and use cached graphs"
    )
    args = ap.parse_args()
    from agent_voice import pilot
    from agent_voice.model import NamedVoice, SynthesisRequest

    pilot.model_dir = lambda: args.models
    names = args.only.split(",")
    if hasattr(pilot, "WorkerPilot"):
        from agent_voice import pilot_engines

        if args.idle:
            pilot_engines.IDLE_SECONDS = args.idle
        t = time.perf_counter()
        if args.compile and not pilot_engines.prepare(args.models):
            raise RuntimeError("Could not compile graphs")
        out = {"runtime": "workers", "prepare_s": round(time.perf_counter() - t, 3)}
        from functools import partial

        out["compiled"] = args.compile
        model = pilot.WorkerPilot(
            {"phonon", "piper"},
            worker=partial(pilot_engines.EngineWorker, use_cache=args.compile),
        )
        model.preload()
        time.sleep(1)  # A gateway has finished starting before its first request.
    else:
        out = {"runtime": "in-process"}
        model = pilot.Pilot({"phonon", "piper"})
    out["mb_start"] = round(memory(model), 1)

    def go(text):
        c, t = cpu(model), time.perf_counter()
        first, parts = None, []
        for speech in model.synthesize_stream(
            SynthesisRequest(text, NamedVoice(args.voice), 1.5, "auto")
        ):
            first = first or time.perf_counter() - t
            parts.append(speech.samples)
        wall = time.perf_counter() - t
        audio = np.concatenate(parts)
        return audio, [first, wall, cpu(model) - c, audio.size / 24000]

    keys = ("first_s", "wall_s", "cpu_s", "audio_s")
    for index, name in enumerate(names):
        peak = Peak(model)
        peak.start()
        audio, cold = go(CASES[name])
        rows = [go(CASES[name])[1] for _ in range(args.rounds)]
        peak.on = False
        peak.join()
        out[name] = {
            k: round(statistics.median(r[i] for r in rows), 3)
            for i, k in enumerate(keys)
        }
        out[name].update(mb_after=round(memory(model)), mb_peak=round(peak.value))
        if index == 0:
            out[f"cold_{name}"] = dict(zip(keys, (round(v, 3) for v in cold)))
        if args.save:
            args.save.mkdir(parents=True, exist_ok=True)
            np.save(args.save / f"{name}.npy", audio)
    if args.idle:
        time.sleep(args.idle + 1.5)
        a = cpu(model)
        time.sleep(1)
        out["mb_idle"] = round(memory(model), 1)
        out["idle_cpu_per_s"] = round(cpu(model) - a, 4)
    if hasattr(model, "close"):
        model.close()
    print(json.dumps(out))


if __name__ == "__main__":
    main()
