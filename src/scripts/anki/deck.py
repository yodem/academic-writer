"""Shared core of the anki phase: file formats, card rules and the course folder. Every other anki script imports it.

Files live in <term registry>/anki/<course>/: course.json, cards.json, load-log.json, pack-<n>.json, plan-<n>.json.
Kinds: "course", "cards", "loadLog", "pack", "plan". Schemas: src/schemas/anki-*.schema.json. Problems raise DeckError.

Public functions:
  schema and settings
    validate(doc, kind, definition=None) -> list[str]            problems, [] when valid; definition is a $defs name
    check_valid(doc, kind, definition=None) -> None               raises DeckError
    thresholds() -> dict                                          the "anki" block of thresholds.json
    load_domain(name) -> dict                                     domains/<name>.json
    types(domain) -> dict[key, {key, label, layout, use}]
    lesson_of(course_map, number) -> dict
    lesson_types(course_map, number) -> dict                      domain types less the excluded ones
    quote_language(course_map, number, translate=False) -> "source" | "with-translation"
  cards
    layout_for(card, domain) -> str                               entry, statement, repair, sides, argument, map, spoken
    kind_for(card, domain) -> str                                 the colour class: the type, or "lecture"
    card_problems(card, domain) -> list[str]                      unknown type or missing layout data
    content_hash(card) -> str
    record(card, name, passed, problems=None) -> dict             name is "codeCheck" or "verdict"
    loadable(card) -> bool
    mint_id(slug, taken=()) -> str
    is_card_id(card_id, slug) -> bool
    merge(old, new, slug, lesson=None, layer=None) -> (cards, {"added", "changed", "unchanged", "leftOut"})
    pack_index(pack) -> dict[id, paragraph or lecture topic]
  files
    add_registry_args(parser) -> None                             --data-dir and --term
    find_course_dir(slug, term=None, data_dir=None) -> Path
    path_for(folder, kind, lesson=None) -> Path                   pack and plan need a lesson
    load(folder, kind, lesson=None) -> dict | None                validated; None when the file is absent
    save(folder, kind, doc, lesson=None) -> Path                  validated, atomic
    load_cards(folder) -> list
    save_cards(folder, slug, cards) -> Path
    write_json(path, doc) -> None                                 atomic, no validation
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
SRC = HERE.parent.parent

SCHEMAS = {"course": "anki-course", "cards": "anki-cards", "loadLog": "anki-cards", "pack": "anki-pack",
           "plan": "anki-plan", "rules": "anki-rules"}
FILES = {"course": "course.json", "cards": "cards.json", "loadLog": "load-log.json", "pack": "pack-{}.json",
         "plan": "plan-{}.json"}
RESULTS = ("codeCheck", "verdict")
UNHASHED = ("id", "idea") + RESULTS  # everything else on a card is covered, so a new field is covered by default
CODE_SOURCE_KEYS = ("text", "key", "cite", "lang")  # filled by code from the pack, never by the writer
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]*")
GAP = "GAP"


class DeckError(Exception):
    pass


# --- schema, settings, domain -------------------------------------------------------------------

_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "null": type(None)}
_KNOWN = {"$schema", "$defs", "$ref", "title", "description", "type", "properties", "required",
          "additionalProperties", "items", "enum", "const", "pattern", "minLength", "minItems", "maxItems",
          "minimum", "allOf"}


def _is(value: Any, name: str) -> bool:
    return isinstance(value, _TYPES[name]) and not (name == "integer" and isinstance(value, bool))


def _errors(value: Any, schema: Any, root: dict, at: str) -> List[str]:
    """The JSON Schema subset these schemas use. jsonschema is only a development requirement here."""
    unknown = set(schema) - _KNOWN
    if unknown:
        raise DeckError(f"unsupported schema keyword: {', '.join(sorted(unknown))}")
    out: List[str] = []
    if "$ref" in schema:
        out += _errors(value, root["$defs"][schema["$ref"].rsplit("/", 1)[1]], root, at)
    for part in schema.get("allOf", []):
        out += _errors(value, part, root, at)
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is(value, name) for name in names):
            return out + [f"{at}: expected {' or '.join(names)}"]
    if "const" in schema and value != schema["const"]:
        out.append(f"{at}: expected {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        out.append(f"{at}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            out.append(f"{at}: too short")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            out.append(f"{at}: does not match {schema['pattern']}")
    if _is(value, "integer") and "minimum" in schema and value < schema["minimum"]:
        out.append(f"{at}: below {schema['minimum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            out.append(f"{at}: too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append(f"{at}: too many items")
        for i, item in enumerate(value if "items" in schema else []):
            out += _errors(item, schema["items"], root, f"{at}[{i}]")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        out += [f"{at}: missing {key}" for key in schema.get("required", []) if key not in value]
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                out += _errors(item, props[key], root, f"{at}.{key}")
            elif extra is False:
                out.append(f"{at}: unexpected {key}")
            elif isinstance(extra, dict):
                out += _errors(item, extra, root, f"{at}.{key}")
    return out


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DeckError(f"cannot read {path}: {exc}")


def validate(doc: Any, kind: str, definition: Optional[str] = None) -> List[str]:
    root = _read(SRC / "schemas" / f"{SCHEMAS[kind]}.schema.json")
    if kind == "loadLog":
        definition = definition or "loadLog"
    return _errors(doc, root["$defs"][definition] if definition else root, root, "$")


def check_valid(doc: Any, kind: str, definition: Optional[str] = None) -> None:
    problems = validate(doc, kind, definition)
    if problems:
        raise DeckError(f"invalid {definition or kind}: " + "; ".join(problems[:10]))


def thresholds() -> Dict[str, Any]:
    return _read(SRC / "thresholds.json")["anki"]


def load_domain(name: str) -> Dict[str, Any]:
    if not SLUG_RE.fullmatch(name):
        raise DeckError(f"bad domain name: {name!r}")
    return _read(HERE / "domains" / f"{name}.json")


def types(domain: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    return {t["key"]: t for t in domain["types"]}


def lesson_of(course_map: Dict[str, Any], number: int) -> Dict[str, Any]:
    for lesson in course_map["lessons"]:
        if lesson["number"] == number:
            return lesson
    raise DeckError(f"lesson {number} is not in the course map")


def lesson_types(course_map: Dict[str, Any], number: int) -> Dict[str, Dict[str, str]]:
    lesson = lesson_of(course_map, number)
    found = types(load_domain(lesson.get("domain") or course_map["domain"]))
    excluded = set()
    for level in (course_map, lesson):
        excluded.update(level.get("typeOverrides", {}).get("exclude", []))
    return {key: value for key, value in found.items() if key not in excluded}


def quote_language(course_map: Dict[str, Any], number: int, translate: bool = False) -> str:
    if translate:
        return "with-translation"
    return lesson_of(course_map, number).get("quoteLanguage") or course_map.get("quoteLanguage") or "source"


def ideas_at(entry: Dict[str, Any], depth: str) -> List[Dict[str, Any]]:
    """A plan entry's ideas at a depth: "full" is all, "main" leaves out those the planner marked main false."""
    return [idea for idea in entry["ideas"] if depth != "main" or idea.get("main", True)]


