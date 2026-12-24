"""True peak of the finished MP3, the encode budget, and remastering from kept audio."""
import copy
import errno
import json
import ntpath
import os
import random
import shlex
import shutil
import struct
import subprocess
import sys
import types
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
FIX = ROOT / "tests" / "fixtures" / "podcast"
THRESHOLDS = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))["podcast"]
LOUD = THRESHOLDS["loudness"]

sys.path.insert(0, str(PODCAST))
import assemble  # noqa: E402
import backends  # noqa: E402
import render  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg/ffprobe not installed")
SR = THRESHOLDS["sampleRate"]
TURN = {"id": "t1", "speaker": "a", "text": "x"}
EPISODE = {"title": "t", "segments": [{"id": "s1", "title": "S", "turns": [TURN]}]}


def measure(mp3):
    """Measured here, not by the code under test."""
    done = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(mp3), "-af",
                           "loudnorm=print_format=json", "-f", "null", "-"], capture_output=True, text=True)
    data = json.loads(done.stderr[done.stderr.rindex("{"):done.stderr.rindex("}") + 1])
    return float(data["input_i"]), float(data["input_tp"])


def bursts(path, seconds=12):
    """A quiet hum with a short full-scale random-sign burst every second: the MP3 encoder overshoots on it."""
    import math
    rnd = random.Random(1)
    low, samples = 0.0, []
    for i in range(SR * seconds):
        low += 0.3 * (rnd.uniform(-1, 1) - low)
        if i % SR < SR // 20:
            v = rnd.choice((-1, 1)) * 0.95
        else:
            v = 0.08 * (math.sin(2 * math.pi * 180 * i / SR) * 0.6 + low)
        samples.append(int(32767 * v))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(struct.pack("<%dh" % len(samples), *samples))


def thresholds(**loud):
    th = copy.deepcopy(THRESHOLDS)
    th["mp3Bitrate"] = "40k"  # a low rate, where the encoder's overshoot is large enough to test
    th["loudness"].update(loud)
    return th


def build(tmp_path, th):
    wav = tmp_path / "in.wav"
    bursts(wav)
    chunks = [{"wav": str(wav), "turns": [("s1", TURN)], "durationsMs": [12000], "timing": "exact"}]
    out = tmp_path / "o" / "episode.mp3"
    return assemble.assemble(chunks, EPISODE, th, out), out


@needs_ffmpeg
def test_one_encode_overshoots_and_the_published_file_does_not(tmp_path):
    def at_48k(**loud):  # with the lift and 1.5 dB of headroom this signal still overshoots at 48k, not at 40k
        th = thresholds(**loud)
        th["mp3Bitrate"] = "48k"
        return th
    (tmp_path / "one").mkdir()
    # the hard limit is lifted here, to get the overshooting file and measure it
    result, once = build(tmp_path / "one", at_48k(maxEncodes=1, maxPeakDbtp=9.0))
    assert measure(once)[1] > LOUD["maxPeakDbtp"], "the signal no longer overshoots, so this test proves nothing"
    assert result["encodes"] == 1 and any("dBTP" in w for w in result["warnings"])
    (tmp_path / "full").mkdir()
    result, out = build(tmp_path / "full", at_48k())
    lufs, peak = measure(out)
    assert peak <= LOUD["TP"]
    assert 2 <= result["encodes"] <= LOUD["maxEncodes"]
    assert result["peakDbtp"] == pytest.approx(peak, abs=0.05) and result["lufs"] == pytest.approx(lufs, abs=0.05)


def fake_measure(monkeypatch, values):
    seen = []

    def measured(mp3, seconds=None):
        seen.append(Path(mp3).read_bytes())
        return values[len(seen) - 1]
    monkeypatch.setattr(assemble, "measure", measured)
    return seen


@needs_ffmpeg
def test_when_no_attempt_passes_the_lowest_peak_is_saved_and_the_cap_holds(tmp_path, monkeypatch):
    seen = fake_measure(monkeypatch, [(-16.0, -0.2), (-16.0, -1.0), (-16.0, -0.6), (-16.0, -9.0)])
    result, out = build(tmp_path, thresholds())
    assert len(seen) == LOUD["maxEncodes"] == 3 == result["encodes"]
    assert out.read_bytes() == seen[1]
    assert result["peakDbtp"] == -1.0
    assert len(result["warnings"]) == 1 and "-1.0" in result["warnings"][0] and "-1.5" in result["warnings"][0]


