"""Speech backends for the podcast renderer.

Interface (one per engine, a module in this package exposing a class named ``Backend``):

    class Backend:
        name: str            # registry name, e.g. "fake"
        cloud: bool          # True when text leaves the machine
        turn_timing: str     # "exact": render_chunk's durations are measured, so the assembler slices at them;
                             # "chunk": they are estimates (Gemini), so the chunk audio is never sliced
        def __init__(self, thresholds, language): ...
        def voices(self, episode) -> dict      # speaker id -> voice name
        def render_chunk(self, turns, voices, out_wav_path, sample_rate) -> list

``render_chunk`` takes the chunk's turn dicts in order, writes ONE mono 16-bit WAV
containing the turns back to back with no pauses (the assembler adds pauses), and returns
a list with the duration in milliseconds of each turn's audio, in the same order. The
assembler slices the WAV by those durations. The WAV should be written at ``sample_rate``;
if it is not, the assembler converts it.

``get(name, thresholds, language)`` imports the engine lazily, so a missing engine never
breaks the others.
"""
from __future__ import annotations

import importlib
from typing import Any, Dict, Optional

KNOWN = ("fake", "gemini", "bluetts", "edge", "kokoro")


class BackendError(Exception):
    timed_out = False   # True when the engine was stopped at a time limit


def get(name: str, thresholds: Optional[Dict[str, Any]] = None, language: str = "en") -> Any:
    if name not in KNOWN:
        raise BackendError("unknown backend '%s'; known backends: %s" % (name, ", ".join(KNOWN)))
    try:
        module = importlib.import_module("%s.%s" % (__name__, name))
    except ImportError as exc:
        raise BackendError("backend '%s' is not available: %s" % (name, exc))
    return module.Backend(thresholds or {}, language)
