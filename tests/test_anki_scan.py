"""scan.py: planned paragraphs beside their page images, and the corrections an agent returns."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "tests" / "fixtures" / "anki"
sys.path.insert(0, str(ROOT / "src" / "scripts" / "anki"))

import deck  # noqa: E402
import scan  # noqa: E402

SLUG = "river-ethics"


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "anki" / SLUG
    folder.mkdir(parents=True)
    course_map = json.loads((FIX / "course.json").read_text(encoding="utf-8"))
    course_map["lessons"][0]["readings"][0]["pdf"] = "a.pdf"
    deck.save(folder, "course", course_map)
    for name, target in (("pack", "pack-1.json"), ("plan", "plan-1.json")):
        (folder / target).write_bytes((FIX / f"{name}.json").read_bytes())
    (tmp_path / "a.pdf").write_bytes(b"%PDF")
    return folder


def renderer(pdf, paragraphs, pages, images, offset, rtl):
    images.mkdir(parents=True, exist_ok=True)
    name = images / "page-1.png"
    name.write_bytes(b"png")
    return {p["id"]: [str(name)] for p in paragraphs}


def test_planned_paragraphs_stand_beside_their_page_images(folder, tmp_path):
    report = scan.write(folder, 1, tmp_path / "scan.txt", tmp_path / "img", tmp_path, renderer=renderer)
    text = "".join(Path(n).read_text(encoding="utf-8") for n in report["files"])
    pack = deck.load(folder, "pack", 1)
    plan = deck.load(folder, "plan", 1)
    wanted = {e["id"] for e in plan["paragraphs"] if e["ideas"]}
    for p in pack["works"][0]["paragraphs"]:
        assert (f"=== {p['id']} " in text) == (p["id"] in wanted)
    assert "page-1.png" in text and report["paragraphs"] > 0


def test_fixes_are_applied_and_recorded_once(folder, tmp_path):
    pack = deck.load(folder, "pack", 1)
    para = pack["works"][0]["paragraphs"][1]
    one, two = para["sentences"][0], para["sentences"][1]
    fixes = {"fixes": [
        {"para": para["id"], "sentence": 1, "wrong": " ".join(one.split()[:2]), "right": "אכן"},
        {"para": para["id"], "sentence": 2, "wrong": " ".join(two.split()[:2]), "right": "לא", "published": True},
        {"para": para["id"], "sentence": 1, "wrong": "no such words", "right": "x"}],
        "unreadable": [{"para": para["id"], "sentence": 1, "why": "blurred"}]}
    path = tmp_path / "fix.json"
    path.write_text(json.dumps(fixes), encoding="utf-8")
    for _ in range(2):
        report = scan.apply(folder, 1, [str(path)])
    after = deck.pack_index(deck.load(folder, "pack", 1))[para["id"]]
    assert after["sentences"][0].startswith("אכן ")
    assert after["sentences"][1].startswith(" ".join(two.split()[:2]) + " [לא] ")  # a published correction, in brackets
    assert all(s in after["text"] for s in after["sentences"])
    saved = deck._read(folder / "text-fixes-1.json")["fixes"]
    assert [f["was"] for f in saved] == [one, two]
    assert len(report["notApplied"]) == 1 and report["unreadable"]


def test_real_page_images(tmp_path):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    for text, width in (("nothing to do with it", 400), ("the orchard has many quiet paths", 900)):
        doc.new_page(width=width, height=600).insert_text((60, 100), text, fontsize=10)
    doc.save(str(tmp_path / "a.pdf"))
    para = {"id": "w1-7-1", "text": "The orchard has many quiet paths.", "page": "7"}
    found = scan.render_pages(tmp_path / "a.pdf", [para], [7], tmp_path / "img", None, True)
    assert [Path(f).name for f in found["w1-7-1"]] == ["w1-2R.png", "w1-2L.png"]  # found by its text, a spread
    assert all(Path(f).stat().st_size for f in found["w1-7-1"])
