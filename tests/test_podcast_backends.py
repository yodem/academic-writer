"""Podcast voice engines: voice choice, cloud notice, Gemini audio handling and fallback, Kokoro and Edge rules,
the installer's dry run and confirmation step, and the pins file. No engine is installed and no network is used."""
import io
import json
import struct
import subprocess
import sys
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
INSTALL = PODCAST / "install.py"
THRESHOLDS = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))["podcast"]

sys.path.insert(0, str(PODCAST))
sys.path.insert(0, str(PODCAST / "workers"))
import backends  # noqa: E402
import backends.gemini  # noqa: E402  (the price tests patch it, and nothing else loads it in a run of these alone)
import edge_worker  # noqa: E402
import gemini_worker  # noqa: E402
import install  # noqa: E402
import render  # noqa: E402
import wcommon  # noqa: E402
from backends import BackendError  # noqa: E402

HOSTS = {"A": {"name": "Maya", "role": "host", "gender": "female"},
         "B": {"name": "Daniel", "role": "guest", "gender": "male"}}
EPISODE = {"hosts": HOSTS}
TURNS = [{"speaker": "A", "text": "one two three"}, {"speaker": "B", "text": "four five"}]


@pytest.fixture(autouse=True)
def podcast_home(tmp_path, monkeypatch):
    """Every test gets an empty engine home, so nothing reads or writes the real one."""
    monkeypatch.setenv("AW_PODCAST_HOME", str(tmp_path / "engine-home"))


def make(engine, language="en"):
    return backends.get(engine, THRESHOLDS, language)


def wav_bytes(pcm, rate=24000, size_override=None):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    data = bytearray(buf.getvalue())
    if size_override is not None:
        data[40:44] = struct.pack("<I", size_override)
    return bytes(data)


# ---------------------------------------------------------------- voices and the cloud notice

@pytest.mark.parametrize("engine,language,female,male", [
    ("gemini", "en", "Kore", "Charon"),
    ("gemini", "he", "Kore", "Charon"),
    ("bluetts", "he", "noa", "david"),
    ("bluetts", "en", "noa", "david"),
    ("edge", "he", "he-IL-HilaNeural", "he-IL-AvriNeural"),
    ("edge", "en", "en-US-AvaNeural", "en-US-AndrewNeural"),
    ("kokoro", "en", "af_heart", "am_michael"),
])
def test_voice_follows_host_gender(engine, language, female, male):
    assert make(engine, language).voices(EPISODE) == {"A": female, "B": male}
    swapped = {"hosts": {"A": dict(HOSTS["A"], gender="male"), "B": dict(HOSTS["B"], gender="female")}}
    assert make(engine, language).voices(swapped) == {"A": male, "B": female}


def test_cloud_flags_and_gemini_model_from_thresholds():
    assert make("gemini").cloud and make("edge").cloud
    assert not make("bluetts").cloud and not make("kokoro").cloud
    assert THRESHOLDS["engines"]["gemini"]["model"] == "gemini-3.8-flash-tts"
    assert not make("gemini").fallback   # render.py resolves the fallback; the engine names none


@pytest.mark.parametrize("engine,text", [
    ("gemini", "This sends the episode text to Google (Gemini)."),
    ("edge", "This sends the episode text to Microsoft (Edge)."),
])
def test_cloud_notice_printed_once(engine, text, capsys, monkeypatch):
    b = make(engine)
    voices = b.voices(EPISODE)
    monkeypatch.setattr(b, "_invoke", lambda job: {"durationsMs": [10, 20]})
    b.render_chunk(TURNS, voices, "x.wav", 24000)
    b.render_chunk(TURNS, voices, "x.wav", 24000)
    err = capsys.readouterr().err
    assert err.count(text) == 1


def test_local_engines_print_no_notice(capsys, monkeypatch):
    b = make("bluetts")
    monkeypatch.setattr(b, "_invoke", lambda job: {"durationsMs": [10, 20]})
    b.render_chunk(TURNS, b.voices(EPISODE), "x.wav", 24000)
    assert capsys.readouterr().err == ""


# ---------------------------------------------------------------- Gemini

def test_gemini_riff_is_read_as_wav():
    pcm = b"\x01\x00" * 480
    rate, out = gemini_worker.audio_to_wav_parts([wav_bytes(pcm, 16000)])
    assert (rate, out) == (16000, pcm)


