"""learn.py reads what the student did in Anki, never writes there, and only accepted rules reach the agents."""
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src" / "scripts" / "anki"))
sys.path.insert(0, str(ROOT / "tests"))

import batch  # noqa: E402
import connect  # noqa: E402
import deck  # noqa: E402
import learn  # noqa: E402
from test_anki_load import FIX, IDS, SLUG, course, never_the_real_anki, stub  # noqa: E402,F401


def look(course):
    code = learn.main(["look", "--data-dir", course.data, "--url", course.url, "--term", "t1",
                       "--out", str(course.folder / "evidence.txt")])
    out = course.capsys.readouterr()
    assert code == 0, out.err
    return json.loads(out.out)


def act(anki, card_id):
    return anki.notes[anki.by_id(card_id)]["cards"][0]


def studied(course, stub):
    course.load()
    anki = stub.anki
    anki.notes[anki.by_id(IDS[0])]["fields"]["Short"] = "קצר"
    anki.marks[act(anki, IDS[1])] = {"suspended": True}
    anki.marks[act(anki, IDS[2])] = {"flag": 1}
    anki.marks[act(anki, IDS[3])] = {"lapses": 9}
    anki.delete(IDS[4])
    deck.write_json(course.folder / "review-log.json", {"failed": [{"id": IDS[5], "problems": ["two questions"]}]})
    deck.write_json(course.folder / "gaps-1.json", {"add": [{"gist": "נקודה חסרה", "why": "w"}]})
    return anki


def test_learn_never_writes_to_anki(course, stub):
    anki = studied(course, stub)
    before, start = json.dumps([anki.notes, anki.decks, anki.cards], sort_keys=True), len(anki.actions)
    report = look(course)
    assert {name for name, _ in anki.actions[start:]} <= set(learn.READS)
    assert not any(name in anki_writes for name, _ in anki.actions[start:])
    assert json.dumps([anki.notes, anki.decks, anki.cards], sort_keys=True) == before
    assert report["counts"] == {"edited": 1, "deleted": 1, "suspended": 1, "flagged": 1, "failing": 1,
                                "review": 1, "gap": 1}
    text = (course.folder / "evidence.txt").read_text(encoding="utf-8")
    assert "קצר" in text and "two questions" in text and "נקודה חסרה" in text


anki_writes = ("createDeck", "createModel", "updateModelTemplates", "updateModelStyling", "addNotes",
               "updateNoteFields", "setDeckConfigId", "cloneDeckConfigId", "saveDeckConfig", "suspend", "unsuspend",
               "deleteNotes", "changeDeck", "addTags", "removeTags", "exportPackage", "sync")


def test_the_reader_refuses_any_other_action(stub):
    try:
        learn.Reader(connect.Client(stub.url)).call("deleteNotes", notes=[1])
    except connect.AnkiError:
        pass
    else:
        raise AssertionError("a write went through")
    assert stub.anki.actions == []


def test_only_accepted_rules_reach_the_agents(course, stub):
    studied(course, stub)
    look(course)
    proposals = course.folder / "proposals.json"
    proposals.write_text(json.dumps({"rules": [
        {"rule": "תשובה קצרה יותר", "evidence": "you shortened the answer on 1 card"},
        {"rule": "a rejected idea", "evidence": "one flag"}]}), encoding="utf-8")
    base = ["--data-dir", course.data, "--term", "t1"]
    assert learn.main(["decide", str(proposals), "--accept", "1", "--reject", "2", *base,
                       "--evidence", str(course.folder / "evidence.txt")]) == 0
    course.capsys.readouterr()
    assert look(course)["counts"] == {}  # what was already weighed is not proposed again
    shutil.copy(FIX / "pack.json", course.folder / "pack-1.json")
    pack = deck.load(course.folder, "pack", 1)
    out = course.folder / "read.txt"
    args = ["read", SLUG, "--lesson", "1", *base, "--ids", pack["works"][0]["paragraphs"][0]["id"], "--out", str(out)]
    assert batch.main(args) == 0
    text = out.read_text(encoding="utf-8")
    assert "תשובה קצרה יותר" in text and "a rejected idea" not in text and "you shortened" not in text
    path = learn.rules_path(course.folder)
    assert path.parent == course.folder.parent.parent  # with the student's courses, beside the anki folder
    rule = next(r for r in deck._read(path)["rules"] if r["status"] == "accepted")
    assert learn.main(["remove", rule["id"], *base]) == 0
    assert batch.main(args) == 0
    assert "תשובה קצרה יותר" not in out.read_text(encoding="utf-8")


def test_a_closed_anki_still_gives_the_local_evidence(course, stub):
    deck.write_json(course.folder / "review-log.json", {"failed": [{"id": IDS[5], "problems": ["p"]}]})
    course.url = "http://127.0.0.1:9"
    report = look(course)
    assert report["counts"] == {"review": 1} and report["anki"] is False


def test_gap_causes_are_kept_per_run_and_give_a_rule(course, stub):
    runs = [{"at": "2030-01-01T10:00:00", "lesson": 1, "ideas": 10, "added": 5, "rules": [],
             "causes": {"covered-wrongly": 3, "second-point": 2}, "sources": {"lecture": 2, "reading": 3}}]
    deck.write_json(course.folder / "gaps-1.json", {"add": [], "runs": runs})
    report = look(course)
    assert [r["causes"] for r in report["gapRuns"]] == [runs[0]["causes"]]
    proposal = report["proposals"][0]
    assert "covered" in proposal["rule"] and "3" in proposal["evidence"]
    assert deck._read(learn.rules_path(course.folder))["runs"][0]["course"] == SLUG
    look(course)
    assert len(deck._read(learn.rules_path(course.folder))["runs"]) == 1  # a run is stored once
    proposals = course.folder / "p.json"
    proposals.write_text(json.dumps({"rules": report["proposals"]}), encoding="utf-8")
    assert learn.main(["decide", str(proposals), "--accept", "1", "--data-dir", course.data, "--term", "t1",
                       "--evidence", str(course.folder / "evidence.txt")]) == 0
    course.capsys.readouterr()
    again = look(course)["proposals"]
    assert again and "covered" not in again[0]["rule"]  # decided: the next most frequent cause


def test_every_cause_has_a_rule():
    assert set(learn.CAUSE_RULES) == {"covered-wrongly", "second-point", "side", "example", "left-out-of-main", "other"}
