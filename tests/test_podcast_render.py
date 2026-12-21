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
    bad.write_text(json.dumps({"podcast": {"wpm": {"fake": {}}}}), encoding="utf-8")
    r = render(FIX / "episode-en.json", tmp_path / "o", "--thresholds", str(bad))
    assert r.returncode == 1 and "speaking-speed" in r.stderr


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
    assert "<!-- locate -->" in notes
    chapters = json.loads((out / "chapters.json").read_text(encoding="utf-8"))
    assert chapters and chapters[0]["startMs"] == 0
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_chapters", str(out / "episode.mp3")],
                           capture_output=True, text=True)
    assert "CHAPTER" in probe.stdout