def test_gemini_streaming_header_with_wrong_size_still_reads():
    pcm = b"\x02\x00" * 100
    rate, out = gemini_worker.audio_to_wav_parts([wav_bytes(pcm, 24000, size_override=0xFFFFFFFF)])
    assert (rate, out) == (24000, pcm)


def test_gemini_raw_pcm_is_taken_as_24k_mono():
    pcm = b"\x03\x00" * 240
    assert gemini_worker.audio_to_wav_parts([pcm]) == (24000, pcm)


def test_gemini_parts_are_joined_and_empty_is_an_error():
    a, b = b"\x01\x00" * 10, b"\x02\x00" * 10
    assert gemini_worker.audio_to_wav_parts([wav_bytes(a), b])[1] == a + b
    with pytest.raises(wcommon.EngineError):
        gemini_worker.audio_to_wav_parts([])


def test_gemini_turn_durations_split_by_words_and_sum_to_total():
    out = gemini_worker.turn_durations(10000, ["a b c d", "e f", "g h i j"])
    assert sum(out) == 10000
    assert out[0] == out[2] and out[0] == 2 * out[1]


def test_gemini_worker_imports_without_google_genai():
    assert "google.genai" not in sys.modules
    assert callable(gemini_worker.synthesize)


def test_gemini_job_has_speakers_style_and_model(monkeypatch):
    b = make("gemini", "he")
    voices = b.voices(EPISODE)
    seen = []
    monkeypatch.setattr(b, "_invoke", lambda job: seen.append(job) or {"durationsMs": [5, 6]})
    assert b.render_chunk(TURNS, voices, "o.wav", 24000) == [5, 6]
    job = seen[0]
    assert job["model"] == "gemini-3.8-flash-tts"
    assert job["speakers"] == [{"name": "Maya", "voice": "Kore"}, {"name": "Daniel", "voice": "Charon"}]
    assert [t["speaker"] for t in job["turns"]] == ["Maya", "Daniel"]
    assert job["style"] == THRESHOLDS["engines"]["gemini"]["style"]["he"]


def test_gemini_retries_once_then_succeeds(monkeypatch):
    b = make("gemini")
    voices = b.voices(EPISODE)
    answers = [{"error": "quota"}, {"durationsMs": [7, 8]}]
    calls = []
    monkeypatch.setattr(b, "_invoke", lambda job: calls.append(1) or answers.pop(0))
    assert b.render_chunk(TURNS, voices, "o.wav", 24000) == [7, 8]
    assert len(calls) == 2


def test_gemini_gives_up_after_the_retry(monkeypatch):
    b = make("gemini")
    voices = b.voices(EPISODE)
    calls = []
    monkeypatch.setattr(b, "_invoke", lambda job: calls.append(1) or {"error": "quota"})
    with pytest.raises(BackendError, match="quota"):
        b.render_chunk(TURNS, voices, "o.wav", 24000)
    assert len(calls) == 2


def test_gemini_failure_falls_back_to_bluetts_when_installed(monkeypatch, capsys):
    g = make("gemini")
    monkeypatch.setattr(g, "_invoke", lambda job: {"error": "quota"})
    monkeypatch.setattr(backends.bluetts.Backend, "installed", lambda self: True)
    monkeypatch.setattr(backends.bluetts.Backend, "_invoke", lambda self, job: {"durationsMs": [11, 12]})
    got = render.speak_chunk(g, TURNS, g.voices(EPISODE), "o.wav", 24000, EPISODE, THRESHOLDS, "en", {},
                             fallback="bluetts")
    assert got == [11, 12] and got.fallback == "BlueTTS"
    assert "Gemini failed (quota); using BlueTTS for this part." in capsys.readouterr().err


def test_edge_retries_are_long_enough_for_microsofts_closed_runs():
    assert THRESHOLDS["engines"]["edge"]["attempts"] == 8
    assert THRESHOLDS["engines"]["edge"]["retrySeconds"] == 30


def test_gemini_failure_without_bluetts_is_a_plain_render_error(monkeypatch):
    g = make("gemini")
    monkeypatch.setattr(g, "_invoke", lambda job: {"error": "quota"})
    monkeypatch.setattr(backends.bluetts.Backend, "installed", lambda self: False)
    with pytest.raises(render.RenderError, match="quota"):
        render.speak_chunk(g, TURNS, g.voices(EPISODE), "o.wav", 24000, EPISODE, THRESHOLDS, "en", {},
                           fallback="bluetts")


