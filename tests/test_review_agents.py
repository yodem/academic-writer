"""The review agents: five reviewers, the second reader and the responder (step 5).

Two things may never drift: the reviewers' instructions from the prompt files that the Gemini
route sends, and every JSON example from src/schemas/review-comment.schema.json. The examples are
also played through: a quote must stand in its paragraph and an edit must be one that can be made.
"""

import json
import re
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parent.parent
AGENTS = ROOT / "src" / "agents"
PROMPTS = ROOT / "src" / "cli" / "src" / "prompts"
SCHEMA = json.loads((ROOT / "src/schemas/review-comment.schema.json").read_text(encoding="utf-8"))
DEFS = SCHEMA["$defs"]

LANES = {"logic": "opus", "flow": "opus", "hebrew": "sonnet", "grammar": "sonnet", "proofread": "sonnet"}
MODELS = {**{f"{lane}-reviewer": model for lane, model in LANES.items()},
          "comment-checker": "opus", "comment-responder": "opus"}
WRAPPER = "<!-- wrapper"


# --- reading the agents -----------------------------------------------------------------------

def split_agent(name):
    text = (AGENTS / f"{name}.md").read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", text, flags=re.DOTALL)
    assert match, f"{name} has no frontmatter"
    return yaml.safe_load(match.group(1)), match.group(2)


def prompt_shared(text):
    """The part of a prompt file that both routes use: everything before the wrapper line."""
    lines = text.splitlines(keepends=True)
    marks = [i for i, line in enumerate(lines) if line.startswith(WRAPPER)]
    assert len(marks) == 1, "a prompt file has exactly one wrapper line"
    return "".join(lines[:marks[0]]).rstrip()


def agent_shared(body):
    """The same part in an agent: between the title and the agent's own Input section."""
    match = re.match(r"\n*# [^\n]+\n\n(.*?)\n\n## Input\n", body, flags=re.DOTALL)
    assert match, "an agent is: title, shared text, ## Input, ## Output"
    return match.group(1)


def examples(body):
    found = re.findall(r"^<example>\n(.*?)^</example>$", body, flags=re.DOTALL | re.MULTILINE)
    assert found, "no examples"
    return found


def paragraphs(example):
    """{p: text}, from "Paragraph N: ..." lines and from a "Headings: N "title", ..." line."""
    out = {int(p): text for p, text in re.findall(r"^Paragraph (\d+): (.*)$", example, flags=re.MULTILINE)}
    for line in re.findall(r"^Headings: (.*)$", example, flags=re.MULTILINE):
        out.update({int(p): text for p, text in re.findall(r'(\d+) "([^"]*)"', line)})
    return out


def json_lines(example):
    return [json.loads(line) for line in example.splitlines() if line.startswith("{")]


def output_block(body):
    """The one fenced JSON block, which shows the shape of the answer."""
    blocks = re.findall(r"^```json\n(.*?)^```$", body, flags=re.DOTALL | re.MULTILINE)
    assert len(blocks) == 1, f"expected one json block, found {len(blocks)}"
    return json.loads(blocks[0])


# --- checking JSON ----------------------------------------------------------------------------

def check_shape(name, value):
    validator = Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": DEFS})
    problems = [f"{'/'.join(map(str, e.absolute_path))}: {e.message}" for e in validator.iter_errors(value)]
    assert not problems, problems


def starts(text, quote):
    """Where the quote stands, overlapping appearances counted, as the contract says."""
    return [i for i in range(len(text)) if text.startswith(quote, i)]


def locate(paras, place):
    assert place["part"] == "body" and place["p"] in paras, f"no such paragraph: {place}"
    found = starts(paras[place["p"]], place["quote"])
    assert found, f"the quote is not in its paragraph: {place['quote']}"
    if "occurrence" not in place:
        assert len(found) == 1, f"the quote appears {len(found)} times: {place['quote']}"
    start = found[place.get("occurrence", 1) - 1]
    return start, start + len(place["quote"])


def assert_not_in_quotation(text, start, end):
    marks = [m.start() for m in re.finditer('"', text)
             if not re.match(r'[א-ת]"[א-ת]', text[max(m.start() - 1, 0):m.start() + 2])]
    for opening, closing in zip(marks[::2], marks[1::2]):
        assert end <= opening or start > closing, f"edit inside a quotation: {text[start:end]}"


def check_comment(paras, comment):
    check_shape("newComment", comment)
    reviewer = comment["reviewer"]
    assert comment["category"] in DEFS["categories"][reviewer]["enum"], comment["category"]
    if comment["category"] in DEFS["twoQuotes"]["enum"]:
        assert "secondQuote" in comment
    locate(paras, comment)
    if "secondQuote" in comment:
        locate(paras, comment["secondQuote"])
    if "replacement" in comment:
        assert reviewer not in DEFS["noReplacement"]["enum"], f"{reviewer} never edits"
        assert comment["kind"] == "problem"
        assert comment["replacement"] != comment["quote"]


def check_open_comment(paras, comment):
    """A comment as the checker and the responder get it: a new comment, its id and its thread."""
    check_shape("commentId", comment["id"])
    for reply in comment.get("replies", []):
        check_shape("reply", reply)
    check_comment(paras, {k: v for k, v in comment.items() if k not in ("id", "replies")})


def read_exchange(example, key):
    """An example of the checker or the responder: the comments it got and the answer it gave."""
    *comments, answer = json_lines(example)
    assert comments and set(answer) == {key}
    assert not any(key in comment for comment in comments)
    assert [row["id"] for row in answer[key]] == [comment["id"] for comment in comments]
    return comments, answer


# --- the files --------------------------------------------------------------------------------

