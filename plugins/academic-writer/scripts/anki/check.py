"""Quote builder and code check of the anki cards.

check.py run <course> --lesson <n> [--translate]   copy each card's quote from the pack and record codeCheck
                                                   (0: the course-wide overviews, whose sources name a lesson)
check.py verdicts <course> <file or ->              record the checker's verdicts and apply its ready fixes

The writer names a paragraph and sentence numbers; text, key, cite and lang are written here only. A verdict is
[{"id", "hash", "pass", "problems", "fix"}], where hash is the one `run` printed, so it cannot pass text it did not
read. A fix (corrected fields of a failed card) is applied, and the card then waits for a new check. A passed card
whose source text was only cleaned keeps its verdict. Failures are kept in review-log.json for learn.py.
Both commands print JSON. Exit 1: a card failed (run) or a verdict was refused (verdicts). Exit 2: cannot run.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import collect
import deck

TYPED = "quote text typed by the model"
LECTURE_CITE = "הרצאה, שיעור {}, נוקה קלות"
SUMMARY = {"he": " (תקציר)", "en": " (summary)"}
HEBREW = re.compile(r"[א-ת]")
# Hebrew prefix letters that may be glued to a name
PREFIXES = "[ושכלמבדה]{0,3}"
LECTURER = re.compile(r"(?<!\w)(?:(?:[ושכמד]{0,2}ה|ל)(?:מרצה|מרצים|מרצות)(?!\w)|lecturer)")
TITLES = re.compile(r"(?<!\w)(?:ד\"ר|פרופסור|פרופ'?|דוקטור|dr\.?|prof\.?|professor)(?!\w)")
TWO_IN_ONE = re.compile(r"\?.*\?|(?<!\w)ו(?:מה|מדוע|איך|כיצד|למה|מי|איזה|איזו|אילו|במה|מתי|היכן|האם)(?!\w)(?!\s+ש)"
                        r"|\band (?:what|why|how|who|which|when|where)\b")
MARKS = str.maketrans({"״": '"', "“": '"', "”": '"', "„": '"', "׳": "'", "‘": "'", "’": "'", "־": "-"})


def plain(text: str) -> str:
    """For matching names only: no niqqud or accents, one kind of quote mark, no case."""
    bare = "".join(c for c in unicodedata.normalize("NFD", text.translate(MARKS)) if not unicodedata.combining(c))
    return bare.casefold()


def _has(word: str, text: str) -> bool:
    word = plain(word).strip()
    return bool(word) and re.search(r"(?<!\w)" + PREFIXES + re.escape(word) + r"(?!\w)", plain(text)) is not None


def _names(lecturers: Sequence[str]) -> List[str]:
    """Each lecturer's full name and surname, without titles."""
    out: List[str] = []
    for lecturer in lecturers:
        words = TITLES.sub(" ", plain(lecturer)).split()
        if words:
            out.append(" ".join(words))
            if len(words[-1]) >= 3:
                out.append(words[-1])
    return out


def cite(work: Dict[str, Any], paragraph: Dict[str, Any]) -> str:
    """The work and the place the pack gives; a paragraph with no marker gets no place."""
    style, text, page = work["cite"]["style"], work["cite"]["text"], paragraph["page"]
    if page and style == "printed":
        if work["language"] == "he":
            text += f", עמ' {page}"
        else:
            text += f", {'pp.' if '-' in page else 'p.'} {page}"
    elif page and style == "section":
        text += f", {'§§' if '-' in page else '§'}{page}"
    elif page and style == "stephanus":
        text += f", {page}"
    return text + (SUMMARY[work["language"]] if paragraph["role"] == "summary" else "")


def _code_wrote(card: Dict[str, Any]) -> bool:
    """Whether quote keys that differ from the pack may be rebuilt: an untouched card that passed (the pack
    changed), or a card rewritten after it failed for typed text."""
    last = card.get("codeCheck")
    if not last:
        return False
    same = last["hash"] == deck.content_hash(card)
    if last["pass"]:
        return same
    return not same and any(TYPED in problem for problem in last.get("problems", []))


