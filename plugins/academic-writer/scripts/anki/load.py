"""Load the checked cards of a course into Anki. A dry run unless --apply.

    load.py <course> [--lesson N] [--restore ID ...]            shows what would happen, writes load-run.json
    load.py <course> [--lesson N] [--restore ID ...] --apply    does it, if nothing changed since the dry run

Only cards deck.loadable() accepts are written. A card the student edited, deleted or moved is left as it is and
listed. Nothing is ever deleted or moved, and the Default deck preset is never changed. load-log.json holds what
was written, so a later run can tell the student's changes from its own. Exit 0 done, 1 stopped, 2 bad input.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
import unicodedata
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import connect
import deck
import notecard

RUN_FILE = "load-run.json"
LEAVES = {"lecture": "1 הרצאה", "text": "2 טקסט המקור", "overview": "3 מבט־על"}
TERMS_DECK = "מונחים"
ARGUMENT_DECK = "המהלך הטיעוני הכולל"
COURSE_OVERVIEW_DECK = "סקירת הקורס"
PRESET = "Academic Writer — {}"
DEFAULT_PRESET_ID = 1
SHOWN_NEW = 3  # how many new cards the dry run prints as text; all of them are counted and loaded
RANDOM_ORDER = 0  # new.order of a deck preset: 0 random, 1 in the order added
GATHER_RANDOM_CARDS = 4  # newGatherPriority
AGAIN = "Do the dry run again (without --apply) and look at what changed."


class Stop(Exception):
    pass


# --- comparing what Anki holds --------------------------------------------------------------------

class _Flat(HTMLParser):
    """A field as tags and text, so that a rewrite of the same HTML compares equal."""

    def __init__(self, markup: str) -> None:
        super().__init__(convert_charrefs=True)
        self.tokens: List[Any] = []
        self.text: List[str] = []
        self.feed(markup)
        self.close()
        self._flush()

    def _flush(self) -> None:
        text = " ".join(unicodedata.normalize("NFC", "".join(self.text)).split())
        if text:
            self.tokens.append(text)
        self.text = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self._flush()
        self.tokens.append(["<", tag, sorted([name, value or ""] for name, value in attrs)])

    def handle_endtag(self, tag: str) -> None:
        self._flush()
        if tag not in ("br", "input", "path"):
            self.tokens.append([">", tag])

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def normal(value: str) -> List[Any]:
    tokens = _Flat(value).tokens
    while tokens and tokens[-1] == ["<", "br", []]:
        tokens.pop()
    return tokens


def _sha(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fields_hash(values: Dict[str, str]) -> str:
    return _sha([normal(values.get(name, "")) for name in notecard.FIELDS])


def type_hash(templates: Dict[str, Dict[str, str]], css: str) -> str:
    def plain(text: str) -> str:
        return unicodedata.normalize("NFC", text).replace("\r\n", "\n").strip()

    return _sha([sorted((name, plain(t["Front"]), plain(t["Back"])) for name, t in templates.items()), plain(css)])


def _values(note: Dict[str, Any]) -> Dict[str, str]:
    return {name: field["value"] for name, field in note["fields"].items()}


def _wanted_type() -> Tuple[Dict[str, Dict[str, str]], str]:
    front, back = notecard.templates()
    return {notecard.TEMPLATE_NAME: {"Front": front, "Back": back}}, notecard.style()


# --- reading Anki ---------------------------------------------------------------------------------

def _read_notes(client: connect.Client, ids: Sequence[int]) -> Dict[int, Dict[str, Any]]:
    """The notes that exist, each with the names of the decks its cards are in."""
    if not ids:
        return {}
    notes = {n["noteId"]: n for n in client.call("notesInfo", notes=list(ids)) if n}
    cards = [c for n in notes.values() for c in n["cards"]]
    where = {c: name for name, found in client.call("getDecks", cards=cards).items() for c in found} if cards else {}
    for note in notes.values():
        note["decks"] = sorted({where[c] for c in note["cards"]})
    return notes


def _note_type(client: connect.Client, folder: Path, log: Dict[str, Any]) -> Tuple[str, Any]:
    """create, same, update or take-over, and what was read. Stops on other fields or the student's own changes."""
    if notecard.NOTE_TYPE not in client.call("modelNames"):
        return "create", None
    found = client.call("modelFieldNames", modelName=notecard.NOTE_TYPE)
    if found != list(notecard.FIELDS):
        raise Stop(f"The card type \"{notecard.NOTE_TYPE}\" in Anki has other fields than this tool writes "
                   f"({', '.join(found)}). Nothing was changed. Rename that card type in Anki and try again.")
    current = type_hash(client.call("modelTemplates", modelName=notecard.NOTE_TYPE),
                        client.call("modelStyling", modelName=notecard.NOTE_TYPE)["css"])
    if current == type_hash(*_wanted_type()):
        return "same", current
    # the card type is shared by all courses, so another course's record counts too
    logs = [log]
    for path in folder.parent.glob("*/load-log.json"):
        if path.parent != folder:
            logs.append(deck.load(path.parent, "loadLog"))
    records = {entry.get("noteType", {}).get("templatesHash") for entry in logs} - {None}
    if current in records:
        return "update", current
    if records:
        raise Stop(f"It looks like you changed the design of the card type \"{notecard.NOTE_TYPE}\" in Anki. Nothing "
                   "was changed. To go on, put the design back, or rename your card type so a new one is made.")
    return "take-over", current