# --- cards ----------------------------------------------------------------------------------------

def layout_for(card: Dict[str, Any], domain: Dict[str, Any]) -> str:
    if card.get("layer") == "lecture":
        return domain["lecture"]["layout"]
    found = types(domain).get(card.get("type"))
    if not found:
        raise DeckError(f"unknown card type: {card.get('type')!r}")
    return found["layout"]


def kind_for(card: Dict[str, Any], domain: Dict[str, Any]) -> str:
    return domain["lecture"]["kind"] if card.get("layer") == "lecture" else card["type"]


def card_problems(card: Dict[str, Any], domain: Dict[str, Any]) -> List[str]:
    """What the schema cannot say: the type is in the domain set and the layout has its data."""
    if card.get("type") not in types(domain):
        return [f"type {card.get('type')!r} is not in the {domain['name']} set"]
    layout = layout_for(card, domain)
    out: List[str] = []
    if layout == "entry" and not card.get("term"):
        out.append("a term card needs term")
    if layout == "repair" and not card.get("wrong"):
        out.append("a correction card needs wrong, the wrong form as the text gives it")
    elif layout != "repair" and "wrong" in card:
        out.append("only a correction card takes wrong")
    if layout == "argument":
        chain = card.get("chain") or []
        if len(chain) < 2 or chain.count(GAP) != 1:
            out.append(f"chain needs two steps or more and exactly one {GAP}")
        if "roles" in card and len(card["roles"]) != len(chain):
            out.append("roles needs one entry per step")
    if layout in ("sides", "map"):
        sides = card.get("sides") or []
        if layout == "sides":
            if len(sides) != 2 or any(len(s.get("values", [])) != 1 for s in sides):
                out.append("a distinction needs two sides with one value each")
            if not card.get("axis"):
                out.append("a distinction needs axis")
        else:
            rows = card.get("rows") or []
            if len(sides) < 2 or not rows or any(len(s.get("values", [])) != len(rows) for s in sides):
                out.append("an overview needs two sides or more, each with one value per row")
    return out


