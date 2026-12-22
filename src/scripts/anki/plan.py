#!/usr/bin/env python3
"""Check the model's list of ideas for a lesson and count the cards it gives.

Usage:
  plan.py check  <course> --lesson N [--term T] [--data-dir D]
  plan.py topics <course> --lesson N [--transcript PATH] [--term T] [--data-dir D]
  plan.py show   <course> [--lesson N] [--term T] [--data-dir D]
  plan.py gaps   <course> --lesson N --out FILE [--term T] [--data-dir D]
  plan.py add    <course> --lesson N FILE [--term T] [--data-dir D]

check fails when a paragraph or lecture topic of the pack is missing from the plan, a sentence number does
not exist, a type is not in the domain set, or an entry without ideas has no kind (covered, side, example,
apparatus, heading). "covered" names the ideas that say it in "by" ("3:ID" for lesson 3); an unknown one fails.
An older plan with a free-text reason only is reported, not failed. It lists the sentences no idea covers.
One idea is one card: nothing is capped or dropped here.
gaps writes the work list of the gap check: each "covered" claim beside the ideas it names and the paragraph,
and each paragraph with ideas and sentences no idea uses.
add puts the points a fresh reader found missing ({"add": [...]}, a row {"idea": ID} takes a left-out idea into
the main depth) into the plan, records the gap check in the plan (its hash and counts) and keeps the points and
their causes in gaps-<n>.json. A "must" point belongs to the main depth. An empty list records a clean check.
topics fails when the lecture topics do not follow each other or do not cover the whole transcript. The
transcript is --transcript, else what the pack holds (lecture raw text, lecture sentences).
show prints the counts per paragraph, layer and type, at the course's depth and in total at both depths, and the
days they take. Without --lesson it sums every planned lesson.
Exit codes: 0 fine, 1 the check failed, 2 bad arguments or unreadable input.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import batch
import deck

LAYER_OF_TYPE = {"term": "terms", "overview": "overview"}
LAYER_LABELS = {"lecture": "הרצאה", "text": "טקסט המקור", "overview": "מבט־על", "terms": "מונחים"}


def _pack_items(pack: Dict[str, Any]) -> List[Tuple[str, str, Dict[str, Any]]]:
    """(group title, group kind, paragraph or topic) in reading order."""
    deck.pack_index(pack)  # an id used twice would hide a paragraph
    out = [(work["title"], "work", p) for work in pack["works"] for p in work["paragraphs"]]
    return out + [("הרצאה", "lecture", t) for t in (pack.get("lecture") or {}).get("topics", [])]


def _ideas(made: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {idea["id"]: idea for e in made["paragraphs"] for idea in e["ideas"]}


def _named(ref: str, made: Dict[str, Any], others: Dict[int, Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The idea "ID" of this lesson, or "N:ID" of lesson N."""
    found = re.fullmatch(r"(\d+):(.+)", ref)
    if not found or int(found[1]) == made["lesson"]:
        return _ideas(made).get(found[2] if found else ref)
    other = others.get(int(found[1]))
    return _ideas(other).get(found[2]) if other else None


def old_reasons(made: Dict[str, Any]) -> List[str]:
    """Entries of an older plan: a free-text reason and no kind, so no claim of coverage can be checked."""
    return [e["id"] for e in made["paragraphs"] if not e["ideas"] and not e.get("kind") and e.get("reason")]


