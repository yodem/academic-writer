"""Gemini speech backend (cloud). One multi-speaker request per chunk, run by workers/gemini_worker.py.

Gemini returns one audio for the whole chunk, so per-turn durations are an estimate: the chunk's length
split by word count (see the worker). One retry on failure; then render.py may switch to BlueTTS if it is
installed (the ``fallback`` attribute).
"""
from __future__ import annotations

from typing import Any, Dict, List

from . import BackendError
from workers import wcommon


class Backend(wcommon.EngineBackend):
    name = "gemini"
    label = "Gemini"
    cloud = True
    service = "Google (Gemini)"
    fallback = "bluetts"
    worker = "gemini_worker.py"
    error = BackendError

    def render_chunk(self, turns: List[Dict[str, Any]], voices: Dict[str, str],
                     out_wav_path: str, sample_rate: int) -> List[int]:
        self.announce()
        names = [self._names.get(spk, spk) for spk in sorted(voices)]
        style = (self.cfg.get("style") or {}).get(self.language, "")
        job = {
            "model": self.cfg["model"],
            "style": style,
            "speakers": [{"name": self._names.get(spk, spk), "voice": voices[spk]} for spk in sorted(voices)],
            "turns": [{"speaker": self._names.get(t["speaker"], t["speaker"]), "text": t["text"]} for t in turns],
            "out": str(out_wav_path),
            "sample_rate": int(sample_rate),
        }
        if len(set(names)) != len(names):
            raise BackendError("Gemini needs the two hosts to have different names.")
        last: Exception = BackendError("Gemini did not run.")
        for _ in range(1 + int(self.cfg.get("retries", 1))):
            try:
                return self.run_job(dict(job), len(turns))
            except BackendError as exc:
                last = exc
        raise last