# --- decks ----------------------------------------------------------------------------------------

def _part(title: str) -> str:
    """A title as one level of a deck name."""
    text = unicodedata.normalize("NFC", title).replace('"', "״")
    text = "".join(" " if unicodedata.category(c) == "Cc" else c for c in text)
    return re.sub(r":{2,}", ":", " ".join(text.split())).strip(": ") or "—"


def deck_for(card: Dict[str, Any], course_map: Dict[str, Any]) -> str:
    number = card["lesson"]
    lesson = deck.lesson_of(course_map, number) if number else {}
    thinker = card.get("thinker") or lesson.get("thinker")
    if card["layer"] == "terms":
        parts = [TERMS_DECK] + ([thinker] if thinker else [])
    elif not number:
        parts = [f"{thinker} — {ARGUMENT_DECK}" if thinker else COURSE_OVERVIEW_DECK]
    else:
        about = " — ".join(x for x in (lesson.get("thinker"), lesson.get("topic")) if x) or lesson["title"]
        parts = [f"{number:02d} {about}", LEAVES[card["layer"]]]
    return "::".join(_part(p) for p in [course_map["title"]] + parts)


def _tree(names: Sequence[str]) -> List[str]:
    """The decks and all their parents, parents first."""
    found = set()
    for name in names:
        parts = name.split("::")
        found.update("::".join(parts[:i + 1]) for i in range(len(parts)))
    return sorted(found)


# --- what would happen ----------------------------------------------------------------------------

