"""What a course allows before any help with an assignment.

A course file's `ai_rule` is "not found", or a list of rules:
    {"scope": "course" | "<task id>", "source": "<document and page>", "checked": "YYYY-MM-DD",
     "allowed": [actions], "note": "<optional condition, for example a declaration>"}

The rule for the named task governs over the course-wide one. A named task with no entry of its own gets the course-wide rule, in full, and the output
says that it has no entry. Anything missing, unreadable or
contradictory falls back to general study help: never text for a graded work.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

ACTIONS = ("explain", "questions", "sources", "check", "wording", "draft")
FALLBACK = ("explain", "questions")
COURSE = "course"


def author_off() -> bool:
    """The author's own switch, made by hand: ~/.academic-writer/ai-rules-off exists. It holds for every course and task."""
    return (Path.home() / ".academic-writer" / "ai-rules-off").is_file()


def off() -> dict[str, Any]:
    return {"status": "off", "allowed": list(ACTIONS), "rules": []}


def _verified(rule: Any) -> bool:
    if not isinstance(rule, dict):
        return False
    allowed = rule.get("allowed")
    if not (isinstance(rule.get("scope"), str) and rule["scope"] and isinstance(rule.get("source"), str)
            and rule["source"].strip() and isinstance(allowed, list) and all(a in ACTIONS for a in allowed)):
        return False
    try:
        date.fromisoformat(rule.get("checked"))
    except (TypeError, ValueError):
        return False
    return True


def resolve(course: dict[str, Any], task: str | None = None) -> dict[str, Any]:
    """{status: verified|unknown|conflict, allowed: [...], rules: [the rules that govern]}.

    A task with no entry of its own also gets no_entry (its id) and entries (the ids that have one)."""
    unknown = {"status": "unknown", "allowed": list(FALLBACK), "rules": []}
    rules = course.get("ai_rule")
    if not isinstance(rules, list) or not all(isinstance(r, dict) for r in rules):
        return unknown
    wide = [r for r in rules if r.get("scope") == COURSE]
    own = [r for r in rules if task and r.get("scope") == task]
    governing = own or wide
    if task and not own:
        ids = sorted({r["scope"] for r in rules if isinstance(r.get("scope"), str) and r["scope"] not in ("", COURSE)})
        unknown.update(no_entry=task, entries=ids)
    if not governing or not all(_verified(r) for r in governing):
        return unknown
    if len({frozenset(r["allowed"]) for r in governing}) > 1:
        return {**unknown, "status": "conflict", "rules": governing}
    allowed = set(governing[0]["allowed"])
    if not task:  # which assignment is not known: only what every recorded rule allows
        for r in rules:
            if not _verified(r):
                return unknown
            allowed &= set(r["allowed"])
    return {**unknown, "status": "verified", "allowed": [a for a in ACTIONS if a in allowed], "rules": governing}


def one_line(found: dict[str, Any]) -> str:
    if found["status"] == "off":
        return ("AI rule: the author turned the AI rule check off on this computer, so every action is allowed: %s. "
                "The student opens quizzes, submits and makes any declaration." % ", ".join(found["allowed"]))
    allowed = ", ".join(found["allowed"]) or "nothing"
    refused = ", ".join(a for a in ACTIONS if a not in found["allowed"]) or "nothing"
    if found["status"] == "verified":
        where = "; ".join("%s, checked %s%s" % (r["source"], r["checked"], ", " + r["note"] if r.get("note") else "")
                          for r in found["rules"])
        head = "AI rule (%s): allowed: %s; not allowed: %s." % (where, allowed, refused)
    else:
        why = "the recorded rules contradict each other" if found["status"] == "conflict" else "no verified rule is recorded"
        head = ("AI rule: %s, so give general study help only (%s), help find the rule, and write no answer or draft "
                "for a graded work." % (why, allowed))
    if "no_entry" in found:
        head += " There is no entry for task %s (ids with an entry: %s): check the id for a typo." % (
            found["no_entry"], ", ".join(found["entries"]) or "none")
    return head + " The student opens quizzes, submits and makes any declaration."
