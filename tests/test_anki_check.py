"""Quote builder and code check: quotes come from the pack, cards fail or warn, verdicts are bound to content."""
import copy
import io
import json
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "anki"
sys.path.insert(0, str(ROOT / "src" / "scripts" / "anki"))

import check  # noqa: E402
import deck  # noqa: E402

SLUG = "river-ethics"
CODE_KEYS = ("text", "key", "cite", "lang")


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def cards():
    return load("cards.json")["cards"]


def written(number):
    """Fixture card `number` as a writer returns it: no results and no quote keys."""
    card = copy.deepcopy(cards()[number - 1])
    for name in ("codeCheck", "verdict"):
        card.pop(name, None)
    for source in card["sources"]:
        for key in CODE_KEYS:
            source.pop(key, None)
    return card


def run(card, pack=None, translate=False, lecturers=()):
    return check.check_card(card, load("course.json"), {1: pack or load("pack.json")}, translate, lecturers)


def paragraph(pack, ident):
    return deck.pack_index(pack)[ident]


@pytest.mark.parametrize("number", range(1, 10))
def test_fixture_cards_pass_and_get_their_quotes(number):
    card = written(number)
    problems, _ = run(card)
    assert problems == []
    assert card["sources"] == cards()[number - 1]["sources"]


def test_quote_is_whole_paragraph():
    rng = random.Random(4)
    words = ["תַּלְמוֹר", "רש״י", "רש\"י", "צ׳", "ב-Kant", "“pleasure”", "שָׁלוֹם", "—", "***", "a\u00a0b", "é", "e\u0301"]
    for _ in range(300):
        sentences = [" ".join(rng.choice(words) for _ in range(rng.randint(1, 8))) + rng.choice(".?!")
                     for _ in range(rng.randint(1, 6))]
        text = rng.choice([" ", "  ", "\n"]).join(sentences)
        pack = load("pack.json")
        pack["works"][0]["paragraphs"][1].update(text=text, sentences=sentences)
        numbers = rng.sample(range(1, len(sentences) + 1), rng.randint(1, len(sentences)))
        card = written(2)
        card["sources"][0]["sentences"] = numbers
        assert run(card, pack)[0] == []
        source = card["sources"][0]
        assert source["text"] == text
        assert source["key"] == [sentences[n - 1] for n in sorted(numbers)]
        assert all(sentence in source["text"] for sentence in source["key"])


def test_model_text_in_quote_fails():
    for key, typed in (("text", "מי שמקבל חייב."), ("key", ["ומכאן."]), ("cite", "תלמור, עמ' 99"), ("lang", "en")):
        card = written(2)
        card["sources"][0][key] = typed
        for _ in range(2):  # a second run does not wash it
            problems, _warnings = run(card)
            assert any("typed" in p for p in problems), key
            assert card["sources"][0][key] == typed
            deck.record(card, "codeCheck", not problems, problems)
        card["question"] += " (שוב)"  # the writer rewrote the card: code rebuilds the quote
        assert run(card)[0] == []
        assert card["sources"][0]["text"] == paragraph(load("pack.json"), "p16")["text"]


def test_a_new_pack_rebuilds_a_quote_code_wrote():
    card = written(2)
    assert run(card)[0] == []
    deck.record(card, "codeCheck", True)
    deck.record(card, "verdict", True)
    pack = load("pack.json")
    found = pack["works"][0]["paragraphs"][1]
    found["text"] += " תוספת."
    found["sentences"] = found["sentences"] + ["תוספת."]
    assert run(card, pack)[0] == []
    assert card["sources"][0]["text"] == found["text"]
    deck.record(card, "codeCheck", True)
    assert not deck.loadable(card)  # the old verdict judged other text


def test_no_marker_means_no_page():
    card = written(7)
    assert run(card)[0] == []
    assert card["sources"][0]["cite"] == "Ben-Keshet, Replies from the Bank"