def check_card(card: Dict[str, Any], course_map: Dict[str, Any], packs: Dict[int, Dict[str, Any]],
               translate: bool = False, lecturers: Sequence[str] = ()) -> Tuple[List[str], List[str]]:
    """Write the quote keys into the card's sources and return (failures, warnings for the checker).

    packs is by lesson number. A card of lesson 0 is a course-wide overview: each source names its lesson."""
    number = card["lesson"]
    own = deck.lesson_of(course_map, number) if number else {}
    domain = deck.load_domain(own.get("domain") or course_map["domain"])
    if number:
        allowed = deck.lesson_types(course_map, number)
    else:
        excluded = course_map.get("typeOverrides", {}).get("exclude", [])
        allowed = {key: value for key, value in deck.types(domain).items() if key not in excluded}
    rebuild = _code_wrote(card)
    problems: List[str] = deck.card_problems(card, domain)
    warnings: List[str] = []
    if not number and card.get("layer") != "overview":
        problems.append("a card of lesson 0 must be an overview")

    for field in ("question", "short", "elaboration", "context"):
        if not str(card.get(field) or "").strip():
            problems.append(f"the card has no {field}")
    if card.get("type") in deck.types(domain) and card["type"] not in allowed:
        problems.append(f"type {card['type']!r} is excluded for this lesson")

    lecture = card.get("layer") == "lecture"
    sources = card.get("sources") or []
    if not sources:
        problems.append("the card has no quotation")
    cited_works = set()
    cited_lessons: Dict[int, None] = {}  # in the order cited
    distinct = set()
    for source in sources:
        ident = source.get("para")
        at = source.get("lesson", number or None)
        if not at:
            problems.append(f"the source {ident} names no lesson")
            continue
        distinct.add((at, ident))
        if number and at != number:
            problems.append(f"{ident} is of another lesson ({at}): a card of lesson {number} cites its own only")
            continue
        pack = packs.get(at)
        if pack is None:
            problems.append(f"no pack for lesson {at}")
            continue
        cited_lessons[at] = None
        wanted = deck.quote_language(course_map, at, translate) == "with-translation"
        item = deck.pack_index(pack).get(ident)
        works = {p["id"]: work for work in pack["works"] for p in work["paragraphs"]}
        if item is None:
            problems.append(f"unknown paragraph: {ident}")
            continue
        work = works.get(ident)  # None for a lecture topic
        if lecture and work:
            problems.append(f"a lecture card cites the reading {ident}")
        elif not lecture and not work:
            problems.append(f"a {card.get('layer')} card cites the lecture {ident}")
        sentences = item["sentences"]
        chosen = sorted(set(source.get("sentences") or []))
        missing = [n for n in chosen if not 1 <= n <= len(sentences)]
        if missing or not chosen:
            problems.append(f"{ident} has no sentence {', '.join(map(str, missing)) or '(none named)'}")
            continue
        key = [sentences[n - 1] for n in chosen]
        if not all(sentence in item["text"] for sentence in key):
            problems.append(f"a sentence of {ident} does not stand in its paragraph: fix the pack")
            continue
        language = work["language"] if work else "he"
        built = {"text": item["text"], "key": key, "lang": language,
                 "cite": cite(work, item) if work else LECTURE_CITE.format(at)}
        if not rebuild and any(name in source and source[name] != built[name] for name in deck.CODE_SOURCE_KEYS):
            problems.append(f"{TYPED} for {ident}: only code writes text, key, cite and lang")
        else:
            source.update(built)
        if work:
            cited_works.add(work["id"])

        translation = source.get("translation")
        if translation is not None:
            if language == "he":
                problems.append(f"{ident}: a Hebrew quote takes no translation")
            elif not HEBREW.search(translation):
                problems.append(f"{ident}: the translation is not Hebrew")
            elif not wanted:
                warnings.append(f"{ident}: a translation was not asked for")
        elif wanted and language != "he":
            problems.append(f"{ident}: the Hebrew translation is missing")

    overview = card.get("layer") == "overview" or card.get("type") == "overview"
    if overview and len(distinct) < 2:
        problems.append("an overview card needs two paragraphs or more")
    if not overview and len(cited_works) > 1:
        problems.append("a card that is not an overview quotes one work only")

    if card.get("wrong"):
        problems += _wrong_form(card)

    names = _names(lecturers)
    for field in ("question", "short"):
        value = str(card.get(field) or "")
        if LECTURER.search(plain(value)) or any(_has(name, value) for name in names):
            problems.append(f"the lecturer is the subject of the {field}: ask about the content")

    for at in cited_lessons:
        found = _warnings(card, deck.lesson_of(course_map, at), packs[at])
        warnings += [warning for warning in found if warning not in warnings]
    return problems, warnings


def _letters(text: str) -> str:
    """Letters and digits only: extraction leaves stray spaces inside words, so spacing proves nothing here."""
    return re.sub(r"[\W_]+", "", plain(text))