def survey(client: connect.Client, folder: Path, slug: str, lesson: Optional[int],
           restore: Sequence[str]) -> Dict[str, Any]:
    course_map = deck.load(folder, "course")
    if course_map is None:
        raise deck.DeckError(f"no course.json in {folder}")
    cards = deck.load_cards(folder)
    if len({c["id"] for c in cards}) != len(cards):
        raise deck.DeckError("two cards in cards.json have the same id")
    log = deck.load(folder, "loadLog") or {"version": 1, "course": slug, "cards": {}}
    profile = client.call("getActiveProfile")
    if log.get("profile") and log["profile"] != profile:
        raise Stop(f"This course was loaded into the Anki profile \"{log['profile']}\", and the open profile is "
                   f"\"{profile}\". Switch profiles in Anki. Nothing was changed.")
    type_state, type_seen = _note_type(client, folder, log)

    tagged = client.call("findNotes", query=f'"tag:aw::{slug}"')
    logged = [entry["noteId"] for entry in log["cards"].values()]
    notes = _read_notes(client, sorted(set(tagged) | set(logged)))
    by_card: Dict[str, Dict[str, Any]] = {}
    for note in notes.values():
        card_id = "".join(t for t in normal(note["fields"].get("ID", {}).get("value", "")) if isinstance(t, str))
        if deck.is_card_id(card_id, slug):
            by_card.setdefault(card_id, note)
    for card_id, entry in log["cards"].items():
        if entry["noteId"] in notes:
            by_card[card_id] = notes[entry["noteId"]]
    missing = [card_id for card_id in log["cards"] if card_id not in by_card and card_id not in restore]
    if 2 * len(missing) > len(log["cards"]):
        raise Stop(f"{len(missing)} of {len(log['cards'])} cards this tool loaded are not in Anki. That is most of "
                   "them, so this is probably not the collection they went to, or it was not synced yet. Sync Anki "
                   "and try again. To add them again on purpose, pass --restore with their ids. Nothing was changed.")

    found: Dict[str, List[Any]] = {name: [] for name in
                                   ("new", "changed", "unchanged", "edited", "moved", "deleted", "refused")}
    for card in cards:
        if lesson is not None and card["lesson"] != lesson:
            continue
        card_id = card["id"]
        if not deck.is_card_id(card_id, slug):
            found["refused"].append((card_id, "its id is not of this course"))
            continue
        if not deck.loadable(card):
            found["refused"].append((card_id, _why_not(card)))
            continue
        try:
            number = card["lesson"]
            named = deck.lesson_of(course_map, number).get("domain") if number else None
            values = notecard.fields(card, deck.load_domain(named or course_map["domain"]))
            target = deck_for(card, course_map)
        except (deck.DeckError, KeyError) as exc:
            found["refused"].append((card_id, str(exc)))
            continue
        item = {"id": card_id, "values": values, "deck": target, "hash": deck.content_hash(card),
                "question": card["question"], "text": _plain_card(card)}
        entry = log["cards"].get(card_id)
        note = by_card.get(card_id)
        if note is None:
            found["deleted" if entry and card_id not in restore else "new"].append(item)
            continue
        current = _values(note)
        ours = note["modelName"] == notecard.NOTE_TYPE
        same = ours and fields_hash(current) == fields_hash(values)
        item.update(noteId=note["noteId"], seen=fields_hash(current), decks=note["decks"])
        if not same and not (ours and entry and fields_hash(current) == entry["fieldsHash"]):
            found["edited"].append(item)
        elif entry and note["decks"] != [entry["deck"]]:
            found["moved"].append(item)
        else:
            found["unchanged" if same else "changed"].append(item)

    root = _part(course_map["title"])
    course_decks = sorted(d for d in client.call("deckNames") if d == root or d.startswith(root + "::"))
    seen_notes = sorted([n["noteId"], n["modelName"], fields_hash(_values(n)), n["decks"]] for n in notes.values())
    shown = {name: [i[0] if name == "refused" else [i["id"], i["deck"], i["hash"]] for i in items]
             for name, items in found.items()}
    files = [deck.path_for(folder, kind).read_bytes().decode("utf-8") for kind in ("cards", "course")
             if deck.path_for(folder, kind).exists()]
    return {"profile": profile, "log": log, "found": found, "type": type_state, "root": root,
            "title": course_map["title"],
            "hashes": {"profile": profile, "cardsHash": _sha(files),
                       "ankiHash": _sha([type_state, type_seen, seen_notes, course_decks]),
                       "shownHash": _sha([shown, type_state, lesson, sorted(restore)])}}


def _why_not(card: Dict[str, Any]) -> str:
    results = [card.get(name) for name in deck.RESULTS]
    if not all(results):
        return "it was never checked"
    current = deck.content_hash(card)
    if any(r["hash"] != current for r in results):
        return "it changed after its check"
    problems = [p for r in results if not r["pass"] for p in r.get("problems", [])]
    return "it failed its check" + (": " + "; ".join(problems) if problems else "")


