import ast
import io
import json
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "anki"
sys.path.insert(0, str(ROOT / "src" / "scripts" / "anki"))
sys.path.insert(0, str(ROOT / "src" / "scripts" / "courses"))

import collect  # noqa: E402
import courses  # noqa: E402
import deck  # noqa: E402

KEY, OTHER = "2030-01-07-1000", "2030-01-14-1000"


def line(text, x0=60, x1=370, y0=100, size=10.0, sups=()):
    return {"text": text, "x0": x0, "x1": x1, "y0": y0, "size": size, "sups": list(sups)}


def layout_of(*pages):
    """PDF pages built from (text, overrides) rows, one line pitch apart."""
    out = []
    for rows in pages:
        lines = []
        for i, row in enumerate(rows):
            text, extra = row if isinstance(row, tuple) else (row, {})
            lines.append(line(text, **dict({"y0": 100 + 13 * i}, **extra)))
        out.append({"lines": lines})
    return out


def texts(result):
    return [p["text"] for p in result["paragraphs"]]


def squash(value):
    return "".join(value.split())


def test_run_together_paragraphs_split():
    pages = {7: "# Printed page 3\n\nthe first paragraph goes on and on\nand it ends here.\n"
                "It is a new thought that begins\nright after it.\n"}
    layout = layout_of(["the first paragraph goes on and on", "and it ends here.",
                        ("It is a new thought that begins", {"x0": 69}), "right after it."])
    result = collect.rebuild(pages, layout, "w1")
    assert texts(result) == ["the first paragraph goes on and on and it ends here.",
                             "It is a new thought that begins right after it."]
    assert result["uncertain"] == []
    assert [p["page"] for p in result["paragraphs"]] == ["3", "3"]


def test_a_page_in_smaller_type_still_continues_the_paragraph():
    pages = {1: "# Printed page 1\nthe first page has a paragraph that\n", 2: "# Printed page 2\nruns on to the second page.\n"}
    layout = layout_of([("the first page has a paragraph that", {"size": 9.9})],
                       [("Head", {"y0": 40}), ("runs on to the second page.", {"size": 10.9, "y0": 80}),
                        ("x", {"size": 10.9, "y0": 93}), ("y", {"size": 10.9, "y0": 106})])
    assert len(collect.rebuild(pages, layout, "w1")["paragraphs"]) == 1


def test_a_skewed_page_does_not_break_paragraphs():
    rows = ["the scan leans a little to one side and", "every line starts further right than the one",
            "above it, so that in the end the last lines.", "Seem to be indented although they are not",
            "at all and they go on like this for a while", "until the page is over and done with.",
            "A real new paragraph is set in from its", "neighbours and it is still found."]
    layout = layout_of([(r, {"x0": 60 + 1.6 * i + (10 if r.startswith("A real") else 0)}) for i, r in enumerate(rows)])
    result = collect.rebuild({1: "\n".join(rows)}, layout, "w1")
    assert [t.split()[0] for t in texts(result)] == ["the", "A"]


def test_no_break_inside_a_sentence():
    rows = ["causes and effects which aim at the", "great purpose of the whole.",
            "If nature has this law then the brain,", "and all the rest follow it."]
    layout = layout_of([(rows[0], {"size": 11.5}), (rows[1], {"size": 10.0}), (rows[2], {"x0": 70, "size": 11.5}),
                        (rows[3], {"size": 10.0})])
    result = collect.rebuild({1: "\n".join(rows)}, layout, "w1")
    assert texts(result) == [" ".join(rows[:2]), " ".join(rows[2:])]
    blank = collect.rebuild({1: "it goes on and\n\nThen it stops.\n"}, None, "w1")
    assert [u["para"] for u in blank["uncertain"]] == [blank["paragraphs"][1]["id"]]  # never silent


def note(text, y0, x0=60):
    return (text, {"y0": y0, "x0": x0, "size": 8.0})


