# Writing the cards

Cards are in Hebrew. Examples come from an invented essay by the invented author אלמוג ברוש, "על הגנים" (On Gardens); never copy them onto a card.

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

## Fields every card has

`lesson`, `layer`, `type`, `idea` (the plan's idea id), `work` (the work and place line shown on the card), `question`, `short`, `elaboration`, `context`, `sources`. An existing card keeps its `id`; a new one has none.

`layer`: `terms` for `term`, `overview` for `overview`, `lecture` for a card from a lecture topic, `text` for every other reading card.

## Types

| Type | When | Layout data |
|---|---|---|
| `term` | The text defines a term or first uses it technically | `term`, `original` |
| `claim` | The paragraph asserts and supports one main point | none |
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

`distinction`: `axis` "מה מסדר את החוויה", `sides` `[{"name": "גן סגור", "values": ["התוכנית"]}, {"name": "גן פתוח", "values": ["ההולך"]}]`.

`reason`: question "מדוע, לפי ברוש, ציור של גן אינו תחליף לו?", `chain` `["ציור של גן אינו תחליף לו.", "GAP"]`, short "הציור קובע מקום עמידה אחד."

`argument`: `chain` `["ערכו של גן נקנה בהליכה.", "בציור אי אפשר ללכת.", "GAP"]`, `link` "לכן", short "ערכו של גן אינו עובר לציור."

`premise`: `chain` `["ערכו של גן נקנה בהליכה.", "GAP", "לכן ערכו של גן אינו עובר לציור."]`, short "בציור אי אפשר ללכת."

`objection`: `chain` `["ערכו של גן נקנה בהליכה.", "והלא אפשר ליהנות מגן מן החלון.", "GAP"]`, `roles` `["טענה", "התנגדות", "תשובה"]`, short "זו הנאה מנוף, לא מגן."

`overview`: "במה נבדלים גן סגור וגן פתוח?", `rows` `["מה מסדר", "מקום הצופה"]`, `sides` `[{"name": "סגור", "values": ["התוכנית", "קבוע"]}, {"name": "פתוח", "values": ["ההולך", "משתנה"]}]`; `sources` from two paragraphs or more. An overview quotes the readings, never the lecture. Only an overview may quote two works. An overview of lesson 0 gives each source its `lesson`, and sets `thinker` when it is about one thinker.

`lecture`: "בהרצאה על 'על הגנים', מדוע השביל קודם לצמחים?" / "הוא קובע מה ייראה ומתי.", `sources` from a lecture topic only. The lecture passage is what was said; do not correct it from the reading.
