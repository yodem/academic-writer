# 0009. The author's voice is a Trove book that an agent writes and the plugin reads

Status: accepted (2026-12-31). Sources: src/cli/src/{voice-book,voice}.ts, src/skills/setup/phases/{voice,learn}.md.

## Context
`aw voice push` wrote the whole voice store into Trove as JSON: one page that no person could read or correct. Its style numbers were
estimates, and nobody noticed for months. The store also held only the academic voice, while the author writes posts and books too.

## Decision
- **One book for all writing.** "Voice · Shared ground" holds what every kind of writing shares; each kind has a page with what differs, and
  the page of the kind wins. The plugin reads the ground, the academic page, the words, the passages and the corrections.
- **Only the `trove:book-writer` agent writes the book.** There is no push. The author's corrections are used on their computer at once and
  wait there until the agent files them (`aw voice unfiled`).
- **A pull never loses the last good copy.** A page that cannot be read is an error that names the line.
- **Without Trove nothing changes:** the files in the plugin data folder are the store.

## Consequences
- The page titles and the forms of lines on "Voice · Words" and "Voice · Corrections" are an interface. The book's writing guide says so.
- An older plugin cannot read the book. It reports an error and writes nothing, because its push reads the book first.
- The old JSON store is still read. `aw voice book` turns a local store into a draft of the pages.
