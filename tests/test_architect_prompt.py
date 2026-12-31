"""Regression tests for the 2026-05-02 mikdashim failure modes."""
from pathlib import Path

A = Path("src/agents/architect.md")

def test_architect_checks_chapter_coverage():
    text = A.read_text(encoding="utf-8")
    assert "chapter_coverage" in text
    assert "reject" in text.lower() or "re-spawn" in text.lower() or "return to deep-reader" in text.lower()


def test_architect_schema_paths_exist():
    import re
    paths = re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([\w./-]+\.schema\.json)", A.read_text(encoding="utf-8"))
    assert paths
    for path in paths:
        assert (Path("src") / path).is_file(), path