def _wrong_form(card: Dict[str, Any]) -> List[str]:
    """The wrong form is shown to the student, so it must be one the quoted text gives, and never the answer."""
    out: List[str] = []
    wrong, short = str(card["wrong"]), str(card.get("short") or "")
    # punctuation may be the whole mistake, so there only the spacing is ignored
    if "".join(wrong.split()) == "".join(short.split()):
        out.append("the wrong form and the answer are the same")
    if not _letters(wrong) or not any(_letters(wrong) in _letters(s.get("text", "")) for s in card.get("sources") or []):
        out.append("the wrong form is not in the quoted text: take it from there word for word")
    return out


def _warnings(card: Dict[str, Any], lesson: Dict[str, Any], pack: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    quoted = [s.get("text", "") for s in card.get("sources") or []] if card.get("layer") == "lecture" else []
    seen = [str(card.get(f) or "") for f in ("question", "short", "elaboration", "context")] + quoted
    for pair in lesson.get("nameCorrections", []):
        if any(_has(pair["wrong"], text) for text in seen):
            out.append(f"possible garble: {pair['wrong']!r} (the course map has {pair['right']!r})")
    spoken = pack.get("lecture") or {}
    numbered = spoken.get("sentences", [])
    for unclear in spoken.get("unclear", []):
        at = unclear.get("sentence")
        if at and at <= len(numbered):
            found = any(numbered[at - 1] in text for text in quoted)
        else:
            found = any(_has(unclear["a"], text) for text in quoted)
        if found:
            out.append(f"unclear word in the quoted lecture: {unclear['a']!r} or {unclear['b']!r}")
    if TWO_IN_ONE.search(plain(str(card.get("question") or ""))):
        out.append("the question looks like two questions in one")
    if len(str(card.get("short") or "").split()) > deck.thresholds()["shortAnswerWarnWords"]:
        out.append("the short answer is long")
    return out


def _need(folder: Path, kind: str, lesson: Optional[int] = None) -> Dict[str, Any]:
    doc = deck.load(folder, kind, lesson)
    if doc is None:
        raise deck.DeckError(f"no {deck.path_for(folder, kind, lesson).name} in the course folder")
    return doc


def _pack(folder: Path, slug: str, number: int) -> Dict[str, Any]:
    pack = _need(folder, "pack", number)
    if pack["lesson"] != number or pack["course"] != slug:
        raise deck.DeckError("the pack file is of another course or lesson")
    return pack


FIXABLE = ("question", "short", "elaboration", "context", "wrong", "chain", "link", "roles", "sides", "rows", "axis", "term",
           "original", "sources")
REVIEW_LOG = "review-log.json"


def _only_cleaned(old: Dict[str, Any], new: Dict[str, Any], stephanus: Sequence[str] = ()) -> bool:
    """Whether the two differ only by marks collect.tidy removes from the quoted text: same words, same card.

    stephanus names the paragraphs of works cited that way; only there may a bracketed number go."""
    def card(made: Dict[str, Any]) -> str:
        return deck.content_hash(dict(made, sources=[
            {k: v for k, v in s.items() if k not in deck.CODE_SOURCE_KEYS} for s in made["sources"]]))

    def words(text: str) -> List[str]:
        return re.findall(r"\w+", unicodedata.normalize("NFKD", text).lower())

    def same(dirty: str, clean: str, numbered: bool) -> bool:
        return words(collect.tidy(dirty, numbered, frozenset(words(clean)))[0]) == words(clean)

    return card(old) == card(new) and all(
        a.get("lang") == b.get("lang") and len(a.get("key", [])) == len(b.get("key", []))
        and all(same(x, y, b.get("para") in stephanus) for x, y in
                [(a.get("text", ""), b.get("text", ""))] + list(zip(a.get("key", []), b.get("key", []))))
        for a, b in zip(old["sources"], new["sources"]))


def run(folder: Path, slug: str, number: int, translate: bool) -> Dict[str, Any]:
    course_map = _need(folder, "course")
    packs = {number: _pack(folder, slug, number)} if number else {}
    # the folder is <registry>/anki/<course>, the lecturer's name is in <registry>/<course>.json
    registry = json.loads((folder.parent.parent / f"{slug}.json").read_text(encoding="utf-8"))
    lecturers = [registry["lecturer"]] if registry.get("lecturer") else []
    cards = deck.load_cards(folder)
    report: Dict[str, Any] = {}
    for card in cards:
        if card["lesson"] != number:
            continue
        for at in [] if number else [s["lesson"] for s in card["sources"] if "lesson" in s]:
            if at not in packs:
                try:
                    deck.lesson_of(course_map, at)
                    packs[at] = _pack(folder, slug, at)
                except deck.DeckError:
                    pass  # check_card fails the cards that name it; the others go on
        old = copy.deepcopy(card)
        verdict = old.get("verdict") or {}
        passed = verdict.get("pass") and verdict.get("hash") == deck.content_hash(old)
        problems, warnings = check_card(card, course_map, packs, translate, lecturers)
        deck.record(card, "codeCheck", not problems, problems)
        numbered = [p["id"] for pack in packs.values() for work in pack["works"]
                    if work["cite"]["style"] == "stephanus" for p in work["paragraphs"]]
        if passed and not problems and verdict["hash"] != deck.content_hash(card) \
                and _only_cleaned(old, card, numbered):
            deck.record(card, "verdict", True)
        report[card["id"]] = {"pass": not problems, "hash": card["codeCheck"]["hash"], "problems": problems,
                              "warnings": warnings}
    if report:
        deck.save_cards(folder, slug, cards)
    return {"lesson": number, "checked": len(report), "failed": sum(not r["pass"] for r in report.values()),
            "cards": report}


def _fixed(card: Dict[str, Any], fix: Any, course_map: Dict[str, Any]) -> Dict[str, Any]:
    """The card with the reviewer's corrected fields, or a DeckError saying why the fix cannot be taken."""
    if not isinstance(fix, dict) or not fix or set(fix) - set(FIXABLE):
        raise deck.DeckError("a fix changes only " + ", ".join(FIXABLE))
    new = dict(card, **fix)
    if "sources" in fix:  # code writes the quotes again
        if not isinstance(fix["sources"], list) or not all(isinstance(s, dict) for s in fix["sources"]):
            raise deck.DeckError("sources are a list of {para, sentences}")
        new["sources"] = [{k: v for k, v in s.items() if k not in deck.CODE_SOURCE_KEYS} for s in fix["sources"]]
    own = deck.lesson_of(course_map, card["lesson"]) if card["lesson"] else {}
    domain = deck.load_domain(own.get("domain") or course_map["domain"])
    problems = deck.validate(new, "cards", "card") or deck.card_problems(new, domain)
    if problems:
        raise deck.DeckError("; ".join(problems))
    return new


def verdicts(folder: Path, slug: str, found: Any) -> Dict[str, Any]:
    if not isinstance(found, list) or not all(isinstance(v, dict) for v in found):
        raise deck.DeckError("verdicts are a list of objects")
    cards = deck.load_cards(folder)
    by_id = {card["id"]: card for card in cards}
    out: Dict[str, Any] = {"recorded": [], "failed": [], "refused": {}, "fixed": [], "notFixed": {}}
    failures: List[dict] = []
    for verdict in found:
        ident, problems = str(verdict.get("id")), verdict.get("problems", [])
        card = by_id.get(ident)
        if card is None:
            out["refused"][ident] = "no such card"
        elif not isinstance(verdict.get("pass"), bool) or not (
                isinstance(problems, list) and all(isinstance(p, str) for p in problems)):
            out["refused"][ident] = "pass must be true or false and problems a list of strings"
        elif verdict.get("hash") != deck.content_hash(card):
            out["refused"][ident] = "the card is not the one the checker read (hash)"
        else:
            deck.record(card, "verdict", verdict["pass"], problems)
            out["recorded"].append(ident)
            if not verdict["pass"]:
                out["failed"].append(ident)
                failures.append({"id": ident, "lesson": card["lesson"], "problems": problems})
                if "fix" in verdict:
                    try:
                        cards[cards.index(card)] = by_id[ident] = _fixed(card, verdict["fix"],
                                                                         _need(folder, "course"))
                        out["fixed"].append(ident)
                    except deck.DeckError as exc:
                        out["notFixed"][ident] = str(exc)
    if failures:
        path = folder / REVIEW_LOG
        earlier = deck._read(path)["failed"] if path.is_file() else []
        deck.write_json(path, {"failed": earlier + failures})
    if out["recorded"]:
        deck.save_cards(folder, slug, cards)
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Build the quotes of the cards and record their checks.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "verdicts"):
        p = sub.add_parser(name)
        p.add_argument("course")
        deck.add_registry_args(p)
        if name == "run":
            p.add_argument("--lesson", type=int, required=True)
            p.add_argument("--translate", action="store_true",
                           help="ask for a labelled Hebrew translation under each English quote")
        else:
            p.add_argument("file", help="the checker's verdicts as JSON, - for standard input")
    args = ap.parse_args(argv)
    try:
        folder = deck.find_course_dir(args.course, args.term, args.data_dir)
        if args.cmd == "run":
            out = run(folder, args.course, args.lesson, args.translate)
            bad = out["failed"]
        else:
            text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
            out = verdicts(folder, args.course, json.loads(text))
            bad = out["refused"]
    except (deck.DeckError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
