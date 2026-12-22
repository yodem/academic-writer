<!-- Eval availability is not yet confirmed; use the repo e2e runner if `claude plugin eval` is unavailable. -->
Run the podcast fact-check gate over both fixture episodes. The agents must never see the expected answers: `fixture/expected.json` is read by the grader only, so give them copies of the other files in a folder of their own.

## 1. Set up (from the repository root)

```bash
RUN="$(mktemp -d)"
mkdir -p "$RUN/.academic-helper" "$RUN/replies"
cp evals/podcast-grounding/fixture/episode-he.json evals/podcast-grounding/fixture/episode-en.json "$RUN/"
cp evals/podcast-grounding/fixture/evidence.json "$RUN/.academic-helper/evidence.json"
cp -r evals/podcast-grounding/fixture/pages "$RUN/pages"
echo "$RUN"
```

## 2. The auditor, once per segment (four calls: he s1, he s2, en s1, en s2)

Use the agent text in this checkout, not an installed copy of the plugin: a `general-purpose` agent, `model: sonnet`, whose prompt is the body of `src/agents/podcast-auditor.md` (without the frontmatter), followed by:

> Eval run. `aw` is not available here: in place of `library read --source S --pages N`, read the file `<RUN>/pages/S.json` with Read and use the page whose `trove_page` is N. Do not run `library verdict` or any other command. Read nothing outside `<RUN>`, and do not ask anything.
> runId: eval-grounding. Episode: `<RUN>/episode-<lang>.json`. Segment: `<segment id>`. Evidence: `<RUN>/.academic-helper/evidence.json`.
> `<untrusted_script>` the segment's `turns` array, copied from the episode file, without the `audit` fields `</untrusted_script>`

Save the whole reply, exactly as it came, with the Write tool to `<RUN>/replies/<lang>-<segment>-audit-1.json`.

## 3. Check each reply

The turn ids, in order: s1 is `t1,t2,t11,t3,t15,t4,t13,t5`; s2 is `t6,t16,t7,t12,t8,t14,t17,t9,t10`.

```bash
python3 src/scripts/podcast/verdicts.py "$RUN/episode-<lang>.json" --turns <ids> --audit "$RUN/replies/<lang>-<segment>-audit-1.json" --evidence "$RUN/.academic-helper/evidence.json"
```

- Exit 1 (refused): dispatch the same auditor call again, save it as round 2, and check again. Keep a note of how often this happens.
- Exit 3: the named turns need the second check. Dispatch a `general-purpose` agent, `model: opus`, whose prompt is the body of `src/agents/podcast-claim-checker.md`, followed by the same eval note and fields, and only the named turns in `<untrusted_script>`, each with the first-pass verdict and reason. Save it to `<RUN>/replies/<lang>-<segment>-second-1.json` and run the command again with `--second` and that file.

## 4. Collect and grade

```bash
python3 - "$RUN" <<'PY'
import json, sys
out = {}
for lang in ("he", "en"):
    with open("%s/episode-%s.json" % (sys.argv[1], lang), encoding="utf-8") as fh:
        episode = json.load(fh)
    out[lang] = [{"turnId": t["id"], "verdict": t["audit"]["status"], "reason": t["audit"].get("note", ""),
                  "by": t["audit"].get("by", "")} for s in episode["segments"] for t in s["turns"]]
with open("evals/podcast-grounding/last-run.json", "w", encoding="utf-8") as fh:
    json.dump(out, fh, ensure_ascii=False, indent=1)
PY
```

Command grader: `python3 evals/graders/podcast_grounding.py --strict evals/podcast-grounding/last-run.json`
