"""Gemini errors: the worker's classes and plain sentences, a rejected key tried once per run, mixed sample rates,
odd WAV headers, and the key staying with the Gemini worker. No network: the SDK is a stub."""
import json
import math
import os
import shutil
import struct
import sys
from array import array
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
THRESHOLDS = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))["podcast"]

sys.path.insert(0, str(PODCAST))
sys.path.insert(0, str(PODCAST / "workers"))
import assemble  # noqa: E402
import backends  # noqa: E402
import gemini_worker  # noqa: E402
import procs  # noqa: E402
import render  # noqa: E402
import wcommon  # noqa: E402

posix = pytest.mark.skipif(os.name == "nt", reason="the fake engine is a script with a shebang line")

KEY = "test-key-not-real-123"
KEY_SENTENCE = "Google did not accept the Gemini key"

BAD_KEY = {"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.",
                     "status": "INVALID_ARGUMENT", "details": [
                         {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID",
                          "domain": "googleapis.com", "metadata": {"service": "generativelanguage.googleapis.com"}},
                         {"@type": "type.googleapis.com/google.rpc.LocalizedMessage", "locale": "en-US",
                          "message": "API key not valid. Please pass a valid API key."}]}}


def body(code, status, message, reason=None):
    error = {"code": code, "message": message, "status": status}
    if reason:
        error["details"] = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": reason}]
    return {"error": error}


class APIError(Exception):
    """The shape of google.genai.errors.APIError 3.12.0: code, status, message, details."""

    def __init__(self, code, response_json):
        if isinstance(response_json, list) and len(response_json) == 1:
            response_json = response_json[0]
        error = response_json.get("error", {}) if isinstance(response_json, dict) else {}
        self.details = response_json
        self.message = error.get("message")
        self.status = error.get("status")
        self.code = code
        super().__init__("%s %s. %s" % (code, self.status, response_json))


# ---------------------------------------------------------------- classes

@pytest.mark.parametrize("exc,expected", [
    (APIError(400, BAD_KEY), "bad_key"),
    (APIError(400, [BAD_KEY]), "bad_key"),
    (APIError(400, body(400, "INVALID_ARGUMENT", "API key expired. Please renew the API key.",
                        "API_KEY_EXPIRED")), "bad_key"),
    (APIError(400, body(400, "INVALID_ARGUMENT", "API key expired. Please renew the API key.")), "bad_key"),
    (APIError(401, body(401, "UNAUTHENTICATED", "Request had invalid authentication credentials.")), "bad_key"),
    (APIError(403, body(403, "PERMISSION_DENIED", "Your API key was reported as leaked. Please use another.")),
     "bad_key"),
    (APIError(403, body(403, "PERMISSION_DENIED", "Requests are blocked.", "API_KEY_SERVICE_BLOCKED")), "bad_key"),
    (APIError(403, {"message": "<html>no</html>", "status": "Forbidden"}), "bad_key"),
    (APIError(400, body(400, "INVALID_ARGUMENT", "Unknown voice name.")), "other"),
    (APIError(429, body(429, "RESOURCE_EXHAUSTED", "You exceeded your current quota.", "RATE_LIMIT_EXCEEDED")),
     "quota"),
    (APIError(500, body(500, "INTERNAL", "An internal error has occurred. See https://example.com/x")), "other"),
    (ConnectionError("[Errno 111] Connection refused"), "network"),
    (TimeoutError("timed out"), "network"),
    (type("ConnectError", (Exception,), {"__module__": "httpx"})("name resolution"), "network"),
    (ValueError("validation failed for input {'key': 'x'} https://errors.example"), "other"),
])
def test_errors_map_to_a_class_and_a_plain_sentence(exc, expected):
    got = gemini_worker.classify(exc)
    assert isinstance(got, wcommon.EngineError) and got.code == expected
    text = str(got)
    assert "\n" not in text and "{" not in text and "http" not in text and "INVALID" not in text
    if expected == "other" and isinstance(exc, APIError):
        assert "error %d" % exc.code in text


def answer(data=None, finish="STOP", content=True):
    ns = type("NS", (), {})
    cand = ns()
    cand.finish_reason = ns()
    cand.finish_reason.name = finish
    cand.content = None
    if content:
        part = ns()
        part.inline_data = ns()
        part.inline_data.data = data
        cand.content = ns()
        cand.content.parts = [part] if data is not None else []
    resp = ns()
    resp.candidates = [cand]
    return resp


