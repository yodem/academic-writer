#!/usr/bin/env python3
"""Write what the anki agents read, as plain text nothing can cut, and save the writer's batches.

    batch.py folder <course>                                      print the card folder
    batch.py topics <course> --lesson N --out FILE                the numbered lecture sentences
    batch.py breaks <course> --lesson N --out FILE                each uncertain break with the lines around it
    batch.py read   <course> --lesson N --ids ID... --out FILE    paragraphs and topics [--plan] [--cards]
    batch.py audit  <course> --lesson N --ids CARD... --check REPORT --out FILE
    batch.py ids    <course> --lesson N [--audit]                 the batches, as a JSON list of id lists
    batch.py save   <course> --lesson N FILE...                   merge the writer's JSON batches into the cards

read and audit put the student's accepted rules (learn.py) at the top of what they write. read --plan shows the
ideas of the course's depth only. A saved card whose idea already has a card takes that card's id.
save refuses a lesson whose plan has not passed the gap check (plan.py add) as it is now. A lesson that already
has cards from before the gap check existed is let through; --without-gap-check saves anyway. An idea's old
card is reused only while it quotes the same text.

One sentence per line. A long line is wrapped onto "(continued)" lines and a large batch is split into several
files; the commands that write files print their names as a JSON list. All take --data-dir and --term.
Exit 0 done, 1 a card was refused (save; nothing saved), 2 bad arguments or unreadable input.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import deck

MORE = "  (continued) "
SAME_WORD = "  (continued, same word) "
AROUND = 3  # sentences shown on each side of an uncertain break

Block = List[str]  # a heading line and its body, kept in one file when it fits


def wrap(text: str, prefix: str = "") -> List[str]:
    """The text on one line, or wrapped at spaces; a word longer than a line is cut and marked as one word."""
    width = deck.thresholds()["batchLineMaxChars"] - len(SAME_WORD)
    rest, lead, out = prefix + " ".join(str(text).split()), "", []
    while len(rest) > width:
        cut = rest.rfind(" ", len(prefix) if not out else 0, width + 1)
        if cut > 0:
            out.append(lead + rest[:cut])
            rest, lead = rest[cut + 1:], MORE
        else:
            out.append(lead + rest[:width])
            rest, lead = rest[width:], SAME_WORD
    return out + [lead + rest]


def numbered(sentences: Sequence[str], chosen: Sequence[int] = (), first: int = 1,
             last: Optional[int] = None) -> List[str]:
    out: List[str] = []
    for n in range(max(first, 1), min(last or len(sentences), len(sentences)) + 1):
        out += wrap(sentences[n - 1], f"{'* ' if n in chosen else ''}{n}. ")
    return out


def write(out: str, blocks: List[Block]) -> List[str]:
    """One file, or FILE-1, FILE-2... A block too large for one file repeats its heading in the next."""
    limit = deck.thresholds()["batchFileMaxBytes"]
    size = lambda line: len(line.encode("utf-8")) + 1
    files: List[List[str]] = [[]]
    used = 0
    for block in blocks:
        if files[-1] and used + sum(map(size, block)) > limit:
            files.append([])
            used = 0
        units: List[Block] = []  # a sentence stays with its continuation lines
        for line in block:
            if units and line.startswith((MORE, SAME_WORD)):
                units[-1].append(line)
            else:
                units.append([line])
        for unit in units:
            if files[-1] and used + sum(map(size, unit)) > limit:
                head = block[0] + " (continued)"
                files.append([head])
                used = size(head)
            files[-1] += unit
            used += sum(map(size, unit))
    target = Path(out)
    names = [target] if len(files) == 1 else [
        target.with_name(f"{target.stem}-{i}{target.suffix}") for i in range(1, len(files) + 1)]
    target.parent.mkdir(parents=True, exist_ok=True)
    for name, lines in zip(names, files):
        name.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return [str(name) for name in names]


# --- the pack -------------------------------------------------------------------------------------

def _need(folder: Path, kind: str, lesson: Optional[int] = None) -> Dict[str, Any]:
    doc = deck.load(folder, kind, lesson)
    if doc is None:
        raise deck.DeckError(f"missing {deck.path_for(folder, kind, lesson)}")
    return doc


def _groups(pack: Dict[str, Any]) -> List[Tuple[Optional[dict], List[dict]]]:
    """(work, its paragraphs) in reading order, then (None, the lecture topics)."""
    deck.pack_index(pack)
    out = [(work, work["paragraphs"]) for work in pack["works"]]
    return out + [(None, (pack.get("lecture") or {}).get("topics", []))]


def _unclear(pack: Dict[str, Any], topic: Dict[str, Any]) -> List[dict]:
    lecture = pack["lecture"]
    start = 0
    for other in lecture["topics"]:
        if other["id"] == topic["id"]:
            break
        start += len(other["sentences"])
    return [u for u in lecture.get("unclear", [])
            if (start < u["sentence"] <= start + len(topic["sentences"]) if "sentence" in u
                else bool(u["a"]) and u["a"] in topic["text"])]


def item_block(pack: Dict[str, Any], ident: str, chosen: Sequence[int] = ()) -> Block:
    for work, items in _groups(pack):
        for at, item in enumerate(items):
            if item["id"] != ident:
                continue
            out = [f"=== {ident} (lesson {pack['lesson']})"]
            out += wrap(work["title"] if work else item.get("title", "הרצאה"), "work: " if work else "topic: ")
            if work:
                out += [f"page: {item['page'] or 'none'}", f"role: {item['role']}", "layer: text",
                        f"language: {work['language']}"]
            else:
                out += ["layer: lecture"]
                for u in _unclear(pack, item):
                    out += wrap(f"sentence {u.get('sentence', '?')}: {u['a']!r} or {u['b']!r}", "unclear: ")
            out += [f"before: {items[at - 1]['id'] if at else 'none'}",
                    f"after: {items[at + 1]['id'] if at + 1 < len(items) else 'none'}"]
            return out + numbered(item["sentences"], chosen)
    raise deck.DeckError(f"{ident} is not a paragraph or topic of lesson {pack['lesson']}")


def break_blocks(pack: Dict[str, Any]) -> List[Block]:
    items = {item["id"]: (group, at, item) for _, group in _groups(pack) for at, item in enumerate(group)}
    out: List[Block] = []
    for found in pack.get("uncertainBreaks", []):
        group, at, item = items[found["para"]]
        if "sentence" in found:
            n = found["sentence"]
            block = [f"=== split {item['id']}:{n}"] + wrap(found.get("why", ""), "why: ")
            block += numbered(item["sentences"], (), n - AROUND, n - 1) + ["--- a new paragraph here? ---"]
            block += numbered(item["sentences"], (), n, n + AROUND - 1)
        else:
            block = [f"=== join {item['id']}"] + wrap(found.get("why", ""), "why: ")
            if at:
                above = group[at - 1]["sentences"]
                block += [f"end of {group[at - 1]['id']}:"] + numbered(above, (), len(above) - AROUND + 1)
            block += [f"--- does {item['id']} continue it? ---"] + numbered(item["sentences"], (), 1, AROUND)
        out.append(block)
    return out


# --- cards ----------------------------------------------------------------------------------------

def card_block(card: Dict[str, Any], heading: str) -> Block:
    out = [f"{heading} {card['id']}"]
    for key, value in card.items():
        if key in ("id", "sources") + deck.RESULTS:
            continue
        out += wrap(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), f"{key}: ")
    for source in card["sources"]:
        where = f"source: {source['para']} sentences {source['sentences']}"
        out += [where + (f" lesson {source['lesson']}" if "lesson" in source else "")]
        if "translation" in source:
            out += wrap(source["translation"], "translation: ")
    current = deck.content_hash(card)
    for name in deck.RESULTS:  # only a result that judged the card as it is now
        result = card.get(name)
        if result and result["hash"] == current and not result["pass"]:
            for problem in result.get("problems", []):
                out += wrap(problem, f"{name} failed: ")
    return out


def _existing(folder: Path, number: int, ids: Sequence[str], made: Optional[dict]) -> List[Block]:
    ideas = {idea["id"] for e in (made or {}).get("paragraphs", []) if e["id"] in ids for idea in e["ideas"]}
    return [card_block(card, "=== existing card") for card in deck.load_cards(folder)
            if (card["lesson"] in (0, number) and card.get("idea") in ideas)
            or any(s["para"] in ids and s.get("lesson", card["lesson"]) == number for s in card["sources"])]


def read_blocks(folder: Path, number: int, ids: Sequence[str], plan: bool, cards: bool) -> List[Block]:
    pack = _need(folder, "pack", number)
    made = _need(folder, "plan", number) if plan else deck.load(folder, "plan", number)
    entries = {e["id"]: e for e in (made or {}).get("paragraphs", [])}
    depth = (deck.load(folder, "course") or {}).get("depth", "full")
    out: List[Block] = []
    for ident in ids:
        block = item_block(pack, ident)
        if plan:
            entry = entries.get(ident, {"ideas": []})
            chosen = deck.ideas_at(entry, depth)
            for idea in chosen:
                block += wrap(json.dumps(idea, ensure_ascii=False), "idea: ")
            if entry["ideas"] and not chosen:
                block += ["no idea: left out of the main depth"]
            if not entry["ideas"]:
                why = " ".join(filter(None, [entry.get("kind"), ", ".join(entry.get("by", [])), entry.get("reason")]))
                block += wrap(why or "not in the plan", "no idea: ")
        out.append(block)
    return out + (_existing(folder, number, ids, made) if cards else [])


def audit_blocks(folder: Path, number: int, ids: Sequence[str], report: str) -> List[Block]:
    found = json.loads(Path(report).read_text(encoding="utf-8"))["cards"]
    by_id = {card["id"]: card for card in deck.load_cards(folder)}
    packs: Dict[int, dict] = {}
    out: List[Block] = []
    for ident in ids:
        if ident not in by_id or ident not in found:
            raise deck.DeckError(f"{ident} is not in the cards and the check report")
        card = by_id[ident]
        block = card_block(card, "=== card")
        block += [f"hash: {found[ident]['hash']}"]
        for warning in found[ident].get("warnings", []):
            block += wrap(warning, "warning: ")
        out.append(block)
        for source in card["sources"]:
            at = source.get("lesson", card["lesson"] or number)
            if at not in packs:
                packs[at] = _need(folder, "pack", at)
            paragraph = item_block(packs[at], source["para"], source["sentences"])
            paragraph[0] += f" for card {ident} (* marks the chosen sentences)"
            out.append(paragraph)
    return out


def batches(folder: Path, number: int, audit: bool) -> List[List[str]]:
    """Ids in reading order by writer batch; with audit, the passing unjudged cards, a paragraph's together."""
    limits = deck.thresholds()
    if not audit:
        ids = [item["id"] for _, items in _groups(_need(folder, "pack", number)) for item in items]
        size = limits["writerBatchParagraphs"]
        return [ids[i:i + size] for i in range(0, len(ids), size)]
    order: Dict[Tuple[int, str], int] = {}
    groups: Dict[Tuple[int, str], List[str]] = {}
    for card in deck.load_cards(folder):
        current = deck.content_hash(card)
        code, verdict = card.get("codeCheck"), card.get("verdict")
        if card["lesson"] != number or not code or not code["pass"] or code["hash"] != current \
                or (verdict and verdict["hash"] == current):
            continue
        source = card["sources"][0]
        at = source.get("lesson", number)
        key = (at, source["para"])
        if key not in order:
            pack = deck.load(folder, "pack", at)
            ids = [item["id"] for _, items in _groups(pack) for item in items] if pack else []
            order[key] = ids.index(key[1]) if key[1] in ids else len(ids)
        groups.setdefault(key, []).append(card["id"])
    size = limits["auditorBatchCards"]
    out: List[List[str]] = [[]]
    for key in sorted(groups, key=lambda k: (k[0], order[k])):
        group = groups[key]
        if out[-1] and len(out[-1]) + len(group) > size:
            out.append([])
        for ident in group:  # a paragraph with more cards than a batch holds is the only one divided
            if len(out[-1]) == size:
                out.append([])
            out[-1].append(ident)
    return [group for group in out if group]


