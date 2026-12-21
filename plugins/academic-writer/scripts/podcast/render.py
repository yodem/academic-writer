#!/usr/bin/env python3
"""Render a podcast episode: audit gate, chunk, speak, assemble, write MP3 and show notes.

Usage: render.py <episode.json> --backend <name> --out <dir> [--final] [--thresholds path] [--evidence path]

Exit codes: 0 done, 1 runtime error, 2 audit gate refused (or bad arguments).
The gate has no bypass: every turn, claim or not, must have audit.status "pass".
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import assemble  # noqa: E402
import backends  # noqa: E402
import chunking  # noqa: E402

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
    """Per-turn durations in ms, plus how far they can be trusted: ``timing`` is the engine's ``turn_timing``."""
    timing = "exact"


def _spoken(durations: List[int], engine: Any) -> "Spoken":
    out = Spoken(durations)
    out.timing = getattr(engine, "turn_timing", "exact")
    return out


def speak_chunk(backend: Any, turns: List[Dict[str, Any]], voices: Dict[str, str], wav: str, rate: int,
                episode: Dict[str, Any], th: Dict[str, Any], language: str,
                fallbacks: Dict[str, Any]) -> "Spoken":
    """Render one chunk; when the backend fails and names a ``fallback`` engine that is installed, render this
    chunk with that engine instead and say so in one plain line."""
    try:
        return _spoken(backend.render_chunk(turns, voices, wav, rate), backend)
    except backends.BackendError as exc:
        name = getattr(backend, "fallback", None)
        if not name:
            raise RenderError(str(exc))
        if name not in fallbacks:
            try:
                fb = backends.get(name, th, language)
                fallbacks[name] = (fb, fb.voices(episode)) if fb.installed() else None
            except backends.BackendError:
                fallbacks[name] = None
        entry = fallbacks[name]
        if entry is None:
            raise RenderError(str(exc))
        fb, fb_voices = entry
        print("%s failed (%s); using %s for this part." % (backend.label, str(exc).rstrip("."), fb.label),
              file=sys.stderr)
        try:
            return _spoken(fb.render_chunk(turns, fb_voices, wav, rate), fb)
        except backends.BackendError as exc2:
            raise RenderError(str(exc2))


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
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        rendered: List[Dict[str, Any]] = []
        fallbacks: Dict[str, Any] = {}
        with tempfile.TemporaryDirectory(dir=str(out)) as td:
            for i, ch in enumerate(chunks):
                wav = Path(td) / ("chunk-%03d.wav" % i)
                turns = [t for _, t in ch]
                durations = speak_chunk(backend, turns, voices, str(wav), int(th["sampleRate"]),
                                        episode, th, language, fallbacks)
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
        print(json.dumps({"mp3": str(mp3), "seconds": round(result["seconds"], 2), "chunks": len(chunks),
                          "backend": args.backend}))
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
    ap.add_argument("--backend", required=True, help="speech backend: %s" % ", ".join(backends.KNOWN))
    ap.add_argument("--out", required=True, help="output folder")
    ap.add_argument("--final", action="store_true", help="final render (the audit gate still applies)")
    ap.add_argument("--thresholds", help="thresholds.json to use instead of the bundled one")
    ap.add_argument("--evidence", help="evidence.json for quotes and locators in the show notes")
    return run(ap.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
