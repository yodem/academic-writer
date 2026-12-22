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


def _ranked(made):
    ideas = [idea for e in made["paragraphs"] for idea in e["ideas"]]
    for n, idea in enumerate(ideas):
        idea["main"] = n % 2 == 0
    return ideas


def test_counts_at_both_depths():
    course_map, pack, made = docs()
    ideas = _ranked(made)
    assert deck.validate(made, "plan") == []
    main = (len(ideas) + 1) // 2
    assert plan.counts(pack, made, "main")["total"] == main
    assert plan.counts(pack, made, "full")["total"] == len(ideas)
    text = plan.render(course_map, pack, made)
    assert f"עיקרי: {main}" in text and f"מלא: {len(ideas)}" in text
    assert deck.validate(dict(course_map, depth="main"), "course") == []
    assert deck.validate(dict(course_map, depth="some"), "course")


def test_show_without_a_lesson_sums_the_course(course, capsys):
    folder, args = course
    assert plan.main(["show", SLUG] + args[3:]) == 0
    out = capsys.readouterr().out
    total = plan.counts(load("pack.json"), load("plan.json"), "full")["total"]
    assert f"מלא: {total}" in out


def test_missing_points_are_added_to_the_plan(course, capsys, tmp_path):
    folder, args = course
    found = {"add": [{"para": "p16", "type": "claim", "sentences": [1], "gist": "g", "why": "w", "weight": "must"},
                     {"para": "p16", "type": "claim", "sentences": [1], "gist": "h", "why": "w", "weight": "good"},
                     {"para": "nope", "type": "claim", "sentences": [1], "gist": "i", "weight": "must"}],
             "lesson_for_planner": ["a rule"]}
    path = tmp_path / "gaps.json"
    path.write_text(json.dumps(found), encoding="utf-8")
    before = plan.counts(load("pack.json"), load("plan.json"), "full")["total"]
    assert plan.main(["add", *args, str(path)]) == 0
    made = deck.load(folder, "plan", 1)
    added = [i for i in entry(made, "p16")["ideas"] if i.get("gist") in ("g", "h")]
    assert [i["main"] for i in added] == [True, False] and len({i["id"] for i in added}) == 2
    assert plan.counts(load("pack.json"), made, "full")["total"] == before + 2
    assert deck._read(folder / "gaps-1.json")["add"][0]["gist"] == "g"
    assert "nope" in capsys.readouterr().out
    assert plan.main(["add", *args, str(path)]) == 0  # a second time adds nothing
    assert plan.counts(load("pack.json"), deck.load(folder, "plan", 1), "full")["total"] == before + 2


def _empty(made, ident, **why):
    """Take the ideas of one paragraph away and say why instead."""
    found = entry(made, ident)
    found.pop("reason", None)
    found.update(ideas=[], **why)
    for idea in (i for e in made["paragraphs"] for i in e["ideas"]):
        idea.pop("link", None)  # a lecture idea may have pointed at one of them
    return found


def _fine(course_map, pack, made, others=None):
    return plan.check(course_map, pack, made, others)[0]


def test_an_entry_without_ideas_says_what_kind_it_is():
    course_map, pack, made = docs()
    named = entry(made, "p14")["ideas"][0]["id"]
    for why in ({"kind": "side"}, {"kind": "example"}, {"kind": "apparatus"}, {"kind": "heading"},
                {"kind": "covered", "by": [named]}):
        _empty(made, "p16", **why)
        made["paragraphs"] = [e for e in made["paragraphs"]]
        assert deck.validate(made, "plan") == []
        assert not [p for p in _fine(course_map, pack, made) if p.startswith("p16")], why
    for why in ({"kind": "covered"}, {"kind": "covered", "by": ["no-such-idea"]}, {"kind": "covered", "by": ["9:x"]}, {}):
        found = _empty(made, "p16", **why)
        found.pop("by", None) if "by" not in why else None
        found.pop("kind", None) if "kind" not in why else None
        assert [p for p in _fine(course_map, pack, made) if p.startswith("p16")], why
    other = dict(made, lesson=2, paragraphs=[{"id": "x", "labels": [], "ideas": [
        {"id": "x-a", "type": "claim", "sentences": [1], "gist": "g"}]}])
    _empty(made, "p16", kind="covered", by=["2:x-a"])
    assert not [p for p in _fine(course_map, pack, made, {2: other}) if p.startswith("p16")]


