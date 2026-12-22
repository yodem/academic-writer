"""locate.py: exact Trove pages for the show notes, and the normaliser it shares with textmatch.ts."""
import json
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

FLAG = "\u26a0 could not place this quote in the source; check it by hand"


def load(name):
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def run_locate(notes, evidence, pages_dir):
    return subprocess.run([sys.executable, str(LOCATE), str(notes), "--evidence", str(evidence),
                           "--pages-dir", str(pages_dir)], capture_output=True, text=True)


def make_notes(tmp_path, episode_name="episode-he.json"):
    episode = load(episode_name)
    evidence = load("evidence.json")
    notes = tmp_path / "show-notes.md"
    notes.write_text(render.show_notes(episode, [{"startMs": 0, "title": "Start"}], evidence), encoding="utf-8")
    return notes


@pytest.mark.parametrize("raw,expected", [
    ("Hello, World!", "hello world"),
    ("  Many   spaces\n here ", "many spaces here"),
    ("\u05d4\u05b8\u05e2\u05d5\u05b9\u05e8\u05b5\u05da\u05b0", "\u05d4\u05e2\u05d5\u05e8\u05da"),  # niqqud
    ("\u05e6\u05d4\u05f4\u05dc", "\u05e6\u05d4\u05dc"),  # gershayim inside a word
    ("\u05d2\u05f3\u05d9\u05e0\u05d2", "\u05d2\u05d9\u05e0\u05d2"),  # geresh
    ("don\u2019t say \"no\"", "dont say no"),  # in-word quotes dropped
    ("\u200fabc\u200e def\u202a", "abc def"),  # bidi marks
    ("a-b, c.d; e/f", "a b c d e f"),  # punctuation to spaces
    ("\u05d0\u05d1\u05be\u05d2", "\u05d0\u05d1 \u05d2"),  # maqaf is punctuation, not a mark
    ("e\u0301", "\u00e9"),  # NFC
    ("", ""),
])
def test_normalizer_matches_textmatch(raw, expected):
    assert locate.normalize_text(raw) == expected


def test_quotes_placed_including_niqqud_page(tmp_path):
    notes = make_notes(tmp_path)
    out = run_locate(notes, FIX / "evidence.json", FIX / "pages")
    assert out.returncode == 0, out.stderr
    text = notes.read_text(encoding="utf-8")
    assert "<!--" not in text
    title = load("episode-he.json")["sources"][0]["title"]
    assert "  - Trove: %s, \u05e2\u05de\u05d5\u05d3 12\n" % title in text  # the page has niqqud, the evidence quote does not
    summary = json.loads(out.stdout)
    assert summary["placed"] >= 1 and summary["flagged"] == 0


def test_unknown_quote_flagged_and_exit_zero(tmp_path):
    evidence = load("evidence.json")
    evidence["passages"][0]["quote"] = "a sentence that is nowhere in the book"
    ev = tmp_path / "evidence.json"
    ev.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    notes = tmp_path / "show-notes.md"
    notes.write_text("- p-he-1 (src-he-1, p. 12): \"x\"\n  <!-- locate -->\n", encoding="utf-8")
    out = run_locate(notes, ev, FIX / "pages")
    assert out.returncode == 0
    assert json.loads(out.stdout) == {"placed": 0, "flagged": 1}
    assert "  " + FLAG in notes.read_text(encoding="utf-8")


def test_idempotent(tmp_path):
    notes = make_notes(tmp_path)
    run_locate(notes, FIX / "evidence.json", FIX / "pages")
    first = notes.read_bytes()
    out = run_locate(notes, FIX / "evidence.json", FIX / "pages")
    assert out.returncode == 0
    assert notes.read_bytes() == first
    assert json.loads(out.stdout) == {"placed": 0, "flagged": 0}


