"""The podcast runner (workers/procs.py): time limits, stopping whole process trees, progress, and what the
callers do with a timeout. Workers are small fake scripts; no engine, no network."""
import copy
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
RENDER = PODCAST / "render.py"
THRESHOLDS = json.loads((ROOT / "src" / "thresholds.json").read_text(encoding="utf-8"))["podcast"]
FIX = ROOT / "tests" / "fixtures" / "podcast"

sys.path.insert(0, str(PODCAST))
sys.path.insert(0, str(PODCAST / "workers"))
import assemble  # noqa: E402
import backends  # noqa: E402
import install  # noqa: E402
import locate  # noqa: E402
import edge_worker  # noqa: E402
import kokoro_worker  # noqa: E402
import procs  # noqa: E402
import render  # noqa: E402
from backends import BackendError  # noqa: E402

posix = pytest.mark.skipif(os.name == "nt", reason="POSIX process groups and signals")
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")

HOSTS = {"A": {"name": "Maya", "role": "host", "gender": "female"},
         "B": {"name": "Daniel", "role": "guest", "gender": "male"}}
TURNS = [{"speaker": "A", "text": "one two three"}, {"speaker": "B", "text": "four five"}]

# A worker that starts a child which ignores SIGTERM, records both process ids and hangs.
HANG = r'''
import json, os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c",
    "import signal,sys,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print(flush=True); time.sleep(60)"],
    stdout=subprocess.PIPE)
child.stdout.readline()
with open(PIDS + ".tmp", "w") as fh:
    fh.write("%d %d" % (os.getpid(), child.pid))
os.replace(PIDS + ".tmp", PIDS)
time.sleep(60)
'''

# A worker that reports each line, taking DELAY seconds over it, then writes silence and its result.
SPEAK = r'''
import json, sys, time, wave
job = json.load(open(sys.argv[2], encoding="utf-8"))
n = len(job["turns"])
for i in range(n):
    time.sleep(DELAY)
    if job.get("progress"):
        with open(job["progress"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"done": i + 1, "total": n}) + "\n")
time.sleep(DELAY)
with wave.open(job["out"], "wb") as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(24000)
    # a 1 kHz tone: pure silence has no peak to measure, and a finished episode needs one
    w.writeframes((b"\x00\x08" * 12 + b"\x00\xf8" * 12) * (100 * n))
json.dump({"durationsMs": [100] * n}, open(job["result"], "w"))
'''


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:
        return Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return True


