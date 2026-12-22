# Podcast craft guide

How to write the script of a podcast episode so that it sounds like people talking and every fact can be traced to a page. Read it before Step 4 of the podcast phase. Numbers (words per minute, longest turn, pauses) come from `${CLAUDE_PLUGIN_ROOT}/thresholds.json`, block `podcast`; never write them into the script plan from memory.

## The one rule

Every turn that states a fact is a `claim` turn and carries the passage ids that support it. Framing, questions, transitions and honest uncertainty carry no claims and state no facts. A host may not slip a fact into banter: if it is a fact, it is a claim turn, and the fact-check will read it.

## Two hosts (dialogue)

- **The lead** is curious. She asks the question the listener would ask, summarises what was just said in one line, moves the episode to the next segment, and says out loud what is still unclear.
- **The analyst** brings the quotes and the caveats. He answers with what a source says, names the author and the work, pushes back at least twice in an episode ("I'm not sure that follows", "the other source reads it differently"), and says where the sources stop.
- Both use each other's names now and then. Open with a short real welcome that says what the episode is about. Close with one sentence of what to take away and what remains open.
- Every line answers the one before it. The common failure is two mini-lectures taking turns: break a long answer with a short question or a reaction from the other host.
- Keep most turns short, under the `maxWordsPerTurn` limit, and aim for much shorter. One conversational marker every four or five turns is enough ("right", "so", "wait"). No stage directions, no brackets, no "[laughs]".
- Disfluencies ("um", "uh") only where a person would really stop to think, and rarely. Never add them mechanically.
- One analogy or example for each hard idea, introduced by the lead or the analyst, not both.

## Lecture styles

- **Solo lecturer.** One voice, a spoken structure. Say what the talk will cover at the start, say where you are at each turn ("that was the first reading; now the second"), and recap before moving on. Use short sentences, repeat the key term instead of using "it", and leave a beat of framing between two claim turns so the listener can follow.
- **Lecturer plus a student.** Mostly the lecturer. The student asks short questions (one sentence, rarely two) that the listener would ask: "what does that word mean here?", "who is he arguing against?". The student never states a fact. The lecturer answers in claim turns.
- Whichever style: one claim turn should hold one idea, so a fact-check failure can be repaired without rewriting a paragraph.

## Spoken attribution

Say who says it, lightly, the way a person would: "Scholem writes, in Major Trends, that...", "in her second chapter she argues...". Name the author and the work once per quote, not once per sentence. Give the page numbers in the show notes, not out loud. A direct quote is short and introduced as a quote; a paraphrase is not dressed up as one.

## Spoken Hebrew

- Write natural spoken Hebrew, the way a lecturer or a radio host would say it, not the academic written register: shorter sentences, direct verbs, no stacked construct chains, "אבל" and not "אולם" unless the host would really say it.
- No niqqud in the script text. Spell out names the way they are written in the source.
- Write numbers as words ("אלף תשע מאות ארבעים", not "1940"), including years, dates and ordinals. Say the century in words.
- Quote titles in Hebrew as they are, but do not read out Latin transliterations unless the host would.

## Spoken English

Contractions are fine ("it's", "doesn't"). Write numbers and years as a person says them ("nineteen forty"). Spell a hard name the normal way in the script; if a voice mispronounces it, add it to the pronunciation list (`${CLAUDE_SKILL_DIR}/references/podcast-pronunciation.json`) rather than respelling it in the text.

## Per-engine markup

- **Gemini**: one speaking style per turn, set from the thresholds. No inline tags, no brackets, no stage directions. Plain sentences.
- **Kokoro**: reads markup aloud, so none: no brackets, asterisks, hash signs or angle brackets. English only.
- **Edge**: plain text. Numbers as words, because it reads "9:00" digit by digit.
- **BlueTTS**: unpointed Hebrew (no niqqud). It expands numbers and dates itself, but words are still safer.

The renderer strips what a given engine would read aloud; do not rely on that to fix a script.

## Pacing

Size the script from the speed of the chosen engine: target words are the minutes times the words-per-minute for that engine and language in the thresholds. Different engines and languages speak at different speeds (Hebrew is slower than English, and Edge is the slowest), so recompute for the engine in use. A segment should be about the same share of the words as of the minutes. Pauses between turns and segments are the renderer's job: never write "pause" into the text.

## Voicing uncertainty honestly

When the sources do not settle a point, say so out loud, in a framing turn with no claims: "the sources we have don't settle this", "she says X; the other author doesn't address it". When two sources disagree, give both in separate claim turns and name the disagreement in the next framing turn. Never hide a gap by sounding sure. A turn that failed its fact-check is rewritten to what the page says or to this kind of line, never removed.
