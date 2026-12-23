# Writing the cards

Cards are in Hebrew. Examples come from an invented essay by the invented author אלמוג ברוש, "על הגנים" (On Gardens); never copy them onto a card.

## Choosing ideas

- A term other cards use needs its own definition card: "used" is not "defined".
- Read each paragraph and topic to its end: one idea taken does not finish it. Call one `covered` only after checking every element in it (each side, reason, condition, the first premise) against the idea you name.
- In a comparison every member gets its definition and reason; a view argued against gets a card for its own position.
- When a card says what is not the case, the author's positive answer gets one too; a benefit keeps the limit stated beside it.
- A named example that is analysed, or that the lecture returns to, earns one card saying what it shows.
- "Already in the reading" is no reason to drop a lecture point that adds a definition, a reason, an interpretation or a criticism.
- What the lecturer calls important, asks the class, or says will return is kept, with the answer if one is given.
- A text built on a fixed list of parts gets one card naming all the parts.
- Closing remarks and appendices are read as closely as the main sections.
- List an idea once, on the paragraph with the decisive sentence; a summary at the head of a text is not where it is argued.

## Depth

A depth is an order of priority, never a number of cards per lesson. The plan lists every idea and marks each `main` true or false. Main, in this order: the main arguments (the conclusion and every premise or reason it cannot stand without); the terms the text defines or the course uses again; the central distinctions; the main objections the author answers; the lecture's main points that the readings do not say. Full is every idea.

## The back, in four parts

1. `short`: the answer alone, understood without reading anything else.
2. `elaboration`: the reasoning or detail behind the answer. It adds; it never repeats `short`.
3. `context`: where the passage stands in the text and what it does there. Not a second elaboration, and not the steps of the argument, which the chain already shows.
4. Quotation: `sources`, a paragraph id and the numbers of the chosen sentences. Code adds the words and the whole paragraph. Never type them.

About 40 words of elaboration and 40 of context at most; shorter is better.

## Rules

- One question per card. One idea is one card.
- The front never gives the answer away: not in the question's wording, the chain, the roles or the labels.
- The question stands alone, naming the work and the speaker. The speaker must be right: a summary printed at the head of a text (`role` `summary`) is not that text's speaker.
- A yes or no in an answer must be unambiguous next to its question. "Is a garden not art? No" is not; say what is claimed.
- Natural Hebrew, no calques. Give the original term beside a translated one.
- Only the course's own material, even when outside knowledge is right.
- No cards about lecturers as people; ask about the content.
- What the text leaves open stays open.
- Cards from one paragraph may not answer each other.

## Before saving a card

Reread it against its source sentences. What review fails most:

- two questions in one front;
- the question, chain, roles or axis giving away the answer or part of it;
- a context that says what comes before or after when the quoted paragraphs do not show it;
- a reconstructed step not said to be one;
- an elaboration that repeats the short answer or answers another card;
- a dropped or added "not", "only", "completely" or "as if";
- a chain that is not valid as drawn;
- sentence numbers that do not carry the short answer. Choose the fewest that do.

Where the source text is garbled, use only what is clear. For technical terms use the wording of the Hebrew text being quoted, with the foreign term in brackets once where it helps.

## The overview pass

It shows how the whole text's argument runs and how its main concepts stand to each other: a few cards per lesson, each on something no single card shows. One comparison or structure per question; two to four rows and two to four sides (a phone reads the table), each value short; two to four paragraphs, the ones that carry the table, with every value supported by one of them. A synthesis the text does not draw is said to be one in `context`. `idea`: `overview-l<lesson>-` and a short English name.

## Fields every card has