@pytest.mark.parametrize("style, language, page, role, expected", [
    ("printed", "he", "22-23", "body", "W, עמ' 22-23"),
    ("printed", "en", "22-23", "body", "W, pp. 22-23"),
    ("printed", "en", "22", "summary", "W, p. 22 (summary)"),
    ("printed", "he", None, "summary", "W (תקציר)"),
    ("stephanus", "he", "201-212", "body", "W, 201-212"),
    ("section", "en", "14", "body", "W, §14"),
    ("section", "en", "1-3", "body", "W, §§1-3"),
    ("section", "en", None, "body", "W"),
    ("none", "he", "5", "body", "W"),
])
def test_citation(style, language, page, role, expected):
    work = {"language": language, "cite": {"style": style, "text": "W"}}
    assert check.cite(work, {"page": page, "role": role}) == expected


def test_lecture_citation_and_reading_lecture_mix():
    card = written(8)
    assert run(card)[0] == []
    assert card["sources"][0]["cite"] == "הרצאה, שיעור 1, נוקה קלות"
    card = written(8)
    card["sources"] = [{"para": "p16", "sentences": [1]}]
    assert any("lecture card" in p for p in run(card)[0])
    card = written(2)
    card["sources"] = [{"para": "l1", "sentences": [1]}]
    assert any("cites the lecture" in p for p in run(card)[0])


@pytest.mark.parametrize("change, expected", [
    (lambda c: c["sources"][0].update(para="p99"), "unknown paragraph"),
    (lambda c: c["sources"][0].update(sentences=[9]), "no sentence 9"),
    (lambda c: c.pop("short"), "short"),
    (lambda c: c.update(elaboration="  "), "elaboration"),
    (lambda c: c.pop("context"), "context"),
    (lambda c: c.update(sources=[]), "quotation"),
    (lambda c: c.update(type="riddle"), "riddle"),
    (lambda c: c["sources"].append({"para": "e1", "sentences": [1]}), "one work"),
])
def test_failures(change, expected):
    card = written(2)
    change(card)
    assert any(expected in p for p in run(card)[0]), run(card)[0]


def correction(text, wrong, short):
    pack = load("pack.json")
    pack["works"][0]["paragraphs"][1].update(text=text, sentences=[text])
    card = dict(written(2), type="correction", wrong=wrong, short=short)
    card["sources"][0]["sentences"] = [1]
    return check.check_card(card, dict(load("course.json"), domain="language"), {1: pack})[0]


@pytest.mark.parametrize("text, wrong, short, expected", [
    ("שימו לב ש'ב כדי' אינה תקינה, אלא 'כדי'.", "בכדי", "כדי", None),  # a stray space of the extraction
    ("כך , ולא כך.", "כך , ולא", "כך, ולא", "the same"),  # only the spacing differs
    ("הגן, גדול.", "הגן, גדול.", "הגן גדול.", None),  # the comma is the mistake
    ("שימו לב ש'בכדי' אינה תקינה.", "על מנת", "כדי", "not in the quoted text"),
    ("הגן גדול.", "הגן, גדול.", "הגן גדול.", "not in the quoted text"),  # an invented comma
    ("ממנוּ ולא ממנוֹ", "ממנוֹ", "ממנוּ", None),  # only the niqqud differs
    ("ממנוּ", "ממנוֹ", "ממנוּ", "not in the quoted text"),
    ("כתבו רש\"י", "רש״י", "רשי", None),  # another kind of quote mark
])
def test_a_wrong_form_comes_from_the_quoted_text(text, wrong, short, expected):
    problems = correction(text, wrong, short)
    assert problems == [] if expected is None else any(expected in p for p in problems), problems


def test_a_lesson_can_name_its_own_card_set():
    course = load("course.json")
    card = dict(written(2), type="rule")
    assert any("rule" in p for p in check.check_card(copy.deepcopy(card), course, {1: load("pack.json")})[0])
    course["lessons"][0]["domain"] = "language"
    assert check.check_card(card, course, {1: load("pack.json")})[0] == []


def test_excluded_type_fails():
    course = load("course.json")
    course["typeOverrides"] = {"exclude": ["claim"]}
    problems, _ = check.check_card(written(2), course, {1: load("pack.json")})
    assert any("excluded" in p for p in problems)


@pytest.mark.parametrize("chain", [["a", "b"], ["GAP", "GAP"], ["GAP"]])
def test_argument_needs_exactly_one_open_step(chain):
    card = written(6)
    card["chain"] = chain
    assert any("GAP" in p for p in run(card)[0])


@pytest.mark.parametrize("sources", [[{"para": "p16", "sentences": [1]}],
                                     [{"para": "p16", "sentences": [1]}, {"para": "p16", "sentences": [2]}]])