# ---------------------------------------------------------------- Kokoro and Edge

def test_kokoro_rejects_hebrew_in_plain_words():
    with pytest.raises(BackendError, match="English only"):
        make("kokoro", "he")


def test_kokoro_strips_markup_before_speaking(monkeypatch):
    b = make("kokoro")
    voices = b.voices(EPISODE)
    seen = []
    monkeypatch.setattr(b, "_invoke", lambda job: seen.append(job) or {"durationsMs": [1, 2]})
    b.render_chunk([{"speaker": "A", "text": "# Hello *there* [1] <b>x</b> {y}_z"},
                    {"speaker": "B", "text": "plain"}], voices, "o.wav", 24000)
    assert seen[0]["turns"][0]["text"] == "Hello there 1 bx/b yz"
    assert seen[0]["turns"][1]["text"] == "plain"


def test_kokoro_pronounce_hook_is_a_no_op_for_now():
    from backends import kokoro
    assert kokoro.pronounce("Foucault", "kokoro", "en") == "Foucault"


def test_edge_job_carries_attempts_from_thresholds(monkeypatch):
    b = make("edge", "he")
    seen = []
    monkeypatch.setattr(b, "_invoke", lambda job: seen.append(job) or {"durationsMs": [1, 2]})
    b.render_chunk(TURNS, b.voices(EPISODE), "o.wav", 24000)
    assert seen[0]["attempts"] == 8 and seen[0]["retry_seconds"] == 30
    assert seen[0]["voices"] == {"A": "he-IL-HilaNeural", "B": "he-IL-AvriNeural"}


def _edge_job(tmp_path, attempts=3):
    return {"turns": [{"speaker": "A", "text": "hello"}], "voices": {"A": "v"}, "attempts": attempts,
            "retry_seconds": 0, "sample_rate": 24000, "out": str(tmp_path / "o.wav")}


def _fake_mp3_to_wav(monkeypatch):
    def conv(mp3, wav, rate):
        Path(wav).write_bytes(wav_bytes(b"\x01\x00" * 2400, rate))
    monkeypatch.setattr(edge_worker, "mp3_to_wav", conv)


def test_edge_retries_each_turn_up_to_three_times(tmp_path, monkeypatch):
    _fake_mp3_to_wav(monkeypatch)
    tries = []

    def speak(text, voice, path):
        tries.append(1)
        if len(tries) < 3:
            raise OSError("network")
        Path(path).write_bytes(b"mp3")

    assert edge_worker.synthesize(_edge_job(tmp_path), speak=speak, sleep=lambda s: None) == [100]
    assert len(tries) == 3


def test_edge_gives_up_after_three_attempts(tmp_path, monkeypatch):
    _fake_mp3_to_wav(monkeypatch)
    tries = []

    def speak(text, voice, path):
        tries.append(1)
        raise OSError("network")

    with pytest.raises(OSError):
        edge_worker.synthesize(_edge_job(tmp_path), speak=speak, sleep=lambda s: None)
    assert len(tries) == 3


# ---------------------------------------------------------------- the worker call