def _plain_card(card: Dict[str, Any]) -> str:
    """The whole card as the student will read it, for the dry run."""
    steps = [f"  {'?' if step == deck.GAP else step}" for step in card.get("chain", [])]
    if card.get("wrong"):
        steps.append(f"  לא תקין: {card['wrong']}")
    quotes = [line for s in card["sources"] for line in ("ציטוט: " + " … ".join(s["key"]), f"  {s['cite']}")]
    return "\n".join([card["question"]] + steps + [f"תשובה: {card['short']}", f"הרחבה: {card['elaboration']}",
                                                   f"הקשר בטקסט: {card['context']}"] + quotes)


def _report(state: Dict[str, Any]) -> None:
    found = state["found"]
    count = {name: len(items) for name, items in found.items()}
    print(f"Anki profile: {state['profile']}")
    print("Cards: {new} new, {changed} changed, {unchanged} unchanged, {edited} kept because you edited them, "
          "{moved} moved by you and left alone, {deleted} deleted by you, {refused} refused".format(**count))
    targets = sorted({i["deck"] for name in ("new", "changed") for i in found[name]})
    if targets:
        print("Decks:\n" + "\n".join(f"  {name}" for name in targets))
    for name, title in (("edited", "Kept because you edited them"), ("moved", "Moved by you, left as they are"),
                        ("deleted", "Deleted by you, not added again (--restore <id> brings one back)")):
        if found[name]:
            print(f"{title}:\n" + "\n".join(f"  {i['id']}  {i['question']}" for i in found[name]))
    if found["refused"]:
        print("Refused:\n" + "\n".join(f"  {card_id}: {why}" for card_id, why in found["refused"]))


# --- writing --------------------------------------------------------------------------------------

def _backup(client: connect.Client, folder: Path, decks: Sequence[str]) -> None:
    changing = {name.split("::")[0].casefold() for name in decks}  # Anki ignores case in deck names
    tops = sorted(name for name in client.call("deckNames") if name.casefold() in changing)
    if not tops:
        return
    out = folder.resolve() / "backups" / datetime.datetime.now().strftime("%Y-%m-%d-%H%M%S-%f")
    out.mkdir(parents=True)
    for i, name in enumerate(tops):
        path = out / f"{i:02d}.apkg"
        try:
            done = client.call("exportPackage", "ankiExportTimeoutMs", deck=name, path=str(path), includeSched=True)
        except connect.AnkiError as exc:
            done = False
            print(exc, file=sys.stderr)
        if done is not True or not path.is_file() or not path.stat().st_size:
            raise Stop(f"The backup of the deck \"{name}\" failed, so nothing was changed.")
    print(f"Backup with your review history: {out}")


def _write_type(client: connect.Client, state: str) -> str:
    templates, css = _wanted_type()
    if state == "create":
        client.call("createModel", modelName=notecard.NOTE_TYPE, inOrderFields=list(notecard.FIELDS), css=css,
                    isCloze=False, cardTemplates=[dict(t, Name=name) for name, t in templates.items()])
    else:
        client.call("updateModelTemplates", model={"name": notecard.NOTE_TYPE, "templates": templates})
        client.call("updateModelStyling", model={"name": notecard.NOTE_TYPE, "css": css})
    written = type_hash(client.call("modelTemplates", modelName=notecard.NOTE_TYPE),
                        client.call("modelStyling", modelName=notecard.NOTE_TYPE)["css"])
    if written != type_hash(templates, css):
        raise Stop(f"Anki did not take the new design of \"{notecard.NOTE_TYPE}\". Close the card type windows in "
                   "Anki and try again.")
    return written