@needs_ffmpeg
def test_the_first_passing_attempt_wins(tmp_path, monkeypatch):
    seen = fake_measure(monkeypatch, [(-16.2, -1.6), (-16.0, -3.0)])
    result, out = build(tmp_path, thresholds())
    assert result["encodes"] == 1 and out.read_bytes() == seen[0] and result["warnings"] == []


@needs_ffmpeg
def test_a_quiet_passing_encode_is_retried_with_gain_and_else_warned(tmp_path, monkeypatch):
    filters = []
    real = assemble._run_capture

    def spy(cmd, seconds=None):
        if "-b:a" in cmd:
            filters.append(cmd[cmd.index("-af") + 1])
        return real(cmd, seconds)
    monkeypatch.setattr(assemble, "_run_capture", spy)
    seen = fake_measure(monkeypatch, [(-18.0, -2.0), (-17.5, -2.0), (-17.8, -2.0)])
    result, out = build(tmp_path, thresholds())
    assert "volume=1.00dB" in filters[0] and "volume=3.00dB" in filters[1]  # the fixed lift, then 2.0 more
    assert filters[0].split("limit=")[1][:8] == filters[1].split("limit=")[1][:8]  # the peak passed: gain only
    assert out.read_bytes() == seen[1] and result["lufs"] == -17.5
    assert len(result["warnings"]) == 1 and "LUFS" in result["warnings"][0]


@needs_ffmpeg
@pytest.mark.parametrize("why", ["unreadable", "too_high"])
def test_a_peak_that_is_unreadable_or_too_high_replaces_nothing(tmp_path, capsys, monkeypatch, why):
    """An episode whose peak cannot be read, like one over the limit, replaces nothing. The spoken parts stay, and
    the command named in the message makes the episode from them."""
    out = tmp_path / "a"
    assert run(capsys, FIX / "episode-en.json", out)[0] == 0
    before = snapshot(out)
    fake_measure(monkeypatch, [None] if why == "unreadable" else [(-16.0, -0.2)] * 3)
    code, stdout, err = run(capsys, FIX / "episode-en.json", out)
    assert code == 1 and '"mp3"' not in stdout, err
    assert snapshot(out) == before
    monkeypatch.undo()

    def no_engine(*args, **kwargs):
        raise AssertionError("an engine was used")
    monkeypatch.setattr(backends, "get", no_engine)
    command = shlex.split(err.strip().splitlines()[-1])
    assert render.main(command[2:]) == 0, capsys.readouterr().err
    assert (out / "episode.mp3").is_file()


@needs_ffmpeg
@pytest.mark.parametrize("broken", ["encode", "measurement_unreadable", "measurement_fails"])
def test_a_failed_retry_keeps_the_attempt_already_made(tmp_path, monkeypatch, broken):
    real, encodes, seen = assemble._run_capture, [], []

    def run_capture(cmd, seconds=None):
        if "-b:a" in cmd:
            encodes.append(cmd)
            if broken == "encode" and len(encodes) == 2:
                raise assemble.AssembleTimeout("stuck")
        return real(cmd, seconds)

    def measured(mp3, seconds=None):
        seen.append(Path(mp3).read_bytes())
        if len(seen) == 1:
            return (-16.0, -1.2)
        if broken == "measurement_fails":
            raise assemble.AssembleError("ffmpeg failed")
        return None
    monkeypatch.setattr(assemble, "_run_capture", run_capture)
    monkeypatch.setattr(assemble, "measure", measured)
    result, out = build(tmp_path, thresholds())
    assert out.read_bytes() == seen[0] and result["peakDbtp"] == -1.2 and result["warnings"]


# ---- what each attempt is set to (scripted: no ffmpeg, no audio) ----------

def scripted(monkeypatch, tmp_path, values, first=None, **loud):
    """encode() with every program faked. Returns (result, [(headroom, gain)] per encode, filters)."""
    settings, filters = [], []
    real = assemble._filter

    def spy(m, limits, sr, headroom, gain=0.0):
        settings.append((round(headroom, 2), round(gain, 2)))
        return real(m, limits, sr, headroom, gain)

    def run_capture(cmd, seconds=None):
        filters.append(cmd[cmd.index("-af") + 1])
        Path(cmd[-1]).write_bytes(b"attempt %d" % len(filters))
        return ""
    monkeypatch.setattr(assemble, "_filter", spy)
    monkeypatch.setattr(assemble, "_run_capture", run_capture)
    monkeypatch.setattr(assemble, "_first_pass", lambda *args, **kwargs: first)
    seen = fake_measure(monkeypatch, values)
    result = assemble.encode(tmp_path / "joined.wav", tmp_path / "meta.txt", thresholds(**loud), tmp_path, 1.0)
    assert len(seen) == len(settings) == result["encodes"]
    return result, settings, filters