def test_invoke_runs_the_engine_venv_python_with_its_own_cache_folder(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "gemini").mkdir(parents=True)
    (home / "gemini" / "installed.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("AW_PODCAST_HOME", str(home))
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw["env"]
        job = json.loads(Path(cmd[2]).read_text(encoding="utf-8"))
        Path(job["result"]).write_text(json.dumps({"durationsMs": [3, 4]}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(wcommon.procs, "run", fake_run)
    b = make("gemini")
    assert b.render_chunk(TURNS, b.voices(EPISODE), str(tmp_path / "o.wav"), 24000) == [3, 4]
    assert seen["cmd"][0] == str(wcommon.venv_python(home / "gemini" / "venv"))
    assert seen["cmd"][1].endswith("gemini_worker.py")
    assert seen["env"]["HF_HOME"] == str(home / "gemini" / "hf")
    assert not list(tmp_path.glob("o.wav.*"))


def test_not_installed_engine_says_so_in_plain_words(tmp_path, monkeypatch):
    monkeypatch.setenv("AW_PODCAST_HOME", str(tmp_path))
    b = make("edge")
    with pytest.raises(BackendError, match="not installed"):
        b.render_chunk(TURNS, b.voices(EPISODE), str(tmp_path / "o.wav"), 24000)


# ---------------------------------------------------------------- installer and pins

def run_install(*args, home=None):
    env = {"PATH": "/usr/bin:/bin", "AW_PODCAST_HOME": str(home)} if home else {"PATH": "/usr/bin:/bin"}
    return subprocess.run([sys.executable, str(INSTALL), *args], capture_output=True, text=True, env=env)


def test_install_help_exits_zero():
    r = run_install("--help")
    assert r.returncode == 0 and "--dry-run" in r.stdout and "--yes" in r.stdout


def test_dry_run_plans_the_venv_and_writes_nothing(tmp_path):
    home = tmp_path / "podcast-home"
    r = run_install("bluetts", "--dry-run", home=home)
    assert r.returncode == 0, r.stderr
    assert str(home / "bluetts" / "venv") in r.stdout
    assert "nothing was changed" in r.stdout
    assert not home.exists()
    assert list(tmp_path.iterdir()) == []


def test_install_without_yes_exits_three_and_writes_nothing(tmp_path):
    home = tmp_path / "podcast-home"
    r = run_install("kokoro", home=home)
    assert r.returncode == 3
    assert "--yes" in r.stdout
    assert not home.exists()


def test_install_list_marks_installed_engines(tmp_path):
    (tmp_path / "edge").mkdir()
    (tmp_path / "edge" / "installed.json").write_text("{}", encoding="utf-8")
    r = run_install("--list", home=tmp_path)
    assert r.returncode == 0
    rows = {line.split("\t")[0]: line.split("\t")[1] for line in r.stdout.strip().splitlines()}
    assert rows == {"bluetts": "not installed", "edge": "installed", "gemini": "not installed",
                    "kokoro": "not installed"}


def test_python_choice_honours_the_requirement(monkeypatch):
    assert install.meets((3, 12), ">=3.12") and not install.meets((3, 11), ">=3.12")
    assert install.meets((3, 13), ">=3.10,<3.14") and not install.meets((3, 14), ">=3.10,<3.14")
    monkeypatch.setattr(install.shutil, "which", lambda c: "/x/" + c)
    versions = {"python3.12": (3, 12), "python3.13": (3, 13), "python3": (3, 14)}
    probe = lambda cmd: versions.get(cmd[0])  # noqa: E731
    assert install.find_python(">=3.12", probe) == ["python3.12"]
    assert install.find_python(">=3.14", probe) == ["python3"]
    assert install.find_python(">=3.15", probe) is None


def test_pinned_json_shape():
    pins = json.loads((PODCAST / "PINNED.json").read_text(encoding="utf-8"))
    assert pins["schema"] == 1
    assert set(pins["engines"]) == {"gemini", "bluetts", "edge", "kokoro"}
    assert pins["engines"]["bluetts"]["requires_python"] == ">=3.12"
    for name, pin in pins["engines"].items():
        assert pin["requires_python"].startswith(">=3."), name
        assert pin["packages"] and pin["license"], name
        for spec in pin["packages"]:
            assert "==" in spec, "%s: %s is not an exact pin" % (name, spec)
    assert any(p.startswith("edge-tts==") for p in pins["engines"]["edge"]["packages"])
    assert "kokoro-onnx==0.6.1" in pins["engines"]["kokoro"]["packages"]
    bt = pins["engines"]["bluetts"]
    assert len(bt["commit"]) == 40 and bt["commit"] in bt["tarball_url"]
    assert bt["model"]["repo"] == "notmax123/BlueV3-onnx"
    assert "CC BY 4.0" in bt["license"]
    assert "GPL" in pins["engines"]["kokoro"]["license"]
    for f in pins["engines"]["kokoro"]["files"]:
        assert f["sha256"] is None or len(f["sha256"]) == 64


def test_thresholds_engines_block_has_what_the_backends_read():
    eng = THRESHOLDS["engines"]
    assert eng["gemini"]["voices"] == {"female": "Kore", "male": "Charon"}
    assert eng["edge"]["attempts"] == 8
    assert eng["bluetts"]["voices"] == {"female": "noa", "male": "david"}
    assert eng["kokoro"]["voices"] == {"female": "af_heart", "male": "am_michael"}


# ---------------------------------------------------------------- the Gemini key

KEY = "test-key-not-real-123"


def _no_keys(monkeypatch):
    for name in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_missing_gemini_key_fails_before_any_render_with_a_plain_message(tmp_path, monkeypatch, capsys):
    _no_keys(monkeypatch)
    with pytest.raises(BackendError, match="/academic-writer:setup"):
        make("gemini").preflight()
    spoken = []
    monkeypatch.setattr(backends.gemini.Backend, "render_chunk", lambda self, *a, **k: spoken.append(1) or [1, 1])
    ep = json.loads((ROOT / "tests" / "fixtures" / "podcast" / "episode-en.json").read_text(encoding="utf-8"))
    path = tmp_path / "ep.json"
    path.write_text(json.dumps(ep), encoding="utf-8")
    args = render.argparse.Namespace(episode=str(path), backend="gemini", out=str(tmp_path / "o"), final=False,
                                     thresholds=None, evidence=None)
    assert render.run(args) == 1
    err = capsys.readouterr().err
    assert "Google API key" in err and "/academic-writer:setup" in err
    assert spoken == [] and not (tmp_path / "o").exists()


def test_key_is_resolved_like_the_rest_of_the_plugin(monkeypatch):
    _no_keys(monkeypatch)
    assert wcommon.google_api_key() == ""
    monkeypatch.setenv("GEMINI_API_KEY", " " + KEY + " ")
    assert wcommon.google_api_key() == KEY
    monkeypatch.setenv("GOOGLE_API_KEY", "primary")
    assert wcommon.google_api_key() == "primary"
    monkeypatch.setenv("GOOGLE_API_KEY", "   ")
    assert wcommon.google_api_key() == KEY
    make("gemini").preflight()  # a key is present: no error


def _run_with_env(monkeypatch, tmp_path, engine):
    home = tmp_path / "home"
    (home / engine).mkdir(parents=True)
    (home / engine / "installed.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("AW_PODCAST_HOME", str(home))
    seen = {}

    def fake_run(cmd, **kw):
        seen["env"] = kw["env"]
        job = json.loads(Path(cmd[2]).read_text(encoding="utf-8"))
        Path(job["result"]).write_text(json.dumps({"durationsMs": [3, 4]}), encoding="utf-8")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(wcommon.procs, "run", fake_run)
    b = make(engine)
    b.render_chunk(TURNS, b.voices(EPISODE), str(tmp_path / "o.wav"), 24000)
    return seen["env"]


def test_the_key_goes_only_to_the_gemini_worker_environment(monkeypatch, tmp_path):
    _no_keys(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)  # the author's own name for it
    env = _run_with_env(monkeypatch, tmp_path, "gemini")
    assert env["GOOGLE_API_KEY"] == KEY
    # no other engine's worker sees any key
    _no_keys(monkeypatch)
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    for engine in ("edge", "bluetts"):
        env = _run_with_env(monkeypatch, tmp_path / engine, engine)
        assert "GOOGLE_API_KEY" not in env and "GEMINI_API_KEY" not in env


# ---------------------------------------------------------------- a billed key is never used without a yes

@pytest.mark.parametrize("tier,yes,profile,sends", [
    (None, False, None, False),      # tier not stated: a billed key would be charged silently
    (None, True, None, False),       # a yes does not replace the tier
    ("paid", False, None, False),
    (None, False, "paid", False),    # a standing "paid" in the profile is not a yes
    ("paid", True, None, True),
    (None, True, "paid", True),
    ("free", False, None, True),
    (None, False, "free", True),
    ("paid", False, "free", False),  # the flag wins over the profile
])
def test_gemini_is_sent_nothing_until_the_key_is_free_or_the_price_has_a_yes(
        tmp_path, monkeypatch, capsys, tier, yes, profile, sends):
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    spoken = []

    def stop(self, *a, **k):
        spoken.append(1)
        raise BackendError("stopped by the test")

    monkeypatch.setattr(backends.gemini.Backend, "render_chunk", stop)
    monkeypatch.setattr(render.assemble, "require_ffmpeg", lambda: None)
    path = None
    if profile:
        path = tmp_path / "profile.md"
        path.write_text('## Podcast\n\n```json\n{"geminiTier": "%s"}\n```\n' % profile, encoding="utf-8")
    args = render.argparse.Namespace(
        episode=str(ROOT / "tests" / "fixtures" / "podcast" / "episode-en.json"), backend="gemini",
        out=str(tmp_path / "o"), final=False, thresholds=None, evidence=None, fallback="none",
        profile=str(path) if path else None, gemini_tier=tier, paid_yes=yes)
    code = render.run(args)
    err = capsys.readouterr().err
    assert bool(spoken) is sends
    assert code == (1 if sends else 3)
    if not sends:
        assert "Nothing was sent to Gemini" in err and "Price: about $" in err
        assert not (tmp_path / "o").exists()
    elif "paid" in (tier, profile):
        assert "Price: about $" in err


def test_a_paid_render_without_a_price_in_the_settings_sends_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    spoken = []
    monkeypatch.setattr(backends.gemini.Backend, "render_chunk", lambda *a, **k: spoken.append(1))
    monkeypatch.setattr(render.assemble, "require_ffmpeg", lambda: None)
    data = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))
    del data["podcast"]["engines"]["gemini"]["price"]
    settings = tmp_path / "thresholds.json"
    settings.write_text(json.dumps(data), encoding="utf-8")
    code = render.main([str(ROOT / "tests" / "fixtures" / "podcast" / "episode-en.json"), "--out",
                        str(tmp_path / "o"), "--thresholds", str(settings), "--fallback", "none",
                        "--gemini-tier", "paid", "--paid-yes"])
    err = capsys.readouterr().err
    assert code == 3 and not spoken and "podcast.engines.gemini.price" in err, err
    assert not (tmp_path / "o").exists()


@pytest.mark.parametrize("tier", [None, "paid"])
def test_without_a_price_an_unstated_tier_is_told_how_a_free_key_goes_on(tier):
    th = dict(THRESHOLDS, engines={"gemini": {}})
    episode = json.loads((ROOT / "tests" / "fixtures" / "podcast" / "episode-en.json").read_text(encoding="utf-8"))
    args = render.argparse.Namespace(gemini_tier=tier, profile=None, paid_yes=False)
    with pytest.raises(render.PriceError) as stopped:
        render.check_price(args, episode, th, 160)
    assert "podcast.engines.gemini.price" in str(stopped.value)
    assert ("--gemini-tier free" in str(stopped.value)) is (tier is None)


@pytest.mark.parametrize("today,usd", [("2026-12-31", "$0.27"), ("2027-01-01", "$0.54")])
def test_the_price_line_follows_the_date(monkeypatch, today, usd):
    class Day(render.datetime.date):
        @classmethod
        def today(cls):
            return cls.fromisoformat(today)

    monkeypatch.setattr(render.datetime, "date", Day)
    episode = {"segments": [{"turns": [{"text": "w " * (160 * 20)}]}]}  # 20 minutes at 160 words a minute
    assert usd in render.price_line(episode, THRESHOLDS, 160)


NOT_FINITE = [float("nan"), float("inf"), float("-inf"), "NaN", "Infinity", 10 ** 400]


def _settings_with(tmp_path, keys, value):
    data = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))
    node = data["podcast"]
    for key in keys[:-1]:
        node = node[key]
    node[keys[-1]] = value
    path = tmp_path / "thresholds.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("value", NOT_FINITE)
