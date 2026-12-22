"""The only place the podcast scripts start another program. Standard library only, Python 3.9-safe.

``run`` gives every program a total time limit, and optionally a no-progress limit watched through a progress file.
The program writes to temporary files, never pipes, so something it leaves running cannot hold the caller. It runs
in its own session (Windows: process group), and a timeout, Ctrl-C or a stop signal ends it together with its
children. The API key variables are removed from its environment unless the caller asks to keep them.
The limits are thresholds.json podcast.timeouts.

Import it as ``import procs`` with this folder on sys.path, so there is one copy of its exceptions.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

WINDOWS = os.name == "nt"
# scripts/podcast/workers/procs.py -> <plugin root>/thresholds.json, the same in src and the built plugin
BUNDLED = Path(__file__).resolve().parents[3] / "thresholds.json"
# every name the Gemini key goes by: removed from a child's environment and masked in its messages
KEY_VARS = ("GOOGLE_API_KEY", "GEMINI_API_KEY", "CLAUDE_PLUGIN_OPTION_GOOGLE_API_KEY", "USER_CONFIG_GOOGLE_API_KEY")


class ProcError(Exception):
    pass


class ProcTimeout(ProcError):
    """``kind`` is "total" (ran too long) or "stalled" (no progress); ``seconds`` is the limit that was passed."""

    def __init__(self, kind: str, seconds: float) -> None:
        super().__init__("%s limit of %s passed" % (kind, duration(seconds)))
        self.kind = kind
        self.seconds = seconds


class ProcFailed(ProcError):
    def __init__(self, returncode: int, stderr: str) -> None:
        super().__init__("exit %d" % returncode)
        self.returncode = returncode
        self.stderr = stderr


class Stopped(BaseException):
    """A stop signal. Not an Exception, so no error handler on the way out swallows it."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


