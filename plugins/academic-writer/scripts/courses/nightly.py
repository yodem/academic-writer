"""The nightly course run is optional: pick its time, turn the schedule off, or run it now (`courses.py nightly`).

    nightly status [--json]
    nightly set --time HH:MM [--script P] [--label L]
    nightly off
    nightly run-now [--dry] [--deadlines] [--script P]
    nightly watch on|off|status [--script P] [--term-dir D]
    nightly retry on|off|status [--script P]

`retry on` adds a LaunchAgent that runs `courses-daily.sh --retry` at 08:00; the script does nothing unless last
night's deadlines failed for a passing reason.

The nightly script also calls this file directly: `nightly.py result` (the two results `deadlines` and `extras` from
the stages it recorded, kept in <term>/nightly-status.json) and `nightly.py retry-due`. `nightly.py start` records a run as unfinished before its first step.

`watch on` adds a second LaunchAgent that runs `courses-daily.sh --extract-only` whenever the dashboard writes an
extraction job to queue/extract/, so a chosen source is extracted and sent to Trove within minutes instead of at the
next nightly run. The nightly plist is never matched as the watcher and the watcher never as the nightly plist.

On macOS the schedule is a LaunchAgent plist (an existing one is updated in place and backed up first). Elsewhere
`set` prints a cron line and writes nothing. Stdlib only, Python 3.9+; never reads the registry except for the
last run time and the log folder.
"""
from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_LABEL = "com.academic-writer.courses-daily"
SCRIPT_NAME = "courses-daily.sh"
EXAMPLE = "scripts/courses-daily.sh.example"
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
DISABLED = ".disabled"
WATCH_LABEL = "com.academic-writer.courses-extract-watch"
EXTRACT_FLAG = "--extract-only"
RETRY_LABEL = "com.academic-writer.courses-retry"
RETRY_FLAG = "--retry"
RETRY_HOUR = 8
STATUS_FILE = "nightly-status.json"
# every one of these must be recorded ok in the same run for deadlines=ok
DEADLINE_STAGES = ("authentication", "coverage", "notifications", "events", "handins", "local-writes", "calendar", "transfer")
CAUSES = ("signed-out", "usage-limit", "refused", "gap", "other")  # most telling first
PASSING = ("usage-limit", "gap", "other")  # worth one more try without the student doing anything
WATCH_THROTTLE = 30  # seconds launchd waits between two runs of the watcher
NOT_LOADED = 113  # launchctl print: "Could not find service"; any other failure leaves the state unknown


def _agents_dir(args: argparse.Namespace) -> Path:
    return Path(args.launch_agents_dir) if args.launch_agents_dir else Path.home() / "Library" / "LaunchAgents"


def _default_script() -> Path:
    return Path.home() / ".academic-writer" / "bin" / SCRIPT_NAME