def check(course_map: Dict[str, Any], pack: Dict[str, Any], made: Dict[str, Any],
          others: Optional[Dict[int, Dict[str, Any]]] = None) -> Tuple[List[str], Dict[str, List[int]]]:
    """The problems in a plan, and per paragraph the sentence numbers no idea covers."""
    lesson = made["lesson"]
    allowed = deck.lesson_types(course_map, lesson)
    items = {item["id"]: (kind, item) for _, kind, item in _pack_items(pack)}
    problems: List[str] = []
    for name, doc in (("plan", made), ("pack", pack)):
        if doc["course"] != course_map["course"] or doc["lesson"] != lesson:
            problems.append(f"the {name} is of {doc['course']} lesson {doc['lesson']}")

    reading_ideas = {idea["id"] for e in made["paragraphs"] if items.get(e["id"], ("",))[0] == "work"
                     for idea in e["ideas"]}
    seen_entries: set = set()
    seen_ideas: set = set()
    covered: Dict[str, set] = {}
    for entry in made["paragraphs"]:
        ident = entry["id"]
        if ident in seen_entries:
            problems.append(f"{ident}: listed twice")
        seen_entries.add(ident)
        if ident not in items:
            problems.append(f"{ident}: not a paragraph or topic of the pack")
            continue
        kind, item = items[ident]
        if not entry["ideas"]:
            if not entry.get("kind") and not entry.get("reason", "").strip():
                problems.append(f"{ident}: no card and no reason")
            if entry.get("kind") == "covered":
                if not entry.get("by"):
                    problems.append(f"{ident}: covered, but by names no idea")
                problems += [f"{ident}: covered by {ref}, which is not a planned idea"
                             for ref in entry.get("by", []) if not _named(ref, made, others or {})]
        count = len(item["sentences"])
        for idea in entry["ideas"]:
            name = idea["id"]
            if name in seen_ideas:
                problems.append(f"{name}: idea id used twice")
            seen_ideas.add(name)
            if idea["type"] not in allowed:
                problems.append(f"{name}: type {idea['type']!r} is not in this lesson's set")
            wrong = [n for n in idea["sentences"] if not 1 <= n <= count]
            if wrong:
                problems.append(f"{name}: {ident} has {count} sentences, not {', '.join(map(str, wrong))}")
            covered.setdefault(ident, set()).update(idea["sentences"])
            if "link" in idea and (kind != "lecture" or idea["link"] not in reading_ideas):
                problems.append(f"{name}: link {idea['link']} must go from a lecture idea to a reading idea")
    problems += [f"{ident}: missing from the plan" for ident in items if ident not in seen_entries]

    uncovered: Dict[str, List[int]] = {}
    for ident, (_, item) in items.items():
        left = [n for n in range(1, len(item["sentences"]) + 1) if n not in covered.get(ident, ())]
        if left:
            uncovered[ident] = left
    return problems, uncovered


DEPTH_LABELS = {"main": "עיקרי", "full": "מלא"}


def counts(pack: Dict[str, Any], made: Dict[str, Any], depth: str = "full") -> Dict[str, Any]:
    """One card per idea, counted per paragraph (pack order), layer and type. The plan must pass check()."""
    entries = {e["id"]: e for e in made["paragraphs"]}
    paragraphs: List[Tuple[str, int]] = []
    layers: Counter = Counter()
    kinds: Counter = Counter()
    for _, group, item in _pack_items(pack):
        ideas = deck.ideas_at(entries[item["id"]], depth)
        paragraphs.append((item["id"], len(ideas)))
        for idea in ideas:
            layers["lecture" if group == "lecture" else LAYER_OF_TYPE.get(idea["type"], "text")] += 1
            kinds[idea["type"]] += 1
    return {"paragraphs": paragraphs, "layers": dict(layers), "types": dict(kinds),
            "total": sum(n for _, n in paragraphs)}


