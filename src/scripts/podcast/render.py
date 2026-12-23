#!/usr/bin/env python3
"""Render a podcast episode: audit gate, chunk, speak, assemble, write MP3 and show notes.

Usage: render.py <episode.json> --out <dir> [--backend gemini] [--fallback bluetts|kokoro|edge|none]
                 [--profile path] [--final] [--thresholds path] [--evidence path]
                 [--keep-audio DIR | --from-audio DIR] [--gemini-tier free|paid [--paid-yes]] [--headroom-db DB]

Exit codes: 0 done, 1 runtime error, 2 audit gate refused (or bad arguments), 3 nothing was sent to Gemini: its key
tier is not stated, or it is a paid key and the author has not said yes to the price.
A key's tier cannot be read from the key, so a Gemini render needs it stated (the flag, or "geminiTier" in the
profile). A paid render prints the price first and needs --paid-yes every time.
The gate has no bypass: every turn, claim or not, must have audit.status "pass".
The episode and the evidence are checked before any audio. The three output files are replaced as one set
(publish.py). Edge keeps each finished line in <out>/work/edge-lines, so a render that stopped continues; after a
successful render in which Edge spoke those lines are removed, and the folder too if nothing else is in it. --keep-audio copies the spoken parts to DIR; --from-audio assembles from such
a folder without speaking again, and only for the same spoken text, speakers and language.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import sys
import tempfile
import uuid
import wave
from pathlib import Path, PureWindowsPath
from typing import Any, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import assemble  # noqa: E402
import backends  # noqa: E402
import chunking  # noqa: E402
import locate  # noqa: E402
import procs  # noqa: E402  (backends puts workers/ on the path)
import publish  # noqa: E402
from workers import wcommon  # noqa: E402

DEFAULT_THRESHOLDS = HERE.parent.parent / "thresholds.json"
SCHEMA_NAME = "podcast-episode.schema.json"
AUDIO_RECORD = "audio.json"
KEPT_WAV = re.compile(r"chunk-\d{3,}(-[0-9a-f]{8})?\.wav\Z")  # the part files of a kept set
UNFINISHED = "unfinished-"  # inside --keep-audio: new parts wait there until all of them are spoken
SAVED_LINES = Path("work") / "edge-lines"
PARTS = "parts-"  # the folder of spoken parts inside a staging folder
ROOM_STEP_DB = 3.0  # how much more room under the peak a further try from kept parts starts with
MAX_HEADROOM_DB = 24.0  # the most --headroom-db takes


class RenderError(Exception):
    pass


class PriceError(RenderError):
    """Gemini may charge for this render and the author has not agreed to that."""


def _list(value: Any) -> List[Any]:
    return value if isinstance(value, list) else []


def gate(episode: Any) -> List[str]:
    """Ids of turns that may not be rendered: no audit, an audit that is not pass, or a pass given to a line that
    has changed since (its "sha" no longer matches; an audit without one is accepted). Every turn is gated: the
    auditor also fails factual statements in framing and question turns. Anything that is not shaped like a turn
    is left to ``validate``, which refuses it."""
    from intent import turn_hash
    refused: List[str] = []
    for seg in _list(episode.get("segments") if isinstance(episode, dict) else None):
        for turn in _list(seg.get("turns") if isinstance(seg, dict) else None):
            if not isinstance(turn, dict):
                continue
            audit = turn.get("audit")
            if not isinstance(audit, dict) or audit.get("status") != "pass":
                refused.append(str(turn.get("id", "?")))
            elif "sha" in audit and audit["sha"] != turn_hash(turn):
                refused.append("%s (changed after it was checked)" % turn.get("id", "?"))
    return refused


def find_schema() -> Optional[Path]:
    p = HERE.parent.parent / "skills" / "write" / "references" / SCHEMA_NAME
    return p if p.is_file() else None


_TYPES = {"object": (dict, "a group of fields"), "array": (list, "a list"), "string": (str, "text"),
          "boolean": (bool, "true or false")}


def _invalid(where: str, problem: str) -> RenderError:
    return RenderError("the episode file is not valid: %s %s" % (where, problem))


def check_schema(value: Any, rule: Dict[str, Any], root: Dict[str, Any], where: str) -> None:
    """The part of JSON Schema the episode schema uses, so the check is the same on every machine (jsonschema is
    not part of standard Python) and the message names the turn."""
    if "$ref" in rule:
        rule = root["$defs"][rule["$ref"].rsplit("/", 1)[1]]
    kind = rule.get("type")
    if kind and not isinstance(value, _TYPES[kind][0]):
        raise _invalid(where, "must be %s" % _TYPES[kind][1])
    if "enum" in rule and value not in rule["enum"]:
        raise _invalid(where, "must be one of: %s" % ", ".join(rule["enum"]))
    if isinstance(value, str):
        if len(value) < rule.get("minLength", 0):
            raise _invalid(where, "is empty")
        if "pattern" in rule and not re.search(rule["pattern"].replace("$", r"\Z"), value):
            raise _invalid(where, "holds a character that is not allowed")
    elif isinstance(value, list):
        if len(value) < rule.get("minItems", 0):
            raise _invalid(where, "is empty")
        for n, item in enumerate(value, 1):
            label = "%s, item %d" % (where, n)
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                for word in ("segment", "turn"):
                    if where.endswith("'%ss'" % word):
                        label = "%s %s" % (word, item["id"])
            if "items" in rule:
                check_schema(item, rule["items"], root, label)
    elif isinstance(value, dict):
        for key in rule.get("required", []):
            if key not in value:
                raise _invalid(where, "has no '%s'" % key)
        if len(value) < rule.get("minProperties", 0):
            raise _invalid(where, "is empty")
        props = rule.get("properties", {})
        extra = rule.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                check_schema(item, props[key], root, "%s, '%s'" % (where, key))
            elif extra is False:
                raise _invalid(where, "has an unknown field '%s'" % key)
            elif isinstance(extra, dict):
                check_schema(item, extra, root, "%s, '%s'" % (where, key))
        cond = rule.get("if")
        if cond and all(value.get(k) == v["const"] for k, v in cond["properties"].items()):
            for key, more in rule["then"]["properties"].items():
                if len(_list(value.get(key))) < more["minItems"]:
                    raise _invalid(where, "is a claim but lists no claims")


def validate(episode: Any) -> None:
    path = find_schema()
    if path is None:
        raise RenderError("the plugin's episode description file is missing: install the plugin again")
    schema = json.loads(path.read_text(encoding="utf-8"))
    check_schema(episode, schema, schema, "the episode")
    segments: List[str] = []
    turns: List[str] = []
    for seg in episode["segments"]:
        if seg["id"] in segments:
            raise _invalid("segment %s" % seg["id"], "appears twice: every segment needs its own id")
        segments.append(seg["id"])
        for turn in seg["turns"]:
            if turn["id"] in turns:
                raise _invalid("turn %s" % turn["id"], "appears twice: every turn needs its own id")
            turns.append(turn["id"])
            if turn["speaker"] not in episode["hosts"]:
                raise _invalid("turn %s" % turn["id"], "has a speaker who is not one of the hosts")


def check_text(value: Any, where: str) -> None:
    """Refuse, before any audio, text that cannot be written as UTF-8 (half of a two-part character)."""
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise RenderError("%s holds a broken character that cannot be saved or spoken: retype that text, then "
                              "run again" % where)
    elif isinstance(value, list):
        for n, item in enumerate(value, 1):
            label = "%s, item %d" % (where, n)
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                label += " (%s)" % locate.plain(item["id"].encode("utf-8", "replace").decode("utf-8"))
            check_text(item, label)
    elif isinstance(value, dict):
        for key, item in value.items():
            check_text(key, "%s, a field name" % where)
            check_text(item, "%s, '%s'" % (where, locate.plain(key)))


def load_evidence(path: str, episode: Dict[str, Any]) -> Dict[str, Any]:
    """The evidence file, holding every passage the claims cite with what the show notes print."""
    def bad(problem: str) -> RenderError:
        return RenderError("the evidence file %s" % problem)
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise bad("could not be read")
    if not isinstance(data, dict) or not isinstance(data.get("passages"), list):
        raise bad("has no list of passages")
    check_text(data, "the evidence file")
    known: Dict[str, Any] = {}
    for p in data["passages"]:
        if not isinstance(p, dict) or not isinstance(p.get("id"), str):
            raise bad("has a passage with no id")
        if p["id"] in known:
            raise bad("gives two passages the id %s: give each passage its own id" % locate.plain(p["id"]))
        known[p["id"]] = p
    for seg in episode["segments"]:
        for turn in seg["turns"]:
            for claim in turn["claims"]:
                for pid in claim["passages"]:
                    if pid not in known:
                        raise bad("has no passage %s, which turn %s cites" % (pid, turn["id"]))
                    for key in ("sourceId", "locator", "quote"):
                        if not isinstance(known[pid].get(key), str):
                            raise bad("gives no %s for passage %s, which turn %s cites" % (key, pid, turn["id"]))
    return data


class Spoken(List[int]):
    """Per-turn durations in ms, plus how far they can be trusted: ``timing`` is the engine's ``turn_timing``.
    ``fallback`` holds the label of the fallback engine when it spoke this chunk instead of the first choice."""
    timing = "exact"
    fallback = ""


def _spoken(durations: List[int], engine: Any) -> "Spoken":
    out = Spoken(durations)
    out.timing = getattr(engine, "turn_timing", "exact")
    return out


def progress_printer(label: str) -> Any:
    """What the runner calls now and then while a part is being spoken."""
    def show(record: Optional[Dict[str, Any]], elapsed: float) -> None:
        if record and record.get("total"):
            procs.tell("  %s: line %s of %s done." % (label, record.get("done"), record["total"]))
        else:
            procs.tell("  %s has been working on this part for %s." % (label, procs.duration(elapsed)))
    return show


def saved_count(backend: Any, turns: List[Dict[str, Any]], voices: Dict[str, str], rate: int) -> int:
    """How many of these lines this engine has kept from an earlier run (only Edge keeps any)."""
    count = getattr(backend, "saved_lines", None)
    return count(turns, voices, rate, backend.cache_dir) if count else 0


def speak_chunk(backend: Any, turns: List[Dict[str, Any]], voices: Dict[str, str], wav: str, rate: int,
                episode: Dict[str, Any], th: Dict[str, Any], language: str,
                fallbacks: Dict[str, Any], fallback: Optional[str] = None, label: str = "") -> "Spoken":
    """Render one chunk; when the backend fails and ``fallback`` names an installed engine, render this chunk with
    that engine instead and say so in one plain line. ``fallback`` None means no fallback was asked for;
    "none" means the author wants a stop instead. ``label`` names the chunk in messages."""
    backend.on_progress = progress_printer(getattr(backend, "label", backend.name))
    told = getattr(backend, "dead", None) is not None  # a rejected key was already reported
    try:
        return _spoken(backend.render_chunk(turns, voices, wav, rate), backend)
    except backends.BackendError as exc:
        reason = str(exc).rstrip(".")
        bad_key = getattr(exc, "code", "") == "bad_key"
        if not fallback:
            raise RenderError(str(exc))
        where = (" on \"%s\"" % label) if label else ""
        if fallback == "none" and bad_key:
            raise RenderError("%s, so nothing was rendered: change the key, or run again with --fallback bluetts, "
                              "kokoro or edge to use another voice." % reason)
        if fallback == "none":
            raise RenderError("%s failed%s (%s). No other voice was used because the fallback is off. Run again "
                              "with --fallback bluetts, kokoro or edge to let another voice cover the part."
                              % (backend.label, where, reason))
        if fallback not in fallbacks:
            try:
                fb = backends.get(fallback, th, language)
                fallbacks[fallback] = (fb, fb.voices(episode)) if fb.installed() else None
            except backends.BackendError:
                fallbacks[fallback] = None
        entry = fallbacks[fallback]
        if entry is None and bad_key:
            raise RenderError("%s, and the fallback voice %s is not installed: change the key, or install that "
                              "voice with install.py %s (the podcast step asks first)."
                              % (reason, fallback, fallback))
        if entry is None:
            raise RenderError("%s failed%s (%s), and the fallback voice %s is not installed. Install it with "
                              "install.py %s (the podcast step asks first), or run with --fallback none to stop "
                              "at the first failure instead."
                              % (backend.label, where, reason, fallback, fallback))
        fb, fb_voices = entry
        fb.cache_dir = getattr(backend, "cache_dir", None)
        fb.on_progress = progress_printer(fb.label)
        if not bad_key:
            procs.tell("%s failed (%s); using %s for this part." % (backend.label, reason, fb.label))
        elif not told:
            procs.tell("%s; using %s for the rest." % (reason, fb.label))
        saved = saved_count(fb, turns, fb_voices, rate)
        if saved:
            procs.tell("Continuing: %d of %d lines in this part were already spoken." % (saved, len(turns)))
        try:
            out = _spoken(fb.render_chunk(turns, fb_voices, wav, rate), fb)
        except backends.BackendError as exc2:
            raise RenderError(str(exc2))
        out.fallback = fb.label
        return out


FALLBACK_NAMES = ("bluetts", "kokoro", "edge", "none")


def profile_setting(path: Optional[str], key: str) -> Any:
    """``key`` from the ``## Podcast`` json block of profile.md; None when the file, the block or the key is missing
    or unreadable."""
    if not path:
        return None
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None
    m = re.search(r"^##[ \t]+Podcast[ \t]*$(.*?)(?=^##[ \t]|\Z)", text, re.M | re.S)
    if not m:
        return None
    block = re.search(r"```json[ \t]*\r?\n(.*?)```", m.group(1), re.S)
    if not block:
        return None
    try:
        return json.loads(block.group(1)).get(key)
    except (ValueError, AttributeError):
        return None


def profile_fallback(path: Optional[str], language: str) -> Optional[str]:
    """The author's standing ``fallback``: a name, or a {language: name} map. None when it is not a known name."""
    value = profile_setting(path, "fallback")
    if isinstance(value, dict):
        value = value.get(language)
    return value if isinstance(value, str) and value in FALLBACK_NAMES else None


