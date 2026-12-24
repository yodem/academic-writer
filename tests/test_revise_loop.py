"""`aw revise prepare | check | audit | build` from a reviewed Word file to the next one, and once more.

The article, the comments and the agents' answers are invented. What the author does in Word (accepting,
rejecting, commenting, replying, typing with tracking on) is made in the XML of the file, and the file is then
rewritten the way Word saves it. `aw` is bundled from src/cli and runs the real Word engine.
"""
import json
import os
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from lxml import etree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _awbuild import ROOT, bundle_aw, clean_env  # noqa: E402
from test_docx_review import W, W15, apply, build, para, plan, root, run, texts  # noqa: E402
from test_docx_review_read import decide_changes, flatten, person_comment, rewrite, word_saves  # noqa: E402

import docx_review as review  # noqa: E402  (test_docx_review put the script folders on the path)

SRC = ROOT / "src"
NOTE = '<w:r><w:footnoteReference w:id="1"/></w:r>'
TEXTS = [
    "המשורר כתב את כל שיריו בלילה, ולכן שירתו אפלה מאוד.",
    "הדפוס הראשון ראה אור בשנת 1890 בעיר הנמל.",
    "הקוראים קיבלו את הספר בשמחה גדולה, ואיש לא ציין זאת.",
    "לסיכום, השירה אפלה מפני שנכתבה בלילה.",
]
REMARKS = {  # name: reviewer, category, paragraph, quote, offered wording, reason
    "taken": ("hebrew", "wording", 0, "אפלה מאוד", "אפלה", "המילה מיותרת"),
    "refused": ("hebrew", "wording", 2, "בשמחה גדולה", "בשמחה", "אפשר לקצר"),
    "gap": ("logic", "reasoning-gap", 0, "ולכן שירתו", None, "מה מקשר בין הלילה לאפלה?"),
    "source": ("citations", "unsupported-by-source", 1, "בשנת 1890", None, "השנה אינה מופיעה בעמוד המצוין"),
    "flow": ("flow", "repetition", 3, "לסיכום", None, "הסיכום חוזר על הפתיחה"),
}
AUTHORS = {"logic": "Logic (Claude)", "hebrew": "Hebrew (Claude)", "citations": "Citations (Claude)", "flow": "Flow (Claude)"}


