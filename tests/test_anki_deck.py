"""Shared core of the anki phase: formats, ids, hashes, merge, files and registry lookup."""
import copy
import json
import random
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts" / "anki"
FIX = ROOT / "tests" / "fixtures" / "anki"
sys.path.insert(0, str(SCRIPTS))

import deck  # noqa: E402

KINDS = {"course": "course.json", "pack": "pack.json", "plan": "plan.json", "cards": "cards.json",
         "loadLog": "load-log.json"}
SCHEMA_FILES = {"course": "anki-course", "pack": "anki-pack", "plan": "anki-plan", "cards": "anki-cards",
                "loadLog": "anki-cards"}
SLUG = "river-ethics"


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def cards():
    return load(FIX / "cards.json")["cards"]


def card(kind):
    domain = deck.load_domain("philosophy")
    return copy.deepcopy(next(c for c in cards() if deck.kind_for(c, domain) == kind))


def passed(c):
    deck.record(c, "codeCheck", True)
    deck.record(c, "verdict", True)
    return c


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_schema_agrees_with_fixtures(kind):
    schema = load(ROOT / "src" / "schemas" / f"{SCHEMA_FILES[kind]}.schema.json")
    Draft202012Validator.check_schema(schema)
    if kind == "loadLog":
        schema = {"$defs": schema["$defs"], "$ref": "#/$defs/loadLog"}
    for path, ok in ((FIX / KINDS[kind], True), (FIX / "broken" / KINDS[kind], False)):
        doc = load(path)
        assert Draft202012Validator(schema).is_valid(doc) is ok, path
        assert (deck.validate(doc, kind) == []) is ok, (path, deck.validate(doc, kind))


def test_validator_refuses_a_keyword_it_does_not_know():
    with pytest.raises(deck.DeckError, match="oneOf"):
        deck._errors(1, {"oneOf": []}, {}, "$")


def test_loadable_needs_both_results_on_the_current_content():
    c = card("claim")
    c.pop("codeCheck", None), c.pop("verdict", None)
    assert not deck.loadable(c)
    deck.record(c, "codeCheck", True)
    assert not deck.loadable(c)
    deck.record(c, "verdict", False, ["unsupported"])
    assert not deck.loadable(c)
    deck.record(c, "verdict", True)
    assert deck.loadable(c)
    for change in (lambda x: x.update(question=x["question"] + "?"), lambda x: x["sources"][0].update(text="other"),
                   lambda x: x["sources"][0].update(para="p99"), lambda x: x.update(extra="new")):
        changed = copy.deepcopy(c)
        change(changed)
        assert not deck.loadable(changed)


def test_fixture_cards_are_loadable_and_well_formed():
    domain = deck.load_domain("philosophy")
    seen = {deck.layout_for(c, domain) for c in cards()}
    assert seen == {"entry", "statement", "sides", "argument", "map", "spoken"}
    for c in cards():
        assert deck.card_problems(c, domain) == [], c["id"]
        assert deck.loadable(c), c["id"]
        assert deck.is_card_id(c["id"], SLUG)


@pytest.mark.parametrize("kind,change", [
    ("argument", lambda c: c.update(chain=["a", "b"])),
    ("argument", lambda c: c.update(chain=["GAP", "GAP"])),
    ("term", lambda c: c.pop("term")),
    ("distinction", lambda c: c.pop("axis")),
    ("distinction", lambda c: c["sides"].pop()),
    ("overview", lambda c: c["rows"].append("extra")),
    ("claim", lambda c: c.update(type="riddle")),
])
def test_card_problems_names_missing_layout_data(kind, change):
    c = card(kind)
    change(c)
    assert deck.card_problems(c, deck.load_domain("philosophy"))


def test_language_set_adds_rule_and_correction():
    domain = deck.load_domain("language")
    assert {"rule", "correction", "term", "claim", "distinction", "reason", "overview"} == set(deck.types(domain))
    philosophy = deck.types(deck.load_domain("philosophy"))
    for key in set(deck.types(domain)) & set(philosophy):  # a course may use both, so a shared type looks the same
        assert {k: deck.types(domain)[key][k] for k in ("label", "layout")} \
            == {k: philosophy[key][k] for k in ("label", "layout")}
    c = card("claim")
    assert deck.card_problems(dict(c, type="rule"), domain) == []
    assert deck.card_problems(dict(c, type="correction", wrong="בכדי"), domain) == []
    assert "needs wrong" in deck.card_problems(dict(c, type="correction"), domain)[0]
    assert "only a correction" in deck.card_problems(dict(c, type="rule", wrong="בכדי"), domain)[0]
    assert deck.validate(dict(c, type="correction", wrong=""), "cards", "card")


def test_domain_set_and_overrides():
    domain = deck.load_domain("philosophy")
    assert {"term", "claim", "distinction", "reason", "argument", "premise", "objection"} <= set(deck.types(domain))
    course = load(FIX / "course.json")
    assert "reason" in deck.lesson_types(course, 1)
    course["lessons"][0]["typeOverrides"] = {"exclude": ["reason"]}
    assert "reason" not in deck.lesson_types(course, 1)


