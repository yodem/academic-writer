"""Texts that tell the author, or the author's reader, something about privacy or AI use."""
from pathlib import Path


def test_gemini_key_notice_says_the_free_tier_may_use_the_text():
    text = Path("src/skills/setup/references/gemini-key.md").read_text(encoding="utf-8")
    assert "free tier Google may use" in " ".join(text.replace("\n>", " ").split())
