"""citation-floor on a new article: evidence.json is the registry when sources.json was never written,
and --drafts gives the per-unit counts a redraft needs."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "src" / "scripts" / "gate.py"

EVIDENCE = {"sources": [
    {"id": "s1", "title": "Method", "author": "Cohen, David", "role": "secondary", "isCoreText": False},
    {"id": "s2", "title": "Core", "author": "Levi", "role": "primary", "isCoreText": True},
], "passages": []}


def article(author: str, count: int) -> str:
    text = " ".join(f"Claim {i}.[^{i}]" for i in range(count))
    return text + "\n\n" + "\n".join(f"[^{i}]: {author}, Work, p. {i}." for i in range(count)) + "\n"


class FloorRegistry(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "evidence.json").write_text(json.dumps(EVIDENCE), encoding="utf-8")

    def run_floor(self, text, *extra):
        (self.root / "a.md").write_text(text, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(GATE), "citation-floor", str(self.root / "a.md"),
             "--sources", str(self.root / "sources.json"), "--json",
             "--ledger", str(self.root / "ledger.json"), *extra],
            capture_output=True, text=True, timeout=30)
        return proc.returncode, json.loads(proc.stdout)

    def test_missing_sources_json_uses_evidence_json(self):
        code, out = self.run_floor(article("Cohen", 8))
        self.assertEqual((code, out["status"]), (0, "pass"), out)

    def test_primary_sources_of_evidence_json_do_not_count(self):
        code, out = self.run_floor(article("Levi", 8))
        self.assertEqual(code, 1, out)
        self.assertIn("secondary=0", out["detail"])

    def test_neither_file_is_still_could_not_run(self):
        (self.root / "evidence.json").unlink()
        code, out = self.run_floor(article("Cohen", 8))
        self.assertEqual(code, 2, out)

    def test_evidence_primary_overrides_a_listed_record_without_a_role(self):
        (self.root / "sources.json").write_text(json.dumps([{"id": "s2", "author": "Levi"}]), encoding="utf-8")
        code, out = self.run_floor(article("Levi", 8))
        self.assertEqual(code, 1, out)
        self.assertIn("secondary=0", out["detail"])

    def test_unreadable_article_or_draft_is_could_not_run(self):
        drafts = self.root / "drafts"
        drafts.mkdir()
        (drafts / "u1.md").write_bytes("כהן".encode("cp1255"))
        code, out = self.run_floor(article("Cohen", 8), "--drafts", str(drafts))
        self.assertEqual((code, out["status"]), (2, "error"), out)
        (self.root / "a.md").write_bytes("כהן".encode("cp1255"))
        proc = subprocess.run(
            [sys.executable, str(GATE), "citation-floor", str(self.root / "a.md"), "--sources",
             str(self.root / "sources.json"), "--json", "--ledger", str(self.root / "ledger.json")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 2, proc.stderr)

    def test_drafts_give_per_unit_counts(self):
        drafts = self.root / "drafts"
        drafts.mkdir()
        (drafts / "u1.md").write_text(article("Cohen", 2), encoding="utf-8")
        (drafts / "u2.md").write_text("No citation here.\n", encoding="utf-8")
        _, out = self.run_floor(article("Cohen", 8), "--drafts", str(drafts))
        self.assertEqual({u["unit"]: u["secondary"] for u in out["units"]}, {"u1": 2, "u2": 0})


if __name__ == "__main__":
    unittest.main()