@pytest.mark.parametrize("resp", [answer(None), answer(content=False), answer(b""), answer(b"\x01\x00" * 10, "SAFETY"),
                                  type("Empty", (), {"candidates": []})()],
                         ids=["no-parts", "no-content", "empty-audio", "safety-with-audio", "no-candidates"])
def test_no_audio_or_a_safety_stop_is_blocked(resp):
    with pytest.raises(wcommon.EngineError) as got:
        gemini_worker.response_audio(resp)
    assert got.value.code == "blocked" and "{" not in str(got.value)


def test_every_worker_error_has_a_class(monkeypatch):
    for raised in (wcommon.EngineError("x"), OSError("disk full")):
        def fail(job, exc=raised):
            raise exc

        monkeypatch.setattr(gemini_worker, "synthesize", fail)
        with pytest.raises(wcommon.EngineError) as got:
            gemini_worker.speak({})
        assert got.value.code == "other"


def test_worker_main_passes_only_a_text_code_through(tmp_path):
    for code, kept in (("quota", True), (500, False)):
        def fail(job, code=code):
            exc = RuntimeError("x")
            exc.code = code
            raise exc

        job = tmp_path / "job.json"
        job.write_text(json.dumps({"result": str(tmp_path / "r.json")}), encoding="utf-8")
        assert wcommon.worker_main(fail, ["w", str(job)]) == 1
        assert ("code" in json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))) is kept


