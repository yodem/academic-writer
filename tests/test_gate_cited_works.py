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

    def registry(self, *sources, passages=()):
        self.write("evidence.json", json.dumps({"sources": list(sources), "passages": list(passages)}))

    def cohen(self, key="c", title="תולדות ההלכה"):
        return {"id": key, "author": "כהן, דוד", "title": title}

    def test_common_inline_forms_are_read(self):
        self.write("a.md", "טענה (כהן, עמ' 5). ועוד (לוי, מדרש ופשט, 12). ועוד (Stone, p. 4).\n")
        code, out = self.run_gate()
        self.assertEqual(code, 1, out)
        self.assertEqual([w["id"] for w in out["works"]], ["s2"])
        self.assertEqual(out["unresolved"], ["(כהן, עמ' 5)", "(Stone, p. 4)"])

    def test_no_citation_recognised_is_never_a_pass(self):
        self.write("a.md", "טענה בלי שום ציטוט.\n")
        self.write("refs.md", "Katz. Never Cited. 1990.\n")
        code, out = self.run_gate("--references", str(self.root / "refs.md"))
        self.assertEqual((code, out["status"]), (1, "no-citation-recognised"), out)
        self.assertNotIn("listedNotCited", out)

    def test_author_page_resolves_the_only_work_of_that_author(self):
        self.registry(self.cohen())
        self.write("a.md", "טענה (כהן, עמ׳ 5).\n")
        self.write("refs.md", "כהן, דוד. תולדות ההלכה.\n")
        _, out = self.run_gate("--references", str(self.root / "refs.md"))
        self.assertEqual([w["id"] for w in out["works"]], ["c"], out)
        self.assertEqual(out["listedNotCited"], [])

    def test_author_page_with_two_works_is_ambiguous(self):
        self.registry(self.cohen(), self.cohen("d", "ספר שני"))
        self.write("a.md", "טענה (כהן, עמ׳ 5).\n")
        self.write("refs.md", "כהן, דוד. תולדות ההלכה.\nכהן, דוד. ספר שני.\n")
        _, out = self.run_gate("--references", str(self.root / "refs.md"))
        self.assertEqual(out["ambiguous"], [{"citation": "(כהן, עמ׳ 5)", "candidates": ["c", "d"]}], out)
        self.assertEqual((out["works"], out["listedNotCited"]), ([], []))

    def test_other_title_or_other_person_is_not_resolved_by_surname(self):
        self.registry({"id": "s1", "author": "David Cohen", "title": "Historical Method"})
        self.write("a.md", "One (Sarah Cohen, p. 4). Two (Cohen, Other Book, p. 4).\n")
        self.write("refs.md", "Cohen, David. Historical Method.\n")
        _, out = self.run_gate("--references", str(self.root / "refs.md"))
        self.assertEqual(out["works"], [], out)
        self.assertEqual(out["listedNotCited"], [])

    def test_footnote_keyed_to_a_passage_also_reads_its_other_works(self):
        self.registry(self.cohen(), {"id": "s2", "author": "לוי, רחל", "title": "מדרש ופשט"},
                      passages=[{"id": "p1", "sourceId": "s2", "locator": "3"}])
        self.write("a.md", "טענה.[^p1]\n\n[^p1]: לוי, מדרש ופשט, 3; וראו כהן, תולדות ההלכה, 5.\n")
        self.write("refs.md", "כהן, דוד. תולדות ההלכה.\n")
        _, out = self.run_gate("--references", str(self.root / "refs.md"))
        self.assertEqual(sorted(w["id"] for w in out["works"]), ["c", "s2"], out)
        self.assertEqual(out["listedNotCited"], [])

    def test_unreadable_files_are_could_not_run(self):
        for name in ("a.md", "refs.md"):
            for data in ("כהן".encode("cp1255"), "כהן".encode("utf-16"), "abc".encode("utf-16-le")):
                self.write("a.md", ARTICLE)
                self.write("refs.md", "Katz.\n")
                (self.root / name).write_bytes(data)
                code, out = self.run_gate("--references", str(self.root / "refs.md"))
                self.assertEqual((code, out["status"]), (2, "error"), (name, data, out))

    def test_odd_registry_values_do_not_crash(self):
        self.registry({"id": "s1", "author": "Cohen", "title": 1948}, passages=["p"])
        self.write("a.md", "One.[^p]\n\n[^p]: Cohen, 1948.\n")
        code, out = self.run_gate()
        self.assertEqual((code, [w["id"] for w in out["works"]]), (1, ["s1"]), out)

    def test_short_title_inside_a_longer_one_is_not_cited(self):
        self.registry({"id": "a", "author": "Cohen", "title": "Method"},
                      {"id": "b", "author": "Cohen", "title": "Historical Method"})
        self.write("a.md", "One.[^1]\n\n[^1]: Cohen, Historical Method.\n")
        _, out = self.run_gate()
        self.assertEqual([w["id"] for w in out["works"]], ["b"], out)

    def test_bold_or_marked_heading_is_not_an_entry(self):
        self.write("refs.md", "\u200f**ביבליוגרפיה**\n\n\u200fKatz. Never Cited. 1990.\n")
        _, out = self.run_gate("--references", str(self.root / "refs.md"))
        self.assertEqual(out["listedNotCited"], ["Katz. Never Cited. 1990."], out)

    def test_missing_registry_or_list_could_not_run(self):
        self.assertEqual(self.run_gate("--references", str(self.root / "no.md"))[0], 2)
        (self.root / "evidence.json").unlink()
        self.assertEqual(self.run_gate()[0], 2)


if __name__ == "__main__":
    unittest.main()
