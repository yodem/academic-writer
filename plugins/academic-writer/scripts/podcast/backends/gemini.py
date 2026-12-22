"""Gemini speech backend (cloud). One multi-speaker request per chunk, run by workers/gemini_worker.py.

Gemini returns one audio for the whole chunk, so per-turn durations are an estimate: the chunk's length
split by word count (see the worker). One retry on failure (none after a timeout); then render.py may hand the chunk to the fallback
engine it resolved (flag, profile, thresholds podcast.fallback), if that engine is installed. A rejected key
is not retried, and Gemini is not called again in that run.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from . import BackendError
from workers import wcommon


class Backend(wcommon.EngineBackend):
    name = "gemini"
    turn_timing = "chunk"   # one audio per chunk: per-turn durations are estimates, so the audio is never sliced
    label = "Gemini"
    cloud = True
    service = "Google (Gemini)"
    worker = "gemini_worker.py"
    error = BackendError
    needs_key = True
    dead: Optional[Exception] = None  # the rejected-key error, once Google has refused the key

    def limits(self, turns: List[Dict[str, Any]]) -> Dict[str, float]:
        """One request, silent while healthy: only a total limit."""
        return {"total_s": self.timeouts()["geminiSeconds"]}

    def _timed_out(self, exc: Any) -> Exception:
        err = BackendError("Gemini did not answer within %s, so it was stopped"
                           % wcommon.procs.duration(exc.seconds))
        err.timed_out = True
        return err

    def preflight(self) -> None:
        if not wcommon.google_api_key():
            raise BackendError("Gemini needs a Google API key, and none is set. Run /academic-writer:setup to add "
                               "one, or pick another voice engine.")

    def child_env(self, env: Dict[str, str]) -> Dict[str, str]:
        """Only the Gemini worker gets the key, under the name the Google library reads."""
        env = super().child_env(env)
        env["GOOGLE_API_KEY"] = wcommon.google_api_key()
        return env

    def render_chunk(self, turns: List[Dict[str, Any]], voices: Dict[str, str],
                     out_wav_path: str, sample_rate: int) -> List[int]:
        if self.dead:
            raise self.dead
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
                if getattr(exc, "code", "") == "bad_key":  # the same key would be refused again, for every part
                    self.dead = exc
                    raise
                if exc.timed_out:  # a second try would double a long wait: let the fallback take over
                    raise
                last = exc
        raise last
