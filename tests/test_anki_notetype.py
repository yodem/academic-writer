"""The Anki note type: templates, style, fonts, and the code that fills the fields."""
import base64
import copy
import html
import json
import random
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "src" / "scripts" / "anki"
NOTETYPE = SCRIPTS / "notetype"
FIX = ROOT / "tests" / "fixtures" / "anki"
sys.path.insert(0, str(SCRIPTS))

import deck  # noqa: E402
import notecard  # noqa: E402

FIELD_LIST = ["ID", "Kind", "Type", "Work", "Question", "Short", "Elaboration", "Context", "Sources", "Term",
              "Original", "Before", "After", "SidesFront", "Sides", "TableFront", "Table", "Hash"]
DOMAIN = deck.load_domain("philosophy")
CARDS = json.loads((FIX / "cards.json").read_text(encoding="utf-8"))["cards"]
SECTION = re.compile(r"\{\{([#^])([^}]+)\}\}((?:(?!\{\{[#^]\2\}\}).)*?)\{\{/\2\}\}", re.S)
VOID = {"br", "input", "path"}


def mustache(template, values):
    """What Anki does with these templates: conditional sections, then plain replacement."""
    while SECTION.search(template):
        template = SECTION.sub(lambda m: m[3] if bool(values[m[2]]) == (m[1] == "#") else "", template)
    return re.sub(r"\{\{([^}]+)\}\}", lambda m: values[m[1]], template)


