#!/usr/bin/env python3
"""Install one podcast voice engine into its own folder under the plugin data folder.

Usage:
  install.py <engine> [--yes] [--dry-run] [--data-dir DIR]
  install.py --list
  install.py --help

Everything lands under <home>/<engine>/ (venv, model files, caches, installed.json), where <home> is
AW_PODCAST_HOME, else <CLAUDE_PLUGIN_DATA>/podcast (or --data-dir DIR/podcast). Nothing is written elsewhere.
Without --yes the plan is printed and the script exits 3, so the caller can ask the author first.
Exit codes: 0 done (or dry run or list), 1 failed, 2 bad arguments, 3 waiting for the author's yes.
Standard library only; Python 3.9-safe.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tarfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "workers"))
import procs  # noqa: E402
import wcommon  # noqa: E402

PINNED_PATH = HERE / "PINNED.json"
EXIT_CONFIRM = 3
STALE_LOCK_S = 2 * 3600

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


# ------------------------------------------------------------------ the plan

def plan(engine: str, home: Path, pins: Mapping[str, Any]) -> List[str]:
    """Plain-words steps and the folder everything goes to. Touches nothing."""
    pin = pins["engines"][engine]
    eh = home / engine
    steps = ["Folder: %s" % eh,
             "Create a private Python environment in %s (needs Python %s)" % (eh / "venv", pin["requires_python"]),
             "Install: %s" % ", ".join(pin["packages"])]
    if engine == "bluetts":
        steps.append("Download the BlueTTS code (pinned commit) and its voice model (notmax123/BlueV3-onnx, a few hundred MB)")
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


def download(url: str, dest: Path, sha256: Optional[str]) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    t = procs.limits()
    deadline = time.monotonic() + t["downloadSeconds"]
    try:
        with urllib.request.urlopen(url, timeout=t["socketSeconds"]) as resp, open(str(part), "wb") as out:
            read = getattr(resp, "read1", resp.read)  # returns what has arrived, so the deadline is checked often
            while True:
                if time.monotonic() > deadline:
                    raise OSError("it took too long (over %s)" % procs.duration(t["downloadSeconds"]))
                block = read(1 << 20)
                if not block:
                    break
                out.write(block)
    except OSError as exc:
        if part.exists():
            part.unlink()
        raise InstallError("Could not download %s: %s" % (dest.name, exc))
    if sha256 is None:
        say("Note: %s was downloaded but its checksum is not pinned, so it was not verified." % dest.name)
    elif sha256_of(part) != sha256:
        part.unlink()
        raise InstallError("The downloaded %s does not match the pinned checksum, so it was thrown away." % dest.name)
    os.replace(str(part), str(dest))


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
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
        raise InstallError("Could not %s. %s" % (what, " | ".join(tail)))


class Lock:
    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> "Lock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    stale = time.time() - self.path.stat().st_mtime > STALE_LOCK_S
                except OSError:
                    stale = True
                if not stale:
                    raise InstallError("Another install of this engine is already running. Try again when it finishes.")
                try:
                    self.path.unlink()
                except OSError:
                    pass
        raise InstallError("Could not take the install lock.")

    def __exit__(self, *exc: Any) -> None:
        try:
            self.path.unlink()
        except OSError:
            pass


def install(engine: str, home: Path, pins: Mapping[str, Any]) -> None:
    pin = pins["engines"][engine]
    eh = home / engine
    py = find_python(pin["requires_python"])
    if py is None:
        raise InstallError("%s needs Python %s and none was found. Install one from python.org (or brew install "
                           "python@3.12, or winget install Python.Python.3.12) and try again."
                           % (pin["label"], pin["requires_python"]))
    with Lock(eh / "install.lock"):
        env = dict(os.environ)
        env["PIP_CACHE_DIR"] = str(eh / "pip-cache")
        env["HF_HOME"] = str(eh / "hf")
        venv = eh / "venv"
        vpy = wcommon.venv_python(venv)
        if not vpy.exists():
            say("Creating the Python environment...")
            run(py + ["-m", "venv", str(venv)], env, "create the Python environment", "venvSeconds")
        say("Installing %s (this can take a few minutes)..." % ", ".join(pin["packages"]))
        run([str(vpy), "-m", "pip", "install", "--disable-pip-version-check", "--no-input"] + list(pin["packages"]),
            env, "install the engine's packages", "pipSeconds")
        if engine == "bluetts":
            say("Downloading the BlueTTS code...")
            tarball = eh / "downloads" / "bluetts.tar.gz"
            if pin["tarball_sha256"] is None:
                say("Note: the BlueTTS code archive has no pinned checksum, so it will not be verified.")
            download(pin["tarball_url"], tarball, pin["tarball_sha256"])
            extract_tarball(tarball, eh / "repo")
            say("Downloading the BlueTTS voice model (a few hundred MB)...")
            model = pin["model"]
            code = ("from huggingface_hub import snapshot_download; "
                    "snapshot_download(%r, revision=%r, allow_patterns=%r, local_dir=%r)"
                    % (model["repo"], model["revision"], list(model["allow_patterns"]), str(eh / "model")))
            run([str(vpy), "-c", code], env, "download the BlueTTS voice model", "modelSeconds")
        if engine == "kokoro":
            for f in pin["files"]:
                say("Downloading %s..." % f["name"])
                download(f["url"], eh / f["name"], f["sha256"])
        record = {"engine": engine, "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  "python": list(py), "packages": list(pin["packages"]), "pinned_schema": pins.get("schema")}
        tmp = eh / "installed.json.tmp"
        tmp.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(eh / "installed.json"))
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