def resolve_fallback(flag: Optional[str], profile: Optional[str], th: Dict[str, Any], language: str) -> str:
    """The fallback engine name, in order: the flag, the profile, thresholds podcast.fallback[language].
    Kokoro never speaks Hebrew: that becomes BlueTTS, with one line saying so."""
    name = flag or profile_fallback(profile, language)
    if not name:
        name = str((th.get("fallback") or {}).get(language) or "none")
    if name == "kokoro" and language != "en":
        print("Kokoro speaks English only, so BlueTTS is the fallback voice for this episode.", file=sys.stderr)
        name = "bluetts"
    return name


TIERS = ("free", "paid")

ABOVE_ZERO = "above 0"
_SECONDS = (float, ABOVE_ZERO, None)  # a time limit: no time at all would stop every program at once
_WAIT = (float, 0, None)  # an extra wait or margin, which may be nothing
# Every number in the podcast settings, by key: (whole number or not, lowest, highest; None for no highest).
# load_thresholds checks each before anything is spoken. The price rows are checked by price_line instead, since only
# a billed key needs a price.
SETTING_RANGES: Dict[str, Tuple[type, Any, Optional[float]]] = {
    "timeouts.pollSeconds": (float, ABOVE_ZERO, 60),
    "timeouts.graceSeconds": _WAIT,
    "timeouts.progressSeconds": _SECONDS,
    "timeouts.heartbeatSeconds": _SECONDS,
    "timeouts.startSeconds": _SECONDS,
    "timeouts.stallSeconds": _SECONDS,
    "timeouts.voiceBaseSeconds": _WAIT,
    "timeouts.localSecondsPerWord": _SECONDS,
    "timeouts.edgeSecondsPerWord": _SECONDS,
    "timeouts.edgeAttemptSeconds": _WAIT,
    "timeouts.geminiSeconds": _SECONDS,
    "timeouts.ffmpegSeconds": _SECONDS,
    "timeouts.ffmpegSecondsPerAudioSecond": _WAIT,
    "timeouts.awMarginSeconds": _WAIT,
    "timeouts.probeSeconds": _SECONDS,
    "timeouts.venvSeconds": _SECONDS,
    "timeouts.pipSeconds": _SECONDS,
    "timeouts.modelSeconds": _SECONDS,
    "timeouts.downloadSeconds": _SECONDS,
    "timeouts.socketSeconds": _SECONDS,
    "wpm.gemini.he": (float, ABOVE_ZERO, None),
    "wpm.gemini.en": (float, ABOVE_ZERO, None),
    "wpm.bluetts.he": (float, ABOVE_ZERO, None),
    "wpm.bluetts.en": (float, ABOVE_ZERO, None),
    "wpm.edge.he": (float, ABOVE_ZERO, None),
    "wpm.edge.en": (float, ABOVE_ZERO, None),
    "wpm.kokoro.en": (float, ABOVE_ZERO, None),
    "wpm.fake.he": (float, ABOVE_ZERO, None),
    "wpm.fake.en": (float, ABOVE_ZERO, None),
    "pauseMs.speakerChange": (int, 0, 60000),
    "pauseMs.sameSpeaker": (int, 0, 60000),
    "pauseMs.segment": (int, 0, 60000),
    "defaultMinutes": (float, ABOVE_ZERO, None),
    "maxWordsPerTurn": (int, 1, None),
    "geminiChunkMinutes": (float, ABOVE_ZERO, None),
    "repairCycles": (int, 0, 10),
    "lengthTolerance": (float, 0, 1),
    "loudness.I": (float, -70, -5),  # I, TP and LRA: what ffmpeg's loudnorm takes
    "loudness.TP": (float, -9, 0),
    "loudness.maxPeakDbtp": (float, -70, 0),
    "loudness.LRA": (float, 1, 50),
    "loudness.encoderHeadroomDb": (float, 0, 24),
    "loudness.liftDb": (float, 0, 24),
    "loudness.encoderNudgeDb": (float, 0, 24),
    "loudness.safeHeadroomDb": (float, 0, 24),
    "loudness.maxEncodes": (int, 1, 20),
    "loudness.toleranceLU": (float, 0, None),
    "sampleRate": (int, 8000, 48000),  # 48000 is the most an MP3 holds
    "engines.gemini.retries": (int, 0, 10),
    "engines.gemini.price.usdPer20Minutes": (float, ABOVE_ZERO, None),
    "engines.gemini.price.usdPer20MinutesAfter": (float, ABOVE_ZERO, None),
    "engines.bluetts.seed": (int, 0, 2 ** 32 - 1),
    "engines.edge.attempts": (int, 1, 11),  # the first try and up to 10 retries
    "engines.edge.retrySeconds": _WAIT,
    "engines.edge.retryMaxSeconds": _WAIT,
    "engines.edge.retryJitterShare": (float, 0, 1),
    "engines.kokoro.speed": (float, 0.5, 2),  # what Kokoro takes
}
PRICE_PREFIX = "engines.gemini.price."
# The numbers every render reads: a settings file that lacks one is refused. Any other number may be left out (speak
# says so itself when the speaking speed it needs is missing), but one that is there must be in its range.
ALWAYS_READ = ("pauseMs.speakerChange", "pauseMs.sameSpeaker", "pauseMs.segment", "sampleRate")