def test_quote_language():
    course = load(FIX / "course.json")
    assert deck.quote_language(course, 1) == "source"
    assert deck.quote_language(course, 1, translate=True) == "with-translation"
    course["lessons"][0]["quoteLanguage"] = "with-translation"
    assert deck.quote_language(course, 1) == "with-translation"


def test_minted_ids_are_new_and_carry_the_slug():
    taken = set()
    for _ in range(500):
        new = deck.mint_id(SLUG, taken)
        assert new not in taken and deck.is_card_id(new, SLUG)
        taken.add(new)
    assert not deck.is_card_id(deck.mint_id("river-ethics-2"), SLUG)
    with pytest.raises(deck.DeckError):
        deck.mint_id("../x")


ALPHABET = "abc אבג \u05b0\u05bc\u05c1 ׳״'\"e\u0301é\u212b{}[]\\\n"


def test_hash_ignores_key_order_and_normal_form():
    rng = random.Random(7)
    for _ in range(200):
        word = lambda: "".join(rng.choice(ALPHABET) for _ in range(rng.randint(1, 20)))
        c = {word(): word(), "question": word(), "sources": [{"para": word(), "sentences": [1, 2], "text": word()}]}
        items = list(c.items())
        rng.shuffle(items)
        nfd = json.loads(unicodedata.normalize("NFD", json.dumps(dict(items), ensure_ascii=False)), strict=False)
        assert deck.content_hash(dict(items)) == deck.content_hash(c)
        assert deck.content_hash(nfd) == deck.content_hash(c)
        assert deck.content_hash(dict(c, question=c["question"] + "x")) != deck.content_hash(c)
        assert deck.content_hash(dict(c, id="x", idea="y", verdict={})) == deck.content_hash(c)


@pytest.mark.parametrize("name", ["python3.9", "python3.13"])
def test_hash_is_the_same_on_other_pythons(name):
    python = shutil.which(name)
    code = ("import sys,json; sys.path.insert(0,sys.argv[1]); import deck; "
            "print([deck.content_hash(c) for c in json.load(open(sys.argv[2],encoding='utf-8'))['cards']])")
    if not python or subprocess.run([python, "-c", "pass"], capture_output=True).returncode:
        pytest.skip(f"no {name}")
    out = subprocess.run([python, "-c", code, str(SCRIPTS), str(FIX / "cards.json")],
                         capture_output=True, text=True, check=True).stdout
    assert out.strip() == str([deck.content_hash(c) for c in cards()])


def writer_copy(c):
    """A card as the writer returns it: no results, no quote text."""
    out = {k: v for k, v in copy.deepcopy(c).items() if k not in ("codeCheck", "verdict", "idea")}
    for source in out["sources"]:
        for key in deck.CODE_SOURCE_KEYS:
            source.pop(key, None)
    return out


def test_merge_keeps_returned_ids_adds_new_and_reports_left_out():
    old = cards()
    kept, reworded, left = old[0], old[1], old[2]
    again = writer_copy(kept)
    edited = writer_copy(reworded)
    edited["question"] += " עכשיו"
    fresh = writer_copy(old[3])
    del fresh["id"]
    fresh["question"] = "שאלה חדשה"
    fresh["verdict"] = {"pass": True, "hash": "forged"}
    merged, report = deck.merge(old, [again, edited, fresh], SLUG)
    by_id = {c["id"]: c for c in merged}
    assert by_id[kept["id"]] == kept and report["unchanged"] == [kept["id"]]
    assert report["changed"] == [reworded["id"]] and by_id[reworded["id"]]["question"] == edited["question"]
    assert not deck.loadable(by_id[reworded["id"]])
    assert "text" not in by_id[reworded["id"]]["sources"][0]  # check.py run writes the quote again
    [added] = report["added"]
    assert deck.is_card_id(added, SLUG) and "verdict" not in by_id[added]
    assert left["id"] in report["leftOut"] and by_id[left["id"]] == left
    assert len(merged) == len(old) + 1
    assert old == cards()  # inputs are not changed


def test_merge_scope_and_refusals():
    old = cards()
    other = dict(writer_copy(old[0]), lesson=2)
    del other["id"]
    _, report = deck.merge(old, [other], SLUG)
    assert report["leftOut"] == []
    _, report = deck.merge(old, [], SLUG, lesson=1, layer="lecture")
    assert report["leftOut"] == [c["id"] for c in old if c["layer"] == "lecture"]
    with pytest.raises(deck.DeckError, match="unknown id"):
        deck.merge(old, [dict(writer_copy(old[0]), id=f"{SLUG}-000000000000")], SLUG)
    with pytest.raises(deck.DeckError, match="twice"):
        deck.merge(old, [writer_copy(old[0]), writer_copy(old[0])], SLUG)


