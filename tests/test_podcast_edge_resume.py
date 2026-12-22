"""Edge resume: finished lines are kept in work/edge-lines and not spoken again, and retry waits grow.
No engine is installed and no network is used."""
import copy
import json
import os
import random
import shutil
import sys
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
FIX = ROOT / "tests" / "fixtures" / "podcast"
FULL = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))
THRESHOLDS = FULL["podcast"]

sys.path.insert(0, str(PODCAST))
sys.path.insert(0, str(PODCAST / "workers"))
import backends  # noqa: E402
import edge_worker  # noqa: E402
import render  # noqa: E402
import wcommon  # noqa: E402

RATE = 24000
LINES = ["line one", "line two", "line three", "line four", "line five", "line six"]

e2e = pytest.mark.skipif(os.name == "nt" or shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                         reason="needs a POSIX system and ffmpeg")


@pytest.fixture(autouse=True)
def engine_home(tmp_path, monkeypatch):
    monkeypatch.setenv("AW_PODCAST_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.fixture(autouse=True)
def fake_ffmpeg_step(monkeypatch):
    """In the in-process tests the fake voice already writes a WAV, so converting it is a copy."""
    monkeypatch.setattr(edge_worker, "mp3_to_wav", lambda mp3, wav, rate: shutil.copyfile(mp3, wav))


def voice_file(path, rate=RATE, frames=2400):
    wcommon.write_wav(str(path), b"\x01\x00" * frames, rate)


def speaker(calls, fail_on=None, rate=RATE):
    def speak(text, voice, path):
        calls.append(text)
        if text == fail_on:
            raise OSError("closed")
        voice_file(path, rate)
    return speak


def job(tmp_path, texts=LINES, voice="v", rate=RATE):
    return {"turns": [{"speaker": "A", "text": t} for t in texts], "voices": {"A": voice}, "attempts": 1,
            "retry_seconds": 0, "sample_rate": rate, "out": str(tmp_path / "o.wav"),
            "cache_dir": str(tmp_path / "work" / "edge-lines")}


def run(tmp_path, calls, **kw):
    j = job(tmp_path, **kw)
    return edge_worker.synthesize(j, speak=speaker(calls, rate=j["sample_rate"]), sleep=lambda s: None)


def cached(tmp_path):
    folder = tmp_path / "work" / "edge-lines"
    return sorted(folder.glob("*.wav")) if folder.is_dir() else []


def test_a_rerun_after_a_failed_line_asks_only_for_the_rest(tmp_path):
    calls = []
    with pytest.raises(OSError):
        edge_worker.synthesize(job(tmp_path), speak=speaker(calls, fail_on="line five"), sleep=lambda s: None)
    assert calls == LINES[:5] and len(cached(tmp_path)) == 4
    calls.clear()
    assert run(tmp_path, calls) == [100] * 6
    assert calls == LINES[4:]
    with wave.open(str(tmp_path / "o.wav"), "rb") as w:
        assert w.getnframes() == 6 * 2400


@pytest.mark.parametrize("change", [{"texts": ["line one", "line 2"]}, {"voice": "other"}, {"rate": 16000}])
def test_a_changed_text_voice_or_rate_is_asked_again(tmp_path, change):
    calls = []
    run(tmp_path, calls, texts=LINES[:2])
    calls.clear()
    run(tmp_path, calls, **{"texts": LINES[:2], **change})
    assert calls == (["line 2"] if "texts" in change else LINES[:2])


def test_identical_lines_are_spoken_once(tmp_path):
    calls = []
    assert run(tmp_path, calls, texts=["yes", "yes"]) == [100, 100]
    assert calls == ["yes"] and len(cached(tmp_path)) == 1


def _truncate(path):
    path.write_bytes(path.read_bytes()[:-100])  # a good header, part of the audio gone


@pytest.mark.parametrize("damage", [
    lambda p: p.write_bytes(b"not audio"),
    lambda p: p.write_bytes(b""),
    lambda p: voice_file(p, frames=0),
    lambda p: voice_file(p, rate=16000),
    _truncate,
], ids=["garbage", "empty", "no-audio", "wrong-rate", "truncated"])
def test_a_bad_cached_file_is_spoken_again(tmp_path, damage):
    calls = []
    run(tmp_path, calls, texts=LINES[:1])
    damage(cached(tmp_path)[0])
    calls.clear()
    assert run(tmp_path, calls, texts=LINES[:1]) == [100]
    assert calls == LINES[:1]
    calls.clear()
    run(tmp_path, calls, texts=LINES[:1])
    assert calls == []  # it was saved again, whole


def test_a_kill_between_write_and_rename_leaves_nothing_that_is_reused(tmp_path, monkeypatch):
    def killed(src, dst):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(wcommon.os, "replace", killed)
        with pytest.raises(KeyboardInterrupt):
            run(tmp_path, [], texts=LINES[:1])
    assert cached(tmp_path) == [] and list((tmp_path / "work" / "edge-lines").iterdir())
    calls = []
    run(tmp_path, calls, texts=LINES[:1])
    assert calls == LINES[:1]


def test_a_line_that_cannot_be_saved_does_not_fail_the_render(tmp_path):
    (tmp_path / "work").write_text("a file where the folder would go", encoding="utf-8")
    assert run(tmp_path, [], texts=LINES[:1]) == [100]


def test_no_folder_is_made_when_nothing_is_spoken_or_none_is_named(tmp_path):
    with pytest.raises(OSError):
        edge_worker.synthesize(job(tmp_path), speak=speaker([], fail_on="line one"), sleep=lambda s: None)
    assert not (tmp_path / "work").exists()
    j = job(tmp_path, texts=LINES[:1])
    del j["cache_dir"]
    calls = []
    edge_worker.synthesize(j, speak=speaker(calls), sleep=lambda s: None)
    assert calls == LINES[:1] and not (tmp_path / "work").exists()


# ---------------------------------------------------------------- waits

def test_waits_double_up_to_the_cap():
    assert wcommon.retry_waits(8, 30, 60) == [30, 60, 60, 60, 60, 60, 60]
    assert wcommon.retry_waits(4, 1, 100) == [1, 2, 4]
    assert wcommon.retry_waits(3, 5, None) == [5, 5]


def fail():
    raise OSError("closed")


@pytest.mark.parametrize("draw,factor", [(0.0, 1.0), (0.5, 0.875), (1.0, 0.75)])
def test_jitter_shortens_each_wait_by_at_most_its_share(draw, factor):
    slept = []
    with pytest.raises(OSError):
        wcommon.with_retries(fail, 4, 30, slept.append, max_s=100, jitter=0.25, rand=lambda: draw)
    assert slept == [30 * factor, 60 * factor, 100 * factor]


def test_the_worker_takes_the_schedule_from_the_job(tmp_path):
    slept = []
    j = job(tmp_path, texts=LINES[:1])
    j.update(attempts=4, retry_seconds=10, retry_max_seconds=25, retry_jitter=0.5)
    with pytest.raises(OSError):
        edge_worker.synthesize(j, speak=speaker([], fail_on="line one"), sleep=slept.append,
                               rand=random.Random(1).random)
    assert len(slept) == 3
    for got, full in zip(slept, [10, 20, 25]):
        assert full * 0.5 <= got <= full


def test_patience_is_at_least_what_it_was_and_the_total_limit_covers_the_longest_schedule():
    cfg = THRESHOLDS["engines"]["edge"]
    waits = wcommon.retry_waits(cfg["attempts"], cfg["retrySeconds"], cfg["retryMaxSeconds"])
    assert 0 <= cfg["retryJitterShare"] < 1
    assert cfg["attempts"] >= 8 and sum(waits) * (1 - cfg["retryJitterShare"]) >= 7 * 30
    edge = backends.get("edge", THRESHOLDS, "en")
    turns = [{"text": "word " * 60}] * 50
    worst = 50 * (sum(waits) + cfg["attempts"] * THRESHOLDS["timeouts"]["edgeAttemptSeconds"])
    assert edge.limits(turns)["total_s"] >= worst


# ---------------------------------------------------------------- the backend and render.py

def test_a_fallback_edge_uses_the_same_folder(tmp_path, monkeypatch, capsys):
    jobs = []
    monkeypatch.setattr(backends.edge.Backend, "installed", lambda self: True)
    monkeypatch.setattr(backends.edge.Backend, "_invoke", lambda self, j: jobs.append(j) or {"durationsMs": [1]})

    def broken(job_):
        return {"error": "quota"}

    main = backends.get("gemini", THRESHOLDS, "en")
    monkeypatch.setattr(main, "_invoke", broken)
    main.cache_dir = tmp_path / "work" / "edge-lines"
    episode = {"hosts": {"A": {"name": "M", "gender": "female"}}}
    render.speak_chunk(main, [{"speaker": "A", "text": "hi"}], main.voices(episode), str(tmp_path / "o.wav"),
                       RATE, episode, THRESHOLDS, "en", {}, fallback="edge")
    assert jobs[0]["cache_dir"] == str(tmp_path / "work" / "edge-lines")


FAKE_EDGE_TTS = '''
import os
import wave


class Communicate:
    def __init__(self, text, voice):
        self.text = text

    async def save(self, path):
        log = os.environ["FAKE_EDGE_LOG"]
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(self.text + "\\n")
        with open(log, encoding="utf-8") as fh:
            asked = len(fh.readlines())
        if asked == int(os.environ.get("FAKE_EDGE_FAIL_AT") or 0):
            raise OSError("closed")
        with wave.open(path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(b"\\x00\\x10\\x00\\xf0" * 12000)
'''


class Edge:
    """An installed edge engine: its venv python runs the real worker, with a fake edge_tts to import."""

    def __init__(self, tmp_path, home, monkeypatch, capsys):
        python = home / "edge" / "venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text("#!%s\nimport os, sys\nos.execv(sys.executable, [sys.executable] + sys.argv[1:])\n"
                          % sys.executable, encoding="utf-8")
        python.chmod(0o755)
        (home / "edge" / "installed.json").write_text("{}", encoding="utf-8")
        fake = tmp_path / "fake-modules"
        fake.mkdir()
        (fake / "edge_tts.py").write_text(FAKE_EDGE_TTS, encoding="utf-8")
        self.log = tmp_path / "asked.log"
        monkeypatch.setenv("PYTHONPATH", str(fake))
        monkeypatch.setenv("FAKE_EDGE_LOG", str(self.log))
        th = copy.deepcopy(FULL)
        th["podcast"]["engines"]["edge"]["attempts"] = 1
        self.thresholds = tmp_path / "thresholds.json"
        self.thresholds.write_text(json.dumps(th), encoding="utf-8")
        self.out = tmp_path / "out"
        self.lines = self.out / "work" / "edge-lines"
        self.monkeypatch, self.capsys = monkeypatch, capsys
        episode = json.loads((FIX / "episode-en.json").read_text(encoding="utf-8"))
        self.texts = [t["text"] for s in episode["segments"] for t in s["turns"]]

    def render(self, backend="edge", fail_at=0, fallback="none"):
        self.log.write_text("", encoding="utf-8")
        self.monkeypatch.setenv("FAKE_EDGE_FAIL_AT", str(fail_at))
        code = render.main([str(FIX / "episode-en.json"), "--backend", backend, "--fallback", fallback,
                            "--out", str(self.out), "--thresholds", str(self.thresholds)])
        return code, self.log.read_text(encoding="utf-8").splitlines(), self.capsys.readouterr().err

    def evidence(self):
        path = self.out / "work" / ".academic-helper" / "evidence.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", encoding="utf-8")
        return path


