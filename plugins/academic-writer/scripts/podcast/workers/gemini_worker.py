#!/usr/bin/env python3
"""Gemini speech worker: one multi-speaker request for one chunk. Runs in the gemini engine's own venv.

The google-genai package is imported only inside ``synthesize`` so the pure helpers here can be imported
and tested without it. The key arrives in this process's environment as GOOGLE_API_KEY: the Gemini backend resolves it the plugin's
way and sets it for this child only.

A failure is reported as a class (bad_key, quota, blocked, network, other) and one plain sentence. Google's own text
never leaves this file: it is JSON, and can hold addresses and the request.
"""
from __future__ import annotations

import os
import re
import sys
from array import array
from typing import Any, Dict, Iterator, List, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wcommon  # noqa: E402

DEFAULT_RATE = 24000


SENTENCES = {
    "bad_key": "Google did not accept the Gemini key (/academic-writer:setup changes it)",
    "quota": "Gemini's usage limit is reached for now",
    "blocked": "Gemini sent back no audio, which can happen when its safety filter stops the text",
    "network": "Gemini could not be reached; check the internet connection",
    "other": "Gemini could not speak this part",
}
# finish reasons that mean the answer was held back, even when some audio came with it
BLOCKED_REASONS = ("SAFETY", "IMAGE_SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION")
NETWORK_MODULES = ("httpx", "httpx2", "httpcore", "httpcore2", "requests", "urllib3", "aiohttp", "websockets")


