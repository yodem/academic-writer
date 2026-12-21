"""Kokoro backend (local, English only), run by workers/kokoro_worker.py in its own venv."""
from __future__ import annotations

import re
from typing import Any, Dict, List

from . import BackendError
from workers import wcommon

MARKUP = re.compile(r"[\[\]<>{}*_#]")


def pronounce(text: str, engine: str, lang: str) -> str:
    """Respell listed words (see references/podcast-pronunciation.json) before the voice reads them."""
    return wcommon.pronounce(text, engine, lang)


def clean_text(text: str, lang: str = "en") -> str:
    """Plain text only: Kokoro reads markup characters aloud."""
    return MARKUP.sub("", pronounce(text, "kokoro", lang)).strip()


class Backend(wcommon.EngineBackend):
    name = "kokoro"
    label = "Kokoro"
    cloud = False
    worker = "kokoro_worker.py"
    error = BackendError

    def __init__(self, thresholds: Dict[str, Any], language: str) -> None:
        if language != "en":
            raise BackendError("Kokoro speaks English only. Pick BlueTTS or Gemini for a Hebrew episode.")
        super().__init__(thresholds, language)

    def render_chunk(self, turns: List[Dict[str, Any]], voices: Dict[str, str],
                     out_wav_path: str, sample_rate: int) -> List[int]:
        try:
            home = wcommon.engine_home(self.name)
        except wcommon.EngineError as exc:
            raise BackendError(str(exc))
        job = {
            "voices": dict(voices),
            "turns": [{"speaker": t["speaker"], "text": clean_text(str(t["text"]), self.language)} for t in turns],
            "speed": float(self.cfg.get("speed", 1.0)),
            "model_path": str(home / "kokoro-v1.0.onnx"),
            "voices_path": str(home / "voices-v1.0.bin"),
            "out": str(out_wav_path),
            "sample_rate": int(sample_rate),
        }
        return self.run_job(job, len(turns))