@pytest.fixture
def edge(tmp_path, engine_home, monkeypatch, capsys):
    return Edge(tmp_path, engine_home, monkeypatch, capsys)


@e2e
def test_a_second_render_continues_and_then_removes_only_the_saved_lines(edge):
    evidence = edge.evidence()
    code, asked, _ = edge.render(fail_at=5)
    assert code == 1 and asked == edge.texts[:5]
    assert len(list(edge.lines.glob("*.wav"))) == 4
    code, asked, err = edge.render()
    assert code == 0, err
    assert asked == edge.texts[4:]
    assert "Continuing: 4 of %d lines were already spoken." % len(edge.texts) in err
    assert err.count("Continuing:") == 1
    assert not edge.lines.exists() and evidence.is_file() and (edge.out / "episode.mp3").is_file()


@e2e
def test_when_every_line_is_saved_edge_is_not_imported(edge, tmp_path, monkeypatch):
    def full_disk(*a, **k):
        raise render.assemble.AssembleError("disk")

    with monkeypatch.context() as m:
        m.setattr(render.assemble, "assemble", full_disk)
        code, asked, _ = edge.render()
    assert code == 1 and asked == edge.texts  # spoken, then assembling failed: the lines stay
    (tmp_path / "fake-modules" / "edge_tts.py").write_text("raise ImportError('imported')\n", encoding="utf-8")
    shutil.rmtree(str(tmp_path / "fake-modules" / "__pycache__"), ignore_errors=True)
    code, asked, err = edge.render()
    assert code == 0, err
    assert asked == [] and "sends the episode text" not in err
    assert not (edge.out / "work").exists()  # nothing else was in it


@e2e
def test_a_render_without_edge_keeps_the_saved_lines(edge):
    edge.render(fail_at=3)
    code, _, err = edge.render(backend="fake")
    assert code == 0, err
    assert len(list(edge.lines.glob("*.wav"))) == 2


@e2e
def test_edge_as_the_fallback_continues_and_then_removes_the_saved_lines(edge, monkeypatch):
    from backends import fake

    def broken(self, turns, voices, wav, rate):
        raise backends.BackendError("quota")

    monkeypatch.setattr(fake.Backend, "cloud", True, raising=False)
    monkeypatch.setattr(fake.Backend, "label", "Gemini", raising=False)
    monkeypatch.setattr(fake.Backend, "render_chunk", broken)
    evidence = edge.evidence()
    code, asked, _ = edge.render(backend="fake", fallback="edge", fail_at=3)
    assert code == 1 and asked == edge.texts[:3] and len(list(edge.lines.glob("*.wav"))) == 2
    code, asked, err = edge.render(backend="fake", fallback="edge")
    assert code == 0, err
    assert asked == edge.texts[2:]
    assert "Continuing: 2 of " in err and "lines in this part were already spoken." in err
    assert not edge.lines.exists() and evidence.is_file()
