# Podcast repair rules

How the podcast phase fixes a turn that failed its fact-check. The fact-check agents are `podcast-auditor` (first pass) and `podcast-claim-checker` (second pass for negated or interpretive claims).

## The rule

A failed turn is rewritten in one of two ways:

- **To what the passage actually says.** Rewrite the turn so every claim matches the page text the auditor read, keeping the speaker and the turn's place in the segment. Update its claims so each still points at the passage that supports it.
- **To an honest spoken uncertainty line.** When the sources do not settle the point, rewrite the turn to say so aloud, for example "the sources don't settle this". This turn has kind `framing` and no claims.

A failed turn is **never deleted**. Deleting it would leave a hole in the dialogue (an answer with no question, a host who skips a beat) and hide the failure. Keep its id and position.

## Cycles

- After every rewrite the turn is **re-audited** by the same fact-check agents, and its audit status is updated (`rewritten` until the audit returns, then `pass` or `fail`).
- The cap on rewrite rounds is read from `src/thresholds.json`, key `podcast.repairCycles`. Never write the number into a skill, an agent or a script.
- When a turn still fails after the cap is reached, rewrite it to the uncertainty line (the second way above). A turn rewritten to the uncertainty line is a framing turn with no claims, so it has nothing left to fail.

## Rendering gate

`render.py` refuses any turn, claim, framing or question, whose audit status is not `pass`. No audio is produced for an episode that still holds a turn that is pending, failed or only rewritten.
