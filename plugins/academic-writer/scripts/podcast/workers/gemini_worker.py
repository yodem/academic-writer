#!/usr/bin/env python3
"""Gemini speech worker: one multi-speaker request for one chunk. Runs in the gemini engine's own venv.

The google-genai package is imported only inside ``synthesize`` so the pure helpers here can be imported
and tested without it. The key arrives in this process's environment as GOOGLE_API_KEY: the Gemini backend resolves it the plugin's
way and sets it for this child only.
"""
from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wcommon  # noqa: E402

DEFAULT_RATE = 24000


def audio_to_wav_parts(parts: Sequence[bytes]) -> Tuple[int, bytes]:
    """(sample rate, 16-bit mono PCM) from the audio parts of a response.

    A part that starts with b"RIFF" is a WAV (gemini-3.8 answers audio/wav); anything else is raw PCM,
    24 kHz mono 16-bit. Several parts are joined in order.
    """
    rate = 0
    pcm = bytearray()
    for part in parts:
        if part[:4] == b"RIFF":
            r, ch, data = wcommon.parse_wav(part)
            if ch != 1:
                raise wcommon.EngineError("Gemini returned stereo audio, which is not expected.")
        else:
            r, data = DEFAULT_RATE, part
        rate = rate or r
        pcm += data
    if not pcm:
        raise wcommon.EngineError("Gemini returned no audio.")
    return rate or DEFAULT_RATE, bytes(pcm)


def turn_durations(total_ms: int, texts: Sequence[str]) -> List[int]:
    """Gemini returns one audio for the whole chunk, so each turn's length is an estimate: the chunk's
    length split in proportion to the word count of each turn."""
    return wcommon.split_ms(total_ms, texts)


def synthesize(job: Dict[str, Any]) -> List[int]:
    from google import genai  # type: ignore
    from google.genai import types  # type: ignore

    key = os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise wcommon.EngineError("GOOGLE_API_KEY is not set.")
    # The speech models are only listed on v1alpha; v1beta and v1 reject speechConfig.
    client = genai.Client(api_key=key, http_options=types.HttpOptions(api_version="v1alpha"))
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
    resp = client.models.generate_content(model=job["model"],
                                          contents=[types.Content(role="user", parts=parts)], config=config)
    cands = getattr(resp, "candidates", None) or []
    if not cands or not getattr(cands[0].content, "parts", None):
        raise wcommon.EngineError("Gemini returned nothing (%s)." % (getattr(cands[0], "finish_reason", "no answer")
                                                                      if cands else "no answer"))
    audio = [p.inline_data.data for p in cands[0].content.parts if getattr(p, "inline_data", None)]
    rate, pcm = audio_to_wav_parts(audio)
    wcommon.write_wav(job["out"], pcm, rate)
    return turn_durations(wcommon.pcm_ms(pcm, rate), [t["text"] for t in job["turns"]])


if __name__ == "__main__":
    sys.exit(wcommon.worker_main(synthesize))
