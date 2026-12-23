"""Join per-chunk WAV files into one episode: pauses, loudness, MP3 with chapters.

WAV work uses the stdlib ``wave`` module; ffmpeg is used only to convert a WAV whose
rate or channels differ, and to make and check the loudness-normalised MP3 with chapters.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import wave
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent / "workers"))
import procs  # noqa: E402


class AssembleError(Exception):
    pass


class AssembleTimeout(AssembleError):
    pass


class PeakError(AssembleError):
    """The finished MP3 is over the peak limit, or its peak cannot be read; the spoken parts are not at fault.
    ``headroom`` is what the last try was set to when that try was measured and over the limit, else None."""

    def __init__(self, message: str, headroom: Optional[float] = None) -> None:
        super().__init__(message)
        self.headroom = headroom


MAX_PEAK_DBTP = -1.0  # for a settings file that has no loudness.maxPeakDbtp


def require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise AssembleError("ffmpeg is not installed: see setup health")


def _ffmpeg_seconds(audio_seconds: float = 0.0, thresholds: Optional[Mapping[str, Any]] = None) -> float:
    t = procs.limits(thresholds)
    return t["ffmpegSeconds"] + audio_seconds * t["ffmpegSecondsPerAudioSecond"]


def _run_capture(cmd: List[str], seconds: Optional[float] = None) -> str:
    """Run a command and return its stderr text (ffmpeg prints the loudnorm report there)."""
    seconds = _ffmpeg_seconds() if seconds is None else seconds
    try:
        done = procs.run(cmd, total_s=seconds, check=True)
    except procs.ProcTimeout:
        raise AssembleTimeout("ffmpeg took longer than %s, so it was stopped." % procs.duration(seconds))
    except procs.ProcFailed as exc:
        tail = exc.stderr.strip().splitlines()[-3:]
        raise AssembleError("ffmpeg failed: " + " | ".join(tail))
    return done.stderr


def _measure(report: str) -> Any:
    """The measured values from a loudnorm print_format=json report, or None when they cannot be read."""
    start, end = report.rfind("{"), report.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        data = json.loads(report[start:end + 1])
        got = {k: float(data[k]) for k in ("input_i", "input_tp", "input_lra", "input_thresh", "target_offset")}
    except (ValueError, KeyError, TypeError):
        return None
    if any(v != v or v in (float("inf"), float("-inf")) for v in got.values()):
        return None
    return got


def _first_pass(joined: Path, loud: Dict[str, Any], seconds: Optional[float] = None) -> Any:
    """loudnorm's measurement of the joined audio, or None when it cannot be read."""
    base = "loudnorm=I=%s:TP=%s:LRA=%s" % (loud["I"], loud["TP"], loud["LRA"])
    try:
        report = _run_capture(["ffmpeg", "-hide_banner", "-nostats", "-i", str(joined), "-af",
                               base + ":print_format=json", "-f", "null", "-"],
                              **({} if seconds is None else {"seconds": seconds}))
    except AssembleTimeout:
        raise  # the encode would only get stuck the same way
    except AssembleError:
        report = ""
    return _measure(report)


def _ceiling(loud: Dict[str, Any]) -> float:
    """The peak an encode aims under: the lower of the true-peak target and the hard limit."""
    return min(float(loud["TP"]), float(loud.get("maxPeakDbtp", MAX_PEAK_DBTP)))


def _filter(m: Any, loud: Dict[str, Any], sample_rate: int, headroom: float, gain: float = 0.0) -> str:
    tp = _ceiling(loud)
    base = "loudnorm=I=%s:TP=%s:LRA=%s" % (loud["I"], loud["TP"], loud["LRA"])
    ceiling = 10 ** (max(tp - headroom, -24.0) / 20.0)  # alimiter takes no lower limit
    one = "alimiter=limit=%.6f:attack=5:release=50:level=false" % ceiling
    # loudnorm works at 192 kHz: limit there (it sees inter-sample peaks), bring the audio to the output rate, and
    # limit once more so the peaks the encoder receives are under the ceiling too.
    limiter = "," + one + ((",aresample=%d," % sample_rate + one) if sample_rate else "")
    if gain:
        limiter = ",volume=%.2fdB" % gain + limiter
    if m is None:
        return base + limiter
    return (base + ":measured_I=%s:measured_TP=%s:measured_LRA=%s:measured_thresh=%s:offset=%s:linear=true"
            % (m["input_i"], m["input_tp"], m["input_lra"], m["input_thresh"], m["target_offset"])) + limiter