def wait_for(check, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return check()


def assert_all_dead(pid_file):
    pids = [int(p) for p in pid_file.read_text().split()]
    assert len(pids) == 2
    assert wait_for(lambda: not any(alive(p) for p in pids)), "still running: %s" % [p for p in pids if alive(p)]


@pytest.fixture
def pid_file(tmp_path):
    """Where a fake worker records its ids; anything it left running is stopped afterwards."""
    path = tmp_path / "pids"
    yield path
    if path.exists():
        for pid in (int(p) for p in path.read_text().split()):
            if alive(pid):
                os.kill(pid, signal.SIGKILL)


@pytest.fixture(autouse=True)
def engine_home(tmp_path, monkeypatch):
    monkeypatch.setenv("AW_PODCAST_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def fake_engine(home, name, script, **constants):
    """An installed engine whose venv python is a script; it ignores the worker path it is given."""
    python = home / name / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    head = "#!%s\n" % sys.executable + "".join("%s = %r\n" % kv for kv in constants.items())
    python.write_text(head + script, encoding="utf-8")
    python.chmod(0o755)
    (home / name / "installed.json").write_text("{}", encoding="utf-8")


def small(**timeouts):
    """The bundled podcast settings with quick limits."""
    th = copy.deepcopy(THRESHOLDS)
    th["timeouts"].update({"graceSeconds": 0.3, "pollSeconds": 0.02})
    th["timeouts"].update(timeouts)
    return th


def py(code):
    return [sys.executable, "-c", code]


# ---------------------------------------------------------------- the runner

@posix
def test_grandchild_holding_stdout_cannot_hang_the_runner(pid_file):
    code = ("import os,subprocess,sys; c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
            "open(%r, 'w').write(str(c.pid)); print('done', flush=True)" % str(pid_file))
    started = time.monotonic()
    done = procs.run(py(code), total_s=30)
    assert time.monotonic() - started < 10
    assert done.returncode == 0 and done.stdout.strip() == "done"
    assert alive(int(pid_file.read_text()))  # it did hold the output open


@posix
def test_a_helper_left_by_a_program_that_crashed_is_killed(pid_file):
    code = ("import subprocess,sys; c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
            "open(%r, 'w').write(str(c.pid)); sys.exit(1)" % str(pid_file))
    assert procs.run(py(code), total_s=30).returncode == 1
    assert wait_for(lambda: not alive(int(pid_file.read_text())))


@posix
def test_slow_but_progressing_worker_outlives_the_no_progress_limit(tmp_path):
    progress = tmp_path / "p"
    code = ("import time\nfor i in range(10):\n    open(%r, 'a').write('{\"done\": %%d, \"total\": 10}\\n' %% i)\n"
            "    time.sleep(0.25)\n" % str(progress))
    seen = []
    done = procs.run(py(code), total_s=30, start_s=10, stall_s=1.5, progress_file=str(progress),
                     on_progress=lambda rec, secs: seen.append(rec),
                     settings=procs.limits(small(progressSeconds=0.3)))
    assert done.returncode == 0
    assert any(rec and rec["total"] == 10 for rec in seen)


def test_total_limit_stops_a_worker_that_keeps_reporting(tmp_path):
    progress = tmp_path / "p"
    code = ("import time\nwhile True:\n    open(%r, 'a').write('{\"done\": 1, \"total\": 9}\\n')\n"
            "    time.sleep(0.05)\n" % str(progress))
    with pytest.raises(procs.ProcTimeout) as got:
        procs.run(py(code), total_s=1.0, start_s=30, stall_s=30, progress_file=str(progress))
    assert got.value.kind == "total"


def test_start_and_no_progress_limits(tmp_path):
    progress = tmp_path / "p"
    quiet = "import time; time.sleep(30)"
    with pytest.raises(procs.ProcTimeout) as got:
        procs.run(py(quiet), total_s=30, start_s=0.5, stall_s=20, progress_file=str(progress))
    assert got.value.kind == "stalled" and got.value.seconds == 0.5
    once = "import time; open(%r, 'a').write('{}\\n'); time.sleep(30)" % str(progress)
    with pytest.raises(procs.ProcTimeout) as got:
        procs.run(py(once), total_s=30, start_s=20, stall_s=0.5, progress_file=str(progress))
    assert got.value.kind == "stalled" and got.value.seconds == 0.5


def test_key_variables_are_absent_from_children_by_default(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    code = "import os; print(sorted(k for k in ('GOOGLE_API_KEY', 'GEMINI_API_KEY') if k in os.environ))"
    assert procs.run(py(code), total_s=30).stdout.strip() == "[]"
    assert procs.run(py(code), total_s=30, env=dict(os.environ)).stdout.strip() == "[]"
    assert "GOOGLE_API_KEY" in procs.run(py(code), total_s=30, keys=True).stdout


def test_check_raises_with_the_error_output():
    with pytest.raises(procs.ProcFailed) as got:
        procs.run(py("import sys; sys.stderr.write('boom'); sys.exit(3)"), total_s=30, check=True)
    assert got.value.returncode == 3 and "boom" in got.value.stderr


@posix
def test_without_its_own_group_the_child_stays_in_ours():
    done = procs.run(py("import os; print(os.getpgrp())"), total_s=30, own_group=False)
    assert int(done.stdout) == os.getpgrp()
    with pytest.raises(procs.ProcTimeout):
        procs.run(py("import time; time.sleep(30)"), total_s=0.5, own_group=False)


def test_windows_kills_the_tree_with_taskkill(monkeypatch):
    calls, made = [], {}

    class Proc:
        pid = 4321

        def __init__(self, cmd, **kw):
            made.update(kw)
            self.code = None

        def poll(self):
            return self.code

        def wait(self, timeout=None):
            self.code = 1
            return 1

        def kill(self):
            self.code = 1

    monkeypatch.setattr(procs, "WINDOWS", True)
    monkeypatch.setattr(procs.subprocess, "Popen", Proc)
    monkeypatch.setattr(procs.subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    with pytest.raises(procs.ProcTimeout):
        procs.run(["worker"], total_s=0.1)
    assert calls == [["taskkill", "/T", "/F", "/PID", "4321"]]
    assert made["creationflags"] and "start_new_session" not in made


def test_only_the_runner_starts_processes():
    pattern = re.compile(r"subprocess\.(run|Popen|call|check_output)")
    users = [p.name for p in PODCAST.rglob("*.py") if pattern.search(p.read_text(encoding="utf-8"))]
    assert users == ["procs.py"]


# ---------------------------------------------------------------- limits

def test_total_limit_grows_with_the_words_and_retries():
    short = [{"text": "word " * 10}]
    long = [{"text": "word " * 10}] * 30 + [{"text": "word " * 90}]
    kokoro = backends.get("kokoro", THRESHOLDS, "en")
    edge = backends.get("edge", THRESHOLDS, "en")
    assert kokoro.limits(long)["total_s"] > kokoro.limits(short)["total_s"]
    assert kokoro.limits(long)["stall_s"] > kokoro.limits(short)["stall_s"]
    # at least five times the pilot rate: 3000 words took 14 minutes (Kokoro) and 25 minutes (Edge)
    episode = [{"text": "word " * 60}] * 50
    assert kokoro.limits(episode)["total_s"] >= 5 * 14 * 60
    cfg = THRESHOLDS["engines"]["edge"]
    waits = 50 * (cfg["attempts"] - 1) * cfg["retrySeconds"]
    assert edge.limits(episode)["total_s"] >= 5 * 25 * 60 + waits
    gemini = backends.get("gemini", THRESHOLDS, "en").limits(long)
    assert gemini["total_s"] == THRESHOLDS["timeouts"]["geminiSeconds"] and not gemini.get("stall_s")


def test_missing_timeouts_use_the_bundled_values():
    bundled = procs.limits()
    assert bundled == THRESHOLDS["timeouts"]
    assert procs.limits({}) == bundled
    assert procs.limits({"timeouts": {"stallSeconds": 1}}) == dict(bundled, stallSeconds=1)


# ---------------------------------------------------------------- what the real workers report

def records(path):
    return [json.loads(line)["done"] for line in path.read_text(encoding="utf-8").splitlines()]


def test_edge_worker_reports_lines_and_stays_alive_while_waiting(tmp_path, monkeypatch):
    def convert(mp3, wav, rate):
        edge_worker.wcommon.write_wav(wav, b"\x00\x00" * 240, rate)

    monkeypatch.setattr(edge_worker, "mp3_to_wav", convert)
    progress = tmp_path / "p"
    tries, sleeps, seen = [], [], []

    def speak(text, voice, path):
        tries.append(1)
        if len(tries) == 1:
            raise OSError("network")
        seen.append(records(progress))

    job = {"turns": [{"speaker": "A", "text": "hi"}], "voices": {"A": "v"}, "attempts": 3, "retry_seconds": 30,
           "heartbeat_seconds": 12, "sample_rate": 24000, "out": str(tmp_path / "o.wav"),
           "progress": str(progress)}
    edge_worker.synthesize(job, speak=speak, sleep=sleeps.append)
    assert sleeps == [12, 12, 6]
    assert seen == [[0, 0, 0, 0]]  # one record at the start, one after each slice of the wait
    assert records(progress)[-1] == 1


def test_kokoro_worker_reports_after_loading_and_after_each_line(tmp_path, monkeypatch):
    class Voice:
        def __init__(self, *paths):
            pass

        def create(self, text, **kw):
            return text, 24000

    monkeypatch.setitem(sys.modules, "kokoro_onnx", type("Stub", (), {"Kokoro": Voice}))
    monkeypatch.setattr(kokoro_worker, "to_pcm16", lambda samples: b"\x00\x00" * 240)
    progress = tmp_path / "p"
    job = {"turns": TURNS, "voices": {"A": "a", "B": "b"}, "speed": 1.0, "model_path": "m", "voices_path": "v",
           "out": str(tmp_path / "o.wav"), "progress": str(progress)}
    kokoro_worker.synthesize(job)
    assert records(progress) == [0, 1, 2]


# ---------------------------------------------------------------- the callers

def speak(tmp_path, th, fallback="kokoro"):
    g = backends.get("gemini", th, "en")
    return render.speak_chunk(g, TURNS, g.voices({"hosts": HOSTS}), str(tmp_path / "o.wav"), 24000,
                              {"hosts": HOSTS}, th, "en", {}, fallback=fallback)


@posix
def test_hung_worker_and_child_are_gone_and_the_fallback_speaks_the_part(tmp_path, engine_home, pid_file, capsys):
    fake_engine(engine_home, "gemini", HANG, PIDS=str(pid_file))
    fake_engine(engine_home, "kokoro", SPEAK, DELAY=0)
    got = speak(tmp_path, small(geminiSeconds=2))
    assert got == [100, 100] and got.fallback == "Kokoro"
    assert_all_dead(pid_file)
    assert "Gemini did not answer within 2 seconds" in capsys.readouterr().err
    assert not list(tmp_path.glob("o.wav.*"))


@posix
def test_stalled_local_engine_is_stopped_and_says_so(tmp_path, engine_home, pid_file):
    fake_engine(engine_home, "kokoro", HANG, PIDS=str(pid_file))
    b = backends.get("kokoro", small(startSeconds=2, localSecondsPerWord=0), "en")
    with pytest.raises(BackendError, match="stopped making progress for 2 seconds") as got:
        b.render_chunk(TURNS, b.voices({"hosts": HOSTS}), str(tmp_path / "o.wav"), 24000)
    assert got.value.timed_out
    assert_all_dead(pid_file)


@posix
def test_gemini_timeout_is_not_retried(tmp_path, engine_home):
    count = tmp_path / "count"
    fake_engine(engine_home, "gemini", "import time\nopen(COUNT, 'a').write('x')\ntime.sleep(30)\n",
                COUNT=str(count))
    with pytest.raises(render.RenderError) as got:
        speak(tmp_path, small(geminiSeconds=1), fallback="none")
    assert count.read_text() == "x"
    message = str(got.value)
    assert "did not answer within 1 second" in message and "fallback is off" in message


@posix
def test_elapsed_time_is_printed_while_gemini_works(tmp_path, engine_home, capsys):
    fake_engine(engine_home, "gemini", SPEAK.replace('job.get("progress")', "False"), DELAY=0.5)
    speak(tmp_path, small(progressSeconds=0.3))
    assert re.search(r"Gemini has been working on this part for \d+ seconds?", capsys.readouterr().err)


@posix
@needs_ffmpeg
def test_render_prints_part_and_line_progress_and_ends_with_json(tmp_path, engine_home, capsys):
    fake_engine(engine_home, "bluetts", SPEAK, DELAY=0.4)
    tpath = tmp_path / "th.json"
    tpath.write_text(json.dumps({"podcast": small(progressSeconds=0.3)}), encoding="utf-8")
    ep = json.loads((FIX / "episode-en.json").read_text(encoding="utf-8"))
    code = render.main([str(FIX / "episode-en.json"), "--backend", "bluetts", "--out", str(tmp_path / "o"),
                        "--thresholds", str(tpath)])
    cap = capsys.readouterr()
    assert code == 0, cap.err
    total = len(ep["segments"])
    assert "Part 1 of %d: %s" % (total, ep["segments"][0]["title"]) in cap.err
    assert re.search(r"line \d+ of \d+", cap.err)
    assert json.loads(cap.out.strip().splitlines()[-1])["backend"] == "bluetts"


@posix
@pytest.mark.parametrize("sig,code", [(signal.SIGINT if os.name != "nt" else 2, 130), (signal.SIGTERM, 143)])
def test_a_stopped_render_leaves_no_process_behind(tmp_path, engine_home, pid_file, sig, code):
    fake_engine(engine_home, "bluetts", HANG, PIDS=str(pid_file))
    bin_dir = tmp_path / "bin"  # render only checks that ffmpeg is there before it starts speaking
    bin_dir.mkdir()
    for name in ("ffmpeg", "ffprobe"):
        (bin_dir / name).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
    proc = subprocess.Popen([sys.executable, str(RENDER), str(FIX / "episode-en.json"), "--backend", "bluetts",
                             "--out", str(tmp_path / "o")], env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True,
                            # a background job starts with Ctrl-C ignored; stopping must still work
                            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN))
    try:
        assert wait_for(pid_file.exists, 20)
        proc.send_signal(sig)
        _out, err = proc.communicate(timeout=20)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    assert proc.returncode == code, err
    assert "Traceback" not in err and "Stopped" in err
    assert "(process %d)" % proc.pid in err
    assert_all_dead(pid_file)


def test_locate_timeout_is_a_plain_error_even_after_pages_were_read(monkeypatch):
    def slow(cmd, **kw):
        raise procs.ProcTimeout("total", 600)

    monkeypatch.setattr(locate.procs, "run", slow)
    source = locate.AwPages("s1", locate.argparse.Namespace(aw=None, run=None, project_dir=None, data_dir=None))
    source.worked = True
    with pytest.raises(locate.LocateError, match="took longer than 10 minutes"):
        source.fetch(3, 3)
    assert not source.absent


def test_locate_waits_longer_than_aw_gives_itself(monkeypatch):
    library = json.loads(procs.BUNDLED.read_text(encoding="utf-8"))["library"]["timeoutMs"]
    # the margin covers the one Trove title lookup aw may make after the read
    assert procs.limits()["awMarginSeconds"] * 1000 > library["primary"]
    assert locate.aw_limit_seconds() * 1000 > library["readTotal"] + library["primary"]
    given = []

    def fake(cmd, **kw):
        given.append(kw["total_s"])
        raise procs.ProcTimeout("total", kw["total_s"])

    monkeypatch.setattr(locate.procs, "run", fake)
    source = locate.AwPages("s1", locate.argparse.Namespace(aw=None, run=None, project_dir=None, data_dir=None))
    with pytest.raises(locate.LocateError):
        source.fetch(3, 3)
    assert given == [locate.aw_limit_seconds()]


@pytest.mark.parametrize("message", [
    "ERROR library: trove did not answer within 60000 ms",
    "ERROR library: reading s1 from Trove took too long: gave up after 3 minutes and 9 trove calls",
])
def test_locate_never_takes_an_aw_timeout_for_a_missing_page(monkeypatch, message):
    def gave_up(cmd, **kw):
        raise procs.ProcFailed(4, message + "\n")

    monkeypatch.setattr(locate.procs, "run", gave_up)
    source = locate.AwPages("s1", locate.argparse.Namespace(aw=None, run=None, project_dir=None, data_dir=None))
    source.worked = True
    with pytest.raises(locate.LocateError, match="took too long"):
        source.fetch(3, 3)
    assert not source.absent


def test_a_stuck_loudness_measurement_is_not_followed_by_an_encode(monkeypatch, tmp_path):
    def slow(cmd, **kw):
        raise procs.ProcTimeout("total", 600)

    monkeypatch.setattr(assemble.procs, "run", slow)
    with pytest.raises(assemble.AssembleError, match="ffmpeg took longer than 10 minutes"):
        assemble.loudnorm_filter(tmp_path / "j.wav", THRESHOLDS["loudness"], 24000)


def test_a_download_that_takes_too_long_is_stopped(monkeypatch, tmp_path):
    source = tmp_path / "file.bin"
    source.write_bytes(b"x" * 1000)
    monkeypatch.setattr(install.procs, "limits", lambda th=None: {"socketSeconds": 5, "downloadSeconds": -1})
    dest = tmp_path / "out" / "file.bin"
    with pytest.raises(install.InstallError, match="took too long"):
        install.download(source.as_uri(), dest, None)
    assert not list(dest.parent.iterdir())


def test_a_python_that_hangs_is_skipped(monkeypatch):
    def slow(cmd, **kw):
        raise procs.ProcTimeout("total", 20)

    monkeypatch.setattr(install.procs, "run", slow)
    assert install.probe_python(["python3"]) is None


# ---------------------------------------------------------------- progress and keys

@pytest.mark.parametrize("error", [BrokenPipeError(32, "pipe"), UnicodeEncodeError("ascii", "x", 0, 1, "no")])
def test_a_progress_message_that_cannot_be_shown_does_not_stop_the_program(error):
    calls = []

    def show(record, elapsed):
        calls.append(elapsed)
        raise error
    done = procs.run(py("import time; time.sleep(0.4)"), total_s=20, on_progress=show,
                     settings=dict(procs.limits(small()), progressSeconds=0.05))
    assert done.returncode == 0 and calls


def test_printing_and_reporting_progress_are_best_effort(tmp_path, monkeypatch):
    class Closed:
        def write(self, text):
            raise BrokenPipeError(32, "pipe")

        def flush(self):
            raise BrokenPipeError(32, "pipe")
    monkeypatch.setattr(sys, "stderr", Closed())
    procs.tell("Part 1 of 2")
    edge_worker.wcommon.report({"progress": str(tmp_path)}, 1, 2)  # a folder: it cannot be written


@pytest.mark.parametrize("name", ["CLAUDE_PLUGIN_OPTION_GOOGLE_API_KEY", "USER_CONFIG_GOOGLE_API_KEY"])
def test_the_plugin_option_names_of_the_key_are_removed_and_masked(monkeypatch, name):
    for other in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, "SECRET123")
    assert "SECRET123" not in procs.run(py("import os; print(dict(os.environ))"), total_s=20).stdout
    wcommon = edge_worker.wcommon
    assert wcommon.scrub("bad SECRET123") == "bad ***" and wcommon.google_api_key() == ""