`lesson`, `layer`, `type`, `idea` (the plan's idea id), `work` (the work and place line shown on the card), `question`, `short`, `elaboration`, `context`, `sources`. An existing card keeps its `id`; a new one has none.

`layer`: `terms` for `term`, `overview` for `overview`, `lecture` for a card from a lecture topic, `text` for every other reading card.

## Types

| Type | When | Layout data |
|---|---|---|
| `term` | The text defines a term or first uses it technically | `term`, `original` |
| `claim` | The paragraph asserts and supports one main point | none |
| `rule` | The text states how to write something, and when (language set only) | none |
| `correction` | The text marks a form as wrong (language set only) | `wrong`: the wrong form, word for word from the quoted paragraph |
| `distinction` | Two things contrasted on one axis | `axis`, two `sides`, one value each |
| `reason` | A reason is given for a claim | `chain`: the claim, then `"GAP"`; `link` if not "משום ש" |
| `argument` | The main argument: premises and conclusion | `chain`: premises, then `"GAP"` as the conclusion, `link` "לכן" |
| `premise` | One premise or step the argument needs | `chain` with `"GAP"` at the step; the conclusion starts with "לכן " |
| `objection` | An objection is voiced and answered | `chain` and `roles`, one role per step |
| `overview` | A comparison over two paragraphs or more | `rows` and two or more `sides`, one value per row each |
| `lecture` | A main idea of the lecture (a layer, not a type key) | `layer` `lecture`, a type from above; that type's data still required |

A chain has two steps or more and exactly one `"GAP"`, placed where the answer belongs. It must be logically valid as drawn. A step you reconstructed, which the text does not state, is said to be reconstructed in `context`.

## Examples

`term`: question "מה ברוש מכנה 'גן פתוח' ב'על הגנים'?", short "גן שאין בו נקודת תצפית אחת.", `term` "גן פתוח", `original` "open garden".

`claim`: "מה טוען ברוש על ערכו של גן ב'על הגנים'?" / "הוא נקנה בהליכה ולא במבט."

`rule`: "מה כותב ברוש על סימן הפיסוק שבא אחרי כותרת?" / "אין מפסקים כותרות." One rule per card, with its condition; an exception stated beside it goes into `elaboration`, or gets its own card when the text dwells on it.

`correction`: question "כיצד יש לתקן את המשפט?", `wrong` "הגן, גדול.", short "הגן גדול.", and the rule itself in `elaboration`. The question never says what kind of mistake it is. A list of wrong forms gets a card for each form worth knowing, not one card for the list.

`distinction`: `axis` "מה מסדר את החוויה", `sides` `[{"name": "גן סגור", "values": ["התוכנית"]}, {"name": "גן פתוח", "values": ["ההולך"]}]`.

`reason`: question "מדוע, לפי ברוש, ציור של גן אינו תחליף לו?", `chain` `["ציור של גן אינו תחליף לו.", "GAP"]`, short "הציור קובע מקום עמידה אחד."

`argument`: `chain` `["ערכו של גן נקנה בהליכה.", "בציור אי אפשר ללכת.", "GAP"]`, `link` "לכן", short "ערכו של גן אינו עובר לציור."

`premise`: `chain` `["ערכו של גן נקנה בהליכה.", "GAP", "לכן ערכו של גן אינו עובר לציור."]`, short "בציור אי אפשר ללכת."

`objection`: `chain` `["ערכו של גן נקנה בהליכה.", "והלא אפשר ליהנות מגן מן החלון.", "GAP"]`, `roles` `["טענה", "התנגדות", "תשובה"]`, short "זו הנאה מנוף, לא מגן."

`overview`: "במה נבדלים גן סגור וגן פתוח?", `rows` `["מה מסדר", "מקום הצופה"]`, `sides` `[{"name": "סגור", "values": ["התוכנית", "קבוע"]}, {"name": "פתוח", "values": ["ההולך", "משתנה"]}]`; `sources` from two paragraphs or more. An overview quotes the readings, never the lecture. Only an overview may quote two works. An overview of lesson 0 gives each source its `lesson`, and sets `thinker` when it is about one thinker.

`lecture`: "בהרצאה על 'על הגנים', מדוע השביל קודם לצמחים?" / "הוא קובע מה ייראה ומתי.", `sources` from a lecture topic only. The lecture passage is what was said; do not correct it from the reading.