def loudnorm_filter(joined: Path, loud: Dict[str, Any], sample_rate: int = 0,
                    seconds: Optional[float] = None) -> str:
    """The -af filter for the first encode. Two-pass loudnorm: a first pass measures the joined audio, the second
    uses those numbers (linear when the peak ceiling allows it; ffmpeg falls back to dynamic mode when it does
    not, so the integrated target is still reached). A fixed lift (loudness.liftDb) makes up what the limiter takes
    off the loudness, and an alimiter then holds the peak at the true-peak target minus the encoder headroom
    (loudness.encoderHeadroomDb), because the MP3 encoder adds a little peak of its own.
    The limiter is short (5 ms attack, 50 ms release) and does not re-normalise (level=false).
    When the first pass cannot be read, a single loudnorm pass is used, followed by the same limiter."""
    return _filter(_first_pass(joined, loud, seconds), loud, sample_rate, float(loud["encoderHeadroomDb"]),
                   float(loud["liftDb"]))


def measure(mp3: Path, seconds: Optional[float] = None) -> Optional[Tuple[float, float]]:
    """(integrated loudness in LUFS, true peak in dBTP) of a finished file, or None when they cannot be read."""
    got = _measure(_run_capture(["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp3), "-map", "0:a", "-af",
                                 "loudnorm=print_format=json", "-f", "null", "-"], seconds))
    return None if got is None else (got["input_i"], got["input_tp"])


