"""batch.py writes what an agent reads: nothing cut, nothing missing; and it saves the writer's batches."""
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "anki"
sys.path.insert(0, str(ROOT / "src" / "scripts" / "anki"))
import batch  # noqa: E402
import deck  # noqa: E402

SLUG = "river-ethics"
LONG = ("מילה " * 999 + "סוף.").strip()  # about 5,000 characters
UNBROKEN = "א" * 3200 + "."


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def card(para="p16", **extra):
    made = {"lesson": 1, "layer": "text", "type": "claim", "idea": f"{para}-a", "work": "w", "question": "q",
            "short": "s", "elaboration": "e", "context": "c", "sources": [{"para": para, "sentences": [1]}]}
    made.update(extra)
    return made


@pytest.fixture
def course(tmp_path, monkeypatch):
    for name in ("ACADEMIC_COURSES_DIR", "ACADEMIC_HOME", "ACADEMIC_TERM", "CLAUDE_PLUGIN_DATA"):
        monkeypatch.delenv(name, raising=False)
    home, data = tmp_path / "home", tmp_path / "data"
    term = home / ".academic-helper" / "terms" / "t1"
    term.mkdir(parents=True)
    data.mkdir()
    (data / "home.json").write_text(json.dumps({"path": str(home)}), encoding="utf-8")
    (term / "term.json").write_text('{"term": "t1"}', encoding="utf-8")
    (term / (SLUG + ".json")).write_text(json.dumps({"slug": SLUG}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", "")
    folder = term / "anki" / SLUG
    pack = load("pack.json")
    first = pack["works"][0]["paragraphs"][1]
    first["sentences"] += [LONG, UNBROKEN]
    first["text"] += f" {LONG} {UNBROKEN}"
    topic = pack["lecture"]["topics"][0]
    pack["lecture"]["sentences"] = [s for t in pack["lecture"]["topics"] for s in t["sentences"]]
    pack["lecture"]["unclear"] = [{"sentence": 1, "a": "תלמור", "b": "תל מור"}]
    pack["uncertainBreaks"] = [{"para": "p16", "sentence": 2, "why": "a line ends"}, {"para": "e2", "why": "short"}]
    deck.save(folder, "course", load("course.json"))
    deck.save(folder, "pack", pack, 1)

    def run(command, *args, code=0):
        capture = run.capsys
        capture.readouterr()
        lesson = [] if command == "folder" else ["--lesson", "1"]
        got = batch.main([command, SLUG, *lesson, *args, "--data-dir", str(data), "--term", "t1"])
        out = capture.readouterr()
        assert got == code, out.err
        return out.out

    run.folder, run.pack, run.tmp, run.topic = folder, pack, tmp_path, topic["id"]
    return run


@pytest.fixture
def run(course, capsys):
    course.capsys = capsys
    return course


def written(out):
    """The files a command wrote, joined; every line and file within the limits."""
    limits = deck.thresholds()
    texts = []
    for name in json.loads(out):
        raw = Path(name).read_bytes()
        assert len(raw) <= limits["batchFileMaxBytes"], name
        text = raw.decode("utf-8")
        assert max(map(len, text.splitlines())) <= limits["batchLineMaxChars"]
        texts.append(text)
    return texts


def unwrapped(texts):
    """Continuation lines put back on their sentence; a hard break inside a word joins without a space."""
    text = "\n".join(texts)
    return re.sub(r"\n  \(continued\) ", " ", re.sub(r"\n  \(continued, same word\) ", "", text))


def sentences_of(pack):
    items = [p for w in pack["works"] for p in w["paragraphs"]] + pack["lecture"]["topics"]
    return [s for item in items for s in item["sentences"]]


def all_ids(pack):
    return [p["id"] for w in pack["works"] for p in w["paragraphs"]] + [t["id"] for t in pack["lecture"]["topics"]]


def test_every_sentence_appears_whole(run):
    text = unwrapped(written(run("read", "--ids", *all_ids(run.pack), "--out", str(run.tmp / "r.txt"))))
    for sentence in sentences_of(run.pack):
        assert re.search(rf"^ *\d+\. {re.escape(sentence)}$", text, re.M), sentence[:60]
    assert "role: summary" in text and "layer: lecture" in text and "page: none" in text
    assert "תל מור" in text  # the unclear word, in its topic


def test_neighbours_give_context(run):
    text = written(run("read", "--ids", "e1", "--out", str(run.tmp / "r.txt")))[0]
    assert "=== e1" in text and "before: none" in text and "after: e2" in text
    run("read", "--ids", "nope", "--out", str(run.tmp / "r.txt"), code=2)


def test_big_batch_is_split_into_files(run):
    pack = run.pack
    pack["works"][0]["paragraphs"][0]["sentences"] = [f"{n} {LONG}" for n in range(12)]  # about 100 KB
    deck.save(run.folder, "pack", pack, 1)
    texts = written(run("read", "--ids", "p14", "p16", "--out", str(run.tmp / "r.txt")))
    assert len(texts) > 1
    joined = unwrapped(texts)
    for sentence in pack["works"][0]["paragraphs"][0]["sentences"]:
        assert sentence in joined
    assert all("=== " in text for text in texts)


def test_plan_and_existing_cards(run):
    deck.save(run.folder, "plan", {"version": 1, "course": SLUG, "lesson": 1, "paragraphs": [
        {"id": "p16", "labels": [], "ideas": [{"id": "p16-a", "type": "claim", "sentences": [1], "gist": "חובה"}]}]}, 1)
    deck.save_cards(run.folder, SLUG, [dict(card(), id=f"{SLUG}-{'a' * 12}"),
                                       dict(card("e1"), id=f"{SLUG}-{'b' * 12}")])
    text = written(run("read", "--ids", "p16", "--plan", "--cards", "--out", str(run.tmp / "r.txt")))[0]
    assert "p16-a" in text and "חובה" in text and "a" * 12 in text and "b" * 12 not in text


def test_breaks_show_the_sentences_around(run):
    text = written(run("breaks", "--out", str(run.tmp / "b.txt")))[0]
    assert "split p16:2" in text and "join e2" in text
    assert "מי שאינו מקבל דבר אינו חייב דבר." in text  # after the split point
    assert "She grants the premise" in text  # before the joined paragraph


def test_topics_file_holds_every_lecture_sentence(run):
    text = unwrapped(written(run("topics", "--out", str(run.tmp / "t.txt"))))
    for n, sentence in enumerate(run.pack["lecture"]["sentences"], 1):
        assert re.search(rf"^{n}\. {re.escape(sentence)}$", text, re.M)


def test_audit_file_and_ids(run):
    ids = [f"{SLUG}-{c * 12}" for c in "abc"]
    cards = [dict(card("p16"), id=ids[0]), dict(card("e1", question="מה?"), id=ids[1]),
             dict(card("p16"), id=ids[2])]
    for made in cards:
        deck.record(made, "codeCheck", True)
    deck.save_cards(run.folder, SLUG, cards)
    assert json.loads(run("ids", "--audit")) == [[ids[0], ids[2], ids[1]]]  # one paragraph's cards together
    report = run.tmp / "check.json"
    report.write_text(json.dumps({"cards": {i: {"hash": "f" * 64, "warnings": ["garble?"]} for i in ids}}),
                      encoding="utf-8")
    text = unwrapped(written(run("audit", "--ids", ids[0], "--check", str(report), "--out",
                                 str(run.tmp / "a.txt"))))
    assert ids[0] in text and "f" * 64 in text and "garble?" in text and "question: q" in text
    assert "* 1. מי שמקבל מן המים חייב להם שמירה." in text
    for sentence in run.pack["works"][0]["paragraphs"][1]["sentences"]:
        assert sentence in text
    deck.record(cards[0], "verdict", True)
    deck.save_cards(run.folder, SLUG, cards)
    assert json.loads(run("ids", "--audit")) == [[ids[2], ids[1]]]  # an already judged card is not judged again


def test_ids_in_reading_order_batches(run):
    got = json.loads(run("ids"))
    assert [i for group in got for i in group] == all_ids(run.pack)
    assert all(len(group) <= deck.thresholds()["writerBatchParagraphs"] for group in got)


def test_save_merges_batches_and_refuses_typed_quotes(run):
    def save(*batches, code=0):
        names = []
        for i, cards in enumerate(batches):
            path = run.tmp / f"b{i}.json"
            path.write_text(json.dumps({"cards": cards}), encoding="utf-8")
            names.append(str(path))
        return run("save", "--without-gap-check", *names, code=code)

    added = json.loads(save([card()], [card(question="q2")]))["added"]
    assert len(added) == 2 and [c["id"] for c in deck.load_cards(run.folder)] == added
    before = (run.folder / "cards.json").read_bytes()
    typed = card(sources=[{"para": "p16", "sentences": [1], "text": "typed"}])
    for bad in (typed, card(surprise=1), card(type="term"), card(lesson=2), card(id=f"{SLUG}-{'0' * 12}")):
        save([card(), bad], code=1)
        assert (run.folder / "cards.json").read_bytes() == before


def test_folder(run):
    assert run("folder").strip() == str(run.folder)


def test_second_save_makes_no_copies(run):
    path = run.tmp / "b.json"
    path.write_text(json.dumps({"cards": [card(), card("e1")]}), encoding="utf-8")
    first = json.loads(run("save", "--without-gap-check", str(path)))["added"]
    path.write_text(json.dumps({"cards": [card(question="q2"), card("e1")]}), encoding="utf-8")
    second = json.loads(run("save", str(path)))
    assert second["added"] == [] and second["changed"] == [first[0]] and second["unchanged"] == [first[1]]
    assert [c["id"] for c in deck.load_cards(run.folder)] == first


def test_the_main_depth_shows_main_ideas_only(run):
    course_map = deck.load(run.folder, "course")
    deck.save(run.folder, "course", dict(course_map, depth="main"))
    ideas = [{"id": "p16-a", "type": "claim", "sentences": [1], "main": True},
             {"id": "p16-b", "type": "claim", "sentences": [1], "main": False}]
    deck.save(run.folder, "plan", {"version": 1, "course": SLUG, "lesson": 1,
                                   "paragraphs": [{"id": "p16", "labels": [], "ideas": ideas}]}, 1)
    text = written(run("read", "--ids", "p16", "--plan", "--out", str(run.tmp / "r.txt")))[0]
    assert "p16-a" in text and "p16-b" not in text


def test_save_waits_for_the_gap_check(run, capsys):
    plan_doc = {"version": 1, "course": SLUG, "lesson": 1, "paragraphs": [
        {"id": "p16", "labels": [], "ideas": [{"id": "p16-a", "type": "claim", "sentences": [1], "gist": "g"}]}]}
    deck.save(run.folder, "plan", plan_doc, 1)
    path = run.tmp / "b.json"
    path.write_text(json.dumps({"cards": [card()]}), encoding="utf-8")
    run("save", str(path), code=1)
    assert deck.load_cards(run.folder) == []
    import plan
    deck.save(run.folder, "plan", plan.record_gap_check(plan_doc, 0, {}, {}), 1)
    run("save", str(path))
    deck.save(run.folder, "plan", plan_doc, 1)  # an older course: cards, and a plan that was never gap checked
    run("save", str(path))
    stale = plan.record_gap_check(json.loads(json.dumps(plan_doc)), 0, {}, {})
    stale["paragraphs"][0]["ideas"][0]["gist"] = "changed"
    deck.save(run.folder, "plan", stale, 1)
    run("save", str(path), code=1)
    run("save", "--without-gap-check", str(path))


def _plan(run, gist="g"):
    doc = {"version": 1, "course": SLUG, "lesson": 1, "paragraphs": [
        {"id": "p16", "labels": [], "ideas": [{"id": "p16-a", "type": "claim", "sentences": [1], "gist": gist}]}]}
    deck.save(run.folder, "plan", doc, 1)


def _file(run, *cards):
    path = run.tmp / "c.json"
    path.write_text(json.dumps({"cards": list(cards)}), encoding="utf-8")
    return str(path)


def test_a_fresh_plan_of_a_checked_lesson_needs_its_gap_check_again(run):
    path = _file(run, card())
    run("save", path, code=1)  # no plan and no cards: nothing was ever gap checked
    run("save", "--without-gap-check", path)
    run("save", path)  # no plan, but the lesson has cards
    deck.write_json(run.folder / "gaps-1.json", {"add": [], "runs": []})
    _plan(run, "a later plan")
    run("save", path, code=1)


def test_an_idea_id_that_moved_to_other_text_gets_a_new_card(run):
    first = json.loads(run("save", "--without-gap-check", _file(run, card())))["added"]
    cards = deck.load_cards(run.folder)
    sentence = run.pack["works"][0]["paragraphs"][1]["sentences"][0]
    cards[0]["sources"][0].update(text=run.pack["works"][0]["paragraphs"][1]["text"], key=[sentence], lang="he", cite="c")
    deck.save_cards(run.folder, SLUG, cards)
    again = json.loads(run("save", "--without-gap-check", _file(run, card(question="q2"))))
    assert again["changed"] == first and not again["added"]
    cards = deck.load_cards(run.folder)  # check.py run writes the quote again after the change
    cards[0]["sources"][0].update(text=run.pack["works"][0]["paragraphs"][1]["text"], key=[sentence], lang="he", cite="c")
    deck.save_cards(run.folder, SLUG, cards)
    pack = deck.load(run.folder, "pack", 1)
    moved = pack["works"][0]["paragraphs"][1]
    moved.update(sentences=["משפט אחר לגמרי."], text="משפט אחר לגמרי.")
    deck.save(run.folder, "pack", pack, 1)
    third = json.loads(run("save", "--without-gap-check", _file(run, card(question="q3"))))
    assert len(third["added"]) == 1 and third["changed"] == []
