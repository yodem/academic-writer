"""Regression tests for the 2026-05-02 mikdashim failure modes."""
from pathlib import Path

AUD = Path("src/agents/auditor.md")

def test_auditor_checks_unsourced_factual_claims():
    text = AUD.read_text(encoding="utf-8")
    assert "Section G" in text or "Unsourced Factual" in text
    assert "[NEEDS REVIEW: source for" in text

def test_auditor_lists_factual_cue_categories():
    text = AUD.read_text(encoding="utf-8")
    for cue in ["dating", "dimensions", "technique", "scholarly consensus"]:
        assert cue in text.lower(), f"missing factual-cue category: {cue}"


def test_auditor_checks_claims_that_rest_on_another_language():
    text = AUD.read_text(encoding="utf-8")
    step = text.split("**Check H")[1].split("### Step 3")[0]
    for item in ("numbers", "names", "negation", "hedges", "scope", "author's translation"):
        assert item in step.lower(), item
    assert "Check H raised nothing unresolved" in text