def test_merge_property():
    rng = random.Random(11)
    old = cards()
    for _ in range(100):
        returned = [writer_copy(c) for c in rng.sample(old, rng.randint(0, len(old)))]
        new = []
        for _ in range(rng.randint(0, 4)):
            item = writer_copy(rng.choice(old))
            del item["id"]
            new.append(item)
        merged, report = deck.merge(old, returned + new, SLUG, lesson=1)
        ids = [c["id"] for c in merged]
        assert len(ids) == len(set(ids)) == len(old) + len(new)
        assert ids[:len(old)] == [c["id"] for c in old]
        assert set(report["unchanged"]) == {c["id"] for c in returned}
        assert set(report["leftOut"]) == {c["id"] for c in old} - {c["id"] for c in returned}


def test_pack_index():
    pack = load(FIX / "pack.json")
    index = deck.pack_index(pack)
    assert any(p["page"] is None for p in index.values())
    assert any(p.get("role") == "summary" for p in index.values())
    pack["works"][0]["paragraphs"].append(copy.deepcopy(pack["works"][0]["paragraphs"][0]))
    with pytest.raises(deck.DeckError, match="twice"):
        deck.pack_index(pack)


@pytest.fixture
def registry(tmp_path, monkeypatch):
    for name in ("ACADEMIC_COURSES_DIR", "ACADEMIC_HOME", "ACADEMIC_TERM", "CLAUDE_PLUGIN_DATA"):
        monkeypatch.delenv(name, raising=False)
    home, data = tmp_path / "home", tmp_path / "data"
    term = home / ".academic-helper" / "terms" / "t1"
    term.mkdir(parents=True)
    data.mkdir()
    (data / "home.json").write_text(json.dumps({"path": str(home)}), encoding="utf-8")
    (term / "term.json").write_text('{"term": "t1"}', encoding="utf-8")
    (term / f"{SLUG}.json").write_text(json.dumps({"slug": SLUG}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", "")  # restored after the test
    return term, str(data)


def test_lookup_from_data_dir_and_term(registry):
    term, data = registry
    assert deck.find_course_dir(SLUG, term="t1", data_dir=data) == term / "anki" / SLUG
    assert deck.find_course_dir(SLUG, data_dir=data) == term / "anki" / SLUG
    with pytest.raises(deck.DeckError, match="not in"):
        deck.find_course_dir("no-such-course", data_dir=data)
    with pytest.raises(deck.DeckError):
        deck.find_course_dir(SLUG, term="t9", data_dir=data)


def test_files_round_trip_and_invalid_is_never_written(tmp_path):
    folder = tmp_path / "anki" / SLUG
    assert deck.load_cards(folder) == []
    assert deck.load(folder, "course") is None
    deck.save_cards(folder, SLUG, cards())
    assert deck.load_cards(folder) == cards()
    for kind, name in KINDS.items():
        deck.save(folder, kind, load(FIX / name), lesson=1)
        assert deck.load(folder, kind, lesson=1) == load(FIX / name)
    before = deck.path_for(folder, "cards").read_bytes()
    with pytest.raises(deck.DeckError):
        deck.save(folder, "cards", load(FIX / "broken" / "cards.json"))
    assert deck.path_for(folder, "cards").read_bytes() == before
    assert not list(folder.glob("*.tmp")) and not list(folder.glob(".*.tmp"))
    assert deck.path_for(folder, "pack", 3).name == "pack-3.json"
    with pytest.raises(deck.DeckError):
        deck.path_for(folder, "pack")


def test_thresholds_have_no_card_limit():
    block = deck.thresholds()
    assert block["writerBatchParagraphs"] > 0
    assert not any(re.search("max.?cards", k, re.I) for k in block)


def test_fixtures_hold_the_traps():
    pages = load(FIX / "pages.json")
    marks = [re.findall(r"^\[עמ' (\d+)\]$", text, re.M) for text in pages.values()]
    assert any(len(m) == 2 and int(m[0]) > int(m[1]) for m in marks)
    assert any(m == [] for m in marks)
    transcript = (FIX / "transcript.txt").read_text(encoding="utf-8")
    [fix] = load(FIX / "course.json")["lessons"][0]["nameCorrections"]
    assert fix["wrong"] in transcript and fix["right"] not in transcript


def test_merge_does_not_swap_quotes_between_lessons():
    """Paragraph ids repeat across packs, so a course overview must match a source by its lesson too."""
    code = {"text": "א.", "key": ["א."], "cite": "ספר א", "lang": "he"}
    old = {"id": "river-ethics-0000000000aa", "lesson": 0, "layer": "overview",
           "sources": [{"lesson": 1, "para": "p1", "sentences": [1], **code}]}
    new = {"id": old["id"], "lesson": 0, "layer": "overview", "sources": [{"lesson": 2, "para": "p1", "sentences": [1]}]}
    merged, _ = deck.merge([old], [new], "river-ethics")
    assert merged[0]["sources"] == new["sources"]
