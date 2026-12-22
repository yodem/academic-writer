"""Edge read-aloud backend (cloud), run by workers/edge_worker.py. Needs ffmpeg to turn each turn's mp3 into WAV.

Microsoft's read-aloud service is unofficial and can change or stop without notice. Each turn is tried up to
``attempts`` times (thresholds podcast.engines.edge).
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import BackendError
from workers import wcommon


class Backend(wcommon.EngineBackend):
    name = "edge"
    label = "Edge"
    cloud = True
    service = "Microsoft (Edge)"
    worker = "edge_worker.py"
    error = BackendError

    def seconds_per_word(self) -> float:
        return float(self.timeouts()["edgeSecondsPerWord"])

    def limits(self, turns: List[Dict[str, Any]]) -> Dict[str, float]:
        out = super().limits(turns)
        extra = int(self.cfg.get("attempts", 3)) - 1
        each = float(self.cfg.get("retrySeconds", 2)) + self.timeouts()["edgeAttemptSeconds"]
        out["total_s"] += len(turns) * extra * each  # every retry of every line fits in
        return out

    def render_chunk(self, turns: List[Dict[str, Any]], voices: Dict[str, str],
                     out_wav_path: str, sample_rate: int) -> List[int]:
        self.announce()
        job = {
            "voices": dict(voices),
            "turns": [{"speaker": t["speaker"], "text": t["text"]} for t in turns],
            "attempts": int(self.cfg.get("attempts", 3)),
            "retry_seconds": float(self.cfg.get("retrySeconds", 2)),
            "heartbeat_seconds": float(self.timeouts()["heartbeatSeconds"]),
            "out": str(out_wav_path),
            "sample_rate": int(sample_rate),
        }
        return self.run_job(job, len(turns))