@pytest.mark.parametrize("name", MODELS)
def test_frontmatter(name):
    fm, _ = split_agent(name)
    assert set(fm) == {"name", "description", "tools", "model", "omitClaudeMd"}
    assert (fm["name"], fm["model"], fm["tools"]) == (name, MODELS[name], "Read")
    assert fm["omitClaudeMd"] is True
    assert "Use when" in fm["description"] and "NOT for" in fm["description"]
    assert len(fm["description"]) <= 1024


@pytest.mark.parametrize("lane", LANES)
def test_reviewer_carries_the_prompt_word_for_word(lane):
    prompt = (PROMPTS / f"review-{lane}.md").read_text(encoding="utf-8")
    _, body = split_agent(f"{lane}-reviewer")
    assert agent_shared(body) == prompt_shared(prompt), (
        f"src/agents/{lane}-reviewer.md and review-{lane}.md differ: "
        "copy everything before the wrapper line of the prompt into the agent")
    assert WRAPPER not in body


def test_a_changed_word_in_the_prompt_is_noticed():
    prompt = (PROMPTS / "review-logic.md").read_text(encoding="utf-8")
    _, body = split_agent("logic-reviewer")
    assert agent_shared(body) != prompt_shared(prompt.replace("always", "never", 1))


@pytest.mark.parametrize("lane", LANES)
def test_reviewer_lists_exactly_the_categories_of_the_contract(lane):
    _, body = split_agent(f"{lane}-reviewer")
    yours = re.search(r"<yours>(.*?)</yours>", body, flags=re.DOTALL).group(1)
    assert re.findall(r"^- `([a-z-]+)`:", yours, flags=re.MULTILINE) == DEFS["categories"][lane]["enum"]


# --- the examples -----------------------------------------------------------------------------

@pytest.mark.parametrize("lane", LANES)
def test_reviewer_examples(lane):
    _, body = split_agent(f"{lane}-reviewer")
    seen, silent = [], 0
    for example in examples(body):
        paras, comments = paragraphs(example), json_lines(example)
        silent += not comments
        for comment in comments:
            assert comment["reviewer"] == lane
            check_comment(paras, comment)
            if "replacement" in comment:
                assert_not_in_quotation(paras[comment["p"]], *locate(paras, comment))
        seen += comments
    assert len(seen) >= 3 and silent >= 1, "examples show comments, and a passage that needs none"
    shown = output_block(body)
    check_shape("newComments", shown)
    assert shown and all(comment in seen for comment in shown), "the output shows an example from above"


def test_checker_examples():
    _, body = split_agent("comment-checker")
    verdicts = []
    for example in examples(body):
        comments, answer = read_exchange(example, "verdicts")
        for comment in comments:
            check_open_comment(paragraphs(example), comment)
        check_shape("checkerVerdicts", answer)
        verdicts += answer["verdicts"]
    assert 3 <= len(examples(body)) <= 5
    assert {row["verdict"] for row in verdicts} == {"keep", "doubt"}
    shown = output_block(body)
    check_shape("checkerVerdicts", shown)
    assert all(row in verdicts for row in shown["verdicts"])


def test_responder_examples():
    _, body = split_agent("comment-responder")
    outcomes = []
    for example in examples(body):
        paras = paragraphs(example)
        comments, answer = read_exchange(example, "outcomes")
        for comment in comments:
            check_open_comment(paras, comment)
        check_shape("responderPlan", answer)
        check_plan(paras, comments, answer["outcomes"])
        outcomes += answer["outcomes"]
    assert 3 <= len(examples(body)) <= 5
    assert {row["outcome"] for row in outcomes} == set(DEFS["outcome"]["properties"]["outcome"]["enum"])
    shown = output_block(body)
    check_shape("responderPlan", shown)
    assert all(row in outcomes for row in shown["outcomes"])


def check_plan(paras, comments, outcomes):
    """The rules the schema leaves to code: who may have edits, and edits that can all be made."""
    reviewer = {comment["id"]: comment["reviewer"] for comment in comments}
    spans = {}
    for row in outcomes:
        if row["outcome"] == "suggest":
            assert row.get("edits") and isinstance(row.get("touchesCitation"), bool), row["id"]
        else:
            assert "edits" not in row and "touchesCitation" not in row, row["id"]
        assert not (row["outcome"] == "decline" and reviewer[row["id"]] == "author")
        for edit in row.get("edits", []):
            start, end = locate(paras, edit)
            assert edit["replacement"] != edit["quote"]
            assert_not_in_quotation(paras[edit["p"]], start, end)
            # The same edit may solve two comments; two different ones may not meet.
            spans[(edit["p"], start, end)] = spans.get((edit["p"], start, end), edit["replacement"])
            assert spans[(edit["p"], start, end)] == edit["replacement"], "two replacements for one span"
    ordered = sorted(spans)
    for (p, _, end), (next_p, next_start, _) in zip(ordered, ordered[1:]):
        assert p != next_p or end <= next_start, "edits overlap"


@pytest.mark.parametrize("change, message", [
    ({"quote": "שער פתוח"}, "not in its paragraph"),
    ({"quote": "שער"}, "appears 2 times"),
    ({"quote": "נעול", "replacement": "סגור"}, "inside a quotation"),
])
def test_the_example_checks_can_fail(change, message):
    paras = {1: 'השער הוא "שער נעול" בסיפור.'}
    edit = {"part": "body", "p": 1, "quote": "בסיפור", "replacement": "בסיפורים", **change}
    row = {"id": "c-000000000001", "outcome": "suggest", "reply": "כך.", "edits": [edit], "touchesCitation": False}
    with pytest.raises(AssertionError, match=message):
        check_plan(paras, [{"id": row["id"], "reviewer": "logic"}], [row])
