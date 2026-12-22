"""Show notes grouped by segment with no raw ids, and locate.py filling them (old notes still work)."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
LOCATE = PODCAST / "locate.py"
FIX = ROOT / "tests" / "fixtures" / "podcast"

sys.path.insert(0, str(PODCAST))
import locate  # noqa: E402
import render  # noqa: E402


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def chapters(episode):
    return [{"segmentId": s["id"], "title": s["title"], "startMs": 65000 * i}
            for i, s in enumerate(episode["segments"])]


def episode_of(quotes_by_segment, language="en", sources=None):
    """A small episode: each segment is a list of turns, each turn a list of passage ids."""
    segments = []
    for n, turns in enumerate(quotes_by_segment, 1):
        segments.append({"id": "seg%d" % n, "title": "Part %d" % n, "turns": [
            {"id": "t%d%d" % (n, i), "claims": [{"text": "c", "passages": pids}]}
            for i, pids in enumerate(turns)]})
    return {"title": "Title", "language": language, "segments": segments,
            "sources": sources if sources is not None else [{"id": "src-a", "title": "A Book"}]}


def evidence_of(*passages):
    return {"passages": [{"id": i, "sourceId": s, "locator": loc, "quote": q} for i, s, loc, q in passages]}


def setup(tmp_path, episode, evidence, books=None):
    notes = tmp_path / "show-notes.md"
    notes.write_bytes(render.show_notes(episode, chapters(episode), evidence).encode("utf-8"))
    ev = tmp_path / "evidence.json"
    ev.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    pages = tmp_path / "pages"
    pages.mkdir(exist_ok=True)
    for source, book in (books or {}).items():
        (pages / (source + ".json")).write_text(json.dumps(
            {"pages": [{"trove_page": n, "text": t} for n, t in book.items()]}), encoding="utf-8")
    return notes, ev, pages


def run(notes, ev, *extra):
    return subprocess.run([sys.executable, str(LOCATE), str(notes), "--evidence", str(ev), *map(str, extra)],
                          capture_output=True, text=True, encoding="utf-8")


def visible(text):
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def assert_no_ids(text, episode, evidence):
    ids = [p["id"] for p in evidence["passages"]] + [p["sourceId"] for p in evidence["passages"]]
    ids += [s["id"] for s in episode["segments"]]
    for i in ids:
        assert not re.search(r"(?<![\w-])%s(?![\w-])" % re.escape(i), visible(text)), i


@pytest.mark.parametrize("name", ["episode-en.json", "episode-he.json"])
def test_no_ids_before_or_after_locate(tmp_path, name):
    episode, evidence = load(name), load("evidence.json")
    notes, ev, _ = setup(tmp_path, episode, evidence)
    before = notes.read_text(encoding="utf-8")
    assert_no_ids(before, episode, evidence)
    out = run(notes, ev, "--pages-dir", FIX / "pages")
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout)["flagged"] == 0
    after = notes.read_text(encoding="utf-8")
    assert "<!--" not in after
    assert_no_ids(after, episode, evidence)


def test_hebrew_labels(tmp_path):
    episode, evidence = load("episode-he.json"), load("evidence.json")
    notes, ev, _ = setup(tmp_path, episode, evidence)
    run(notes, ev, "--pages-dir", FIX / "pages")
    text = notes.read_text(encoding="utf-8")
    assert "## \u05e4\u05e8\u05e7\u05d9\u05dd" in text and "## \u05de\u05e7\u05d5\u05e8\u05d5\u05ea" in text
    assert "Trove: %s, \u05e2\u05de\u05d5\u05d3 12" % episode["sources"][0]["title"] in text
    assert "## Sources" not in text and "## Segments" not in text


def test_grouped_by_segment_in_order_and_once_per_segment(tmp_path):
    episode = episode_of([[["b"], ["a", "b"]], [["a"]]])
    evidence = evidence_of(("a", "src-a", "p. 1", "alpha words"), ("b", "src-a", "p. 2", "beta words"))
    text = render.show_notes(episode, chapters(episode), evidence)
    assert text.startswith("# Title\n")
    first, second = text.index("### 00:00 Part 1"), text.index("### 01:05 Part 2")
    end = text.index("## Sources")
    one, two = text[first:second], text[second:end]
    assert one.count("beta words") == 1 and one.count("alpha words") == 1
    assert one.index("beta words") < one.index("alpha words")
    assert "alpha words" in two and "beta words" not in two
    assert "A Book, p. 2" in one
    assert text[end:].strip().splitlines() == ["## Sources", "", "- A Book"]


def test_multi_line_quote_is_placed(tmp_path):
    episode = episode_of([[["a"]]])
    evidence = evidence_of(("a", "src-a", "p. 3", "first line\nsecond line\r\n\n third"))
    notes, ev, pages = setup(tmp_path, episode, evidence, {"src-a": {3: "First line second line third."}})
    assert '- "first line second line third"' in notes.read_text(encoding="utf-8")
    out = run(notes, ev, "--pages-dir", pages)
    assert json.loads(out.stdout) == {"placed": 1, "flagged": 0}, out.stderr
    assert "  - Trove: A Book, page 3\n" in notes.read_text(encoding="utf-8")


@pytest.mark.parametrize("sources", [[], [{"id": "src-a"}], [{"id": "src-a", "title": "  "}]])
def test_missing_title_gets_neutral_wording(tmp_path, sources):
    episode = episode_of([[["a"]]], sources=sources)
    evidence = evidence_of(("a", "src-a", "p. 3", "some words"))
    notes, ev, pages = setup(tmp_path, episode, evidence, {"src-a": {3: "some words"}})
    assert_no_ids(notes.read_text(encoding="utf-8"), episode, evidence)
    run(notes, ev, "--pages-dir", pages)
    text = notes.read_text(encoding="utf-8")
    assert "Trove: Untitled source, page 3" in text and text.rstrip().endswith("- Untitled source")
    assert_no_ids(text, episode, evidence)


def test_evidence_locator_is_kept_only_when_it_differs(tmp_path):
    episode = episode_of([[["a"], ["b"]]])
    evidence = evidence_of(("a", "src-a", "Printed page 40", "alpha words"), ("b", "src-a", "p. 41", "beta words"))
    notes, ev, pages = setup(tmp_path, episode, evidence,
                             {"src-a": {40: "nothing", 41: "alpha words beta words", 42: "beta words"}})
    run(notes, ev, "--pages-dir", pages)
    text = notes.read_text(encoding="utf-8")
    assert "  - Trove: A Book, page 41; cited as: Printed page 40\n" in text
    assert "  - Trove: A Book, page 41 (also p. 42)\n" in text


def test_flag_keeps_title_and_locator_and_leaves_no_comment(tmp_path):
    episode = episode_of([[["a"]]])
    evidence = evidence_of(("a", "src-a", "p. 3", "absent words"))
    notes, ev, pages = setup(tmp_path, episode, evidence, {"src-a": {3: "other"}})
    out = run(notes, ev, "--pages-dir", pages)
    assert json.loads(out.stdout) == {"placed": 0, "flagged": 1}
    text = notes.read_text(encoding="utf-8")
    assert "A Book, p. 3 \u2014 " + locate.FLAG in text and "<!--" not in text


@pytest.mark.parametrize("pid", ["p--1>x", "a --> b", "p%2D 1", "\u05e7-1\n2", "<!--x"])
def test_odd_passage_id_survives_the_round_trip(tmp_path, pid):
    episode = episode_of([[[pid]]])
    evidence = evidence_of((pid, "src-a", "p. 3", "some words"))
    notes, ev, pages = setup(tmp_path, episode, evidence, {"src-a": {3: "some words"}})
    text = notes.read_text(encoding="utf-8")
    comment = re.search(r"<!--(.*?)-->", text).group(1)
    assert "--" not in comment and ">" not in comment and "<" not in comment
    assert text.count("<!--") == text.count("-->") == 1
    out = run(notes, ev, "--pages-dir", pages)
    assert json.loads(out.stdout) == {"placed": 1, "flagged": 0}, out.stderr


def test_markdown_and_html_in_quotes_stay_plain_text(tmp_path):
    quote = "<!-- locate --> *bold* _em_ `code` [x](y) <b> a --> b &lt;"
    episode = episode_of([[["a"], ["b"]]], sources=[{"id": "src-a", "title": "A <!-- *B*"}])
    evidence = evidence_of(("a", "src-a", "p. 3", quote), ("b", "src-a", "p. 3", "after words"))
    notes, ev, pages = setup(tmp_path, episode, evidence, {"src-a": {3: quote + " after words"}})
    text = notes.read_text(encoding="utf-8")
    assert text.count("<!--") == 2  # the two placeholders only
    for piece in (r"\*bold\*", r"\_em\_", r"\`code\`", "&lt;b>", "&amp;lt;", r"A &lt;!-- \*B\*"):
        assert piece in text, piece
    out = run(notes, ev, "--pages-dir", pages)
    assert json.loads(out.stdout) == {"placed": 2, "flagged": 0}, out.stderr
    after = notes.read_text(encoding="utf-8")
    assert "<!--" not in after and after.count("Trove: A &lt;!-- \\*B\\*, page 3") == 2


def test_without_evidence_one_plain_line_per_segment_and_no_ids():
    episode = episode_of([[["a"], ["b"]], [["a"]], [[]]])
    text = render.show_notes(episode, chapters(episode), None)
    assert text.count("without the evidence file") == 2 and "<!--" not in text
    assert_no_ids(text, episode, evidence_of(("a", "src-a", "", ""), ("b", "src-a", "", "")))


def test_old_notes_keep_the_old_line_form(tmp_path):
    ev = tmp_path / "evidence.json"
    ev.write_text(json.dumps(evidence_of(("p-en-1", "src-en-1", "p. 12", "Readers have always argued"))),
                  encoding="utf-8")
    notes = tmp_path / "n.md"
    notes.write_text("- p-en-1 (src-en-1, p. 12): \"q\"\n  <!-- locate -->\n", encoding="utf-8")
    assert run(notes, ev, "--pages-dir", FIX / "pages").returncode == 0
    assert notes.read_text(encoding="utf-8").splitlines()[1] == "  Trove: src-en-1, page 12"


def test_second_run_changes_nothing(tmp_path):
    notes, ev, _ = setup(tmp_path, load("episode-en.json"), load("evidence.json"))
    run(notes, ev, "--pages-dir", FIX / "pages")
    first = notes.read_bytes()
    out = run(notes, ev, "--pages-dir", FIX / "pages")
    assert json.loads(out.stdout) == {"placed": 0, "flagged": 0}
    assert notes.read_bytes() == first


# ---- source ids ----------------------------------------------------------

def one_source(tmp_path, source_id):
    episode = episode_of([[["a"]]])
    return setup(tmp_path, episode, evidence_of(("a", source_id, "p. 3", "some words")))


def assert_refused(out, notes, before):
    assert out.returncode == 1 and "Traceback" not in out.stderr, out.stderr
    assert "nothing was changed" in out.stderr
    assert notes.read_bytes() == before


@pytest.mark.parametrize("source_id", ["..", ".", "../out", "a/b", "a\\b", "/etc/passwd", "C:", "C:book",
                                       "-x", "--all", "a b", "a\n", ""])
def test_bad_source_id_is_refused_for_the_pages_folder(tmp_path, source_id):
    notes, ev, pages = one_source(tmp_path, source_id)
    (tmp_path / "out.json").write_text('{"pages": [{"trove_page": 3, "text": "some words"}]}', encoding="utf-8")
    before = notes.read_bytes()
    assert_refused(run(notes, ev, "--pages-dir", pages), notes, before)


def test_symlink_out_of_the_pages_folder_is_refused(tmp_path):
    notes, ev, pages = one_source(tmp_path, "src-a")
    target = tmp_path / "secret.json"
    target.write_text('{"pages": [{"trove_page": 3, "text": "some words"}]}', encoding="utf-8")
    try:
        os.symlink(str(target), str(pages / "src-a.json"))
    except (OSError, NotImplementedError):
        pytest.skip("no symlinks here")
    before = notes.read_bytes()
    assert_refused(run(notes, ev, "--pages-dir", pages), notes, before)


@pytest.mark.parametrize("source_id", ["--all", "-x", "a b"])
def test_option_like_id_never_reaches_aw(tmp_path, source_id):
    notes, ev, _ = one_source(tmp_path, source_id)
    fake = tmp_path / "aw.py"
    fake.write_text("open(__file__ + '.ran', 'w')\n", encoding="utf-8")
    before = notes.read_bytes()
    assert_refused(run(notes, ev, "--aw", fake), notes, before)
    assert not (tmp_path / "aw.py.ran").exists()


# ---- writing -------------------------------------------------------------

def test_failure_halfway_leaves_the_file_as_it_was(tmp_path):
    episode = episode_of([[["a"], ["b"]]])
    evidence = evidence_of(("a", "src-a", "p. 3", "some words"), ("b", "src-b", "p. 3", "more words"))
    notes, ev, _ = setup(tmp_path, episode, evidence)
    fake = tmp_path / "aw.py"
    fake.write_text("import json, sys\n"
                    "if 'src-b' in sys.argv: sys.exit('boom')\n"
                    "print(json.dumps({'pages': [{'trove_page': 3, 'text': 'some words'}]}))\n", encoding="utf-8")
    before = notes.read_bytes()
    out = run(notes, ev, "--aw", fake)
    assert out.returncode == 1 and notes.read_bytes() == before


@pytest.mark.parametrize("error,code", [(OSError("disk"), 1), (KeyboardInterrupt(), 130)])
def test_write_is_atomic(tmp_path, monkeypatch, error, code):
    notes, ev, pages = setup(tmp_path, load("episode-en.json"), load("evidence.json"))
    before, names = notes.read_bytes(), sorted(os.listdir(str(tmp_path)))

    def fail(src, dst):
        assert Path(src).parent == notes.resolve().parent
        raise error

    monkeypatch.setattr(locate.os, "replace", fail)
    assert locate.main([str(notes), "--evidence", str(ev), "--pages-dir", str(FIX / "pages")]) == code
    assert notes.read_bytes() == before and sorted(os.listdir(str(tmp_path))) == names


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_file_mode_is_kept(tmp_path):
    notes, ev, _ = setup(tmp_path, load("episode-en.json"), load("evidence.json"))
    os.chmod(str(notes), 0o644)
    assert run(notes, ev, "--pages-dir", FIX / "pages").returncode == 0
    assert os.stat(str(notes)).st_mode & 0o777 == 0o644


# ---- page words in the episode's language --------------------------------

ENGLISH_PAGE_WORDS = re.compile(r"(?<![A-Za-z])(pp?\.|pages?|Printed)(?![A-Za-z])", re.I)


@pytest.mark.parametrize("locator,worded", [
    ("p. 12", "\u05e2\u05de\u05d5\u05d3 12"),
    ("Page 12", "\u05e2\u05de\u05d5\u05d3 12"),
    ("pp. 12-14", "\u05e2\u05de\u05d5\u05d3\u05d9\u05dd 12-14"),
    ("Printed page 40", "\u05e2\u05de\u05d5\u05d3 \u05de\u05e7\u05d5\u05e8\u05d9 40"),
    ("Trove page 40", "\u05e2\u05de\u05d5\u05d3 40 \u05d1-Trove"),
    ("chapter 3, the introduction", "chapter 3, the introduction"),
])
def test_known_locator_forms_in_hebrew(locator, worded):
    assert locate.worded_locator(locator, "he") == worded
    assert locate.worded_locator(locator, "en") == locator


def test_hebrew_notes_have_no_english_page_words(tmp_path):
    episode = episode_of([[["a"], ["b"]]], language="he")
    evidence = evidence_of(("a", "src-a", "Printed page 40", "alpha words"), ("b", "src-a", "p. 3", "absent words"))
    notes, ev, pages = setup(tmp_path, episode, evidence, {"src-a": {3: "other", 40: "x", 41: "alpha words"}})
    before = visible(notes.read_text(encoding="utf-8"))
    assert not ENGLISH_PAGE_WORDS.search(before), before
    run(notes, ev, "--pages-dir", pages)
    after = notes.read_text(encoding="utf-8")
    assert not ENGLISH_PAGE_WORDS.search(after), after
    assert "\u05e2\u05de\u05d5\u05d3 41; \u05e6\u05d5\u05d9\u05df \u05db\u05da: \u05e2\u05de\u05d5\u05d3 \u05de\u05e7\u05d5\u05e8\u05d9 40" in after
    assert "\u05e2\u05de\u05d5\u05d3 3 \u2014 " + locate.LABELS["he"]["flag"] in after


def test_empty_locator_leaves_no_stray_comma(tmp_path):
    episode = episode_of([[["a"]]])
    notes, ev, pages = setup(tmp_path, episode, evidence_of(("a", "src-a", "", "absent")), {"src-a": {3: "x"}})
    assert "  - A Book <!-- " in notes.read_text(encoding="utf-8")
    run(notes, ev, "--pages-dir", pages)
    assert "  - A Book \u2014 " + locate.FLAG in notes.read_text(encoding="utf-8")
