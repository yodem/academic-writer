"""The review of a whole book: the two agents, the shape of their answers, and the phases against the real program.

The agents follow the rules of test_review_agents.py: Read only, and every example is played through, so a quote must
stand in its paragraph and every JSON must fit src/schemas/book-notes.schema.json. The book is invented.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _awbuild import ROOT, bundle_aw, clean_env  # noqa: E402
from test_review_agents import DEFS, examples, json_lines, output_block, paragraphs, split_agent, starts  # noqa: E402

SRC = ROOT / "src"
PHASES = SRC / "skills" / "write" / "phases"
SCHEMA = json.loads((SRC / "schemas/book-notes.schema.json").read_text(encoding="utf-8"))
MODELS = {"book-reader": "sonnet", "book-reviewer": "opus"}
CHAPTERS = {
    "1-gate.md": "# השער\n\nהשער נבנה בשנת 1870 בידי בני העיר.\n",
    "2-key.md": "# המפתח\n\nהמפתח נמצא בחצר, ואיש לא ידע של מי הוא.\n",
    "10-city.md": "# העיר\n\nהשער נבנה בשנת 1890, לאחר השרפה.\n",
}


def problems(name, value):
    validator = Draft202012Validator({"$ref": "#/$defs/" + name, "$defs": SCHEMA["$defs"]})
    return [f"{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in validator.iter_errors(value)]


# --- the agents -------------------------------------------------------------------------------

@pytest.mark.parametrize("name", MODELS)
def test_frontmatter(name):
    fm, _ = split_agent(name)
    assert set(fm) == {"name", "description", "tools", "model", "omitClaudeMd"}
    assert (fm["name"], fm["model"], fm["tools"]) == (name, MODELS[name], "Read")
    assert fm["omitClaudeMd"] is True
    assert "Use when" in fm["description"] and "NOT for" in fm["description"]
    assert len(fm["description"]) <= 1024


def assert_in_text(paras, entry):
    found = starts(paras[entry["p"]], entry["quote"])
    assert found, f"the quote is not in its paragraph: {entry['quote']}"
    assert len(found) == 1 or "occurrence" in entry


def test_reader_examples():
    _, body = split_agent("book-reader")
    lists = SCHEMA["$defs"]["notes"]["required"]
    seen = {name: [] for name in lists}
    for example in examples(body):
        [notes] = json_lines(example)
        assert problems("notes", notes) == []
        for name in lists:
            for entry in notes[name]:
                assert_in_text(paragraphs(example), entry)
            seen[name] += notes[name]
    assert all(seen.values()), "the examples show an entry of every list"
    shown = output_block(body)
    assert problems("notes", shown) == []
    assert all(entry in seen[name] for name in lists for entry in shown[name])
    assert set(re.findall(r"^- `([a-z]+)`:", body.split("<lists>")[1].split("</lists>")[0], flags=re.MULTILINE)) == set(lists)


def test_reviewer_examples():
    _, body = split_agent("book-reviewer")
    seen, silent = [], 0
    for example in examples(body):
        places = {(chapter, int(p)): text for chapter, p, text in re.findall(r'^Chapter (ch-[0-9a-f]+) "[^"]*", paragraph (\d+): (.*)$', example, flags=re.MULTILINE)}
        order = list(dict.fromkeys(chapter for chapter, _ in places))
        titles = dict(re.findall(r'^Chapter (ch-[0-9a-f]+) "([^"]*)"', example, flags=re.MULTILINE))
        found = json_lines(example)
        silent += not found
        for comment in found:
            assert problems("crossComment", comment) == []
            second = comment["secondQuote"]
            for spot in (comment, second):
                assert starts(places[(spot["chapter"], spot["p"])], spot["quote"]), spot["quote"]
            assert order.index(comment["chapter"]) > order.index(second["chapter"]), "the comment sits in the later chapter"
            assert comment["category"] in DEFS["categories"][comment["reviewer"]]["enum"]
            assert titles[second["chapter"]] in comment["body"], "the other chapter is named by its title"
        seen += found
    assert len(seen) >= 2 and silent >= 1
    shown = output_block(body)
    assert problems("comparison", shown) == []
    assert shown["comments"] and all(comment in seen for comment in shown["comments"])


def test_the_categories_are_those_of_the_logic_and_flow_reviewers():
    cross = SCHEMA["$defs"]["crossComment"]["properties"]
    assert cross["category"]["enum"] == DEFS["categories"]["logic"]["enum"] + DEFS["categories"]["flow"]["enum"]
    Draft202012Validator.check_schema(SCHEMA)
    _, body = split_agent("book-reviewer")
    named = re.findall(r"^- `([a-z-]+)`: ", body.split("<what_to_look_for>")[1].split("</what_to_look_for>")[0], flags=re.MULTILINE)
    assert named and set(named) <= set(cross["category"]["enum"])


@pytest.mark.parametrize("change", [{"secondQuote": None}, {"kind": "keep"}, {"replacement": "אחר"}, {"category": "spelling"}, {"reviewer": "book"}])
def test_the_shape_of_a_cross_chapter_comment_can_fail(change):
    place = {"part": "body", "p": 1, "quote": "א"}
    good = {"reviewer": "logic", "kind": "problem", "category": "contradiction", "severity": "high", "chapter": "ch-1", **place,
            "body": "ב?", "secondQuote": {"chapter": "ch-2", **place}}
    assert problems("crossComment", good) == []
    assert problems("crossComment", {**good, **change})


# --- the phases against the program -----------------------------------------------------------

@pytest.fixture(scope="module")
def aw(tmp_path_factory):
    root = tmp_path_factory.mktemp("aw")
    program = bundle_aw(root)
    for name in ("scripts", "skills"):
        shutil.copytree(SRC / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
    for words in SRC.glob("words-*.md"):
        shutil.copy2(words, root)
    return program


@pytest.fixture
def run(aw, tmp_path):
    project = tmp_path / "proj"
    (project / ".academic-helper").mkdir(parents=True)
    (project / "book").mkdir()
    for name, text in CHAPTERS.items():
        (project / "book" / name).write_text(text, encoding="utf-8")

    def call(*args):
        command = ["node", str(aw), "--project-dir", str(project), "--data-dir", str(tmp_path / "data"), "book", *args]
        return subprocess.run(command, cwd=str(project), capture_output=True, text=True, encoding="utf-8", env=clean_env(), timeout=180)
    return call


def ok(done):
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_every_command_and_flag_the_phases_name_is_accepted(run):
    text = (PHASES / "review.md").read_text(encoding="utf-8")
    commands = set(re.findall(r"`book ([a-z]+)", text))
    assert commands == {"prepare", "confirm", "next", "collect", "checker", "gemini"}
    for command in commands:
        assert "--book is required" in run(command).stderr, command
    usage = run("nothing").stderr
    for flag in re.findall(r"--[a-z-]+", text.split("### B1.")[1].split("### B3.")[0]):
        assert flag in usage or flag in ("--only",), flag
    assert " book prepare --book " in (PHASES / "revise.md").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="pandoc is not installed")
def test_a_folder_from_the_list_to_the_first_agents(run):
    listed = ok(run("prepare", "--book", "book"))
    assert [(c["n"], c["title"]) for c in listed["chapters"]] == [(1, "השער"), (2, "המפתח"), (3, "העיר")]  # 2 before 10
    assert not listed["confirmed"] and listed["round"] == "substance"
    refused = run("next", "--book", "book")
    assert refused.returncode == 2 and "book confirm" in refused.stderr
    ok(run("confirm", "--book", "book"))
    step = ok(run("next", "--book", "book"))
    assert step["step"] == "chapter" and step["chaptersLeft"] == 2
    for agent in step["agents"]:
        assert "1870" not in agent["prompt"]  # paths only
        if agent["agent"] != "general-purpose":
            assert (SRC / "agents" / (agent["agent"].split(":")[1] + ".md")).is_file()
    # the command that was stopped here says the same thing again
    assert [a["answer"] for a in ok(run("next", "--book", "book"))["agents"]] == [a["answer"] for a in step["agents"]]


@pytest.mark.skipif(shutil.which("pandoc") is None, reason="pandoc is not installed")
def test_notes_and_comparison_name_agents_that_exist(run):
    ok(run("confirm", "--book", "book"))
    seen = []
    for _ in range(12):
        step = ok(run("next", "--book", "book"))
        if step["step"] == "done":
            break
        for agent in step["agents"]:
            seen.append(agent["agent"])
            rows = [json.loads(line) for line in Path(re.search(r": (/.+|[A-Z]:.+)$", agent["prompt"].splitlines()[0]).group(1)).read_text(encoding="utf-8").splitlines()] if "book-reader" in agent["agent"] else []
            answer = "[]"
            if rows:
                entry = {"part": "body", "p": rows[1]["p"], "quote": rows[1]["text"], "text": "טענה"}
                answer = json.dumps({**{name: [] for name in SCHEMA["$defs"]["notes"]["required"]}, "thesis": [entry]}, ensure_ascii=False)
            elif "book-reviewer" in agent["agent"]:
                answer = json.dumps({"summary": {"thesis": "ת", "promises": [], "balance": "א", "decisions": []}, "comments": []}, ensure_ascii=False)
            path = Path(agent["answer"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("```json\n" + answer + "\n```\n", encoding="utf-8")
        ok(run("collect", "--book", "book"))
    assert step["step"] == "done"
    for name in MODELS:
        assert "academic-writer:" + name in seen and (SRC / "agents" / (name + ".md")).is_file()