START = (LOUD["encoderHeadroomDb"], LOUD["liftDb"])
NUDGED = round(START[0] + LOUD["encoderNudgeDb"], 2)
MISS = (-16.0, -1.0)
PASS = (-16.0, -2.0)


def test_scripted_pass_on_the_first_try(monkeypatch, tmp_path):
    result, settings, filters = scripted(monkeypatch, tmp_path, [PASS])
    assert settings == [START] and result["warnings"] == []
    assert "volume=%.2fdB,alimiter=" % LOUD["liftDb"] in filters[0]


def test_scripted_one_peak_miss_then_pass(monkeypatch, tmp_path):
    result, settings, _ = scripted(monkeypatch, tmp_path, [MISS, PASS])
    assert settings == [START, (NUDGED, START[1])] and result["peakDbtp"] == -2.0 and result["warnings"] == []


def test_scripted_two_peak_misses_then_the_safe_step(monkeypatch, tmp_path):
    result, settings, _ = scripted(monkeypatch, tmp_path, [MISS, MISS, (-17.4, -2.6)])
    assert settings == [START, (NUDGED, START[1]), (LOUD["safeHeadroomDb"], START[1])]
    assert result["peakDbtp"] == -2.6 and len(result["warnings"]) == 1 and "quieter" in result["warnings"][0]


def test_scripted_the_safe_step_leaves_the_gain_alone(monkeypatch, tmp_path):
    _, settings, _ = scripted(monkeypatch, tmp_path, [(-18.0, -1.0), (-17.5, -1.0), (-18.6, -2.6)])
    assert settings == [START, (NUDGED, START[1] + 2.0), (LOUD["safeHeadroomDb"], START[1] + 2.0)]


@pytest.mark.parametrize("lufs,gain", [(-17.5, 2.5), (-14.2, -0.8)], ids=["quiet", "loud"])
def test_scripted_loudness_out_of_tolerance_with_a_good_peak(monkeypatch, tmp_path, lufs, gain):
    result, settings, filters = scripted(monkeypatch, tmp_path, [(lufs, -2.0), PASS])
    assert settings == [START, (START[0], gain)] and result["warnings"] == []
    assert "volume=%.2fdB" % gain in filters[1]


def test_scripted_no_safe_step_once_a_peak_was_met(monkeypatch, tmp_path):
    result, settings, _ = scripted(monkeypatch, tmp_path, [(-17.5, -2.0), MISS, PASS])
    assert settings == [START, (START[0], 2.5), (NUDGED, 2.5)] and result["encodes"] == 3


def test_scripted_never_more_than_max_encodes(monkeypatch, tmp_path):
    for most in (1, 2, LOUD["maxEncodes"], 5):
        (tmp_path / str(most)).mkdir()
        result, settings, _ = scripted(monkeypatch, tmp_path / str(most), [MISS] * 9, maxEncodes=most)
        assert result["encodes"] == most and settings[0] == START
        if most > 1:
            assert settings[-1][0] == LOUD["safeHeadroomDb"]
            assert all(h < LOUD["safeHeadroomDb"] for h, _ in settings[:-1])
        monkeypatch.undo()


def test_scripted_an_unreadable_first_pass_still_lifts_and_limits(monkeypatch, tmp_path):
    _, _, filters = scripted(monkeypatch, tmp_path, [PASS], first=None)
    assert "measured_I" not in filters[0]
    assert ":LRA=%s,volume=%.2fdB,alimiter=" % (LOUD["LRA"], LOUD["liftDb"]) in filters[0]
    monkeypatch.setattr(assemble, "_run_capture", lambda cmd: "no json here")
    assert ",volume=%.2fdB,alimiter=" % LOUD["liftDb"] in assemble.loudnorm_filter(tmp_path / "x.wav", LOUD)


# ---- keep the raw audio, remaster without speaking -----------------------