def finite(value: Any) -> float:
    """``value`` from a settings file as a number. ValueError for NaN, Infinity or a number too large to hold."""
    try:
        number = float(value)
    except OverflowError:
        raise ValueError("number too large")
    if not math.isfinite(number):
        raise ValueError("not a finite number")
    return number


def setting_number(value: Any, name: str) -> Any:
    """``value`` as the number SETTING_RANGES allows for ``name``; ValueError or TypeError for anything else."""
    kind, low, high = SETTING_RANGES[name]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(name)
    number = finite(value)
    too_low = number <= 0 if low == ABOVE_ZERO else number < low
    if too_low or (high is not None and number > high) or (kind is int and number != int(number)):
        raise ValueError(name)
    return kind(value)


def allowed_range(name: str) -> str:
    kind, low, high = SETTING_RANGES[name]
    text = "a whole number" if kind is int else "a number"
    text += " above 0" if low == ABOVE_ZERO else " of at least %s" % low
    return text if high is None else "%s and at most %s" % (text, high)


def price_line(episode: Dict[str, Any], th: Dict[str, Any], wpm: float) -> str:
    """About what a paid Gemini render of this script costs, from the settings' price and today's date."""
    words = sum(len(t["text"].split()) for s in episode["segments"] for t in s["turns"])
    minutes = words / float(wpm)
    key = "price"
    try:
        price = th["engines"]["gemini"][key]
        key = "price.until"
        later = datetime.date.today() > datetime.date.fromisoformat(price["until"])
        name = "usdPer20MinutesAfter" if later else "usdPer20Minutes"
        key = "price." + name
        usd = minutes / 20 * setting_number(price[name], PRICE_PREFIX + name)
    except (KeyError, TypeError, ValueError):
        raise PriceError("Nothing was sent to Gemini: the setting podcast.engines.gemini.%s is missing or not valid, "
                         "so the price of this render is unknown." % key)
    tries = 1 + int(th["engines"]["gemini"].get("retries", 1))
    return ("Price: about $%.2f for about %.1f minutes of Gemini audio (an estimate). A part that fails is tried "
            "up to %d times, and each try may be charged." % (math.ceil(usd * 100) / 100.0, minutes, tries))


