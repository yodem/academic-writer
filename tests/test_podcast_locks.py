"""The voice engines install from hash-checked lists, check every model file, and never break a working
engine. No engine is installed and no network is used: pip and the downloads are faked."""
from __future__ import annotations

import errno
import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PODCAST = ROOT / "src" / "scripts" / "podcast"
sys.path.insert(0, str(PODCAST))

import install  # noqa: E402

PINS = json.loads((PODCAST / "PINNED.json").read_text(encoding="utf-8"))
ENGINES = ["gemini", "bluetts", "edge", "kokoro"]
LOCKED = [PINS["build"]] + [PINS["engines"][e] for e in ENGINES] if "build" in PINS else []
HEX = re.compile(r"^[0-9a-f]{64}$")


def requirements(text):
    """The logical requirement lines of a lock file."""
    joined = re.sub(r"\\\r?\n", " ", text)
    return [ln.strip() for ln in joined.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def lock_text(pin):
    return (PODCAST / pin["requirements"]).read_text(encoding="utf-8")


def normal(name):
    return re.sub(r"[-_.]+", "-", name).lower()


# ------------------------------------------------------------------ the lock files

@pytest.mark.parametrize("name", ["build"] + ENGINES)
def test_every_requirement_is_pinned_and_hashed(name):
    pin = PINS["build"] if name == "build" else PINS["engines"][name]
    assert pin["requirements"] == "requirements-%s.txt" % name
    lines = requirements(lock_text(pin))
    assert lines
    for line in lines:
        assert re.match(r"^[A-Za-z0-9_.-]+==[^\s;]+(\s|;)", line), line
        assert re.search(r"--hash=sha256:[0-9a-f]{64}", line), line


@pytest.mark.parametrize("name", ["build"] + ENGINES)
def test_the_lock_matches_its_pinned_sha256(name):
    pin = PINS["build"] if name == "build" else PINS["engines"][name]
    data = (PODCAST / pin["requirements"]).read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(data).hexdigest() == pin["requirements_sha256"]
    assert install.check_lock(pin) == install.HERE / pin["requirements"]


@pytest.mark.parametrize("name", ENGINES)
def test_the_lock_holds_the_packages_and_was_made_for_the_lowest_python(name):
    pin = PINS["engines"][name]
    locked = {normal(re.match(r"^([A-Za-z0-9_.-]+==[^\s;]+)", ln).group(1)) for ln in requirements(lock_text(pin))}
    for spec in pin["packages"]:
        assert normal(spec) in locked, spec
    lowest = pin["requires_python"].split(",")[0]
    assert lowest.startswith(">=") and "--python-version %s " % lowest[2:] in lock_text(pin)


def test_the_build_tools_lock_has_the_tools_docopt_needs():
    names = {ln.split("==")[0] for ln in requirements(lock_text(PINS["build"]))}
    assert {"setuptools", "wheel"} <= names


def test_kokoro_needs_python_312():
    assert PINS["engines"]["kokoro"]["requires_python"] == ">=3.12,<3.14"


def test_every_downloaded_file_has_a_pinned_sha256():
    bt = PINS["engines"]["bluetts"]
    assert HEX.match(bt["tarball_sha256"])
    files = bt["model"]["files"]
    for f in files:
        assert HEX.match(f["sha256"]), f["path"]
        assert f["size"] > 0
        assert any(fnmatch.fnmatch(f["path"], p) for p in bt["model"]["allow_patterns"]), f["path"]
        assert not f["path"].startswith("/") and ".." not in f["path"].split("/")
    assert 2.0e9 < sum(f["size"] for f in files) < 2.5e9
    assert {"onnx/tts.json", "frontend/renikud/model.onnx"} <= {f["path"] for f in files}
    for f in PINS["engines"]["kokoro"]["files"]:
        assert HEX.match(f["sha256"]), f["name"]


def test_the_author_is_told_the_true_model_size(tmp_path):
    steps = " ".join(install.plan("bluetts", tmp_path, PINS))
    assert "about 2 GB" in steps and "few hundred" not in steps
    for path in (PODCAST / "install.py", ROOT / "src" / "skills" / "write" / "phases" / "podcast.md"):
        assert "few hundred MB" not in path.read_text(encoding="utf-8")
    assert "about 2 GB" in (ROOT / "src" / "skills" / "write" / "phases" / "podcast.md").read_text(encoding="utf-8")


# ------------------------------------------------------------------ a fake internet and a fake pip

def sha(data):
    return hashlib.sha256(data).hexdigest()


def tarball(text):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("BlueTTS-abc/src/blue.py")
        info.size = len(text)
        tf.addfile(info, io.BytesIO(text))
    return buf.getvalue()


class World:
    """A home folder, pins for tiny files, and stand-ins for pip and the download server."""

    def __init__(self, monkeypatch, tmp_path):
        self.home = tmp_path / "home"
        self.pins = json.loads(json.dumps(PINS))
        self.commands = []
        self.asked = []
        self.fail = None  # ("build" | "engine", exception or (returncode, stderr))
        self.web = {}
        self.publish("one")
        monkeypatch.setattr(install, "find_python", lambda spec, probe=None: ["python3.12"])
        monkeypatch.setattr(install, "host_of", lambda cmd: ("Linux", "x86_64", ""))
        monkeypatch.setattr(install.procs, "run", self.run)
        monkeypatch.setattr(install.urllib.request, "urlopen", self.urlopen)

    def publish(self, version):
        """Pin a new set of files, as a plugin update would."""
        bt = self.pins["engines"]["bluetts"]
        code = tarball(("code " + version).encode())
        bt["tarball_url"] = "https://example.invalid/%s.tar.gz" % version
        bt["tarball_sha256"] = sha(code)
        self.web[bt["tarball_url"]] = code
        files = {"onnx/a.onnx": ("model " + version).encode(), "voices/same.json": b"the same in every version"}
        model = bt["model"]
        model["files"] = [{"path": p, "size": len(d), "sha256": sha(d)} for p, d in sorted(files.items())]
        for path, data in files.items():
            self.web[self.model_url(path)] = data
        for f in self.pins["engines"]["kokoro"]["files"]:
            data = (f["name"] + version).encode()
            f["url"], f["sha256"] = "https://example.invalid/%s-%s" % (version, f["name"]), sha(data)
            self.web[f["url"]] = data

    def model_url(self, path):
        model = self.pins["engines"]["bluetts"]["model"]
        return "https://huggingface.co/%s/resolve/%s/%s" % (model["repo"], model["revision"], path)

    def urlopen(self, url, timeout=None):
        self.asked.append(url)
        data = self.web[url]
        if isinstance(data, BaseException):
            raise data
        return io.BytesIO(data)

    def run(self, cmd, env=None, total_s=None, **kw):
        self.commands.append(list(cmd))
        code, err = 0, ""
        if "venv" in cmd:
            venv = Path(cmd[-1])
            py = install.wcommon.venv_python(venv)
            py.parent.mkdir(parents=True, exist_ok=True)
            py.write_text("python %d" % len(self.commands), encoding="utf-8")
        elif "pip" in cmd:
            step = "build" if cmd[-1].endswith("requirements-build.txt") else "engine"
            if self.fail and self.fail[0] == step:
                if isinstance(self.fail[1], BaseException):
                    raise self.fail[1]
                code, err = self.fail[1]
        return subprocess.CompletedProcess(cmd, code, "", err)

    def install(self, engine):
        install.install(engine, self.home, self.pins)

    def snapshot(self, engine):
        """Every file of an installed engine, without its caches."""
        eh = self.home / engine
        out = {}
        for path in sorted(eh.rglob("*")):
            rel = path.relative_to(eh).as_posix()
            if path.is_file() and rel.split("/")[0] not in ("pip-cache", "hf", "downloads"):
                out[rel] = path.read_bytes()
        return out


@pytest.fixture
def world(monkeypatch, tmp_path):
    return World(monkeypatch, tmp_path)


@pytest.mark.parametrize("engine", ENGINES)
def test_pip_installs_the_build_tools_first_and_only_with_hashes(world, engine):
    world.install(engine)
    pips = [c for c in world.commands if "pip" in c]
    assert [Path(c[-1]).name for c in pips] == ["requirements-build.txt", "requirements-%s.txt" % engine]
    for c in pips:
        assert "--require-hashes" in c and c[-2] == "-r"
        assert not any("==" in part for part in c)
    assert "--no-build-isolation" not in pips[0] and "--no-build-isolation" in pips[1]
    eh = world.home / engine
    assert json.loads((eh / "installed.json").read_text(encoding="utf-8"))["lock_sha256"] == \
        world.pins["engines"][engine]["requirements_sha256"]
    assert install.wcommon.venv_python(eh / "venv").is_file()
    assert not list((world.home / ".new").rglob("*.json"))


@pytest.mark.parametrize("which", ["build", "engine"])
@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_a_changed_or_missing_lock_is_refused_before_pip(world, monkeypatch, tmp_path, which, damage):
    folder = tmp_path / "locks"
    folder.mkdir()
    for pin in LOCKED:
        shutil.copy(str(PODCAST / pin["requirements"]), str(folder))
    target = folder / ("requirements-%s.txt" % ("build" if which == "build" else "edge"))
    if damage == "changed":
        target.write_text(target.read_text(encoding="utf-8") + "evil==1.0\n", encoding="utf-8")
    else:
        target.unlink()
    monkeypatch.setattr(install, "HERE", folder)
    with pytest.raises(install.InstallError, match="install list"):
        world.install("edge")
    assert world.commands == [] and not world.home.exists()


def test_a_lock_with_windows_line_endings_is_still_accepted(monkeypatch, tmp_path):
    pin = PINS["engines"]["edge"]
    data = (PODCAST / pin["requirements"]).read_bytes().replace(b"\r\n", b"\n")
    (tmp_path / pin["requirements"]).write_bytes(data.replace(b"\n", b"\r\n"))
    monkeypatch.setattr(install, "HERE", tmp_path)
    assert install.check_lock(pin).name == pin["requirements"]


# ------------------------------------------------------------------ model and voice files

@pytest.mark.parametrize("engine", ["bluetts", "kokoro"])
@pytest.mark.parametrize("bad", ["other bytes", "cut short"])
def test_a_file_that_does_not_match_is_refused_and_removed(world, engine, bad):
    if engine == "bluetts":
        url = world.model_url("onnx/a.onnx")
    else:
        url = world.pins["engines"]["kokoro"]["files"][0]["url"]
    world.web[url] = b"wrong" if bad == "other bytes" else world.web[url][:3]
    with pytest.raises(install.InstallError, match="does not match the pinned checksum"):
        world.install(engine)
    name = url.rsplit("/", 1)[1]
    assert not [p for p in world.home.rglob("*") if p.name in (name, name + ".part", "a.onnx", "a.onnx.part")]
    assert not (world.home / engine / "installed.json").exists()


def test_a_stopped_download_leaves_no_part_file_and_a_retry_keeps_what_was_checked(world):
    url = world.model_url("voices/same.json")
    good = world.web[url]
    world.web[url] = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        world.install("bluetts")
    assert not list(world.home.rglob("*.part"))
    world.web[url] = good
    world.asked.clear()
    world.install("bluetts")
    assert world.model_url("onnx/a.onnx") not in world.asked, "a checked file is not fetched twice"
    assert (world.home / "bluetts" / "model" / "voices" / "same.json").read_bytes() == good


def test_a_reinstall_reuses_the_files_that_have_not_changed(world):
    world.install("bluetts")
    world.publish("two")
    world.asked.clear()
    world.install("bluetts")
    eh = world.home / "bluetts"
    assert (eh / "model" / "onnx" / "a.onnx").read_bytes() == b"model two"
    assert (eh / "repo" / "src" / "blue.py").read_bytes() == b"code two"
    assert world.model_url("voices/same.json") not in world.asked
    assert not list(eh.glob("*.old"))


# ------------------------------------------------------------------ the engine that worked stays

def full_disk():
    return OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("engine,fault", [
    ("bluetts", ("build", (1, "boom"))),
    ("bluetts", ("engine", (1, "boom"))),
    ("bluetts", ("engine", KeyboardInterrupt())),
    ("bluetts", ("engine", install.procs.Stopped(15))),
    ("bluetts", "download"),
    ("kokoro", ("engine", (1, "boom"))),
    ("kokoro", "download"),
])
def test_a_failed_or_stopped_install_leaves_the_old_engine_as_it_was(world, engine, fault):
    world.install(engine)
    before = world.snapshot(engine)
    world.publish("two")
    if fault == "download":
        if engine == "bluetts":
            world.web[world.model_url("onnx/a.onnx")] = b"wrong"
        else:
            world.web[world.pins["engines"]["kokoro"]["files"][1]["url"]] = b"wrong"
    else:
        world.fail = fault
    with pytest.raises((install.InstallError, KeyboardInterrupt, install.procs.Stopped)):
        world.install(engine)
    assert world.snapshot(engine) == before


@pytest.mark.parametrize("broken", ["venv", "repo", "model", "installed.json"])
@pytest.mark.parametrize("error", [PermissionError(13, "in use"), KeyboardInterrupt()])
def test_a_swap_that_fails_puts_the_old_engine_back(world, monkeypatch, broken, error):
    world.install("bluetts")
    before = world.snapshot("bluetts")
    world.publish("two")
    real = os.replace

    def replace(src, dst):
        if Path(src).parent.parent.name == ".new" and Path(src).name == broken:
            raise error
        real(src, dst)

    monkeypatch.setattr(install.os, "replace", replace)
    with pytest.raises((install.InstallError, KeyboardInterrupt)):
        world.install("bluetts")
    assert world.snapshot("bluetts") == before


def test_a_swap_cut_off_by_a_crash_is_undone_by_the_next_run(world):
    world.install("bluetts")
    before = world.snapshot("bluetts")
    eh, stage = world.home / "bluetts", world.home / ".new" / "bluetts"
    stage.mkdir(parents=True, exist_ok=True)
    (stage / "installed.json").write_text("{}", encoding="utf-8")  # not yet moved: the swap did not finish
    os.replace(str(eh / "venv"), str(eh / "venv.old"))
    os.replace(str(eh / "installed.json"), str(eh / "installed.json.old"))
    world.publish("two")
    world.fail = ("build", (1, "boom"))
    with pytest.raises(install.InstallError):
        world.install("bluetts")
    assert world.snapshot("bluetts") == before


@pytest.mark.parametrize("where", ["pip", "download"])
def test_a_full_disk_is_said_in_one_plain_sentence(world, where):
    if where == "pip":
        world.fail = ("engine", (1, "ERROR: Could not install: [Errno 28] No space left on device"))
    else:
        world.web[world.model_url("onnx/a.onnx")] = full_disk()
    with pytest.raises(install.InstallError) as got:
        world.install("bluetts")
    assert "filled up" in str(got.value) and "Errno" not in str(got.value)


def test_a_full_disk_outside_pip_is_not_a_traceback(world, monkeypatch):
    def nope(*a, **k):
        raise full_disk()

    monkeypatch.setattr(install, "extract_tarball", nope)
    with pytest.raises(install.InstallError, match="filled up"):
        world.install("bluetts")


def test_an_engine_installed_before_the_lock_lists_keeps_working(tmp_path, monkeypatch):
    eh = tmp_path / "edge"
    eh.mkdir()
    (eh / "installed.json").write_text(json.dumps({"engine": "edge", "packages": ["edge-tts==7.4.2"],
                                                   "pinned_schema": 1}), encoding="utf-8")
    monkeypatch.setenv("AW_PODCAST_HOME", str(tmp_path))
    assert install.wcommon.is_installed("edge")


# ------------------------------------------------------------------ machines an engine cannot run on

INTEL = ("Darwin", "x86_64", "14.6")
OLD_MAC = ("Darwin", "arm64", "13.6.1")
WIN_ARM = ("Windows", "ARM64", "")
FINE = [("Darwin", "arm64", "14.0"), ("Linux", "x86_64", ""), ("Linux", "aarch64", ""), ("Windows", "AMD64", "")]


@pytest.mark.parametrize("engine,host,words", [
    ("gemini", INTEL, "Intel"), ("bluetts", INTEL, "Intel"), ("kokoro", INTEL, "Intel"), ("edge", INTEL, None),
    ("gemini", OLD_MAC, None), ("edge", OLD_MAC, None),
    ("bluetts", OLD_MAC, "macOS 14"), ("kokoro", OLD_MAC, "macOS 14"),
    ("bluetts", WIN_ARM, "ARM"), ("kokoro", WIN_ARM, None), ("gemini", WIN_ARM, None), ("edge", WIN_ARM, None),
] + [(e, h, None) for e in ENGINES for h in FINE])
def test_platform_messages(engine, host, words):
    msg = install.refusal(PINS["engines"][engine], host)
    if words is None:
        assert msg is None
    else:
        assert words in msg and PINS["engines"][engine]["label"] in msg and "\n" not in msg


@pytest.mark.parametrize("flags", [[], ["--yes"], ["--dry-run"]])
def test_the_machine_is_checked_before_anything_is_asked_or_downloaded(world, monkeypatch, capsys, flags):
    monkeypatch.setattr(install, "host_of", lambda cmd: INTEL)
    monkeypatch.setenv("AW_PODCAST_HOME", str(world.home))
    assert install.main(["kokoro"] + flags) == 1
    out = capsys.readouterr()
    assert "Intel" in out.err and "About to install" not in out.out
    assert world.commands == [] and world.asked == [] and not world.home.exists()


def test_the_host_is_read_from_the_chosen_python():
    system, machine, _ = install.host_of([sys.executable])
    assert system and machine


# ------------------------------------------------------------------ no bytecode in the plugin folder

@pytest.mark.parametrize("how", ["script", "import"])
def test_install_leaves_no_bytecode_behind(tmp_path, how):
    copy = tmp_path / "plugin" / "scripts" / "podcast"
    shutil.copytree(str(PODCAST), str(copy), ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(str(ROOT / "src" / "thresholds.json"), str(tmp_path / "plugin"))
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONDONTWRITEBYTECODE", "PYTHONPYCACHEPREFIX")}
    env["AW_PODCAST_HOME"] = str(tmp_path / "voices")
    if how == "script":
        cmd = [sys.executable, str(copy / "install.py"), "--list"]
    else:
        cmd = [sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); import install", str(copy)]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    written = [p.name.split(".")[0] for p in copy.rglob("*.pyc")]
    # an import writes the imported module's own bytecode before its first line runs; nothing after it may
    assert written == ([] if how == "script" else ["install"])


# ------------------------------------------------------------------ one install at a time

HOLD = """
import sys, time
sys.path.insert(0, sys.argv[1])
import install
with install.Lock(install.Path(sys.argv[2])):
    print("held", flush=True)
    time.sleep(60)
"""


def test_a_long_healthy_install_keeps_its_lock_however_long_it_takes(tmp_path):
    path = tmp_path / ".edge.lock"
    holder = subprocess.Popen([sys.executable, "-c", HOLD, str(PODCAST), str(path)], stdout=subprocess.PIPE,
                              text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        long_ago = time.time() - 30 * 24 * 3600
        os.utime(str(path), (long_ago, long_ago))
        with pytest.raises(install.InstallError, match="already running"):
            with install.Lock(path):
                pass
    finally:
        holder.kill()  # our own child
        holder.wait()
        holder.stdout.close()
    with install.Lock(path):  # a killed install leaves nothing to clear away
        pass


def test_leftover_old_files_that_cannot_be_deleted_stop_the_install_before_anything_moves(world, monkeypatch):
    world.install("bluetts")
    before = world.snapshot("bluetts")
    stuck = world.home / "bluetts" / "venv.old"
    stuck.mkdir()
    (stuck / "locked").write_text("in use", encoding="utf-8")
    real = install.remove
    monkeypatch.setattr(install, "remove", lambda p: None if Path(p) == stuck else real(p))
    world.publish("two")
    world.commands.clear()
    for _ in range(2):
        with pytest.raises(install.InstallError, match="venv.old"):
            world.install("bluetts")
    assert world.commands == []
    after = world.snapshot("bluetts")
    assert after.pop("venv.old/locked") == b"in use"
    assert after == before


def test_an_engine_cut_off_mid_swap_does_not_read_as_installed(world, monkeypatch):
    world.install("bluetts")
    world.publish("two")
    real, seen = os.replace, []

    def replace(src, dst):
        if Path(dst).name in ("venv", "repo", "model", "venv.old", "repo.old", "model.old"):
            seen.append((world.home / "bluetts" / "installed.json").exists())
        real(src, dst)

    monkeypatch.setattr(install.os, "replace", replace)
    world.install("bluetts")
    assert seen and not any(seen)


# ------------------------------------------------------------------ drives without file locks

@pytest.mark.skipif(os.name == "nt", reason="POSIX locks")
@pytest.mark.parametrize("code", ["ENOTSUP", "ENOLCK", "EINVAL", "EWOULDBLOCK", "EACCES"])
def test_only_a_lock_really_held_stops_a_second_install(tmp_path, monkeypatch, capsys, code):
    import fcntl

    def refuse(*args):
        raise OSError(getattr(errno, code), "refused")
    monkeypatch.setattr(fcntl, "flock", refuse)
    if code in ("EWOULDBLOCK", "EACCES"):
        with pytest.raises(install.InstallError, match="already running"):
            with install.Lock(tmp_path / "lock"):
                pass
    else:
        with install.Lock(tmp_path / "lock"):
            pass
        assert capsys.readouterr().err.count("\n") == 1