def limits(thresholds: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The bundled podcast.timeouts, with any keys from ``thresholds`` (a podcast settings dict) on top."""
    out = dict(json.loads(BUNDLED.read_text(encoding="utf-8"))["podcast"]["timeouts"])
    out.update((thresholds or {}).get("timeouts") or {})
    return out


def duration(seconds: float) -> str:
    n, unit = int(round(seconds)), "second"
    if n >= 120:
        n, unit = int(round(seconds / 60.0)), "minute"
    return "%d %s%s" % (n, unit, "" if n == 1 else "s")


def tell(line: str) -> None:
    """A line about how the work is going, on stderr. Best effort: a closed pipe or a console that cannot show
    a letter must not stop the work."""
    try:
        print(line, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass


# ------------------------------------------------------------------ stop signals

_hold = False                    # True while a child is being started: act on a signal once we know its id
_pending: Optional[int] = None   # the first stop signal; later ones are ignored while we clean up


def _raise_stop() -> None:
    if _pending == signal.SIGINT:
        raise KeyboardInterrupt
    raise Stopped(int(_pending or 0))


def _on_signal(signum: int, _frame: Any) -> None:
    global _pending
    if _pending is None:
        _pending = signum
        if not _hold:
            _raise_stop()


def stoppable(main: Callable[[], int]) -> int:
    """Run an entry point so that Ctrl-C and stop signals unwind through its cleanup: exit 130 for Ctrl-C,
    128 + the signal number otherwise (143 for SIGTERM), with one plain line. Handlers are only set in the main
    thread and are put back afterwards. SIGINT is taken even when it was ignored (a background job); an ignored
    SIGHUP (nohup) is left alone."""
    global _pending
    old: Dict[int, Any] = {}
    if threading.current_thread() is threading.main_thread():
        _pending = None
        for name in ("SIGINT", "SIGTERM", "SIGHUP"):
            signum = getattr(signal, name, None)
            if signum is None or (name == "SIGHUP" and signal.getsignal(signum) == signal.SIG_IGN):
                continue
            old[signum] = signal.signal(signum, _on_signal)
    try:
        return main()
    except KeyboardInterrupt:
        print("Stopped before it finished.", file=sys.stderr)
        return 130
    except Stopped as exc:
        print("Stopped before it finished.", file=sys.stderr)
        return 128 + exc.signum
    finally:
        for signum, handler in old.items():
            signal.signal(signum, signal.SIG_DFL if handler is None else handler)
        _pending = None


# ------------------------------------------------------------------ running

def _signal_group(pid: int, signum: int) -> None:
    try:
        os.killpg(pid, signum)
    except (ProcessLookupError, PermissionError):  # already gone (macOS answers PermissionError for zombies)
        pass


def _kill(proc: Any, own_group: bool, settings: Mapping[str, Any]) -> None:
    if not own_group:  # it shares our group: stop only the child
        proc.kill()
        proc.wait()
        return
    if WINDOWS:
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=settings["graceSeconds"])
        except (OSError, subprocess.SubprocessError):
            pass
        proc.kill()
        proc.wait()
        return
    _signal_group(proc.pid, signal.SIGTERM)
    try:
        proc.wait(timeout=settings["graceSeconds"])
    except subprocess.TimeoutExpired:
        pass
    finally:  # also when the leader left at once: a child that ignores SIGTERM must not survive it
        _signal_group(proc.pid, signal.SIGKILL)
        proc.wait()


def _last_record(path: str) -> Optional[Dict[str, Any]]:
    """The last whole line of a progress file."""
    try:
        with open(path, "rb") as fh:
            lines = fh.read().split(b"\n")[:-1]  # what follows the last newline is still being written
        record = json.loads(lines[-1].decode("utf-8"))
    except (OSError, ValueError, IndexError):
        return None
    return record if isinstance(record, dict) else None


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _wait(proc: Any, total_s: float, stall_s: Optional[float], start_s: Optional[float],
          progress_file: Optional[str], on_progress: Optional[Callable[[Optional[Dict[str, Any]], float], None]],
          settings: Mapping[str, Any]) -> int:
    started = changed = told = time.monotonic()
    size = 0
    while True:
        code = proc.poll()
        if code is not None:
            return code
        now = time.monotonic()
        if progress_file:
            grown = _size(progress_file)
            if grown != size:
                size, changed = grown, now
        late: Optional[ProcTimeout] = None
        if now - started >= total_s:
            late = ProcTimeout("total", total_s)
        elif progress_file and stall_s:
            allowed = stall_s if size else (start_s or stall_s)
            if now - changed >= allowed:
                late = ProcTimeout("stalled", allowed)
        if late is not None:
            code = proc.poll()  # it may have finished right at the deadline
            if code is not None:
                return code
            raise late
        if on_progress is not None and now - told >= settings["progressSeconds"]:
            told = now
            try:
                on_progress(_last_record(progress_file) if progress_file else None, now - started)
            except Exception:  # a message that cannot be shown is no reason to stop a healthy program
                pass
        time.sleep(settings["pollSeconds"])


def run(cmd: Sequence[str], *, total_s: float, stall_s: Optional[float] = None, start_s: Optional[float] = None,
        progress_file: Optional[str] = None,
        on_progress: Optional[Callable[[Optional[Dict[str, Any]], float], None]] = None,
        env: Optional[Mapping[str, str]] = None, cwd: Optional[str] = None, keys: bool = False,
        own_group: bool = True, check: bool = False, text: bool = True,
        settings: Optional[Mapping[str, Any]] = None) -> "subprocess.CompletedProcess[Any]":
    """Run ``cmd`` to its end and return its exit code and output (text, or bytes with ``text=False``).

    total_s      the most seconds it may take.
    stall_s      with progress_file: the most seconds without the file growing; start_s is the limit before the
                 first write (loading a model is slow).
    on_progress  called about every progressSeconds with the last progress record (or None) and the seconds so far.
    keys         keep the API key variables in its environment.
    own_group    False leaves it in our process group, for a helper started inside a worker, so that stopping the
                 worker's group stops it too.
    check        raise ProcFailed on a non-zero exit.
    Raises ProcTimeout after stopping it, and OSError when it cannot be started.
    """
    global _hold
    settings = settings or limits()
    child_env = dict(os.environ if env is None else env)
    if not keys:
        for name in KEY_VARS:
            child_env.pop(name, None)
    options: Dict[str, Any] = {}
    if own_group:
        if WINDOWS:
            options["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        else:
            options["start_new_session"] = True
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = None
        try:
            _hold = True
            try:
                proc = subprocess.Popen(list(cmd), stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                        env=child_env, cwd=cwd, **options)
            finally:
                _hold = False
            if _pending is not None:
                _raise_stop()
            code = _wait(proc, total_s, stall_s, start_s, progress_file, on_progress, settings)
            if code != 0 and own_group and not WINDOWS:
                _signal_group(proc.pid, signal.SIGKILL)  # it crashed: a helper it started may still be running
        except BaseException:
            if proc is not None:
                _kill(proc, own_group, settings)
            raise
        outputs: List[Any] = []
        for fh in (out, err):
            fh.seek(0)
            data = fh.read()
            outputs.append(data.decode("utf-8", "replace") if text else data)
    if check and code != 0:
        stderr = outputs[1] if text else outputs[1].decode("utf-8", "replace")
        raise ProcFailed(code, stderr)
    return subprocess.CompletedProcess(list(cmd), code, outputs[0], outputs[1])