def test_overview_needs_two_paragraphs(sources):
    card = written(9)
    card["sources"] = sources
    assert any("two paragraphs" in p for p in run(card)[0])


@pytest.mark.parametrize("field, value, fails", [
    ("question", "מה אמרה המרצה על החובה?", True),
    ("question", "מה טוען המרצה?", True),
    ("short", "לדברי ד״ר פלונית אלמונית, כן.", True),
    ("question", "What does the lecturer claim?", True),
    ("question", "What does Almonit argue?", True),
    ("question", "בהרצאה על תלמור, מה מרצה את הנהר?", False),
])
def test_lecturer_is_never_the_subject(field, value, fails):
    card = written(8)
    card[field] = value
    problems, _ = run(card, lecturers=['ד"ר פלונית Almonit', 'ד"ר פלונית אלמונית'])
    assert any("lecturer" in p for p in problems) is fails


def test_translation_is_labelled_and_never_replaces_quote():
    original = paragraph(load("pack.json"), "e1")["text"]
    hebrew = "חובת הגדה היא כלפי המים עצמם."
    card = written(7)
    assert any("translation" in p for p in run(card, translate=True)[0])
    card = written(7)
    card["sources"][0]["translation"] = hebrew
    assert run(card, translate=True) == ([], [])
    source = card["sources"][0]
    assert source["text"] == original and source["translation"] == hebrew and source["lang"] == "en"
    assert hebrew not in source["cite"] and deck.validate(card, "cards", "card") == []
    assert any("translation" in w for w in run(card)[1])  # not asked for: the checker decides
    card["sources"][0]["translation"] = "not Hebrew"
    assert any("Hebrew" in p for p in run(card, translate=True)[0])
    card = written(2)
    card["sources"][0]["translation"] = hebrew
    assert any("Hebrew quote" in p for p in run(card, translate=True)[0])


def test_garbles_and_double_questions_only_warn():
    course = load("course.json")
    course["lessons"][0]["nameCorrections"].append({"wrong": 'רש"י', "right": "רשי"})
    card = written(8)
    card["question"] = "מה אמר רש״י, ומדוע?"
    problems, warnings = check.check_card(card, course, {1: load("pack.json")})
    assert problems == []
    assert any("garble" in w for w in warnings) and any("two questions" in w for w in warnings)
    pack = load("pack.json")
    pack["lecture"]["sentences"] = ["x", pack["lecture"]["topics"][0]["sentences"][2]]
    pack["lecture"]["unclear"] = [{"sentence": 2, "a": "ההנאה", "b": "ההנחה"}]
    assert any("unclear" in w for w in run(written(8), pack)[1])
    assert run(written(2), pack)[1] == []
    long = written(2)
    long["short"] = "מילה " * 40
    assert any("long" in w for w in run(long)[1])


@pytest.fixture
def folder(tmp_path, monkeypatch):
    for name in ("ACADEMIC_COURSES_DIR", "ACADEMIC_HOME", "ACADEMIC_TERM", "CLAUDE_PLUGIN_DATA"):
        monkeypatch.delenv(name, raising=False)
    home, data = tmp_path / "home", tmp_path / "data"
    term = home / ".academic-helper" / "terms" / "t1"
    term.mkdir(parents=True)
    data.mkdir()
    (data / "home.json").write_text(json.dumps({"path": str(home)}), encoding="utf-8")
    (term / "term.json").write_text('{"term": "t1"}', encoding="utf-8")
    (term / (SLUG + ".json")).write_text(json.dumps({"slug": SLUG, "lecturer": 'ד"ר פלונית אלמונית'}),
                                         encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", "")
    found = term / "anki" / SLUG
    deck.save(found, "course", load("course.json"))
    deck.save(found, "pack", load("pack.json"), lesson=1)
    deck.save_cards(found, SLUG, [written(2), written(6)])
    return found, ["--data-dir", str(data), "--term", "t1"]


def cli(capsys, *argv):
    code = check.main(list(argv))
    out = capsys.readouterr().out
    return code, json.loads(out) if out else None


def test_run_then_verdicts_makes_cards_loadable(folder, capsys, monkeypatch):
    found, registry = folder
    code, report = cli(capsys, "run", SLUG, "--lesson", "1", *registry)
    assert code == 0 and report["checked"] == 2 and report["failed"] == 0
    saved = deck.load_cards(found)
    assert saved[0]["sources"][0]["text"] == paragraph(load("pack.json"), "p16")["text"]
    assert not any(deck.loadable(c) for c in saved)
    first, second = (c["id"] for c in saved)
    verdicts = [{"id": first, "hash": report["cards"][first]["hash"], "pass": True},
                {"id": second, "hash": "0" * 64, "pass": True}]
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(verdicts)))
    code, result = cli(capsys, "verdicts", SLUG, "-", *registry)
    assert code == 1 and result["recorded"] == [first] and second in result["refused"]
    saved = deck.load_cards(found)
    assert deck.loadable(saved[0]) and "verdict" not in saved[1]


