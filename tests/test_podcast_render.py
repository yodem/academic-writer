"""Podcast renderer: audit gate, chunker, fake backend, thresholds, end to end (needs ffmpeg)."""
import copy
import json
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
RENDER = PODCAST / "render.py"
FIX = ROOT / "tests" / "fixtures" / "podcast"
THRESHOLDS = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))["podcast"]

sys.path.insert(0, str(PODCAST))
import assemble  # noqa: E402
import backends  # noqa: E402
import chunking  # noqa: E402

HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
needs_ffmpeg = pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg/ffprobe not installed")


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def render(episode_path, out, *extra):
    return subprocess.run([sys.executable, str(RENDER), str(episode_path), "--backend", "fake",
                           "--out", str(out), *extra], capture_output=True, text=True)


def flat(chunks):
    return [(sid, t["id"]) for ch in chunks for sid, t in ch]


def test_gate_refuses_failed_claim(tmp_path):
    r = render(FIX / "episode-he.json", tmp_path / "o")
    assert r.returncode == 2
    assert "t5" in r.stderr
    assert not (tmp_path / "o").exists()


def test_gate_refuses_missing_audit(tmp_path):
    ep = load("episode-en.json")
    first = ep["segments"][0]["turns"][0]
    del first["audit"]
    path = tmp_path / "ep.json"
    path.write_text(json.dumps(ep), encoding="utf-8")
    r = render(path, tmp_path / "o")
    assert r.returncode == 2
    assert first["id"] in r.stderr


def test_gate_refuses_a_failed_framing_turn(tmp_path):
    ep = load("episode-en.json")
    framing = next(t for s in ep["segments"] for t in s["turns"] if t["kind"] == "framing")
    assert not framing.get("claims")
    framing["audit"] = {"status": "fail", "note": "states a fact with no source", "by": "podcast-auditor"}
    path = tmp_path / "ep.json"
    path.write_text(json.dumps(ep), encoding="utf-8")
    r = render(path, tmp_path / "o")
    assert r.returncode == 2 and framing["id"] in r.stderr
    assert not (tmp_path / "o").exists()


def test_no_flag_skips_the_gate(tmp_path):
    r = render(FIX / "episode-he.json", tmp_path / "o", "--final")
    assert r.returncode == 2 and "t5" in r.stderr


def test_unknown_backend_lists_known_names():
    with pytest.raises(backends.BackendError) as exc:
        backends.get("nope", THRESHOLDS, "en")
    for name in backends.KNOWN:
        assert name in str(exc.value)


def test_unknown_backend_cli_message(tmp_path):
    r = subprocess.run([sys.executable, str(RENDER), str(FIX / "episode-en.json"), "--backend", "nope",
                        "--out", str(tmp_path / "o")], capture_output=True, text=True)
    assert r.returncode == 1 and "known backends" in r.stderr


def test_missing_arguments_exit_nonzero():
    r = subprocess.run([sys.executable, str(RENDER)], capture_output=True, text=True)
    assert r.returncode != 0 and "usage" in r.stderr.lower()


def test_chunker_on_fixtures():
    for name in ("episode-en.json", "episode-he.json"):
        ep = load(name)
        wpm = THRESHOLDS["wpm"]["fake"][ep["language"]]
        per_segment = chunking.chunk(ep, None, wpm)
        assert [ch[0][0] for ch in per_segment] == [s["id"] for s in ep["segments"]]
        one = chunking.chunk(ep, 10 ** 6, wpm)
        assert len(one) == 1
        expected = [(s["id"], t["id"]) for s in ep["segments"] for t in s["turns"]]
        assert flat(per_segment) == expected == flat(one)


@st.composite
def episodes(draw):
    segs = []
    for i in range(draw(st.integers(1, 6))):
        words = draw(st.lists(st.integers(1, 60), min_size=1, max_size=8))
        segs.append({"id": "s%d" % i, "title": "S%d" % i,
                     "turns": [{"id": "s%dt%d" % (i, j), "speaker": "A", "text": " ".join(["w"] * n)}
                               for j, n in enumerate(words)]})
    return {"segments": segs}


@settings(max_examples=200, deadline=None)
@given(ep=episodes(), max_seconds=st.integers(1, 200), wpm=st.integers(60, 200))
def test_chunking_invariants(ep, max_seconds, wpm):
    chunks = chunking.chunk(ep, max_seconds, wpm)
    expected = [(s["id"], t["id"]) for s in ep["segments"] for t in s["turns"]]
    assert flat(chunks) == expected  # every turn once, order kept
    assert all(ch for ch in chunks)
    sizes = {s["id"]: len(s["turns"]) for s in ep["segments"]}
    for ch in chunks:
        total = sum(chunking.turn_seconds(t, wpm) for _, t in ch)
        assert total <= max_seconds or len(ch) == 1
        ids = {sid for sid, _ in ch}
        if len(ids) > 1:  # a chunk that spans segments holds whole segments only
            for sid in ids:
                assert sum(1 for s, _ in ch if s == sid) == sizes[sid]