def _preset(client: connect.Client, state: Dict[str, Any], decks: Sequence[str]) -> None:
    """Give the decks of this course their own preset, so new cards come mixed. Only decks still on Default."""
    name = PRESET.format(state["title"])
    root = state["root"]
    # Anki ignores case in deck names
    configs = {d.casefold(): client.call("getDeckConfig", deck=d) for d in client.call("deckNames")
               if (d.casefold() + "::").startswith(root.casefold() + "::")}
    targets = [d for d in decks if configs[d.casefold()]["id"] == DEFAULT_PRESET_ID]
    if not targets:
        return
    own = next((c["id"] for c in configs.values() if c["name"] == name and c["id"] != DEFAULT_PRESET_ID), None)
    created = own is None
    if created:
        source = configs[root.casefold()]["id"]
        own = client.call("cloneDeckConfigId", name=name, cloneFrom=str(source))
        if not own:
            print("Anki could not make a deck preset for the course; the order of new cards was left as it is.")
            return
    if client.call("setDeckConfigId", decks=targets, configId=own) is not True:
        print("Anki could not give the course decks their preset; the order of new cards was left as it is.")
        return
    if not created:
        return
    config = client.call("getDeckConfig", deck=targets[0])
    new = config.get("new")
    if config["id"] != own or not isinstance(new, dict) or new.get("order") not in (0, 1):
        print("The deck preset does not look as expected; the order of new cards was left as it is.")
        return
    new["order"] = RANDOM_ORDER
    if isinstance(config.get("newGatherPriority"), int):
        config["newGatherPriority"] = GATHER_RANDOM_CARDS
    if client.call("saveDeckConfig", config=config) is not True:
        print("Anki did not save the deck preset; the order of new cards was left as it is.")


def _entry(item: Dict[str, Any], note: Dict[str, Any], deck_name: str) -> Dict[str, Any]:
    return {"noteId": note["noteId"], "hash": item["hash"], "fieldsHash": fields_hash(_values(note)),
            "deck": deck_name, "loadedAt": datetime.datetime.now().isoformat(timespec="seconds")}


def apply(client: connect.Client, folder: Path, slug: str, state: Dict[str, Any], take_over: bool) -> int:
    found, log = state["found"], state["log"]
    new, changed, type_state = found["new"], found["changed"], state["type"]
    if type_state == "take-over" and not take_over:
        raise Stop(f"Anki already has a card type \"{notecard.NOTE_TYPE}\" that this tool has no record of. To let "
                   "it replace that design (after a backup), pass --take-over-card-type. Nothing was changed.")
    log["profile"] = state["profile"]
    for item in found["unchanged"]:  # written before, also by a run that stopped before its log
        old = log["cards"].get(item["id"])
        if not old or (old["noteId"], old["hash"], old["fieldsHash"]) != (item["noteId"], item["hash"], item["seen"]):
            log["cards"][item["id"]] = {"noteId": item["noteId"], "hash": item["hash"], "fieldsHash": item["seen"],
                                        "deck": old["deck"] if old else item["decks"][0]}
    if type_state == "same":
        log.setdefault("noteType", {})["templatesHash"] = type_hash(*_wanted_type())
    type_write = type_state != "same" and (type_state != "create" or bool(new))

    if new or changed or type_write:
        decks = [state["root"]] + [d for item in changed for d in item["decks"]]
        if type_write and type_state != "create":
            users = client.call("findCards", query=f'"note:{notecard.NOTE_TYPE}"')
            decks += list(client.call("getDecks", cards=users)) if users else []
        _backup(client, folder, decks)
    if type_write:
        log.setdefault("noteType", {})["templatesHash"] = _write_type(client, type_state)
    deck.save(folder, "loadLog", log)

    batch = deck.thresholds()["ankiBatchNotes"]
    failed: List[str] = []
    added = updated = 0
    if new:
        tree = _tree([item["deck"] for item in new])
        existing = {name.casefold() for name in client.call("deckNames")}
        for name in tree:
            if name.casefold() not in existing:
                client.call("createDeck", deck=name)
        given = log.get("presetDecks", [])
        # a deck the student already had keeps its preset
        fresh = [name for name in tree if name not in given and name.casefold() not in existing]
        if fresh:
            _preset(client, state, fresh)
            log["presetDecks"] = sorted(set(given) | set(fresh))
            deck.save(folder, "loadLog", log)
    for start in range(0, len(new), batch):
        items = new[start:start + batch]
        notes = [{"deckName": i["deck"], "modelName": notecard.NOTE_TYPE, "fields": i["values"],
                  "tags": [f"aw::{slug}"]} for i in items]
        answers = client.call("canAddNotesWithErrorDetail", notes=notes)
        failed += [f"{i['id']}: not added, {a.get('error')}" for i, a in zip(items, answers) if not a["canAdd"]]
        good = [(i, n) for i, n, a in zip(items, notes, answers) if a["canAdd"]]
        if not good:
            continue
        ids = client.call("addNotes", notes=[n for _, n in good])
        written = _read_notes(client, ids)
        for (item, _), note_id in zip(good, ids):
            log["cards"][item["id"]] = _entry(item, written[note_id], written[note_id]["decks"][0])
            added += 1
        deck.save(folder, "loadLog", log)

    for start in range(0, len(changed), batch):
        items = changed[start:start + batch]
        before = _read_notes(client, [i["noteId"] for i in items])
        sent = []
        for item in items:
            note = before.get(item["noteId"])
            if not note or fields_hash(_values(note)) != item["seen"] or note["decks"] != item["decks"]:
                failed.append(f"{item['id']}: not updated, it changed in Anki while loading")
                continue
            client.call("updateNoteFields", note={"id": item["noteId"], "fields": item["values"]})
            sent.append(item)
        after = _read_notes(client, [i["noteId"] for i in sent])
        for item in sent:
            note = after.get(item["noteId"])
            if not note or fields_hash(_values(note)) != fields_hash(item["values"]):
                failed.append(f"{item['id']}: Anki did not take the update. Close the card browser and run again.")
                continue
            old = log["cards"].get(item["id"])
            log["cards"][item["id"]] = _entry(item, note, old["deck"] if old else note["decks"][0])
            updated += 1
        deck.save(folder, "loadLog", log)

    print(f"Done: {added} added, {updated} updated.")
    if failed:
        print("\n".join(failed), file=sys.stderr)
        return 1
    return 0