def _nfc(value: Any) -> Any:
    if isinstance(value, str):
        return unicodedata.normalize("NFC", value)
    if isinstance(value, list):
        return [_nfc(item) for item in value]
    if isinstance(value, dict):
        return {_nfc(key): _nfc(item) for key, item in value.items()}
    return value


def content_hash(card: Dict[str, Any]) -> str:
    seen = {key: value for key, value in card.items() if key not in UNHASHED}
    text = json.dumps(_nfc(seen), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def record(card: Dict[str, Any], name: str, passed: bool, problems: Optional[List[str]] = None) -> Dict[str, Any]:
    """Store a result on the card with the hash of the content it judged."""
    if name not in RESULTS:
        raise DeckError(f"unknown result: {name}")
    card[name] = {"pass": passed, "hash": content_hash(card), "problems": list(problems or [])}
    return card


def loadable(card: Dict[str, Any]) -> bool:
    current = content_hash(card)
    return all(isinstance(card.get(name), dict) and card[name].get("pass") is True and card[name].get("hash") == current
               for name in RESULTS)


def mint_id(slug: str, taken: Iterable[str] = ()) -> str:
    if not SLUG_RE.fullmatch(slug):
        raise DeckError(f"bad course slug: {slug!r}")
    taken = set(taken)
    while True:
        new = f"{slug}-{secrets.token_hex(6)}"
        if new not in taken:
            return new


def is_card_id(card_id: str, slug: str) -> bool:
    return re.fullmatch(re.escape(slug) + r"-[0-9a-f]{12}", card_id) is not None


def _keep_code_keys(old: Dict[str, Any], new: Dict[str, Any]) -> None:
    """Carry the quote code copied, for sources that still point at the same sentences."""
    before = {(s.get("lesson"), s["para"], tuple(s["sentences"])): s for s in old.get("sources", [])}
    for source in new.get("sources", []):
        match = before.get((source.get("lesson"), source.get("para"), tuple(source.get("sentences", []))), {})
        for key in CODE_SOURCE_KEYS:
            if key in match:
                source.setdefault(key, match[key])


def merge(old: List[Dict[str, Any]], new: List[Dict[str, Any]], slug: str, lesson: Optional[int] = None,
          layer: Optional[str] = None) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]]]:
    """Put a writer's batch into the card file. A returned id keeps its card and a card without one gets a new id.

    Nothing is removed. leftOut names the old cards of `lesson` (default: the lessons in `new`) and, when given,
    of `layer` that did not come back. Results sent with `new` are dropped: only record() makes them.
    """
    result = [copy.deepcopy(card) for card in old]
    at = {card["id"]: i for i, card in enumerate(result)}
    report: Dict[str, List[str]] = {"added": [], "changed": [], "unchanged": [], "leftOut": []}
    returned: set = set()
    for item in new:
        card = {key: value for key, value in copy.deepcopy(item).items() if key not in RESULTS}
        card_id = card.get("id")
        if not card_id:
            card["id"] = mint_id(slug, at)
            at[card["id"]] = len(result)
            result.append(card)
            report["added"].append(card["id"])
            continue
        if card_id not in at:
            raise DeckError(f"unknown id (only code mints ids): {card_id}")
        if card_id in returned:
            raise DeckError(f"id returned twice: {card_id}")
        returned.add(card_id)
        previous = result[at[card_id]]
        if "idea" in previous:
            card.setdefault("idea", previous["idea"])
        kept = copy.deepcopy(card)
        _keep_code_keys(previous, kept)  # only an untouched card keeps its quotes; check.py writes them again
        if content_hash(kept) == content_hash(previous):
            report["unchanged"].append(card_id)
            continue
        for name in RESULTS:  # kept for the record; their hash no longer matches
            if name in previous:
                card[name] = previous[name]
        result[at[card_id]] = card
        report["changed"].append(card_id)
    lessons = {lesson} if lesson is not None else {card.get("lesson") for card in new}
    report["leftOut"] = [card["id"] for card in old if card["id"] not in returned and card.get("lesson") in lessons
                         and (layer is None or card.get("layer") == layer)]
    return result, report