class GeminiError(wcommon.EngineError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(SENTENCES[code] + detail)
        self.code = code


def _values(node: Any, key: str) -> Iterator[str]:
    """Every text value under ``key`` anywhere in an error body."""
    if isinstance(node, dict):
        if isinstance(node.get(key), str):
            yield node[key]
        node = list(node.values())
    if isinstance(node, (list, tuple)):
        for item in node:
            yield from _values(item, key)


def classify(exc: BaseException) -> GeminiError:
    """The class of an error from the request: the reason and status Google gives first, then the HTTP code. Read
    from attributes, so the google package is not needed here."""
    body = getattr(exc, "details", None)
    reasons = list(_values(body, "reason"))
    status = str(getattr(exc, "status", None) or next(_values(body, "status"), ""))
    message = str(getattr(exc, "message", None) or next(_values(body, "message"), ""))
    code = getattr(exc, "code", None)
    if not isinstance(code, int):
        code = 0
    if any(r.startswith("API_KEY_") for r in reasons) or status in ("UNAUTHENTICATED", "PERMISSION_DENIED"):
        return GeminiError("bad_key")
    if status == "RESOURCE_EXHAUSTED":
        return GeminiError("quota")
    if code == 400 and re.search(r"api[ _]key (is )?(not valid|invalid|expired)|(invalid|expired) api[ _]key",
                                 message, re.I):
        return GeminiError("bad_key")
    if code in (401, 403):
        return GeminiError("bad_key")
    if code == 429:
        return GeminiError("quota")
    if not code and (isinstance(exc, OSError)
                     or any(c.__module__.split(".")[0] in NETWORK_MODULES for c in type(exc).__mro__)):
        return GeminiError("network")
    return GeminiError("other", " (error %d)" % code if code else "")


def response_audio(resp: Any) -> List[bytes]:
    """The audio parts of a response; an answer without audio, or one held back, is "blocked"."""
    cands = getattr(resp, "candidates", None) or []
    if not cands:
        raise GeminiError("blocked")
    reason = getattr(cands[0], "finish_reason", None)
    parts = getattr(getattr(cands[0], "content", None), "parts", None) or []
    audio = [p.inline_data.data for p in parts if getattr(p, "inline_data", None) and p.inline_data.data]
    if not audio or str(getattr(reason, "name", reason)) in BLOCKED_REASONS:
        raise GeminiError("blocked")
    return audio


def resample(pcm: bytes, rate: int, to_rate: int) -> bytes:
    """16-bit mono PCM at ``to_rate`` by linear interpolation (audioop is gone from Python 3.13)."""
    if rate == to_rate:
        return pcm
    src = array("h", pcm)
    if sys.byteorder == "big":  # WAV samples are little-endian
        src.byteswap()
    step = rate / float(to_rate)
    last = len(src) - 1
    out = array("h", bytes(2 * int(round(len(src) / step))))
    for i in range(len(out)):
        pos = min(i * step, last)
        left = int(pos)
        right = min(left + 1, last)
        out[i] = int(round(src[left] + (src[right] - src[left]) * (pos - left)))
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()


def audio_to_wav_parts(parts: Sequence[bytes]) -> Tuple[int, bytes]:
    """(sample rate, 16-bit mono PCM) from the audio parts of a response.

    A part that starts with b"RIFF" is a WAV (gemini-3.8 answers audio/wav); anything else is raw PCM,
    24 kHz mono 16-bit. Several parts are joined in order, all brought to the highest rate among them.
    """
    pieces: List[Tuple[int, bytearray, bool]] = []  # (rate, pcm, raw)
    for part in parts:
        raw = part[:4] != b"RIFF"
        if raw:
            rate, data = DEFAULT_RATE, part
        else:
            rate, channels, data = wcommon.parse_wav(part)
            if channels != 1:
                raise wcommon.EngineError("Gemini returned stereo audio, which is not expected")
        if raw and pieces and pieces[-1][2]:
            pieces[-1][1].extend(data)  # raw parts are one stream: a sample can be split between two
        else:
            pieces.append((rate or DEFAULT_RATE, bytearray(data), raw))
    target = max((p[0] for p in pieces), default=DEFAULT_RATE)
    pcm = b"".join(resample(bytes(d[:len(d) - len(d) % 2]), r, target) for r, d, _ in pieces)
    if not pcm:
        raise GeminiError("blocked")
    return target, pcm


def turn_durations(total_ms: int, texts: Sequence[str]) -> List[int]:
    """Gemini returns one audio for the whole chunk, so each turn's length is an estimate: the chunk's
    length split in proportion to the word count of each turn."""
    return wcommon.split_ms(total_ms, texts)


def synthesize(job: Dict[str, Any]) -> List[int]:
    from google import genai  # type: ignore
    from google.genai import types  # type: ignore

    key = os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise GeminiError("bad_key")
    speakers = job["speakers"]  # [{"name", "voice"}], one per host
    config = types.GenerateContentConfig(
        response_modalities=["AUDIO"],
        speech_config=types.SpeechConfig(multi_speaker_voice_config=types.MultiSpeakerVoiceConfig(
            speaker_voice_configs=[
                types.SpeakerVoiceConfig(speaker=s["name"], voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=s["voice"])))
                for s in speakers])))
    # Every text part needs speech_metadata.speaker; no system_instruction (the model rejects it).
    parts = [types.Part(text=t["text"], speech_metadata=types.SpeechMetadata(speaker=t["speaker"], style=job["style"]))
             for t in job["turns"]]
    try:
        # The speech models are only listed on v1alpha; v1beta and v1 reject speechConfig.
        # No retry options: the library then never retries, and backends/gemini.py owns the only retry.
        client = genai.Client(api_key=key, http_options=types.HttpOptions(api_version="v1alpha"))
        resp = client.models.generate_content(model=job["model"],
                                              contents=[types.Content(role="user", parts=parts)], config=config)
    except Exception as exc:
        raise classify(exc) from None
    rate, pcm = audio_to_wav_parts(response_audio(resp))
    wcommon.write_wav(job["out"], pcm, rate)
    return turn_durations(wcommon.pcm_ms(pcm, rate), [t["text"] for t in job["turns"]])


def speak(job: Dict[str, Any]) -> List[int]:
    """``synthesize``, with anything unforeseen (a broken install, a full disk) told as a plain sentence too."""
    try:
        return synthesize(job)
    except wcommon.EngineError as exc:
        exc.code = exc.code or "other"  # the audio helpers raise without a class
        raise
    except Exception:
        raise GeminiError("other") from None


if __name__ == "__main__":
    sys.exit(wcommon.worker_main(speak))