class Tags(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.open, self.tags, self.text = [], [], []
        self.feed(markup)
        self.close()
        assert not self.open, f"unclosed: {self.open}"

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag not in VOID:
            self.open.append(tag)

    def handle_endtag(self, tag):
        if tag not in VOID:
            assert self.open and self.open.pop() == tag, f"bad nesting at </{tag}>"

    def handle_data(self, data):
        self.text.append(data)

    def classes(self):
        return [name for _, attrs in self.tags for name in (attrs.get("class") or "").split()]


def sides_of(side):
    front, back = notecard.templates()
    values = notecard.fields(side, DOMAIN)
    return values, mustache(front, values), mustache(back, values)


def by_type(name, layer=None):
    return copy.deepcopy(next(c for c in CARDS if c["type"] == name and (layer is None or c["layer"] == layer)))


def test_field_list_is_fixed():
    assert list(notecard.FIELDS) == FIELD_LIST
    assert notecard.NOTE_TYPE == "Academic Writer"
    for card in CARDS:
        values = notecard.fields(card, DOMAIN)
        assert list(values) == FIELD_LIST
        assert all(isinstance(value, str) for value in values.values())
        assert values["ID"] == card["id"] and values["Hash"] == deck.content_hash(card)
    used = set(re.findall(r"\{\{[#^/]?([^}]+)\}\}", "".join(notecard.templates())))
    assert used <= set(FIELD_LIST)


def test_four_parts_in_order():
    for card in CARDS:
        values, _, back = sides_of(card)
        text = "".join(Tags(back).text)
        marks = [back.index('class="reply"'), back.index("הרחבה"), back.index("הקשר בטקסט"), back.index("ציטוט"),
                 back.index('class="src"')]
        assert marks == sorted(marks), card["type"]
        assert f'<p class="reply">{values["Short"]}</p>' in back
        # a diagram comes once, between the answer in words and the elaboration
        drawn = any(values[name] for name in ("Before", "After", "Sides", "Table"))
        assert back.count('class="s s-fig"') == drawn, card["type"]
        assert not drawn or marks[0] < back.index('class="s s-fig"') < marks[1], card["type"]
        assert values["Elaboration"] in text and values["Context"] in text


def test_layout_per_type():
    seen = set()
    for card in CARDS:
        values, front, back = sides_of(card)
        layout = deck.layout_for(card, DOMAIN)
        seen.add(layout)
        kind = deck.kind_for(card, DOMAIN)
        label = "הרצאה" if card["layer"] == "lecture" else deck.types(DOMAIN)[card["type"]]["label"]
        assert values["Kind"] == kind and values["Type"] == label
        assert f"k-{kind}" in front and f"k-{kind}" in back
        assert f".k-{kind}{{" in notecard.style() and f".nightMode .k-{kind}{{" in notecard.style()
        assert bool(values["Term"]) == (layout == "entry")
        assert bool(values["Before"]) == (layout == "argument")
        assert bool(values["Sides"]) == bool(values["SidesFront"]) == (layout == "sides")
        assert bool(values["Table"]) == bool(values["TableFront"]) == (layout == "map")
        for name in ("Before", "After", "SidesFront", "Sides", "TableFront", "Table", "Sources"):
            Tags(values[name])
        Tags(front), Tags(back)
    assert seen == {"entry", "statement", "sides", "argument", "map", "spoken"}


def test_language_cards():
    language = deck.load_domain("language")
    front, back = notecard.templates()
    style = notecard.style()
    for name in ("rule", "correction"):
        card = dict(by_type("claim"), type=name, short="כדי <b>")
        if name == "correction":
            card["wrong"] = "בכדי <b>"
        values = notecard.fields(card, language)
        assert list(values) == FIELD_LIST and values["Kind"] == name
        shown_front, shown_back = mustache(front, values), mustache(back, values)
        Tags(shown_front), Tags(shown_back)
        assert "כדי &lt;b&gt;" in shown_back and f"k-{name}" in shown_front
        assert f".k-{name}{{" in style and f".nightMode .k-{name}{{" in style
        shown = "".join(Tags(shown_front).text)
        assert ("בכדי <b>" in shown) == (name == "correction")
        assert "כדי <b>" not in shown.replace("בכדי <b>", "")
        assert shown_back.count('class="s s-fig"') == (name == "correction")


def test_argument_wires():
    reason = by_type("reason")
    reason["short"] = "משום שהחובה תלויה בהנאה."
    values = notecard.fields(reason, DOMAIN)
    assert values["Short"] == "החובה תלויה בהנאה." and "משום ש־" in values["Before"]
    assert 'class="link up"' in values["Before"] and not values["After"]

    premise = notecard.fields(by_type("premise"), DOMAIN)
    assert 'class="n prem"' in premise["Before"]
    assert premise["After"] == '<div class="link ">לכן</div><div class="n end"><p>החובה תלויה בהנאה.</p></div>'

    argument = notecard.fields(by_type("argument"), DOMAIN)
    assert argument["Before"].endswith('<div class="link ">לכן</div>') and not argument["After"]

    objection = by_type("objection")
    objection.update(chain=["א", "ב", "GAP"], roles=["טענה", "שאלה נגדית", "תשובה"])
    values = notecard.fields(objection, DOMAIN)
    assert values["Before"] == ('<div class="n claim"><span class="role">טענה</span><p>א</p></div>'
                                '<div class="n turn"><span class="role">שאלה נגדית</span><p>ב</p></div>')


@pytest.mark.parametrize("chain", [["GAP", "ב", "ג"], ["א", "GAP", "ג"], ["א", "ב", "ג", "GAP"]])
@pytest.mark.parametrize("name", ["reason", "argument", "premise", "objection"])
def test_no_chain_step_is_lost(name, chain):
    card = by_type(name)
    card.update(chain=chain, roles=["ר1", "ר2", "ר3", "ר4"][:len(chain)])
    values = notecard.fields(card, DOMAIN)
    shown = "".join(Tags(values["Before"] + values["After"]).text)
    for step in chain:
        assert step == "GAP" or step in shown
    assert mustache(notecard.templates()[1], values).count('class="fig"') == 1


def test_front_html_has_no_answer():
    for card in CARDS:
        card = copy.deepcopy(card)
        secrets = ["SECRETSHORT", "SECRETELAB", "SECRETCONTEXT", "SECRETTEXT", "SECRETCITE", "SECRETVALUE"]
        card.update(short=secrets[0], elaboration=secrets[1], context=secrets[2])
        for source in card["sources"]:
            source.update(text=secrets[3], key=[secrets[3]], cite=secrets[4], translation="SECRETTRANSLATION")
        for side in card.get("sides", []):
            side["values"] = [f"{secrets[5]}{i}" for i in range(len(side["values"]))]
        _, front, back = sides_of(card)
        for secret in secrets[:5]:
            assert secret in back, (card["type"], secret)
        assert "SECRET" not in front, card["type"]


def test_no_script_needed():
    front, back = notecard.templates()
    for card in CARDS:
        _, shown_front, shown_back = sides_of(card)
        for markup in (front, back, shown_front, shown_back):
            assert "<script" not in markup.lower()
            assert not re.search(r"\son\w+\s*=", markup) and "javascript:" not in markup.lower()
        parsed = Tags(shown_back)
        boxes = [attrs["id"] for tag, attrs in parsed.tags if tag == "input" and attrs.get("type") == "checkbox"]
        labels = [attrs["for"] for tag, attrs in parsed.tags if tag == "label"]
        assert boxes == labels and len(set(boxes)) == len(boxes)
    # the whole paragraph is opened by the style sheet alone
    assert ".toggle:not(:checked)~.para .ctx" in notecard.style()


def test_key_sentence_first_then_whole_paragraph():
    card = by_type("argument")
    card["sources"] = [dict(card["sources"][0], text="אחד. שתיים. שלוש. ארבע. חמש.", key=["שתיים.", "שלוש.", "חמש."])]
    markup = notecard.fields(card, DOMAIN)["Sources"]
    assert re.findall(r"<mark>(.*?)</mark>", markup) == ["שתיים. שלוש.", "חמש."]
    para = re.search(r'<p class="para"[^>]*>(.*?)</p>', markup, re.S)[1]
    assert "".join(Tags(re.sub(r'<span class="cut">.*?</span>', "", para)).text) == "אחד. שתיים. שלוש. ארבע. חמש."
    assert para.count('class="cut"') == 2
    assert 'class="toggle"' in markup


def test_key_not_in_paragraph_is_refused():
    card = by_type("claim")
    card["sources"][0]["key"] = ["לא בפסקה."]
    with pytest.raises(deck.DeckError):
        notecard.fields(card, DOMAIN)


def test_source_without_copied_quote_is_refused():
    card = by_type("claim")
    del card["sources"][0]["text"]
    with pytest.raises(deck.DeckError):
        notecard.fields(card, DOMAIN)


def test_overview_shows_all_paragraphs():
    card = by_type("overview")
    card["sources"] = [dict(card["sources"][i % 2], para=f"x{i}") for i in range(7)]
    markup = notecard.fields(card, DOMAIN)["Sources"]
    parsed = Tags(markup)
    assert parsed.classes().count("src") == parsed.classes().count("para") == 7
    assert not [t for t, _ in parsed.tags if t in ("input", "label")]
    shown = "".join(parsed.text)
    for source in card["sources"]:
        for sentence in source["text"].split(". "):
            assert sentence in shown


def test_overview_table_takes_any_number_of_columns():
    card = by_type("overview")
    card["rows"] = ["שורה"]
    card["sides"] = [{"name": n, "values": [n + "1"]} for n in "אבג"]
    card["elaboration"] = "א1, ב1, ג1. והשאר נשאר."
    values = notecard.fields(card, DOMAIN)
    assert values["Table"].count("<th ") == 3 and 'colspan="3"' in values["Table"]
    assert values["Elaboration"] == "והשאר נשאר."
    card["elaboration"] = "א1, ב1, ג1."
    assert notecard.fields(card, DOMAIN)["Elaboration"] == "א1, ב1, ג1."


def test_directions_and_translation():
    card = by_type("objection")
    card["sources"][0]["translation"] = "תרגום <לדוגמה>"
    markup = notecard.fields(card, DOMAIN)["Sources"]
    assert '<p class="para" dir="ltr" lang="en">' in markup and '<p class="cite" dir="ltr" lang="en">' in markup
    assert markup.index('class="para"') < markup.index('class="tr"') < markup.index('class="cite"')
    assert ">תרגום</span>" in markup and "תרגום &lt;לדוגמה&gt;" in markup
    hebrew = notecard.fields(by_type("claim", "text"), DOMAIN)["Sources"]
    assert '<p class="para" dir="rtl" lang="he">' in hebrew and '<span class="pp">עמ\' 16</span>' in hebrew
    assert 'class="tr"' not in hebrew
    for template in notecard.templates():
        assert 'dir="rtl"' in template


def test_all_text_is_escaped():
    rng = random.Random(7)
    alphabet = ["<", ">", "&", '"', "'", "א", "ּ", "׳", "״", "a", " ", "</p>", "<script>", "&lt;"]
    for _ in range(40):
        for card in CARDS:
            card = copy.deepcopy(card)
            word = lambda: "w" + "".join(rng.choice(alphabet) for _ in range(12)) + "w"
            for name in ("work", "question", "short", "elaboration", "context", "term", "original", "axis", "link"):
                if name in card:
                    card[name] = word()
            card["chain"] = [word() if step != "GAP" else step for step in card.get("chain", [])]
            card["roles"] = [word() for _ in card.get("roles", [])]
            card["rows"] = [word() for _ in card.get("rows", [])]
            for side in card.get("sides", []):
                side.update(name=word(), values=[word() for _ in side["values"]])
            for source in card["sources"]:
                text = word()
                source.update(text=text, key=[text], cite=word(), translation=word())
            for name in ("chain", "roles", "rows"):
                if not card[name]:
                    del card[name]
            values, front, back = sides_of(card)
            for markup in (front, back):
                tags = {tag for tag, _ in Tags(markup).tags}
                assert tags <= {"div", "p", "span", "b", "input", "label", "svg", "path", "mark", "table", "tr", "th", "td"}
            text = "".join(Tags(back).text)
            assert card["question"] in text and card["sources"][0]["cite"] in text
            assert html.escape(card["work"], quote=False) == values["Work"]


def test_body_text_at_least_16px():
    css = re.sub(r"data:font/woff2;base64,[A-Za-z0-9+/=]+", "", notecard.style())
    sizes = [float(m) for m in re.findall(r"font-size:\s*(?:clamp\()?(\d+(?:\.\d+)?)px", css)]
    sizes += [float(m) for m in re.findall(r"font:\s*\d+ (\d+(?:\.\d+)?)px", css)]
    assert len(sizes) > 15 and min(sizes) >= 16
    assert not re.search(r"font(-size)?:[^;}]*\d(r?em|%|pt|v[wh])[\s;/}]", css)
    assert re.search(r"\.card\{[^}]*font:400 18px", css)


def test_fonts_are_embedded_with_their_licences():
    css = notecard.style()
    urls = re.findall(r"url\(([^)]*)\)", css)
    assert len(urls) == 2 and all(u.startswith("data:font/woff2;base64,") for u in urls)
    assert all(base64.b64decode(u.split(",", 1)[1])[:4] == b"wOF2" for u in urls)
    licences = sorted(NOTETYPE.glob("OFL-*.txt"))
    assert len(licences) == 2
    for licence in licences:
        assert "SIL OPEN FONT LICENSE Version 1.1" in licence.read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["_c-sans.woff2", "_c-serif.woff2"])