def test_footnotes_leave_the_body_which_joins_across_them():
    first = ["the soul was, as far as its", "nature goes, a thing that", "has limits of its own and"]
    second = ["inner being is concerned, bound.", "So much for that."]
    pages = {1: "# Printed page 1\n" + "\n".join(first) + "\n*\n\nSee the other letter.\n\n1\n\n"
                "Probably an old source.\n\n1\n", 2: "# Printed page 2\n" + "\n".join(second) + "\n"}
    layout = layout_of(first + [note("* See the other letter.", 500), note("1 ", 514),
                                note("Probably an old source.", 515, 80)], second)
    result = collect.rebuild(pages, layout, "w1")
    assert texts(result) == [" ".join(first + second)]
    assert [(page, text) for _, page, text in result["footnotes"]] == [
        ("1", "*"), ("1", "See the other letter."), ("1", "1"), ("1", "Probably an old source.")]


def test_a_note_run_into_the_last_body_line_is_cut_off():
    pages = {1: "the first line of the page sets the scene and\nit is a longing for the good, our selfSee the eighth letter.\n", 2: "determination and no more.\n"}
    layout = layout_of(["the first line of the page sets the scene and", "it is a longing for the good, our self-", note("See the eighth letter.", 500)],
                       ["determination and no more."])
    result = collect.rebuild(pages, layout, "w1")
    assert texts(result)[0].endswith("sets the scene and it is a longing for the good, our self-determination and no more.")
    assert [text for *_, text in result["footnotes"]] == ["See the eighth letter."]
    assert result["paragraphs"][0]["repairs"][0]["to"] == "self-"


def test_without_pdf_a_possible_footnote_is_asked_about_not_removed():
    pages = {1: "The body ends here and\n*\n\nSee the other letter.\n"}
    result = collect.rebuild(pages, None, "w1")
    assert "See the other letter." in " ".join(texts(result)) and not result["footnotes"]
    assert any("footnote" in u["why"] for u in result["uncertain"])


def test_footnote_numbers_go_only_with_evidence():
    rows = ["This truth is uncommonly important.51", "Such is the origin of a pleasure.11",
            "It needs no support any further.*", "Room 51 stays. It is no mark"]
    marked = layout_of([(rows[0], {"sups": [["important.", "51"]]}), (rows[1], {"sups": [["pleasure.", "11"]]}),
                        rows[2], note("See the other letter.", 500)])
    result = collect.rebuild({1: "\n".join(rows[:3]) + "\nSee the other letter.\n"}, marked, "w1")
    assert " ".join(texts(result)) == ("This truth is uncommonly important. Such is the origin of a pleasure. "
                                       "It needs no support any further.")
    assert len(result["paragraphs"][0]["repairs"]) == 3
    # a number that is not glued to the sentence is text; a footnote sign is always removed
    bare = collect.rebuild({1: rows[3]}, layout_of([rows[3]]), "w1")
    assert texts(bare) == [rows[3]]


def test_without_pdf_every_possible_break_is_listed():
    pages = {7: "# Printed page 3\nthe first paragraph goes on and on and on\nand it ends right at the margin here.\n"
                "It may or may not be a new paragraph here\nshort.\nThis one follows a short line of text too.\n"}
    result = collect.rebuild(pages, None, "w1")
    assert len(result["paragraphs"]) == 2
    first, second = result["paragraphs"]
    assert {(u["para"], u.get("sentence")) for u in result["uncertain"]} == {(first["id"], 2), (second["id"], None)}


def test_paragraph_across_pages():
    pages = {22: "# Printed page 22\n\nRunning head\nWhat follows from this? That the pleasure is to\nbe ascribed to our\n22\n",
             23: "# Printed page 23\n\nOn sentiments\ninability. Nothing but beauty!\n"}
    heads = [["Running head", "x"], ["On sentiments", "y"]]
    layout = layout_of(["Running head", "What follows from this? That the pleasure is to", "be ascribed to our"],
                       ["On sentiments", "inability. Nothing but beauty!"], *heads, *heads)
    result = collect.rebuild(pages, layout, "w1")
    assert texts(result)[-1].endswith("be ascribed to our inability. Nothing but beauty!")
    assert result["paragraphs"][-1]["page"] == "22-23"