@pytest.mark.parametrize("keys", [
    ("loudness", "I"), ("loudness", "maxEncodes"), ("pauseMs", "segment"), ("sampleRate",), ("geminiChunkMinutes",),
    ("timeouts", "geminiSeconds"), ("wpm", "gemini", "en"), ("engines", "gemini", "retries"),
    ("engines", "edge", "retrySeconds"), ("engines", "kokoro", "speed"), ("lengthTolerance",),
])
def test_a_setting_that_is_not_finite_is_refused_before_anything_is_read_from_it(tmp_path, keys, value):
    with pytest.raises(render.RenderError, match="could not read the podcast settings"):
        render.load_thresholds(str(_settings_with(tmp_path, keys, value)))


@pytest.mark.parametrize("value", NOT_FINITE)
def test_a_price_that_is_not_finite_sends_nothing(tmp_path, monkeypatch, capsys, value):
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    spoken = []
    monkeypatch.setattr(backends.gemini.Backend, "render_chunk", lambda *a, **k: spoken.append(1))
    monkeypatch.setattr(render.assemble, "require_ffmpeg", lambda: None)
    monkeypatch.setattr(render.datetime, "date", type("Day", (render.datetime.date,), {
        "today": classmethod(lambda cls: cls(2026, 12, 1))}))
    settings = _settings_with(tmp_path, ("engines", "gemini", "price", "usdPer20Minutes"), value)
    code = render.main([str(ROOT / "tests" / "fixtures" / "podcast" / "episode-en.json"), "--out",
                        str(tmp_path / "o"), "--thresholds", str(settings), "--fallback", "none",
                        "--gemini-tier", "paid", "--paid-yes"])
    err = capsys.readouterr().err
    assert code == 3 and not spoken and "podcast.engines.gemini.price.usdPer20Minutes" in err, err
    assert not (tmp_path / "o").exists()


