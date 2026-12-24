"""The review phase against the real program: every command and agent it names exists, and a Markdown article
goes to a right-to-left Word file with footnotes and comes back with the reviewers' comments.

The article and the agents' answers are invented. `aw` is bundled from src/cli (tests/_awbuild.py).
"""

import json
import pathlib
import re
import shutil
import subprocess
import sys
import zipfile

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from _awbuild import ROOT, bundle_aw, clean_env  # noqa: E402

SRC = ROOT / "src"
PHASES = SRC / "skills" / "write" / "phases"
ARTICLE = """# מבוא

המשורר כתב את שיריו בלילה, ולכן שירתו אפלה.[^1]

הדפוס הראשון ראה אור בעיר של של הצפון.

[^1]: ראו כהן, שירי לילה, עמ' 12.
"""


@pytest.fixture(scope="module")
def aw(tmp_path_factory):
    # laid out as the built plugin is: aw finds its scripts and the scorecard next to bin/
    root = tmp_path_factory.mktemp("aw")
    program = bundle_aw(root)
    for name in ("scripts", "skills"):
        shutil.copytree(SRC / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
    for words in SRC.glob("words-*.md"):
        shutil.copy2(words, root)
    return program


@pytest.fixture
def project(tmp_path):
    root = tmp_path / "proj"
    (root / ".academic-helper").mkdir(parents=True)
    (root / ".academic-helper" / "profile.md").write_text("---\ntargetLanguage: Hebrew\n---\n", encoding="utf-8")
    (root / "articles").mkdir()
    (root / "articles" / "a.md").write_text(ARTICLE, encoding="utf-8")
    return root


def review(aw, project, *args):
    command = ["node", str(aw), "--project-dir", str(project), "--data-dir", str(project.parent / "data"), "review", *args]
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", env=clean_env(), timeout=180)


def ok(done):
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def named_commands(text):
    return set(re.findall(r"`review (\w+)", text))


def test_every_command_and_flag_the_phases_name_is_accepted(aw, project):
    text = (PHASES / "review.md").read_text(encoding="utf-8")
    commands = named_commands(text)
    assert {"prepare", "collect", "gemini", "checker", "build"} <= commands
    for command in commands:
        done = review(aw, project, command)  # no --article: a known command asks for it, an unknown one lists the commands
        assert "--article is required" in done.stderr, (command, done.stderr)
    for flag in ("--round", "--only", "--gemini-only", "--apply", "--retry"):
        assert flag in text
    proofread = (PHASES / "proofread.md").read_text(encoding="utf-8")
    assert "--only proofread" in proofread


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="pandoc is not installed")
def test_markdown_to_word_to_comments(aw, project):
    plan = ok(review(aw, project, "prepare", "--article", "articles/a.md", "--only", "logic"))
    word = project / plan["word"]
    assert plan["created"] and word.name == "a.docx"
    with zipfile.ZipFile(word) as archive:
        assert "<w:bidi" in archive.read("word/document.xml").decode("utf-8")
        assert "שירי לילה" in archive.read("word/footnotes.xml").decode("utf-8")
    [agent] = plan["agents"]
    assert (SRC / "agents" / (agent["agent"].split(":")[1] + ".md")).is_file()
    dump = pathlib.Path(agent["prompt"].split("The article: ")[1])
    rows = [json.loads(line) for line in dump.read_text(encoding="utf-8").splitlines()]
    quote = "ולכן שירתו אפלה"
    comment = {"reviewer": "logic", "part": "body", "p": next(r["p"] for r in rows if quote in r["text"]), "quote": quote,
               "kind": "problem", "category": "reasoning-gap", "severity": "high", "body": "מה מקשר בין הלילה לאפלה?"}
    answer = pathlib.Path(agent["answer"])
    answer.parent.mkdir(parents=True, exist_ok=True)
    answer.write_text("```json\n" + json.dumps([comment], ensure_ascii=False) + "\n```\n", encoding="utf-8")
    assert ok(review(aw, project, "collect", "--article", "articles/a.md"))["reviewers"]["logic"]["added"] == 1

    checker = ok(review(aw, project, "checker", "--article", "articles/a.md"))
    assert (SRC / "agents" / (checker["agent"].split(":")[1] + ".md")).is_file()
    asked = json.loads(pathlib.Path(checker["prompt"].split("The comments: ")[1]).read_text(encoding="utf-8"))
    pathlib.Path(checker["answer"]).write_text(json.dumps(
        {"verdicts": [{"id": c["id"], "verdict": "keep", "reason": "כן"} for c in asked]}, ensure_ascii=False), encoding="utf-8")
    ok(review(aw, project, "checker", "--article", "articles/a.md", "--apply"))

    built = ok(review(aw, project, "build", "--article", "articles/a.md"))
    assert built["wrote"] and built["word"] == "articles/a.review-1.docx"
    with zipfile.ZipFile(project / built["word"]) as archive:
        assert comment["body"] in archive.read("word/comments.xml").decode("utf-8")
    assert "/academic-writer:write revise" in built["message"]
    assert word.is_file()  # the Word file the review started from is left as it was


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="pandoc is not installed")
def test_every_reviewer_the_plan_names_has_an_agent_and_citations_need_sources(aw, project):
    (project / ".academic-helper" / "sources.json").write_text("[]", encoding="utf-8")
    plan = ok(review(aw, project, "prepare", "--article", "articles/a.md", "--round", "all"))
    assert {a["reviewer"] for a in plan["agents"]} == {"logic", "flow", "citations", "scorecard", "hebrew", "grammar", "proofread"}
    for agent in plan["agents"]:
        if agent["agent"] != "general-purpose":
            assert (SRC / "agents" / (agent["agent"].split(":")[1] + ".md")).is_file(), agent["agent"]
        assert "אפלה" not in agent["prompt"]  # paths only, never the article
    (project / ".academic-helper" / "sources.json").unlink()
    bare = ok(review(aw, project, "prepare", "--article", "articles/a.md", "--round", "substance"))
    assert [n["reviewer"] for n in bare["notRun"]] == ["citations"]


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="pandoc is not installed")
def test_every_agent_of_a_round_can_only_read_and_the_scorer_is_none_of_the_measured_ones(aw, project):
    (project / ".academic-helper" / "sources.json").write_text("[]", encoding="utf-8")
    plan = ok(review(aw, project, "prepare", "--article", "articles/a.md", "--round", "all"))
    agents = {a["reviewer"]: a["agent"] for a in plan["agents"]}
    assert all(name.startswith("academic-writer:") for name in agents.values()), agents
    file = SRC / "agents" / (agents["scorecard"].split(":")[1] + ".md")
    assert "\ntools: Read\n" in file.read_text(encoding="utf-8")
    measured = json.loads((ROOT / "evals" / "review-comments" / "last-run.json").read_text(encoding="utf-8"))
    sys.path.insert(0, str(ROOT / "evals" / "graders"))
    from review_comments import PROMPTS
    assert file not in {p for pattern in PROMPTS for p in ROOT.glob(pattern)} and file.name not in json.dumps(measured)