def test_multi_page_prefers_locator_and_notes_others(tmp_path):
    pages_dir = tmp_path / "pages"
    pages_dir.mkdir()
    (pages_dir / "s1.json").write_text(json.dumps({"lookup_id": "s1", "pages": [
        {"trove_page": 3, "text": "The Same Line appears here."},
        {"trove_page": 7, "text": "Again: the same line, with other words."},
    ], "missing_pages": []}), encoding="utf-8")
    ev = {"passages": [
        {"id": "a", "sourceId": "s1", "locator": "p. 7", "quote": "the same line"},
        {"id": "b", "sourceId": "s1", "locator": "p. 9", "quote": "the same line"},
    ]}
    evp = tmp_path / "evidence.json"
    evp.write_text(json.dumps(ev), encoding="utf-8")
    notes = tmp_path / "n.md"
    notes.write_text("- a (s1, p. 7): \"q\"\n  <!-- locate -->\n- b (s1, p. 9): \"q\"\n  <!-- locate -->\n",
                     encoding="utf-8")
    assert run_locate(notes, evp, pages_dir).returncode == 0
    lines = notes.read_text(encoding="utf-8").splitlines()
    assert lines[1] == "  Trove: s1, page 7 (also p. 3)"
    assert lines[3] == "  Trove: s1, page 3 (also p. 7)"


def test_hebrew_preserved_outside_placeholders(tmp_path):
    notes = make_notes(tmp_path)
    before = notes.read_text(encoding="utf-8").splitlines()
    run_locate(notes, FIX / "evidence.json", FIX / "pages")
    after = notes.read_text(encoding="utf-8").splitlines()
    assert len(before) == len(after)
    for b, a in zip(before, after):
        if "<!-- locate:" not in b:
            assert a.encode("utf-8") == b.encode("utf-8")


def test_missing_pages_file_is_an_io_error(tmp_path):
    notes = make_notes(tmp_path)
    out = run_locate(notes, FIX / "evidence.json", tmp_path / "nowhere")
    assert out.returncode == 1


# ---- which aw it runs ----------------------------------------------------

def test_default_aw_is_the_plugins_bundled_bin_aw():
    cmd = locate.aw_command(None)
    # scripts/podcast/locate.py -> <plugin root>/bin/aw, found from the script and not from PATH
    assert cmd[-1] == str(PODCAST.parent.parent / "bin" / "aw")
    assert cmd[-1] != "aw"
    assert locate.bundled_aw() == PODCAST.parent.parent / "bin" / "aw"


def test_aw_override_with_spaces_stays_one_argument(tmp_path):
    folder = tmp_path / "my plugin"
    folder.mkdir()
    fake = folder / "aw"
    fake.write_text("#!/usr/bin/env node\n", encoding="utf-8")
    cmd = locate.aw_command(str(fake))
    assert cmd[-1] == str(fake) and len(cmd) <= 2
    assert locate.aw_command("node /x/aw --flag") == ["node", "/x/aw", "--flag"]


def test_aw_is_asked_for_pages_as_an_argument_list_never_for_all(monkeypatch):
    seen = []

    class Done:
        stdout = b'{"pages": [{"trove_page": 3, "text": "hello"}], "missing_pages": []}'

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return Done()

    monkeypatch.setattr(locate.procs, "run", fake_run)
    args = locate.argparse.Namespace(pages_dir=None, aw=None, run=None, project_dir="a b", data_dir=None)
    src = locate.AwPages("src1", args)
    src.ensure([3])
    assert src.text == {3: "hello"}
    cmd = seen[0]
    assert isinstance(cmd, list) and str(locate.bundled_aw()) in cmd
    assert cmd[cmd.index("--project-dir") + 1] == "a b"
    assert cmd[cmd.index("--pages") + 1] == "3" and "--all" not in cmd


# ---- reading through aw: only the cited pages, a few at a time -----------