@pytest.fixture(autouse=True)
def short_speech(monkeypatch):
    """The fake engine talks ten times faster: these renders are about files, so a few seconds of audio is enough."""
    from backends import fake
    real = fake.Backend.turn_ms
    monkeypatch.setattr(fake.Backend, "turn_ms", lambda self, turn: real(self, turn) // 10)


def run(capsys, episode, out, *extra):
    code = render.main([str(episode), "--backend", "fake", "--out", str(out), *extra])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


@needs_ffmpeg
def test_keep_audio_then_from_audio_needs_no_engine(tmp_path, capsys, monkeypatch):
    kept = tmp_path / "raw"
    episode = FIX / "episode-en.json"
    code, out1, err = run(capsys, episode, tmp_path / "a", "--keep-audio", str(kept))
    assert code == 0, err
    assert (kept / "audio.json").is_file() and list(kept.glob("chunk-*.wav"))

    def no_engine(*args, **kwargs):
        raise AssertionError("an engine was used")
    monkeypatch.setattr(backends, "get", no_engine)
    code = render.main([str(episode), "--out", str(tmp_path / "b"), "--from-audio", str(kept)])  # default gemini
    cap = capsys.readouterr()
    assert code == 0, cap.err
    first, second = (json.loads(o.strip().splitlines()[-1]) for o in (out1, cap.out))
    assert second["backend"] == "fake" and second["seconds"] == first["seconds"]
    assert (tmp_path / "b" / "episode.mp3").is_file() and (tmp_path / "b" / "show-notes.md").is_file()
    assert "Google" not in cap.err


@needs_ffmpeg
@pytest.mark.parametrize("change", ["text", "speaker", "language", "unaudited"])
def test_from_audio_refuses_a_changed_script(tmp_path, capsys, change):
    kept = tmp_path / "raw"
    assert run(capsys, FIX / "episode-en.json", tmp_path / "a", "--keep-audio", str(kept))[0] == 0
    ep = json.loads((FIX / "episode-en.json").read_text(encoding="utf-8"))
    turn = ep["segments"][0]["turns"][0]
    if change == "text":
        turn["text"] += " More."
    elif change == "speaker":
        turn["speaker"] = next(h for h in ep["hosts"] if h != turn["speaker"])
    elif change == "language":
        ep["language"] = "he"
    else:
        turn["audit"] = {"status": "pending"}
    path = tmp_path / "ep.json"
    path.write_text(json.dumps(ep), encoding="utf-8")
    code, _, err = run(capsys, path, tmp_path / "b", "--from-audio", str(kept))
    assert code == (2 if change == "unaudited" else 1), err
    assert not (tmp_path / "b").exists()
    if change != "unaudited":
        assert "different script" in err


@needs_ffmpeg
def test_from_audio_refuses_a_folder_without_a_complete_record(tmp_path, capsys):
    (tmp_path / "raw").mkdir()
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "b", "--from-audio", str(tmp_path / "raw"))
    assert code == 1 and "kept audio" in err and not (tmp_path / "b").exists()


@needs_ffmpeg
def test_fallback_parts_are_reported_by_title_and_id(tmp_path, capsys, monkeypatch):
    real = render.speak_chunk

    def spoke(backend, turns, *args, **kwargs):
        out = real(backend, turns, *args, **kwargs)
        out.fallback = "Kokoro"
        return out
    monkeypatch.setattr(render, "speak_chunk", spoke)
    kept = tmp_path / "raw"
    episode = json.loads((FIX / "episode-en.json").read_text(encoding="utf-8"))
    titles = [s["title"] for s in episode["segments"]]
    for extra, out in ((("--keep-audio", str(kept)), "a"), (("--from-audio", str(kept)), "b")):
        code, stdout, err = run(capsys, FIX / "episode-en.json", tmp_path / out, *extra)
        assert code == 0, err
        summary = json.loads(stdout.strip().splitlines()[-1])
        assert summary["fallbackChunks"] == titles
        assert summary["fallbackSegments"] == [s["id"] for s in episode["segments"]]
        assert "%s. Segment ids: s1, s2." % ", ".join(titles) in err
        assert set(("mp3", "seconds", "chunks", "backend", "peakDbtp", "lufs", "encodes")) <= set(summary)


# ---- a retry for the peak also corrects the loudness --------------------

@needs_ffmpeg
def test_a_retry_for_the_peak_also_corrects_a_loudness_within_tolerance(tmp_path, monkeypatch):
    filters = []
    real = assemble._run_capture

    def spy(cmd, seconds=None):
        if "-b:a" in cmd:
            filters.append(cmd[cmd.index("-af") + 1])
        return real(cmd, seconds)
    monkeypatch.setattr(assemble, "_run_capture", spy)
    fake_measure(monkeypatch, [(-16.9, -0.5), (-16.0, -2.0)])
    result, _ = build(tmp_path, thresholds())
    # despite the test's name: loudness within tolerance is left alone now, so the retry only nudges the limiter
    assert "volume=1.00dB" in filters[1] and result["encodes"] == 2 and result["lufs"] == -16.0


# ---- kept audio is never lost, mixed or trusted blindly -----------------

def keep(capsys, tmp_path, *extra, out="a"):
    return run(capsys, FIX / "episode-en.json", tmp_path / out, "--keep-audio", str(tmp_path / "raw"), *extra)


