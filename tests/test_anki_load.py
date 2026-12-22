"""The Anki client and loader, against a stub that stands in for Anki. Nothing here talks to a real Anki."""
import copy
import json
import shutil
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "anki"
sys.path.insert(0, str(ROOT / "src" / "scripts" / "anki"))
sys.path.insert(0, str(ROOT / "tests"))

import anki_stub  # noqa: E402
import connect  # noqa: E402
import deck  # noqa: E402
import load  # noqa: E402
import notecard  # noqa: E402

SLUG = "river-ethics"
ROOT_DECK = "אתיקה של נהרות"
LESSON = f"{ROOT_DECK}::01 תלמור — חובה והנאה"
IDS = [f"{SLUG}-{n:012d}" for n in range(1, 10)]


@pytest.fixture(autouse=True)
def never_the_real_anki(monkeypatch):
    monkeypatch.setenv("ANKI_CONNECT_URL", "http://127.0.0.1:9")
    monkeypatch.setattr(connect, "DEFAULT_URL", "http://127.0.0.1:9")
    monkeypatch.delenv("ANKI_CONNECT_KEY", raising=False)


@pytest.fixture
def stub():
    server = anki_stub.Stub()
    yield server
    server.close()


class Course:
    def __init__(self, folder, data, url, capsys):
        self.folder, self.data, self.url, self.capsys = folder, data, url, capsys

    def run(self, *args):
        code = load.main([SLUG, "--data-dir", self.data, "--url", self.url, *args])
        out = self.capsys.readouterr()
        return code, out.out + out.err

    def load(self, *args):
        """The dry run and then the apply, both of which must succeed."""
        code, shown = self.run(*[a for a in args if a != "--take-over-card-type"])
        assert code == 0, shown
        code, out = self.run("--apply", *args)
        assert code == 0, out
        return shown, out

    def cards(self):
        return deck.load_cards(self.folder)

    def edit(self, card_id, checked=True, **changes):
        cards = self.cards()
        card = next(c for c in cards if c["id"] == card_id)
        card.update(changes)
        if checked:
            deck.record(card, "codeCheck", True)
            deck.record(card, "verdict", True)
        deck.save_cards(self.folder, SLUG, cards)

    def log(self):
        return deck.load(self.folder, "loadLog")


