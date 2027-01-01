"""The citation check's test set is sound, its grader counts strictly, and a missing verdict is never a pass."""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVAL = ROOT / "evals" / "citation-audit"
sys.path.insert(0, str(ROOT / "evals" / "graders"))
import citation_audit  # noqa: E402

EXPECTED = {"a/0": {"verdict": "fail", "class": "number"}, "a/1": {"verdict": "pass"}}


def _score(*results):
    return citation_audit.score([{"unit": "a", "results": list(results)}], EXPECTED)


def test_an_error_is_caught_only_by_one_clear_verdict():
    good = {"paragraphIndex": 1, "verdict": "PASS"}
    for verdict, caught in (("FAIL", 1), ("PARTIAL", 1), ("PASS", 0), ("", 0)):
        kinds, missed, alarms, right = _score({"paragraphIndex": 0, "verdict": verdict}, good)
        assert kinds == {"number": [caught, 1]} and len(missed) == 1 - caught and not alarms and right == 1, verdict
    twice = [{"paragraphIndex": 0, "verdict": "FAIL"}] * 2
    assert _score(*twice, good)[0] == {"number": [0, 1]}


def test_an_audit_without_an_answer_misses_everything_and_an_alarm_is_counted():
    kinds, missed, alarms, _ = _score()
    assert kinds == {"number": [0, 1]} and len(missed) == 1 and len(alarms) == 1
    assert len(_score({"paragraphIndex": 1, "verdict": "FAIL"})[2]) == 1


def test_every_paragraph_has_an_expected_answer_and_cites_a_page_that_exists():
    pages = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in (EVAL / "fixture" / "pages").glob("*.json")}
    assert pages and all(book["license"] and book["edition"] for book in pages.values())
    for cases, answers in (("cases.json", "expected.json"), ("long-cases.json", "long-expected.json")):
        units = json.loads((EVAL / "fixture" / cases).read_text(encoding="utf-8"))
        expected = json.loads((EVAL / "fixture" / answers).read_text(encoding="utf-8"))
        assert set(expected) == {"%s/%d" % (unit, i) for unit, rows in units.items() for i in range(len(rows))}
        assert {row["verdict"] for row in expected.values()} == {"pass", "fail"}
        for key in re.findall(r"\[\^(src-[a-z]+)#", json.dumps(units)):
            assert key in pages, key


def test_the_saved_run_still_scores_clean():
    rows = json.loads((EVAL / "last-run.json").read_text(encoding="utf-8"))
    expected = json.loads((EVAL / "fixture" / "expected.json").read_text(encoding="utf-8"))
    kinds, missed, alarms, _ = citation_audit.score(rows, expected)
    assert kinds and not missed and not alarms


def test_a_paragraph_without_a_verdict_is_asked_again_never_redrafted_or_passed():
    phases = ROOT / "src" / "skills" / "write" / "phases"
    new = (phases / "new.md").read_text(encoding="utf-8")
    assert "No verdict is not a failed citation" in new and "unanswered" in new and "never\n  call it passed" in new
    for name in ("edit.md", "edit-section.md"):
        text = (phases / name).read_text(encoding="utf-8")
        assert "still has no verdict was not checked" in text, name
    auditor = (ROOT / "src" / "agents" / "auditor.md").read_text(encoding="utf-8")
    assert "Your last message is the verdicts themselves" in auditor