def test_reversed_spread_unmarked_page_and_untrusted_marker():
    pages = json.loads((FIXTURES / "pages.json").read_text(encoding="utf-8"))
    result = collect.rebuild({int(k): v for k, v in pages.items()}, None, "w1")
    by_text = {p["text"][:12]: p["page"] for p in result["paragraphs"]}
    first = result["paragraphs"][0]  # page 14 is read before page 15, and the possible break is asked about
    assert first["text"].startswith("תַּלְמוֹר") and first["page"] == "14-15"
    assert {"para": first["id"], "sentence": 3} in [{k: u.get(k) for k in ("para", "sentence")}
                                                    for u in result["uncertain"]]
    assert by_text["A duty of th"] is None
    assert [p["page"] for p in result["paragraphs"] if "מי שמקבל מן" in p["text"]] == [None]  # spans an unmarked page
    assert collect.rebuild({5: pages["5"]}, None, "w1")["paragraphs"][0]["page"] == "16"
    untrusted = collect.rebuild({5: pages["5"]}, None, "w1", untrusted=[5])
    assert {p["page"] for p in untrusted["paragraphs"]} == {None}


def test_marker_inside_a_line_is_text_not_a_page():
    result = collect.rebuild({1: "see [עמ' 12] there and עמ' 13 too.\n"}, None, "w1")
    assert result["paragraphs"][0]["page"] is None
    assert "[עמ' 12]" in result["paragraphs"][0]["text"]


def test_proven_repairs_are_made_and_listed():
    pages = {1: "it is also a wellestablished truth, an all-toocomplicated one, about beauty.Q Yes.\n"}
    layout = layout_of(["it is also a well-", "established truth, an all-too-",
                        ("complicated one, about beauty.Q Yes.", {"sups": [["beauty.", "Q"]]}),
                        "A well-established thing."])
    pages = {1: "it is also a wellestablished\ntruth, an all-toocomplicated\none, about beauty.Q Yes.\n"}
    result = collect.rebuild(pages, layout, "w1")
    text = texts(result)[0]
    assert "well-established truth" in text and "all-too-complicated" in text and "beauty. Yes." in text
    assert {r["from"] for r in result["paragraphs"][0]["repairs"]} == {"wellestablished", "all-toocomplicated", "beauty.Q"}


def test_unproven_repair_is_refused():
    pages = {1: "a wellestablished truth and a self-\ninterest.\n"}
    layout = layout_of(["a well-", "established truth and a self-", "interest."])
    result = collect.rebuild(pages, layout, "w1")
    assert texts(result) == ["a wellestablished truth and a self-interest."]
    assert not result["paragraphs"][0].get("repairs")


def test_property_paragraphs_equal_page_text():
    rng = random.Random(7)
    words = ["river", "bank", "duty", "tide,", "water.", "Why?", "Then", "שָׁלוֹם", "חוב.", "ו-או", "x-", "–", "[9]"]
    for _ in range(300):
        pages, layout_rows = {}, []
        for number in range(1, rng.randint(2, 5)):
            rows = [" ".join(rng.choice(words) for _ in range(rng.randint(1, 9))) for _ in range(rng.randint(1, 8))]
            marked = rng.random() < 0.7
            body = "".join(r + ("\n\n" if rng.random() < 0.15 else "\n") for r in rows)
            pages[number] = (f"# Printed page {number}\n" if marked else "") + body
            layout_rows.append([(r, {"x0": 69 if rng.random() < 0.2 else 60}) for r in rows])
        layout = layout_of(*layout_rows) if rng.random() < 0.5 else None
        result = collect.rebuild(pages, layout, "w1")
        expected = "".join(l for n in sorted(pages) for l in pages[n].splitlines()
                           if not l.startswith("# Printed page") and (n, l.strip()) not in result["removed"])
        got = "".join(texts(result))
        for paragraph in result["paragraphs"]:
            for repair in paragraph.get("repairs", []):
                got = got.replace(repair["to"], repair["from"], 1)
            assert squash("".join(paragraph["sentences"])) == squash(paragraph["text"])
        assert squash(got) == squash(expected)
        assert len({p["id"] for p in result["paragraphs"]}) == len(result["paragraphs"])