def test_an_old_plan_with_a_free_reason_loads_and_is_reported(course, capsys):
    folder, args = course
    made = deck.load(folder, "plan", 1)
    _empty(made, "p16", reason="a free text reason")
    deck.save(folder, "plan", made, 1)
    assert plan.main(["check", *args]) == 0
    assert "p16: an old reason" in capsys.readouterr().out


def test_gaps_lists_every_claim_of_coverage_and_every_unused_sentence(course, tmp_path, capsys):
    folder, args = course
    made = deck.load(folder, "plan", 1)
    named = entry(made, "p14")["ideas"][0]
    _empty(made, "p16", kind="covered", by=[named["id"]])
    deck.save(folder, "plan", made, 1)
    out = tmp_path / "gaps.txt"
    assert plan.main(["gaps", *args, "--out", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    pack = load("pack.json")
    covered = text.split("=== covered p16", 1)[1].split("\n===", 1)[0]
    assert named["gist"] in covered and pack["works"][0]["paragraphs"][1]["sentences"][0] in covered
    unused = text.split("=== unused p14", 1)[1].split("\n===", 1)[0]  # it has one idea, on sentence 2 only
    assert named["gist"] in unused and pack["works"][0]["paragraphs"][0]["sentences"][0] in unused


def test_the_gap_check_is_recorded_with_its_causes(course, tmp_path, capsys):
    folder, args = course
    made = deck.load(folder, "plan", 1)
    named = entry(made, "p14")["ideas"][0]["id"]
    _empty(made, "p16", kind="covered", by=[named])
    deck.save(folder, "plan", made, 1)
    assert not plan.gap_checked(deck.load(folder, "plan", 1))
    point = {"type": "claim", "sentences": [1], "why": "w", "weight": "must"}
    path = tmp_path / "gaps.json"
    path.write_text(json.dumps({"add": [dict(point, para="p16", gist="g"), dict(point, para="p14", gist="h")]}),
                    encoding="utf-8")
    assert plan.main(["add", *args, str(path)]) == 0
    made = deck.load(folder, "plan", 1)
    assert plan.gap_checked(made) and made["gapCheck"]["added"] == 2
    assert made["gapCheck"]["causes"] == {"covered-wrongly": 1, "second-point": 1}
    assert made["gapCheck"]["sources"] == {"reading": 2}
    run = deck._read(folder / "gaps-1.json")["runs"][-1]
    assert run["causes"] == made["gapCheck"]["causes"] and run["ideas"] > 0
    entry(made, "p14")["ideas"][0]["gist"] = "changed"
    assert not plan.gap_checked(made)


def test_a_left_out_point_can_be_taken_into_the_main_depth(course, tmp_path):
    folder, args = course
    made = deck.load(folder, "plan", 1)
    idea = entry(made, "p14")["ideas"][0]
    idea["main"] = False
    deck.save(folder, "plan", made, 1)
    path = tmp_path / "gaps.json"
    path.write_text(json.dumps({"add": [{"idea": idea["id"]}]}), encoding="utf-8")
    assert plan.main(["add", *args, str(path)]) == 0
    made = deck.load(folder, "plan", 1)
    assert entry(made, "p14")["ideas"][0]["main"] is True
    assert made["gapCheck"]["causes"] == {"left-out-of-main": 1}


def test_sentences_that_are_no_list_are_skipped(course, capsys, tmp_path):
    _, args = course
    path = tmp_path / "gaps.json"
    path.write_text(json.dumps({"add": [{"para": "p16", "type": "claim", "sentences": 2, "gist": "g"}]}),
                    encoding="utf-8")
    assert plan.main(["add", *args, str(path)]) == 0
    assert "p16: no such paragraph" in capsys.readouterr().out


def test_show_reports_a_stale_lesson(course, capsys):
    folder, args = course
    made = deck.load(folder, "plan", 1)
    made["paragraphs"] = [e for e in made["paragraphs"] if e["id"] != "p16"]
    deck.save(folder, "plan", made, 1)
    assert plan.main(["show", SLUG, *args[3:]]) == 1
    assert "p16: missing from the plan" in capsys.readouterr().out