def test_run_records_failures(folder, capsys):
    found, registry = folder
    bad = written(2)
    bad["question"] = "מה אמרה אלמונית?"
    deck.save_cards(found, SLUG, [bad])
    code, report = cli(capsys, "run", SLUG, "--lesson", "1", *registry)
    saved = deck.load_cards(found)[0]
    assert code == 1 and report["failed"] == 1
    assert saved["codeCheck"]["pass"] is False and saved["codeCheck"]["problems"]


def test_missing_pack_is_an_error(folder, capsys):
    _, registry = folder
    assert check.main(["run", SLUG, "--lesson", "2", *registry]) == 2
    assert "pack" in capsys.readouterr().err


def two_lessons():
    course = load("course.json")
    course["lessons"].append(dict(copy.deepcopy(course["lessons"][0]), number=2))
    return course, {1: load("pack.json"), 2: load("check/pack-2.json")}


def course_overview():
    card = written(9)
    card["lesson"] = 0
    card["sources"] = [{"lesson": 1, "para": "p16", "sentences": [1]}, {"lesson": 2, "para": "p16", "sentences": [2]}]
    return card


def test_course_overview_quotes_each_named_lesson():
    course, packs = two_lessons()
    card = course_overview()  # the same paragraph id in two lessons is two sources
    assert check.check_card(card, course, packs) == ([], [])
    assert [s["text"] for s in card["sources"]] == [paragraph(packs[n], "p16")["text"] for n in (1, 2)]
    assert card["sources"][1]["cite"] == "תלמור, על השיטפון, עמ' 31"
    card["thinker"] = "תלמור"
    assert deck.validate(card, "cards", "card") == []


@pytest.mark.parametrize("change, expected", [
    (lambda c: c.update(layer="text"), "must be an overview"),
    (lambda c: c["sources"][0].pop("lesson"), "names no lesson"),
    (lambda c: c["sources"][1].update(lesson=3), "no pack for lesson 3"),
    (lambda c: c["sources"][1].update(lesson=1), "two paragraphs"),
    (lambda c: c.update(type="riddle"), "riddle"),
])
def test_course_overview_failures(change, expected):
    course, packs = two_lessons()
    card = course_overview()
    change(card)
    if expected == "two paragraphs":
        card["sources"][1]["sentences"] = [2]
    problems, _ = check.check_card(card, course, packs)
    assert any(expected in p for p in problems), problems


def test_a_lesson_card_cites_its_own_lesson_only():
    course, packs = two_lessons()
    card = written(2)
    card["sources"][0]["lesson"] = 2
    assert any("another lesson" in p for p in check.check_card(card, course, packs)[0])
    card["sources"][0]["lesson"] = 1
    assert check.check_card(card, course, packs)[0] == []


def test_run_lesson_0_fails_only_the_card_with_a_missing_pack(folder, capsys):
    found, registry = folder
    course, packs = two_lessons()
    deck.save(found, "course", course)
    deck.save(found, "pack", packs[2], lesson=2)
    good, bad = course_overview(), course_overview()
    bad["id"] = SLUG + "-0000000000ff"
    bad["sources"][1]["lesson"] = 3
    deck.save_cards(found, SLUG, [bad, good, written(2)])
    code, report = cli(capsys, "run", SLUG, "--lesson", "0", *registry)
    assert code == 1 and report["checked"] == 2 and report["failed"] == 1
    assert report["cards"][good["id"]]["pass"] and not report["cards"][bad["id"]]["pass"]
    assert "codeCheck" not in deck.load_cards(found)[2]


