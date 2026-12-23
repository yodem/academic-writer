"""Every hand-over a skill step makes must end at a file that does the work.

A hand-over is a `/academic-writer:<router> <step>` command (it must end at a phase file of that router)
or a named agent (it must have a file in src/agents).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
SKILLS = SRC / "skills"
ADDRESS = re.compile(r"/academic-writer:([a-z][a-z-]*)(?: ([a-z][a-z-]*))?")
# words that follow a bare command in a sentence and are not a step
PROSE = {"again", "and", "anytime", "changes", "creates", "to"}
# the term's own steps: the courses router sends them to phases/term.md (its rule 3)
TERM_STEPS = {"extract-handoff", "trove-notes", "calendar-sync", "validate"}
AGENT = re.compile(r"(?:`([a-z]+(?:-[a-z]+)*)`|\b(voice-[a-z]+)) agent\b")
RUN_VOICE = re.compile(r"(?:[Rr]un|[Ii]nvoke)\s+(?:the\s+)?`(voice-[a-z]+)")
NAMED_FILE = re.compile(r"(?:phases|references)/([a-z-]+\.md)")


def _text_files():
    for path in SRC.rglob("*"):
        if path.is_file() and path.suffix in {".md", ".py", ".ts", ".json", ".example", ".sh"} \
                and "node_modules" not in path.parts and "dist-test" not in path.parts:
            yield path


def _step_files():
    """The files a step reads: every phase file, and every reference a read file names, followed to the end."""
    todo = list(SKILLS.glob("*/phases/*.md"))
    seen = set(todo)
    while todo:
        path = todo.pop()
        skill = SKILLS / path.relative_to(SKILLS).parts[0]
        for name in NAMED_FILE.findall(path.read_text(encoding="utf-8")):
            for found in (skill / "phases" / name, skill / "references" / name):
                if found.is_file() and found not in seen:
                    seen.add(found)
                    todo.append(found)
    return sorted(seen)


def test_handoff_target_of_every_command_is_a_phase_file():
    bad, walked = [], 0
    for path in _text_files():
        for router, step in ADDRESS.findall(path.read_text(encoding="utf-8")):
            walked += 1
            phases = SKILLS / router / "phases"
            if not phases.is_dir():
                bad.append("%s: no router %s" % (path.relative_to(ROOT), router))
            elif step and step not in PROSE:
                name = "term" if router == "courses" and step in TERM_STEPS else step
                if not (phases / (name + ".md")).is_file():
                    bad.append("%s: %s %s" % (path.relative_to(ROOT), router, step))
    assert walked > 50
    assert not bad, "\n".join(sorted(set(bad)))


def test_handoff_target_of_every_named_agent_exists():
    bad, walked = [], 0
    for path in _step_files():
        text = path.read_text(encoding="utf-8")
        for name in [a or b for a, b in AGENT.findall(text)] + RUN_VOICE.findall(text):
            walked += 1
            if not (SRC / "agents" / (name + ".md")).is_file() and not (SKILLS / "setup" / (name + ".sh")).is_file():
                bad.append("%s: %s" % (path.relative_to(ROOT), name))
    assert walked >= 3
    assert not bad, "\n".join(sorted(set(bad)))