def reuse(capsys, tmp_path, out="b"):
    return run(capsys, FIX / "episode-en.json", tmp_path / out, "--from-audio", str(tmp_path / "raw"))


def snapshot(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}


def failing_part(monkeypatch, at):
    from backends import fake
    real, count = fake.Backend.render_chunk, [0]

    def speak(self, *args):
        count[0] += 1
        if count[0] == at:
            raise backends.BackendError("quota")
        return real(self, *args)
    monkeypatch.setattr(fake.Backend, "render_chunk", speak)


@needs_ffmpeg
@pytest.mark.parametrize("at", [1, 2])
def test_a_failed_second_keep_leaves_the_earlier_set_usable(tmp_path, capsys, monkeypatch, at):
    assert keep(capsys, tmp_path)[0] == 0
    before = snapshot(tmp_path / "raw")
    failing_part(monkeypatch, at)
    code, _, err = keep(capsys, tmp_path)
    assert code == 1 and snapshot(tmp_path / "raw") == before
    spoken = list((tmp_path / "raw").glob("unfinished-*/*.wav"))
    assert len(spoken) == at - 1 and ("unfinished-" in err) == (at == 2)
    monkeypatch.undo()
    assert reuse(capsys, tmp_path)[0] == 0


@needs_ffmpeg
def test_a_second_keep_replaces_the_set_and_leaves_no_old_parts(tmp_path, capsys):
    for turn in range(3):
        code, out, err = keep(capsys, tmp_path, out="a%d" % turn)
        assert code == 0, err
        record = json.loads((tmp_path / "raw" / "audio.json").read_text(encoding="utf-8"))
        assert sorted(p.name for p in (tmp_path / "raw").iterdir()) == sorted(
            [part["wav"] for part in record["parts"]] + ["audio.json"])
    assert reuse(capsys, tmp_path)[0] == 0


@needs_ffmpeg
@pytest.mark.parametrize("name", ["audio.json", "chunk-000.wav"])
def test_keep_audio_refuses_the_authors_own_files_before_speaking(tmp_path, capsys, monkeypatch, name):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / name).write_text("my interview", encoding="utf-8")
    failing_part(monkeypatch, 1)
    code, _, err = keep(capsys, tmp_path)
    assert code == 1 and "empty folder" in err and "quota" not in err
    assert snapshot(tmp_path / "raw") == {name: b"my interview"} and not (tmp_path / "a").exists()


@needs_ffmpeg
@pytest.mark.parametrize("inside", ["", "sub"])
def test_keep_audio_inside_the_saved_lines_folder_is_refused(tmp_path, capsys, inside):
    where = tmp_path / "a" / "work" / "edge-lines" / inside
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "a", "--keep-audio", str(where))
    assert code == 1 and "another one" in err and not where.exists()


@needs_ffmpeg
@pytest.mark.parametrize("damage", ["cut", "swapped", "no_hash"])
def test_from_audio_refuses_audio_that_is_not_what_was_saved(tmp_path, capsys, damage):
    assert keep(capsys, tmp_path)[0] == 0
    raw = tmp_path / "raw"
    if damage == "cut":
        wav = raw / "chunk-000.wav"
        wav.write_bytes(wav.read_bytes()[:-2000])
    elif damage == "swapped":
        shutil.copyfile(str(raw / "chunk-001.wav"), str(raw / "chunk-000.wav"))
    else:
        record = json.loads((raw / "audio.json").read_text(encoding="utf-8"))
        for part in record["parts"]:
            del part["sha256"], part["bytes"]
        (raw / "audio.json").write_text(json.dumps(record), encoding="utf-8")
    code, _, err = reuse(capsys, tmp_path)
    assert code == 1 and "render again" in err and not (tmp_path / "b" / "episode.mp3").exists()
    if damage == "no_hash":  # the author is told to render again: the same folder takes it
        assert keep(capsys, tmp_path)[0] == 0 and reuse(capsys, tmp_path)[0] == 0


@needs_ffmpeg
@pytest.mark.parametrize("what", ["copyfile", "record"])
def test_a_keep_folder_that_fills_up_does_not_lose_the_render(tmp_path, capsys, monkeypatch, what):
    def full(*args, **kwargs):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(*((render.shutil, "copyfile", full) if what == "copyfile" else (render, "save_record", full)))
    code, _, err = keep(capsys, tmp_path)
    assert code == 0 and "Warning: the spoken parts could not be kept" in err
    assert (tmp_path / "a" / "episode.mp3").is_file() and list((tmp_path / "raw").iterdir()) == []


