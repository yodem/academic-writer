"""The "Academic Writer" Anki note type: one card of the card file into its field values, plus templates and style.

Templates and style live in notetype/. All text is HTML-escaped; only this module writes tags, and nothing that
reaches a front field holds the answer.

    fields(card, domain) -> dict[str, str]     the FIELDS of the note, in order
    templates() -> (front, back)
    style() -> str                             the style sheet with the fonts inside it
"""
from __future__ import annotations

import base64
import html
import re
from typing import Any, Dict, List, Tuple

import deck

NOTETYPE = deck.HERE / "notetype"
NOTE_TYPE = "Academic Writer"
TEMPLATE_NAME = "Card 1"
# The list is fixed: adding a field to a note type in use forces a one-way sync.
FIELDS = ("ID", "Kind", "Type", "Work", "Question", "Short", "Elaboration", "Context", "Sources", "Term", "Original",
          "Before", "After", "SidesFront", "Sides", "TableFront", "Table", "Hash")

GAP_HTML = '<span class="sr">כאן באה התשובה</span>'  # what a front shows where the answer goes
PLUS = ('<svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">'
        '<path class="v" d="M8 2v12"/><path d="M2 8h12"/></svg>')
PAGE = re.compile(r"((?:pp?\.|עמ['׳’]) ?\d+(?:[-–]\d+)?)")  # a page number never breaks over two lines
HEBREW = re.compile(r"[א-ת]")
ANKI_TAG = re.compile(r"\[(?=/?(?:sound:|anki:|latex\]|\$))", re.I)  # an invisible word joiner breaks it


def templates() -> Tuple[str, str]:
    return tuple((NOTETYPE / f"{side}.html").read_text(encoding="utf-8") for side in ("front", "back"))


def style() -> str:
    def embed(match: Any) -> str:
        data = base64.b64encode((NOTETYPE / match[1]).read_bytes()).decode("ascii")
        return f"url(data:font/woff2;base64,{data})"

    return re.sub(r'url\("([^"]+\.woff2)"\)', embed, (NOTETYPE / "style.css").read_text(encoding="utf-8"))


def _esc(text: str) -> str:
    """Source text as data: no HTML, no template field, and no bracket Anki reads as sound, speech or LaTeX."""
    return ANKI_TAG.sub("[\u2060", html.escape(text, quote=False).replace("{{", "&#123;&#123;"))


def _direction(lang: str) -> str:
    return f'dir="{"rtl" if lang == "he" else "ltr"}" lang="{lang}"'


# --- sources --------------------------------------------------------------------------------------

def _marked(text: str, keys: List[str]) -> List[List[int]]:
    """Where the key sentences stand in the paragraph; neighbours become one mark."""
    spans = []
    at = 0
    for key in keys:
        start = text.find(key, at)
        if start < 0:
            start = text.find(key)
        if start < 0 or not key.strip():
            raise deck.DeckError(f"key sentence is not in its paragraph: {key[:60]!r}")
        at = start + len(key)
        spans.append([start, at])
    merged: List[List[int]] = []
    for start, end in sorted(spans):
        if merged and not text[merged[-1][1]:start].strip():
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _paragraph(text: str, keys: List[str]) -> Tuple[str, bool]:
    """The paragraph with its key sentences marked and the rest wrapped, so the style sheet can fold it."""
    spans = _marked(text, keys)
    out: List[str] = []
    hidden = False
    at = 0
    for i, (start, end) in enumerate(spans + [[len(text), len(text)]]):
        rest = text[at:start].strip()
        if rest:
            hidden = True
            first, last = i == 0, i == len(spans)
            cut = "…&nbsp;" if first else "&nbsp;…" if last else "&nbsp;…&nbsp;"
            body = ("" if first else " ") + _esc(rest) + ("" if last else " ")
            out.append(f'<span class="cut">{cut}</span><span class="ctx">{body}</span>')
        elif out and start < len(text):
            out.append(" ")
        if start < end:
            out.append(f"<mark>{_esc(text[start:end])}</mark>")
        at = end
    return "".join(out), hidden


def _source(source: Dict[str, Any], number: int, whole: bool) -> str:
    missing = [name for name in ("text", "key", "cite", "lang") if not source.get(name)]
    if missing:
        raise deck.DeckError(f"source {source.get('para')!r} has no {', '.join(missing)}: code copies the quote first")
    paragraph, hidden = _paragraph(source["text"], source["key"])
    folded = hidden and not whole
    out = ['<div class="src">']
    if folded:
        out.append(f'<input type="checkbox" class="toggle" id="open{number}">')
    out.append(f'<p class="para" {_direction(source["lang"])}>{paragraph}</p>')
    if source.get("translation"):
        out.append(f'<p class="tr" {_direction("he")}><span class="lab">תרגום</span>{_esc(source["translation"])}</p>')
    cite = PAGE.sub(r'<span class="pp">\1</span>', _esc(source["cite"]))
    out.append(f'<p class="cite" {_direction("he" if HEBREW.search(source["cite"]) else "en")}>{cite}</p>')
    if folded:
        out.append(f'<label for="open{number}">{PLUS}<span class="more">לפתוח את הפסקה כולה</span>'
                   '<span class="less">להשאיר רק את המשפט</span></label>')
    return "".join(out) + "</div>"


