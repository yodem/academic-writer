"""The planted-errors eval of the reviewers: its articles, its grader, and the check of a finished run."""
import copy
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "evals" / "review-comments"
FIXTURE = EVAL / "fixture"
GRADER = ROOT / "evals" / "graders" / "review_comments.py"
CHECK = ROOT / "tests" / "check_review_run.py"
FLOORS = ["--max-wrong-share", "0.34", "--min-recall", "0.5", "--min-book-recall", "0.5"]
sys.path.insert(0, str(GRADER.parent))
import review_comments as grader  # noqa: E402

EXPECTED = json.loads((FIXTURE / "expected.json").read_text(encoding="utf-8"))
CONTRACT = json.loads((ROOT / grader.CONTRACT).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- the articles and the answer key

def faults(expected, folder=FIXTURE):
    return grader.check_expected(expected, folder, CONTRACT)


def test_every_planted_and_trap_quote_stands_once_and_none_overlap():
    assert faults(EXPECTED) == []


def test_the_answer_key_has_the_planned_numbers():
    planted, book, clean = (EXPECTED["articles"][n] for n in ("planted", "book", "clean"))
    owners = [e["reviewer"] for e in planted["errors"]]
    assert {r: owners.count(r) for r in set(owners)} == {"logic": 9, "flow": 5, "hebrew": 5, "grammar": 6, "proofread": 5}
    assert sum(e["reviewer"] == "logic" and len(e["quotes"]) == 2 for e in planted["errors"]) >= 3
    assert len(planted["traps"]) >= 8 and len(book["errors"]) == 6
    assert not clean["errors"] and not clean["traps"]
    chapters = [grader.plain((FIXTURE / f).read_text(encoding="utf-8")) for f in book["files"]]
    for error in book["errors"]:  # nothing to see inside one chapter, except the promise
        homes = {i for q in error["quotes"] for i, text in enumerate(chapters) if q in text}
        assert len(homes) == len(error["quotes"]), error["id"]
    for name, low, high in [("planted.md", 1800, 2500), ("clean.md", 1800, 2500)] + [(f, 600, 900) for f in book["files"]]:
        assert low <= len((FIXTURE / name).read_text(encoding="utf-8").split()) <= high, name


@pytest.fixture
def key(tmp_path):
    folder = tmp_path / "fixture"
    shutil.copytree(FIXTURE, folder)
    return folder


def rewrite(path, old, new):
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def test_a_corrected_planted_error_is_reported(key):
    rewrite(key / "planted.md", "בעט כתיבת הרומן", "בעת כתיבת הרומן")
    assert any("P1" in f and "0 times" in f for f in faults(EXPECTED, key))


def test_a_missing_trap_is_reported(key):
    rewrite(key / "planted.md", "על מנת להבין את תפקידו", "כדי להבין את תפקידו")
    assert any("T7" in f and "0 times" in f for f in faults(EXPECTED, key))


def test_overlapping_planted_quotes_are_reported():
    expected = copy.deepcopy(EXPECTED)
    errors = {e["id"]: e for e in expected["articles"]["planted"]["errors"]}
    errors["P1"]["quotes"] = ["בעט כתיבת הרומן התפרנס"]
    errors["G2"]["quotes"] = ["כתיבת הרומן התפרנס מהוראה"]
    assert any("P1" in f and "G2" in f and "overlap" in f for f in faults(expected))


def test_a_category_outside_the_contract_is_reported():
    expected = copy.deepcopy(EXPECTED)
    expected["articles"]["planted"]["errors"][0]["accept"].append("logic/bad-vibes")
    assert any("logic/bad-vibes" in f for f in faults(expected))


# ---------------------------------------------------------------- the grader

def comment(cid, reviewer, category, quote, **more):
    return dict({"id": cid, "reviewer": reviewer, "kind": "problem", "category": category, "quote": quote,
                 "prefix": "", "suffix": "", "body": "הערה", "verdict": "kept"}, **more)


def perfect():
    """A run that finds every planted error and says nothing else."""
    articles = {}
    for name, article in EXPECTED["articles"].items():
        articles[name] = {"comments": []}
        for error in article["errors"]:
            pair = next(p for p in error["accept"] if p.startswith(error["reviewer"] + "/"))
            articles[name]["comments"].append(comment("c-" + error["id"], error["reviewer"], pair.split("/")[1], error["quotes"][-1]))
    return {"v": 1, "files": grader.used_files(ROOT, EXPECTED, FIXTURE), "articles": articles}


def grade(tmp_path, run, floors=FLOORS):
    path = tmp_path / "last-run.json"
    path.write_text(run if isinstance(run, str) else json.dumps(run, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([sys.executable, str(GRADER), str(path), str(FIXTURE / "expected.json")] + floors, capture_output=True, encoding="utf-8")
    return done.returncode, json.loads(done.stdout) if done.stdout else None, done.stderr


def test_a_perfect_run_passes(tmp_path):
    code, out, err = grade(tmp_path, perfect(), ["--max-wrong-share", "0", "--min-recall", "1", "--min-book-recall", "1"])
    assert (code, err) == (0, "")
    assert out["reviewers"]["logic"]["recall"] == {"before": 1.0, "after": 1.0, "planted": 9, "missed": []}
    assert out["books"]["book"]["planted"] == 6


def test_a_run_with_no_comments_fails_on_recall(tmp_path):
    run = perfect()
    for article in run["articles"].values():
        article["comments"] = []
    code, out, err = grade(tmp_path, run)
    assert code == 1 and "logic found 0.00" in err and "book: 0.00" in err


def test_what_the_second_reader_doubted_counts_before_but_not_after(tmp_path):
    run = perfect()
    for c in run["articles"]["planted"]["comments"]:
        if c["reviewer"] == "flow":
            c["verdict"] = "doubted"
    code, out, err = grade(tmp_path, run)
    assert out["reviewers"]["flow"]["recall"]["before"] == 1.0 and out["reviewers"]["flow"]["recall"]["after"] == 0.0
    assert code == 1 and "flow found 0.00" in err and "logic" not in err


def test_an_error_counts_once_and_a_comment_finds_one_error(tmp_path):
    run = perfect()
    rows = run["articles"]["planted"]["comments"]
    rows[:] = [c for c in rows if c["reviewer"] != "grammar"]
    text = grader.plain((FIXTURE / "planted.md").read_text(encoding="utf-8"))
    quote = next(line for line in text.split("\n") if "במשך שלושה שנים" in line)
    # three comments on G4, one of them over the whole paragraph
    rows += [comment("c-a", "grammar", "number", "שלושה שנים"), comment("c-b", "grammar", "agreement", "במשך שלושה שנים"), comment("c-c", "grammar", "number", quote)]
    _, out, _ = grade(tmp_path, run)
    assert out["reviewers"]["grammar"]["recall"]["after"] == round(1 / 6, 3)
    assert out["needs_judgement"]["planted"] == []


def test_one_comment_over_two_errors_leaves_the_other_to_another_comment():
    found = grader.most_found({"c-1": ["A", "B"], "c-2": ["A"]})
    assert found == {"A": "c-2", "B": "c-1"}


def test_the_reviewer_or_category_must_be_accepted(tmp_path):
    run = perfect()
    rows = run["articles"]["planted"]["comments"]
    target = next(c for c in rows if c["id"] == "c-G4")
    target.update(reviewer="proofread", category="typography")
    code, out, err = grade(tmp_path, run)
    assert "G4" in out["reviewers"]["grammar"]["recall"]["missed"]
    assert out["needs_judgement"]["planted"] == ["c-G4"] and code == 1


def test_a_neighbour_the_key_accepts_finds_the_error(tmp_path):
    run = perfect()
    target = next(c for c in run["articles"]["planted"]["comments"] if c["id"] == "c-F4")
    target.update(reviewer="grammar", category="pronoun")
    code, out, _ = grade(tmp_path, run)
    assert code == 0 and out["reviewers"]["flow"]["recall"]["after"] == 1.0


def test_the_second_quote_of_a_comment_counts_as_its_place(tmp_path):
    run = perfect()
    target = next(c for c in run["articles"]["planted"]["comments"] if c["id"] == "c-L1")
    target["quote"], target["secondQuote"] = "נחמיה ורדימון ראה אור בשנת 1931", {"part": "body", "p": 1, "quote": target["quote"]}
    assert grade(tmp_path, run)[0] == 0


def test_the_text_around_a_quote_decides_where_it_is(tmp_path):
    run = perfect()
    target = next(c for c in run["articles"]["planted"]["comments"] if c["id"] == "c-P4")
    target.update(quote="של", prefix="הד לשתיקתה של ", suffix=" מלכה. הרפזון")
    assert grade(tmp_path, run)[0] == 0
    target.update(prefix="סיפורה ", suffix=" אחר")  # not in the text: every appearance counts, so still found
    target.update(quote="ומחזירה אותו למקומו", prefix="", suffix="")
    assert "P4" in grade(tmp_path, run)[1]["reviewers"]["proofread"]["recall"]["missed"]


def test_a_comment_on_a_trap_is_wrong_without_a_judgement(tmp_path):
    run = perfect()
    run["articles"]["planted"]["comments"] += [comment("c-t%d" % i, "hebrew", "register", "על מנת להבין את תפקידו", judged="right", reason="x") for i in range(3)]
    code, out, err = grade(tmp_path, run)
    assert out["reviewers"]["hebrew"]["wrong_share"]["after"] == 0.375 and out["reviewers"]["hebrew"]["on_traps"] == ["T7"]
    assert code == 1 and "of hebrew are wrong" in err


def test_a_keep_note_needs_no_judgement_and_finds_nothing(tmp_path):
    run = perfect()
    run["articles"]["clean"]["comments"] = [comment("c-k", "flow", "thread", "פנקס האגודה מתעד שלושה שלבים", kind="keep")]
    code, out, _ = grade(tmp_path, run)
    assert code == 0 and out["reviewers"]["flow"]["keep_notes"] == 1 and out["reviewers"]["flow"]["comments"]["after"] == 6


@pytest.mark.parametrize("more", [{}, {"judged": "taste"}, {"judged": "taste", "reason": "  "}])
def test_a_comment_without_a_judgement_or_a_reason_fails(tmp_path, more):
    run = perfect()
    run["articles"]["clean"]["comments"] = [comment("c-x", "flow", "thread", "פנקס האגודה מתעד שלושה שלבים", **more)]
    code, out, err = grade(tmp_path, run)
    assert code == 1 and out["needs_judgement"]["clean"] == ["c-x"] and "c-x" in err


def test_judgements_make_the_shares(tmp_path):
    run = perfect()
    quote = "פנקס האגודה מתעד שלושה שלבים"
    run["articles"]["clean"]["comments"] = [
        comment("c-1", "flow", "thread", quote, judged="wrong", reason="x"), comment("c-2", "flow", "thread", quote, judged="taste", reason="x"),
        comment("c-3", "flow", "thread", quote, judged="right", reason="x"), comment("c-4", "flow", "thread", quote, judged="wrong", reason="x", verdict="doubted")]
    code, out, _ = grade(tmp_path, run)
    flow = out["reviewers"]["flow"]
    book = sum(e["reviewer"] == "flow" for e in EXPECTED["articles"]["book"]["errors"])
    shown = 5 + book + 3
    assert code == 0 and flow["comments"] == {"before": shown + 1, "after": shown}
    assert flow["wrong_share"] == {"before": round(2 / (shown + 1), 3), "after": round(1 / shown, 3)}
    assert flow["taste_share"] == round(1 / shown, 3) and flow["right_not_planted"] == 1
    assert flow["per_1000_words"] == round(1000 * shown / out["words"], 2)


def test_a_comment_judged_wrong_does_not_find_the_error(tmp_path):
    run = perfect()
    target = next(c for c in run["articles"]["planted"]["comments"] if c["id"] == "c-L5")
    target.update(judged="wrong", reason="speaks of something else")
    _, out, _ = grade(tmp_path, run)
    assert "L5" in out["reviewers"]["logic"]["recall"]["missed"]


@pytest.mark.parametrize("change", ["other hash", "not recorded", "gone from disk"])
def test_a_prompt_that_changed_since_the_run_fails(tmp_path, change):
    run = perfect()
    name = "src/agents/logic-reviewer.md"
    if change == "other hash":
        run["files"][name] = "0" * 64
    elif change == "not recorded":
        del run["files"][name]
    else:
        name = "src/agents/no-such-reviewer.md"
        run["files"][name] = "0" * 64
    code, out, err = grade(tmp_path, run)
    assert code == 1 and out["changed_files"] == [name] and "changed since the run" in err


def test_line_endings_do_not_change_a_hash(tmp_path):
    (tmp_path / "a").write_bytes(b"one\ntwo\n")
    (tmp_path / "b").write_bytes(b"one\r\ntwo\r\n")
    assert grader.digest(tmp_path / "a") == grader.digest(tmp_path / "b")


def broken(change):
    run = perfect()
    first = run["articles"]["planted"]["comments"][0]
    if change == "article":
        del run["articles"]["clean"]
    elif change == "files":
        run["files"] = {}
    elif change == "quote":
        first["quote"] = "משפט שאינו בשום מקום"
    elif change == "twice":
        run["articles"]["planted"]["comments"].append(dict(first))
    else:
        first[change] = "nonsense"
    return run


@pytest.mark.parametrize("change", ["article", "files", "quote", "twice", "verdict", "judged", "category", "reviewer", "kind"])
def test_an_unusable_run_gives_exit_2(tmp_path, change):
    code, out, err = grade(tmp_path, broken(change))
    assert code == 2 and out is None and err.startswith("cannot grade")


def test_no_json_gives_exit_2(tmp_path):
    assert grade(tmp_path, "{")[0] == 2


# ---------------------------------------------------------------- the helpers of a run

def script(path, *args):
    return subprocess.run([sys.executable, str(path)] + [str(a) for a in args], capture_output=True, encoding="utf-8")


@pytest.mark.parametrize("files", [["planted.md"], ["clean.md"], ["book/chapter-1.md", "book/chapter-2.md", "book/chapter-3.md"]])
def test_the_word_files_hold_the_words_of_the_articles(tmp_path, files):
    out = tmp_path / "article.docx"
    done = script(EVAL / "make_docx.py", out, *[FIXTURE / f for f in files])
    assert done.returncode == 0, done.stderr
    dump = script(ROOT / "src" / "scripts" / "docx_review.py", "dump", out)
    rows = [json.loads(line) for line in dump.stdout.split("\n") if line]
    lines = [line for f in files for line in grader.plain((FIXTURE / f).read_text(encoding="utf-8")).split("\n") if line]
    words = [r["text"].strip() for r in rows if r["text"].strip()]  # the notes come last, each after a space
    assert sorted(words[len(files) > 1:]) == sorted(lines)  # a book has one line more, its title
    if len(files) > 1:
        assert [r["heading"] for r in rows].count(1) == 3


def event(n, kind, **more):
    return dict({"v": 1, "id": "e%d" % n, "ts": "2026-01-01T00:00:00.000Z", "type": kind}, **more)


def write_events(folder, events):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "events.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events), encoding="utf-8")


def test_collect_writes_a_run_the_grader_can_read(tmp_path):
    folders = []
    for name, article in perfect()["articles"].items():
        rows = article["comments"]
        events = [event(i, "added", comment={k: v for k, v in c.items() if k != "verdict"}) for i, c in enumerate(rows)]
        if name == "planted":
            events += [event(900, "status", comment="c-L1", status="doubted", reason="x"), event(901, "added", comment=comment("c-me", "author", "comment", ""))]
        if name == "clean":
            events.append(event(902, "added", comment=comment("c-new", "logic", "overclaim", "פנקס האגודה מתעד שלושה שלבים")))
        write_events(tmp_path / name, events)
        folders.append("%s=%s" % (name, tmp_path / name))
    judged = tmp_path / "judged.json"
    judged.write_text(json.dumps({"clean": {"c-new": {"judged": "taste", "reason": "x"}}}), encoding="utf-8")
    out = tmp_path / "out.json"
    done = script(EVAL / "collect_run.py", "--out", out, "--judgements", judged, *folders)
    assert done.returncode == 0, done.stderr
    code, result, err = grade(tmp_path, out.read_text(encoding="utf-8"))
    assert code == 0, err
    assert result["reviewers"]["logic"]["recall"]["missed"] == ["L1"] and "author" not in result["reviewers"]


# ---------------------------------------------------------------- the check of a finished run

NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
REF = '<w:r><w:footnoteReference w:id="1"/></w:r>'


def run_xml(text):
    return '<w:r><w:t xml:space="preserve">%s</w:t></w:r>' % text


def swap(old, new):
    return '<w:del w:id="7" w:author="x"><w:r><w:delText xml:space="preserve">%s</w:delText></w:r></w:del><w:ins w:id="8" w:author="x">%s</w:ins>' % (old, run_xml(new))


def word(path, *paragraphs, note="לוי, עמוד 3."):
    with zipfile.ZipFile(path, "w") as out:
        out.writestr("word/document.xml", "<w:document %s><w:body>%s</w:body></w:document>" % (NS, "".join("<w:p>%s</w:p>" % p for p in paragraphs)))
        out.writestr("word/footnotes.xml", '<w:footnotes %s><w:footnote w:type="separator" w:id="-1"><w:p/></w:footnote><w:footnote w:id="1"><w:p>%s</w:p></w:footnote></w:footnotes>' % (NS, run_xml(note)))


def finished_run(project, original="article.docx"):
    """One language suggestion, one answered logic comment, one doubted, one keep note, one comment of the author."""
    if original.endswith(".docx"):
        word(project / original, run_xml("כותרת"), run_xml("הבית הקיץ ננטש.") + REF)
    else:
        (project / original).write_text("# כותרת\n\nהבית הקיץ\nננטש.[^1]\n\n[^1]: לוי, עמוד 3.\n", encoding="utf-8")
    word(project / "article.review-2.docx", run_xml("כותרת"), swap("הבית הקיץ", "בית הקיץ") + run_xml(" ננטש.") + REF)

    def added(n, cid, reviewer, category="x", kind="problem"):
        return event(n, "added", comment=dict(comment(cid, reviewer, category, "הבית", kind=kind), status="open"))

    def written(cid, revisions):
        return {"id": cid, "wordId": "1", "paraId": None, "revisionIds": revisions, "replies": [], "resolved": False, "author": "x", "date": "x"}

    def file(name, n):
        return {"path": name, "sha256": "0" * 64, "round": n}

    events = [event(i, "reviewer", reviewer=r, state="finished") for i, r in enumerate(["logic", "flow", "hebrew", "grammar", "proofread"])]
    return events + [
        event(10, "reviewer", reviewer="citations", state="failed", reason="No sources in this folder."),
        added(11, "c-g", "grammar"), added(12, "c-l", "logic"), added(13, "c-d", "logic"), added(14, "c-k", "flow", kind="keep"),
        event(15, "status", comment="c-d", status="doubted", reason="x"),
        event(16, "marked", file=file("article.review-1.docx", 1), written=[written("c-g", ["7", "8"]), written("c-l", [])], skipped=[]),
        added(17, "c-me", "author"),
        event(18, "responded", outcomes=[{"id": "c-l", "outcome": "answer", "reply": "x"}, {"id": "c-me", "outcome": "decline", "reply": "x"}]),
        event(19, "marked", file=file("article.review-2.docx", 2), written=[written("c-l", []), written("c-me", [])], skipped=[])]


def check(project, events):
    write_events(project / ".academic-helper" / "reviews" / "article-1", events)
    return script(CHECK, project)


@pytest.mark.parametrize("original", ["article.docx", "article.md"])
def test_a_finished_run_passes(tmp_path, original):
    done = check(tmp_path, finished_run(tmp_path, original))
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("original", ["article.docx", "article.md"])
def test_an_edit_that_is_not_a_suggestion_fails(tmp_path, original):
    events = finished_run(tmp_path, original)
    word(tmp_path / "article.review-2.docx", run_xml("כותרת"), swap("הבית הקיץ", "בית הקיץ") + run_xml(" נעזב.") + REF)
    done = check(tmp_path, events)
    assert done.returncode == 1 and "body, paragraph 2" in done.stdout


def test_a_changed_or_lost_note_fails(tmp_path):
    events = finished_run(tmp_path)
    body = [run_xml("כותרת"), swap("הבית הקיץ", "בית הקיץ") + run_xml(" ננטש.")]
    word(tmp_path / "article.review-2.docx", body[0], body[1] + REF, note="לוי, עמוד 4.")
    assert "notes, paragraph 1" in check(tmp_path, events).stdout
    word(tmp_path / "article.review-2.docx", *body)
    assert "body, paragraph 2" in check(tmp_path, events).stdout


def test_an_inserted_paragraph_is_taken_out_again(tmp_path):
    events = finished_run(tmp_path)
    fresh = '<w:pPr><w:rPr><w:ins w:id="9" w:author="x"/></w:rPr></w:pPr><w:ins w:id="10" w:author="x">%s</w:ins>' % run_xml("חדש")
    word(tmp_path / "article.review-2.docx", run_xml("כותרת"), fresh, swap("הבית הקיץ", "בית הקיץ") + run_xml(" ננטש.") + REF)
    assert check(tmp_path, events).returncode == 0


def without(events, *numbers):
    return [e for e in events if e["id"] not in {"e%d" % n for n in numbers}]


@pytest.mark.parametrize("drop, message", [
    ([18, 19], "c-me (author) has no outcome"),
    ([17], "no comment of the author got an outcome"),
    ([10], "the citations reviewer never ran"),
    ([0], "the logic reviewer never ran"),
])
def test_what_is_missing_from_the_record_fails(tmp_path, drop, message):
    done = check(tmp_path, without(finished_run(tmp_path), *drop) + ([event(30, "file", file={"path": "article.review-2.docx", "round": 2})] if 19 in drop else []))
    assert done.returncode == 1 and message in done.stdout


@pytest.mark.parametrize("last, message", [
    (event(40, "reviewer", reviewer="flow", state="started"), "the flow reviewer started and did not finish"),
    (event(40, "reviewer", reviewer="citations", state="failed"), "gives no reason"),
    (event(40, "reviewer", reviewer="flow", state="finished", chapter="2"), "the logic reviewer skipped chapter 2"),
    (event(40, "anchor", comment="c-l", anchor=None), "c-l (logic) lost its place"),
    (event(40, "responded", outcomes=[{"id": "c-l", "outcome": "suggest", "reply": "x"}]), "the suggestion of c-l (logic) was never written"),
    (event(40, "status", comment="c-l", status="open"), "c-l (logic) has no outcome"),
])
def test_what_went_wrong_at_the_end_fails(tmp_path, last, message):
    events = finished_run(tmp_path)
    if last.get("chapter"):  # every reviewer went chapter by chapter; only flow did the second one
        events = [dict(e, chapter="1") if e["type"] == "reviewer" else e for e in events]
    done = check(tmp_path, events + [last])
    assert done.returncode == 1 and message in done.stdout


def test_a_comment_that_was_kept_out_of_word_needs_no_outcome(tmp_path):
    small = event(30, "added", comment=dict(comment("c-s", "flow", "x", "הבית", severity="low"), status="open"))
    done = check(tmp_path, finished_run(tmp_path) + [small, event(31, "anchor", comment="c-s", anchor=None)])
    assert done.returncode == 0, done.stdout


def reply(n, cid, body):
    return event(n, "reply", comment=cid, reply={"wordId": "9", "paraId": None, "author": "Dana", "date": "x", "body": body, "own": False})


def test_a_reply_of_the_author_that_got_no_answer_fails(tmp_path):
    events = finished_run(tmp_path)
    late = [reply(30, "c-l", "ומה עם זה?"), event(31, "status", comment="c-l", status="resolved", reason="resolved in Word")]
    done = check(tmp_path, events + late)
    assert done.returncode == 1 and "a reply of the author under c-l (logic) got no answer" in done.stdout
    answered = event(32, "responded", outcomes=[{"id": "c-l", "outcome": "answer", "reply": "x"}])
    assert check(tmp_path, events + late + [answered]).returncode == 0


def test_a_reply_in_the_last_copy_that_was_never_read_fails(tmp_path):
    events = finished_run(tmp_path)
    with zipfile.ZipFile(tmp_path / "article.review-2.docx", "a") as out:
        out.writestr("word/comments.xml", "<w:comments %s>%s</w:comments>" % (NS, "".join(
            '<w:comment w:id="%d" w:author="%s"><w:p>%s</w:p></w:comment>' % (n, author, run_xml(text)) for n, author, text in ((1, "x", "שלנו"), (2, "Dana", "ומה עם זה?")))))
    done = check(tmp_path, events)
    assert done.returncode == 1 and "what Dana wrote in a comment in article.review-2.docx was never read" in done.stdout
    read = [reply(30, "c-l", "ומה  עם זה?"), event(31, "responded", outcomes=[{"id": "c-l", "outcome": "answer", "reply": "x"}])]
    assert check(tmp_path, events + read).returncode == 0


def test_a_record_of_suggestions_and_a_copy_without_any_fails(tmp_path):
    events = finished_run(tmp_path)
    shutil.copy(tmp_path / "article.docx", tmp_path / "article.review-2.docx")
    done = check(tmp_path, events)
    assert done.returncode == 1 and "holds no suggestion" in done.stdout


@pytest.mark.parametrize("missing", ["article.docx", "article.review-2.docx", "events"])
def test_a_folder_that_is_not_a_finished_run_gives_exit_2(tmp_path, missing):
    events = finished_run(tmp_path)
    if missing == "events":
        assert script(CHECK, tmp_path).returncode == 2
        return
    (tmp_path / missing).unlink()
    assert check(tmp_path, events).returncode == 2


def test_a_copy_written_by_the_plugin_gives_the_original_back(tmp_path):
    events = finished_run(tmp_path)
    original = tmp_path / "article.docx"
    assert script(EVAL / "make_docx.py", original, FIXTURE / "planted.md").returncode == 0
    dump = script(ROOT / "src" / "scripts" / "docx_review.py", "dump", original).stdout
    row = next(json.loads(line) for line in dump.split("\n") if "הבית הקיץ" in line)
    job = {"v": 1, "suggestions": [{"id": "c-0123456789ab", "part": row["part"], "p": row["p"], "quote": "הבית הקיץ", "replacement": "בית הקיץ", "author": "Grammar (Claude)"}],
           "comments": [], "replies": [], "resolved": []}
    (tmp_path / "job.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "article.review-2.docx").unlink()
    done = script(ROOT / "src" / "scripts" / "docx_review.py", "apply", original, tmp_path / "job.json", tmp_path / "article.review-2.docx")
    assert done.returncode == 0, done.stdout + done.stderr
    done = check(tmp_path, events)
    assert done.returncode == 0, done.stdout + done.stderr