@needs_ffmpeg
def test_a_keep_folder_that_disappears_does_not_lose_the_render(tmp_path, capsys, monkeypatch):
    real, count = render.Keeper.add, [0]

    def add(self, wav):
        real(self, wav)
        count[0] += 1
        if count[0] == 2:
            shutil.rmtree(str(self.folder))
    monkeypatch.setattr(render.Keeper, "add", add)
    code, _, err = keep(capsys, tmp_path)
    assert code == 0 and "could not be kept" in err and (tmp_path / "a" / "episode.mp3").is_file()


@needs_ffmpeg
def test_a_leftover_part_beside_our_record_does_not_lock_the_folder(tmp_path, capsys):
    assert keep(capsys, tmp_path)[0] == 0
    assert keep(capsys, tmp_path)[0] == 0
    stray = tmp_path / "raw" / "chunk-000.wav"
    stray.write_bytes(b"could not be deleted")
    code, _, err = keep(capsys, tmp_path)
    assert code == 0, err
    assert stray.read_bytes() == b"could not be deleted" and reuse(capsys, tmp_path)[0] == 0


@needs_ffmpeg
def test_a_stop_while_switching_sets_keeps_the_new_parts_together(tmp_path, capsys, monkeypatch):
    def stop(*args, **kwargs):
        raise render.procs.Stopped(15)
    monkeypatch.setattr(render, "save_record", stop)
    code, _, err = keep(capsys, tmp_path)
    assert code == 143 and "unfinished-" in err
    assert not list((tmp_path / "raw").glob("*.wav")) and len(list((tmp_path / "raw").glob("unfinished-*/*.wav"))) == 2
    monkeypatch.undo()
    assert keep(capsys, tmp_path)[0] == 0


# ---- over the hard limit nothing is replaced ----------------------------

@needs_ffmpeg
def test_when_every_encode_is_over_the_limit_the_render_fails_and_keeps_the_earlier_file(tmp_path, capsys,
                                                                                        monkeypatch):
    out = tmp_path / "a"
    assert run(capsys, FIX / "episode-en.json", out)[0] == 0
    before = snapshot(out)
    fake_measure(monkeypatch, [(-16.0, -0.2), (-16.0, -0.7), (-16.0, -0.4)])
    code, stdout, err = run(capsys, FIX / "episode-en.json", out)
    assert code == 1, err
    assert "-0.70 dBTP" in err and "-1.0" in err and '"mp3"' not in stdout
    assert snapshot(out) == before
    assert [p.name[:16] for p in out.iterdir() if p.is_dir()] == [".episode-staging"]  # the spoken parts


# ---- after a peak failure: old settings files, and finishing from the kept parts --------

def settings_file(tmp_path, **loud):
    data = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))
    for key, value in loud.items():
        if value is None:
            del data["podcast"]["loudness"][key]
        else:
            data["podcast"]["loudness"][key] = value
    path = tmp_path / "thresholds.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@needs_ffmpeg
def test_a_settings_file_without_a_peak_limit_takes_the_default(tmp_path, capsys):
    old = settings_file(tmp_path, maxPeakDbtp=None)
    assert render.load_thresholds(str(old))["loudness"]["maxPeakDbtp"] == -1.0
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "a", "--thresholds", str(old))
    assert code == 0, err


def test_an_unusable_peak_limit_stops_before_anything_is_spoken(tmp_path, capsys, monkeypatch):
    def no_engine(*args, **kwargs):
        raise AssertionError("an engine was used")
    monkeypatch.setattr(backends, "get", no_engine)
    bad = settings_file(tmp_path, maxPeakDbtp="low")
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "a", "--thresholds", str(bad))
    assert code == 1 and "podcast settings" in err and not (tmp_path / "a").exists()


BUNDLED_PATHS = [(block,) for block in THRESHOLDS] + [
    (block, field) for block, value in THRESHOLDS.items() if isinstance(value, dict) for field in value]


@needs_ffmpeg
@pytest.mark.parametrize("path", BUNDLED_PATHS, ids=".".join)
def test_a_missing_setting_takes_the_bundled_value_or_stops_before_speaking(path, tmp_path, capsys, monkeypatch):
    from backends import fake
    real, spoken = fake.Backend.render_chunk, []

    def speak(self, *args):
        spoken.append(1)
        return real(self, *args)

    monkeypatch.setattr(fake.Backend, "render_chunk", speak)
    data = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))
    block = data["podcast"]
    for key in path[:-1]:
        block = block[key]
    del block[path[-1]]
    settings = tmp_path / "thresholds.json"
    settings.write_text(json.dumps(data), encoding="utf-8")
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "a", "--thresholds", str(settings))
    if path[0] == "loudness":
        assert code == 0, err
        assert render.load_thresholds(str(settings))["loudness"] == LOUD
    else:
        assert code == 0 or (code == 1 and not spoken and err.strip()), err