# --- layouts --------------------------------------------------------------------------------------

def _node(text: str, css: str = "", role: str = "") -> str:
    head = f'<span class="role">{_esc(role)}</span>' if role else ""
    return f'<div class="n {css}">{head}<p>{_esc(text)}</p></div>'


def _link(text: str, css: str = "") -> str:
    return f'<div class="link {css}">{_esc(text)}</div>'


def _argument(card: Dict[str, Any], values: Dict[str, str]) -> None:
    """The steps before the answer node and after it, with the wire between them."""
    chain = card["chain"]
    gap = chain.index(deck.GAP)
    roles = card.get("roles")
    word = card.get("link", "")
    before: List[str] = []
    after: List[str] = []
    if card["type"] == "reason" and gap == len(chain) - 1:
        word = word or "משום ש"
        prefix = word.endswith("ש")  # a prefix is written onto the next word, with a maqaf
        said = re.match(re.escape(word) + (r"[־-]?\s*" if prefix else r"(?:\s+|־)"), values["Short"])
        if said:
            values["Short"] = values["Short"][said.end():]  # the wire already says it
        before = [_node(step) for step in chain[:gap]]
        before.append(_link(card.get("link", word) + ("־" if prefix else ""), "up"))
    elif roles:
        for i, step in enumerate(chain):
            if i != gap:
                (before if i < gap else after).append(_node(step, "claim" if i == 0 else "turn", roles[i]))
    else:
        for i, step in enumerate(chain):
            out = before if i <= gap else after  # the wire into the answer stands before it
            last = i == len(chain) - 1
            if last and step.startswith("לכן "):
                word, step = "לכן", step[4:]
            if last:
                out.append(_link(word))
            if i != gap:
                out.append(_node(step, "end" if last else "prem"))
    values["Before"], values["After"] = "".join(before), "".join(after)


def _sides(card: Dict[str, Any], values: Dict[str, str]) -> None:
    def block(shown: bool) -> str:
        return f'<div class="axis">{_esc(card["axis"])}</div>' + "".join(
            f'<div class="side"><b>{_esc(side["name"])}</b>'
            f'<span class="v">{_esc(side["values"][0]) if shown else GAP_HTML}</span></div>'
            for side in card["sides"])

    values["Sides"], values["SidesFront"] = block(True), block(False)


def _map(card: Dict[str, Any], values: Dict[str, str]) -> None:
    sides, rows = card["sides"], card["rows"]

    def table(shown: bool) -> str:
        head = "".join(f'<th scope="col">{_esc(side["name"])}</th>' for side in sides)
        body = "".join(
            f'<tr class="l"><td colspan="{len(sides)}">{_esc(row)}</td></tr><tr class="v">'
            + "".join(f'<td>{_esc(side["values"][i]) if shown else GAP_HTML}</td>' for side in sides) + "</tr>"
            for i, row in enumerate(rows))
        return f'<table><tr class="h">{head}</tr>{body}</table>'

    values["Table"], values["TableFront"] = table(True), table(False)
    # the elaboration's first sentence is not said twice when the table already says it
    first, stop, rest = card["elaboration"].partition(". ")
    if rest.strip() and all(side["values"][0] in first + stop for side in sides):
        values["Elaboration"] = _esc(rest)


def fields(card: Dict[str, Any], domain: Dict[str, Any]) -> Dict[str, str]:
    problems = deck.card_problems(card, domain)
    if problems:
        raise deck.DeckError(f"card {card.get('id')}: " + "; ".join(problems))
    layout = deck.layout_for(card, domain)
    lecture = card.get("layer") == "lecture"
    values = dict.fromkeys(FIELDS, "")
    values.update(
        ID=card["id"], Hash=deck.content_hash(card), Kind=deck.kind_for(card, domain),
        Type=_esc(domain["lecture"]["label"] if lecture else deck.types(domain)[card["type"]]["label"]),
        Work=_esc(card["work"]), Question=_esc(card["question"]), Short=card["short"],
        Elaboration=_esc(card["elaboration"]), Context=_esc(card["context"]),
        Sources="".join(_source(source, i + 1, layout == "map") for i, source in enumerate(card["sources"])))
    if layout == "entry":
        values.update(Term=_esc(card["term"]), Original=_esc(card.get("original", "")))
    elif layout == "argument":
        _argument(card, values)
    elif layout == "repair":
        values["Before"] = _node(card["wrong"], "wrong", "לא תקין")
    elif layout == "sides":
        _sides(card, values)
    elif layout == "map":
        _map(card, values)
    values["Short"] = _esc(values["Short"])
    return values