def test_font_keeps_the_letters_cards_need(name):
    ttlib = pytest.importorskip("fontTools.ttLib")
    pytest.importorskip("brotli")
    have = set(ttlib.TTFont(NOTETYPE / name).getBestCmap())
    need = "AZaz09.,;:?!()[]–—‘’“”…ÄÖÜäöüßàâçéèêëîïôœùûÿāēīōū"
    if name == "_c-sans.woff2":
        need += "אבגדהוזחטיךכלםמןנסעףפץצקרשת־׳״" + "".join(map(chr, range(0x5B0, 0x5BD))) + "ׁׂ"
    assert not [c for c in need if ord(c) not in have]


@pytest.mark.parametrize("markup", ["[sound:x.mp3]", "[SOUND:x.mp3]", "[anki:play:q:0]", "[anki:tts lang=he]a[/anki:tts]",
                                    "[latex]a[/latex]", "[$]a[/$]", "[$$]a[/$$]"])
def test_source_text_cannot_start_an_anki_tag(markup):
    """Anki reads these from a field as media or LaTeX; source text is data."""
    card = copy.deepcopy(by_type("claim", "text"))
    source = card["sources"][0]
    source["text"], source["key"], source["cite"] = f"א. {markup} [12] ב.", [f"{markup} [12] ב."], f"ספר {markup}"
    for name in ("work", "question", "short", "elaboration", "context"):
        card[name] = f"א {markup}"
    values = notecard.fields(card, DOMAIN)
    shown = "".join(values.values())
    assert not re.search(r"\[/?(?:sound:|anki:|latex\]|\$\$?\])", shown, re.I)
    assert "[12]" in shown  # an ordinary bracket stays as printed