def check_price(args: argparse.Namespace, episode: Dict[str, Any], th: Dict[str, Any], wpm: float) -> None:
    """Before anything is sent to Gemini: the key is stated to be free, or the author has said yes to the price."""
    tier = getattr(args, "gemini_tier", None) or profile_setting(getattr(args, "profile", None), "geminiTier")
    if tier == "free":
        print("Gemini key stated as free tier: no charge is expected.", file=sys.stderr, flush=True)
        return
    try:
        line = price_line(episode, th, wpm)
    except PriceError as exc:
        if tier in TIERS:
            raise
        raise PriceError("%s If this Google key is on the free tier, run again with --gemini-tier free." % exc)
    print(line, file=sys.stderr, flush=True)
    if tier not in TIERS:
        raise PriceError("Nothing was sent to Gemini: it is not stated whether this Google key is on the free tier "
                         "or is billed. Run again with --gemini-tier free, or with --gemini-tier paid.")
    if not getattr(args, "paid_yes", False):
        raise PriceError("Nothing was sent to Gemini: this key is billed. If the author says yes to the price "
                         "above, run again with --paid-yes.")


def mmss(ms: int) -> str:
    s = ms // 1000
    return "%02d:%02d" % (s // 60, s % 60)


def show_notes(episode: Dict[str, Any], chapters: List[Dict[str, Any]],
               evidence: Optional[Dict[str, Any]]) -> str:
    """The notes the author reads: each segment with what it quotes, then the sources by title. No id is shown;
    the passage id sits in a hidden comment from which locate.py fills the page."""
    language = episode.get("language") if episode.get("language") in locate.LABELS else "en"
    words = locate.LABELS[language]
    passages = {p["id"]: p for p in (evidence or {}).get("passages", [])}
    titles = {}
    for src in episode.get("sources", []):
        title = locate.plain(str(src.get("title") or ""))
        titles[src.get("id")] = "" if title == src.get("id") else title
    starts = {c.get("segmentId"): c["startMs"] for c in chapters}
    listed = [locate.md_text(t) or words["untitled"] for t in titles.values()]
    lines = ["# " + locate.md_text(episode["title"]), "", "## " + words["segments"], ""]
    for seg in episode["segments"]:
        start = mmss(starts[seg["id"]]) + " " if seg["id"] in starts else ""
        lines += ["### " + start + locate.md_text(seg["title"]), ""]
        cited = list(dict.fromkeys(pid for turn in seg["turns"] for claim in turn.get("claims", [])
                                   for pid in claim["passages"]))
        shown = [pid for pid in cited if pid in passages]
        for pid in shown:
            p = passages[pid]
            title = titles.get(p["sourceId"], "")
            name = locate.md_text(title)
            if not name:
                name = words["untitled"]
                listed.append(name)
            lines.append("- \"%s\"" % locate.md_text(p["quote"]))
            cited_at = locate.md_text(locate.worded_locator(p["locator"], language))
            lines.append("  - %s %s" % (", ".join(x for x in (name, cited_at) if x),
                                        locate.marker(pid, language, title)))
        if len(shown) < len(cited):
            lines.append("- " + words["no_quotes"])
        if cited:
            lines.append("")
    if listed:
        lines += ["## " + words["sources"], ""] + ["- " + name for name in dict.fromkeys(listed)] + [""]
    return "\n".join(lines).rstrip("\n") + "\n"


def fingerprint(episode: Dict[str, Any]) -> str:
    """A hash of what the audio depends on: the language, the hosts' voices and every line with its speaker."""
    spoken = [episode["language"], {k: v["gender"] for k, v in episode["hosts"].items()},
              [[s["id"], t["id"], t["speaker"], t["text"]] for s in episode["segments"] for t in s["turns"]]]
    return hashlib.sha256(json.dumps(spoken, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with open(str(path), "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def kept_parts(folder: Path) -> List[str]:
    """The part files of the kept set in ``folder``; [] when it has none. Refuses a folder with an audio.json that
    is not ours, or with part files and no record, so nothing of the author's is written over. Beside our record
    any part file may stay (an old one that could not be deleted): a new set never takes a name that is in use."""
    foreign = RenderError("that folder holds audio files or an %s that were not kept by this plugin, so nothing was "
                          "done: name a new or empty folder for --keep-audio" % AUDIO_RECORD)
    names: List[str] = []
    if os.path.lexists(str(folder / AUDIO_RECORD)):
        try:
            record = json.loads((folder / AUDIO_RECORD).read_text(encoding="utf-8"))
            record["script"], record["backend"]
            names = [Path(part["wav"]).name for part in record["parts"]]
        except (OSError, ValueError, KeyError, TypeError):
            raise foreign
    ours = all(KEPT_WAV.match(n) for n in names)
    if not names and folder.is_dir():  # a name with our random ending is one of our own leftovers
        found = [KEPT_WAV.match(p.name) for p in folder.iterdir()]
        ours = not any(m and not m.group(1) for m in found)
    if not ours:
        raise foreign
    return names


def check_keep(keep: Path, out: Path) -> None:
    """Every reason not to keep the audio in ``keep``, found before anything is spoken."""
    lines = os.path.normcase(str((out / SAVED_LINES).resolve()))
    where = os.path.normcase(str(keep.resolve()))
    if where == lines or where.startswith(lines + os.sep):
        raise RenderError("that folder is removed when the episode is finished: name another one for --keep-audio")
    if keep.exists() and not keep.is_dir():
        raise RenderError("--keep-audio needs a folder, and %s is a file" % keep)
    kept_parts(keep)


def save_record(folder: Path, episode: Dict[str, Any], backend: str, label: str,
                rendered: List[Dict[str, Any]], names: List[str], aside: Path) -> None:
    """Written after the last part and renamed into place, so a folder's record is complete. Each part's length
    and hash are of the audio as it was spoken."""
    parts = [{"wav": name, "turns": [[sid, t["id"]] for sid, t in r["turns"]],
              "durationsMs": list(r["durationsMs"]), "timing": r["timing"], "fallback": r["fallback"],
              "bytes": os.path.getsize(r["wav"]), "sha256": digest(Path(r["wav"]))}
             for name, r in zip(names, rendered)]
    draft = aside / AUDIO_RECORD  # in our own folder, so no file of the author's is written over
    write_text(draft, json.dumps({"script": fingerprint(episode), "backend": backend, "label": label,
                                  "parts": parts}))
    os.replace(str(draft), str(folder / AUDIO_RECORD))


class Keeper:
    """The new parts for --keep-audio. They wait in a folder of their own, so the set kept before stays usable
    until all of them are there; replacing audio.json is the one step that switches sets. A failed copy stops the
    keeping, never the render."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        # the set kept before, with the hash of each part: none in a record of the first version
        self.old: Dict[str, Optional[str]] = {}
        if kept_parts(folder):
            record = json.loads((folder / AUDIO_RECORD).read_text(encoding="utf-8"))
            self.old = {Path(part["wav"]).name: part.get("sha256") for part in record["parts"]}
        self.aside = Path(tempfile.mkdtemp(prefix=UNFINISHED, dir=str(folder)))
        self.failed = False

    def _give_up(self, made: List[Path]) -> None:
        self.failed = True
        for path in made:
            with contextlib.suppress(OSError):
                path.unlink()
        shutil.rmtree(str(self.aside), ignore_errors=True)  # on a full disk the render needs the room
        procs.tell("Warning: the spoken parts could not be kept (is the disk full?), so %s holds only what it held "
                   "before; the episode is still being made." % self.folder)

    def add(self, wav: Path) -> None:
        if not self.failed:
            try:
                shutil.copyfile(str(wav), str(self.aside / wav.name))
            except OSError:
                self._give_up([])

    def commit(self, episode: Dict[str, Any], backend: str, label: str, rendered: List[Dict[str, Any]]) -> None:
        if self.failed:
            return
        names: List[str] = []
        try:
            taken = any(KEPT_WAV.match(p.name) for p in self.folder.iterdir())
            tag = "-" + uuid.uuid4().hex[:8] if taken else ""  # never over a file of the set kept before
            names = ["chunk-%03d%s.wav" % (i, tag) for i in range(len(rendered))]
            for r, name in zip(rendered, names):
                os.replace(str(self.aside / Path(r["wav"]).name), str(self.folder / name))
            save_record(self.folder, episode, backend, label, rendered, names, self.aside)
        except OSError:
            self._give_up([self.folder / n for n in names])
            return
        except BaseException:
            self._put_back(names, rendered)
            raise
        for name, was in self.old.items():
            if name not in names:
                with contextlib.suppress(OSError):
                    if was and digest(self.folder / name) == was:  # a file changed since is the author's now
                        (self.folder / name).unlink()
        with contextlib.suppress(OSError):
            self.aside.rmdir()

    def _put_back(self, names: List[str], rendered: List[Dict[str, Any]]) -> None:
        """A stop while switching sets: unless the new record is already in place, the parts go back together."""
        with contextlib.suppress(RenderError, OSError):
            if names and kept_parts(self.folder) == names:
                return
        for r, name in zip(rendered, names):
            with contextlib.suppress(OSError):
                os.replace(str(self.folder / name), str(self.aside / Path(r["wav"]).name))
        with contextlib.suppress(OSError):
            (self.aside / AUDIO_RECORD).unlink()
        self.stopped()

    def stopped(self) -> None:
        """The render did not finish: leave the author the parts already spoken, which were paid for."""
        if self.failed:
            return
        try:
            self.aside.rmdir()  # nothing was spoken
        except OSError:
            procs.tell("The parts spoken before it stopped are in %s." % self.aside)


def load_record(folder: Path, episode: Dict[str, Any]) -> Dict[str, Any]:
    """The kept audio as {"backend", "label", "parts"}, ready for ``assemble``."""
    incomplete = RenderError("that folder holds no complete kept audio: render again with --keep-audio")
    try:
        record = json.loads((folder / AUDIO_RECORD).read_text(encoding="utf-8"))
        if record["script"] != fingerprint(episode):
            raise RenderError("the kept audio was made from a different script (the words, speakers or language "
                              "changed), so it cannot be used: render again")
        turns = {(s["id"], t["id"]): t for s in episode["segments"] for t in s["turns"]}
        covered: List[Any] = []
        for part in record["parts"]:
            keys = [(sid, tid) for sid, tid in part["turns"]]
            covered += keys
            part["turns"] = [(k[0], turns[k]) for k in keys]
            part["wav"] = str(folder / Path(part["wav"]).name)
            if "sha256" not in part or "bytes" not in part:
                raise RenderError("the kept audio was saved in a way that cannot be checked, so it cannot be used: "
                                  "render again with --keep-audio")
            if os.path.getsize(part["wav"]) != part["bytes"] or digest(Path(part["wav"])) != part["sha256"]:
                raise RenderError("a file of the kept audio was cut, swapped or changed since it was saved, so it "
                                  "cannot be used: render again with --keep-audio")
            with wave.open(part["wav"], "rb"):
                pass
            if len(part["durationsMs"]) != len(keys):
                raise incomplete
        if covered != list(turns):
            raise incomplete
        return record
    except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError):
        raise incomplete


def kept_note(folder: Path) -> str:
    """Where the kept parts are and how large. This program never deletes that folder."""
    size = 0
    with contextlib.suppress(OSError):
        size = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    return "The spoken parts are kept in %s (%.1f MB)" % (folder.resolve(), size / 1e6)


def finish_hint(args: argparse.Namespace, episode: Dict[str, Any], record: Dict[str, Any], stage: Path,
                headroom: Optional[float]) -> str:
    """After a peak failure: keep the spoken parts and give the command that makes the episode from them, without
    speaking or paying again. Parts spoken in this run stay in ``stage``: once their record is saved there, neither
    this run nor a later one deletes it (publish.remove_ours). ``headroom`` is that of the last try when the peak was too high: the command then
    starts with more room, so it does not repeat the same encodes. A set already kept (--from-audio, --keep-audio)
    is named as it is, and the parts in ``stage`` go. When the parts cannot be recorded, says that they are lost."""
    kept = args.from_audio or record.get("kept")
    if kept:
        folder = Path(kept)
    else:
        folder = Path(record["parts"][0]["wav"]).parent
        try:
            save_record(folder, episode, record["backend"], record["label"], record["parts"],
                        [Path(part["wav"]).name for part in record["parts"]], stage)
        except OSError as exc:
            edge = record["backend"] == "edge" or any(p["fallback"] == "Edge" for p in record["parts"])
            return ("\nThe spoken parts could not be saved for another try (%s), so they are lost and the next render "
                    "speaks them again%s." % (exc.strerror or exc,
                                              ", except the lines Edge spoke, which are still kept" if edge else ""))
        with contextlib.suppress(OSError):
            (stage / publish.MARKER).rmdir()
    command = [sys.executable, str(HERE / "render.py"), os.path.abspath(args.episode),
               "--from-audio", os.path.abspath(str(folder)), "--out", os.path.abspath(args.out)]
    for flag, value in (("--evidence", args.evidence), ("--profile", args.profile), ("--thresholds", args.thresholds)):
        if value:
            command += [flag, os.path.abspath(value)]
    if args.final:
        command.append("--final")
    room = getattr(args, "headroom_db", None) if headroom is None else headroom + ROOM_STEP_DB
    if room is not None:
        command += ["--headroom-db", "%.2f" % min(room, MAX_HEADROOM_DB)]
    if os.name == "nt":  # the phase file runs it in sh there too, where a backslash is not a path separator
        command = [PureWindowsPath(c).as_posix() for c in command]
    line = " ".join(shlex.quote(c) for c in command)
    return ("\n%s; you may delete that folder once the episode is finished. This command finishes the episode from "
            "them, without speaking again:\n%s" % (kept_note(folder), line))


def write_text(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def load_thresholds(path: Optional[str], backend: Optional[str] = None) -> Dict[str, Any]:
    """The podcast settings, with every missing part of loudness and timeouts taken from the bundled settings.
    Everything a render reads after it has spoken is checked here, so a bad file stops before anything is spoken.
    ``backend`` is the engine of this render: only Gemini reads geminiChunkMinutes. None asks for it too."""
    p = Path(path) if path else DEFAULT_THRESHOLDS
    unreadable = "could not read the podcast settings from %s" % p.name

    def bad(name: str, allowed: str) -> RenderError:
        return RenderError("%s: the setting podcast.%s is missing or not valid (it must be %s)"
                           % (unreadable, name, allowed))

    try:
        th = json.loads(p.read_text(encoding="utf-8"))["podcast"]
        bundled = json.loads(DEFAULT_THRESHOLDS.read_text(encoding="utf-8"))["podcast"]
        for block in ("loudness", "timeouts"):
            own = th.get(block, {})
            if not isinstance(own, dict):
                raise bad(block, "a group of settings")
            th[block] = dict(bundled[block], **own)
        required = ALWAYS_READ + (("geminiChunkMinutes",) if backend in (None, "gemini") else ())
        for name in SETTING_RANGES:
            if name.startswith(PRICE_PREFIX):
                continue
            *blocks, key = name.split(".")
            node = th
            try:
                for block in blocks:
                    node = node[block]
                node[key] = setting_number(node[key], name)
            except KeyError:
                if name in required or name.startswith("wpm.%s." % backend):
                    raise bad(name, allowed_range(name))
            except (TypeError, ValueError):
                raise bad(name, allowed_range(name))
        if not re.match(r"[1-9]\d*[kK]?\Z", str(th["mp3Bitrate"])):
            raise bad("mp3Bitrate", "a bit rate such as 64k")
        return th
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise RenderError(unreadable)


def speak(args: argparse.Namespace, episode: Dict[str, Any], th: Dict[str, Any], keep: Optional[Path],
          make_folder: Any) -> Dict[str, Any]:
    """Speak every part into the folder ``make_folder()`` gives. Every check that can refuse comes before that call.
    Returns {"backend", "label", "parts"}."""
    language = episode["language"]
    try:
        backend = backends.get(args.backend, th, language)
    except KeyError as exc:
        raise RenderError("no speaking-speed setting for %s" % exc)
    except backends.BackendError as exc:
        raise RenderError(str(exc))
    try:
        getattr(backend, "preflight", lambda: None)()  # a known problem (no Gemini key) stops before any chunk
    except backends.BackendError as exc:
        raise RenderError(str(exc))
    assemble.require_ffmpeg()
    try:
        wpm = th["wpm"][args.backend][language]
    except KeyError:
        raise RenderError("backend '%s' has no speaking-speed setting for language '%s'" % (args.backend, language))
    if args.backend == "gemini":  # never a fallback (FALLBACK_NAMES), so this is the only way to reach it
        check_price(args, episode, th, wpm)
    max_s = th["geminiChunkMinutes"] * 60 if args.backend == "gemini" else None
    # An engine whose turn timings are only estimates is never sliced, so it gets one segment per chunk and
    # every chapter starts at a chunk boundary.
    chunks = chunking.chunk(episode, max_s, wpm,
                            one_segment_per_chunk=getattr(backend, "turn_timing", "exact") == "chunk")
    voices = backend.voices(episode)
    fallback: Optional[str] = None
    if getattr(backend, "cloud", False):  # a local engine that fails is reported as it is
        fallback = resolve_fallback(getattr(args, "fallback", None), getattr(args, "profile", None), th, language)
        if fallback == backend.name:
            fallback = None
    titles = {s["id"]: locate.plain(s["title"]) for s in episode["segments"]}
    folder = make_folder()
    keeper = Keeper(keep) if keep is not None else None  # before speaking: an unwritable folder costs nothing
    rendered: List[Dict[str, Any]] = []
    fallbacks: Dict[str, Any] = {}
    backend.cache_dir = Path(args.out) / SAVED_LINES
    every = [t for ch in chunks for _, t in ch]
    saved = saved_count(backend, every, voices, int(th["sampleRate"]))
    if saved:
        procs.tell("Continuing: %d of %d lines were already spoken." % (saved, len(every)))
    try:
        for i, ch in enumerate(chunks):
            wav = folder / ("chunk-%03d.wav" % i)
            turns = [t for _, t in ch]
            names = "; ".join(titles[sid] for sid in dict.fromkeys(sid for sid, _ in ch))
            procs.tell("Part %d of %d: %s" % (i + 1, len(chunks), names))
            durations = speak_chunk(backend, turns, voices, str(wav), int(th["sampleRate"]),
                                    episode, th, language, fallbacks, fallback, names)
            if keeper:
                keeper.add(wav)
            rendered.append({"wav": str(wav), "turns": ch, "durationsMs": durations,
                             "timing": durations.timing, "fallback": durations.fallback})
    except BaseException:
        if keeper:
            keeper.stopped()
        raise
    record = {"backend": args.backend, "label": getattr(backend, "label", backend.name), "parts": rendered}
    if keeper:
        keeper.commit(episode, record["backend"], record["label"], rendered)
        if not keeper.failed:
            record["kept"] = str(keeper.folder)
    return record


def drop_saved_lines(out: Path, record: Dict[str, Any]) -> None:
    """The episode is finished: the lines Edge kept are not needed any more. A render in which Edge spoke nothing
    leaves them, for the Edge run they belong to."""
    if record["backend"] != "edge" and not any(p["fallback"] == "Edge" for p in record["parts"]):
        return
    lines = out / SAVED_LINES
    with contextlib.suppress(OSError):
        for path in list(lines.iterdir()):
            if wcommon.LINE_FILE.match(path.name):  # only the files we name: anything else there is the author's
                path.unlink()
        lines.rmdir()  # only when nothing else is in it
        lines.parent.rmdir()  # and only when nothing else is in work/


def render_episode(args: argparse.Namespace, episode: Dict[str, Any], th: Dict[str, Any],
                   evidence: Optional[Dict[str, Any]]) -> int:
    from_audio = getattr(args, "from_audio", None)
    record = load_record(Path(from_audio), episode) if from_audio else None
    keep = Path(args.keep_audio) if getattr(args, "keep_audio", None) else None
    out = Path(args.out)
    publish.refuse_folders(out)
    if keep is not None:
        check_keep(keep, out)
    with contextlib.ExitStack() as cleanup:
        opened: List[Path] = []

        def staging() -> Path:
            """Take the folder for this render: lock it, finish what a killed render left, make a staging folder."""
            out.mkdir(parents=True, exist_ok=True)
            cleanup.enter_context(publish.locked(out))
            try:
                publish.recover(out)
            except PermissionError:
                raise publish.PublishError("One of the episode files is open in another program. Close that program "
                                           "and run again.")
            publish.clean(out)
            opened.append(Path(tempfile.mkdtemp(prefix=publish.STAGING, dir=str(out))))
            cleanup.callback(publish.remove_ours, opened[0])
            publish.mark(opened[0])
            return opened[0]

        def parts_folder() -> Path:
            return Path(tempfile.mkdtemp(prefix=PARTS, dir=str(staging())))

        if record is None:
            record = speak(args, episode, th, keep, parts_folder)
        else:
            assemble.require_ffmpeg()
            staging()
        stage = opened[0]
        try:
            result = assemble.assemble(record["parts"], episode, th, stage / "episode.mp3",
                                       getattr(args, "headroom_db", None))
        except assemble.PeakError as exc:
            raise assemble.PeakError(str(exc) + finish_hint(args, episode, record, stage, exc.headroom))
        for parts in stage.glob(PARTS + "*"):  # joined now; staging must hold only finished files
            shutil.rmtree(str(parts), ignore_errors=True)
        chapters = result["chapters"]
        write_text(stage / "chapters.json", json.dumps(chapters, ensure_ascii=False, indent=2) + "\n")
        write_text(stage / "show-notes.md", show_notes(episode, chapters, evidence))
        publish.publish(out, stage)
        if not from_audio:  # nothing was spoken, so the lines of an interrupted run stay
            drop_saved_lines(out, record)

    spoken_by_other = [p for p in record["parts"] if p["fallback"]]
    ids = list(dict.fromkeys(sid for p in spoken_by_other for sid, _ in p["turns"]))
    titles = {s["id"]: locate.plain(s["title"]) for s in episode["segments"]}
    fallback_chunks = list(dict.fromkeys(titles[sid] for sid in ids))
    if spoken_by_other:
        procs.tell("%s spoke these parts instead of %s: %s. Segment ids: %s."
                   % (spoken_by_other[-1]["fallback"], record["label"], ", ".join(fallback_chunks), ", ".join(ids)))
    for line in result["warnings"]:
        procs.tell(line)
    if from_audio:
        procs.tell(kept_note(Path(from_audio)) + "; you may delete that folder.")
    print(json.dumps({"mp3": str(out / "episode.mp3"), "seconds": round(result["seconds"], 2),
                      "chunks": len(record["parts"]), "backend": record["backend"],
                      "fallbackChunks": fallback_chunks, "fallbackSegments": ids,
                      "peakDbtp": result["peakDbtp"], "lufs": result["lufs"], "encodes": result["encodes"]},
                     ensure_ascii=False))
    return 0


def run(args: argparse.Namespace) -> int:
    try:
        episode = json.loads(Path(args.episode).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("Could not read the episode file.", file=sys.stderr)
        return 1
    try:
        check_text(episode, "the episode file")  # first: the gate and every message below write its text
    except RenderError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    refused = gate(episode)
    if refused:
        print("Audit gate: refusing to render. These turns are unchecked or failed: %s" % ", ".join(refused),
              file=sys.stderr)
        return 2
    try:
        validate(episode)
        evidence = load_evidence(args.evidence, episode) if args.evidence else None
        return render_episode(args, episode, load_thresholds(args.thresholds, args.backend), evidence)
    except (RenderError, assemble.AssembleError, publish.PublishError) as exc:
        print(str(exc), file=sys.stderr)
        return 3 if isinstance(exc, PriceError) else 1
    except (OSError, ValueError) as exc:
        print("Rendering stopped: %s" % exc, file=sys.stderr)
        return 1


def headroom_db(text: str) -> float:
    """--headroom-db as a number; refused while the arguments are read, so before anything is spoken."""
    try:
        number = float(text)
    except ValueError:
        number = math.nan
    if not 0 <= number <= MAX_HEADROOM_DB:  # NaN is in no range
        raise argparse.ArgumentTypeError("must be a number from 0 to %d" % MAX_HEADROOM_DB)
    return number


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Render a podcast episode to MP3 (audit gate first).")
    ap.add_argument("episode", help="episode JSON")
    ap.add_argument("--backend", default="gemini", help="speech backend (default gemini): %s"
                    % ", ".join(backends.KNOWN))
    ap.add_argument("--fallback", choices=FALLBACK_NAMES,
                    help="voice for a part the first engine fails on; none stops instead. Default: the profile, "
                         "then thresholds podcast.fallback for the language")
    ap.add_argument("--profile", help=".academic-helper/profile.md, read for its ## Podcast settings")
    ap.add_argument("--gemini-tier", choices=TIERS,
                    help="whether the Google key is on the free tier or billed. Default: the profile's geminiTier")
    ap.add_argument("--paid-yes", action="store_true",
                    help="the author saw the price of this render on a billed key and said yes")
    ap.add_argument("--out", required=True, help="output folder")
    ap.add_argument("--final", action="store_true", help="final render (the audit gate still applies)")
    ap.add_argument("--headroom-db", type=headroom_db,
                    help="start the peak limiter this far under the target; the command printed after a peak "
                         "failure sets it")
    ap.add_argument("--thresholds", help="thresholds.json to use instead of the bundled one")
    ap.add_argument("--evidence", help="evidence.json for quotes and locators in the show notes")
    audio = ap.add_mutually_exclusive_group()
    audio.add_argument("--keep-audio", metavar="DIR", help="also keep the spoken parts in DIR")
    audio.add_argument("--from-audio", metavar="DIR",
                       help="make the episode again from kept parts, without speaking; the script must be unchanged")
    args = ap.parse_args(argv)

    def render() -> int:
        # the process number lets whoever started a long render in the background stop it cleanly
        print("Rendering (process %d)." % os.getpid(), file=sys.stderr, flush=True)
        return run(args)

    return procs.stoppable(render)


if __name__ == "__main__":
    sys.exit(main())
