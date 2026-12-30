"""Texts that tell the author, or the author's reader, something about privacy or AI use."""
from pathlib import Path


def test_gemini_key_notice_says_the_free_tier_may_use_the_text():
    text = Path("src/skills/setup/references/gemini-key.md").read_text(encoding="utf-8")
    assert "free tier Google may use" in " ".join(text.replace("\n>", " ").split())


def test_default_ai_declaration_claims_no_compliance():
    text = Path("src/scripts/generate-docx.py").read_text(encoding="utf-8")
    block = text.split("DEFAULT_AI_USE_DECLARATION_HE = (")[1].split("def validate_hebrew_text")[0]
    for claim in ("בהתאם", "in accordance", "disclosure requirements"):
        assert claim not in block