def test_cleaner_drops_only_listed_words():
    assert collect.clean_sentence("אז היום אנחנו אה ממשיכים, אמ, עם תל מור.", [{"wrong": "תל מור", "right": "תלמור"}]) \
        == "היום אנחנו ממשיכים, עם תלמור."
    assert collect.clean_sentence("מה מה חייב לאט לאט בסעיף א של של החוק?") == "מה חייב לאט לאט בסעיף א של החוק?"
    assert collect.clean_sentence("ואתל מור א אמר", [{"wrong": "תל מור", "right": "תלמור"}]) == "ואתל מור אמר"


def test_topics_from_start_numbers():
    raw = (FIXTURES / "transcript.txt").read_text(encoding="utf-8").strip()
    lecture = collect.build_lecture(KEY, raw, [{"wrong": "תל מור", "right": "תלמור"}])
    pack = json.loads((FIXTURES / "pack.json").read_text(encoding="utf-8"))
    assert lecture["sentences"] == pack["lecture"]["topics"][0]["sentences"]
    topics = collect.topics_from_starts(lecture, [1, 3], [{"wrong": "תל מור", "right": "תלמור"}])
    assert [t["id"] for t in topics] == ["l1", "l2"]
    assert " ".join(t["raw"] for t in topics) == raw
    assert topics[1]["sentences"] == lecture["sentences"][2:]
    with pytest.raises(deck.DeckError):
        collect.topics_from_starts(lecture, [2], [{"wrong": "תל מור", "right": "תלמור"}])


def test_read_page_range_asks_only_for_those_pages():
    seen = []

    def run(cmd, **kwargs):
        seen.append(cmd[cmd.index("--pages") + 1])
        reply = {"items": [{"pages": [{"pageNum": 4, "content": "four"}], "next": None}]}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(reply), "")

    assert courses.read_page_range("book-1", "4", runner=run) == {4: "four"}
    assert seen == ["4"]


@pytest.fixture
def course(tmp_path, monkeypatch):
    registry = tmp_path / "terms" / "t1"
    folder = registry / "anki" / "river-ethics"
    folder.mkdir(parents=True)
    shutil.copy(FIXTURES / "course.json", folder / "course.json")
    (registry / "river-ethics.json").write_text(json.dumps(
        {"slug": "river-ethics", "lessons": [{"lesson_key": KEY}, {"lesson_key": "2030-02-01-0900"}]}), encoding="utf-8")
    for key in (KEY, OTHER):
        lesson = registry / "lessons" / "river-ethics" / key
        lesson.mkdir(parents=True)
        text = (FIXTURES / "transcript.txt").read_text(encoding="utf-8")
        (lesson / "transcript.txt").write_text(text if key == KEY else text.replace("ליד נהר", "ליד ים"), encoding="utf-8")
    monkeypatch.setenv("ACADEMIC_COURSES_DIR", str(tmp_path / "terms"))
    pages = json.loads((FIXTURES / "pages.json").read_text(encoding="utf-8"))
    pages["6"] = "[עמ' 17]\nEXCLUDED PAGE.\n"
    asked = []

    def run(cmd, **kwargs):
        asked.append(cmd[cmd.index("--pages") + 1])
        reply = {"items": [{"pages": [{"pageNum": int(k), "content": v} for k, v in pages.items()], "next": None}]}
        return subprocess.CompletedProcess(cmd, 0, json.dumps(reply), "")

    return {"folder": folder, "registry": registry, "runner": run, "pages": pages, "asked": asked,
            "project": str(tmp_path)}


def cli(course, capsys, *args):
    code = collect.main(list(args) + ["--term", "t1", "--project-dir", course["project"]], runner=course["runner"])
    out = capsys.readouterr()
    assert code == 0, out.err
    return json.loads(out.out)