def days(total: int, per_day: int) -> int:
    return -(-total // per_day)


def render(course_map: Dict[str, Any], pack: Dict[str, Any], made: Dict[str, Any]) -> str:
    depth = course_map.get("depth", "full")
    counted = counts(pack, made, depth)
    labels = {key: t["label"] for key, t in deck.lesson_types(course_map, made["lesson"]).items()}
    entries = {e["id"]: e for e in made["paragraphs"]}
    number = dict(counted["paragraphs"])
    lines = [f"שיעור {made['lesson']}: כרטיסים לכל פסקה"]
    title = None
    for group, _, item in _pack_items(pack):
        if group != title:
            title = group
            lines.append(f"\n{title}")
        ident = item["id"]
        why = entries[ident].get("reason") or entries[ident].get("kind") or "מחוץ לעומק העיקרי"
        note = "" if number[ident] else f"  (בלי כרטיס: {why})"
        lines.append(f"  {ident}: {number[ident]}{note}")
    lines.append("\nלפי שכבה")
    lines += [f"  {LAYER_LABELS[key]}: {counted['layers'][key]}" for key in LAYER_LABELS if key in counted["layers"]]
    lines.append("\nלפי סוג")
    lines += [f"  {labels[key]}: {counted['types'][key]}" for key in labels if key in counted["types"]]
    lines.append("\nלפי עומק")
    lines += [f"  {label}: {counts(pack, made, key)['total']}" for key, label in DEPTH_LABELS.items()]
    lines.append("\n" + _total(counted["total"]))
    return "\n".join(lines)


def _total(total: int) -> str:
    per_day = deck.thresholds()["newCardsPerDay"]
    needed = days(total, per_day)
    span = "יום אחד" if needed == 1 else f"{needed} ימים"
    return f"סה\"כ {total} כרטיסים, {span} בקצב של {per_day} כרטיסים חדשים ביום"


def render_course(planned: List[Tuple[int, Dict[str, Any], Dict[str, Any]]]) -> str:
    """The counts of every planned lesson at both depths, and their sums."""
    sums: Counter = Counter()
    lines = []
    for number, pack, made in planned:
        found = {key: counts(pack, made, key)["total"] for key in DEPTH_LABELS}
        sums.update(found)
        lines.append(f"שיעור {number}: " + ", ".join(f"{DEPTH_LABELS[k]}: {n}" for k, n in found.items()))
    lines.append("\nכל השיעורים")
    lines += [f"  {label}: {sums[key]}. {_total(sums[key])}" for key, label in DEPTH_LABELS.items()]
    return "\n".join(lines)


# --- the gap check ----------------------------------------------------------------------------------

def gap_hash(made: Dict[str, Any]) -> str:
    text = json.dumps(made["paragraphs"], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def gap_checked(made: Dict[str, Any]) -> bool:
    """Whether the gap check read the plan as it is now."""
    return made.get("gapCheck", {}).get("hash") == gap_hash(made)


def record_gap_check(made: Dict[str, Any], added: int, causes: Dict[str, int],
                     sources: Dict[str, int]) -> Dict[str, Any]:
    made["gapCheck"] = {"hash": gap_hash(made), "added": added, "causes": causes, "sources": sources}
    return made


def gap_blocks(course_map: Dict[str, Any], pack: Dict[str, Any], made: Dict[str, Any],
               others: Dict[int, Dict[str, Any]]) -> Tuple[List[List[str]], Dict[str, int]]:
    """The work list of the gap check, and how many of each kind it holds."""
    main = course_map.get("depth") == "main"

    def line(label: str, ref: str, idea: Optional[Dict[str, Any]]) -> List[str]:
        if not idea:
            return batch.wrap(f"{ref}: not a planned idea", label)
        out = " (left out of the main depth)" if main and not idea.get("main", True) else ""
        return batch.wrap(f"{ref}{out}: {idea.get('gist', 'no gist')}", label)

    items = {item["id"]: item for _, _, item in _pack_items(pack)}
    blocks: List[List[str]] = []
    found = {"covered": 0, "unused": 0}
    for entry in made["paragraphs"]:
        item = items.get(entry["id"])
        if not item:
            continue
        if not entry["ideas"] and entry.get("kind") == "covered":
            block = [f"=== covered {entry['id']}"]
            for ref in entry.get("by", []):
                block += line("named: ", ref, _named(ref, made, others))
            kind = "covered"
        elif entry["ideas"]:
            used = {n for idea in entry["ideas"] for n in idea["sentences"]}
            left = [n for n in range(1, len(item["sentences"]) + 1) if n not in used]
            if not left:
                continue
            block = [f"=== unused {entry['id']}", f"sentences no idea uses: {', '.join(map(str, left))}"]
            for idea in entry["ideas"]:
                block += line("idea: ", idea["id"], idea)
            kind = "unused"
        else:
            continue
        found[kind] += 1
        blocks.append(block + batch.numbered(item["sentences"]))
    return blocks, found


def add(course_map: Dict[str, Any], pack: Dict[str, Any], made: Dict[str, Any],
        points: List[Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Put missing points into the plan. (what was added, why the others were not). A second run adds nothing.

    Each added row says why the first pass missed it (cause) and where it stands (source)."""
    allowed = deck.lesson_types(course_map, made["lesson"])
    items = {item["id"]: (kind, item) for _, kind, item in _pack_items(pack)}
    entries = {e["id"]: e for e in made["paragraphs"]}
    before = {ident: (bool(e["ideas"]), e.get("kind")) for ident, e in entries.items()}
    homes = {idea["id"]: ident for ident, e in entries.items() for idea in e["ideas"]}
    taken = set(homes)
    added: List[Dict[str, Any]] = []
    skipped: List[str] = []

    def done(ident: str, idea: Dict[str, Any], cause: str, why: Any) -> None:
        source = "lecture" if items.get(ident, ("",))[0] == "lecture" else "reading"
        added.append({"id": idea["id"], "para": ident, "gist": idea.get("gist"), "why": why, "cause": cause,
                      "source": source})

    for point in points:
        if not isinstance(point, dict):
            skipped.append("a row that is not an object")
            continue
        if "idea" in point:  # a left-out idea that belongs to the main depth
            ident = homes.get(str(point["idea"]))
            if not ident:
                skipped.append(f"{point['idea']}: not a planned idea")
                continue
            idea = next(i for i in entries[ident]["ideas"] if i["id"] == point["idea"])
            if not idea.get("main", True):
                idea["main"] = True
                done(ident, idea, "left-out-of-main", point.get("why"))
            continue
        ident = str(point.get("para"))
        numbers = point.get("sentences")
        numbers = numbers if isinstance(numbers, list) else []
        if ident not in items or point.get("type") not in allowed or not str(point.get("gist") or "").strip() \
                or not numbers or not all(type(n) is int and 1 <= n <= len(items[ident][1]["sentences"])
                                          for n in numbers):
            skipped.append(f"{ident}: no such paragraph, type, sentence or gist")
            continue
        entry = entries.get(ident)
        if entry is None:
            entry = entries[ident] = {"id": ident, "labels": [], "ideas": []}
            made["paragraphs"].append(entry)
        if any(idea.get("gist") == point["gist"] for idea in entry["ideas"]):
            continue
        n = 1
        while f"{ident}-g{n}" in taken:
            n += 1
        idea = {"id": f"{ident}-g{n}", "type": point["type"], "sentences": numbers, "gist": point["gist"],
                "main": point.get("weight") == "must"}
        taken.add(idea["id"])
        entry["ideas"].append(idea)
        for key in ("reason", "kind", "by"):
            entry.pop(key, None)
        had, kind = before.get(ident, (False, None))
        cause = "second-point" if had else {"covered": "covered-wrongly", "side": "side",
                                            "example": "example"}.get(kind, "other")
        done(ident, idea, cause, point.get("why"))
    return added, skipped


def _add_file(folder: Path, course_map: Dict[str, Any], pack: Dict[str, Any], made: Dict[str, Any],
              name: str) -> Dict[str, Any]:
    found = json.loads(Path(name).read_text(encoding="utf-8"))
    if not isinstance(found, dict) or not isinstance(found.get("add"), list):
        raise deck.DeckError(f'{name}: expected {{"add": [...]}}')
    current = gap_checked(made)
    ideas = len(_ideas(made))
    added, skipped = add(course_map, pack, made, found["add"])
    report = {"added": [row["id"] for row in added], "skipped": skipped}
    if current and not added:
        return report
    causes = dict(Counter(row["cause"] for row in added))
    sources = dict(Counter(row["source"] for row in added))
    deck.save(folder, "plan", record_gap_check(made, len(added), causes, sources), made["lesson"])
    import learn  # late: only for the rules in force
    path = folder / f"gaps-{made['lesson']}.json"
    kept = deck._read(path) if path.is_file() else {}
    run = {"at": datetime.datetime.now().isoformat(timespec="microseconds"), "lesson": made["lesson"],
           "ideas": ideas, "added": len(added), "causes": causes, "sources": sources,
           "rules": learn.accepted_ids(folder.parent.parent)}
    deck.write_json(path, {"add": kept.get("add", []) + added, "runs": kept.get("runs", []) + [run],
                           "lesson_for_planner": list(dict.fromkeys(kept.get("lesson_for_planner", [])
                                                                    + found.get("lesson_for_planner", [])))})
    return dict(report, causes=causes, sources=sources)


def _others(folder: Path) -> Dict[int, Dict[str, Any]]:
    """Every lesson's plan in the course folder."""
    found = {int(m[1]) for p in folder.glob("plan-*.json") for m in [re.fullmatch(r"plan-(\d+)\.json", p.name)] if m}
    return {n: deck.load(folder, "plan", n) for n in sorted(found)}


def _clean(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _tiling(whole: List[str], parts: List[Tuple[str, List[str]]], unit: str) -> List[str]:
    """The parts, in order, must be exactly the whole."""
    at = 0
    for ident, part in parts:
        if whole[at:at + len(part)] != part:
            return [f"{ident}: does not follow on from {unit} {at + 1} of the transcript"]
        at += len(part)
    if at < len(whole):
        after = parts[-1][0] if parts else "the start"
        return [f"{len(whole) - at} {unit}s after {after} are in no topic"]
    return []


def topic_problems(lecture: Dict[str, Any], transcript: Optional[str] = None) -> List[str]:
    """Compare by words with the raw transcript and by sentence with the pack's sentence list."""
    topics = lecture.get("topics", [])
    raw = transcript if transcript is not None else lecture.get("raw")
    sentences = lecture.get("sentences")
    if raw is None and sentences is None:
        return ["there is no whole transcript to compare the topics with (give --transcript)"]
    out: List[str] = []
    if raw is not None:
        out += _tiling(_clean(raw).split(), [(t["id"], _clean(t["raw"]).split()) for t in topics], "word")
    if sentences is not None:
        out += _tiling([_clean(s) for s in sentences],
                       [(t["id"], [_clean(s) for s in t["sentences"]]) for t in topics], "sentence")
    return out


def _need(folder: Path, kind: str, lesson: Optional[int] = None) -> Dict[str, Any]:
    doc = deck.load(folder, kind, lesson)
    if doc is None:
        raise deck.DeckError(f"missing {deck.path_for(folder, kind, lesson)}")
    return doc


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Check and count the card plan of a lesson.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "topics", "show", "gaps", "add"):
        p = sub.add_parser(name)
        p.add_argument("course")
        p.add_argument("--lesson", type=int, required=name != "show")
        deck.add_registry_args(p)
        if name == "gaps":
            p.add_argument("--out", required=True)
        if name == "add":
            p.add_argument("file")
        if name == "topics":
            p.add_argument("--transcript", help="the raw transcript file, when the pack does not hold it")
    args = ap.parse_args(argv)
    try:
        folder = deck.find_course_dir(args.course, args.term, args.data_dir)
        if args.lesson is None:
            planned = [(n, _need(folder, "pack", n), made) for n, made in _others(folder).items()]
            if not planned:
                raise deck.DeckError("no lesson has a plan yet")
            course_map, others = _need(folder, "course"), _others(folder)
            stale = {n: check(course_map, pack, made, others)[0] for n, pack, made in planned}
            fine = [row for row in planned if not stale[row[0]]]
            for n, problems in stale.items():
                if problems:
                    print(f"שיעור {n}: the plan does not fit the lesson's text, so it is not counted")
                    print("\n".join(f"  {problem}" for problem in problems))
            if fine:
                print(render_course(fine))
            return int(len(fine) != len(planned))
        pack = _need(folder, "pack", args.lesson)
        if args.cmd == "topics":
            if pack.get("lecture") is None:
                print("no lecture in this lesson")
                return 0
            transcript = None
            if args.transcript:
                transcript = Path(args.transcript).read_text(encoding="utf-8")
            problems = topic_problems(pack["lecture"], transcript)
            print("\n".join(problems) if problems else "the topics cover the whole transcript")
            return 1 if problems else 0
        course_map = _need(folder, "course")
        made = _need(folder, "plan", args.lesson)
        if made["lesson"] != args.lesson:
            raise deck.DeckError(f"the plan file is of lesson {made['lesson']}")
        others = _others(folder)
        if args.cmd == "add":
            print(json.dumps(_add_file(folder, course_map, pack, made, args.file), ensure_ascii=False))
            return 0
        problems, uncovered = check(course_map, pack, made, others)
        if problems:
            print("\n".join(problems))
            return 1
        if args.cmd == "gaps":
            blocks, found = gap_blocks(course_map, pack, made, others)
            print(json.dumps(dict(found, files=batch.write(args.out, blocks) if blocks else []), ensure_ascii=False))
            return 0
        if args.cmd == "show":
            print(render(course_map, pack, made))
            return 0
        print(f"the plan is fine: {counts(pack, made)['total']} cards")
        for ident, left in uncovered.items():
            print(f"{ident}: no idea covers sentences {', '.join(map(str, left))}")
        for ident in old_reasons(made):
            print(f"{ident}: an old reason without a kind, not checked")
        return 0
    except (deck.DeckError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