def encode(joined: Path, meta: Path, thresholds: Dict[str, Any], workdir: Path,
           seconds: float, headroom_db: Optional[float] = None) -> Dict[str, Any]:
    """Encode the joined WAV to MP3 and check the finished file, at most loudness.maxEncodes times.

    The first attempt holds the peak loudness.encoderHeadroomDb (or ``headroom_db``) under loudness.TP and lifts by
    loudness.liftDb.
    The encoder's own peak is nearly random: it can move by over 1 dB for a 0.1 dB change of setting, and chasing
    the overshoot with a lower ceiling and more gain made real episodes worse. So a retry after a peak miss is just
    a new draw (the headroom goes up by the small loudness.encoderNudgeDb), and only a large step is reliable: the
    last allowed attempt, when none has met the peak yet, uses loudness.safeHeadroomDb, even if the episode then
    ends a little quiet. On any other retry, a loudness outside loudness.toleranceLU is corrected as gain before
    the limiter.
    Every attempt is kept and the best one wins: the first that meets both, else the one meeting the peak that is
    closest in loudness, else the lowest peak. When even that one is over loudness.maxPeakDbtp, or the peak of the
    first attempt cannot be read, PeakError is raised and no file is handed on.
    Returns {"mp3", "lufs", "peakDbtp", "encodes", "warnings"}."""
    loud = thresholds["loudness"]
    sr = int(thresholds["sampleRate"])
    target, ceiling = float(loud["I"]), _ceiling(loud)
    first = _first_pass(joined, loud, seconds)
    headroom = float(loud["encoderHeadroomDb"]) if headroom_db is None else headroom_db
    gain, used = float(loud["liftDb"]), headroom
    tries: List[Tuple[Tuple[int, float], Path, float, float]] = []
    count = 0
    most = max(1, int(loud["maxEncodes"]))
    while count < most:
        mp3 = workdir / ("try-%d.mp3" % count)
        try:
            _run_capture(["ffmpeg", "-y", "-loglevel", "error", "-i", str(joined), "-i", str(meta),
                          "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1",
                          "-af", _filter(first, loud, sr, headroom, gain),
                          "-ac", "1", "-ar", str(sr), "-c:a", "libmp3lame", "-b:a", str(thresholds["mp3Bitrate"]),
                          "-id3v2_version", "3", str(mp3)], seconds)
        except AssembleError:
            if not tries:
                raise
            break  # a finished attempt is in hand: a failed retry must not lose it
        count += 1
        try:
            got = measure(mp3, seconds)
        except AssembleError:
            got = None
        if got is None:
            if tries:
                break
            raise PeakError("The loudest moments of the finished episode could not be measured, so the new episode "
                            "was not saved and nothing in the output folder was replaced.")
        lufs, peak = got
        peak_ok = peak <= ceiling
        loud_ok = abs(target - lufs) <= float(loud["toleranceLU"])
        rank = (0, 0.0) if peak_ok and loud_ok else (1, abs(target - lufs)) if peak_ok else (2, peak)
        tries.append((rank, mp3, lufs, peak))
        used = headroom
        if peak_ok and loud_ok:
            break
        safe = float(loud["safeHeadroomDb"])
        if count == most - 1 and headroom < safe and all(t[0][0] == 2 for t in tries):  # last chance, no peak met
            headroom = safe
            continue
        if not peak_ok:
            headroom += float(loud["encoderNudgeDb"])
        if not loud_ok:
            gain += target - lufs
    rank, mp3, lufs, peak = min(tries, key=lambda t: t[0])
    limit = float(loud.get("maxPeakDbtp", MAX_PEAK_DBTP))
    if peak > limit:
        raise PeakError("The loudest moments of this episode still reach %.2f dBTP after %d %s, over the %.1f "
                        "dBTP limit, so the new episode was not saved and nothing in the output folder was "
                        "replaced." % (peak, count, "try" if count == 1 else "tries", limit), used)
    warnings: List[str] = []
    if rank[0] == 2:
        warnings.append("Warning: the loudest moments of this episode reach %.2f dBTP, over the %.1f limit, even "
                        "after %d tries; the best one was saved and may crackle on some players."
                        % (peak, ceiling, count))
    if abs(target - lufs) > float(loud["toleranceLU"]):
        warnings.append("Warning: this episode plays at %.1f LUFS, %s than the %.1f target."
                        % (lufs, "quieter" if lufs < target else "louder", target))
    return {"mp3": mp3, "lufs": lufs, "peakDbtp": peak, "encodes": count, "warnings": warnings}


def _read_pcm(path: Path, sample_rate: int, workdir: Path) -> bytes:
    """Mono 16-bit PCM at sample_rate; converts through ffmpeg when the file differs."""
    with wave.open(str(path), "rb") as w:
        ok = (w.getframerate() == sample_rate and w.getnchannels() == 1 and w.getsampwidth() == 2)
        if ok:
            return w.readframes(w.getnframes())
    require_ffmpeg()
    converted = workdir / (path.stem + ".conv.wav")
    _run_capture(["ffmpeg", "-y", "-loglevel", "error", "-i", str(path), "-ac", "1", "-ar", str(sample_rate),
          "-c:a", "pcm_s16le", str(converted)])
    with wave.open(str(converted), "rb") as w:
        return w.readframes(w.getnframes())


def pause_ms(prev: Tuple[str, Dict[str, Any]], cur: Tuple[str, Dict[str, Any]], pauses: Dict[str, int]) -> int:
    if prev[0] != cur[0]:
        return int(pauses["segment"])
    if prev[1]["speaker"] != cur[1]["speaker"]:
        return int(pauses["speakerChange"])
    return int(pauses["sameSpeaker"])