# ---------------------------------------------------------------- one allowed range for every number

def _numbers(node, prefix=""):
    for key, value in node.items():
        if isinstance(value, dict):
            yield from _numbers(value, prefix + key + ".")
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            yield prefix + key


PRICE_ROWS = ["engines.gemini.price.usdPer20Minutes", "engines.gemini.price.usdPer20MinutesAfter"]
MISSING = object()


def test_every_number_in_the_bundled_settings_has_an_allowed_range():
    assert sorted(_numbers(THRESHOLDS)) == sorted(render.SETTING_RANGES)


def _wrong_values(name):
    kind, low, high = render.SETTING_RANGES[name]
    values = ["many", "1", True, None, float("nan"), MISSING, -1000]
    if low == render.ABOVE_ZERO:
        values.append(0)
    if high is not None:
        values.append(high + 1)
    if kind is int:
        values.append(max(low, 1) + 0.5)
    return values


def _changed(tmp_path, name, value):
    data = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))
    node = data["podcast"]
    keys = name.split(".")
    for key in keys[:-1]:
        node = node[key]
    if value is MISSING:
        del node[keys[-1]]
    else:
        node[keys[-1]] = value
    path = tmp_path / "thresholds.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("name", sorted(set(_numbers(THRESHOLDS)) - set(PRICE_ROWS)))
