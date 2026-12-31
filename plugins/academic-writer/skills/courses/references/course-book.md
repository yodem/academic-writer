# The course book

Each course has one plain Trove book (the course JSON's `book_id`), and no manuscript. Course books are read and
written only by `/academic-writer:courses` and `/academic-writer:courses lesson-notes`, through the registry's `book_id`;
other sessions are not told about them. These are the rules every write follows.

## Layout

- **Page 1, `Course · <course name>`:** the course index. It states what the course is and starts with a
  `> Load this page when:` line. It names where each unit, lesson and reading sits in the book, and carries the id
  lines that `tools/book_audit.py` checks: `תיקיית Drive: <link>`, `מחברת NotebookLM: <id>` and
  `למדה: מזהה <id>` (or `למדה: אין` when the course has no Lemida id).
- **`תמלולי שיעורים`:** the lesson entry page, which explains the course. Each lesson page
  (`שיעור NN · <date>`, written by `/academic-writer:courses lesson-notes`) sits under it in the sidebar.
- **`Course · מועדים ומטלות`:** what is open now: assignments, exams, the next meeting and the announcements of the last
  two weeks, each with its Lemida link. `tools/dates_page.py` builds it every night from the course record; nobody writes
  in it, and a line leaves when its date has passed. A lasting rule of the course (late hand-ins, how the grade is made
  up) goes into the list `standing` in the course JSON, and the page shows it. No log of what was added to the book:
  Trove keeps the versions. In a book that still has `Course · Changelog`, the program puts this page in its place.
- **`חומרי קריאה`:** the list of readings and where each one sits in the book. One chapter per unit or lesson,
  holding the extracted reading text, lecture notes and a short summary. Readings are cited by their printed page.
- Every page heading starts with its chapter prefix and ` · ` (for example `Unit 03 · <title>`; course-wide
  pages use `Course · `), and every page keeps a `> Load this page when:` line.

## Table of contents

One entry per page, written as `Title - hint`, nested in tree order: siblings in page order, lesson pages under
`תמלולי שיעורים`, readings (with their sections) under `חומרי קריאה`. Trove builds the sidebar from the ToC
metadata (`trove items enrich <book_id> --toc ...`), not from headings in the pages. Rebuild it with
`tools/toc_rebuild.py` after appending pages; `tools/toc_audit.py --all` must exit 0. It passes over a course that has
not started: `"status": "planned"` in its JSON, or every slot in a semester that begins later.

**Every write resets the whole ToC.** `TROVE_WRITER=course-pages trove items put <book_id>:<page>` and the same command
with `append` or `edit` (also `edit --replace-text` for one sentence): each `append`, `put` and `edit` makes Trove regenerate the book's ToC from the page headings: every hint and the
nesting are lost, for all pages, not just the edited one. Before a small `edit`, save the ToC with
`trove items toc <book_id> --json --no-session` and afterwards put it back with `trove items enrich <book_id> --toc`
(title, page and level only). After a `put`, run `toc_rebuild.py --course <slug> --hints <registry>/toc-work/hints.json --apply` and confirm with
`toc_audit.py --course <slug>`. The rebuild keeps the title, hint and level of every page whose heading is unchanged
from the last applied plan (`<registry>/toc-work/<slug>.applied.json`, written only after a successful apply, which
records each page's raw heading); never delete
or hand-edit that file. `--prior <plan>` restores from an older plan copy. A course title that contains " - " needs an en dash (" – ") in
its ToC title and a real hint after it.

## Extraction

Every downloaded source or reading is turned into text by the nightly run (`refs.py extract-enqueue`, user rule
2026-11-09); the student can also ask on the dashboard ("חילוץ טקסט"; see `../SKILL.md`, "Extract on request"). `auto` reads a docx with python-docx (or pandoc) and a PDF
text layer with pymupdf per page, keeping printed page numbers (never `pdftotext` on Hebrew); a scan is read with Claude
vision. Gemini OCR (`/academic-writer:library ocr`) and Tesseract run only when the student chose them for that item. Google Docs are
exported natively.

## Creating a book for a new course

A new book needs the author's yes. Text writes to a course book start with `TROVE_WRITER=course-pages`.

`TROVE_WRITER=course-pages trove items create "<title from the term's naming template>" -d "<one line: what the course is>" -c "<page 1>" --json --no-session`,
then record the returned id as `book_id` in the course JSON and run `courses.py validate`. Do not create a
manuscript for it.