def join(chunks: Sequence[Dict[str, Any]], pauses: Dict[str, int], sample_rate: int,
         out_wav: Path, workdir: Path) -> List[Dict[str, Any]]:
    """Concatenate chunk audio with pauses into out_wav; return segment timings.

    Each chunk is {"wav": path, "turns": [(segment_id, turn), ...], "durationsMs": [int, ...], "timing": "exact"}.
    "timing" is the engine's turn_timing: with "exact" the audio is sliced at the per-turn durations and a
    pause is put between turns; with "chunk" (the durations are estimates) the chunk audio is kept whole, with
    no pause inside it, and a pause goes only between chunks. A chunk then holds one segment, so its chapter
    starts at the chunk's start; a segment that spans several chunks starts at its first chunk.
    Returns [{"segmentId", "startMs", "endMs"}] in order (a segment's start is its first
    turn's start, so the pause before it is not part of it).
    """
    frame_bytes = 2
    segments: List[Dict[str, Any]] = []
    prev = None
    pos_frames = 0
    with wave.open(str(out_wav), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(sample_rate)
        for ch in chunks:
            pcm = _read_pcm(Path(ch["wav"]), sample_rate, workdir)
            if ch.get("timing", "exact") == "chunk":
                pairs = ch["turns"]
                if len({p[0] for p in pairs}) != 1:
                    raise AssembleError("a chunk with estimated timing must hold one segment only")
                if prev is not None:
                    gap = pause_ms(prev, pairs[0], pauses) * sample_rate // 1000
                    out.writeframes(b"\x00" * (gap * frame_bytes))
                    pos_frames += gap
                start = pos_frames
                out.writeframes(pcm)
                pos_frames += len(pcm) // frame_bytes
                if not segments or segments[-1]["segmentId"] != pairs[0][0]:
                    segments.append({"segmentId": pairs[0][0], "startMs": start * 1000 // sample_rate})
                segments[-1]["endMs"] = pos_frames * 1000 // sample_rate
                prev = pairs[-1]
                continue
            offset = 0
            n_turns = len(ch["turns"])
            for i, pair in enumerate(ch["turns"]):
                if i == n_turns - 1:
                    piece = pcm[offset:]
                else:
                    size = ch["durationsMs"][i] * sample_rate // 1000 * frame_bytes
                    piece = pcm[offset:offset + size]
                offset += len(piece)
                if prev is not None:
                    gap = pause_ms(prev, pair, pauses) * sample_rate // 1000
                    out.writeframes(b"\x00" * (gap * frame_bytes))
                    pos_frames += gap
                start = pos_frames
                out.writeframes(piece)
                pos_frames += len(piece) // frame_bytes
                end = pos_frames
                if not segments or segments[-1]["segmentId"] != pair[0]:
                    segments.append({"segmentId": pair[0], "startMs": start * 1000 // sample_rate})
                segments[-1]["endMs"] = end * 1000 // sample_rate
                prev = pair
    return segments


def _meta_escape(text: str) -> str:
    for ch in ("\\", "=", ";", "#", "\n"):
        text = text.replace(ch, "\\" + ch)
    return text


def write_ffmetadata(path: Path, title: str, chapters: Sequence[Dict[str, Any]]) -> None:
    lines = [";FFMETADATA1", "title=" + _meta_escape(title)]
    for c in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", "START=%d" % c["startMs"], "END=%d" % c["endMs"],
                  "title=" + _meta_escape(c["title"])]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def assemble(chunks: Sequence[Dict[str, Any]], episode: Dict[str, Any], thresholds: Dict[str, Any],
             out_mp3: Path, headroom_db: Optional[float] = None) -> Dict[str, Any]:
    """Build out_mp3 and return {"chapters", "seconds"} plus what ``encode`` reports about the finished file."""
    require_ffmpeg()
    sr = int(thresholds["sampleRate"])
    titles = {s["id"]: s["title"] for s in episode["segments"]}
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(out_mp3.parent)) as td:
        work = Path(td)
        joined = work / "joined.wav"
        timings = join(chunks, thresholds["pauseMs"], sr, joined, work)
        chapters = [{"segmentId": t["segmentId"], "title": titles[t["segmentId"]],
                     "startMs": t["startMs"], "endMs": t["endMs"]} for t in timings]
        meta = work / "meta.txt"
        write_ffmetadata(meta, episode["title"], chapters)
        with wave.open(str(joined), "rb") as w:
            seconds = w.getnframes() / float(w.getframerate())
        result = encode(joined, meta, thresholds, work, _ffmpeg_seconds(seconds, thresholds),
                        headroom_db)
        os.replace(str(result.pop("mp3")), str(out_mp3))
    result.update(chapters=chapters, seconds=seconds)
    return result