def _unchecked_plan(folder: Path, number: int) -> bool:
    """Whether a lesson's cards must wait: its plan was not gap checked as it is now. Only a lesson that has cards
    and was never gap checked (an older course) is let through."""
    import plan  # late: it imports this module
    if not number:
        return False
    made = deck.load(folder, "plan", number)
    if made and plan.gap_checked(made):
        return False
    checked = bool(made) and ("gapCheck" in made or (folder / f"gaps-{number}.json").is_file())
    return checked or not any(card["lesson"] == number for card in deck.load_cards(folder))


def _same_source(folder: Path, old: dict, new: dict, packs: Dict[int, Optional[dict]]) -> bool:
    """Whether the old card still quotes what the new one names. Paragraph ids move when a break changes."""
    for source in new["sources"]:
        at = source.get("lesson", new["lesson"])
        if at not in packs:
            packs[at] = deck.load(folder, "pack", at) if at else None
        item = deck.pack_index(packs[at]).get(source["para"]) if packs[at] else None
        numbers = source["sentences"]
        if not item or not all(1 <= n <= len(item["sentences"]) for n in numbers):
            return False
        named = {item["sentences"][n - 1] for n in numbers}
        if not any(set(o["key"]) == named and o["text"] == item["text"] if "text" in o and "key" in o
                   else o["para"] == source["para"] and set(o["sentences"]) == set(numbers) for o in old["sources"]):
            return False
    return True


