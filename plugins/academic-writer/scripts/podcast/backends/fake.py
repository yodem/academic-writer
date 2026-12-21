"""Fake backend: a sine tone per speaker, no network. For tests and dry runs."""
from __future__ import annotations

import math
import struct
import wave
from typing import Any, Dict, List

AMPLITUDE = 0.3
BASE_HZ = 180.0
STEP_HZ = 70.0
FADE_MS = 5


class Backend:
    name = "fake"
    turn_timing = "exact"
    cloud = False

    def __init__(self, thresholds: Dict[str, Any], language: str) -> None:
        self.wpm = float(thresholds["wpm"]["fake"][language])

    def voices(self, episode: Dict[str, Any]) -> Dict[str, str]:
        return {spk: "tone-%d" % int(BASE_HZ + STEP_HZ * i)
                for i, spk in enumerate(sorted(episode["hosts"]))}

    def turn_ms(self, turn: Dict[str, Any]) -> int:
        return int(round(len(str(turn["text"]).split()) / self.wpm * 60000))

    def render_chunk(self, turns: List[Dict[str, Any]], voices: Dict[str, str],
                     out_wav_path: str, sample_rate: int) -> List[int]:
        durations: List[int] = []
        frames = bytearray()
        fade = sample_rate * FADE_MS // 1000
        for turn in turns:
            hz = float(voices[turn["speaker"]].split("-")[1])
            ms = self.turn_ms(turn)
            n = ms * sample_rate // 1000
            for i in range(n):
                edge = min(i, n - 1 - i, fade) / float(fade) if fade else 1.0
                sample = AMPLITUDE * edge * math.sin(2 * math.pi * hz * i / sample_rate)
                frames += struct.pack("<h", int(sample * 32767))
            durations.append(n * 1000 // sample_rate)
        with wave.open(str(out_wav_path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(bytes(frames))
        return durations