# --- command --------------------------------------------------------------------------------------

def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Load the checked cards of a course into Anki (a dry run by default).")
    ap.add_argument("course")
    ap.add_argument("--lesson", type=int, help="only the cards of this lesson (0: course-wide overviews)")
    ap.add_argument("--apply", action="store_true", help="write what the last dry run showed")
    ap.add_argument("--restore", nargs="+", default=[], metavar="ID", help="add again cards you deleted in Anki")
    ap.add_argument("--take-over-card-type", action="store_true",
                    help="replace the design of a card type this tool has no record of")
    ap.add_argument("--url", help=argparse.SUPPRESS)
    deck.add_registry_args(ap)
    args = ap.parse_args(argv)
    try:
        folder = deck.find_course_dir(args.course, args.term, args.data_dir)
        client = connect.Client(args.url)
        state = survey(client, folder, args.course, args.lesson, args.restore)
        run_file = folder / RUN_FILE
        if args.apply:
            if not run_file.is_file():
                raise Stop("There is no dry run to apply. Run it without --apply first.")
            shown = json.loads(run_file.read_text(encoding="utf-8"))
            for key, what in (("profile", "The open Anki profile is"), ("cardsHash", "The card file or course map is"),
                              ("ankiHash", "The cards in Anki are"), ("shownHash", "What would happen is")):
                if shown.get(key) != state["hashes"][key]:
                    raise Stop(f"{what} not as the dry run showed. Nothing was changed. {AGAIN}")
            _report(state)
            try:
                return apply(client, folder, args.course, state, args.take_over_card_type)
            except connect.AnkiError as exc:
                raise Stop(f"{exc}\nThe load stopped part way. What was added is kept. {AGAIN}")
        deck.write_json(run_file, dict(state["hashes"], version=1))
        _report(state)
        for item in state["found"]["new"][:SHOWN_NEW]:
            print(f"\n[new] {item['text']}")
        if state["type"] == "take-over":
            print(f"\nAnki already has a card type \"{notecard.NOTE_TYPE}\" that this tool has no record of. Applying "
                  "needs --take-over-card-type, which replaces its design after a backup.")
        print("\nNothing was written to Anki. Before applying: sync Anki and close the card browser.")
        return 0
    except (Stop, connect.AnkiError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except (deck.DeckError, OSError, ValueError) as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