@pytest.fixture
def course(tmp_path, monkeypatch, stub, capsys):
    for name in ("ACADEMIC_COURSES_DIR", "ACADEMIC_HOME", "ACADEMIC_TERM", "CLAUDE_PLUGIN_DATA"):
        monkeypatch.delenv(name, raising=False)
    home, data = tmp_path / "home", tmp_path / "data"
    term = home / ".academic-helper" / "terms" / "t1"
    term.mkdir(parents=True)
    data.mkdir()
    (data / "home.json").write_text(json.dumps({"path": str(home)}), encoding="utf-8")
    (term / "term.json").write_text('{"term": "t1"}', encoding="utf-8")
    (term / f"{SLUG}.json").write_text(json.dumps({"slug": SLUG}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", "")
    folder = term / "anki" / SLUG
    folder.mkdir(parents=True)
    for name in ("course.json", "cards.json"):
        shutil.copy(FIX / name, folder / name)
    return Course(folder, str(data), stub.url, capsys)


# --- the client -----------------------------------------------------------------------------------

def test_ping(stub, capsys):
    assert connect.main(["ping", "--url", stub.url]) == 0
    out = capsys.readouterr().out
    assert "6" in out and "student" in out


def test_ping_when_anki_is_closed(capsys):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert connect.main(["ping", "--url", f"http://127.0.0.1:{port}"]) == 1
    assert "Open Anki" in capsys.readouterr().err


@pytest.mark.parametrize("url", ["http://example.com:8765", "http://127.0.0.1@example.com", "https://127.0.0.1:1",
                                 "http://192.168.1.5:8765", "file:///etc/hosts"])
def test_only_this_computer(url):
    with pytest.raises(connect.AnkiError, match="this computer"):
        connect.Client(url)


def test_key_is_sent(stub, capsys, monkeypatch):
    stub.anki.key = "s3cret"
    assert connect.main(["ping", "--url", stub.url]) == 1
    monkeypatch.setenv("ANKI_CONNECT_KEY", "s3cret")
    assert connect.main(["ping", "--url", stub.url]) == 0


# --- the loader -----------------------------------------------------------------------------------

def test_dry_run_writes_nothing_to_anki(course, stub):
    code, out = course.run()
    assert code == 0, out
    assert stub.anki.writes() == [] and stub.anki.notes == {}
    assert "student" in out and "9 new" in out and "sync" in out and "card browser" in out
    assert course.cards()[0]["question"] in out
    assert (course.folder / "load-run.json").is_file()


def test_dry_run_shows_whole_cards(course, stub):
    _, shown = course.run()
    card = course.cards()[0]
    for text in (card["question"], card["short"], card["elaboration"], card["context"], card["sources"][0]["key"][0],
                 card["sources"][0]["cite"]):
        assert text in shown


def test_apply_needs_a_dry_run(course, stub):
    code, out = course.run("--apply")
    assert code == 1 and stub.anki.writes() == []


def test_load_tags_ids_and_escapes(course, stub):
    course.edit(IDS[1], question="<b>א & ב</b> {{Front}}")
    course.load()
    assert len(stub.anki.notes) == 9
    for note in stub.anki.notes.values():
        assert note["tags"] == [f"aw::{SLUG}"] and note["fields"]["ID"].startswith(SLUG)
    question = stub.anki.notes[stub.anki.by_id(IDS[1])]["fields"]["Question"]
    assert question == "&lt;b&gt;א &amp; ב&lt;/b&gt; &#123;&#123;Front}}"
    assert stub.anki.models[notecard.NOTE_TYPE]["fields"] == list(notecard.FIELDS)
    assert set(course.log()["cards"]) == set(IDS)


@pytest.mark.parametrize("normalise", [False, True])
def test_second_run_changes_nothing(course, stub, normalise):
    stub.anki.normalise = normalise
    course.load()
    before = copy.deepcopy((stub.anki.notes, stub.anki.cards, stub.anki.decks, stub.anki.configs))
    stub.anki.actions.clear()
    stub.anki.exports.clear()
    shown, _ = course.load()
    assert "0 new, 0 changed, 9 unchanged, 0 kept" in shown
    assert stub.anki.writes() == [] and stub.anki.exports == []
    assert (stub.anki.notes, stub.anki.cards, stub.anki.decks, stub.anki.configs) == before


@pytest.mark.parametrize("normalise", [False, True])
def test_changed_card_is_updated_in_place_after_a_backup(course, stub, normalise):
    stub.anki.normalise = normalise
    course.load()
    nid = stub.anki.by_id(IDS[1])
    course.edit(IDS[1], question="שאלה מנוסחת מחדש")
    shown, _ = course.load()
    assert "1 changed" in shown
    assert stub.anki.by_id(IDS[1]) == nid
    assert "שאלה מנוסחת מחדש" in stub.anki.notes[nid]["fields"]["Question"]
    assert [(name, sched) for name, _, sched in stub.anki.exports] == [(ROOT_DECK, True)]


def test_edited_card_is_kept(course, stub):
    stub.anki.normalise = True
    course.load()
    fields = stub.anki.notes[stub.anki.by_id(IDS[1])]["fields"]
    fields["Elaboration"] = "ההערה שלי"
    course.edit(IDS[1], question="שאלה חדשה")
    for _ in range(2):
        shown, _ = course.load()
        assert "1 kept because you edited" in shown and IDS[1] in shown
        assert fields["Elaboration"] == "ההערה שלי" and "שאלה חדשה" not in fields["Question"]


def test_deleted_card_stays_deleted(course, stub):
    course.load()
    stub.anki.delete(IDS[2])
    for _ in range(2):
        shown, _ = course.load()
        assert "1 deleted by you" in shown and IDS[2] in shown
        assert stub.anki.by_id(IDS[2]) is None
    shown, _ = course.load("--restore", IDS[2])
    assert "1 new" in shown and stub.anki.by_id(IDS[2]) is not None


def test_most_notes_missing_stops(course, stub):
    course.load()
    for card_id in IDS[:5]:
        stub.anki.delete(card_id)
    stub.anki.actions.clear()
    for args in ((), ("--apply",)):
        code, out = course.run(*args)
        assert code == 1 and "5 of 9" in out and "deleted by you" not in out
    assert stub.anki.writes() == []


def test_moved_card_stays(course, stub):
    course.load()
    stub.anki.move(IDS[3], "שלי")
    course.edit(IDS[3], question="שאלה חדשה")
    before = copy.deepcopy(stub.anki.notes[stub.anki.by_id(IDS[3])])
    shown, _ = course.load()
    assert "1 moved" in shown and IDS[3] in shown
    assert stub.anki.deck_of(IDS[3]) == "שלי" and stub.anki.notes[stub.anki.by_id(IDS[3])] == before


def test_unchecked_card_is_refused(course, stub):
    cards = course.cards()
    del cards[0]["verdict"]
    del cards[1]["codeCheck"]
    deck.record(cards[2], "verdict", False, ["the quote does not answer"])
    deck.save_cards(course.folder, SLUG, cards)
    shown, out = course.load()
    assert "3 refused" in shown and "the quote does not answer" in shown and "never checked" in shown
    assert [stub.anki.by_id(i) for i in IDS[:3]] == [None, None, None]
    assert len(stub.anki.notes) == 6


def test_changed_after_check_is_refused(course, stub):
    course.load()
    old = copy.deepcopy(stub.anki.notes[stub.anki.by_id(IDS[1])])
    course.edit(IDS[1], checked=False, question="לא נבדק")
    course.edit(IDS[2], checked=False, short="לא נבדק")
    shown, _ = course.load()
    assert "2 refused" in shown and "changed after" in shown
    assert stub.anki.notes[stub.anki.by_id(IDS[1])] == old


def test_apply_stops_when_something_moved_on(course, stub):
    course.load()
    course.edit(IDS[1], question="שאלה חדשה")
    for disturb, word in (
            (lambda: course.edit(IDS[2], question="עוד שאלה"), "card file"),
            (lambda: stub.anki.notes[stub.anki.by_id(IDS[4])]["fields"].update(Context="שלי"), "Anki"),
            (lambda: stub.anki.move(IDS[5], "שלי"), "Anki")):
        assert course.run()[0] == 0
        disturb()
        stub.anki.actions.clear()
        code, out = course.run("--apply")
        assert code == 1 and word in out and stub.anki.writes() == []


def test_resume_after_crash(course, stub, monkeypatch):
    limits = dict(deck.thresholds(), ankiBatchNotes=2)
    monkeypatch.setattr(deck, "thresholds", lambda: limits)
    stub.anki.drop_after_add = 3  # the third batch is in Anki, its reply never arrives
    assert course.run()[0] == 0
    code, out = course.run("--apply")
    assert code == 1 and "dry run" in out
    assert len(stub.anki.notes) == 6 and len(course.log()["cards"]) == 4
    shown, _ = course.load()
    assert "3 new, 0 changed, 6 unchanged" in shown
    assert len(stub.anki.notes) == 9 and set(course.log()["cards"]) == set(IDS)
    assert "9 unchanged" in course.load()[0]


def test_note_open_in_the_browser_is_reported(course, stub):
    course.load()
    stub.anki.open_notes.add(stub.anki.by_id(IDS[1]))
    course.edit(IDS[1], question="שאלה חדשה")
    assert course.run()[0] == 0
    code, out = course.run("--apply")
    assert code == 1 and IDS[1] in out and "card browser" in out
    stub.anki.open_notes.clear()
    assert "1 changed" in course.load()[0]


def test_deck_tree(course, stub):
    data = json.loads((course.folder / "course.json").read_text(encoding="utf-8"))
    data["title"] = 'אתיקה::של "נהרות"'
    data["lessons"][0]["topic"] = "חובה :: הנאה"
    deck.save(course.folder, "course", data)
    cards = course.cards()
    for n, thinker in ((10, "תלמור"), (11, None)):
        card = copy.deepcopy(cards[8])
        card.update(id=f"{SLUG}-{n:012d}", lesson=0)
        if thinker:
            card["thinker"] = thinker
        deck.record(card, "codeCheck", True)
        deck.record(card, "verdict", True)
        cards.append(card)
    deck.save_cards(course.folder, SLUG, cards)
    course.load()
    root = "אתיקה:של ״נהרות״"
    lesson = f"{root}::01 תלמור — חובה : הנאה"
    assert stub.anki.deck_of(IDS[7]) == f"{lesson}::1 הרצאה"
    assert stub.anki.deck_of(IDS[1]) == f"{lesson}::2 טקסט המקור"
    assert stub.anki.deck_of(IDS[8]) == f"{lesson}::3 מבט־על"
    assert stub.anki.deck_of(IDS[0]) == f"{root}::מונחים::תלמור"
    assert stub.anki.deck_of(f"{SLUG}-000000000010") == f"{root}::תלמור — המהלך הטיעוני הכולל"
    assert stub.anki.deck_of(f"{SLUG}-000000000011") == f"{root}::סקירת הקורס"


def test_default_preset_untouched(course, stub):
    stub.anki.decks["אחר"] = 1
    default = copy.deepcopy(stub.anki.configs[1])
    course.load()
    assert stub.anki.configs[1] == default
    assert stub.anki.decks["אחר"] == 1 and stub.anki.decks["Default"] == 1
    (own,) = [i for i in stub.anki.configs if i != 1]
    assert stub.anki.configs[own]["new"]["order"] == 0 and stub.anki.configs[own]["newGatherPriority"] == 4
    assert all(conf == own for name, conf in stub.anki.decks.items() if name.startswith(ROOT_DECK))
    # a preset the student picks later stays, and no second preset is made
    stub.anki.decks[LESSON] = 1
    cards = course.cards()
    new = copy.deepcopy(cards[1])
    new["id"] = f"{SLUG}-000000000012"
    deck.record(new, "codeCheck", True)
    deck.record(new, "verdict", True)
    deck.save_cards(course.folder, SLUG, cards + [new])
    course.load()
    assert stub.anki.decks[LESSON] == 1 and len(stub.anki.configs) == 2


def test_unknown_config_shape_is_left_alone(course, stub):
    stub.anki.configs[1] = {"id": 1, "name": "Default", "new": {"order": "due"}}
    _, out = course.load()
    assert "order of new cards" in out
    assert all(conf["new"]["order"] == "due" for conf in stub.anki.configs.values())


def test_other_profile_is_refused(course, stub):
    assert course.run()[0] == 0
    stub.anki.profile = "someone else"
    code, out = course.run("--apply")
    assert code == 1 and "profile" in out and stub.anki.writes() == []
    stub.anki.profile = "student"
    course.load()
    stub.anki.profile = "someone else"
    stub.anki.notes.clear()
    stub.anki.actions.clear()
    for args in ((), ("--apply",)):
        code, out = course.run(*args)
        assert code == 1 and "profile" in out and "student" in out
    assert stub.anki.writes() == []


def test_failed_backup_stops_everything(course, stub):
    course.load()
    course.edit(IDS[1], question="שאלה חדשה")
    stub.anki.export_fails = True
    assert course.run()[0] == 0
    stub.anki.actions.clear()
    code, out = course.run("--apply")
    assert code == 1 and "backup" in out
    assert [w for w in stub.anki.writes()] == []


def test_card_type_update_keeps_student_changes(course, stub):
    course.load()
    model = stub.anki.models[notecard.NOTE_TYPE]
    wanted = copy.deepcopy(model)
    # an older version this tool wrote is updated, after a backup of every deck that uses the type
    model["css"] = ".card { color: red }"
    log = course.log()
    log["noteType"]["templatesHash"] = load.type_hash(model["templates"], model["css"])
    deck.save(course.folder, "loadLog", log)
    stub.anki.move(IDS[0], "שלי::עמוק")
    stub.anki.exports.clear()
    course.load()
    assert model == wanted
    assert sorted(name for name, _, _ in stub.anki.exports) == sorted([ROOT_DECK, "שלי"])
    # the student's own style stays, and nothing else is written either
    model["css"] = ".card { font-size: 30px }"
    course.edit(IDS[1], question="שאלה חדשה")
    stub.anki.actions.clear()
    for args in ((), ("--apply",), ("--apply", "--take-over-card-type")):
        code, out = course.run(*args)
        assert code == 1 and "you changed" in out
    assert model["css"] == ".card { font-size: 30px }" and stub.anki.writes() == []


def test_card_type_without_a_record_needs_take_over(course, stub):
    stub.anki.createModel("Academic Writer", list(notecard.FIELDS), [{"Name": "Card 1", "Front": "a", "Back": "b"}], "c")
    code, shown = course.run()
    assert code == 0 and "--take-over-card-type" in shown
    code, out = course.run("--apply")
    assert code == 1 and stub.anki.writes() == []
    code, out = course.run("--apply", "--take-over-card-type")
    assert code == 0, out
    assert stub.anki.models["Academic Writer"]["css"] == notecard.style()


def test_wrong_field_list_stops_before_any_write(course, stub):
    stub.anki.createModel("Academic Writer", ["ID", "Front"], [{"Name": "Card 1", "Front": "a", "Back": "b"}], "c")
    stub.anki.actions.clear()
    code, out = course.run()
    assert code == 1 and "fields" in out and stub.anki.writes() == []


def test_a_course_deck_in_another_letter_case_is_loaded(course, stub):
    data = json.loads((course.folder / "course.json").read_text(encoding="utf-8"))
    data["title"] = "River Ethics"
    deck.save(course.folder, "course", data)
    stub.anki.decks["river ethics"] = 1
    course.load()
    assert "River Ethics" not in stub.anki.decks


def test_an_existing_root_deck_keeps_the_students_preset(course, stub):
    stub.anki.decks[ROOT_DECK] = 1
    course.load()
    assert stub.anki.decks[ROOT_DECK] == 1
    assert stub.anki.decks[LESSON] != 1
