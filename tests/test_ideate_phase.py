"""The ideate phase tests each proposed question and claims a gap only in the author's library."""
from pathlib import Path

TEXT = " ".join(Path("src/skills/write/phases/ideate.md").read_text(encoding="utf-8").split())


def test_each_question_is_tested():
    for test in ("Too broad", "Assumes its answer", "Settled by a yes or a lookup"):
        assert test in TEXT, test


def test_the_gap_is_a_gap_in_the_library():
    assert "Not found in your library" in TEXT
    assert "No source addresses" not in TEXT
    assert "in existing scholarship" not in TEXT