def test_lesson_writes_a_valid_pack_and_status_follows(course, capsys):
    before = cli(course, capsys, "status", "river-ethics")
    assert before["lessons"][0]["state"] == "ready" and not before["lessons"][0]["collected"]
    assert before["newRecordings"] == ["2030-02-01-0900"]

    report = cli(course, capsys, "lesson", "river-ethics", "--lesson", "1")
    pack = deck.load(course["folder"], "pack", 1)
    assert deck.pack_index(pack)
    assert pack["lecture"]["raw"] and pack["lecture"]["sentences"] and pack["lecture"]["topics"] == []
    assert [u["sentence"] for u in pack["lecture"]["unclear"]] == [2]
    assert "EXCLUDED" not in json.dumps(pack, ensure_ascii=False)
    assert report["paragraphs"] == {"w1": len(pack["works"][0]["paragraphs"])}
    assert cli(course, capsys, "status", "river-ethics")["lessons"][0]["state"] == "ready"

    course["pages"]["5"] += "A new line.\n"
    assert cli(course, capsys, "status", "river-ethics")["lessons"][0]["state"] == "changed"
    (course["registry"] / "lessons" / "river-ethics" / KEY / "transcript.txt").unlink()
    assert cli(course, capsys, "status", "river-ethics")["lessons"][0]["state"] == "missing"


def test_a_yes_or_no_on_a_break_is_kept(course, capsys):
    cli(course, capsys, "lesson", "river-ethics", "--lesson", "1")
    first = deck.load(course["folder"], "pack", 1)
    entry = first["uncertainBreaks"][0]
    ref = f"{entry['para']}:{entry['sentence']}" if "sentence" in entry else entry["para"]
    flag = "--split" if "sentence" in entry else "--join"
    cli(course, capsys, "lesson", "river-ethics", "--lesson", "1", flag, ref)
    second = deck.load(course["folder"], "pack", 1)
    delta = 1 if flag == "--split" else -1
    assert len(second["works"][0]["paragraphs"]) == len(first["works"][0]["paragraphs"]) + delta
    cli(course, capsys, "lesson", "river-ethics", "--lesson", "1")
    assert deck.load(course["folder"], "pack", 1) == second


def test_real_pdf_layout(tmp_path):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    page = doc.new_page()
    for i, (x, text) in enumerate([(60, "one paragraph that goes on"), (60, "and ends here."), (72, "Another starts."),
                                   (60, "It goes on too.")]):
        page.insert_text((x, 100 + 13 * i), text, fontsize=10)
    doc.save(str(tmp_path / "a.pdf"))
    layout = collect.read_pdf_layout(tmp_path / "a.pdf")
    assert [l["text"] for l in layout[0]["lines"]][2] == "Another starts."
    result = collect.rebuild({1: "one paragraph that goes on\nand ends here.\nAnother starts.\nIt goes on too.\n"},
                             layout, "w1")
    assert len(result["paragraphs"]) == 2


def test_script_parses_as_python_39():
    ast.parse((ROOT / "src/scripts/anki/collect.py").read_text(encoding="utf-8"), feature_version=(3, 9))


