"""`activity.py facts`: what the run record proves about the tool's part in an article."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "src" / "scripts" / "activity.py"


def event(kind, **more):
    return {"v": 1, "ts": "2026-10-18T10:00:00Z", "run": "r1", "flow": "write", "kind": kind, **more}


class Facts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run_dir = Path(self.tmp.name) / "r1"
        self.run_dir.mkdir()

    def write(self, name, rows):
        (self.run_dir / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def facts(self):
        proc = subprocess.run([sys.executable, str(SCRIPT), "facts", str(self.run_dir)],
                              capture_output=True, text=True, timeout=30)
        return proc.returncode, proc.stdout

    def test_counts_the_last_verdict_of_each_paragraph(self):
        self.write("activity.jsonl", [
            event("step_end", step="draft"), event("unit_drafted", unit="u1"),
            event("audit_verdict", unit="u1", paragraph=0, verdict="FAIL"),
            event("audit_verdict", unit="u1", paragraph=0, verdict="PASS"),
            event("audit_verdict", unit="u1", paragraph=1, verdict="FAIL"),
        ])
        self.write("usage.jsonl", [
            {"step": "draft.unit", "provider": "google", "model": "gemini-x"},
            {"step": "draft.unit", "provider": "google", "model": "gemini-x"},
        ])
        code, out = self.facts()
        self.assertEqual(code, 0, out)
        run = json.loads(out)["runs"][0]
        self.assertEqual(run["audit"], {"PASS": 1, "FAIL": 1, "PARTIAL": 0, "unknown": 0})
        self.assertEqual(run["steps"], ["draft"])
        self.assertEqual(run["unitsDrafted"], ["u1"])
        self.assertEqual(run["models"], [{"step": "draft.unit", "provider": "google", "model": "gemini-x", "calls": 2}])
        self.assertTrue(json.loads(out)["notRecorded"])

    def test_no_record_could_not_run(self):
        self.assertEqual(self.facts()[0], 2)


if __name__ == "__main__":
    unittest.main()
