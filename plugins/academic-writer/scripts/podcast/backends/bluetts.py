"""BlueTTS backend (local, Hebrew and English), run by workers/bluetts_worker.py in its own Python 3.12+ venv.

Per-turn durations are measured: each turn is synthesized on its own with a fixed seed.
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import BackendError
from workers import wcommon


class Backend(wcommon.EngineBackend):
    name = "bluetts"
    label = "BlueTTS"
    cloud = False
    worker = "bluetts_worker.py"
    error = BackendError

    def render_chunk(self, turns: List[Dict[str, Any]], voices: Dict[str, str],
                     out_wav_path: str, sample_rate: int) -> List[int]:
        try:
            home = wcommon.engine_home(self.name)
        except wcommon.EngineError as exc:
            raise BackendError(str(exc))
        job = {
            "language": self.language,
            "voices": dict(voices),
            "turns": [{"speaker": t["speaker"], "text": t["text"]} for t in turns],
            "seed": int(self.cfg.get("seed", 1234)),
            "onnx_dir": str(home / "model" / "onnx"),
            "repo_dir": str(home / "repo"),
            "out": str(out_wav_path),
            "sample_rate": int(sample_rate),
        }
        return self.run_job(job, len(turns))
