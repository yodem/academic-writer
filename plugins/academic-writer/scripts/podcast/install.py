#!/usr/bin/env python3
"""Install one podcast voice engine into its own folder under the plugin data folder.

Usage:
  install.py <engine> [--yes] [--dry-run] [--data-dir DIR]
  install.py --list
  install.py --help

Everything lands under <home>/<engine>/ (venv, model files, caches, installed.json), where <home> is
AW_PODCAST_HOME, else <CLAUDE_PLUGIN_DATA>/podcast (or --data-dir DIR/podcast). Nothing is written elsewhere.
Packages come from the hash-locked requirements files beside this script, and every downloaded file is checked
against the sha256 in PINNED.json. A new install is built under <home>/.new/<engine>/ and moved into place only
when it is complete, so a failed or stopped one leaves the old engine as it was. An engine installed before the
lock lists keeps working as it is; the lists apply the next time it is installed.
Without --yes the plan is printed and the script exits 3, so the caller can ask the author first.
Exit codes: 0 done (or dry run or list), 1 failed, 2 bad arguments, 3 waiting for the author's yes.
Standard library only; Python 3.9-safe.
"""
from __future__ import annotations

import argparse
import errno
import hashlib
import http.client
import json
import os
import re
import shutil
import sys
import tarfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

sys.dont_write_bytecode = True  # nothing is written into the plugin folder; must come before the imports below
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "workers"))
import procs  # noqa: E402
import wcommon  # noqa: E402

PINNED_PATH = HERE / "PINNED.json"
EXIT_CONFIRM = 3
DISK_FULL = ("The disk (or the temporary folder) filled up, so the install stopped and anything installed before "
             "is unchanged. Free some space and try again.")
BAD_LOCK = ("The plugin's install list (%s) is missing or has been changed, so nothing was installed. "
            "Update or reinstall the plugin and try again.")

CANDIDATES: List[List[str]] = [["python3.12"], ["python3.13"], ["python3.11"], ["python3.10"], ["python3"],
                               ["python"], ["py", "-3.12"], ["py", "-3.13"], ["py", "-3.11"], ["py", "-3"]]


class InstallError(Exception):
    pass


