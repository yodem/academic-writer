#!/usr/bin/env python3
"""Edge read-aloud worker: one mp3 per turn, converted to WAV with ffmpeg. Runs in the edge engine's own venv."""
from __future__ import annotations

import os
import random
import shutil
import sys
import time
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import procs  # noqa: E402
import wcommon  # noqa: E402


def speak_once(text: str, voice: str, mp3_path: str) -> None:
    import asyncio

    import edge_tts  # type: ignore

    asyncio.run(edge_tts.Communicate(text, voice).save(mp3_path))


def mp3_to_wav(mp3_path: str, wav_path: str, rate: int) -> None:
    if shutil.which("ffmpeg") is None:
        raise wcommon.EngineError("ffmpeg is not installed: see setup health")
    seconds = procs.limits()["ffmpegSeconds"]
    try:
        # in the worker's own process group, so stopping the worker stops ffmpeg too
        proc = procs.run(["ffmpeg", "-y", "-loglevel", "error", "-i", mp3_path, "-ac", "1", "-ar", str(rate),
                          "-c:a", "pcm_s16le", wav_path], total_s=seconds, own_group=False)
    except procs.ProcTimeout:
        raise wcommon.EngineError("ffmpeg took longer than %s on one line" % procs.duration(seconds))
    if proc.returncode != 0:
        raise wcommon.EngineError("ffmpeg failed: %s" % ((proc.stderr or "").strip().splitlines() or ["?"])[-1])


def synthesize(job: Dict[str, Any], speak=speak_once, sleep=time.sleep, rand=random.random) -> List[int]:
    rate = int(job["sample_rate"])
    pcm = bytearray()
    durations: List[int] = []
    out_dir = os.path.dirname(os.path.abspath(job["out"]))
    total = len(job["turns"])
    done = 0
    cache = job.get("cache_dir")
    longest = job.get("retry_max_seconds")

    def wait(seconds: float) -> None:
        """A retry wait, in slices with a sign of life after each, so it does not look like a stall."""
        step = float(job.get("heartbeat_seconds") or seconds)
        while seconds > 0:
            sleep(min(step, seconds))
            seconds -= step
            wcommon.report(job, done, total)

    wcommon.report(job, done, total)
    for i, t in enumerate(job["turns"]):
        voice = job["voices"][t["speaker"]]
        key = wcommon.line_key(t["text"], voice, rate)
        data = wcommon.load_line(cache, key, rate) if cache else None
        if data is None:
            mp3 = os.path.join(out_dir, "%s.turn%03d.mp3" % (os.path.basename(job["out"]), i))
            wav = mp3[:-4] + ".wav"
            try:
                wcommon.with_retries(lambda: speak(t["text"], voice, mp3), int(job["attempts"]),
                                     float(job["retry_seconds"]), wait,
                                     max_s=None if longest is None else float(longest),
                                     jitter=float(job.get("retry_jitter") or 0), rand=rand)
                mp3_to_wav(mp3, wav, rate)
                with open(wav, "rb") as fh:
                    _r, _ch, data = wcommon.parse_wav(fh.read())
            finally:
                for p in (mp3, wav):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            if cache:
                wcommon.save_line(cache, key, data, rate)
        pcm += data
        durations.append(wcommon.pcm_ms(data, rate))
        done = i + 1
        wcommon.report(job, done, total)
    wcommon.write_wav(job["out"], bytes(pcm), rate)
    return durations


if __name__ == "__main__":
    sys.exit(wcommon.worker_main(synthesize))
