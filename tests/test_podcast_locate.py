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
    assert "<!-- locate -->" not in text
    assert "  Trove: src-he-1, page 12" in text  # the page has niqqud, the evidence quote does not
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
        if b.strip() != "<!-- locate -->":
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


def test_load_pages_runs_the_default_aw_as_an_argument_list(monkeypatch):
    seen = {}

    class Done:
        stdout = b'{"pages": [{"trove_page": 3, "text": "hello"}]}'

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return Done()

    monkeypatch.setattr(locate.subprocess, "run", fake_run)
    args = locate.argparse.Namespace(pages_dir=None, aw=None, run=None, project_dir="a b", data_dir=None)
    pages = locate.load_pages("src1", args)
    assert pages == [{"page": 3, "text": "hello"}]
    assert isinstance(seen["cmd"], list) and str(locate.bundled_aw()) in seen["cmd"]
    assert seen["cmd"][seen["cmd"].index("--project-dir") + 1] == "a b"
