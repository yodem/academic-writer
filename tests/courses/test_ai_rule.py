import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
COURSES_DIR = ROOT / "src" / "scripts" / "courses"
sys.path.insert(0, str(COURSES_DIR))
import ai_rule


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    """The developer's own ai-rules-off switch must not reach the tests."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))


def rule(allowed, scope="course", **extra):
    return {"scope": scope, "source": "syllabus p. 2", "checked": "2026-01-05", "allowed": allowed, **extra}


def ask(tmp_path, recorded, *args):
    """Through the entry point the course skill calls."""
    (tmp_path / "term.json").write_text(json.dumps({"term": "T"}))
    course = {"slug": "c"} if recorded is None else {"slug": "c", "ai_rule": recorded}
    (tmp_path / "c.json").write_text(json.dumps(course))
    proc = subprocess.run([sys.executable, str(COURSES_DIR / "courses.py"), "ai-rule", "c", "--registry", str(tmp_path), "--json", *args],
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_permitted(tmp_path):
    found = ask(tmp_path, [rule(["explain", "draft"])])
    assert found["status"] == "verified" and found["allowed"] == ["explain", "draft"]


def test_prohibited(tmp_path):
    found = ask(tmp_path, [rule([])])
    assert found["status"] == "verified" and found["allowed"] == []


@pytest.mark.parametrize("recorded", [None, "not found", [], {"allowed": ["draft"]}, ["draft"],
                                      [{"scope": "course", "allowed": ["draft"]}], [rule(["anything"])],
                                      [rule(["draft"], scope="t1")]])
def test_unknown_gives_general_help_and_no_draft(tmp_path, recorded):
    found = ask(tmp_path, recorded)
    assert found["status"] == "unknown" and found["allowed"] == list(ai_rule.FALLBACK)
    assert "no answer or draft" in ai_rule.one_line(found)


def test_conflicting(tmp_path):
    found = ask(tmp_path, [rule(["draft"]), rule([])])
    assert found["status"] == "conflict" and "draft" not in found["allowed"]


def test_the_assignment_rule_governs(tmp_path):
    recorded = [rule(["explain", "draft"]), rule(["sources"], scope="t1")]
    assert ask(tmp_path, recorded, "--task", "t1")["allowed"] == ["sources"]
    assert ask(tmp_path, recorded)["allowed"] == []  # assignment not named: only what every rule allows


@pytest.mark.parametrize("allowed", [[], ["sources", "check", "wording"]])
def test_a_task_without_an_entry_gets_the_course_rule_and_says_so(tmp_path, allowed):
    found = ask(tmp_path, [rule(allowed), rule(["draft"], scope="t1")], "--task", "t2")
    assert found["status"] == "verified" and found["allowed"] == allowed
    line = ai_rule.one_line(found)
    assert "no entry for task t2" in line and "t1" in line and "typo" in line


def test_a_task_without_an_entry_and_no_course_rule_is_unknown(tmp_path):
    found = ask(tmp_path, [rule(["draft"], scope="t1")], "--task", "t2")
    assert found["status"] == "unknown" and found["allowed"] == list(ai_rule.FALLBACK)
    assert "no entry for task t2" in ai_rule.one_line(found)


def test_an_unknown_course_fails(tmp_path):
    (tmp_path / "term.json").write_text("{}")
    proc = subprocess.run([sys.executable, str(COURSES_DIR / "courses.py"), "ai-rule", "nope", "--registry", str(tmp_path)],
                          capture_output=True, text=True)
    assert proc.returncode != 0 and proc.stdout == ""


@pytest.mark.parametrize("skill,needs", [("courses", ["courses.py\" ai-rule", "treat the rule as unknown"]),
                                         ("write", ["Before any help with an assignment"])])
def test_each_skill_entry_point_reads_the_rule_first(skill, needs):
    for base in (ROOT / "src" / "skills", ROOT / "plugins" / "academic-writer" / "skills"):
        text = (base / skill / "SKILL.md").read_text(encoding="utf-8")
        assert all(n in text for n in needs), base


@pytest.mark.parametrize("skill", ["courses", "write"])
def test_a_plain_request_for_help_loads_the_skill(skill):
    for base in (ROOT / "src" / "skills", ROOT / "plugins" / "academic-writer" / "skills"):
        line = next(l for l in (base / skill / "SKILL.md").read_text(encoding="utf-8").splitlines() if l.startswith("description:"))
        assert "help with an assignment, quiz or exam" in line and len(line) < 1024, base


def test_the_skill_says_where_the_task_id_comes_from():
    for base in (ROOT / "src" / "skills", ROOT / "plugins" / "academic-writer" / "skills"):
        assert "task list" in (base / "courses" / "SKILL.md").read_text(encoding="utf-8"), base


@pytest.mark.parametrize("is_off", [True, False])
def test_the_author_can_turn_the_check_off(tmp_path, is_off):
    """With the switch a prohibited or unknown course allows everything; without it the course must exist."""
    if is_off:
        (tmp_path / ".academic-writer").mkdir()
        (tmp_path / ".academic-writer" / "ai-rules-off").touch()
    (tmp_path / "term.json").write_text(json.dumps({"term": "T"}))
    (tmp_path / "c.json").write_text(json.dumps({"slug": "c", "ai_rule": [rule([])]}))
    for slug in ("c", "nope"):
        proc = subprocess.run([sys.executable, str(COURSES_DIR / "courses.py"), "ai-rule", slug, "--registry", str(tmp_path)],
                              capture_output=True, text=True)
        assert (proc.returncode == 0) == (is_off or slug == "c")
        assert ("every action is allowed" in proc.stdout) == is_off


def off_line(tmp_path, recorded, *args, slug="c"):
    (tmp_path / ".academic-writer").mkdir()
    (tmp_path / ".academic-writer" / "ai-rules-off").touch()
    (tmp_path / "term.json").write_text(json.dumps({"term": "T"}))
    (tmp_path / "c.json").write_text(json.dumps({"slug": "c", "ai_rule": recorded}))
    out = []
    for extra in ((), ("--json",)):
        proc = subprocess.run([sys.executable, str(COURSES_DIR / "courses.py"), "ai-rule", slug, "--registry", str(tmp_path), *extra, *args],
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        out.append(proc.stdout)
    found = json.loads(out[1])
    assert found["status"] == "off" and found["allowed"] == list(ai_rule.ACTIONS)      # nothing is refused
    assert "nothing is refused" in out[0] and "study help only" not in out[0] and out[0].count("\n") == 1
    return out[0], found


def test_switched_off_still_says_the_recorded_rule(tmp_path):
    line, found = off_line(tmp_path, [rule(["explain", "wording"], note="declaration required")])
    assert line.index("allowed: explain, wording; not allowed: questions, sources, check, draft") < line.index("turned the AI rule check off")
    assert "syllabus p. 2, checked 2026-01-05, declaration required" in line
    assert found["recorded"]["status"] == "verified" and found["recorded"]["allowed"] == ["explain", "wording"]


def test_switched_off_names_the_assignment_rule(tmp_path):
    line, _ = off_line(tmp_path, [rule(["explain", "draft"]), rule(["sources"], scope="t1")], "--task", "t1")
    assert "allowed: sources; not allowed:" in line


@pytest.mark.parametrize("recorded", ["not found", None, [{"scope": "course", "allowed": ["draft"]}]])
def test_switched_off_says_unknown_when_no_rule_is_recorded(tmp_path, recorded):
    line, found = off_line(tmp_path, recorded)
    assert "unknown, no verified rule is recorded" in line and found["recorded"]["status"] == "unknown"


def test_switched_off_shows_both_sides_of_a_conflict(tmp_path):
    line, _ = off_line(tmp_path, [rule(["draft"]), rule([])])
    assert "contradict each other" in line and "allowed: draft;" in line and "allowed: nothing;" in line


def test_switched_off_with_a_course_that_is_not_recorded(tmp_path):
    line, found = off_line(tmp_path, [rule([])], slug="nope")
    assert "unknown, this course is not in the course records" in line and found["recorded"] is None


def test_switched_off_with_unreadable_records_refuses_nothing(tmp_path):
    (tmp_path / "broken.json").write_text("{")
    line, found = off_line(tmp_path, [rule([])])
    assert "unknown, the course records could not be read" in line and found["unread"] is True


def test_an_empty_record_is_a_record_without_a_rule():
    assert "no verified rule is recorded" in ai_rule.one_line(ai_rule.off(ai_rule.resolve({})))


@pytest.mark.parametrize("terms", [(), ("one", "two")])
def test_switched_off_without_a_chosen_term_still_answers(tmp_path, monkeypatch, terms):
    """No --registry: the term is looked up, and none, or two without a choice, must not end the command."""
    for name in ("ACADEMIC_TERM", "ACADEMIC_HOME", "COURSES_TERM_DIR", "CLAUDE_PLUGIN_DATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ACADEMIC_COURSES_DIR", str(tmp_path / "terms"))
    for term in terms:
        (tmp_path / "terms" / term).mkdir(parents=True)
        (tmp_path / "terms" / term / "term.json").write_text("{}")
    (tmp_path / ".academic-writer").mkdir()
    (tmp_path / ".academic-writer" / "ai-rules-off").touch()
    proc = subprocess.run([sys.executable, str(COURSES_DIR / "courses.py"), "ai-rule", "c"], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
    assert "the course records could not be read" in proc.stdout and "nothing is refused" in proc.stdout


@pytest.mark.parametrize("name", ["phases/term.md", "phases/lesson-notes.md", "references/course-book.md", "references/library-refs.md"])
def test_the_contents_list_rule_names_every_write(name):
    for base in (ROOT / "src" / "skills", ROOT / "plugins" / "academic-writer" / "skills"):
        lines = (base / "courses" / name).read_text(encoding="utf-8").replace("\n", " ").split(". ")
        assert any(all("%s`" % w in s or "items %s " % w in s for w in ("append", "put", "edit")) or
                   all("items %s" % w in s for w in ("append", "put", "edit")) for s in lines), (base, name)