def test_a_number_outside_its_range_is_refused_by_its_key(tmp_path, name):
    for value in _wrong_values(name):
        path = _changed(tmp_path, name, value)
        # loudness and timeouts have bundled values; a number this render may not read can be left out
        if value is MISSING and name not in render.ALWAYS_READ + ("geminiChunkMinutes",):
            render.load_thresholds(path)
            continue
        with pytest.raises(render.RenderError) as stopped:
            render.load_thresholds(path)
        said = str(stopped.value)
        assert "could not read the podcast settings" in said and "podcast.%s " % name in said, (value, said)


@pytest.mark.parametrize("name", sorted(set(_numbers(THRESHOLDS))))
def test_the_ends_of_a_range_are_accepted(tmp_path, name):
    _kind, low, high = render.SETTING_RANGES[name]
    for value in (0.001 if low == render.ABOVE_ZERO else low, high):
        if value is not None:
            render.load_thresholds(_changed(tmp_path, name, value))


@pytest.mark.parametrize("name", PRICE_ROWS)
def test_a_price_outside_its_range_stops_a_paid_render_with_exit_3(tmp_path, monkeypatch, capsys, name):
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    spoken = []
    monkeypatch.setattr(backends.gemini.Backend, "render_chunk", lambda *a, **k: spoken.append(1))
    monkeypatch.setattr(render.assemble, "require_ffmpeg", lambda: None)
    day = (2027, 1, 1) if name.endswith("After") else (2026, 12, 1)
    monkeypatch.setattr(render.datetime, "date", type("Day", (render.datetime.date,), {
        "today": classmethod(lambda cls: cls(*day))}))
    for value in _wrong_values(name):
        code = render.main([str(ROOT / "tests" / "fixtures" / "podcast" / "episode-en.json"), "--out",
                            str(tmp_path / "o"), "--thresholds", _changed(tmp_path, name, value),
                            "--fallback", "none", "--gemini-tier", "paid", "--paid-yes"])
        err = capsys.readouterr().err
        assert code == 3 and not spoken and "podcast." + name in err, (value, err)
    assert not (tmp_path / "o").exists()
