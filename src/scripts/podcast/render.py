#!/usr/bin/env python3
"""Render a podcast episode: audit gate, chunk, speak, assemble, write MP3 and show notes.

Usage: render.py <episode.json> --out <dir> [--backend gemini] [--fallback bluetts|kokoro|edge|none]
                 [--profile path] [--final] [--thresholds path] [--evidence path]

Exit codes: 0 done, 1 runtime error, 2 audit gate refused (or bad arguments).
The gate has no bypass: every turn, claim or not, must have audit.status "pass".
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import assemble  # noqa: E402
import backends  # noqa: E402
import chunking  # noqa: E402
import procs  # noqa: E402  (backends puts workers/ on the path)

DEFAULT_THRESHOLDS = HERE.parent.parent / "thresholds.json"
SCHEMA_NAME = "podcast-episode.schema.json"


class RenderError(Exception):
    pass


def gate(episode: Dict[str, Any]) -> List[str]:
    """Ids of turns that may not be rendered: no audit, or an audit that is not pass. Every turn is gated: the
    auditor also fails factual statements in framing and question turns."""
    refused: List[str] = []
    for seg in episode.get("segments") or []:
        for turn in seg.get("turns") or []:
            audit = turn.get("audit")
            tid = str(turn.get("id", "?"))
            if not isinstance(audit, dict) or "status" not in audit:
                refused.append(tid)
            elif audit["status"] != "pass":
                refused.append(tid)
    return refused


def find_schema() -> Optional[Path]:
    p = HERE.parent.parent / "skills" / "write" / "references" / SCHEMA_NAME
    return p if p.is_file() else None


def validate(episode: Dict[str, Any]) -> None:
    try:
        import jsonschema  # type: ignore
    except ImportError:
        jsonschema = None
    schema = find_schema()
    if jsonschema is not None and schema is not None:
        try:
            jsonschema.Draft202012Validator(json.loads(schema.read_text(encoding="utf-8"))).validate(episode)
        except jsonschema.ValidationError as exc:
            raise RenderError("the episode file is not valid: %s" % exc.message)
        return
    for key in ("title", "language", "hosts", "segments"):
        if key not in episode:
            raise RenderError("the episode file is not valid: missing '%s'" % key)
    if episode["language"] not in ("he", "en"):
        raise RenderError("the episode file is not valid: language must be 'he' or 'en'")
    for seg in episode["segments"]:
        for key in ("id", "title", "turns"):
            if key not in seg:
                raise RenderError("the episode file is not valid: a segment lacks '%s'" % key)
        for turn in seg["turns"]:
            if turn.get("speaker") not in episode["hosts"] or not str(turn.get("text", "")).strip():
                raise RenderError("the episode file is not valid: turn %s needs a known speaker and text"
                                  % turn.get("id", "?"))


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
            print("  %s: line %s of %s done." % (label, record.get("done"), record["total"]), file=sys.stderr,
                  flush=True)
        else:
            print("  %s has been working on this part for %s." % (label, procs.duration(elapsed)),
                  file=sys.stderr, flush=True)
    return show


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
        fb.on_progress = progress_printer(fb.label)
        if not bad_key:
            print("%s failed (%s); using %s for this part." % (backend.label, reason, fb.label), file=sys.stderr)
        elif not told:
            print("%s; using %s for the rest." % (reason, fb.label), file=sys.stderr)
        try:
            out = _spoken(fb.render_chunk(turns, fb_voices, wav, rate), fb)
        except backends.BackendError as exc2:
            raise RenderError(str(exc2))
        out.fallback = fb.label
        return out


FALLBACK_NAMES = ("bluetts", "kokoro", "edge", "none")


def profile_fallback(path: Optional[str], language: str) -> Optional[str]:
    """The author's standing ``fallback`` from the ``## Podcast`` json block of profile.md: a name, or a
    {language: name} map. None when the file, the block or the key is missing, unreadable or not a known name."""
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
        value = json.loads(block.group(1)).get("fallback")
    except (ValueError, AttributeError):
        return None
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


def mmss(ms: int) -> str:
    s = ms // 1000
    return "%02d:%02d" % (s // 60, s % 60)


def show_notes(episode: Dict[str, Any], chapters: List[Dict[str, Any]],
               evidence: Optional[Dict[str, Any]]) -> str:
    passages = {p["id"]: p for p in (evidence or {}).get("passages", [])}
    lines = ["# " + episode["title"], "", "## Segments", ""]
    for c in chapters:
        lines.append("- %s %s" % (mmss(c["startMs"]), c["title"]))
    lines += ["", "## Sources", ""]
    for src in episode.get("sources", []):
        lines.append("- %s: %s" % (src["id"], src["title"]))
    lines.append("")
    for seg in episode["segments"]:
        for turn in seg["turns"]:
            for claim in turn.get("claims", []):
                for pid in claim["passages"]:
                    p = passages.get(pid)
                    if p:
                        lines.append("- %s (%s, %s): \"%s\"" % (pid, p["sourceId"], p["locator"], p["quote"]))
                    else:
                        lines.append("- %s" % pid)
                    lines.append("  <!-- locate -->")
    return "\n".join(lines) + "\n"


def load_thresholds(path: Optional[str]) -> Dict[str, Any]:
    p = Path(path) if path else DEFAULT_THRESHOLDS
    try:
        return json.loads(p.read_text(encoding="utf-8"))["podcast"]
    except (OSError, ValueError, KeyError):
        raise RenderError("could not read the podcast settings from %s" % p.name)


def run(args: argparse.Namespace) -> int:
    try:
        episode = json.loads(Path(args.episode).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        print("Could not read the episode file.", file=sys.stderr)
        return 1
    refused = gate(episode)
    if refused:
        print("Audit gate: refusing to render. These turns are unchecked or failed: %s" % ", ".join(refused),
              file=sys.stderr)
        return 2
    try:
        validate(episode)
        th = load_thresholds(args.thresholds)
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
            raise RenderError("backend '%s' has no speaking-speed setting for language '%s'"
                              % (args.backend, language))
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
        titles = {str(s.get("id")): str(s.get("title", s.get("id"))) for s in episode["segments"]}
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        rendered: List[Dict[str, Any]] = []
        fallbacks: Dict[str, Any] = {}
        fallback_chunks: List[str] = []
        fallback_label = ""
        with tempfile.TemporaryDirectory(dir=str(out)) as td:
            for i, ch in enumerate(chunks):
                wav = Path(td) / ("chunk-%03d.wav" % i)
                turns = [t for _, t in ch]
                names: List[str] = []
                for sid, _ in ch:
                    if titles.get(str(sid), str(sid)) not in names:
                        names.append(titles.get(str(sid), str(sid)))
                print("Part %d of %d: %s" % (i + 1, len(chunks), "; ".join(names)), file=sys.stderr, flush=True)
                durations = speak_chunk(backend, turns, voices, str(wav), int(th["sampleRate"]),
                                        episode, th, language, fallbacks, fallback, "; ".join(names))
                if durations.fallback:
                    fallback_label = durations.fallback
                    fallback_chunks += [n for n in names if n not in fallback_chunks]
                rendered.append({"wav": str(wav), "turns": ch, "durationsMs": durations,
                                 "timing": durations.timing})
            mp3 = out / "episode.mp3"
            result = assemble.assemble(rendered, episode, th, mp3)
        chapters = result["chapters"]
        (out / "chapters.json").write_text(json.dumps(chapters, ensure_ascii=False, indent=2) + "\n",
                                           encoding="utf-8")
        evidence = None
        if args.evidence:
            evidence = json.loads(Path(args.evidence).read_text(encoding="utf-8"))
        (out / "show-notes.md").write_text(show_notes(episode, chapters, evidence), encoding="utf-8")
        if fallback_chunks:
            print("%s spoke these parts instead of %s: %s." % (fallback_label, backend.label,
                                                               ", ".join(fallback_chunks)), file=sys.stderr)
        print(json.dumps({"mp3": str(mp3), "seconds": round(result["seconds"], 2), "chunks": len(chunks),
                          "backend": args.backend, "fallbackChunks": fallback_chunks}, ensure_ascii=False))
        return 0
    except (RenderError, assemble.AssembleError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print("Rendering stopped: %s" % exc, file=sys.stderr)
        return 1


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Render a podcast episode to MP3 (audit gate first).")
    ap.add_argument("episode", help="episode JSON")
    ap.add_argument("--backend", default="gemini", help="speech backend (default gemini): %s"
                    % ", ".join(backends.KNOWN))
    ap.add_argument("--fallback", choices=FALLBACK_NAMES,
                    help="voice for a part the first engine fails on; none stops instead. Default: the profile, "
                         "then thresholds podcast.fallback for the language")
    ap.add_argument("--profile", help=".academic-helper/profile.md, read for its ## Podcast fallback setting")
    ap.add_argument("--out", required=True, help="output folder")
    ap.add_argument("--final", action="store_true", help="final render (the audit gate still applies)")
    ap.add_argument("--thresholds", help="thresholds.json to use instead of the bundled one")
    ap.add_argument("--evidence", help="evidence.json for quotes and locators in the show notes")
    args = ap.parse_args(argv)

    def render() -> int:
        # the process number lets whoever started a long render in the background stop it cleanly
        print("Rendering (process %d)." % os.getpid(), file=sys.stderr, flush=True)
        return run(args)

    return procs.stoppable(render)


if __name__ == "__main__":
    sys.exit(main())