@pytest.mark.parametrize("block,value", [
    ("loudness", {"I": "low"}), ("loudness", "low"), ("pauseMs", {"segment": "long"}), ("sampleRate", "high"),
    ("mp3Bitrate", None), ("timeouts", {"ffmpegSeconds": "long"}), ("geminiChunkMinutes", "long"),
])
def test_an_unusable_setting_stops_before_anything_is_spoken(block, value, tmp_path, capsys, monkeypatch):
    def no_engine(*args, **kwargs):
        raise AssertionError("an engine was used")
    monkeypatch.setattr(backends, "get", no_engine)
    data = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))
    old = data["podcast"][block]
    data["podcast"][block] = dict(old, **value) if isinstance(value, dict) else value
    settings = tmp_path / "thresholds.json"
    settings.write_text(json.dumps(data), encoding="utf-8")
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "a", "--thresholds", str(settings))
    assert code == 1 and "podcast settings" in err and not (tmp_path / "a").exists()


def headroom(command):
    return float(command[command.index("--headroom-db") + 1])


@needs_ffmpeg
def test_the_printed_command_gets_below_the_limit_and_keeps_the_parts(tmp_path, capsys, monkeypatch):
    """Real encodes, each measured 11 dB over what it holds, so the first call cannot meet the limit."""
    out = tmp_path / "a"
    real = assemble.measure

    def overshooting(mp3, seconds=None):
        lufs, peak = real(mp3, seconds)
        return lufs, peak + 11.0
    monkeypatch.setattr(assemble, "measure", overshooting)
    code, _, err = run(capsys, FIX / "episode-en.json", out)
    asked = []
    while code == 1 and len(asked) < 6:
        staged, = out.glob(".episode-staging-*/parts-*")
        size = sum(p.stat().st_size for p in staged.rglob("*") if p.is_file())
        assert str(staged.resolve()) in err and "%.1f MB" % (size / 1e6) in err, err
        command = shlex.split(err.strip().splitlines()[-1])
        asked.append(headroom(command))
        code = render.main(command[2:])
        err = capsys.readouterr().err
    assert code == 0, err
    assert asked and all(b >= a + 3.0 for a, b in zip(asked, asked[1:])), asked
    assert asked[0] >= LOUD["encoderHeadroomDb"] + 3.0
    assert measure(out / "episode.mp3")[1] <= LOUD["maxPeakDbtp"] - 11.0
    assert str(staged.resolve()) in err and "delete" in err and (staged / "audio.json").is_file()


@needs_ffmpeg
def test_a_folder_that_from_audio_names_is_never_deleted_whatever_its_name(tmp_path, capsys):
    staged = tmp_path / ".episode-staging-mine"
    kept = staged / "parts-mine"
    assert run(capsys, FIX / "episode-en.json", tmp_path / "a", "--keep-audio", str(kept))[0] == 0
    (kept / "notes.txt").write_text("the author's", encoding="utf-8")
    (staged / "other.txt").write_text("the author's", encoding="utf-8")
    before = snapshot(kept), snapshot(staged)
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "b", "--from-audio", str(kept))
    assert code == 0, err
    assert (snapshot(kept), snapshot(staged)) == before
    size = sum(len(b) for b in before[0].values())
    last = err.strip().splitlines()[-1]
    assert str(kept.resolve()) in last and "%.1f MB" % (size / 1e6) in last and "delete" in last, err


@needs_ffmpeg
def test_a_caller_without_headroom_db_still_gets_the_command(tmp_path, capsys, monkeypatch):
    fake_measure(monkeypatch, [None])
    args = render.argparse.Namespace(
        episode=str(FIX / "episode-en.json"), backend="fake", out=str(tmp_path / "a"), final=False,
        thresholds=None, evidence=None, profile=None, from_audio=None, keep_audio=None)
    assert render.run(args) == 1
    assert "--from-audio" in capsys.readouterr().err


@needs_ffmpeg
def test_recorded_parts_survive_when_the_mark_cannot_be_removed(tmp_path, capsys, monkeypatch):
    out = tmp_path / "a"
    real = Path.rmdir

    def stuck(self):
        if self.name == render.publish.MARKER:
            raise OSError("stuck")
        real(self)
    with monkeypatch.context() as patch:
        fake_measure(patch, [None])
        patch.setattr(Path, "rmdir", stuck)
        code, _, err = run(capsys, FIX / "episode-en.json", out)
    assert code == 1, err
    command = shlex.split(err.strip().splitlines()[-1])
    assert render.main(command[2:]) == 0, capsys.readouterr().err  # the next run does not clean them away either
    assert list(out.glob(".episode-staging-*/parts-*/chunk-*.wav"))


