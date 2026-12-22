#!/usr/bin/env python3
"""BlueTTS worker (Hebrew and English). Runs in the bluetts engine's own venv (Python 3.12 or newer)."""
from __future__ import annotations

import os
import sys
from typing import Any, Dict, List

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wcommon  # noqa: E402


def to_pcm16(samples: Any) -> bytes:
    """Float samples in [-1, 1] to little-endian 16-bit PCM."""
    import numpy as np  # type: ignore

    arr = np.clip(np.asarray(samples, dtype="float32").reshape(-1), -1.0, 1.0)
    return (arr * 32767.0).astype("<i2").tobytes()


def synthesize(job: Dict[str, Any]) -> List[int]:
    repo = job["repo_dir"]  # the BlueTTS source, unpacked by install.py; the package lives in its src/
    sys.path.insert(0, os.path.join(repo, "src"))
    from blue_onnx import BlueTTS, load_voice_style  # type: ignore

    voices_dir = os.path.join(repo, "voices")
    names = sorted(set(job["voices"].values()))
    first = names[0]
    tts = BlueTTS(onnx_dir=job["onnx_dir"], style_json=os.path.join(voices_dir, first + ".json"),
                  config_path=os.path.join(repo, "config", "tts.json"))
    styles = {first: tts.style}
    for n in names[1:]:
        styles[n] = load_voice_style([os.path.join(voices_dir, n + ".json")])
    pcm = bytearray()
    durations: List[int] = []
    rate = 0
    total = len(job["turns"])
    wcommon.report(job, 0, total)  # the model has loaded
    for t in job["turns"]:
        samples, rate = tts.synthesize(t["text"], lang=job["language"], style=styles[job["voices"][t["speaker"]]],
                                       seed=int(job["seed"]))
        chunk = to_pcm16(samples)
        pcm += chunk
        durations.append(wcommon.pcm_ms(chunk, int(rate)))
        wcommon.report(job, len(durations), total)
    wcommon.write_wav(job["out"], bytes(pcm), int(rate))
    return durations


if __name__ == "__main__":
    sys.exit(wcommon.worker_main(synthesize))