def test_a_passed_review_is_kept_when_only_the_source_text_was_cleaned(tmp_path):
    for change, kept in ((lambda s: s + "¹", True), (lambda s: "לא " + s, False)):
        folder = tmp_path / str(kept) / "anki" / SLUG
        folder.mkdir(parents=True)
        (folder.parent.parent / f"{SLUG}.json").write_text("{}", encoding="utf-8")
        deck.save(folder, "course", load("course.json"))
        dirty = load("pack.json")
        para = paragraph(dirty, "p16")
        first = para["sentences"][0]
        para["sentences"][0] = change(first)
        para["text"] = para["text"].replace(first, para["sentences"][0])
        deck.save(folder, "pack", dirty, 1)
        card = dict(written(2), id=f"{SLUG}-{'a' * 12}")
        card["sources"][0]["sentences"] = [1]
        deck.save_cards(folder, SLUG, [card])
        check.run(folder, SLUG, 1, False)
        made = deck.load_cards(folder)[0]
        deck.record(made, "verdict", True)
        deck.save_cards(folder, SLUG, [made])
        deck.save(folder, "pack", load("pack.json"), 1)
        check.run(folder, SLUG, 1, False)
        assert deck.loadable(deck.load_cards(folder)[0]) is kept


def test_ready_fixes_are_applied_and_read_again(tmp_path):
    folder = tmp_path / "anki" / SLUG
    folder.mkdir(parents=True)
    (folder.parent.parent / f"{SLUG}.json").write_text("{}", encoding="utf-8")
    deck.save(folder, "course", load("course.json"))
    deck.save(folder, "pack", load("pack.json"), 1)
    ids = [f"{SLUG}-{c * 12}" for c in "ab"]
    deck.save_cards(folder, SLUG, [dict(written(2), id=ids[0]), dict(written(3), id=ids[1])])
    report = check.run(folder, SLUG, 1, False)
    rows = [{"id": i, "hash": report["cards"][i]["hash"], "pass": False, "problems": ["wrong"]} for i in ids]
    rows[0]["fix"] = {"short": "תשובה מתוקנת", "sources": [{"para": "p16", "sentences": [1]}]}
    rows[1]["fix"] = {"lesson": 7}  # not a field a review may change
    out = check.verdicts(folder, SLUG, rows)
    assert out["fixed"] == [ids[0]] and ids[1] in out["notFixed"]
    cards = {c["id"]: c for c in deck.load_cards(folder)}
    assert cards[ids[0]]["short"] == "תשובה מתוקנת" and cards[ids[1]]["lesson"] == 1
    assert not deck.loadable(cards[ids[0]])  # read once more before it can load
    assert check.run(folder, SLUG, 1, False)["cards"][ids[0]]["pass"]
    log = deck._read(folder / "review-log.json")["failed"]
    assert [r["id"] for r in log] == ids and log[0]["problems"] == ["wrong"]


def test_changed_word_spacing_or_a_year_in_brackets_is_no_clean_up():
    def made(text):
        return {"sources": [{"para": "p16", "sentences": [1], "text": text, "key": [text], "lang": "en"}]}

    for before, after in (("He is a theist.", "He is atheist."), ("It is now here.", "It is nowhere."),
                          ("Written in 1807 [1870].", "Written in 1807.")):
        assert not check._only_cleaned(made(before), made(after)), after
    assert check._only_cleaned(made("The gar- den is a garden."), made("The garden is a garden."))
    assert check._only_cleaned(made("Love lacks [201] beauty."), made("Love lacks beauty."), {"p16"})


def test_a_card_reworded_after_a_text_correction_gets_its_quote_again():
    old = written(2)
    assert run(old)[0] == []
    deck.record(old, "codeCheck", True)
    pack = load("pack.json")
    para = paragraph(pack, "p16")
    first = para["sentences"][0]
    para["sentences"][0] = "אכן " + first
    para["text"] = para["text"].replace(first, para["sentences"][0])
    new = written(2)
    new.update(id=old.get("id", f"{SLUG}-{'a' * 12}"), question=new["question"] + " (שוב)")
    merged, _ = deck.merge([dict(old, id=new["id"])], [new], SLUG, lesson=1)
    assert run(merged[0], pack)[0] == []
