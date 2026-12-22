"""plan.py: the model lists ideas, code checks them and derives the card count."""
import copy
import json
import random
import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "anki"
sys.path.insert(0, str(ROOT / "src" / "scripts" / "anki"))

import deck  # noqa: E402
import plan  # noqa: E402

SLUG = "river-ethics"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def docs():
    return load("course.json"), load("pack.json"), load("plan.json")


def entry(doc, ident):
    return next(e for e in doc["paragraphs"] if e["id"] == ident)


@pytest.fixture
def course(tmp_path, monkeypatch):
    """A registry with the fixture course; returns (course folder, CLI arguments)."""
    for name in ("ACADEMIC_COURSES_DIR", "ACADEMIC_HOME", "ACADEMIC_TERM", "CLAUDE_PLUGIN_DATA"):
        monkeypatch.delenv(name, raising=False)
    home, data = tmp_path / "home", tmp_path / "data"
    term = home / ".academic-helper" / "terms" / "t1"
    folder = term / "anki" / SLUG
    folder.mkdir(parents=True)
    data.mkdir()
    (data / "home.json").write_text(json.dumps({"path": str(home)}), encoding="utf-8")
    (term / "term.json").write_text('{"term": "t1"}', encoding="utf-8")
    (term / f"{SLUG}.json").write_text(json.dumps({"slug": SLUG}), encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PLUGIN_DATA", "")
    for name, target in (("course.json", "course.json"), ("pack.json", "pack-1.json"), ("plan.json", "plan-1.json")):
        shutil.copy(FIX / name, folder / target)
    return folder, [SLUG, "--lesson", "1", "--data-dir", str(data), "--term", "t1"]


def test_fixture_plan_passes_and_lists_uncovered_sentences():
    course_map, pack, made = docs()
    problems, uncovered = plan.check(course_map, pack, made)
    assert problems == []
    assert uncovered == {"p14": [1], "e2": [1, 2], "l1": [1, 2, 4]}


def test_missing_and_unknown_paragraphs_fail():
    course_map, pack, made = docs()
    made["paragraphs"] = [e for e in made["paragraphs"] if e["id"] not in ("p16", "l1")]
    made["paragraphs"].append({"id": "p99", "labels": [], "ideas": [], "reason": "x"})
    problems, _ = plan.check(course_map, pack, made)
    assert any("p16" in p and "missing" in p for p in problems)
    assert any("l1" in p and "missing" in p for p in problems)
    assert any("p99" in p for p in problems)


def test_repeated_paragraph_or_idea_id_fails():
    course_map, pack, made = docs()
    made["paragraphs"].append(copy.deepcopy(entry(made, "p14")))
    problems, _ = plan.check(course_map, pack, made)
    assert any("p14" in p and "twice" in p for p in problems)
    assert any("p14.i1" in p and "twice" in p for p in problems)


def test_sentence_that_does_not_exist_fails():
    course_map, pack, made = docs()
    entry(made, "p16")["ideas"][0]["sentences"] = [4]
    problems, _ = plan.check(course_map, pack, made)
    assert any("p16.i1" in p and "4" in p for p in problems)


def test_type_outside_the_set_or_excluded_fails():
    course_map, pack, made = docs()
    entry(made, "p14")["ideas"][0]["type"] = "riddle"
    assert any("riddle" in p for p in plan.check(course_map, pack, made)[0])
    course_map, pack, made = docs()
    course_map["typeOverrides"] = {"exclude": ["premise"]}
    assert any("premise" in p and "p16.i1" in p for p in plan.check(course_map, pack, made)[0])


def test_link_must_point_from_the_lecture_to_a_reading_idea():
    course_map, pack, made = docs()
    entry(made, "l1")["ideas"][0]["link"] = "p16.i9"
    assert any("p16.i9" in p for p in plan.check(course_map, pack, made)[0])
    course_map, pack, made = docs()
    entry(made, "p14")["ideas"][0]["link"] = "p16.i2"
    assert any("p14.i1" in p for p in plan.check(course_map, pack, made)[0])


def test_skipped_paragraph_needs_reason():
    course_map, pack, made = docs()
    for reason in (None, "   "):
        broken = copy.deepcopy(made)
        item = entry(broken, "e2")
        item.pop("reason")
        if reason is not None:
            item["reason"] = reason
        problems, _ = plan.check(course_map, pack, broken)
        assert any("e2" in p and "reason" in p for p in problems)


def test_long_paragraph_is_not_capped():
    rng = random.Random(7)
    course_map, pack, made = docs()
    for _ in range(20):
        sentences, ideas = rng.randint(30, 300), rng.randint(25, 200)
        paragraph = pack["works"][0]["paragraphs"][1]
        paragraph["sentences"] = [f"משפט {i}." for i in range(sentences)]
        paragraph["text"] = " ".join(paragraph["sentences"])
        entry(made, "p16")["ideas"] = [
            {"id": f"p16.i{i}", "type": "claim", "sentences": [rng.randint(1, sentences)]} for i in range(ideas)]
        entry(made, "l1")["ideas"][0].pop("link", None)
        assert plan.check(course_map, pack, made)[0] == []
        counted = plan.counts(pack, made)
        assert dict(counted["paragraphs"])["p16"] == ideas
        assert counted["total"] == ideas + 3


def test_counts_and_days(course, capsys):
    _, args = course
    counted = plan.counts(*docs()[1:])
    assert counted["total"] == 5
    assert counted["layers"] == {"terms": 1, "text": 3, "lecture": 1}
    assert counted["types"] == {"term": 1, "premise": 1, "argument": 1, "objection": 1, "claim": 1}
    assert plan.days(0, 20) == 0 and plan.days(20, 20) == 1 and plan.days(21, 20) == 2
    assert plan.main(["show"] + args) == 0
    out = capsys.readouterr().out
    for text in ("p16", "מושג", "the lesson does not use it", "סה\"כ", "20"):
        assert text in out


def test_cli_check_and_show_refuse_a_bad_plan(course, capsys):
    folder, args = course
    assert plan.main(["check"] + args) == 0
    assert "p14" in capsys.readouterr().out
    made = load("plan.json")
    entry(made, "e2").pop("reason")
    (folder / "plan-1.json").write_text(json.dumps(made), encoding="utf-8")
    for command in ("check", "show"):
        assert plan.main([command] + args) == 1
    (folder / "plan-1.json").unlink()
    assert plan.main(["check"] + args) == 2


def lecture_of(rng):
    """A random transcript cut into topics that cover it."""
    sentences = [" ".join(f"מִלָּה{rng.randint(0, 99)}" for _ in range(rng.randint(1, 6))) + "."
                 for _ in range(rng.randint(4, 40))]
    cuts = sorted(rng.sample(range(1, len(sentences)), rng.randint(1, 3)))
    topics = []
    for number, (a, b) in enumerate(zip([0] + cuts, cuts + [len(sentences)]), 1):
        part = sentences[a:b]
        topics.append({"id": f"l{number}", "raw": " ".join(part), "text": " ".join(part), "sentences": part})
    return sentences, topics


def test_topics_cover_transcript():
    rng = random.Random(11)
    for _ in range(50):
        sentences, topics = lecture_of(rng)
        raw = "  \n".join(sentences)
        for lecture in ({"raw": raw, "topics": topics}, {"sentences": sentences, "topics": topics}):
            assert plan.topic_problems(lecture) == []
            for broken in (topics[1:], topics[:-1], topics[::-1], topics + [topics[0]]):
                assert plan.topic_problems(dict(lecture, topics=broken)), [t["id"] for t in broken]
    assert plan.topic_problems({"raw": "אחת שתיים", "topics": []})
    assert plan.topic_problems({"topics": topics})  # nothing to compare against


def test_cli_topics(course, capsys):
    folder, args = course
    assert plan.main(["topics"] + args) == 1  # the pack holds no whole transcript
    assert plan.main(["topics"] + args + ["--transcript", str(FIX / "transcript.txt")]) == 0
    pack = load("pack.json")
    pack["lecture"]["raw"] = (FIX / "transcript.txt").read_text(encoding="utf-8") + " עוד משפט."
    deck.save(folder, "pack", pack, lesson=1)
    capsys.readouterr()
    assert plan.main(["topics"] + args) == 1
    assert "l1" in capsys.readouterr().out
    pack["lecture"] = None
    deck.save(folder, "pack", pack, lesson=1)
    assert plan.main(["topics"] + args) == 0