def test_sentences_and_topics_commands(course, capsys, tmp_path, monkeypatch):
    args = ["river-ethics", "--lesson", "1", "--term", "t1"]
    cli(course, capsys, "lesson", "river-ethics", "--lesson", "1")
    sentences = deck.load(course["folder"], "pack", 1)["lecture"]["sentences"]
    assert collect.main(["sentences"] + args) == 0
    assert capsys.readouterr().out.splitlines() == [f"{n}\t{s}" for n, s in enumerate(sentences, 1)]
    out = tmp_path / "s.tsv"
    assert collect.main(["sentences"] + args + ["--out", str(out)]) == 0
    assert capsys.readouterr().out == "" and out.read_text(encoding="utf-8").startswith("1\t")

    starts = tmp_path / "starts.json"
    starts.write_text(json.dumps([{"start": 1, "title": "מקור"}, {"start": 3, "title": "תשובה"}]), encoding="utf-8")
    assert collect.main(["topics"] + args + ["--starts", str(starts)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [(t["id"], t["title"], t["start"]) for t in report["topics"]] == [("l1", "מקור", 1), ("l2", "תשובה", 3)]
    assert all(t["words"] > 0 for t in report["topics"]) and len(report["notes"]) == 2
    saved = deck.path_for(course["folder"], "pack", 1).read_bytes()
    assert [t["title"] for t in deck.load(course["folder"], "pack", 1)["lecture"]["topics"]] == ["מקור", "תשובה"]

    for bad in ("not json", "{}", "[]", '[{"start": 1}]', '[{"start": 1, "title": " "}]',
                '[{"start": 2, "title": "a"}]', '[{"start": true, "title": "a"}]', '[{"start": "1", "title": "a"}]'):
        monkeypatch.setattr(sys, "stdin", io.StringIO(bad))
        assert collect.main(["topics"] + args + ["--starts", "-"]) == 2, bad
        assert capsys.readouterr().err.startswith("error: "), bad
    assert collect.main(["topics"] + args + ["--starts", str(tmp_path / "none.json")]) == 2
    assert deck.path_for(course["folder"], "pack", 1).read_bytes() == saved


def test_footnote_marks_are_removed():
    text = ("The orchard is open.¹² It has no gate^{3} at all $^{4}$ and no wall[\\^5] either•. "
            "**Bold** words<sup>6</sup> stay.[7](../Text/notes.xhtml#n7) See [the map](../Text/map.xhtml) on p.12 here.")
    out = collect.rebuild({1: text}, None, "w1")["paragraphs"][0]
    assert out["text"] == ("The orchard is open. It has no gate at all and no wall either. "
                           "Bold words stay. See the map on p.12 here.")
    assert out["sentences"][0] == "The orchard is open."
    assert {r["why"] for r in out["repairs"]} == {"footnote mark, link or markup"}
    he = collect.rebuild({1: "הבוסתן פתוח.3 אין בו שער12 כלל, וראו עמ'12 ושנת 1950 וסעיף 2."}, None, "w1")
    assert he["paragraphs"][0]["text"] == "הבוסתן פתוח. אין בו שער כלל, וראו עמ'12 ושנת 1950 וסעיף 2."
    only_marks = collect.rebuild({1: "**\n\nThe orchard is open."}, None, "w1")["paragraphs"]
    assert [p["text"] for p in only_marks] == ["The orchard is open."]


def test_words_broken_at_a_line_end_are_joined():
    pages = {1: "The orchard is beauti\u00ad\nful and the gar- den is a garden, pre- and post-war."}
    out = collect.rebuild(pages, None, "w1")["paragraphs"][0]
    assert out["text"] == "The orchard is beautiful and the garden is a garden, pre- and post-war."


def test_stephanus_numbers_move_to_the_citation():
    pages = {1: "We began by asking.\n\nAnd she said [201] that love lacks. It lacks beauty [202a] too.\n\n"
                "So it goes on."}
    result = collect.rebuild(pages, None, "w1", stephanus=True)
    assert [p["text"] for p in result["paragraphs"]] == [
        "We began by asking.", "And she said that love lacks. It lacks beauty too.", "So it goes on."]
    assert [p["page"] for p in result["paragraphs"]] == [None, "200-202a", "202a"]
    pack = {"version": 1, "course": "c", "lesson": 1, "works": [
        {"id": "w1", "title": "t", "language": "en", "cite": {"style": "stephanus", "text": "t"},
         "paragraphs": result["paragraphs"]}]}
    assert deck.validate(pack, "pack") == []


def test_text_fixes_survive_a_new_gather(course, capsys):
    cli(course, capsys, "lesson", "river-ethics", "--lesson", "1")
    first = deck.load(course["folder"], "pack", 1)
    para = first["works"][0]["paragraphs"][0]
    sentence = para["sentences"][0]
    wrong = sentence.split()[0]
    fix = {"para": para["id"], "sentence": 1, "wrong": wrong, "right": wrong + " ממש", "was": sentence}
    deck.write_json(course["folder"] / "text-fixes-1.json", {"version": 1, "fixes": [fix]})
    for _ in range(2):  # every later gather applies it, once
        report = cli(course, capsys, "lesson", "river-ethics", "--lesson", "1")
        again = deck.load(course["folder"], "pack", 1)["works"][0]["paragraphs"][0]
        assert again["sentences"][0] == sentence.replace(wrong, wrong + " ממש", 1)
        assert again["sentences"][0] in again["text"]
        assert report["textFixes"] == {"applied": 1, "notApplied": []}
    fix.update(wrong="no such words", was="no such sentence")
    deck.write_json(course["folder"] / "text-fixes-1.json", {"version": 1, "fixes": [fix]})
    report = cli(course, capsys, "lesson", "river-ethics", "--lesson", "1")
    assert report["textFixes"]["applied"] == 0 and len(report["textFixes"]["notApplied"]) == 1
