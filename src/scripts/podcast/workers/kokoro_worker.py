#!/usr/bin/env python3
"""Kokoro worker (English only). Runs in the kokoro engine's own venv. Text arrives already cleaned."""
from __future__ import annotations

import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wcommon  # noqa: E402

SILENCE_MS = 50


def to_pcm16(samples: Any) -> bytes:
    import numpy as np  # type: ignore

    arr = np.clip(np.asarray(samples, dtype="float32").reshape(-1), -1.0, 1.0)
    return (arr * 32767.0).astype("<i2").tobytes()


def synthesize(job: Dict[str, Any]) -> List[int]:
    from kokoro_onnx import Kokoro  # type: ignore

    k = Kokoro(job["model_path"], job["voices_path"])
    pcm = bytearray()
    durations: List[int] = []
    rate = 24000
    total = len(job["turns"])
    wcommon.report(job, 0, total)  # the model has loaded
    for t in job["turns"]:
        if not t["text"].strip():  # nothing speakable left after cleaning: a short silence keeps the timing aligned
            data = b"\x00\x00" * (rate * SILENCE_MS // 1000)
        else:
            samples, rate = k.create(t["text"], voice=job["voices"][t["speaker"]], speed=float(job["speed"]),
                                     lang="en-us")
            data = to_pcm16(samples)
        pcm += data
        durations.append(wcommon.pcm_ms(data, int(rate)))
        wcommon.report(job, len(durations), total)
    wcommon.write_wav(job["out"], bytes(pcm), int(rate))
    return durations


if __name__ == "__main__":
    sys.exit(wcommon.worker_main(synthesize))
