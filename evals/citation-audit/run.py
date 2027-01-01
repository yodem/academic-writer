#!/usr/bin/env python3
"""Run the real citation auditor over paragraphs with planted citation errors, and keep its verdicts.

    python3 evals/citation-audit/run.py [--cases FILE] [--out FILE] [--runs N] [--model NAME] [--units u1,u2]

It starts the researcher's own `claude`, once per unit, with the auditor of this checkout and the built plugin
(run `npm run build` first). The auditor reads the fixture books through the real `aw library read`; only the
`trove` command behind it is a stand-in. The answers in expected.json are never copied to where it works.
Web search is off, so a run depends only on the fixture. This uses your Claude allowance.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
FENCE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.S)
TIMEOUT_SECONDS = 1500


def make_project(folder, pages):
    helper = folder / "project" / ".academic-helper"
    helper.mkdir(parents=True)
    (helper / "profile.md").write_text("---\ntools:\n  trove:\n    enabled: true\n---\n", encoding="utf-8")
    sources = []
    for path in sorted(pages.glob("*.json")):
        book = json.loads(path.read_text(encoding="utf-8"))
        sources.append({"sourceId": book["id"], "workTitle": book["title"], "author": book["author"],
                        "extractionConfidence": {"workTitle": "high", "author": "high"}})
    (helper / "sources.json").write_text(json.dumps(sources, ensure_ascii=False, indent=1), encoding="utf-8")
    plugin = folder / "plugin"
    shutil.copytree(ROOT / "plugins" / "academic-writer", plugin)
    shutil.copy(ROOT / "src" / "agents" / "auditor.md", plugin / "agents" / "auditor.md")
    shutil.copytree(HERE / "bin", folder / "bin")
    shutil.copytree(pages, folder / "books")
    wrapper = folder / "bin" / "trove"
    wrapper.write_text(wrapper.read_text(encoding="utf-8").replace(
        'os.environ.get("TROVE_FIXTURE_PAGES")', repr(str(folder / "books"))), encoding="utf-8")
    return folder / "project", plugin


def prompt_for(unit, paragraphs, project, run_id):
    parts = ["Audit this unit.", "unitId: %s" % unit, "runId: %s" % run_id, "tools: trove enabled",
             "citation registry: %s" % (project / ".academic-helper" / "sources.json"), ""]
    for paragraph in paragraphs:
        index = paragraph["paragraphIndex"]
        parts += ["PARAGRAPH_INDEX: %d" % index, "PARAGRAPH_ID: %s_p_%d" % (unit, index), "PARAGRAPH_TEXT:",
                  "<paragraph_text>", paragraph["text"], "</paragraph_text>", ""]
    return "\n".join(parts)


def parse_results(reply):
    match = FENCE.search(reply)
    try:
        results = json.loads(match.group(1) if match else reply).get("results")
    except (ValueError, AttributeError):
        return None
    return results if isinstance(results, list) else None


def audit(job):
    unit, paragraphs, run, options, pages = job
    with tempfile.TemporaryDirectory(prefix="aw-citation-audit-") as tmp:
        project, plugin = make_project(Path(tmp), pages)
        command = ["claude", "-p", "--plugin-dir", str(plugin), "--agent", "academic-writer:auditor", "--output-format", "json",
                   "--setting-sources", "project", "--strict-mcp-config", "--allowedTools", "Bash", "Read", "Grep", "Glob",
                   "--disallowedTools", "WebSearch", "WebFetch"]
        if options.model:
            command += ["--model", options.model]
        env = dict(os.environ, PATH="%s%s%s" % (Path(tmp) / "bin", os.pathsep, os.environ.get("PATH", "")), CLAUDE_PLUGIN_ROOT=str(plugin))
        try:
            done = subprocess.run(command, input=prompt_for(unit, paragraphs, project, "eval-%s-%d" % (unit, run)), cwd=project,
                                  env=env, capture_output=True, text=True, encoding="utf-8", timeout=TIMEOUT_SECONDS)
            answer = json.loads(done.stdout)
        except (subprocess.TimeoutExpired, ValueError) as error:
            return {"unit": unit, "run": run, "results": None, "error": type(error).__name__}
        ledger = project / ".academic-helper" / "retrieval.jsonl"
        return {"unit": unit, "run": run, "results": parse_results(answer.get("result") or ""), "seconds": round(answer.get("duration_ms", 0) / 1000),
                "turns": answer.get("num_turns"), "costUsd": answer.get("total_cost_usd"),
                "ledger": ledger.exists(), **({} if parse_results(answer.get("result") or "") else {"reply": (answer.get("result") or "")[-1500:]})}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", type=Path, default=HERE / "fixture" / "cases.json")
    parser.add_argument("--pages", type=Path, default=HERE / "fixture" / "pages")
    parser.add_argument("--out", type=Path, default=HERE / "last-run.json")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--model", help="default: the model the auditor itself names")
    parser.add_argument("--units", help="only these units, for example u1,u2")
    parser.add_argument("--jobs", type=int, default=6)
    options = parser.parse_args()
    cases = json.loads(options.cases.read_text(encoding="utf-8"))
    chosen = options.units.split(",") if options.units else list(cases)
    jobs = [(unit, cases[unit], run, options, options.pages) for run in range(1, options.runs + 1) for unit in chosen]
    with ThreadPoolExecutor(max_workers=options.jobs) as pool:
        rows = list(pool.map(audit, jobs))
    options.out.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("%d audits, $%.2f, slowest %ds, unusable answers: %d" % (len(rows), sum(r.get("costUsd") or 0 for r in rows),
          max(r.get("seconds") or 0 for r in rows), sum(1 for r in rows if r["results"] is None)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