def save(folder: Path, slug: str, number: int, files: Sequence[str],
         gate: bool = True) -> Tuple[List[str], Dict[str, List[str]]]:
    """(problems, merge report). Every batch is checked first; one wrong card and nothing is saved."""
    if gate and _unchecked_plan(folder, number):
        return [f"Lesson {number}: the gap check has not read this lesson's plan as it is now (or there is no "
                "plan), so no card was saved. Run it (plan.py gaps, then plan.py add) and save again."], {}
    course_map = _need(folder, "course")
    lesson = deck.lesson_of(course_map, number) if number else {}
    domain = deck.load_domain(lesson.get("domain") or course_map["domain"])
    new: List[dict] = []
    bad: List[str] = []
    for name in files:
        doc = json.loads(Path(name).read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get("cards"), list):
            raise deck.DeckError(f'{name}: expected {{"cards": [...]}}')
        for i, card in enumerate(doc["cards"], 1):
            found = deck.validate(card, "cards", "card") or deck.card_problems(card, domain)
            if not found:
                if card["lesson"] not in (0, number):
                    found = ["a card of another lesson"]
                elif any(key in source for source in card["sources"] for key in deck.CODE_SOURCE_KEYS):
                    found = ["quote text typed by the model"]
            bad += [f"{name} card {i}: {problem}" for problem in found]
            new.append(card)
    if bad:
        return bad, {}
    known: Dict[Tuple[int, str], List[dict]] = {}
    for card in deck.load_cards(folder):
        if card.get("idea"):
            known.setdefault((card["lesson"], card["idea"]), []).append(card)
    packs: Dict[int, Optional[dict]] = {}
    taken = {card["id"] for card in new if card.get("id")}
    for card in new:  # a second save of the same idea updates its card instead of copying it
        if card.get("id"):
            continue
        for old in known.get((card["lesson"], card.get("idea")), []):
            if old["id"] not in taken and _same_source(folder, old, card, packs):
                card["id"] = old["id"]
                taken.add(old["id"])
                break
    try:
        cards, report = deck.merge(deck.load_cards(folder), new, slug, lesson=number)
    except deck.DeckError as exc:
        return [str(exc)], {}
    deck.save_cards(folder, slug, cards)
    return [], report


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Write the agents' batch files and save the writer's cards.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    commands = {}
    for name in ("folder", "topics", "breaks", "read", "audit", "ids", "save"):
        p = commands[name] = sub.add_parser(name)
        p.add_argument("course")
        deck.add_registry_args(p)
        if name != "folder":
            p.add_argument("--lesson", type=int, required=True)
        if name in ("topics", "breaks", "read", "audit"):
            p.add_argument("--out", required=True)
        if name in ("read", "audit"):
            p.add_argument("--ids", nargs="+", required=True)
    commands["read"].add_argument("--plan", action="store_true", help="add the plan's ideas")
    commands["read"].add_argument("--cards", action="store_true", help="add the existing cards of those ids")
    commands["audit"].add_argument("--check", required=True, help="the report check.py run printed")
    commands["ids"].add_argument("--audit", action="store_true", help="card ids that wait for a verdict")
    commands["save"].add_argument("files", nargs="+")
    commands["save"].add_argument("--without-gap-check", action="store_true", help="save though no gap check ran")
    args = ap.parse_args(argv)
    try:
        folder = deck.find_course_dir(args.course, args.term, args.data_dir)
        if args.cmd == "folder":
            print(folder)
        elif args.cmd == "ids":
            print(json.dumps(batches(folder, args.lesson, args.audit)))
        elif args.cmd == "save":
            problems, report = save(folder, args.course, args.lesson, args.files, not args.without_gap_check)
            if problems:
                print("\n".join(problems), file=sys.stderr)
                return 1
            print(json.dumps(report))
        else:
            if args.cmd == "read":
                blocks = read_blocks(folder, args.lesson, args.ids, args.plan, args.cards)
            elif args.cmd == "audit":
                blocks = audit_blocks(folder, args.lesson, args.ids, args.check)
            elif args.cmd == "breaks":
                blocks = break_blocks(_need(folder, "pack", args.lesson))
            else:
                lecture = _need(folder, "pack", args.lesson).get("lecture") or {}
                if not lecture.get("sentences"):
                    raise deck.DeckError("this lesson has no lecture")
                blocks = [["=== lecture sentences"] + numbered(lecture["sentences"])]
            if args.cmd in ("read", "audit"):
                import learn  # late: it imports this module
                rules = learn.accepted(folder.parent.parent)
                if rules:
                    blocks = [["=== the student's rules (accepted; follow them)"]
                              + [line for rule in rules for line in wrap(rule, "- ")]] + blocks
            print(json.dumps(write(args.out, blocks), ensure_ascii=False))
        return 0
    except (deck.DeckError, OSError, ValueError, KeyError) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
