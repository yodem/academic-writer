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

    def render_chunk(self, turns: List[Dict[str, Any]], voices: Dict[str, str],
                     out_wav_path: str, sample_rate: int) -> List[int]:
        self.announce()
        job = {
            "voices": dict(voices),
            "turns": [{"speaker": t["speaker"], "text": t["text"]} for t in turns],
            "attempts": int(self.cfg.get("attempts", 3)),
            "retry_seconds": float(self.cfg.get("retrySeconds", 2)),
            "out": str(out_wav_path),
            "sample_rate": int(sample_rate),
        }
        return self.run_job(job, len(turns))
