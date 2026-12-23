# 0007. Anki cards are loaded through AnkiConnect on the student's computer

Status: accepted (2026-12-22). Sources: src/scripts/anki/connect.py and load.py,
https://git.sr.ht/~foosoft/anki-connect (the add-on, code 2055492159).

## Context
The `courses anki` phase writes cards that a later run has to update: the same idea keeps one card, review history
stays, and whatever the student changed in Anki stays too. That needs reading what Anki holds now and writing single
notes, which a one-way import file cannot do.

## Decision
The plugin talks to Anki through the AnkiConnect add-on, an outside program the student installs, at
127.0.0.1 or localhost only (no proxy, no redirect). Setup lists it as optional.

It may: create the course's decks, create and update its own note type ("Academic Writer"), add notes, update the
fields of notes it wrote and the student did not change, give the course's new decks their own deck preset, and
export a backup of the decks it is about to change.

It never deletes or moves a card, never changes the Default preset, and never loads without a dry run the student
saw and approved: `--apply` stops if the profile, the card file or Anki changed since that dry run.

## Rejected options
- An `.apkg` import file: it cannot see what the student edited, moved or deleted.
- Writing Anki's database directly: unsupported, and unsafe while Anki is open.

## Consequences
- Anki must be open while cards are loaded, and the add-on has to be installed once.
- A card type of the same name that the tool has no record of is replaced only with `--take-over-card-type`.
- The setup check contacts Anki only when asked (`setup_checks.py --anki`, used by setup health); the dashboard's
  Setup page reports what is installed without contacting it.
- Tests use a stand-in for Anki; behaviour against a real Anki is proven by hand.
