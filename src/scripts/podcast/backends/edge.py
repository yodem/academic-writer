"""Edge read-aloud backend (cloud), run by workers/edge_worker.py. Needs ffmpeg to turn each turn's mp3 into WAV.

Microsoft's read-aloud service is unofficial and can change or stop without notice. Each turn is tried up to
``attempts`` times (thresholds podcast.engines.edge), with waits that grow. With ``cache_dir`` set, finished lines
are kept there and not spoken again.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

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

    def _schedule(self) -> Dict[str, Any]:
        first = float(self.cfg.get("retrySeconds", 2))
        return {"attempts": int(self.cfg.get("attempts", 3)), "retry_seconds": first,
                "retry_max_seconds": float(self.cfg.get("retryMaxSeconds", first)),
                "retry_jitter": float(self.cfg.get("retryJitterShare", 0))}

    def limits(self, turns: List[Dict[str, Any]]) -> Dict[str, float]:
        out = super().limits(turns)
        plan = self._schedule()
        waits = wcommon.retry_waits(plan["attempts"], plan["retry_seconds"], plan["retry_max_seconds"])
        each = sum(waits) + len(waits) * self.timeouts()["edgeAttemptSeconds"]
        out["total_s"] += len(turns) * each  # every retry of every line fits in, at its longest wait
        return out

    def saved_lines(self, turns: List[Dict[str, Any]], voices: Dict[str, str], sample_rate: int,
                    cache_dir: Optional[Path]) -> int:
        """How many of these lines are already kept in ``cache_dir``, and so are not spoken again."""
        if not cache_dir:
            return 0
        return sum(wcommon.load_line(str(cache_dir), wcommon.line_key(t["text"], voices[t["speaker"]], sample_rate),
                                     sample_rate) is not None for t in turns)

    def render_chunk(self, turns: List[Dict[str, Any]], voices: Dict[str, str],
                     out_wav_path: str, sample_rate: int) -> List[int]:
        if self.saved_lines(turns, voices, int(sample_rate), self.cache_dir) < len(turns):
            self.announce()  # nothing is sent when every line is already here
        job = {
            "voices": dict(voices),
            "turns": [{"speaker": t["speaker"], "text": t["text"]} for t in turns],
            "heartbeat_seconds": float(self.timeouts()["heartbeatSeconds"]),
            "out": str(out_wav_path),
            "sample_rate": int(sample_rate),
        }
        job.update(self._schedule())
        if self.cache_dir:
            job["cache_dir"] = str(Path(self.cache_dir).resolve())
        return self.run_job(job, len(turns))