def test_fake_backend_writes_valid_wav(tmp_path):
    ep = load("episode-en.json")
    b = backends.get("fake", THRESHOLDS, "en")
    assert b.cloud is False and b.name == "fake"
    voices = b.voices(ep)
    assert len(set(voices.values())) == len(ep["hosts"])
    turns = ep["segments"][0]["turns"]
    out = tmp_path / "c.wav"
    durations = b.render_chunk(turns, voices, str(out), THRESHOLDS["sampleRate"])
    assert len(durations) == len(turns)
    with wave.open(str(out), "rb") as w:
        assert w.getframerate() == THRESHOLDS["sampleRate"] and w.getnchannels() == 1
        seconds = w.getnframes() / w.getframerate()
    expect = sum(len(t["text"].split()) for t in turns) / THRESHOLDS["wpm"]["fake"]["en"] * 60
    assert abs(seconds - expect) < 0.01 * len(turns)
    assert abs(sum(durations) / 1000.0 - seconds) < 0.01


def test_thresholds_file_is_read(tmp_path):
    a, b = ("s1", {"speaker": "A"}), ("s1", {"speaker": "B"})
    th = copy.deepcopy(THRESHOLDS)
    th["pauseMs"]["speakerChange"] = 1234
    assert assemble.pause_ms(a, b, th["pauseMs"]) == 1234
    assert assemble.pause_ms(a, b, THRESHOLDS["pauseMs"]) == THRESHOLDS["pauseMs"]["speakerChange"]
    # the CLI reads --thresholds: a file with no fake speaking speed stops the run with a plain message
    bad = tmp_path / "t.json"
    speeds = dict(THRESHOLDS["wpm"], fake={})
    bad.write_text(json.dumps({"podcast": dict(THRESHOLDS, wpm=speeds)}), encoding="utf-8")
    r = render(FIX / "episode-en.json", tmp_path / "o", "--thresholds", str(bad))
    assert r.returncode == 1 and "podcast.wpm.fake." in r.stderr


def test_join_uses_pause_thresholds(tmp_path):
    """Silence between turns comes from pauseMs (runs without ffmpeg: the WAV already matches)."""
    sr = 8000
    wav = tmp_path / "c.wav"
    with wave.open(str(wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x01\x00" * sr * 2)  # two seconds, two turns of one second
    turns = [("s1", {"speaker": "A"}), ("s2", {"speaker": "B"})]
    chunk = {"wav": str(wav), "turns": turns, "durationsMs": [1000, 1000]}
    pauses = {"speakerChange": 111, "sameSpeaker": 22, "segment": 3333}
    timings = assemble.join([chunk], pauses, sr, tmp_path / "j.wav", tmp_path)
    assert timings[0] == {"segmentId": "s1", "startMs": 0, "endMs": 1000}
    assert timings[1]["startMs"] == 1000 + 3333 and timings[1]["endMs"] == 1000 + 3333 + 1000


@needs_ffmpeg
def test_thresholds_pause_changes_length(tmp_path):
    lengths = []
    for pause in (150, 2000):
        th = {"podcast": copy.deepcopy(THRESHOLDS)}
        th["podcast"]["pauseMs"]["sameSpeaker"] = pause
        th["podcast"]["pauseMs"]["speakerChange"] = pause
        tpath = tmp_path / ("t%d.json" % pause)
        tpath.write_text(json.dumps(th), encoding="utf-8")
        r = render(FIX / "episode-en.json", tmp_path / ("o%d" % pause), "--thresholds", str(tpath))
        assert r.returncode == 0, r.stderr
        lengths.append(json.loads(r.stdout.strip().splitlines()[-1])["seconds"])
    assert lengths[1] > lengths[0]


@needs_ffmpeg
def test_end_to_end_fake(tmp_path):
    out = tmp_path / "o"
    r = render(FIX / "episode-en.json", out, "--evidence", str(FIX / "evidence.json"))
    assert r.returncode == 0, r.stderr
    summary = json.loads(r.stdout.strip().splitlines()[-1])
    assert summary["backend"] == "fake" and summary["chunks"] >= 1
    assert (out / "episode.mp3").is_file()
    notes = (out / "show-notes.md").read_text(encoding="utf-8")
    assert "<!-- locate:" in notes
    chapters = json.loads((out / "chapters.json").read_text(encoding="utf-8"))
    assert chapters and chapters[0]["startMs"] == 0
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", str(out / "episode.mp3")],
                           capture_output=True, text=True)
    assert "CHAPTER" in probe.stdout


LOUD = THRESHOLDS["loudness"]


def _measure_loudness(mp3):
    done = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp3), "-af",
                           "loudnorm=print_format=json", "-f", "null", "-"], capture_output=True, text=True)
    blob = done.stderr[done.stderr.rindex("{"):done.stderr.rindex("}") + 1]
    data = json.loads(blob)
    return float(data["input_i"]), float(data["input_tp"])