@pytest.fixture(scope="module")
def aw(tmp_path_factory):
    folder = tmp_path_factory.mktemp("aw")
    program = bundle_aw(folder)
    shutil.copytree(SRC / "scripts", folder / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
    return program


class Article:
    """One project with one article, driven only through the command line and through its Word files."""

    def __init__(self, program, folder):
        self.program, self.folder = program, folder
        (folder / ".academic-helper").mkdir(parents=True)
        (folder / ".academic-helper" / "sources.json").write_text("[]", encoding="utf-8")
        (folder.parent / "data" / "voice").mkdir(parents=True)
        (folder.parent / "data" / "voice" / "rules.md").write_text("בלי סימני קריאה.", encoding="utf-8")
        self.first = build(folder / "a.docx", [para(run(TEXTS[0])), para(run(TEXTS[1]), NOTE)] + [para(run(t)) for t in TEXTS[2:]])

    def aw(self, *args):
        return subprocess.run(["node", str(self.program), "--project-dir", str(self.folder), "--data-dir", str(self.folder.parent / "data"), *args],
                              cwd=str(self.folder), env=clean_env(), capture_output=True, text=True, encoding="utf-8", timeout=120)

    def ok(self, *args):
        done = self.aw(*args)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    def revise(self, command, *args, article="a.md"):
        return self.ok("revise", command, "--article", article, *args)

    def comments(self):
        return {c["id"]: c for c in self.ok("comments", "list", "--article", "a.docx")}

    def save(self, name, value):
        (self.folder / name).write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return name

    def review_copy(self):
        """What a review leaves behind: the comments in the store and in a.review-1.docx."""
        remarks = [dict(reviewer=r, category=c, kind="problem", severity="medium", part="body", p=p, quote=q, body=b, **({"replacement": n} if n else {}))
                   for r, c, p, q, n, b in REMARKS.values()]
        self.save("dump.jsonl", review.dump(self.first))
        added = self.ok("comments", "add", "--article", "a.docx", "--comments", self.save("new.json", remarks), "--paragraphs", "dump.jsonl")
        assert added["refused"] == []
        self.ids = dict(zip(REMARKS, added["added"]))
        spots = {name: dict(id=self.ids[name], author=AUTHORS[r[0]], part="body", p=r[2], quote=r[3]) for name, r in REMARKS.items()}
        self.result, self.word = apply(self.first, plan(
            suggestions=[dict(spots[name], replacement=r[4]) for name, r in REMARKS.items() if r[4]],
            comments=[dict(spots[name], body=r[5]) for name, r in REMARKS.items()]), self.folder / "a.review-1.docx")
        self.ok("comments", "mark", "--article", "a.docx", "--result", self.save("result.json", self.result))
        return self.word

    def written(self, name):
        return next(w for w in self.result["written"] if w["id"] == self.ids[name])

    def answer(self, path, value):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text("```json\n" + json.dumps(value, ensure_ascii=False) + "\n```\n", encoding="utf-8")


@pytest.fixture
def article(aw, tmp_path):
    return Article(aw, tmp_path / "proj")


def suggest(cid, reply, *edits, cites=False):
    return {"id": cid, "outcome": "suggest", "reply": reply, "touchesCitation": cites,
            "edits": [{"part": "body", "p": p, "quote": q, "replacement": n} for p, q, n in edits]}


def says(cid, outcome, reply):
    return {"id": cid, "outcome": outcome, "reply": reply}


def threads(path):
    return {t["body"]: t for t in review.read(str(path))["threads"]}


def prompt_file(prompt, label):
    return json.loads(Path(re.search("(?m)^" + re.escape(label) + ": (.+)$", prompt).group(1)).read_text(encoding="utf-8"))


def author_types(path, paragraph, words):
    """The author adds words of their own at the start of a paragraph, with tracking on."""
    def change(name, tree):
        if name == "word/document.xml":
            p = list(tree.iter(W + "p"))[paragraph]
            p.insert(0, etree.fromstring('<w:ins xmlns:w="{}" w:id="900" w:author="Dana" w:date="2026-03-01T10:00:00Z"><w:r><w:t xml:space="preserve">{}</w:t></w:r></w:ins>'.format(W[1:-1], words)))
    rewrite(path, change)


def test_from_a_reviewed_word_file_to_the_next_one_and_once_more(article):
    word = article.review_copy()
    ids = article.ids
    # what the author did in Word
    marks = {name: set(article.written(name)["revisionIds"]) for name in ("taken", "refused")}
    decide_changes(word, "accept", only=lambda e: e.get(W + "id") in marks["taken"])
    decide_changes(word, "reject", only=lambda e: e.get(W + "id") in marks["refused"])
    person_comment(word, 60, "Dana", "לרכך את הטענה", on=0)
    person_comment(word, 61, "Dana", "להוסיף מראה מקום", on=2)
    person_comment(word, 62, "Dana", "בדקתי, השנה נכונה", parent_para=article.written("source")["paraId"])
    author_types(word, 3, "ללא ספק ")
    word_saves(word)

    first = article.revise("prepare", "--run", "revise-1")
    assert first["word"] == "a.review-1.docx" and first["read"]["newComments"] == 2
    assert (first["read"]["accepted"], first["read"]["rejected"]) == (1, 1)
    assert first["open"] == {"total": 5, "yours": 2, "argument": 3, "wording": 0}
    responder = first["responder"]
    assert (SRC / "agents" / (responder["agent"].split(":")[1] + ".md")).is_file()
    for hebrew in ("אפלה", "לרכך", "1890"):
        assert hebrew not in responder["prompt"]  # paths only
    asked = {c["body"]: c for c in prompt_file(responder["prompt"], "The open comments")}
    soften, reference = asked["לרכך את הטענה"], asked["להוסיף מראה מקום"]
    assert soften["reviewer"] == "author" and soften["author"] == "Dana"
    assert [(r["author"], r["own"], r["body"]) for r in asked[REMARKS["source"][5]]["replies"]] == [("Dana", False, "בדקתי, השנה נכונה")]
    assert [(r["quote"], r["replacement"]) for r in prompt_file(responder["prompt"], "Earlier rejections")] == [("בשמחה גדולה", "בשמחה")]
    assert "The author's voice rules: " in responder["prompt"]
    # the author's own tracked words are the text now
    dump = Path(re.search("The article: (.+)", responder["prompt"]).group(1)).read_text(encoding="utf-8")
    assert "ללא ספק לסיכום" in dump and "אפלה מאוד" not in dump
    assert {w["what"] for w in json.loads(Path(first["authorSaid"]).read_text(encoding="utf-8"))} == {"comment", "reply", "rejection"}

    # one quote that is not in the text, one change the author already rejected with more words quoted around it, one left out
    article.answer(responder["answer"], {"outcomes": [
        suggest(ids["gap"], "נוסף השלב החסר", (0, "ולכן כל שירתו", "ולכן, לדבריו, שירתו"), cites=True),
        suggest(ids["source"], "הושמטה השנה", (1, "בשנת 1890 בעיר", "בעיר")),  # not flagged, but the paragraph has a note
        suggest(soften["id"], "הטענה צומצמה", (0, "את כל שיריו", "את רוב שיריו")),
        suggest(reference["id"], "קוצר", (2, "הספר בשמחה גדולה,", "הספר בשמחה,"))]})
    check = article.revise("check")
    assert check["ready"] is False and check["usable"] == 2
    again = {c["id"] for c in prompt_file(check["retry"]["prompt"], "The open comments")}
    assert again == {ids["gap"], ids["flow"], reference["id"]}
    article.answer(check["retry"]["answer"], {"outcomes": [
        suggest(ids["gap"], "נוסף השלב החסר", (0, "ולכן שירתו", "ולכן, לדבריו, שירתו"), cites=True),
        says(ids["flow"], "answer", "הסיכום מוסיף את הסיבה."),
        suggest(reference["id"], "קוצר", (2, "בשמחה גדולה", "בשמחה"))]})
    check = article.revise("check", "--retry")

    # the auditor reads paragraphs of the article as they would read, never a comment or a reply
    [auditor] = check["audit"]
    batch = Path(re.search("this file: (.+)", auditor["prompt"]).group(1)).read_text(encoding="utf-8")
    assert "את רוב שיריו בלילה, ולכן, לדבריו, שירתו אפלה." in batch and "הדפוס הראשון ראה אור בעיר הנמל." in batch and "[footnote] לוי, הגן הנעול" in batch
    for private in ("נוסף השלב החסר", "הושמטה השנה", REMARKS["gap"][5], "בדקתי"):
        assert private not in batch + auditor["prompt"]
    numbers = {re.search(r"PARAGRAPH_INDEX: (\d+)", block).group(0): block for block in batch.split("\n\n") if "PARAGRAPH_INDEX" in block}
    verdicts = [{"paragraphIndex": int(key.split()[1]), **({"verdict": "FAIL", "feedback": '1. "ראה אור בעיר הנמל" — page mismatch: not on the page. Rewrite instructions: x.', "taggedText": None}
                 if "הנמל" in block else {"verdict": "PASS", "feedback": "ok", "taggedText": block.split("<PARAGRAPH_TEXT>")[1].split("</PARAGRAPH_TEXT>")[0]})} for key, block in numbers.items()]
    article.answer(auditor["answer"], {"results": verdicts[:1]})
    assert article.revise("audit")["again"][0]["answer"] == auditor["answer"]  # a paragraph without a verdict is no pass
    article.answer(auditor["answer"], {"results": verdicts})
    groups = {g["group"]: g for g in article.revise("audit")["groups"]}
    assert {name: g["count"] for name, g in groups.items()} == {"wording": 1, "argument": 1, "answers": 1, "questions": 2}
    failed = next(i for i in groups["questions"]["items"] if i["id"] == ids["source"])
    assert "ראה אור בעיר הנמל" in failed["reply"] and "changes" not in failed

    # the author leaves the answers out
    built = article.revise("build", "--leave-out", "answers")
    assert built["wrote"] and built["word"] == "a.review-2.docx"
    assert built["counts"] == {"ask-author": 2, "suggest": 2, "answer": 0, "decline": 0}
    message = built["message"]
    assert message.index("Questions for you (2)") < message.index("Suggestions in the text: 2") < message.index("a.review-2.docx")
    second = article.folder / "a.review-2.docx"
    seen = threads(second)
    assert {body: t["resolved"] for body, t in seen.items()} == {
        "המילה מיותרת": False, "אפשר לקצר": False, REMARKS["gap"][5]: True, REMARKS["source"][5]: False, REMARKS["flow"][5]: False,
        "לרכך את הטענה": True, "להוסיף מראה מקום": False}
    assert [r["body"] for r in seen["לרכך את הטענה"]["replies"]] == ["הטענה צומצמה"]
    assert len(seen[REMARKS["source"][5]]["replies"]) == 2 and seen[REMARKS["flow"][5]]["replies"] == []
    assert texts(root(second))[0] == "המשורר כתב את רוב שיריו בלילה, ולכן, לדבריו, שירתו אפלה."
    assert texts(root(second))[1:3] == [TEXTS[1] + "[1]", TEXTS[2]]
    # nothing of the author's own changes was reverted or taken over
    [own] = [e for e in root(second).iter(W + "ins") if e.get(W + "author") == "Dana"]
    assert "".join(own.itertext()) == "ללא ספק "
    assert {e.get(W + "author") for e in root(second).iter(W + "del")} == {"Revision (Claude)"}
    status = {name: article.comments()[cid]["status"] for name, cid in dict(ids, soften=soften["id"], reference=reference["id"]).items()}
    assert status == {"taken": "accepted", "refused": "rejected", "gap": "suggested", "source": "needs-author", "flow": "open", "soften": "suggested", "reference": "needs-author"}

    # twice changes nothing
    events = next((article.folder / ".academic-helper" / "reviews").glob("*/events.jsonl"))
    before = events.read_bytes()
    assert article.revise("build")["wrote"] is False
    assert events.read_bytes() == before and not (article.folder / "a.review-3.docx").exists()
    word_saves(second)
    quiet = article.revise("prepare")
    assert quiet["open"]["total"] == 1 and quiet["read"] == {"newComments": 0, "accepted": 0, "rejected": 0, "partly": 0, "changedByHand": 0}

    # the next round: the author rejects one of our changes, answers a question, and the comment left out comes up again
    fix = next(e for e in review.read(str(second))["threads"] if e["body"] == "להוסיף מראה מקום")
    person_comment(second, 80, "Dana", "כהן, עמוד 7", parent_para=fix["paraId"], para_id="00000ABC")
    decide_changes(second, "reject", only=lambda e: "רוב" in "".join(e.itertext()) or "".join(e.itertext()) == "כל")
    word_saves(second)
    third = article.revise("prepare")
    assert third["read"]["rejected"] == 1 and third["open"]["total"] == 2
    assert ("את כל שיריו", "את רוב שיריו") in [(r["quote"], r["replacement"]) for r in prompt_file(third["responder"]["prompt"], "Earlier rejections")]
    article.answer(third["responder"]["answer"], {"outcomes": [
        says(ids["flow"], "decline", "הסיכום נחוץ."), suggest(reference["id"], "נוסף", (2, "זאת.", "זאת (כהן, עמ' 7)."))]})
    [auditor] = article.revise("check")["audit"]  # the change itself brings a reference
    article.answer(auditor["answer"], {"results": [{"paragraphIndex": 1, "verdict": "PASS", "feedback": "", "taggedText": TEXTS[2].replace("זאת.", "זאת (כהן, עמ' 7).")}]})
    assert [g["group"] for g in article.revise("audit")["groups"]] == ["wording", "declined"]
    last = article.revise("build")
    assert last["word"] == "a.review-3.docx" and threads(article.folder / last["word"])["להוסיף מראה מקום"]["resolved"] is True
    record = (article.folder / ".academic-helper" / "runs" / "revise-1" / "activity.jsonl").read_text(encoding="utf-8")
    assert '"step":"update-draft"' in record and not re.search("[א-ת]", record)


def test_a_comment_is_answered_for_three_rounds_and_then_listed(article):
    person_comment(article.review_copy(), 60, "Dana", "למה?", on=3)
    word = article.word

    # the reviewers' own comments are settled in Word, so only the author's stays
    def settle(name, tree):
        if name == "word/commentsExtended.xml":
            for row in list(tree.iter(W15 + "commentEx"))[:-1]:
                row.set(W15 + "done", "1")

    rewrite(word, settle)
    decide_changes(word, "reject")
    for n in range(3):
        if n:
            mine = threads(word)["למה?"]
            person_comment(word, 100 + n, "Dana", "עדיין לא ברור {}".format(n), parent_para=mine["paraId"], para_id="0000A00{}".format(n))
        word_saves(word)
        got = article.revise("prepare")
        [mine] = prompt_file(got["responder"]["prompt"], "The open comments")
        article.answer(got["responder"]["answer"], {"outcomes": [says(mine["id"], "answer", "תשובה {}".format(n))]})
        article.revise("check")
        built = article.revise("build")
        word = str(article.folder / built["word"])
        assert "Answered without a change: 1" in built["message"]
        assert threads(word)["למה?"]["resolved"] is False
    person_comment(word, 110, "Dana", "ועדיין", parent_para=threads(word)["למה?"]["paraId"], para_id="0000A00F")
    got = article.revise("prepare")
    assert got["responder"] is None and got["afterTheLastRound"] == 1 and got["open"]["total"] == 0
    built = article.revise("build")
    assert built["wrote"] is False and "3 rounds" in built["message"] and "למה?" in built["message"]


def test_the_author_chooses_when_the_file_named_is_not_the_latest(article):
    article.review_copy()
    got = article.revise("prepare")
    article.answer(got["responder"]["answer"], {"outcomes": [says(article.ids[n], "answer", "כך.") for n in ("gap", "source", "flow")]})
    article.revise("check")
    assert article.revise("build")["word"] == "a.review-2.docx"
    events = next((article.folder / ".academic-helper" / "reviews").glob("*/events.jsonl"))
    before = events.read_bytes()
    ask = article.revise("prepare", article="a.review-1.docx")
    assert ask["choose"] is True and (ask["current"], ask["given"]) == ("a.review-2.docx", "a.review-1.docx")
    assert events.read_bytes() == before  # nothing is read or recorded before the author chose
    assert article.revise("prepare", "--take", "current", article="a.review-1.docx")["open"]["total"] == 0
    # going on from the earlier file, its comments are open again, and the next copy takes a new number
    back = article.revise("prepare", "--take", "given", article="a.review-1.docx")
    assert back["word"] == "a.review-1.docx" and back["open"]["total"] == 3
    article.answer(back["responder"]["answer"], {"outcomes": [says(article.ids[n], "answer", "אחרת.") for n in ("gap", "source", "flow")]})
    article.revise("check")
    assert article.revise("build")["word"] == "a.review-3.docx"
    assert [r["body"] for r in threads(article.folder / "a.review-3.docx")[REMARKS["gap"][5]]["replies"]] == ["אחרת."]


def test_an_open_or_changed_file_is_not_written(article):
    word = article.review_copy()
    owner = article.folder / "~$review-1.docx"
    owner.write_bytes(b"")
    done = article.aw("revise", "prepare", "--article", "a.docx", "--take", "current")
    assert done.returncode == 3 and "Save it, close it" in done.stderr
    owner.unlink()
    got = article.revise("prepare")
    article.answer(got["responder"]["answer"], {"outcomes": [says(article.ids[n], "answer", "כך.") for n in ("gap", "source", "flow")]})
    early = article.aw("revise", "build", "--article", "a.md")
    assert early.returncode == 2 and "not checked yet" in early.stderr
    article.revise("check")
    word_saves(word)  # the author saved something in between
    late = article.aw("revise", "build", "--article", "a.md")
    assert late.returncode == 2 and "changed after it was read" in late.stderr
    assert not (article.folder / "a.review-2.docx").exists()
    assert article.comments()[article.ids["gap"]]["status"] == "open"


def test_a_suggestion_word_cannot_hold_never_resolves_its_comment(article):
    article.review_copy()
    got = article.revise("prepare")
    article.answer(got["responder"]["answer"], {"outcomes": [
        suggest(article.ids["gap"], "נוסף שלב", (0, "ולכן שירתו", "ולכן \u0001 שירתו")), says(article.ids["source"], "answer", "כך."), says(article.ids["flow"], "answer", "כך.")]})
    article.revise("check")
    built = article.revise("build")
    assert built["word"] == "a.review-2.docx" and built["counts"]["suggest"] == 0 and built["counts"]["ask-author"] == 1
    assert threads(article.folder / "a.review-2.docx")[REMARKS["gap"][5]]["resolved"] is False
    assert article.comments()[article.ids["gap"]]["status"] == "needs-author"


def test_every_command_the_phase_names_is_accepted(article):
    text = (SRC / "skills" / "write" / "phases" / "revise.md").read_text(encoding="utf-8")
    text = text[:text.index("## Editor mode")]
    named = set(re.findall(r"`revise (\w+)", text))
    assert named == {"prepare", "check", "audit", "build"}
    for command in named:  # a known command asks for the article, an unknown one lists the commands
        assert "--article is required" in article.aw("revise", command).stderr
    for flag in ("--take current", "--take given", "--retry", "--final", "--leave-out", "--confirm-unchecked"):
        assert flag in text


def one_suggestion(article):
    """A round with one suggestion in the paragraph with a note, which the responder says touches no citation."""
    article.review_copy()
    got = article.revise("prepare")
    article.answer(got["responder"]["answer"], {"outcomes": [
        suggest(article.ids["source"], "קוצר", (1, "ראה אור", "יצא לאור")), says(article.ids["gap"], "answer", "כך."), says(article.ids["flow"], "answer", "כך.")]})
    return article.revise("check")


PROPOSED = TEXTS[1].replace("ראה אור", "יצא לאור")


def test_a_suggestion_near_a_note_is_written_only_with_a_pass_for_its_own_text(article):
    [auditor] = one_suggestion(article)["audit"]
    refused = lambda: article.aw("revise", "build", "--article", "a.md")  # noqa: E731
    assert refused().returncode == 2  # no verdict at all
    # a PASS that was given for the text as it was, and one that is for no paragraph of this batch
    for row in ({"paragraphIndex": 1, "verdict": "PASS", "feedback": "", "taggedText": TEXTS[1]}, {"paragraphIndex": 2, "verdict": "PASS", "feedback": "", "taggedText": PROPOSED}):
        article.answer(auditor["answer"], {"results": [row]})
        assert article.revise("audit")["again"]
        assert refused().returncode == 2
    article.answer(auditor["answer"], {"results": [{"paragraphIndex": 1, "verdict": "PASS", "feedback": "", "taggedText": PROPOSED + " [NEEDS REVIEW: year]"}]})
    assert [g["group"] for g in article.revise("audit")["groups"]] == ["argument", "answers"]
    # the recorded verdict is for this text only: with another edit it no longer counts
    state = next((article.folder / ".academic-helper" / "reviews").glob("*/revise/revise.json"))
    good = state.read_text(encoding="utf-8")
    state.write_text(good.replace("יצא לאור", "הופיע"), encoding="utf-8")
    done = refused()
    assert done.returncode == 4 and json.loads(done.stdout)["audit"]
    assert not (article.folder / "a.review-2.docx").exists()
    state.write_text(good, encoding="utf-8")
    assert article.revise("build")["counts"]["suggest"] == 1


def test_a_saved_round_keeps_no_path_or_prompt_and_takes_none_from_the_file(article):
    article.review_copy()
    plan = article.revise("prepare")
    state = next((article.folder / ".academic-helper" / "reviews").glob("*/revise/revise.json"))
    saved = json.loads(state.read_text(encoding="utf-8"))
    assert str(article.folder) not in json.dumps(saved) and "prompt" not in json.dumps(saved)
    assert plan["run"] == saved["run"]
    # a path of its own in the file is not followed, and a name that is no name of ours is refused
    state.write_text(json.dumps({**saved, "word": "/etc/hosts", "dump": "/etc/passwd"}), encoding="utf-8")
    assert article.revise("check")["ready"] is False
    state.write_text(json.dumps({**saved, "answers": ["../../x"]}), encoding="utf-8")
    refused = article.aw("revise", "check", "--article", "a.md")
    assert refused.returncode != 0 and "damaged" in refused.stderr


def test_two_suggestions_in_one_paragraph_need_a_pass_for_the_text_they_give_together(article):
    article.review_copy()
    got = article.revise("prepare")
    first, second, both = PROPOSED, TEXTS[1].replace("בעיר הנמל", "בנמל"), PROPOSED.replace("בעיר הנמל", "בנמל")
    article.answer(got["responder"]["answer"], {"outcomes": [
        suggest(article.ids["source"], "קוצר", (1, "ראה אור", "יצא לאור")), suggest(article.ids["gap"], "קוצר", (1, "בעיר הנמל", "בנמל")),
        says(article.ids["flow"], "answer", "כך.")]})
    [auditor] = article.revise("check")["audit"]
    passed = lambda text: {"paragraphIndex": 1, "verdict": "PASS", "feedback": "", "taggedText": text}  # noqa: E731
    # each version alone passed; the paragraph with both was never read
    for rows in ([passed(first), dict(passed(second), paragraphIndex=2)], [passed(first)], [passed(second)]):
        article.answer(auditor["answer"], {"results": rows})
        assert article.revise("audit")["again"]
        assert article.aw("revise", "build", "--article", "a.md").returncode == 2
    article.answer(auditor["answer"], {"results": [passed(both)]})
    assert article.revise("audit")["ready"]
    # with one of them left out the paragraph reads differently, so it is asked about again, by name
    without = ("revise", "build", "--article", "a.md", "--leave-out", article.ids["gap"])
    done = article.aw(*without)
    asked = json.loads(done.stdout)
    assert done.returncode == 4 and asked["wrote"] is False and asked["paragraphs"][0]["begins"].startswith("הדפוס הראשון יצא לאור")
    assert not (article.folder / "a.review-2.docx").exists()
    [again] = asked["audit"]
    assert again["answer"] != auditor["answer"]  # the old answer is not read as one to this text
    article.answer(again["answer"], {"results": [passed(first)]})
    assert article.revise("audit")["ready"]
    built = article.ok(*without)
    assert built["wrote"] and built["counts"]["suggest"] == 1
    assert texts(root(article.folder / "a.review-2.docx"))[1] == first + "[1]"
    assert article.comments()[article.ids["gap"]]["status"] == "open"


@pytest.mark.parametrize("verdict", [None, "PARTIAL"])
def test_without_a_full_verdict_the_suggestion_becomes_a_question(article, verdict):
    [auditor] = one_suggestion(article)["audit"]
    if verdict:
        article.answer(auditor["answer"], {"results": [{"paragraphIndex": 1, "verdict": verdict, "feedback": "library unavailable", "taggedText": None}]})
    article.revise("audit", "--final")
    built = article.revise("build")
    assert built["counts"]["suggest"] == 0 and built["counts"]["ask-author"] == 1


def test_without_a_source_list_the_author_is_asked_about_the_suggestion(article):
    (article.folder / ".academic-helper" / "sources.json").unlink()
    check = one_suggestion(article)
    assert check["ready"] and check["audit"] == []
    group = check["groups"][0]
    assert group["group"] == "unchecked" and "not checked against its source" in group["items"][0]["note"]
    done = article.aw("revise", "build", "--article", "a.md")
    assert done.returncode == 2 and article.ids["source"] in done.stderr and not (article.folder / "a.review-2.docx").exists()
    built = article.revise("build", "--confirm-unchecked", article.ids["source"])
    assert built["counts"]["suggest"] == 1 and "without a check against the source: 1" in built["message"]


def test_classify_takes_what_the_plain_reader_prints(article):
    items = [{"id": "comment-1", "kind": "comment", "text": "למה?", "author": "Dana"}]
    for value, refused in (({"items": items, "summary": {}}, False), (items, False), ({"summary": {}}, True)):
        done = article.aw("revise", "classify", "--items", article.save("items.json", value), "--run", "r")
        # with no Google key here it always stops, but only the last one because of its shape
        assert done.returncode == 2 and ("list of items" in done.stderr) is refused, done.stderr


# ---------------------------------------------------------------- what the author or another program does to a file

def edit(article, old, new, instruction="החלפת ניסוח", name="a.docx"):
    """`write edit`: the text of the Word file, changed, and compared again. Returns the text and the result."""
    article.ok("suggest", "text", "--article", name, "--out", "old.txt")
    text = (article.folder / "old.txt").read_text(encoding="utf-8")
    assert old in text
    article.save("new.txt", text.replace(old, new))
    return text, article.ok("suggest", "compare", "--article", name, "--old", "old.txt", "--new", "new.txt",
                            "--instruction-file", article.save("why.txt", instruction))


def events_of(article):
    return next((article.folder / ".academic-helper" / "reviews").glob("a-*/events.jsonl"))


def answer_all(article, got, names=("gap", "source", "flow")):
    article.answer(got["responder"]["answer"], {"outcomes": [says(article.ids[n], "answer", "תשובה " + n) for n in names]})
    assert article.revise("check")["ready"]


def change_comment(path, old, new):
    def change(name, tree):
        for t in tree.iter(W + "t") if name == "word/comments.xml" else ():
            if t.text == old:
                t.text = new
    rewrite(path, change)


def article_with(aw, folder, paragraphs):
    article = Article(aw, folder)
    build(article.folder / "a.docx", paragraphs)
    return article


def test_nothing_is_written_from_a_file_that_is_no_longer_the_current_one(article):
    article.review_copy()
    answer_all(article, article.revise("prepare"))
    _, done = edit(article, "ראה אור", "התפרסם")
    assert done["word"] == "a.review-2.docx"
    decide_changes(article.folder / done["word"], "accept")  # and the author went on there
    before = events_of(article).read_bytes()
    late = article.aw("revise", "build", "--article", "a.md")
    assert late.returncode == 2 and "a.review-2.docx" in late.stderr and "revise again" in late.stderr
    assert not (article.folder / "a.review-3.docx").exists() and events_of(article).read_bytes() == before
    got = article.revise("prepare")
    assert got["word"] == "a.review-2.docx" and got["read"]["accepted"] == 3 and got["read"]["rejected"] == 0


def test_a_comment_the_author_wrote_anew_and_words_typed_into_ours_are_read(article):
    word = article.review_copy()
    person_comment(word, 60, "Dana", "לרכך את הטענה", on=0)
    person_comment(word, 62, "Dana", "נכון", parent_para=article.written("source")["paraId"])
    got = article.revise("prepare")
    asked = {c["body"]: c["id"] for c in prompt_file(got["responder"]["prompt"], "The open comments")}
    article.answer(got["responder"]["answer"], {"outcomes": [says(i, "answer", "תשובה") for i in asked.values()]})
    article.revise("check")
    word = article.folder / article.revise("build")["word"]
    assert article.revise("prepare")["open"]["total"] == 0
    change_comment(word, "לרכך את הטענה", "למחוק את המשפט")
    change_comment(word, "נכון", "נכון, אבל המקור הוא כהן")
    change_comment(word, REMARKS["gap"][5], REMARKS["gap"][5] + " זה מוסבר בפרק ב")
    word_saves(word)
    got = article.revise("prepare")
    open_now = {c["id"]: c for c in prompt_file(got["responder"]["prompt"], "The open comments")}
    assert set(open_now) == {asked["לרכך את הטענה"], article.ids["source"], article.ids["gap"]} and got["read"]["newComments"] == 0
    assert open_now[asked["לרכך את הטענה"]]["body"] == "למחוק את המשפט"
    theirs = {n: [r["body"] for r in open_now[article.ids[n]]["replies"] if not r["own"]] for n in ("source", "gap")}
    assert theirs == {"source": ["נכון, אבל המקור הוא כהן"], "gap": ["זה מוסבר בפרק ב"]}
    assert open_now[article.ids["gap"]]["body"] == REMARKS["gap"][5]
    before = events_of(article).read_bytes()
    article.revise("prepare")
    assert events_of(article).read_bytes() == before  # read once


def test_a_file_another_program_flattened_brings_back_nothing(article):
    article.review_copy()
    got = article.revise("prepare")
    article.answer(got["responder"]["answer"], {"outcomes": [says(article.ids[n], "answer", "תשובה " + n) for n in ("gap", "source")]
                                                + [suggest(article.ids["flow"], "שיניתי", (3, "אפלה מפני", "קודרת מפני"))]})
    article.revise("check")
    word = article.folder / article.revise("build")["word"]
    status = {i: c["status"] for i, c in article.comments().items()}
    flatten(word)
    got = article.revise("prepare")
    assert got["open"]["total"] == 0 and got["read"]["newComments"] == 0
    assert any("Another program" in w for w in got["warnings"])
    assert {i: c["status"] for i, c in article.comments().items()} == status
    # the next copy has the marks again, all of them open: that is not the author's doing
    _, done = edit(article, "ראה אור", "התפרסם")
    word_saves(article.folder / done["word"])
    assert article.revise("prepare")["open"]["total"] == 0


def test_two_suggestions_under_one_comment_are_decided_each_by_itself(article):
    word = article.review_copy()
    person_comment(word, 70, "Dana", "ומה עם הלילה", parent_para=article.written("refused")["paraId"])
    got = article.revise("prepare")
    article.answer(got["responder"]["answer"], {"outcomes": [says(article.ids[n], "answer", "כך " + n) for n in ("gap", "source", "flow")]
                                                + [suggest(article.ids["refused"], "כן", (2, "לא ציין זאת", "לא הזכיר זאת"))]})
    article.revise("check")
    word = article.folder / article.revise("build")["word"]
    first = lambda e: e.get(W + "author") == "Hebrew (Claude)" and "גדולה" in "".join(e.itertext())  # noqa: E731
    decide_changes(word, "reject", only=first)
    word_saves(word)
    got = article.revise("prepare")
    assert article.comments()[article.ids["refused"]]["status"] == "suggested"  # the second one still waits
    refused = lambda: [(e["quote"], e["replacement"]) for line in events_of(article).read_text(encoding="utf-8").splitlines()  # noqa: E731
                       for event in [json.loads(line)] if event["type"] == "rejected" for e in event["edits"]]
    assert refused() == [("בשמחה גדולה", "בשמחה")]
    decide_changes(word, "accept", only=lambda e: e.get(W + "author") == "Revision (Claude)")
    assert article.revise("prepare")["read"]["partly"] == 1
    assert refused() == [("בשמחה גדולה", "בשמחה")]


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs a file that cannot be written")
@pytest.mark.parametrize("author_worked", [False, True])
def test_a_build_that_stopped_before_it_was_recorded_is_finished_by_the_next_command(article, author_worked):
    article.review_copy()
    answer_all(article, article.revise("prepare"))
    events = events_of(article)
    events.chmod(0o444)
    assert article.aw("revise", "build", "--article", "a.md").returncode == 2
    events.chmod(0o644)
    word = article.folder / "a.review-2.docx"
    assert word.exists()
    if not author_worked:
        built = article.revise("build")
        assert built["wrote"] and built["word"] == "a.review-2.docx" and "Answered without a change: 3" in built["message"]
        assert not (article.folder / "a.review-3.docx").exists()
    else:
        decide_changes(word, "accept")
        person_comment(word, 90, "Dana", "הערה חדשה", on=1)
        word_saves(word)
    got = article.revise("prepare")
    assert got["word"] == "a.review-2.docx" and got["warnings"] == []
    assert (got["read"]["accepted"], got["read"]["newComments"], got["open"]["total"]) == ((2, 1, 1) if author_worked else (0, 0, 0))
    assert [len(article.comments()[article.ids[n]]["replies"]) for n in ("gap", "source", "flow")] == [1, 1, 1]
    assert not list(events.parent.glob("writes/*.result")) and len(list(events.parent.glob("writes/*.json"))) == 1


def test_a_later_copy_nobody_recorded_is_named(article):
    word = article.review_copy()
    shutil.copy(word, article.folder / "a.review-7.docx")
    [warning] = article.revise("prepare")["warnings"]
    assert "a.review-7.docx" in warning
    _, done = edit(article, "ראה אור", "התפרסם")
    assert done["word"] == "a.review-8.docx"


@pytest.mark.parametrize("start", ["😀 המילה", "𐤀𐤁𐤂 המילה"])
def test_a_note_keeps_its_place_after_letters_that_count_twice(aw, tmp_path, start):
    article = article_with(aw, tmp_path / "proj", [para(run(start + " הראשונה"), NOTE, run(" ואחריה עוד מילים רבות"))])
    text, done = edit(article, "רבות", "מעטות")
    assert text.startswith(start + " הראשונה[^w1] ואחריה")
    assert done["suggestions"] == 1 and texts(root(article.folder / done["word"]))[0] == start + " הראשונה[1] ואחריה עוד מילים מעטות"


def test_line_breaks_in_a_row_inside_a_paragraph_do_not_stop_an_edit(aw, tmp_path):
    breaks = "<w:r><w:br/><w:br/></w:r>"
    article = article_with(aw, tmp_path / "proj", [para(run("שורה ראשונה"), breaks, run("שורה שנייה טובה")), para(run("סוף"))])
    _, done = edit(article, "טובה", "נאה")
    assert done["suggestions"] == 1 and done["notApplied"] == []
    [paragraph, _] = [json.loads(line)["text"] for line in review.dump(str(article.folder / done["word"])).splitlines() if '"body"' in line]
    assert paragraph == "שורה ראשונה\n\nשורה שנייה נאה"


def test_a_picture_before_a_note_does_not_take_its_text(aw, tmp_path):
    article = article_with(aw, tmp_path / "proj", [para(run("מילה"), "<w:r><w:drawing/></w:r>", run(" ועוד"), NOTE, run(" סוף דבר"))])
    text, done = edit(article, "דבר", "העניין")
    assert text.startswith("מילה[^w1] ועוד[^w2] סוף") and "[^w2]: לוי" in text and "[^w1]:" not in text
    assert done["suggestions"] == 1


def test_a_rejected_change_comes_back_only_when_the_author_asks_for_it(article):
    fixes = [{"quote": "ראה אור", "replacement": "התפרסם", "reason": "קצר יותר"}]
    finish = lambda: article.ok("suggest", "finish", "--article", "a.docx", "--run", "r1", "--fixes", article.save("fixes.json", fixes))  # noqa: E731
    word = article.folder / finish()["word"]
    decide_changes(word, "reject")
    for reason in ("קצר יותר", "מדויק יותר"):
        fixes[0]["reason"] = reason
        done = finish()
        assert not done["wrote"] and [m["wanted"] for m in done["notApplied"]] == ["התפרסם"]
        assert "already rejected" in done["notApplied"][0]["why"]
    for n in (2, 3):  # asked for twice, and rejected in between
        _, done = edit(article, "ראה אור", "התפרסם")
        assert done["suggestions"] == 1 and done["word"] == "a.review-{}.docx".format(n)
        decide_changes(article.folder / done["word"], "reject")


# ---------------------------------------------------------------- no reply of the author is ever lost

def delete_words(path, paragraph, threads_too=()):
    """The author empties a paragraph. The marks of the comments in ``threads_too`` go with the text, as when tracking is off."""
    def change(name, tree):
        if name != "word/document.xml":
            return
        p = list(tree.iter(W + "p"))[paragraph]
        for el in list(p.iter(W + "t", W + "delText")):
            el.getparent().remove(el)
        for el in list(tree.iter(W + "commentRangeStart", W + "commentRangeEnd", W + "commentReference")):
            if el.get(W + "id") in threads_too:
                el.getparent().remove(el)
    rewrite(path, change)


def remove_threads(path, bodies):
    """Whole threads leave the file, replies included."""
    seen = [t for t in review.read(str(path))["threads"] if t["body"] in bodies]
    gone = {i for t in seen for i in [t["wordId"]] + [r["wordId"] for r in t["replies"]]}

    def change(name, tree):
        if name == "word/comments.xml":
            for el in [c for c in tree if c.get(W + "id") in gone]:
                tree.remove(el)
        elif name == "word/document.xml":
            for el in list(tree.iter(W + "commentRangeStart", W + "commentRangeEnd", W + "commentReference")):
                if el.get(W + "id") in gone:
                    el.getparent().remove(el)
    rewrite(path, change)


def open_comments(article, got):
    """What the responder is given now, by id."""
    return {c["id"]: c for c in prompt_file(got["responder"]["prompt"], "The open comments")} if got["responder"] else {}


def heard(comments):
    return sorted(r["body"] for c in comments.values() for r in c["replies"] if not r["own"])


def random_replies(aw, folder, seed):
    """Random comments, a revise round whose suggestions change words under them, and an author who replies under any thread, decides, and deletes text."""
    r = random.Random(seed)
    article = Article(aw, folder)
    (folder / ".academic-helper" / "sources.json").unlink()
    paragraphs = [" ".join("מ{}{:03d}".format("אבגדהוזחטי"[(7 * p + i) % 10], 100 * p + i) for i in range(r.randint(6, 12))) for p in range(4)]
    article.first = build(folder / "a.docx", [para(run(t)) for t in paragraphs])

    def words(p):
        tokens = paragraphs[p].split(" ")
        i = r.randrange(len(tokens))
        return " ".join(tokens[i:i + r.randint(1, 4)])

    remarks = []
    for n in range(r.randint(4, 7)):
        p = r.randrange(4)
        remark = dict(reviewer="flow", category="order", kind="problem", severity="medium", part="body", p=p, quote=words(p), body="הערה {}".format(n))
        if r.random() < .5:
            q = r.choice([x for x in range(4) if x != p])
            remark["secondQuote"] = {"part": "body", "p": q, "quote": words(q)}
        else:
            remark.update(category="transition")
        remarks.append(remark)
    article.save("dump.jsonl", review.dump(article.first))
    added = article.ok("comments", "add", "--article", "a.docx", "--comments", article.save("new.json", remarks), "--paragraphs", "dump.jsonl")
    assert added["refused"] == [], seed
    result, word = apply(article.first, plan(comments=[dict(id=i, author="Flow (Claude)", part="body", p=c["p"], quote=c["quote"], body=c["body"]) for i, c in zip(added["added"], remarks)]), folder / "a.review-1.docx")
    article.ok("comments", "mark", "--article", "a.docx", "--result", article.save("result.json", result))
    person_comment(word, 500, "Dana", "הערה שלי", on=r.randrange(4))
    word_saves(word)

    # one suggestion for each paragraph at most; the other comments are answered or asked about
    outcomes, used = [], set()
    asked = open_comments(article, article.revise("prepare"))
    for c in asked.values():
        p = r.randrange(4)
        if p not in used and r.random() < .7:
            used.add(p)
            quote = r.choice([words(p), paragraphs[p]])
            outcomes.append(suggest(c["id"], "הוחלף", (p, quote, r.choice(["נוסח חדש", quote.split(" ")[0] + " ועוד", ""]))))
        else:
            outcomes.append(says(c["id"], r.choice(["answer", "ask-author", "decline"]), "תשובה"))
    state = next((folder / ".academic-helper" / "reviews").glob("*/revise"))
    article.answer(state / "answers" / "responder.txt", {"outcomes": outcomes})
    assert article.revise("check")["ready"], seed
    word = folder / article.revise("build", "--confirm-unchecked", "all")["word"]
    assert "orphaned" not in {c["status"] for c in article.comments().values()}, seed

    there, said = review.read(str(word))["threads"], []
    assert len(there) == len(asked), seed
    replied = r.sample(there, r.randint(1, len(there)))
    for n, thread in enumerate(replied):
        person_comment(word, 600 + n, "Dana", "תגובה {}".format(n), on=r.randrange(4), parent_para=thread["paraId"], para_id="{:08X}".format(0x7000 + n))
        said.append("תגובה {}".format(n))
    if r.random() < .5:
        decide_changes(word, r.choice(["accept", "reject"]))
    if r.random() < .5:
        delete_words(word, r.randrange(4), [t["wordId"] for t in there if r.random() < .5])
    word_saves(word)
    first = open_comments(article, article.revise("prepare"))
    # nothing was answered yet, and now some of the text goes away with the threads on it
    emptied = r.randrange(4)
    taken = {t["body"] for t in review.read(str(word))["threads"] if t["p"] == emptied}
    delete_words(word, emptied)
    remove_threads(word, taken)
    return article, said, first, open_comments(article, article.revise("prepare"))


def test_no_reply_of_the_author_is_ever_lost(aw, tmp_path):
    """Every reply reaches the responder, whatever happened to the words it speaks of. AW_REVISE_AUTHORS sets how many authors are tried."""
    for seed in range(int(os.environ.get("AW_REVISE_AUTHORS", "12"))):
        _, said, first, second = random_replies(aw, tmp_path / str(seed) / "proj", seed)
        assert heard(first) == said, seed
        assert heard(second) == said, seed
        for c in list(first.values()) + list(second.values()):
            assert c["quote"] or c["lostQuote"], seed


def test_our_own_suggestion_over_the_words_of_an_answered_comment_does_not_hide_the_reply_under_it(article):
    article.review_copy()
    (article.folder / ".academic-helper" / "sources.json").unlink()
    got = article.revise("prepare")
    ids = article.ids
    article.answer(got["responder"]["answer"], {"outcomes": [
        suggest(ids["gap"], "קוצר", (3, "לסיכום, השירה", "השירה")), says(ids["source"], "answer", "כך."), says(ids["flow"], "ask-author", "האם להשאיר?")]})
    article.revise("check")
    word = article.folder / article.revise("build", "--confirm-unchecked", "all")["word"]
    assert threads(word)[REMARKS["flow"][5]]["quote"] == ""  # all the words under it wait to be deleted
    assert article.comments()[ids["flow"]]["status"] == "needs-author"
    person_comment(word, 80, "Dana", "כן, להשאיר", parent_para=threads(word)[REMARKS["flow"][5]]["paraId"], para_id="00000ABC")
    word_saves(word)
    asked = open_comments(article, article.revise("prepare"))
    assert list(asked) == [ids["flow"]] and heard(asked) == ["כן, להשאיר"]
    assert (asked[ids["flow"]]["p"], asked[ids["flow"]]["lostQuote"]) == (3, "לסיכום")
    # the text goes, and the thread with it: the answer is told to the author, and nothing is written under another comment
    delete_words(word, 3)
    remove_threads(word, {REMARKS["flow"][5]})
    word_saves(word)
    got = article.revise("prepare")
    assert heard(open_comments(article, got)) == ["כן, להשאיר"]
    article.answer(got["responder"]["answer"], {"outcomes": [says(ids["flow"], "answer", "המשפט כבר נמחק.")]})
    article.revise("check")
    built = article.revise("build")
    assert built["wrote"] is False and "could not be placed" in built["message"] and "המשפט כבר נמחק." in built["message"]
    assert article.revise("prepare")["open"]["total"] == 0