def load_pins() -> Dict[str, Any]:
    try:
        data = json.loads(PINNED_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise InstallError("The list of pinned engine versions (PINNED.json) is missing or unreadable.")
    return data


# ------------------------------------------------------------------ choosing a Python

def parse_spec(spec: str) -> List[Tuple[str, Tuple[int, int]]]:
    """'>=3.10,<3.14' -> [('>=', (3, 10)), ('<', (3, 14))]."""
    out: List[Tuple[str, Tuple[int, int]]] = []
    for part in spec.split(","):
        m = re.match(r"^\s*(>=|<=|>|<|==)\s*(\d+)\.(\d+)\s*$", part)
        if not m:
            raise InstallError("Cannot read the Python requirement '%s'." % spec)
        out.append((m.group(1), (int(m.group(2)), int(m.group(3)))))
    return out


def meets(version: Tuple[int, int], spec: str) -> bool:
    for op, want in parse_spec(spec):
        ok = {">=": version >= want, "<=": version <= want, ">": version > want, "<": version < want,
              "==": version == want}[op]
        if not ok:
            return False
    return True


def probe_python(cmd: Sequence[str]) -> Optional[Tuple[int, int]]:
    try:
        proc = procs.run(list(cmd) + ["-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                         total_s=procs.limits()["probeSeconds"])
    except (OSError, procs.ProcTimeout):
        return None
    m = re.match(r"^(\d+)\.(\d+)$", proc.stdout.strip())
    return (int(m.group(1)), int(m.group(2))) if proc.returncode == 0 and m else None


def find_python(spec: str, probe=probe_python) -> Optional[List[str]]:
    """The first Python on this machine that meets spec (e.g. '>=3.12'), as a command list, or None."""
    for cmd in CANDIDATES + [[sys.executable]]:
        if cmd[0] != sys.executable and shutil.which(cmd[0]) is None:
            continue
        ver = probe(cmd)
        if ver is not None and meets(ver, spec):
            return list(cmd)
    return None


# ------------------------------------------------------------------ can this machine run it

def host_of(cmd: Sequence[str]) -> Tuple[str, str, str]:
    """(system, machine, macOS version) as the Python that will run the engine sees them; blanks when unknown."""
    code = "import platform; print(platform.system()); print(platform.machine()); print(platform.mac_ver()[0])"
    try:
        proc = procs.run(list(cmd) + ["-c", code], total_s=procs.limits()["probeSeconds"])
    except (OSError, procs.ProcTimeout):
        return ("", "", "")
    lines = [ln.strip() for ln in proc.stdout.splitlines()] + ["", "", ""]
    return (lines[0], lines[1], lines[2])


def _version(text: str) -> Tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text)[:2])


def refusal(pin: Mapping[str, Any], host: Tuple[str, str, str]) -> Optional[str]:
    """One plain sentence when the engine has no packages for this machine, else None."""
    system, machine, mac = host
    cannot, label = pin["cannot_run"], pin["label"]
    if system == "Darwin":
        if cannot.get("intel_mac") and machine == "x86_64":
            return ("%s cannot be installed on a Mac with an Intel processor (or with a Python made for one), so "
                    "nothing was downloaded; choose the Edge voice instead." % label)
        oldest = cannot.get("macos_before")
        # "10.16" is what an old Python reports on any newer macOS, so it says nothing
        if oldest and mac and mac != "10.16" and _version(mac) < _version(oldest):
            return ("%s needs macOS %s or newer and this Mac has %s, so nothing was downloaded; update macOS or "
                    "choose the Edge voice." % (label, oldest.split(".")[0], mac))
    if system == "Windows" and machine.upper() == "ARM64" and cannot.get("windows_arm"):
        return ("%s cannot be installed with a Python made for ARM processors on Windows, so nothing was "
                "downloaded; choose the Edge or Gemini voice instead." % label)
    return None


def check_lock(pin: Mapping[str, Any]) -> Path:
    """The requirements file of ``pin``, after checking it is the one that was pinned."""
    path = HERE / pin["requirements"]
    try:
        data = path.read_bytes().replace(b"\r\n", b"\n")  # a Windows checkout may change the line endings
    except OSError:
        raise InstallError(BAD_LOCK % path.name)
    if hashlib.sha256(data).hexdigest() != pin["requirements_sha256"]:
        raise InstallError(BAD_LOCK % path.name)
    return path


# ------------------------------------------------------------------ the plan

def plan(engine: str, home: Path, pins: Mapping[str, Any]) -> List[str]:
    """Plain-words steps and the folder everything goes to. Touches nothing."""
    pin = pins["engines"][engine]
    eh = home / engine
    steps = ["Folder: %s" % eh,
             "Create a private Python environment in %s (needs Python %s)" % (eh / "venv", pin["requires_python"]),
             "Install: %s" % ", ".join(pin["packages"])]
    if engine == "bluetts":
        steps.append("Download the BlueTTS code (pinned commit) and its voice model (notmax123/BlueV3-onnx, about 2 GB)")
    if engine == "kokoro":
        steps.append("Download the Kokoro model files (about 350 MB)")
    if pin.get("cloud"):
        steps.append("Note: %s sends the episode text over the internet when it speaks." % pin["label"])
    steps.append("Licence: %s" % pin["license"])
    return steps


# ------------------------------------------------------------------ doing it

def say(msg: str) -> None:
    print(msg, flush=True)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(str(path), "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def disk_full(exc: BaseException) -> bool:
    return getattr(exc, "errno", None) == errno.ENOSPC or getattr(exc, "winerror", None) in (39, 112)


def download(url: str, dest: Path, sha256: Optional[str], until: Optional[Tuple[float, float]] = None) -> None:
    """Fetch ``url`` to ``dest`` through a .part file, so a partial or wrong file is never left as ``dest``.
    ``until`` is (deadline, seconds) when several files share one time limit."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    t = procs.limits()
    deadline, seconds = until or (time.monotonic() + t["downloadSeconds"], t["downloadSeconds"])
    try:
        try:
            with urllib.request.urlopen(url, timeout=t["socketSeconds"]) as resp, open(str(part), "wb") as out:
                read = getattr(resp, "read1", resp.read)  # returns what has arrived, so the deadline is checked often
                while True:
                    if time.monotonic() > deadline:
                        raise OSError("it took too long (over %s)" % procs.duration(seconds))
                    block = read(1 << 20)
                    if not block:
                        break
                    out.write(block)
        except (OSError, http.client.HTTPException) as exc:
            if disk_full(exc):
                raise InstallError(DISK_FULL)
            raise InstallError("Could not download %s: %s" % (dest.name, exc))
        if sha256 is None:
            say("Note: %s was downloaded but its checksum is not pinned, so it was not verified." % dest.name)
        elif sha256_of(part) != sha256:
            raise InstallError("The downloaded %s does not match the pinned checksum (it came through incomplete or "
                               "changed), so it was thrown away. Try again." % dest.name)
        os.replace(str(part), str(dest))
    finally:  # also on Ctrl-C or a stop signal
        remove(part)


def fetch(url: str, rel: str, sha256: str, stage: Path, live: Path,
          until: Optional[Tuple[float, float]] = None) -> None:
    """Put the pinned file at ``stage/rel``: keep one left by an earlier try, else take the installed one, else
    download it. Either way its sha256 is checked."""
    dest, old = stage / rel, live / rel
    if dest.is_file() and sha256_of(dest) == sha256:
        return
    remove(dest)
    if old.is_file() and sha256_of(old) == sha256:
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(str(old), str(dest))  # no second copy of a large model on disk
        except OSError:
            shutil.copy2(str(old), str(dest))
        return
    say("Downloading %s..." % rel)
    download(url, dest, sha256, until)


def extract_tarball(tarball: Path, dest: Path) -> None:
    """Unpack, dropping the single top folder; refuse anything that would land outside dest."""
    if dest.exists():
        shutil.rmtree(str(dest))
    dest.mkdir(parents=True)
    root = dest.resolve()
    with tarfile.open(str(tarball), "r:gz") as tf:
        for m in tf.getmembers():
            parts = Path(m.name).parts[1:]
            if not parts or not (m.isfile() or m.isdir()):
                continue
            target = (root.joinpath(*parts)).resolve()
            if root != target and root not in target.parents:
                raise InstallError("The downloaded archive has an unsafe path in it, so it was not unpacked.")
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tf.extractfile(m)
                if src is not None:
                    with open(str(target), "wb") as out:
                        shutil.copyfileobj(src, out)


def run(cmd: Sequence[str], env: Mapping[str, str], what: str, limit: str) -> None:
    """``limit`` names the thresholds podcast.timeouts entry for this step."""
    seconds = procs.limits()[limit]
    try:
        proc = procs.run(list(cmd), env=env, total_s=seconds)
    except procs.ProcTimeout:
        raise InstallError("Could not %s: it was still not done after %s, so it was stopped. Check the internet "
                           "connection and try again." % (what, procs.duration(seconds)))
    except OSError as exc:
        raise InstallError("Could not %s: %s" % (what, exc))
    if proc.returncode != 0:
        output = (proc.stderr or "") + (proc.stdout or "")
        if "No space left on device" in output or "not enough space on the disk" in output:
            raise InstallError(DISK_FULL)
        if "DO NOT MATCH THE HASHES" in output:
            raise InstallError("Could not %s: a downloaded package did not match its pinned checksum, so it was not "
                               "installed. Try again." % what)
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        raise InstallError("Could not %s. %s" % (what, " | ".join(tail)))


class Lock:
    """One install of an engine at a time. The operating system holds the lock on the open file and lets it go when
    this process ends, however it ends, so a slow install is never overtaken and nothing is left to clear away.
    The file itself stays."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> "Lock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(str(self.path), os.O_CREAT | os.O_RDWR)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            raise InstallError("Another install of this engine is already running. Try again when it finishes.")
        return self

    def __exit__(self, *exc: Any) -> None:
        os.close(self.fd)


# ------------------------------------------------------------------ moving a finished install into place

def remove(path: Path) -> None:
    """Delete a file or folder if it is there."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(str(path), ignore_errors=True)
        return
    try:
        path.unlink()
    except OSError:
        pass


def settle(eh: Path, stage: Path, names: Sequence[str]) -> None:
    """Finish or undo a swap. installed.json is moved last, so while it is still in ``stage`` the swap did not
    finish and the old parts go back; otherwise they are deleted."""
    unfinished = (stage / "installed.json").exists()
    for name in names:
        old = eh / (name + ".old")
        if not old.exists():
            continue
        if unfinished:
            remove(eh / name)
            os.replace(str(old), str(eh / name))
        else:
            remove(old)


def swap(eh: Path, stage: Path, names: Sequence[str]) -> None:
    """Move the new parts into place; there is no <name>.old when this starts (install checks). The old
    installed.json goes first, so an engine that is only half moved never reads as installed."""
    try:
        for name in [names[-1]] + list(names[:-1]):
            if (eh / name).exists():
                os.replace(str(eh / name), str(eh / (name + ".old")))
        for name in names:
            os.replace(str(stage / name), str(eh / name))
    except OSError:
        settle(eh, stage, names)
        raise InstallError("Could not replace the old files of this voice, so it was left as it was. Close any "
                           "episode that is still being made, then try again.")
    except BaseException:
        settle(eh, stage, names)
        raise
    settle(eh, stage, names)


def parts(engine: str, pin: Mapping[str, Any]) -> List[str]:
    """What an install replaces, in order; installed.json last."""
    extra = {"bluetts": ["repo", "model"], "kokoro": [f["name"] for f in pin.get("files", [])]}
    return ["venv"] + extra.get(engine, []) + ["installed.json"]


# ------------------------------------------------------------------ installing

def build(engine: str, eh: Path, stage: Path, pins: Mapping[str, Any], py: Sequence[str],
          locks: Sequence[Path]) -> None:
    """Make every part of a new install under ``stage``."""
    pin = pins["engines"][engine]
    env = dict(os.environ)
    env["PIP_CACHE_DIR"] = str(eh / "pip-cache")
    env["HF_HOME"] = str(eh / "hf")
    venv = stage / "venv"
    say("Creating the Python environment...")
    run(list(py) + ["-m", "venv", str(venv)], env, "create the Python environment", "venvSeconds")
    pip = [str(wcommon.venv_python(venv)), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
           "--require-hashes", "--only-binary", ":all:"]
    tools, engine_lock = locks
    run(pip + ["-r", str(tools)], env, "install the build tools", "pipSeconds")
    say("Installing %s (this can take a few minutes)..." % ", ".join(pin["packages"]))
    # docopt is only published as source; it is built with the tools above, not with freshly downloaded ones
    run(pip + ["--no-binary", "docopt", "--no-build-isolation", "-r", str(engine_lock)], env,
        "install the engine's packages", "pipSeconds")
    if engine == "bluetts":
        say("Downloading the BlueTTS code...")
        tarball = eh / "downloads" / "bluetts.tar.gz"
        download(pin["tarball_url"], tarball, pin["tarball_sha256"])
        extract_tarball(tarball, stage / "repo")
        say("Downloading the BlueTTS voice model (about 2 GB)...")
        model = pin["model"]
        seconds = procs.limits()["modelSeconds"]
        until = (time.monotonic() + seconds, seconds)
        for f in model["files"]:
            url = "https://huggingface.co/%s/resolve/%s/%s" % (model["repo"], model["revision"],
                                                              urllib.parse.quote(f["path"]))
            fetch(url, "model/" + f["path"], f["sha256"], stage, eh, until)
    if engine == "kokoro":
        for f in pin["files"]:
            fetch(f["url"], f["name"], f["sha256"], stage, eh)


def install(engine: str, home: Path, pins: Mapping[str, Any]) -> None:
    pin = pins["engines"][engine]
    eh = home / engine
    locks = [check_lock(pins["build"]), check_lock(pin)]
    py = find_python(pin["requires_python"])
    if py is None:
        raise InstallError("%s needs Python %s and none was found. Install one from python.org (or brew install "
                           "python@3.12, or winget install Python.Python.3.12) and try again."
                           % (pin["label"], pin["requires_python"]))
    stage = home / ".new" / engine
    names = parts(engine, pin)
    try:
        with Lock(home / (".%s.lock" % engine)):
            settle(eh, stage, names)  # an earlier run may have died while moving its files
            stuck = [n + ".old" for n in names if (eh / (n + ".old")).exists()]
            if stuck:  # a swap on top of these could not be undone safely
                remove(stage / "installed.json")
                raise InstallError("Old files of this voice could not be deleted (%s in %s), so nothing was changed. "
                                   "Close any program using them, or delete them, and try again."
                                   % (", ".join(stuck), eh))
            eh.mkdir(parents=True, exist_ok=True)
            try:
                remove(stage / "installed.json")
                remove(stage / "venv")
                build(engine, eh, stage, pins, py, locks)
                record = {"engine": engine, "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                          "python": list(py), "packages": list(pin["packages"]), "pinned_schema": pins.get("schema"),
                          "lock_sha256": pin["requirements_sha256"]}
                (stage / "installed.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
                swap(eh, stage, names)
            finally:
                # checked model files stay for the next try; what cannot be reused goes
                if not any((eh / (n + ".old")).exists() for n in names):
                    for name in ("venv", "repo", "installed.json"):
                        remove(stage / name)
    except OSError as exc:
        if disk_full(exc):
            raise InstallError(DISK_FULL)
        raise InstallError("Could not write the files of %s: %s" % (pin["label"], exc.strerror or exc))
    say("%s is installed." % pin["label"])


def main(argv: Optional[Sequence[str]] = None) -> int:
    return procs.stoppable(lambda: _main(argv))


def _main(argv: Optional[Sequence[str]]) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError):
        pass
    try:
        pins = load_pins()
    except InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    engines = sorted(pins["engines"])
    ap = argparse.ArgumentParser(description="Install a podcast voice engine into the plugin data folder.")
    ap.add_argument("engine", nargs="?", choices=engines, help="one of: %s" % ", ".join(engines))
    ap.add_argument("--yes", action="store_true", help="the author agreed: go ahead (without it, print the plan and exit 3)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and touch nothing")
    ap.add_argument("--list", action="store_true", help="list the engines and whether each is installed")
    ap.add_argument("--data-dir", help="plugin data folder, when CLAUDE_PLUGIN_DATA is not set")
    args = ap.parse_args(argv)
    env = dict(os.environ)
    if args.data_dir:
        env["CLAUDE_PLUGIN_DATA"] = args.data_dir
    try:
        home = wcommon.podcast_home(env)
    except wcommon.EngineError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    if args.list:
        for e in engines:
            pin = pins["engines"][e]
            print("%s\t%s\t%s\t%s" % (e, "installed" if wcommon.is_installed(e, env) else "not installed",
                                      "cloud" if pin["cloud"] else "local", pin["label"]))
        return 0
    if not args.engine:
        ap.print_usage(sys.stderr)
        print("Name an engine (%s) or use --list." % ", ".join(engines), file=sys.stderr)
        return 2
    pin = pins["engines"][args.engine]
    problem = refusal(pin, host_of(find_python(pin["requires_python"]) or [sys.executable]))
    if problem:
        print(problem, file=sys.stderr)
        return 1
    steps = plan(args.engine, home, pins)
    if args.dry_run:
        found = find_python(pins["engines"][args.engine]["requires_python"])
        print("Plan for %s (dry run, nothing was changed):" % args.engine)
        for s in steps:
            print("  - " + s)
        print("  - Python: %s" % (" ".join(found) if found else "none found yet; it will be needed"))
        return 0
    if not args.yes:
        print("About to install %s:" % args.engine)
        for s in steps:
            print("  - " + s)
        print("Not started. Run again with --yes once the author has agreed.")
        return EXIT_CONFIRM
    try:
        install(args.engine, home, pins)
    except InstallError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