def _read_plist(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = plistlib.loads(path.read_bytes())
    except Exception:  # unreadable or not a plist
        return None
    return data if isinstance(data, dict) else None


def _script_of(data: Dict[str, Any]) -> Optional[str]:
    argv = [a for a in data.get("ProgramArguments") or [] if isinstance(a, str)]
    for arg in argv:
        if arg.endswith(SCRIPT_NAME):
            return arg
    return argv[-1] if len(argv) > 1 else None


def _time_of(data: Dict[str, Any]) -> Optional[str]:
    interval = data.get("StartCalendarInterval")
    if isinstance(interval, list):
        interval = interval[0] if interval else None
    if isinstance(interval, dict) and "Hour" in interval:
        try:
            return "%02d:%02d" % (int(interval["Hour"]), int(interval.get("Minute", 0)))
        except (TypeError, ValueError):
            return None
    return None


def find_plist(agents: Path, label: Optional[str]) -> Tuple[Optional[Path], Optional[Dict[str, Any]], bool]:
    """(path, data, disabled). Enabled plists win over a `.plist.disabled` one. Match by label, by a
    ProgramArguments entry ending courses-daily.sh; never by file name alone, so an unrelated agent is never touched."""
    try:
        listing = sorted(p for p in agents.iterdir() if p.is_file()) if agents.is_dir() else []
    except OSError:
        listing = []
    for disabled in (False, True):
        suffix = ".plist" + (DISABLED if disabled else "")
        candidates = [p for p in listing if p.name.endswith(suffix)]
        if label:
            for p in candidates:
                if p.name == label + suffix:
                    return p, _read_plist(p) or {}, disabled
        parsed = [(p, _read_plist(p)) for p in candidates]
        for p, data in parsed:
            argv = data.get("ProgramArguments") or [] if data else []
            if data and ((label and data.get("Label") == label) or
                         (EXTRACT_FLAG not in argv and RETRY_FLAG not in argv and any(isinstance(a, str) and a.endswith(SCRIPT_NAME) for a in argv))):
                return p, data, disabled
    return None, None, False


def _label_of(path: Path, data: Dict[str, Any]) -> str:
    if isinstance(data.get("Label"), str) and data["Label"]:
        return data["Label"]
    name = path.name
    for suffix in (".plist" + DISABLED, ".plist"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _term_dir() -> Optional[Path]:
    sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I leaves the script dir off sys.path
    try:
        import dashboard
        return dashboard.resolve_directory(None)
    except Exception:
        return None


def _last_run() -> Optional[str]:
    directory = _term_dir()
    if directory is None:
        return None
    try:
        import dashboard
        return dashboard._nightly(directory)
    except Exception:
        return None


def _launchctl(args: argparse.Namespace, *argv: str) -> int:
    cmd = [args.launchctl or "launchctl", *argv]
    try:
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    except OSError:
        return 127


def _domain() -> str:
    return "gui/%d" % os.getuid()


def _status(args: argparse.Namespace) -> int:
    path, data, disabled = find_plist(_agents_dir(args), args.label) if args.platform == "darwin" else (None, None, False)
    data = data or {}
    state = {
        "scheduled": bool(path and not disabled and _time_of(data)),
        "time": None if disabled or not path else _time_of(data),
        "plist": str(path) if path else None,
        "script": _script_of(data) if path else None,
        "label": _label_of(path, data) if path else None,
        "last_run": _last_run(),
    }
    if args.json:
        print(json.dumps(state, ensure_ascii=False, indent=2))
        return 0
    if state["scheduled"]:
        print("Nightly run: every day at %s (%s)" % (state["time"], state["plist"]))
    elif disabled:
        print("Nightly run: off, runs on demand (`nightly run-now`). `nightly set --time HH:MM` turns it back on.")
    elif args.platform != "darwin":
        print("Nightly run: this computer is not macOS, so there is no managed schedule; `nightly set` prints a cron line.")
    else:
        print("Nightly run: not scheduled, runs on demand (`nightly run-now`). `nightly set --time HH:MM` schedules it.")
    if state["script"]:
        print("Script: %s" % state["script"])
    print("Last run: %s" % (state["last_run"] or "none yet"))
    return 0


def _resolve_script(args: argparse.Namespace, existing: Optional[Dict[str, Any]]) -> Tuple[Optional[Path], Optional[str]]:
    chosen = args.script or (_script_of(existing) if existing else None) or str(_default_script())
    path = Path(chosen).expanduser()
    if not path.is_file():
        return None, ("error: the nightly script %s does not exist. Copy %s from the plugin to %s, review it, "
                      "and run this again (or pass --script)." % (path, EXAMPLE, _default_script()))
    return path, None


def _backup(path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name("%s.bak-%s" % (path.name, stamp))
    n = 1
    while target.exists():
        target = path.with_name("%s.bak-%s-%d" % (path.name, stamp, n))
        n += 1
    shutil.copy2(path, target)
    return target


def _log_path() -> Path:
    directory = _term_dir()
    logs = (directory / "logs") if directory else Path.home() / ".academic-writer" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    return logs / "launchd.log"


def _set(args: argparse.Namespace) -> int:
    match = TIME_RE.match(args.time or "")
    if not match:
        print("error: --time must be HH:MM on a 24-hour clock (for example 03:30), got %r" % (args.time,), file=sys.stderr)
        return 2
    hour, minute = int(match.group(1)), int(match.group(2))
    darwin = args.platform == "darwin"
    path, data, disabled = find_plist(_agents_dir(args), args.label) if darwin else (None, None, False)
    if darwin and hour == RETRY_HOUR and (_agents_dir(args) / (RETRY_LABEL + ".plist")).is_file():
        print("error: the morning retry is on and runs at %02d:00, so it could hold the lock and that night would be lost. "
              "Pick another hour, or turn it off first (`nightly retry off`)." % RETRY_HOUR, file=sys.stderr)
        return 2
    script, problem = _resolve_script(args, data)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    if not darwin:
        print("Not macOS: no schedule was written. Add this line to your crontab (crontab -e):")
        print("%d %d * * * bash %s" % (minute, hour, shlex.quote(str(script))))
        if hour == RETRY_HOUR:
            print("Warning: if your crontab has the `%s` line, it runs at %02d:00 too and this night can be lost. "
                  "Pick another hour or remove that line." % (RETRY_FLAG, RETRY_HOUR))
        return 0
    agents = _agents_dir(args)
    label = args.label or (_label_of(path, data) if path else DEFAULT_LABEL)
    target = agents / (path.name[: -len(DISABLED)] if path and disabled else path.name) if path else agents / (label + ".plist")
    new: Dict[str, Any] = dict(data or {})
    env = dict(new.get("EnvironmentVariables") or {})
    if os.environ.get("ACADEMIC_HOME"):
        env["ACADEMIC_HOME"] = os.environ["ACADEMIC_HOME"]
    log = str(_log_path())
    new.update({"Label": label, "ProgramArguments": ["/bin/bash", str(script)],
                "StartCalendarInterval": {"Hour": hour, "Minute": minute}, "RunAtLoad": False,
                "StandardOutPath": log, "StandardErrorPath": log})
    if env:
        new["EnvironmentVariables"] = env
    agents.mkdir(parents=True, exist_ok=True)
    backup = _backup(path) if path else None
    scratch = target.with_name(target.name + ".tmp")
    scratch.write_bytes(plistlib.dumps(new))
    os.replace(scratch, target)
    if path and disabled:
        path.unlink()
    if not args.no_load:
        _launchctl(args, "bootout", "%s/%s" % (_domain(), label))  # not loaded yet is fine
        code = _launchctl(args, "bootstrap", _domain(), str(target))
        if code != 0:
            print("warning: launchctl bootstrap exited %d; the plist is written, load it with: launchctl bootstrap %s %s"
                  % (code, _domain(), target), file=sys.stderr)
    print("Nightly run set for %02d:%02d every day (%s)." % (hour, minute, target))
    if backup:
        print("Previous plist saved as %s" % backup)
    return 0


def _off(args: argparse.Namespace) -> int:
    if args.platform != "darwin":
        print("Not macOS: remove the courses-daily line from your crontab (crontab -e). The nightly run now runs on demand: `nightly run-now`.")
        return 0
    path, data, disabled = find_plist(_agents_dir(args), args.label)
    if path is None or disabled:
        print("The nightly run is already off; it runs on demand (`nightly run-now`).")
        return 0
    label = _label_of(path, data or {})
    if not args.no_load:
        service = "%s/%s" % (_domain(), label)
        if _launchctl(args, "bootout", service) != 0 and _launchctl(args, "print", service) != NOT_LOADED:
            print("error: launchctl could not unload %s, so the schedule is still active; nothing was changed. "
                  "Try again, or run: launchctl bootout %s" % (label, service), file=sys.stderr)
            return 1
    os.replace(path, path.with_name(path.name + DISABLED))
    print("Nightly schedule off (%s kept as %s). It now runs on demand: `nightly run-now`. `nightly set --time HH:MM` turns it back on."
          % (path.name, path.name + DISABLED))
    return 0


def _run_now(args: argparse.Namespace) -> int:
    data = None
    if args.platform == "darwin":
        _, data, _ = find_plist(_agents_dir(args), args.label)
    script, problem = _resolve_script(args, data)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    env = dict(os.environ)
    for key, value in ((data or {}).get("EnvironmentVariables") or {}).items():
        if isinstance(key, str) and isinstance(value, str):
            env.setdefault(key, value)  # what launchd would pass; the caller's environment wins
    if args.dry:
        env["COURSES_DRY"] = "1"
    sys.stdout.flush()
    flags = ["--deadlines-only"] if args.deadlines else []
    return subprocess.run(["bash", str(script), *flags], env=env).returncode


def _watch_plist(agents: Path) -> Path:
    return agents / (WATCH_LABEL + ".plist")


def _watch(args: argparse.Namespace) -> int:
    agents = _agents_dir(args)
    target = _watch_plist(agents)
    if args.watch_action == "status":
        data = _read_plist(target) if target.is_file() else None
        paths = (data or {}).get("WatchPaths") or []
        if args.json:
            print(json.dumps({"on": bool(data), "plist": str(target) if data else None,
                              "watch_path": paths[0] if paths else None}, ensure_ascii=False, indent=2))
        elif data:
            print("Extraction watcher: on. A dashboard extraction pick runs at once (%s, watching %s)."
                  % (target, paths[0] if paths else "?"))
        else:
            print("Extraction watcher: off. A dashboard extraction pick waits for the nightly run. `nightly watch on` turns it on.")
        return 0
    if args.platform != "darwin":
        print("Not macOS: there is no extraction watcher; a dashboard extraction pick waits for the nightly run.")
        return 0
    if args.watch_action == "off":
        if not target.is_file():
            print("The extraction watcher is already off.")
            return 0
        if not args.no_load:
            service = "%s/%s" % (_domain(), WATCH_LABEL)
            if _launchctl(args, "bootout", service) != 0 and _launchctl(args, "print", service) != NOT_LOADED:
                print("error: launchctl could not unload %s; nothing was changed. Try: launchctl bootout %s"
                      % (WATCH_LABEL, service), file=sys.stderr)
                return 1
        target.unlink()
        print("Extraction watcher off. A dashboard extraction pick now waits for the nightly run.")
        return 0
    _, nightly_data, _ = find_plist(agents, None)
    script, problem = _resolve_script(args, nightly_data)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    term = Path(args.term_dir).expanduser() if args.term_dir else _term_dir()
    if term is None or not term.is_dir():
        print("error: no term folder found to watch (pass --term-dir)", file=sys.stderr)
        return 2
    queue = term / "queue" / "extract"
    queue.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in ((nightly_data or {}).get("EnvironmentVariables") or {}).items()
           if isinstance(k, str) and isinstance(v, str)}
    if os.environ.get("ACADEMIC_HOME"):
        env["ACADEMIC_HOME"] = os.environ["ACADEMIC_HOME"]
    env["COURSES_TERM_DIR"] = str(term)
    log = str(term / "logs" / "launchd-extract.log")
    (term / "logs").mkdir(parents=True, exist_ok=True)
    plist = {"Label": WATCH_LABEL, "ProgramArguments": ["/bin/bash", str(script), EXTRACT_FLAG],
             "WatchPaths": [str(queue)], "ThrottleInterval": WATCH_THROTTLE, "RunAtLoad": True,
             "StandardOutPath": log, "StandardErrorPath": log, "EnvironmentVariables": env}
    agents.mkdir(parents=True, exist_ok=True)
    backup = _backup(target) if target.is_file() else None
    scratch = target.with_name(target.name + ".tmp")
    scratch.write_bytes(plistlib.dumps(plist))
    os.replace(scratch, target)
    if not args.no_load:
        _launchctl(args, "bootout", "%s/%s" % (_domain(), WATCH_LABEL))  # not loaded yet is fine
        code = _launchctl(args, "bootstrap", _domain(), str(target))
        if code != 0:
            print("warning: launchctl bootstrap exited %d; the plist is written, load it with: launchctl bootstrap %s %s"
                  % (code, _domain(), target), file=sys.stderr)
    print("Extraction watcher on: a dashboard extraction pick now runs `%s %s` within a minute (%s)."
          % (script, EXTRACT_FLAG, target))
    if backup:
        print("Previous plist saved as %s" % backup)
    return 0


def _retry(args: argparse.Namespace) -> int:
    agents = _agents_dir(args)
    target = agents / (RETRY_LABEL + ".plist")
    if args.retry_action == "status":
        print("Morning retry: %s" % ("on (%s)" % target if target.is_file() else "off"))
        return 0
    if args.platform != "darwin":
        if args.retry_action == "off":
            print("Not macOS: remove the `courses-daily.sh %s` line from your crontab (crontab -e)." % RETRY_FLAG)
            return 0
        script, problem = _resolve_script(args, None)
        if problem:
            print(problem, file=sys.stderr)
            return 2
        print("Not macOS: no schedule was written. Add this line to your crontab (crontab -e):")
        print("0 %d * * * bash %s %s" % (RETRY_HOUR, shlex.quote(str(script)), RETRY_FLAG))
        return 0
    service = "%s/%s" % (_domain(), RETRY_LABEL)
    if args.retry_action == "off":
        if target.is_file():
            if not args.no_load and _launchctl(args, "bootout", service) != 0 and _launchctl(args, "print", service) != NOT_LOADED:
                print("error: launchctl could not unload %s; nothing was changed." % RETRY_LABEL, file=sys.stderr)
                return 1
            target.unlink()
        print("Morning retry off.")
        return 0
    _, nightly_data, nightly_off = find_plist(agents, None)
    nightly_time = None if nightly_off else _time_of(nightly_data or {})
    if nightly_time and int(nightly_time[:2]) == RETRY_HOUR:
        print("error: the nightly run is set to %s and the retry runs at %02d:00, so the retry could hold the lock and "
              "that night would be lost. Move the nightly first (`nightly set --time HH:MM`)." % (nightly_time, RETRY_HOUR),
              file=sys.stderr)
        return 2
    script, problem = _resolve_script(args, nightly_data)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    plist = {"Label": RETRY_LABEL, "ProgramArguments": ["/bin/bash", str(script), RETRY_FLAG],
             "StartCalendarInterval": {"Hour": RETRY_HOUR, "Minute": 0}, "RunAtLoad": False}
    for key in ("EnvironmentVariables", "StandardOutPath", "StandardErrorPath"):
        if (nightly_data or {}).get(key):
            plist[key] = nightly_data[key]
    agents.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        _backup(target)
    target.write_bytes(plistlib.dumps(plist))
    if not args.no_load:
        _launchctl(args, "bootout", service)
        if _launchctl(args, "bootstrap", _domain(), str(target)) != 0:
            print("warning: launchctl bootstrap failed; the plist is written at %s" % target, file=sys.stderr)
    print("Morning retry on at %02d:00 (%s)." % (RETRY_HOUR, target))
    return 0


def _read_state(term: Path) -> Dict[str, Any]:
    try:
        data = json.loads((term / STATUS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _read_stages(path: Path) -> Dict[str, List[Tuple[str, str, str]]]:
    """name -> [(ok|failed, cause, detail)]; a missing file means nothing was recorded."""
    found: Dict[str, List[Tuple[str, str, str]]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return found
    for line in lines:
        name, outcome, cause, detail = (line.split("\t") + ["", "", ""])[:4]
        found.setdefault(name, []).append((outcome, cause, detail))
    return found


def _coverage_gaps(log: Path) -> Tuple[Dict[str, int], bool]:
    """Gap lines of `lemida-coverage-check` per stage; False when there is no report to split."""
    counts = {"coverage": 0, "notifications": 0, "events": 0, "handins": 0}
    try:
        lines = [line.strip() for line in log.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()]
    except OSError:
        return counts, False
    if not lines or any(line.startswith(("coverage file", "Traceback", "error:")) or "stale report" in line for line in lines):
        return counts, False
    for line in lines:
        if re.fullmatch(r"lemida coverage( \d{4}-\d{2}-\d{2})?: complete", line):  # what a check with no gap prints
            continue
        if line.startswith("notification"):
            counts["notifications"] += 1
        elif line.startswith("event"):
            counts["events"] += 1
        elif line.startswith("submissions") or ": hand-in " in line:
            counts["handins"] += 1
        else:
            counts["coverage"] += 1
    return counts, True


def _first_cause(causes: List[str]) -> str:
    return min(causes, key=lambda c: CAUSES.index(c) if c in CAUSES else len(CAUSES)) if causes else "none"


def evaluate(stages: Dict[str, List[Tuple[str, str, str]]], gaps: Tuple[Dict[str, int], bool],
             signed_out: bool = False, interim: bool = False) -> Dict[str, Any]:
    """Per-stage outcomes and the two results. A required stage with no record is a failure (`absent`)."""
    def failures(name: str) -> List[str]:
        return [cause or "other" for outcome, cause, _ in stages.get(name, []) if outcome != "ok"]

    out: Dict[str, Dict[str, Any]] = {}
    for name in ("authentication", "local-writes", "calendar", "transfer"):
        if name in stages:
            out[name] = {"ok": not failures(name), "causes": failures(name)}
        else:
            out[name] = {"ok": False, "causes": ["other"], "absent": True}
    scan, check = failures("scan"), failures("coverage")
    counts, readable = gaps
    carried = "coverage" in stages and not check and not scan
    # the words of a scan that ended well are not evidence (a clean page may mention signing out): then only the chore counts
    said = [cause for _, cause, _ in stages.get("watch-said", []) if scan and cause and cause != "other"]
    signed_out = signed_out or "signed-out" in said
    watch_cause = _first_cause(said + [c for c in scan if c != "other"]) if said or scan else "gap"
    if watch_cause == "none":
        watch_cause = "other"
    for name in ("coverage", "notifications", "events", "handins"):
        if carried:
            out[name] = {"ok": True, "causes": []}
            continue
        bad = bool(scan) or "coverage" not in stages or not readable or counts[name] > 0
        out[name] = {"ok": not bad, "causes": [watch_cause] if bad else []}
    if check and not scan and all(out[n]["ok"] for n in ("coverage", "notifications", "events", "handins")):
        out["coverage"] = {"ok": False, "causes": [watch_cause]}
    if signed_out and not out["coverage"]["ok"]:
        out["authentication"] = {"ok": False, "causes": ["signed-out"]}
    # interim = before the digest and the server copy: what they have yet to record is not a failure
    pending = {"transfer"} | ({"local-writes"} - set(stages)) if interim else set()
    required = [n for n in DEADLINE_STAGES if n not in pending]
    deadline_causes = [c for n in required if not out[n]["ok"] for c in out[n]["causes"]]
    extra_causes = failures("extras") + failures("toc-audit")
    detail: Dict[str, str] = {}
    if any(not out[n]["ok"] for n in ("coverage", "notifications", "events", "handins")):
        why = _first_cause([c for n in ("authentication", "coverage") for c in out[n]["causes"]])
        if why in ("gap", "other", "none"):
            total = sum(counts.values())
            why = "gaps:%d" % total if readable and total else "missing-report" if not readable else why
        detail["coverage"] = why
    toc = [d for outcome, _, d in stages.get("toc-audit", []) if outcome != "ok"]
    if toc:
        detail["toc"] = toc[0] or "unknown"
    out["extras"] = {"ok": not extra_causes, "causes": extra_causes}
    ok = not deadline_causes
    return {"stages": out, "deadlines": "ok" if ok else "failed", "extras": "failed" if extra_causes else "ok",
            "cause": _first_cause(deadline_causes if not ok else extra_causes), "detail": detail}


def _extras_cause(last: Dict[str, Any]) -> str:
    """Why the extras of an earlier record failed; `none` when they did not."""
    if last.get("extras") != "failed":
        return "none"
    cause = last.get("extras_cause")
    if (not cause or cause == "none") and last.get("deadlines") == "ok":
        cause = last.get("cause")  # a record from before extras_cause: its cause was that of the extras
    return cause if cause and cause != "none" else "other"


def _write_state(term: Path, state: Dict[str, Any]) -> None:
    term.mkdir(parents=True, exist_ok=True)
    scratch = term / (STATUS_FILE + ".tmp")
    scratch.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(scratch, term / STATUS_FILE)


def _start(args: argparse.Namespace) -> int:
    """Record the run as unfinished before its first step, so that a run cut off anywhere is noticed."""
    term = Path(args.term_dir)
    state = _read_state(term)
    previous = state.get("last_run") or {}
    state["last_run"] = {"run_id": args.run_id, "at": datetime.now().astimezone().isoformat(timespec="seconds"),
                         "mode": args.mode, "finished": False, "deadlines": "failed", "cause": "other",
                         "deadlines_cause": "other", "extras": previous.get("extras", "ok"),
                         "extras_cause": _extras_cause(previous)}
    _write_state(term, state)
    return 0


def _result(args: argparse.Namespace) -> int:
    term = Path(args.term_dir)
    stages = _read_stages(Path(args.stages))
    signed_out = False
    registry = chores = None
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import chores
        import courses
        registry = courses.Registry(term)
        since = datetime.fromisoformat(re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", args.since))
        signed_out = any(c.get("status") == "open" and c.get("ref") == chores.SIGNIN_REF
                         and datetime.fromisoformat(c["updated"]) >= since for c in chores.load(registry))
    except Exception as exc:  # noqa: BLE001 - the result must still be written
        print("note: chores not read (%s)" % type(exc).__name__)
    res = evaluate(stages, _coverage_gaps(Path(args.coverage_log)), signed_out, args.interim)
    if args.interim and registry is not None:
        try:
            ok = {n for n, s in res["stages"].items() if s["ok"]}
            if "authentication" in ok:
                chores.resolve(registry, "open-chrome")
                if "coverage" in ok:
                    chores.resolve(registry, chores.SIGNIN_REF)
            if "calendar" in ok:
                chores.resolve(registry, "calendar-sync")
                chores.resolve(registry, "calendar-helper")
            if "toc-audit" in stages and all(o == "ok" for o, _, _ in stages["toc-audit"]):
                chores.resolve(registry, "toc-audit")
            if "signed-out" in res["stages"]["authentication"]["causes"]:
                chores.add_chore(registry, course=chores.GENERAL, kind="manual", ref=chores.SIGNIN_REF,
                                 title="Sign in to Lemida in Chrome")
        except Exception as exc:  # noqa: BLE001
            with Path(args.stages).open("a", encoding="utf-8") as handle:
                handle.write("local-writes\tfailed\tother\t%s\n" % type(exc).__name__)

    state = _read_state(term)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    previous = state.get("last_run") or {}
    res["deadlines_cause"] = res["cause"] if res["deadlines"] == "failed" else "none"
    res["extras_cause"] = _first_cause(res["stages"]["extras"]["causes"])
    if args.mode != "full":  # the extras were not run: keep what is known about them, their cause included
        res["extras"] = previous.get("extras", "ok")
        res["extras_cause"] = _extras_cause(previous)
        res["stages"].pop("extras")
        if res["deadlines"] == "ok":
            res["cause"] = res["extras_cause"]
    # the interim result is what the digest shows; the run is finished only once the server copy has had its turn
    state["last_run"] = {"run_id": args.run_id, "at": now, "mode": args.mode, "finished": not args.interim, **res}
    carried = any(detail == "carried" for _, _, detail in stages.get("coverage", []))
    if not carried and all(res["stages"][n]["ok"] for n in ("coverage", "notifications", "events", "handins")):
        state["read_at"] = now
    if res["deadlines"] == "ok" and not args.interim:
        state["last_success"] = {"run_id": args.run_id, "at": now}
    _write_state(term, state)

    for name, stage in res["stages"].items():
        word = "ok" if stage["ok"] else "absent" if stage.get("absent") else "failed"
        causes = ",".join(dict.fromkeys(stage["causes"]))
        print("result %s=%s%s" % (name, word, " cause=" + causes if causes else ""))
    print(" ".join(["deadlines=%s" % res["deadlines"], "extras=%s" % res["extras"], "cause=%s" % res["cause"]]
                   + ["%s=%s" % item for item in res["detail"].items()]))
    return 0 if res["deadlines"] == "ok" else 1


def _retry_due(args: argparse.Namespace) -> int:
    """Exit 0 and say what is left (`scan`, or `publish <run id>`) when last night's deadlines failed for a passing reason,
    or the run was stopped before it finished."""
    last = _read_state(Path(args.term_dir)).get("last_run") or {}
    try:
        age = datetime.now().astimezone() - datetime.fromisoformat(last["at"])
    except (KeyError, ValueError, TypeError):
        return 1
    stopped = last.get("finished") is False  # killed before the final result
    if last.get("mode") == "retry" or not (stopped or (last.get("deadlines") == "failed" and last.get("cause") in PASSING)):
        return 1
    if age.total_seconds() > 20 * 3600:
        return 1
    stages = last.get("stages") or {}
    read = all((stages.get(n) or {}).get("ok") for n in ("authentication", "coverage", "notifications", "events", "handins"))
    print("publish %s" % last.get("run_id", "") if read else "scan")
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="nightly.py")
    sub = parser.add_subparsers(dest="command", required=True)
    result = sub.add_parser("result")
    for name in ("--term-dir", "--stages", "--coverage-log", "--run-id", "--since"):
        result.add_argument(name, required=True)
    result.add_argument("--mode", choices=["full", "deadlines", "retry"], default="full")
    result.add_argument("--interim", action="store_true")
    start = sub.add_parser("start")
    for name in ("--term-dir", "--run-id"):
        start.add_argument(name, required=True)
    start.add_argument("--mode", choices=["full", "deadlines", "retry"], default="full")
    sub.add_parser("retry-due").add_argument("--term-dir", required=True)
    args = parser.parse_args(argv)
    return {"start": _start, "result": _result, "retry-due": _retry_due}[args.command](args)


def add_parser(sub) -> None:
    nightly = sub.add_parser("nightly", help="choose the nightly run time, turn the schedule off, or run it now")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--launch-agents-dir", help="LaunchAgents folder (default ~/Library/LaunchAgents)")
    shared.add_argument("--launchctl", help="launchctl program to call (default launchctl)")
    shared.add_argument("--no-load", action="store_true", help="write or rename the plist without calling launchctl")
    shared.add_argument("--platform", default=sys.platform, help="darwin manages a LaunchAgent; anything else prints a cron line")
    shared.add_argument("--label", help="LaunchAgent label (default: the existing plist's, else %s)" % DEFAULT_LABEL)
    actions = nightly.add_subparsers(dest="nightly_command", required=True)
    st = actions.add_parser("status", parents=[shared], help="is the nightly run scheduled, and when did it last run")
    st.add_argument("--json", action="store_true")
    se = actions.add_parser("set", parents=[shared], help="schedule the nightly run at HH:MM every day")
    se.add_argument("--time", required=True, help="24-hour HH:MM, for example 03:30")
    se.add_argument("--script", help="the nightly script (default: the existing plist's, else ~/.academic-writer/bin/%s)" % SCRIPT_NAME)
    actions.add_parser("off", parents=[shared], help="turn the schedule off; the run is then on demand only")
    rn = actions.add_parser("run-now", parents=[shared], help="run the nightly script now, in the foreground")
    rn.add_argument("--script", help="the nightly script (default: the plist's, else ~/.academic-writer/bin/%s)" % SCRIPT_NAME)
    rn.add_argument("--dry", action="store_true", help="print the planned steps without running them (COURSES_DRY=1)")
    rn.add_argument("--deadlines", action="store_true", help="only the deadline part (use after signing in to Lemida)")
    re_ = actions.add_parser("retry", parents=[shared], help="the 08:00 retry after a night whose deadlines failed for a passing reason")
    re_.add_argument("retry_action", choices=["on", "off", "status"])
    re_.add_argument("--script", help="the nightly script (default: the nightly plist's)")
    wa = actions.add_parser("watch", parents=[shared], help="run extraction and the Trove ingest as soon as the dashboard asks for it")
    wa.add_argument("watch_action", choices=["on", "off", "status"])
    wa.add_argument("--script", help="the nightly script (default: the nightly plist's, else ~/.academic-writer/bin/%s)" % SCRIPT_NAME)
    wa.add_argument("--term-dir", help="the term folder whose queue/extract/ is watched (default: the current term)")
    wa.add_argument("--json", action="store_true", help="status as JSON")


def run(args: argparse.Namespace) -> int:
    handlers = {"status": _status, "set": _set, "off": _off, "run-now": _run_now, "watch": _watch,
                "retry": _retry}
    return handlers[args.nightly_command](args)


if __name__ == "__main__":
    sys.exit(main())