FAKE_AW = r'''
import json, sys
argv = sys.argv[1:]
if "--all" in argv:
    sys.stderr.write("--all is not allowed\n")
    sys.exit(2)
pages = json.load(open(sys.argv[0].replace("aw.py", "book.json"), encoding="utf-8"))
spec = argv[argv.index("--pages") + 1]
a, _, b = spec.partition("-")
want = list(range(int(a), int(b or a) + 1))
with open(sys.argv[0].replace("aw.py", "calls.log"), "a", encoding="utf-8") as fh:
    fh.write(spec + "\n")
have = [n for n in want if str(n) in pages]
given, rest = have[:2], have[2:]
print(json.dumps({"pages": [{"trove_page": n, "text": pages[str(n)]} for n in given],
                  "missing_pages": rest + [n for n in want if str(n) not in pages]}))
'''


def fake_book(tmp_path, pages):
    (tmp_path / "aw.py").write_text(FAKE_AW, encoding="utf-8")
    (tmp_path / "book.json").write_text(json.dumps({str(k): v for k, v in pages.items()}), encoding="utf-8")
    return tmp_path / "aw.py"


def run_with_aw(tmp_path, aw, passages):
    ev = {"passages": [{"id": "q%d" % i, "sourceId": "s1", "locator": loc, "quote": quote}
                       for i, (loc, quote) in enumerate(passages)]}
    evp = tmp_path / "evidence.json"
    evp.write_text(json.dumps(ev), encoding="utf-8")
    notes = tmp_path / "n.md"
    notes.write_text("".join("- q%d (s1, x): \"q\"\n  <!-- locate -->\n" % i for i in range(len(passages))),
                     encoding="utf-8")
    out = subprocess.run([sys.executable, str(LOCATE), str(notes), "--evidence", str(evp), "--aw", str(aw)],
                         capture_output=True, text=True)
    return out, notes.read_text(encoding="utf-8").splitlines()


def test_aw_reads_cited_pages_even_when_it_serves_two_per_call(tmp_path):
    pages = {n: "Page %d has the unique phrase number%d in it." % (n, n) for n in range(1, 120)}
    aw = fake_book(tmp_path, pages)
    cites = [("Trove page 29", "unique phrase number29"), ("p. 77", "unique phrase number77"),
             ("\u05e2\u05de' 80", "unique phrase number80"), ("Printed page 101", "unique phrase number101")]
    out, lines = run_with_aw(tmp_path, aw, cites)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"placed": 4, "flagged": 0}
    assert lines[1] == "  Trove: s1, page 29" and lines[3] == "  Trove: s1, page 77"
    assert lines[5] == "  Trove: s1, page 80" and lines[7] == "  Trove: s1, page 101"
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").split()
    for spec in calls:
        a, _, b = spec.partition("-")
        assert int(b or a) - int(a) + 1 <= 5
    assert "1-119" not in calls and len(calls) < 20  # nowhere near the whole book


def test_quote_on_the_next_page_is_placed_with_the_right_page(tmp_path):
    pages = {n: "Filler text of page %d." % n for n in range(1, 60)}
    pages[41] = "Here is the sentence that runs over onto the following page."
    aw = fake_book(tmp_path, pages)
    out, lines = run_with_aw(tmp_path, aw, [("Printed page 40", "sentence that runs over"),
                                            ("Trove page 40", "text that is nowhere at all")])
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"placed": 1, "flagged": 1}
    assert lines[1] == "  Trove: s1, page 41"
    assert lines[3] == "  " + FLAG


def test_locator_without_a_page_number_is_flagged_without_reading(tmp_path):
    aw = fake_book(tmp_path, {1: "some words here"})
    out, lines = run_with_aw(tmp_path, aw, [("the introduction", "some words here")])
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == {"placed": 0, "flagged": 1}
    assert not (tmp_path / "calls.log").exists()


def test_page_past_the_end_of_the_book_does_not_stop_the_run(tmp_path):
    pages = {n: "Words on page %d." % n for n in range(1, 11)}
    pages[10] = "The closing words of the whole book."
    aw = fake_book(tmp_path, pages)
    out, lines = run_with_aw(tmp_path, aw, [("p. 10", "closing words of the whole")])
    assert out.returncode == 0, out.stderr
    assert lines[1] == "  Trove: s1, page 10"
