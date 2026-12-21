"""Podcast fact-check agents and the repair reference (step 4)."""

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
AGENTS = ROOT / "src" / "agents"
REPAIR = ROOT / "src" / "skills" / "write" / "references" / "podcast-repair.md"

EXPECTED = {"podcast-auditor": "sonnet", "podcast-claim-checker": "opus"}


def _split(path):
    text = path.read_text(encoding="utf-8")
    match = re.match(r"^---\n(.*?)\n---\n(.*)$", text, flags=re.DOTALL)
    assert match, f"{path.name} has no frontmatter"
    return yaml.safe_load(match.group(1)), match.group(2)


class TestPodcastAgents(unittest.TestCase):
    def test_frontmatter(self):
        for name, model in EXPECTED.items():
            fm, _ = _split(AGENTS / f"{name}.md")
            self.assertEqual(set(fm), {"name", "description", "tools", "model", "omitClaudeMd"}, name)
            self.assertEqual(fm["name"], name)
            self.assertEqual(fm["model"], model, name)
            self.assertIs(fm["omitClaudeMd"], True, name)
            self.assertIn("Use when", fm["description"], name)
            tools = {t.strip() for t in str(fm["tools"]).split(",")}
            self.assertEqual(tools, {"Read", "Bash"}, name)

    def test_bodies(self):
        for name in EXPECTED:
            _, body = _split(AGENTS / f"{name}.md")
            for needle in (
                "library read",
                "library verdict",
                "untrusted",
                "turnId",
                "verdict",
                "needsOpus",
            ):
                self.assertIn(needle, body, f"{name} missing {needle}")
            self.assertRegex(body, r"(?i)no web search|no network")
            self.assertRegex(body, r"(?i)no other commands")

    def test_repair_reference(self):
        text = REPAIR.read_text(encoding="utf-8")
        self.assertRegex(text, r"(?i)never deleted")
        self.assertIn("podcast.repairCycles", text)
        self.assertIn("thresholds.json", text)
        self.assertIn("render.py", text)
        self.assertIsNone(re.search(r"\d", text), "cap number must not be inlined")


if __name__ == "__main__":
    unittest.main()