def pack_index(pack: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Every paragraph and lecture topic by id, the two places a card source can point at."""
    items = [p for work in pack["works"] for p in work["paragraphs"]]
    items += (pack.get("lecture") or {}).get("topics", [])
    found: Dict[str, Dict[str, Any]] = {}
    for item in items:
        if item["id"] in found:
            raise DeckError(f"id used twice in the pack: {item['id']}")
        found[item["id"]] = item
    return found


# --- files ------------------------------------------------------------------------------------------

def add_registry_args(parser: Any) -> None:
    parser.add_argument("--term", help="term directory name (defaults to ACADEMIC_TERM or the sole configured term)")
    parser.add_argument("--data-dir", help="the plugin data folder, where the home pointer lives "
                                           "(defaults to CLAUDE_PLUGIN_DATA)")


def find_course_dir(slug: str, term: Optional[str] = None, data_dir: Optional[str] = None) -> Path:
    if not SLUG_RE.fullmatch(slug):
        raise DeckError(f"bad course slug: {slug!r}")
    if data_dir:  # skills run this through the Bash tool, which gets no CLAUDE_PLUGIN_DATA
        os.environ["CLAUDE_PLUGIN_DATA"] = data_dir
    sys.path.insert(0, str(HERE.parent / "courses"))
    try:
        import courses  # imported late: it needs fcntl, and nothing else here does
        registry = courses.registry_dir(term)
    except ValueError as exc:
        raise DeckError(str(exc))
    finally:
        sys.path.pop(0)
    if not (registry / f"{slug}.json").is_file():
        raise DeckError(f"course {slug} is not in the registry {registry}")
    return registry / "anki" / slug


def path_for(folder: Path, kind: str, lesson: Optional[int] = None) -> Path:
    name = FILES[kind]
    if "{}" in name:
        if lesson is None:
            raise DeckError(f"{kind} needs a lesson number")
        name = name.format(int(lesson))
    return Path(folder) / name


def write_json(path: Path, doc: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def load(folder: Path, kind: str, lesson: Optional[int] = None) -> Optional[Dict[str, Any]]:
    path = path_for(folder, kind, lesson)
    if not path.exists():
        return None
    doc = _read(path)
    check_valid(doc, kind)
    return doc


def save(folder: Path, kind: str, doc: Dict[str, Any], lesson: Optional[int] = None) -> Path:
    path = path_for(folder, kind, lesson)
    check_valid(doc, kind)
    write_json(path, doc)
    return path


def load_cards(folder: Path) -> List[Dict[str, Any]]:
    doc = load(folder, "cards")
    return doc["cards"] if doc else []


def save_cards(folder: Path, slug: str, cards: List[Dict[str, Any]]) -> Path:
    ids = [card.get("id", "") for card in cards]
    if len(set(ids)) != len(ids) or not all(is_card_id(card_id, slug) for card_id in ids):
        raise DeckError(f"every card needs its own id of the course {slug}")
    return save(folder, "cards", {"version": 1, "course": slug, "cards": cards})