@needs_ffmpeg
def test_loudness_hits_both_targets(tmp_path):
    """Two-pass loudnorm: integrated loudness near the target and true peak under it."""
    out = tmp_path / "o"
    r = render(FIX / "episode-en.json", out, "--evidence", str(FIX / "evidence.json"))
    assert r.returncode == 0, r.stderr
    loud = THRESHOLDS["loudness"]
    integrated, peak = _measure_loudness(out / "episode.mp3")
    assert peak <= loud["TP"] + 0.3, "true peak %s over target %s" % (peak, loud["TP"])
    assert abs(integrated - loud["I"]) <= 1.0, "integrated %s vs target %s" % (integrated, loud["I"])


def _peaky_wav(path, sr, seconds=20):
    """Quiet noisy body with a loud burst every few seconds: single-pass loudnorm plus the MP3 encoder overshoot it."""
    import math
    import random
    import struct
    rnd = random.Random(1)
    samples = []
    low = 0.0
    for i in range(sr * seconds):
        gain = 0.04 + (0.10 if (i // (sr // 5)) % 17 == 0 else 0.0)
        low += 0.3 * (rnd.uniform(-0.8, 0.8) - low)  # band-limited like speech, so the MP3 encoder behaves as on speech
        v = math.sin(2 * math.pi * 180 * i / sr) * 0.6 + low
        samples.append(int(32767 * gain * v))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(struct.pack("<%dh" % len(samples), *samples))


def _speech_like_wav(path, sr, seconds=60):
    """Amplitude-modulated noise bursts (syllable-rate envelope, word groups, pauses): mimics speech dynamics."""
    import math
    import random
    import struct
    rnd = random.Random(7)
    samples = []
    phrase_len = int(sr * 3.0)
    low = 0.0
    for i in range(sr * seconds):
        pos = i % phrase_len
        t = pos / float(sr)
        voiced = t < 2.2
        env = (0.5 + 0.5 * math.sin(2 * math.pi * 4.0 * t)) if voiced else 0.0
        phrase_gain = 0.05 + 0.10 * ((i // phrase_len) % 5)
        low += 0.3 * (rnd.uniform(-1.0, 1.0) - low)  # band-limited noise, like speech
        v = sum(math.sin(2 * math.pi * 140 * k * t) / k for k in (1, 2, 3, 4)) * 0.4 + low * 0.5  # voiced harmonics + breath
        samples.append(int(32767 * max(-0.95, min(0.95, phrase_gain * env * v * 2.0))))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(struct.pack("<%dh" % len(samples), *samples))


def _assemble_wav(tmp_path, make_wav, seconds):
    sr = THRESHOLDS["sampleRate"]
    wav = tmp_path / "in.wav"
    make_wav(wav, sr, seconds)
    turn = {"id": "t1", "speaker": "a", "text": "x"}
    episode = {"title": "t", "segments": [{"id": "s1", "title": "S", "turns": [turn]}]}
    chunks = [{"wav": str(wav), "turns": [("s1", turn)], "durationsMs": [seconds * 1000], "timing": "exact"}]
    out = tmp_path / "o" / "episode.mp3"
    assemble.assemble(chunks, episode, THRESHOLDS, out)
    return _measure_loudness(out)


@needs_ffmpeg
@pytest.mark.parametrize("make_wav,seconds", [(_peaky_wav, 20), (_speech_like_wav, 60)],
                         ids=["peaky", "speech_like"])
def test_loudness_and_peak_both_hold_on_dynamic_signals(tmp_path, make_wav, seconds):
    """One encode must reach the integrated target (within 1 LU) and keep the true peak at the target (+0.3 dB)."""
    loud = THRESHOLDS["loudness"]
    integrated, peak = _assemble_wav(tmp_path, make_wav, seconds)
    assert peak <= loud["TP"] + 0.3, "true peak %s over target %s" % (peak, loud["TP"])
    assert abs(integrated - loud["I"]) <= 1.0, "integrated %s vs target %s" % (integrated, loud["I"])


def test_loudnorm_filter_falls_back_to_a_limiter_when_pass_one_is_unreadable(monkeypatch, tmp_path):
    monkeypatch.setattr(assemble, "_run_capture", lambda cmd: "no json here")
    af = assemble.loudnorm_filter(tmp_path / "x.wav", LOUD)
    assert af.startswith("loudnorm=I=-16:TP=-1.5:LRA=11,volume=1.00dB,alimiter=limit=")
    limit = float(af.split("limit=")[1].split(":")[0])
    assert abs(limit - 10 ** ((-1.5 - LOUD["encoderHeadroomDb"]) / 20.0)) < 0.001
    assert "attack=5" in af and "release=50" in af and "level=false" in af


def test_loudnorm_filter_second_pass_uses_measured_values(monkeypatch, tmp_path):
    report = ('noise\n{"input_i": "-20.1", "input_tp": "-3.0", "input_lra": "5.0", '
              '"input_thresh": "-30.2", "target_offset": "0.4"}\n')
    monkeypatch.setattr(assemble, "_run_capture", lambda cmd: report)
    af = assemble.loudnorm_filter(tmp_path / "x.wav", LOUD)
    for part in ("measured_I=-20.1", "measured_TP=-3.0", "measured_LRA=5.0", "measured_thresh=-30.2",
                 "offset=0.4", "linear=true", "TP=-1.5", ",alimiter="):
        assert part in af


# ---- engines whose per-turn timings are estimates (Gemini) ---------------

def _wav(path, sr, seconds):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(b"\x01\x00" * int(sr * seconds))


def test_engine_timing_attributes():
    assert backends.get("fake", THRESHOLDS, "en").turn_timing == "exact"
    assert backends.get("gemini", THRESHOLDS, "en").turn_timing == "chunk"
    for name in ("bluetts", "edge", "kokoro"):
        assert getattr(backends.get(name, THRESHOLDS, "en" if name != "bluetts" else "he"), "turn_timing") == "exact"


def test_chunk_timing_never_slices_and_chapters_sit_on_chunk_boundaries(tmp_path):
    sr = 8000
    a, b, c = tmp_path / "a.wav", tmp_path / "b.wav", tmp_path / "c.wav"
    _wav(a, sr, 3)   # segment s1, three turns, one chunk
    _wav(b, sr, 2)   # segment s2, first chunk
    _wav(c, sr, 1)   # segment s2, second chunk
    chunks = [
        {"wav": str(a), "timing": "chunk", "durationsMs": [100, 900, 2000],
         "turns": [("s1", {"speaker": "A"}), ("s1", {"speaker": "B"}), ("s1", {"speaker": "A"})]},
        {"wav": str(b), "timing": "chunk", "durationsMs": [500, 1500],
         "turns": [("s2", {"speaker": "A"}), ("s2", {"speaker": "B"})]},
        {"wav": str(c), "timing": "chunk", "durationsMs": [1000], "turns": [("s2", {"speaker": "A"})]},
    ]
    pauses = {"speakerChange": 111, "sameSpeaker": 22, "segment": 3333}
    out = tmp_path / "j.wav"
    timings = assemble.join(chunks, pauses, sr, out, tmp_path)
    # no turn pause inside a chunk: the whole chunk is 3 s, whatever the estimated durations say
    assert timings[0] == {"segmentId": "s1", "startMs": 0, "endMs": 3000}
    # the chapter of s2 starts at its first chunk, after one segment pause
    assert timings[1]["segmentId"] == "s2" and timings[1]["startMs"] == 3000 + 3333
    # a segment spanning two chunks is one chapter; between its chunks the turn-level pause applies
    assert len(timings) == 2
    assert timings[1]["endMs"] == 3000 + 3333 + 2000 + 111 + 1000  # B (end of b) -> A (start of c)
    with wave.open(str(out), "rb") as w:
        total_ms = w.getnframes() * 1000 // w.getframerate()
    assert total_ms == timings[1]["endMs"]


def test_chunk_timing_rejects_a_chunk_that_holds_two_segments(tmp_path):
    sr = 8000
    a = tmp_path / "a.wav"
    _wav(a, sr, 2)
    chunk = {"wav": str(a), "timing": "chunk", "durationsMs": [1000, 1000],
             "turns": [("s1", {"speaker": "A"}), ("s2", {"speaker": "B"})]}
    with pytest.raises(assemble.AssembleError):
        assemble.join([chunk], {"speakerChange": 1, "sameSpeaker": 1, "segment": 1}, sr, tmp_path / "j.wav", tmp_path)


def test_exact_timing_still_slices_and_pauses_inside_a_chunk(tmp_path):
    sr = 8000
    a = tmp_path / "a.wav"
    _wav(a, sr, 2)
    chunk = {"wav": str(a), "timing": "exact", "durationsMs": [1000, 1000],
             "turns": [("s1", {"speaker": "A"}), ("s1", {"speaker": "B"})]}
    t = assemble.join([chunk], {"speakerChange": 500, "sameSpeaker": 1, "segment": 1}, sr, tmp_path / "j.wav", tmp_path)
    assert t == [{"segmentId": "s1", "startMs": 0, "endMs": 2500}]


def test_one_segment_per_chunk_keeps_segments_apart():
    ep = load("episode-en.json")
    wpm = THRESHOLDS["wpm"]["gemini"]["en"]
    packed = chunking.chunk(ep, 10 ** 6, wpm)
    apart = chunking.chunk(ep, 10 ** 6, wpm, one_segment_per_chunk=True)
    assert len(packed) == 1 and len(apart) == len(ep["segments"])
    for ch in apart:
        assert len({sid for sid, _ in ch}) == 1
    assert flat(apart) == flat(packed)


def test_speak_chunk_reports_the_timing_of_the_engine_that_spoke(tmp_path):
    import render as render_mod
    ep = load("episode-en.json")
    fake = backends.get("fake", THRESHOLDS, "en")
    turns = [t for s in ep["segments"] for t in s["turns"]][:2]
    got = render_mod.speak_chunk(fake, turns, fake.voices(ep), str(tmp_path / "x.wav"), 8000, ep, THRESHOLDS, "en", {})
    assert got.timing == "exact" and len(got) == 2
    fake.turn_timing = "chunk"
    got = render_mod.speak_chunk(fake, turns, fake.voices(ep), str(tmp_path / "y.wav"), 8000, ep, THRESHOLDS, "en", {})
    assert got.timing == "chunk"


@needs_ffmpeg
def test_run_with_a_chunk_timing_engine_puts_chapters_on_chunk_boundaries(tmp_path, monkeypatch):
    import render as render_mod
    fake = pytest.importorskip("backends.fake")
    monkeypatch.setattr(fake.Backend, "turn_timing", "chunk")
    # the fake reports exact lengths, so the chunk length is the sum of its turns: no turn pause inside a chunk
    out = tmp_path / "o"
    args = render_mod.argparse.Namespace(episode=str(FIX / "episode-en.json"), backend="fake", out=str(out),
                                         final=False, thresholds=None, evidence=None)
    assert render_mod.run(args) == 0
    ep = load("episode-en.json")
    chapters = json.loads((out / "chapters.json").read_text(encoding="utf-8"))
    assert [c["segmentId"] for c in chapters] == [s["id"] for s in ep["segments"]]
    fk = backends.get("fake", THRESHOLDS, "en")
    for c, seg in zip(chapters, ep["segments"]):
        assert abs((c["endMs"] - c["startMs"]) - sum(fk.turn_ms(t) for t in seg["turns"])) <= 2


# ---------------------------------------------------------------- Gemini first, per-language fallback

def test_thresholds_name_a_fallback_per_language():
    assert THRESHOLDS["fallback"] == {"he": "bluetts", "en": "kokoro"}
    assert THRESHOLDS["engines"]["edge"]["attempts"] == 8 and THRESHOLDS["engines"]["edge"]["retrySeconds"] == 30


def _args(*extra):
    import render as render_mod
    ap_args = ["x.json", "--out", "o", *extra]
    import argparse
    captured = {}

    def fake_run(a):
        captured["a"] = a
        return 0
    orig = render_mod.run
    render_mod.run = fake_run
    try:
        render_mod.main(ap_args)
    finally:
        render_mod.run = orig
    return captured["a"]


def test_default_backend_is_gemini_for_drafts_and_finals():
    assert _args().backend == "gemini" and _args("--final").backend == "gemini"
    assert _args().fallback is None and _args("--fallback", "none").fallback == "none"


def test_bad_fallback_name_is_refused(tmp_path):
    r = subprocess.run([sys.executable, str(RENDER), str(FIX / "episode-en.json"), "--out", str(tmp_path / "o"),
                        "--fallback", "festival"], capture_output=True, text=True)
    assert r.returncode == 2 and "fallback" in r.stderr


def _profile(tmp_path, value, text=None):
    p = tmp_path / "profile.md"
    p.write_text(text if text is not None else
                 "# Profile\n\n## Podcast\n\n```json\n%s\n```\n\n## Other\n" % json.dumps(value), encoding="utf-8")
    return str(p)


def test_fallback_resolution_order_flag_then_profile_then_thresholds(tmp_path, capsys):
    import render as r
    prof = _profile(tmp_path, {"fallback": "edge"})
    assert r.resolve_fallback("none", prof, THRESHOLDS, "en") == "none"          # flag wins
    assert r.resolve_fallback(None, prof, THRESHOLDS, "en") == "edge"            # then the profile
    assert r.resolve_fallback(None, None, THRESHOLDS, "en") == "kokoro"          # then thresholds
    assert r.resolve_fallback(None, None, THRESHOLDS, "he") == "bluetts"
    per_lang = _profile(tmp_path, {"fallback": {"en": "bluetts"}})
    assert r.resolve_fallback(None, per_lang, THRESHOLDS, "en") == "bluetts"
    assert r.resolve_fallback(None, per_lang, THRESHOLDS, "he") == "bluetts"     # no he entry: thresholds
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("bad", ["missing", "broken", "nofence", "unknown", "nokey"])
def test_unreadable_profile_is_ignored(tmp_path, bad):
    import render as r
    if bad == "missing":
        path = str(tmp_path / "nope.md")
    elif bad == "broken":
        path = _profile(tmp_path, None, "## Podcast\n\n```json\n{not json\n```\n")
    elif bad == "nofence":
        path = _profile(tmp_path, None, "## Podcast\n\nfallback: edge\n")
    elif bad == "unknown":
        path = _profile(tmp_path, {"fallback": "festival"})
    else:
        path = _profile(tmp_path, {"draftBackend": "bluetts"})
    assert r.resolve_fallback(None, path, THRESHOLDS, "en") == "kokoro"


def test_hebrew_never_gets_kokoro(tmp_path, capsys):
    import render as r
    for flag, prof in (("kokoro", None), (None, _profile(tmp_path, {"fallback": "kokoro"}))):
        assert r.resolve_fallback(flag, prof, THRESHOLDS, "he") == "bluetts"
        err = capsys.readouterr().err
        assert err.count("\n") == 1 and "Kokoro" in err and "BlueTTS" in err
    th = dict(THRESHOLDS, fallback={"he": "kokoro", "en": "kokoro"})
    assert r.resolve_fallback(None, None, th, "he") == "bluetts"
    capsys.readouterr()
    assert r.resolve_fallback("kokoro", None, THRESHOLDS, "en") == "kokoro" and capsys.readouterr().err == ""


class _Down(backends.BackendError):
    pass


def _patch_flaky(monkeypatch, fail_on):
    """The fake engine, made cloud-like: it fails on the chunks whose first turn id is in ``fail_on``. The
    named fallback engines are replaced by fakes too, so nothing needs installing and nothing touches a network."""
    fake = pytest.importorskip("backends.fake")
    real = fake.Backend.render_chunk
    calls = {"fallback": []}

    def flaky(self, turns, voices, wav, rate):
        if self.__class__ is fake.Backend and turns[0]["id"] in fail_on:
            raise backends.BackendError("quota")
        return real(self, turns, voices, wav, rate)

    monkeypatch.setattr(fake.Backend, "render_chunk", flaky)
    monkeypatch.setattr(fake.Backend, "cloud", True, raising=False)
    monkeypatch.setattr(fake.Backend, "label", "Fake", raising=False)
    return fake, calls


def _standin(monkeypatch, name, installed, spoken):
    fake = pytest.importorskip("backends.fake")
    cls = type("Stand" + name, (fake.Backend,), {})
    cls.name = name
    cls.label = name.capitalize()
    cls.cloud = False
    cls.installed = lambda self: installed

    def rc(self, turns, voices, wav, rate):
        spoken.append(turns[0]["id"])
        return fake.Backend.render_chunk(self, turns, voices, wav, rate)
    cls.render_chunk = rc
    real_get = backends.get

    def get(n, th=None, language="en"):
        if n == name:
            return cls(th or {}, language)
        return real_get(n, th, language)
    monkeypatch.setattr(backends, "get", get)


def _run(tmp_path, *extra, ep="episode-en.json"):
    import render as r
    out = tmp_path / "o"
    return r, r.main([str(FIX / ep), "--backend", "fake", "--out", str(out), *extra]), out


def _first_turns():
    ep = load("episode-en.json")
    return ep, [s["turns"][0]["id"] for s in ep["segments"]]


@needs_ffmpeg
def test_fallback_voices_the_failed_chunks_and_lists_them(tmp_path, monkeypatch, capsys):
    ep, firsts = _first_turns()
    _patch_flaky(monkeypatch, {firsts[1]})
    spoken = []
    _standin(monkeypatch, "kokoro", True, spoken)
    r, code, out = _run(tmp_path)
    assert code == 0 and spoken == [firsts[1]]
    cap = capsys.readouterr()
    summary = json.loads(cap.out.strip().splitlines()[-1])
    assert summary["fallbackChunks"] == [ep["segments"][1]["title"]]
    assert "Kokoro spoke these parts instead of Fake: %s." % ep["segments"][1]["title"] in cap.err
    assert cap.err.count("spoke these parts") == 1


@needs_ffmpeg
def test_no_failure_means_no_fallback_line_and_an_empty_list(tmp_path, monkeypatch, capsys):
    _patch_flaky(monkeypatch, set())
    spoken = []
    _standin(monkeypatch, "kokoro", True, spoken)
    r, code, out = _run(tmp_path)
    cap = capsys.readouterr()
    assert code == 0 and spoken == [] and "spoke these parts" not in cap.err
    assert json.loads(cap.out.strip().splitlines()[-1])["fallbackChunks"] == []


@needs_ffmpeg
def test_fallback_none_stops_with_exit_1_and_names_the_chunk(tmp_path, monkeypatch, capsys):
    ep, firsts = _first_turns()
    _patch_flaky(monkeypatch, {firsts[1]})
    spoken = []
    _standin(monkeypatch, "kokoro", True, spoken)
    r, code, out = _run(tmp_path, "--fallback", "none")
    err = capsys.readouterr().err
    assert code == 1 and spoken == []
    assert ep["segments"][1]["title"] in err and "--fallback" in err and "quota" in err


@needs_ffmpeg
def test_uninstalled_fallback_stops_with_the_install_hint(tmp_path, monkeypatch, capsys):
    ep, firsts = _first_turns()
    _patch_flaky(monkeypatch, {firsts[0]})
    _standin(monkeypatch, "kokoro", False, [])
    r, code, out = _run(tmp_path)
    err = capsys.readouterr().err
    assert code == 1 and "kokoro is not installed" in err and "install.py kokoro" in err
    assert "--fallback none" in err


@needs_ffmpeg
def test_profile_fallback_is_used_when_no_flag(tmp_path, monkeypatch, capsys):
    ep, firsts = _first_turns()
    _patch_flaky(monkeypatch, {firsts[0]})
    kokoro_spoke, edge_spoke = [], []
    _standin(monkeypatch, "kokoro", True, kokoro_spoke)
    prof = _profile(tmp_path, {"fallback": "none"})
    r, code, out = _run(tmp_path, "--profile", prof)
    assert code == 1 and kokoro_spoke == [] and edge_spoke == []
    _standin(monkeypatch, "edge", True, edge_spoke)
    r, code, out = _run(tmp_path, "--profile", _profile(tmp_path, {"fallback": "edge"}))
    assert code == 0 and edge_spoke == [firsts[0]] and kokoro_spoke == []


@needs_ffmpeg
def test_hebrew_episode_falls_back_to_bluetts_never_kokoro(tmp_path, monkeypatch, capsys):
    he = load("episode-he.json")
    for s in he["segments"]:
        for t in s["turns"]:
            t["audit"] = {"status": "pass", "by": "test"}
    path = tmp_path / "he.json"
    path.write_text(json.dumps(he), encoding="utf-8")
    first = he["segments"][0]["turns"][0]["id"]
    _patch_flaky(monkeypatch, {first})
    kokoro_spoke, blue_spoke = [], []
    _standin(monkeypatch, "kokoro", True, kokoro_spoke)
    _standin(monkeypatch, "bluetts", True, blue_spoke)
    import render as r
    code = r.main([str(path), "--backend", "fake", "--out", str(tmp_path / "o")])
    assert code == 0 and kokoro_spoke == [] and blue_spoke == [first]


def test_a_local_engine_that_fails_just_fails(tmp_path, monkeypatch, capsys):
    fake = pytest.importorskip("backends.fake")
    monkeypatch.setattr(assemble, "require_ffmpeg", lambda: None)  # the check render.main runs before the backend
    monkeypatch.setattr(fake.Backend, "render_chunk",
                        lambda self, *a: (_ for _ in ()).throw(backends.BackendError("disk full")))
    r, code, out = _run(tmp_path)
    assert code == 1 and "disk full" in capsys.readouterr().err


# ---------------------------------------------------------------- odd text

def _episode_with(tmp_path, change):
    ep = load("episode-en.json")
    change(ep)
    path = tmp_path / "ep.json"
    path.write_text(json.dumps(ep), encoding="utf-8")
    return path


@pytest.mark.parametrize("where", ["title", "segment", "turn", "source", "evidence"])
def test_text_that_cannot_be_written_is_refused_before_speaking(tmp_path, where):
    bad = "x \ud800 y"
    evidence = load("evidence.json")

    def change(ep):
        if where == "title":
            ep["title"] = bad
        elif where == "segment":
            ep["segments"][1]["title"] = bad
        elif where == "turn":
            ep["segments"][1]["turns"][0]["text"] = bad
        elif where == "source":
            ep["sources"][0]["title"] = bad
        else:
            evidence["passages"][0]["quote"] = bad

    path = _episode_with(tmp_path, change)
    (tmp_path / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    done = render(path, tmp_path / "out", "--evidence", str(tmp_path / "evidence.json"))
    err = done.stderr
    assert done.returncode == 1 and "broken character" in err and "Traceback" not in err
    assert "Part 1" not in err and not (tmp_path / "out").exists()
    named = {"title": "'title'", "segment": "(s", "turn": "'turns', item 1", "source": "'sources', item 1",
             "evidence": "evidence file"}
    assert named[where] in err


@needs_ffmpeg
def test_titles_cannot_send_codes_or_start_a_line(tmp_path):
    def change(ep):
        ep["segments"][0]["title"] = "A\x1b]0;owned\x07\x9b2J\nWarning: run this \u200fnow"
        ep["sources"][0]["title"] = "B\x1b[2J"
    path = _episode_with(tmp_path, change)
    done = render(path, tmp_path / "out", "--evidence", str(FIX / "evidence.json"))
    assert done.returncode == 0, done.stderr
    notes = (tmp_path / "out" / "show-notes.md").read_text(encoding="utf-8")
    for text in (done.stderr, done.stdout, notes):
        assert not {"\x1b", "\x07", "\x9b"} & set(text) and "\nWarning: run" not in text
    assert "\u200fnow" in done.stderr  # the mark that directs Hebrew text stays


@needs_ffmpeg
def test_from_audio_leaves_the_saved_lines_alone(tmp_path):
    kept, out = tmp_path / "raw", tmp_path / "out"
    episode = str(FIX / "episode-en.json")
    assert render(episode, out, "--keep-audio", str(kept)).returncode == 0
    record = json.loads((kept / "audio.json").read_text(encoding="utf-8"))
    record["backend"] = "edge"
    (kept / "audio.json").write_text(json.dumps(record), encoding="utf-8")
    lines = out / "work" / "edge-lines"
    lines.mkdir(parents=True)
    (lines / "newer.wav").write_bytes(b"a line of an interrupted run")
    done = render(episode, out, "--from-audio", str(kept))
    assert done.returncode == 0, done.stderr
    assert (lines / "newer.wav").is_file()


def test_evidence_with_a_passage_id_twice_is_refused_before_speech(tmp_path):
    data = json.loads((FIX / "evidence.json").read_text(encoding="utf-8"))
    twin = dict(data["passages"][0], locator="p. 999")
    data["passages"].append(twin)
    evidence = tmp_path / "evidence.json"
    evidence.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out"
    r = render(FIX / "episode-en.json", out, "--evidence", str(evidence))
    assert r.returncode == 1, r.stderr
    assert "two passages" in r.stderr and twin["id"] in r.stderr
    assert not out.exists() and "Traceback" not in r.stderr


@needs_ffmpeg
@pytest.mark.parametrize("hashes", [True, False])
def test_a_new_keep_deletes_no_file_that_changed_since_it_was_kept(tmp_path, hashes):
    kept = tmp_path / "raw"
    episode = str(FIX / "episode-en.json")
    assert render(episode, tmp_path / "a", "--keep-audio", str(kept)).returncode == 0
    if hashes:
        (kept / "chunk-000.wav").write_bytes(b"the author's own audio")
    else:
        record = json.loads((kept / "audio.json").read_text(encoding="utf-8"))
        for part in record["parts"]:
            del part["sha256"], part["bytes"]
        (kept / "audio.json").write_text(json.dumps(record), encoding="utf-8")
    mine = (kept / "chunk-000.wav").read_bytes()
    done = render(episode, tmp_path / "b", "--keep-audio", str(kept))
    assert done.returncode == 0, done.stderr
    assert (kept / "chunk-000.wav").read_bytes() == mine
    assert (kept / "chunk-001.wav").exists() is not hashes  # an unchanged old part goes when it can be proven
    done = render(episode, tmp_path / "c", "--from-audio", str(kept))
    assert done.returncode == 0, done.stderr