def test_scrub_removes_the_key_and_key_query_parameters(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setenv("GEMINI_API_KEY", "other-not-real-456")
    text = wcommon.scrub("%s other-not-real-456 https://x/y?alt=json&key=abc123 ?key=zzz" % KEY)
    for secret in (KEY, "other-not-real-456", "abc123", "zzz"):
        assert secret not in text


# ---------------------------------------------------------------- the whole render, with the real worker

# google.genai, as far as the worker uses it. Each call adds one letter to GEMINI_STUB_LOG and raises
# the error described by GEMINI_STUB_ERROR.
STUB_GENAI = r'''
import json, os
from . import types


class APIError(Exception):
    def __init__(self, response_json):
        error = response_json["error"]
        self.details, self.code = response_json, error["code"]
        self.message, self.status = error["message"], error["status"]
        super().__init__("%s %s. %s" % (self.code, self.status, response_json))


class _Models:
    def generate_content(self, **kw):
        with open(os.environ["GEMINI_STUB_LOG"], "a") as fh:
            fh.write("x")
        raise APIError(json.loads(os.environ["GEMINI_STUB_ERROR"]))


class Client:
    def __init__(self, **kw):
        self.models = _Models()
'''

# The venv python of a fake engine: runs the script it is given with the real interpreter, and keeps a copy of
# the job and result files and of which key variables it saw.
SHIM = r'''
import json, os, runpy, shutil, sys
sys.path.insert(0, STUB)
sys.argv = sys.argv[1:]
with open(os.path.join(SEEN, "env.json"), "w") as fh:
    json.dump(sorted(k for k in ("GOOGLE_API_KEY", "GEMINI_API_KEY") if k in os.environ), fh)
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
finally:
    job = json.load(open(sys.argv[1], encoding="utf-8"))
    shutil.copy(sys.argv[1], os.path.join(SEEN, "job.json"))
    shutil.copy(job["result"], os.path.join(SEEN, "result.json"))
'''

SILENT = r'''
import json, sys, wave
job = json.load(open(sys.argv[2], encoding="utf-8"))
n = len(job["turns"])
with open(LOG, "a") as fh:
    fh.write("x")
with wave.open(job["out"], "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
    w.writeframes(b"\x00\x00" * (2400 * n))
json.dump({"durationsMs": [100] * n}, open(job["result"], "w"))
'''


def fake_engine(home, name, script, **constants):
    python = home / name / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    head = "#!%s\n" % sys.executable + "".join("%s = %r\n" % kv for kv in constants.items())
    python.write_text(head + script, encoding="utf-8")
    python.chmod(0o755)
    (home / name / "installed.json").write_text("{}", encoding="utf-8")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A six-segment episode, a fake Gemini SDK and fake engines; assembling is stubbed, so no ffmpeg is needed."""
    home = tmp_path / "home"
    stub = tmp_path / "stub"
    (stub / "google" / "genai").mkdir(parents=True)
    (stub / "google" / "__init__.py").write_text("", encoding="utf-8")
    (stub / "google" / "genai" / "__init__.py").write_text(STUB_GENAI, encoding="utf-8")
    (stub / "google" / "genai" / "types.py").write_text("def __getattr__(name):\n    return lambda *a, **k: None\n",
                                                        encoding="utf-8")
    seen = tmp_path / "seen"
    seen.mkdir()
    fake_engine(home, "gemini", SHIM, STUB=str(stub), SEEN=str(seen))
    for name in ("kokoro", "bluetts"):
        fake_engine(home, name, SILENT, LOG=str(tmp_path / name))
    monkeypatch.setenv("AW_PODCAST_HOME", str(home))
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    monkeypatch.setenv("GEMINI_STUB_LOG", str(tmp_path / "calls"))
    monkeypatch.setattr(assemble, "require_ffmpeg", lambda: None)
    spoken = []

    def fake_assemble(rendered, episode, th, out_mp3, headroom_db=None):
        spoken.extend(rendered)
        out_mp3.write_bytes(b"")  # the renderer publishes the file it is given
        return {"chapters": [], "seconds": 1.0, "peakDbtp": None, "lufs": None, "encodes": 1, "warnings": []}

    monkeypatch.setattr(assemble, "assemble", fake_assemble)
    episode = json.loads((ROOT / "tests" / "fixtures" / "podcast" / "episode-en.json").read_text(encoding="utf-8"))
    turn = episode["segments"][0]["turns"][0]
    episode["segments"] = [{"id": "s%d" % i, "title": "Segment %d" % i, "turns": [dict(turn, id="t%d" % i)]}
                           for i in range(6)]
    (tmp_path / "ep.json").write_text(json.dumps(episode), encoding="utf-8")

    class World:
        parts = spoken

        def run(self, error, fallback="kokoro"):
            monkeypatch.setenv("GEMINI_STUB_ERROR", json.dumps(error))
            return render.main([str(tmp_path / "ep.json"), "--backend", "gemini", "--fallback", fallback,
                                "--out", str(tmp_path / "o"), "--gemini-tier", "free"])

        def count(self, name="calls"):
            path = tmp_path / name
            return len(path.read_text()) if path.exists() else 0

        def seen(self, name):
            return (seen / name).read_text(encoding="utf-8")

    return World()


def assert_no_raw_error(err):
    assert "{" not in err and "INVALID_ARGUMENT" not in err and "Traceback" not in err and KEY not in err


@posix
def test_a_bad_key_is_tried_once_and_the_fallback_speaks_every_part(world, capsys):
    assert world.run(BAD_KEY) == 0
    err = capsys.readouterr().err
    assert world.count() == 1
    assert len(world.parts) == 6 and world.count("kokoro") == 6
    assert_no_raw_error(err)
    assert err.count(KEY_SENTENCE) == 1 and "/academic-writer:setup" in err and "for the rest" in err
    assert "Gemini failed" not in err


@posix
def test_a_bad_key_with_no_fallback_stops_after_one_call(world, capsys):
    assert world.run(BAD_KEY, fallback="none") == 1
    err = capsys.readouterr().err
    assert world.count() == 1 and world.parts == []
    assert_no_raw_error(err)
    assert err.count(KEY_SENTENCE) == 1 and "/academic-writer:setup" in err and "--fallback" in err


@posix
def test_a_bad_key_with_a_fallback_that_is_not_installed_says_what_to_do(world, tmp_path, capsys):
    shutil.rmtree(str(tmp_path / "home" / "kokoro"))
    assert world.run(BAD_KEY) == 1
    err = capsys.readouterr().err
    assert world.count() == 1
    assert_no_raw_error(err)
    assert KEY_SENTENCE in err and "/academic-writer:setup" in err and "not installed" in err


@posix
@pytest.mark.parametrize("error", [body(500, "INTERNAL", "An internal error. {secret}"),
                                   body(429, "RESOURCE_EXHAUSTED", "Quota exceeded.")], ids=["500", "quota"])
def test_other_errors_keep_one_retry_for_each_part(world, capsys, error):
    assert world.run(error) == 0
    assert world.count() == 12 and world.count("kokoro") == 6
    assert_no_raw_error(capsys.readouterr().err)


@posix
def test_the_key_is_in_no_job_or_result_file(world, capsys):
    # an error whose text holds the key and a URL with it
    world.run(body(500, "INTERNAL", "bad call https://x/y?key=%s" % KEY), fallback="none")
    assert json.loads(world.seen("env.json")) == ["GOOGLE_API_KEY"]  # the worker was given it
    assert KEY not in world.seen("job.json") and KEY not in world.seen("result.json")
    assert KEY not in capsys.readouterr().err


@posix
def test_a_worker_that_dies_without_a_result_prints_no_traceback_line(world, tmp_path, capsys):
    shutil.rmtree(str(tmp_path / "home" / "gemini"))
    fake_engine(tmp_path / "home", "gemini", "raise ModuleNotFoundError(\"No module named 'google'\")\n")
    assert world.run(BAD_KEY, fallback="none") == 1
    err = capsys.readouterr().err
    assert "Error" not in err and "No module" not in err and "stopped unexpectedly" in err


# ---------------------------------------------------------------- the key and other programs

def test_only_the_gemini_engine_keeps_the_key():
    kept = [n for n in ("gemini", "bluetts", "edge", "kokoro") if backends.get(n, THRESHOLDS, "en").needs_key]
    assert kept == ["gemini"]


@posix
def test_an_ffmpeg_child_does_not_get_the_key(tmp_path, monkeypatch):
    ffmpeg = tmp_path / "ffmpeg"
    ffmpeg.write_text("#!/bin/sh\nenv 1>&2\n", encoding="utf-8")
    ffmpeg.chmod(0o755)
    monkeypatch.setenv("GOOGLE_API_KEY", KEY)
    monkeypatch.setenv("GEMINI_API_KEY", KEY)
    out = assemble._run_capture([str(ffmpeg)])
    assert "PATH=" in out and KEY not in out


# ---------------------------------------------------------------- audio

def riff(rate, samples, size=None, tail=b""):
    data = array("h", samples)
    if sys.byteorder == "big":
        data.byteswap()
    pcm = data.tobytes() + tail
    fmt = struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16)
    size = len(pcm) if size is None else size
    return b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + fmt + b"data" + struct.pack("<I", size) + pcm


def samples_of(pcm):
    out = array("h")
    out.frombytes(pcm)
    if sys.byteorder == "big":
        out.byteswap()
    return list(out)


def test_mixed_rates_are_brought_to_one_rate():
    ramp = [i for i in range(16000)]
    rate, pcm = gemini_worker.audio_to_wav_parts([riff(16000, ramp), riff(24000, [7] * 24000)])
    got = samples_of(pcm)
    assert rate == 24000 and len(got) == 48000  # 1 s + 1 s
    assert all(abs(got[i] - min(i * 16000 / 24000.0, 15999)) <= 1 for i in range(0, 24000, 97))
    assert got[24000:] == [7] * 24000


def test_a_resampled_tone_keeps_its_pitch():
    tone = [int(10000 * math.sin(2 * math.pi * 200 * i / 16000.0)) for i in range(16000)]
    out = gemini_worker.resample(array("h", tone).tobytes(), 16000, 24000)
    got = array("h")
    got.frombytes(out)
    assert all(abs(got[i] - 10000 * math.sin(2 * math.pi * 200 * i / 24000.0)) < 60 for i in range(0, 23990, 53))


def test_raw_parts_split_in_the_middle_of_a_sample_are_joined_first():
    assert gemini_worker.audio_to_wav_parts([b"\x01\x02\x03", b"\x04\x05"]) == (24000, b"\x01\x02\x03\x04")


def test_a_zero_data_size_means_to_the_end_of_the_file():
    assert wcommon.parse_wav(riff(24000, [5] * 10, size=0))[2] == struct.pack("<10h", *[5] * 10)
    assert wcommon.parse_wav(riff(24000, []))[2] == b""
    with pytest.raises(wcommon.EngineError):
        gemini_worker.audio_to_wav_parts([riff(24000, [])])


def test_an_odd_trailing_byte_is_dropped():
    for size in (0, 0xFFFFFFFF, None):
        pcm = wcommon.parse_wav(riff(24000, [5] * 4, size=size, tail=b"\x09"))[2]
        assert pcm == struct.pack("<4h", 5, 5, 5, 5)
