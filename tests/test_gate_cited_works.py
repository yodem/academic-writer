"""`gate.py cited-works`: the works an article cites, their missing details, and both-way matching."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GATE = Path(__file__).resolve().parents[1] / "src" / "scripts" / "gate.py"

EVIDENCE = {
    "sources": [
        {"id": "s1", "title": "Historical Method", "author": "David Cohen", "role": "secondary", "isCoreText": False},
        {"id": "s2", "title": "מדרש ופשט", "author": "לוי, רחל", "role": "secondary", "isCoreText": False},
        {"id": "s3", "title": "Never Cited", "author": "Katz", "role": "secondary", "isCoreText": False},
    ],
    "passages": [
        {"id": "p1", "sourceId": "s1", "locator": "Page 3", "quote": "q", "gloss": "g", "relevance": 2},
        {"id": "p2", "sourceId": "s2", "locator": "", "quote": "q", "gloss": "g", "relevance": 2},
    ],
}
ARTICLE = """# Title

One.[^p1] Two.[^p2] Three (Stone, 1999, p. 4).

[^p1]: David Cohen, Historical Method, p. 3.
[^p2]: לוי, רחל, מדרש ופשט.
"""


class CitedWorks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.write("evidence.json", json.dumps(EVIDENCE))
        self.write("a.md", ARTICLE)

    def write(self, name, text):
        (self.root / name).write_text(text, encoding="utf-8")

    def run_gate(self, *extra):
        proc = subprocess.run(
            [sys.executable, str(GATE), "cited-works", str(self.root / "a.md"),
             "--sources", str(self.root / "sources.json"), "--json",
             "--ledger", str(self.root / "ledger.json"), *extra],
            capture_output=True, text=True, timeout=30)
        return proc.returncode, json.loads(proc.stdout)

    def test_lists_cited_works_and_names_missing_fields(self):
        code, out = self.run_gate()
        self.assertEqual(code, 1, out)
        works = {w["id"]: w for w in out["works"]}
        self.assertEqual(sorted(works), ["s1", "s2"])
        self.assertEqual(works["s1"]["missing"], ["year", "publisher or journal"])
        self.assertEqual(works["s2"]["missing"], ["year", "publisher or journal", "locator"])
        self.assertIsNone(works["s1"]["year"])
        self.assertEqual(out["unresolved"], ["(Stone, 1999, p. 4)"])
        self.assertNotIn("listedNotCited", out)

    def test_matches_a_reference_list_both_ways(self):
        self.write("refs.md", "# References\n\nCohen, David. Historical Method. 2001.\n\nKatz. Never Cited. 1990.\n")
        _, out = self.run_gate("--references", str(self.root / "refs.md"))
        self.assertEqual([w["id"] for w in out["citedNotListed"]], ["s2"])
        self.assertEqual(out["listedNotCited"], ["Katz. Never Cited. 1990."])

    def test_complete_records_and_matching_list_pass(self):
        full = [{"sourceId": i, "year": 2001, "publisher": "Magnes"} for i in ("s1", "s2")]
        self.write("sources.json", json.dumps(full))
        self.write("a.md", "One.[^p1]\n\n[^p1]: David Cohen, Historical Method, p. 3.\n")
        self.write("refs.md", "- Cohen, David. *Historical Method*. Jerusalem: Magnes, 2001.\n")
        code, out = self.run_gate("--references", str(self.root / "refs.md"))
        self.assertEqual((code, out["status"]), (0, "pass"), out)

    def test_missing_registry_or_list_could_not_run(self):
        self.assertEqual(self.run_gate("--references", str(self.root / "no.md"))[0], 2)
        (self.root / "evidence.json").unlink()
        self.assertEqual(self.run_gate()[0], 2)


if __name__ == "__main__":
    unittest.main()
