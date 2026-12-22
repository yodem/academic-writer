"""Shared helpers for the podcast voice engines. Standard library only, Python 3.9-safe.

Used two ways: the backends (main process) import it for the engine home, the worker call and the
shared Backend base class; the worker scripts (run in an engine's own venv) import it for the job file,
WAV and duration helpers. It must never import an engine package.

Worker protocol: ``<venv python> <engine>_worker.py <job.json>``. The job holds ``result`` (a path), ``out``
(the WAV to write), ``turns`` and engine settings; the worker writes ``{"durationsMs": [...]}`` or
``{"error": "plain words"}`` (and ``"code"``, the class of the error, when the engine names one) to the result
path and exits 0 or 1.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import re
import struct
import sys
import wave
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

WORKERS_DIR = Path(__file__).resolve().parent
PODCAST_DIR = WORKERS_DIR.parent
sys.path.insert(0, str(WORKERS_DIR))
import procs  # noqa: E402


class EngineError(Exception):
    """A voice engine problem in plain words; ``code`` names its class when the engine tells them apart."""
    code = ""


# ------------------------------------------------------------------ where engines live

def podcast_home(env: Optional[Mapping[str, str]] = None) -> Path:
    """AW_PODCAST_HOME (tests and dev), else <CLAUDE_PLUGIN_DATA>/podcast. Nothing is ever written elsewhere."""
    env = os.environ if env is None else env
    named = (env.get("AW_PODCAST_HOME") or "").strip()
    if named:
        return Path(named).expanduser()
    data = (env.get("CLAUDE_PLUGIN_DATA") or "").strip()
    if data:
        return Path(data).expanduser() / "podcast"
    raise EngineError("The folder for voice engines is not known: the plugin data folder is not set.")


def engine_home(engine: str, env: Optional[Mapping[str, str]] = None) -> Path:
    return podcast_home(env) / engine


def venv_python(venv: Path) -> Path:
    if os.name == "nt":
        return venv / "Scripts" / "python.exe"
    return venv / "bin" / "python"


def is_installed(engine: str, env: Optional[Mapping[str, str]] = None) -> bool:
    try:
        return (engine_home(engine, env) / "installed.json").is_file()
    except EngineError:
        return False


# ------------------------------------------------------------------ job files (both sides)

def read_job(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_result(job: Mapping[str, Any], payload: Mapping[str, Any]) -> None:
    with open(job["result"], "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)


KEY_VARS = procs.KEY_VARS


def google_api_key(env: Optional[Mapping[str, str]] = None) -> str:
    """The Gemini key the plugin holds, found the way the rest of the plugin finds it: GOOGLE_API_KEY (the
    session-env hook exports the plugin's own setting under that name), else the author's GEMINI_API_KEY
    (src/cli/src/library/install.ts). Trimmed; "" when there is none. No file is read."""
    env = os.environ if env is None else env
    for name in KEY_VARS[:2]:  # the other names are only kept out of children and messages
        value = (env.get(name) or "").strip()
        if value:
            return value
    return ""


def scrub(message: str) -> str:
    """Never let an API key reach a log or a result file."""
    for name in KEY_VARS:
        key = (os.environ.get(name) or "").strip()
        if key:
            message = message.replace(key, "***")
    return re.sub(r"([?&]key=)[^&\s'\"]+", r"\1***", message, flags=re.I)


def worker_main(fn: Callable[[Dict[str, Any]], List[int]], argv: Optional[Sequence[str]] = None) -> int:
    """Run ``fn(job)`` -> per-turn durations in ms; report through the result file."""
    argv = list(sys.argv if argv is None else argv)
    if len(argv) < 2:
        print("usage: <worker> <job.json>", file=sys.stderr)
        return 2
    job = read_job(argv[1])
    try:
        durations = fn(job)
    except Exception as exc:  # the engine's own errors are many; all become one plain line
        text = scrub(str(exc)).strip()
        payload = {"error": text.splitlines()[0][:300] if text else exc.__class__.__name__}
        code = getattr(exc, "code", None)
        if isinstance(code, str) and code:  # HTTP errors carry a number here: that is not a class of ours
            payload["code"] = code
        write_result(job, payload)
        return 1
    write_result(job, {"durationsMs": [int(d) for d in durations]})
    return 0


def report(job: Mapping[str, Any], done: int, total: int) -> None:
    """Tell the parent how far the worker is (``done`` of ``total`` lines): one appended line, which also shows
    that the worker is alive. Nothing happens for a job with no progress file."""
    if job.get("progress"):
        with contextlib.suppress(OSError), open(job["progress"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"done": done, "total": total}) + "\n")


def words(turn: Mapping[str, Any]) -> int:
    return len(str(turn.get("text", "")).split())


# ------------------------------------------------------------------ pronunciation list

def pronunciation_file() -> Path:
    """The pronunciation list, found the same way in the source and the built plugin:
    scripts/podcast/workers -> ../../../skills/write/references/podcast-pronunciation.json."""
    return PODCAST_DIR.parent.parent / "skills" / "write" / "references" / "podcast-pronunciation.json"


def pronounce(text: str, engine: str, lang: str, path: Optional[Path] = None) -> str:
    """Respell whole words from the pronunciation list for this engine and language.

    A missing or unreadable list, or no entries, leaves the text unchanged. The match is case-sensitive and
    never touches part of a longer word ("Kantian" keeps its letters when "Kant" is listed).
    """
    try:
        data = json.loads((path or pronunciation_file()).read_text(encoding="utf-8"))
        table = data[engine][lang]
    except (OSError, ValueError, KeyError, TypeError):
        return text
    if not isinstance(table, dict):
        return text
    for written in sorted(table, key=len, reverse=True):
        if not written:
            continue
        text = re.sub(r"(?<!\w)" + re.escape(written) + r"(?!\w)", lambda _m, r=str(table[written]): r, text)
    return text


# ------------------------------------------------------------------ audio helpers

def parse_wav(data: bytes) -> Tuple[int, int, bytes]:
    """(sample rate, channels, 16-bit PCM frames) from WAV bytes. Tolerant of streaming headers whose sizes are wrong."""
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise EngineError("The audio is not a WAV file.")
    rate, channels, bits = 24000, 1, 16
    pos = 12
    while pos + 8 <= len(data):
        cid = data[pos:pos + 4]
        size = struct.unpack("<I", data[pos + 4:pos + 8])[0]
        body = pos + 8
        if cid == b"fmt " and body + 16 <= len(data):
            _fmt, channels, rate, _br, _ba, bits = struct.unpack("<HHIIHH", data[body:body + 16])
        elif cid == b"data":
            # a wrong size (0xFFFFFFFF, or 0 from a header written before the audio) means "to the end"
            end = min(len(data), body + size) if size else len(data)
            if bits != 16:
                raise EngineError("The audio is not 16-bit.")
            frames = data[body:end]
            return rate, channels, frames[:len(frames) - len(frames) % (2 * max(1, channels))]
        pos = body + size + (size & 1)
    raise EngineError("The WAV file has no audio in it.")


def write_wav(path: str, pcm: bytes, rate: int, channels: int = 1) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def pcm_ms(pcm: bytes, rate: int, channels: int = 1) -> int:
    return int(round(len(pcm) / (2.0 * channels) * 1000.0 / rate))


def split_ms(total_ms: int, texts: Sequence[str]) -> List[int]:
    """Split one audio's length across turns in proportion to their word counts.

    Used when an engine returns a single audio for several turns (Gemini): the split is an estimate, not a
    measurement. The result sums exactly to total_ms; every turn has at least one word of weight.
    """
    weights = [max(1, len(str(t).split())) for t in texts]
    whole = float(sum(weights)) or 1.0
    out: List[int] = []
    acc_w = 0
    acc_ms = 0
    for w in weights:
        acc_w += w
        edge = int(round(total_ms * acc_w / whole))
        out.append(edge - acc_ms)
        acc_ms = edge
    return out


def retry_waits(attempts: int, first_s: float, max_s: Optional[float]) -> List[float]:
    """The longest wait after each failed try: ``first_s``, doubled each time up to ``max_s``. With no ``max_s``
    every wait is ``first_s``."""
    count = max(1, int(attempts)) - 1
    if max_s is None:
        return [first_s] * count
    return [min(max_s, first_s * 2 ** i) for i in range(count)]


def with_retries(fn: Callable[[], Any], attempts: int, wait_s: float,
                 sleep: Callable[[float], None], max_s: Optional[float] = None, jitter: float = 0.0,
                 rand: Callable[[], float] = random.random) -> Any:
    """Call fn up to ``attempts`` times, sleeping between tries (see ``retry_waits``); raise the last error.
    Each wait is shortened by a random part of up to ``jitter`` of it."""
    waits = retry_waits(attempts, wait_s, max_s)
    last: Optional[BaseException] = None
    for i in range(len(waits) + 1):
        try:
            return fn()
        except Exception as exc:
            last = exc
            if i < len(waits):
                sleep(waits[i] * (1 - jitter * rand()))
    assert last is not None
    raise last


# ------------------------------------------------------------------ finished lines (Edge)

LINE_FORMAT = 1  # raise it when a saved line would no longer sound the same as a newly spoken one
LINE_FILE = re.compile(r"[0-9a-f]{64}(\.wav|\.\d+\.part)\Z")  # a saved or half-saved line, by line_key


def line_key(text: str, voice: str, rate: int) -> str:
    """Names a finished line by everything that changes its sound. Edge is asked for no rate, pitch or volume."""
    what = json.dumps([LINE_FORMAT, text, voice, int(rate)], ensure_ascii=False)
    return hashlib.sha256(what.encode("utf-8")).hexdigest()


def load_line(folder: str, key: str, rate: int) -> Optional[bytes]:
    """The saved audio of a line, or None when there is none that is whole, mono, 16-bit and at ``rate``."""
    try:
        with wave.open(os.path.join(folder, key + ".wav"), "rb") as w:
            frames = w.getnframes()
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, int(rate)) or not frames:
                return None
            data = w.readframes(frames)
    except (OSError, EOFError, wave.Error):
        return None
    return data if len(data) == frames * 2 else None


def save_line(folder: str, key: str, pcm: bytes, rate: int) -> None:
    """Keep a finished line: written under another name, then renamed, so a half-written file is never read.
    A line that cannot be saved is only spoken again next time."""
    if not pcm:
        return
    part = os.path.join(folder, "%s.%d.part" % (key, os.getpid()))
    try:
        os.makedirs(folder, exist_ok=True)
        write_wav(part, pcm, rate)
        os.replace(part, os.path.join(folder, key + ".wav"))
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(part)


# ------------------------------------------------------------------ the Backend base class

def pick_voice(table: Mapping[str, Any], language: str, gender: str) -> str:
    """A voice from a thresholds table: {gender: voice}, or {language: {gender: voice}}."""
    if gender in table:
        return str(table[gender])
    by_lang = table.get(language)
    if isinstance(by_lang, dict) and gender in by_lang:
        return str(by_lang[gender])
    raise EngineError("No voice is set for a %s host in language '%s'." % (gender, language))


class EngineBackend:
    """Base for the four real engines: voice choice by host gender, the cloud notice, the worker call."""

    name = ""
    label = ""
    cloud = False
    turn_timing = "exact"   # "chunk" when the engine gives one audio per chunk and the turn lengths are estimates
    service = ""            # shown in the cloud notice, e.g. "Google (Gemini)"
    fallback: Optional[str] = None   # backend name render.py may switch to when a chunk fails
    worker = ""             # file name under workers/
    error: type = RuntimeError   # the backends package's BackendError, set by each engine module
    needs_key = False            # True only for Gemini: its worker keeps the API key
    cache_dir: Optional[Path] = None  # set by render.py: where finished lines are kept (only Edge uses it)
    on_progress: Optional[Callable[[Optional[Dict[str, Any]], float], None]] = None  # set by render.py

    def __init__(self, thresholds: Dict[str, Any], language: str) -> None:
        self.thresholds = thresholds
        self.language = language
        self.cfg = dict((thresholds.get("engines") or {}).get(self.name) or {})
        if not self.cfg:
            raise self.error("No settings for the %s voice engine." % self.label)
        self._announced = False
        self._names: Dict[str, str] = {}

    # -- voices
    def voices(self, episode: Dict[str, Any]) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for spk, host in sorted(episode["hosts"].items()):
            try:
                out[spk] = pick_voice(self.cfg.get("voices") or {}, self.language, str(host.get("gender")))
            except EngineError as exc:
                raise self.error(str(exc))
            self._names[spk] = str(host.get("name") or spk)
        return out

    # -- cloud notice, once per run
    def announce(self) -> None:
        if self.cloud and not self._announced:
            self._announced = True
            procs.tell("This sends the episode text to %s." % self.service)

    # -- the worker
    def installed(self) -> bool:
        return is_installed(self.name)

    def preflight(self) -> None:
        """Called by render.py before any chunk is rendered: raise ``self.error`` in plain words when this engine
        cannot run for a reason that is known up front (a missing key). The default has nothing to check."""

    # -- time limits
    def timeouts(self) -> Dict[str, Any]:
        return procs.limits(self.thresholds)

    def seconds_per_word(self) -> float:
        return float(self.timeouts()["localSecondsPerWord"])

    def limits(self, turns: Sequence[Mapping[str, Any]]) -> Dict[str, float]:
        """The runner's limits for one call: these engines report each line, so they have a no-progress limit,
        and the total grows with the words to speak."""
        t = self.timeouts()
        per_word = self.seconds_per_word()
        counts = [words(turn) for turn in turns] or [0]
        return {"total_s": t["startSeconds"] + t["voiceBaseSeconds"] + sum(counts) * per_word,
                "stall_s": t["stallSeconds"] + max(counts) * per_word,
                "start_s": t["startSeconds"]}

    def _timed_out(self, exc: "procs.ProcTimeout") -> Exception:
        if exc.kind == "stalled":
            text = "%s stopped making progress for %s, so it was stopped" % (self.label, procs.duration(exc.seconds))
        else:
            text = "%s was still speaking after %s, so it was stopped" % (self.label, procs.duration(exc.seconds))
        err = self.error(text)
        err.timed_out = True
        return err

    def child_env(self, env: Dict[str, str]) -> Dict[str, str]:
        """The worker's environment: a copy of ours with no API key in it. An engine that needs a key adds it."""
        for name in KEY_VARS:
            env.pop(name, None)
        return env

    def _invoke(self, job: Dict[str, Any]) -> Dict[str, Any]:
        """Run the engine's worker with its own venv's Python; return the parsed result file."""
        try:
            home = engine_home(self.name)
        except EngineError as exc:
            raise self.error(str(exc))
        if not (home / "installed.json").is_file():
            raise self.error("%s is not installed yet. /academic-writer:write podcast installs it after asking."
                             % self.label)
        py = venv_python(home / "venv")
        out = str(job["out"])
        job_path = out + ".job.json"
        job["result"] = out + ".result.json"
        limits = self.limits(job.get("turns") or [])
        if limits.get("stall_s"):
            job["progress"] = out + ".progress"
        Path(job_path).write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ)
        env["HF_HOME"] = str(home / "hf")
        env["PYTHONIOENCODING"] = "utf-8"
        env = self.child_env(env)
        try:
            proc = procs.run([str(py), str(WORKERS_DIR / self.worker), job_path], env=env, keys=self.needs_key,
                             progress_file=job.get("progress"), on_progress=self.on_progress,
                             settings=self.timeouts(), **limits)
            try:
                result = json.loads(Path(job["result"]).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                result = None
            if result is None or (proc.returncode != 0 and "error" not in result):
                # it died before it could say why; what it printed is a traceback, not for the author
                result = {"error": "%s stopped unexpectedly before it finished" % self.label}
        except procs.ProcTimeout as exc:
            raise self._timed_out(exc)
        except OSError as exc:
            raise self.error("could not start %s: %s" % (self.label, exc))
        finally:
            for p in (job_path, job["result"], job.get("progress")):
                try:
                    if p:
                        os.remove(p)
                except OSError:
                    pass
        return result

    def run_job(self, job: Dict[str, Any], expect: int) -> List[int]:
        result = self._invoke(job)
        if "error" in result:
            err = self.error(scrub(str(result["error"])))
            err.code = str(result.get("code") or "")
            raise err
        durations = [int(d) for d in result.get("durationsMs", [])]
        if len(durations) != expect:
            raise self.error("%s returned %d timings for %d turns" % (self.label, len(durations), expect))
        return durations