# ---- the message after a peak failure -------------------------------------

def peak_fails(monkeypatch):
    fake_measure(monkeypatch, [(-16.0, -0.2)] * 3)


@needs_ffmpeg
def test_the_finishing_command_is_written_for_a_posix_shell_on_windows_too(tmp_path, capsys, monkeypatch):
    peak_fails(monkeypatch)
    monkeypatch.setattr(render, "os", types.SimpleNamespace(
        name="nt", path=ntpath, getpid=os.getpid, replace=os.replace, rmdir=os.rmdir, getcwd=os.getcwd,
        lstat=os.lstat))
    monkeypatch.setattr(render.os.path, "getsize", os.path.getsize)
    monkeypatch.setattr(render.os.path, "lexists", os.path.lexists)
    monkeypatch.setattr(render.os.path, "normcase", os.path.normcase)
    monkeypatch.setattr(sys, "executable", "C:\\Program Files\\Py's\\python.exe")
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "o")
    assert code == 1, err
    command = shlex.split(err.strip().splitlines()[-1])
    assert command[0] == "C:/Program Files/Py's/python.exe"
    assert not any("\\" in part for part in command), command


@needs_ffmpeg
def test_parts_that_cannot_be_recorded_are_reported_as_lost(tmp_path, capsys, monkeypatch):
    peak_fails(monkeypatch)

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(render, "save_record", full)
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "o")
    assert code == 1
    assert "lost" in err and "No space left on device" in err and "--from-audio" not in err, err


@needs_ffmpeg
def test_with_kept_audio_the_command_names_that_folder_and_no_second_copy_stays(tmp_path, capsys, monkeypatch):
    peak_fails(monkeypatch)
    kept, out = tmp_path / "raw", tmp_path / "o"
    code, _, err = run(capsys, FIX / "episode-en.json", out, "--keep-audio", str(kept))
    assert code == 1, err
    command = shlex.split(err.strip().splitlines()[-1])
    assert command[command.index("--from-audio") + 1] == str(kept)
    assert not list(out.rglob("*.wav")), "a second copy of the parts stayed"
    monkeypatch.undo()
    assert render.main(command[2:]) == 0, capsys.readouterr().err


@needs_ffmpeg
def test_the_printed_headroom_never_leaves_the_allowed_range(tmp_path, capsys, monkeypatch):
    peak_fails(monkeypatch)
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "o", "--headroom-db", "23")
    assert code == 1
    command = shlex.split(err.strip().splitlines()[-1])
    assert float(command[command.index("--headroom-db") + 1]) == 24.0


@pytest.mark.parametrize("value", ["nan", "inf", "-1", "24.5", "much"])
def test_a_headroom_outside_0_to_24_is_refused_before_speech(tmp_path, capsys, monkeypatch, value):
    def no_engine(*args, **kwargs):
        raise AssertionError("an engine was used")
    monkeypatch.setattr(backends, "get", no_engine)
    with pytest.raises(SystemExit) as stopped:
        run(capsys, FIX / "episode-en.json", tmp_path / "o", "--headroom-db=" + value)
    assert stopped.value.code == 2 and "0 to 24" in capsys.readouterr().err


def test_the_encode_aims_at_the_lower_of_the_two_peak_settings(monkeypatch, tmp_path):
    result, settings, filters = scripted(monkeypatch, tmp_path, [(-16.0, -2.0), (-16.0, -3.2)], maxPeakDbtp=-3.0)
    assert len(settings) == 2 and result["peakDbtp"] == -3.2 and result["warnings"] == []
    assert "limit=%.6f" % 10 ** ((-3.0 - LOUD["encoderHeadroomDb"]) / 20) in filters[0]


@needs_ffmpeg
def test_a_settings_file_without_an_unused_block_still_renders(tmp_path, capsys):
    data = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))
    for block in ("engines", "repairCycles", "lengthTolerance", "defaultMinutes", "maxWordsPerTurn",
                  "geminiChunkMinutes"):
        del data["podcast"][block]
    del data["podcast"]["wpm"]["kokoro"]
    path = tmp_path / "thresholds.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    code, _, err = run(capsys, FIX / "episode-en.json", tmp_path / "o", "--thresholds", str(path))
    assert code == 0, err
