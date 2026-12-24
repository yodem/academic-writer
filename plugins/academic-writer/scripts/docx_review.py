#!/usr/bin/env python3
"""Read an article as numbered paragraphs, write reviewers' suggestions and comments into a new Word copy,
and read back what the author did with them.

    docx_review.py dump  ARTICLE.docx                  one JSON line per paragraph
    docx_review.py apply ARTICLE.docx INPUT.json OUT.docx   (INPUT "-" reads standard input)
    docx_review.py read  ARTICLE.docx [--known KNOWN.json]  comments, replies and the state of our suggestions

The JSON shapes are in src/schemas/review-comment.schema.json: ``dump`` prints $defs.paragraph lines,
``apply`` takes $defs.applyInput and prints $defs.applyResult; ``read`` takes $defs.known (from
``aw comments list --known``) and prints $defs.readResult. Paragraph numbers start at 0.

``apply`` never writes over a file. Before the new copy gets its name it is read back: rejecting every
new suggestion must give the original document, and accepting them must give the asked text; otherwise
nothing is written.

Exit codes: 0 done (also when there was nothing to write), 1 the check above failed, 2 the input cannot
be used, 3 a file is open in Word, 4 the new file's name is taken.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
import unicodedata
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lib'))
import docx_comments as dc  # noqa: E402

W = dc.W
Json = Dict[str, Any]

LABELS = {
    'he': {'conflict': 'הצעות שונות לאותן מילים:', 'proposal': 'הצעה: "{}"', 'delete': 'הצעה: למחוק את המילים',
           'second': 'להשוות עם: "{}"'},
    'en': {'conflict': 'Different suggestions for the same words:', 'proposal': 'Suggestion: "{}"',
           'delete': 'Suggestion: delete these words', 'second': 'Compare with: "{}"'},
}


# ---------------------------------------------------------------- the paragraphs

class Article:
    """The paragraphs of an open file, by part ('body', 'footnote:2') and number."""

    def __init__(self, pkg: dc.Package):
        self.pkg = pkg
        self.body = pkg.root('body').find(W + 'body')
        self.parts: Dict[str, List[Any]] = {'body': list(self.body.iter(dc.P))}
        for kind in ('footnote', 'endnote'):
            root = pkg.root(kind)
            for nid, el in dc.notes(root, kind) if root is not None else []:
                self.parts['{}:{}'.format(kind, nid)] = list(el.iter(dc.P))
        self.styles: Dict[str, Tuple[str, Optional[str], Optional[str]]] = {}
        styles = pkg.root('styles')
        for s in styles.findall(W + 'style') if styles is not None else []:
            name, base, level = (s.find(W + x) for x in ('name', 'basedOn', 'pPr/' + W + 'outlineLvl'))
            self.styles[s.get(W + 'styleId', '')] = tuple(  # type: ignore[assignment]
                None if e is None else e.get(W + 'val') for e in (name, base, level))

    def heading(self, p: Any, style: str) -> Optional[int]:
        """Heading level: set on the paragraph, or by its style, or by the name of the style."""
        own = p.find(W + 'pPr/' + W + 'outlineLvl')
        level = None if own is None else own.get(W + 'val')
        seen = set()
        while level is None and style and style not in seen:
            seen.add(style)
            name, base, level = self.styles.get(style, (style, None, None))
            named = re.fullmatch(r'(?i)heading\s*([1-9])', name or '')
            if level is None and named:
                return int(named.group(1))
            style = base or ''
        return int(level) + 1 if level and re.fullmatch('[0-8]', level) else None

    def lines(self) -> List[Json]:
        out = []
        for part, paragraphs in self.parts.items():
            for n, p in enumerate(paragraphs):
                ps = p.find(W + 'pPr/' + W + 'pStyle')
                style = ps.get(W + 'val', '') if ps is not None else ''
                line: Json = {'p': n, 'part': part, 'style': style, 'heading': self.heading(p, style), 'text': dc.text_of(p)}
                marks = [name for name, _ in dc.note_marks(p)] if part == 'body' else []
                if marks:
                    line['notes'] = marks
                out.append(line)
        return out


def dump(path: str) -> str:
    lines = Article(dc.Package(path)).lines()
    return ''.join(json.dumps(line, ensure_ascii=False) + '\n' for line in lines)


# ---------------------------------------------------------------- the input

TEXT, ANY_TEXT, NUMBER, BOOL, PLACE = 'text', 'any text', 'number', 'bool', 'place'
SPOT = {'part': TEXT, 'p': NUMBER, 'quote': TEXT}
THREAD = {'id': TEXT, 'wordId': TEXT}
FIELDS: Dict[str, Tuple[Dict[str, str], Dict[str, str]]] = {  # required, optional
    'suggestions': (dict(SPOT, id=TEXT, author=TEXT, replacement=ANY_TEXT), {'occurrence': NUMBER}),
    'comments': (dict(SPOT, id=TEXT, author=TEXT, body=TEXT), {'occurrence': NUMBER, 'secondQuote': PLACE, 'resolved': BOOL}),
    'replies': (dict(THREAD, author=TEXT, body=TEXT), {'paraId': ANY_TEXT}),
    'resolved': (dict(THREAD, resolved=BOOL), {'paraId': ANY_TEXT}),
}


def _bad(value: Any, kind: str, name: str) -> bool:
    if kind in (TEXT, ANY_TEXT):
        if name == 'paraId':
            return value is not None and not (isinstance(value, str) and re.fullmatch('[0-9A-Fa-f]{8}', value))
        if not isinstance(value, str) or (kind == TEXT and not value):
            return True
        shape = {'id': r'c-[0-9a-f]{12}', 'part': r'body|(foot|end)note:-?[0-9]+'}.get(name)
        return bool(shape) and not re.fullmatch(shape or '', value)
    if kind == NUMBER:
        return isinstance(value, bool) or not isinstance(value, int) or value < (1 if name == 'occurrence' else 0)
    if kind == BOOL:
        return not isinstance(value, bool)
    return not isinstance(value, dict) or bool(_problems(value, SPOT, {'occurrence': NUMBER}))


def _problems(item: Json, required: Dict[str, str], optional: Dict[str, str]) -> List[str]:
    known = dict(required, **optional)
    return ([k for k in required if k not in item] +
            [k for k, v in item.items() if k not in known or _bad(v, known[k], k)])


def check_input(data: Any) -> Json:
    """Refuse input that does not follow $defs.applyInput; the plugin runs without jsonschema."""
    def wrong(where: str) -> dc.Refused:
        return dc.Refused('The list of changes is not in the expected form ({}).'.format(where))
    if not isinstance(data, dict) or data.get('v') != 1 or set(data) != set(FIELDS) | {'v'}:
        raise wrong('top level')
    for name, (required, optional) in FIELDS.items():
        if not isinstance(data[name], list):
            raise wrong(name)
        for n, item in enumerate(data[name]):
            problems = _problems(item, required, optional) if isinstance(item, dict) else ['item']
            if problems:
                raise wrong('{} {}: {}'.format(name, n + 1, ', '.join(sorted(set(map(str, problems))))))
    ids = [c['id'] for c in data['comments']]
    if len(ids) != len(set(ids)):
        raise wrong('comments: the same id twice')
    return data


# ---------------------------------------------------------------- apply

Spot = Tuple[str, int, int, int]  # part, paragraph, start, end


class Apply:
    def __init__(self, path: str, data: Json, date: str):
        self.path, self.data, self.date = path, data, date
        self.pkg = dc.Package(path)
        self.article = Article(self.pkg)
        self.ids = dc.Ids(self.pkg.roots)
        self.skipped: List[Json] = []
        self.written: Dict[str, Json] = {}
        self.revisions: List[str] = []
        self.new_comments: List[str] = []
        self.texts = [dc.text_of(p) for p in self.article.parts['body']]
        self.want = list(self.texts)
        self.comments = dc.Comments(self.pkg, json.dumps(data, sort_keys=True))
        self.edits: Dict[int, List[dc.Edit]] = {}
        self.threads: List[Json] = []  # new comments; `own` is false for the one that shows several suggestions

    # -- places

    def skip(self, item: Json, what: str, reason: str, detail: str = '') -> None:
        entry = {'id': item['id'], 'what': what, 'reason': reason}
        if detail:
            entry['detail'] = detail
        if entry not in self.skipped:
            self.skipped.append(entry)

    def find(self, item: Json, what: str) -> Optional[Spot]:
        paragraphs = self.article.parts.get(item['part'], [])
        if item['p'] >= len(paragraphs):
            self.skip(item, what, 'no-paragraph')
            return None
        text = self.texts[item['p']] if item['part'] == 'body' else dc.text_of(paragraphs[item['p']])
        quote, hits = item['quote'], []
        at = text.find(quote)
        while at >= 0:
            hits.append(at)
            at = text.find(quote, at + 1)
        n = item.get('occurrence')
        if not hits or (n or 1) > len(hits):
            self.skip(item, what, 'quote-not-found')
            return None
        if n is None and len(hits) > 1:
            self.skip(item, what, 'ambiguous-quote', 'The quote appears {} times in the paragraph.'.format(len(hits)))
            return None
        start = hits[(n or 1) - 1]
        return item['part'], item['p'], start, start + len(quote)

    def item(self, cid: str, author: str = '') -> Json:
        entry = self.written.setdefault(cid, {'id': cid, 'wordId': None, 'paraId': None, 'revisionIds': [],
                                              'replies': [], 'resolved': False, 'author': author, 'date': self.date})
        entry['author'] = entry['author'] or author
        return entry

    # -- planning: nothing is changed here

    @staticmethod
    def label(name: str, *texts: str) -> str:
        return LABELS['he' if any(dc.HEBREW.search(t) for t in texts) else 'en'][name]

    def proposal(self, item: Json) -> str:
        new = item['replacement']
        return self.label('proposal' if new else 'delete', item['quote'], new).format(new)

    def second(self, comment: Json) -> List[str]:
        other = comment.get('secondQuote')
        return [self.label('second', other['quote'], comment['body']).format(other['quote'])] if other else []

    def plan(self) -> None:
        comments = {c['id']: c for c in self.data['comments']}
        spots = {c['id']: self.find(c, 'comment') for c in self.data['comments']}
        unmade: Dict[str, List[str]] = {}  # proposed text of suggestions not made, shown in the comment
        absorbed = set()
        computed = dc.field_runs(self.pkg.root('body'))

        groups: Dict[Spot, List[Json]] = {}
        for s in self.data['suggestions']:
            spot = self.find(s, 'suggestion')
            if spot is None:
                unmade.setdefault(s['id'], []).append(self.proposal(s))
            elif s['replacement'] == s['quote']:
                self.skip(s, 'suggestion', 'no-change')
            elif spot[0] != 'body':
                self.skip(s, 'suggestion', 'note-edit')
                unmade.setdefault(s['id'], []).append(self.proposal(s))
            else:
                groups.setdefault(spot, []).append(s)

        taken: Dict[int, List[Tuple[int, int]]] = {}
        for spot, items in groups.items():
            _, n, start, end = spot
            if len({s['replacement'] for s in items}) > 1:
                texts = [self.label('conflict', items[0]['quote'])]
                told = set()
                for new in dict.fromkeys(s['replacement'] for s in items):
                    same = [s for s in items if s['replacement'] == new]
                    texts.append('{} - {}'.format(', '.join(dict.fromkeys(s['author'] for s in same)), self.proposal(same[0])))
                    for cid in dict.fromkeys(s['id'] for s in same):
                        if spots.get(cid) == spot and cid not in told:  # its reason moves into this one comment
                            told.add(cid)
                            absorbed.add(cid)
                            texts += [comments[cid]['body']] + self.second(comments[cid])
                for s in items:
                    self.skip(s, 'suggestion', 'conflicting-replacements')
                self.threads.append({'ids': list(dict.fromkeys(s['id'] for s in items)), 'spot': spot, 'texts': texts,
                                     'author': ', '.join(dict.fromkeys(s['author'] for s in items)), 'resolved': False, 'own': False})
                continue
            p = self.article.parts['body'][n]
            first, last, new = dc.trim(items[0]['quote'], items[0]['replacement'],
                                       [m - start for m in dc.fixed_places(p)])
            edit = dc.Edit(start, end, start + first, start + last, new, items[0]['author'])
            reason, detail = '', ''
            if any(start < b and end > a for a, b in taken.get(n, [])):
                reason = 'overlap'
            elif dc.NOT_XML.search(edit.new + edit.author):
                reason, detail = 'unsupported-content', 'The new text holds a character Word cannot store.'
            elif dc.above(p, (W + 'txbxContent',), W + 'body') is not None:
                reason, detail = 'unsupported-content', 'The words are inside a text box.'
            elif any(r in computed and a < max(edit.last, edit.first + 1) and b > min(edit.first, edit.last - 1)
                     for a, b, r in dc.spans(p) if b > a):
                reason, detail = 'unsupported-content', 'Word writes these words itself (a cross-reference or a citation field).'
            if reason:
                for s in items:
                    self.skip(s, 'suggestion', reason, detail)
                    unmade.setdefault(s['id'], []).append(self.proposal(s))
                continue
            taken.setdefault(n, []).append((start, end))
            self.edits.setdefault(n, []).append(edit)
            for s in items:
                entry = self.item(s['id'], edit.author)
                entry.setdefault('edits', []).append(edit)

        for c in self.data['comments']:
            spot = spots[c['id']]
            if spot is None or c['id'] in absorbed:
                continue
            texts = [c['body']] + list(dict.fromkeys(unmade.get(c['id'], []))) + self.second(c)
            if spot[0] != 'body' or dc.above(self.article.parts['body'][spot[1]], (W + 'txbxContent',), W + 'body') is not None:
                texts.insert(0, '"{}"'.format(c['quote']))
            self.threads.append({'ids': [c['id']], 'spot': spot, 'texts': texts, 'author': c['author'],
                                 'resolved': c.get('resolved', False), 'own': True})

    # -- writing into the open file

    def note_place(self, part: str) -> Optional[Any]:
        for p in self.article.parts['body']:
            for name, ref in dc.note_marks(p):
                if name == part:
                    return ref
        return None

    def host(self, p: Any) -> Optional[Any]:
        """The run of the page text that carries the text box around this paragraph."""
        run = None
        el = p.getparent()
        while el is not None:
            if el.tag == dc.R:
                run = el
            el = el.getparent()
        return run

    def write_threads(self, places: Dict[int, Tuple[Any, Any]]) -> None:
        for k, thread in enumerate(self.threads):
            if k not in places:
                continue
            cid = self.ids.new()
            dc.anchor(places[k][0], places[k][1], cid)
            para = self.comments.add(cid, thread['author'], self.date, thread['texts'], thread['resolved'])
            self.new_comments.append(cid)
            for sid in thread['ids']:
                entry = self.item(sid, thread['author'])
                if entry['wordId'] is None or thread['own']:
                    entry.update(wordId=cid, paraId=para, resolved=thread['resolved'])

    def write_body(self) -> None:
        # comments that sit on one run: a note mark, or a text box
        places: Dict[int, Tuple[Any, Any]] = {}
        by_paragraph: Dict[int, List[int]] = {}
        for k, thread in enumerate(self.threads):
            part, n, _, _ = thread['spot']
            run = None
            if part != 'body':
                ref = self.note_place(part)
                if ref is None:
                    for sid in thread['ids']:
                        self.skip({'id': sid}, 'comment', 'no-note-mark')
                    continue
                dc.isolate(ref.getparent())
                run = ref.getparent()
            elif dc.above(self.article.parts['body'][n], (W + 'txbxContent',), W + 'body') is not None:
                run = self.host(self.article.parts['body'][n])
            if run is not None:
                places[k] = (run, run)
            else:
                by_paragraph.setdefault(n, []).append(k)

        for n in sorted(set(by_paragraph) | set(self.edits)):
            p = self.article.parts['body'][n]
            edits = self.edits.get(n, [])
            here = [(k, self.threads[k]['spot']) for k in by_paragraph.get(n, [])]
            cuts = [x for _, (_, _, a, b) in here for x in (a, b)] + [x for e in edits for x in (e.start, e.end, e.first, e.last)]
            dc.cut(p, cuts, [(e.first, e.last) for e in edits], self.ids)
            runs = [(a, b, r) for a, b, r in dc.spans(p) if b > a]
            head, tail = dc.apply_edits(p, edits, self.ids, self.date)
            for k, (_, _, start, end) in here:
                inside = [r for a, b, r in runs if a >= start and b <= end]
                places[k] = (head.get(inside[0], inside[0]), tail.get(inside[-1], inside[-1]))
            for e in sorted(edits, key=lambda e: (e.first, e.last), reverse=True):
                self.want[n] = self.want[n][:e.first] + e.new + self.want[n][e.last:]
                self.revisions += e.ids
        self.write_threads(places)

    def write_marks(self) -> None:
        for reply in self.data['replies']:
            thread = self.comments.thread(reply['wordId'], reply.get('paraId'))
            if thread is None:
                self.skip(reply, 'reply', 'no-parent-comment')
                continue
            cid = self.ids.new()
            if not dc.anchor_reply(self.article.body, thread.get(W + 'id'), cid):
                self.skip(reply, 'reply', 'no-parent-comment', 'The comment is not attached to a place in the text.')
                continue
            para = self.comments.add(cid, reply['author'], self.date, [reply['body']], parent=thread)
            self.new_comments.append(cid)
            entry = self.item(reply['id'], reply['author'])
            entry['replies'].append({'wordId': cid, 'paraId': para})
            self.thread_of(entry, thread)
        for mark in self.data['resolved']:
            thread = self.comments.thread(mark['wordId'], mark.get('paraId'))
            if thread is None:
                self.skip(mark, 'resolved', 'no-parent-comment')
                continue
            self.comments.set_done(thread, mark['resolved'])
            self.thread_of(self.item(mark['id']), thread)
        for entry in self.written.values():
            if 'thread' in entry:
                entry['resolved'] = self.comments.is_done(entry.pop('thread'))

    def thread_of(self, entry: Json, thread: Any) -> None:
        if entry['wordId'] is None or 'thread' in entry:
            entry.update(wordId=thread.get(W + 'id'), paraId=self.comments.para_id(thread), thread=thread)

    # -- the whole run

    def check(self, tmp: str) -> None:
        """Read the finished copy back and compare it with the original."""
        made = dc.Package(tmp)
        texts = [dc.text_of(p) for p in made.root('body').find(W + 'body').iter(dc.P)]
        if texts != self.want:
            raise dc.Refused('Nothing was written: accepting the suggestions would not give the text that was asked for.', 1)
        dc.undo(made.root('body'), set(self.revisions), set(self.new_comments))
        original = dc.parse(self.pkg.data[self.pkg.main], self.pkg.main)
        if dc.canonical(made.root('body')) != dc.canonical(original):
            raise dc.Refused('Nothing was written: rejecting the suggestions would not give back the original document.', 1)

    def run(self, out: str) -> Json:
        self.plan()
        self.write_body()
        self.write_marks()
        result: Json = {'v': 1, 'wrote': False, 'out': None, 'sha256': None, 'written': [], 'skipped': self.skipped}
        if not self.written:
            return result
        for entry in self.written.values():
            entry['revisionIds'] = [i for e in entry.pop('edits', []) for i in e.ids]
        if self.revisions or self.new_comments:
            self.pkg.changed.add(self.pkg.main)
        self.comments.save()
        digest = dc.write_new(out, self.pkg.write, self.check)
        result.update(wrote=True, out=out, sha256=digest, written=list(self.written.values()))
        return result


def stamp() -> str:
    """The date of every new mark: AW_FIXED_NOW when set, so two runs can be compared."""
    return os.environ.get('AW_FIXED_NOW') or datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def apply(path: str, data: Any, out: str) -> Json:
    data = check_input(data)
    dc.refuse_existing(out)
    dc.refuse_open(path)
    dc.refuse_open(out)
    return Apply(path, data, stamp()).run(out)


# ---------------------------------------------------------------- read: the comments

def check_known(data: Any) -> List[Json]:
    """The parts of $defs.known that ``read`` uses."""
    wrong = dc.Refused('The list of earlier comments is not in the expected form.')
    if not isinstance(data, list):
        raise wrong
    for item in data:
        if not (isinstance(item, dict) and all(isinstance(item.get(k), str) for k in ('id', 'author', 'body'))
                and all(isinstance(item.get(k), list) for k in ('replies', 'edits', 'revisionIds'))
                and all(isinstance(r, dict) for r in item['replies'])
                and all(isinstance(e, dict) and isinstance(e.get('p'), int) and
                        all(isinstance(e.get(k), str) for k in ('part', 'quote', 'prefix', 'suffix', 'replacement'))
                        for e in item['edits'])):
            raise wrong
    return data


def plain_lines(text: str) -> str:
    """Comment text for comparing: its lines without direction marks, odd spaces and empty lines."""
    lines = (' '.join(re.sub('[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]', '', line).split())
             for line in unicodedata.normalize('NFC', dc.NOT_XML.sub('', text)).splitlines())
    return ''.join('\n' + line for line in lines if line) + '\n'


def same_para(a: Optional[str], b: Optional[str]) -> bool:
    return bool(a) and bool(b) and str(a).upper() == str(b).upper()


def file_comments(article: Article) -> Tuple[List[Json], List[Json]]:
    """(threads in document order, every reply) of the file, before any matching."""
    pkg = article.pkg
    root = pkg.root('comments')
    elements = [c for c in root.findall(W + 'comment') if c.get(W + 'id')] if root is not None else []
    extended = pkg.root('extended')
    ex_rows = {(e.get(dc.W15 + 'paraId') or '').upper(): e
               for e in (extended.iter(dc.W15 + 'commentEx') if extended is not None else [])}
    by_para: Dict[str, Any] = {}
    info: Dict[Any, Json] = {}
    for c in elements:
        paragraphs = list(c.iter(dc.P))
        para_id = paragraphs[-1].get(dc.W14 + 'paraId') if paragraphs else None
        if para_id and not re.fullmatch('[0-9A-Fa-f]{8}', para_id):
            para_id = None
        info[c] = {'wordId': c.get(W + 'id'), 'paraId': para_id, 'author': c.get(W + 'author', ''),
                   'date': c.get(W + 'date'), 'body': '\n'.join(dc.text_of(p) for p in paragraphs)}
        if para_id:
            by_para[para_id.upper()] = c

    def row(c: Any) -> Any:
        return ex_rows.get((info[c]['paraId'] or '').upper())

    def parent(c: Any) -> Any:
        found = row(c)
        return None if found is None else by_para.get((found.get(dc.W15 + 'paraIdParent') or '').upper())

    places = comment_places(article)
    threads: Dict[Any, Json] = {}
    replies: List[Tuple[Any, Json]] = []
    for c in elements:
        top, seen = c, {c}
        while parent(top) is not None and parent(top) not in seen:
            top = parent(top)
            seen.add(top)
        if top is not c:
            replies.append((top, dict(info[c], parent=info[parent(c)]['wordId'], own=False)))
            continue
        found = row(c)
        where, order = places.get(info[c]['wordId'], ({'part': 'body', 'p': None, 'quote': ''}, (1 << 30, 0, 0)))
        threads[c] = dict(info[c], id=None, parent=None, order=order, replies=[],
                          resolved=found is not None and found.get(dc.W15 + 'done') in ('1', 'true', 'on'), **where)
    for top, reply in replies:
        if top in threads:
            threads[top]['replies'].append(reply)
    return sorted(threads.values(), key=lambda t: t['order']), [r for _, r in replies]


def comment_places(article: Article) -> Dict[str, Tuple[Json, Tuple[int, int, int]]]:
    """Comment w:id -> (part, p, quote, occurrence) and its place in the document, for sorting."""
    containers = [('body', article.body)]
    for kind in ('footnote', 'endnote'):
        root = article.pkg.root(kind)
        containers += [('{}:{}'.format(kind, nid), el) for nid, el in (dc.notes(root, kind) if root is not None else [])]
    out: Dict[str, Tuple[Json, Tuple[int, int, int]]] = {}
    for k, (part, container) in enumerate(containers):
        paragraphs = article.parts[part]
        for cid, mark in dc.comment_marks(container).items():
            first = mark.get('start') or mark.get('ref') or mark.get('end')
            if cid in out or first is None:
                continue
            (n, start), (last, end) = first, mark.get('end', first)
            text = dc.text_of(paragraphs[n])
            quote = text[start:end] if last == n else text[start:]
            for m in range(n + 1, last + 1):  # the range starts at the very end of a paragraph
                if quote:
                    break
                later = dc.text_of(paragraphs[m])
                if later[:end if m == last else len(later)]:
                    n, start, text, quote = m, 0, later, later[:end if m == last else len(later)]
            where: Json = {'part': part, 'p': n, 'quote': quote}
            if quote:
                hits = [m.start() for m in re.finditer('(?={})'.format(re.escape(quote)), text)]
                if len(hits) > 1:
                    where['occurrence'] = hits.index(start) + 1
            out[cid] = (where, (k, n, start))
    return out


def match_threads(threads: List[Json], known: List[Json]) -> List[str]:
    """Give each thread its store id, and mark our replies. Returns the ids whose thread is not in the file.

    By paraId first; else by w:id with the same author and text (Word renumbers); else by author, date and
    text. Never by the author name alone. Comments the store wrote as one thread stay one."""
    groups: Dict[Any, List[Json]] = {}
    for n, item in enumerate(known):
        key = (item['wordId'], item['paraId'].upper()) if item.get('wordId') and item.get('paraId') else n
        groups.setdefault(key, []).append(item)

    def text_fit(thread: Json, item: Json) -> int:
        """2 the same text, 1 the text holds it as whole lines (other lines were added to it), 0 neither."""
        have, want = plain_lines(thread['body']), plain_lines(item['body'])
        return 2 if have == want else int(want != '\n' and want in have)

    passes: List[Callable[[Json, Json], bool]] = [
        lambda t, k: same_para(t['paraId'], k.get('paraId')) and text_fit(t, k) > 0,
        lambda t, k: same_para(t['paraId'], k.get('paraId')),
        lambda t, k: t['wordId'] == k.get('wordId') and t['author'] == k['author'] and text_fit(t, k) > 0,
        lambda t, k: t['author'] == k['author'] and t['date'] == k.get('date') and text_fit(t, k) > 0,
    ]
    taken: Dict[Any, int] = {}  # group -> thread
    used: Set[int] = set()
    for fits in passes:
        pairs = []
        for i, thread in enumerate(threads):
            for g, (key, items) in enumerate(groups.items()):
                for item in items:
                    if i not in used and key not in taken and fits(thread, item):
                        moved = min((abs(thread['p'] - e['p']) for e in item['edits']), default=0) if thread['p'] is not None else 0
                        number = str(item.get('wordId'))
                        pairs.append((-text_fit(thread, item), moved, int(number) if number.isdigit() else 0, g, i, key, item['id']))
        for *_, i, key, cid in sorted(pairs, key=lambda x: x[:5]):
            if i not in used and key not in taken:
                taken[key] = i
                used.add(i)
                threads[i]['id'] = cid
    for key, i in taken.items():
        ours = [r for item in groups[key] for r in item['replies']]
        for reply in threads[i]['replies']:
            reply['own'] = any(same_para(reply['paraId'], r.get('paraId')) or
                               (not r.get('paraId') and reply['wordId'] == r.get('wordId')) for r in ours)
    return [item['id'] for key, items in groups.items() if key not in taken for item in items if item.get('wordId')]


# ---------------------------------------------------------------- read: what became of the suggestions

def shared_end(a: str, b: str) -> int:
    n = 0
    while n < min(len(a), len(b)) and a[-1 - n] == b[-1 - n]:
        n += 1
    return n


def shared_start(a: str, b: str) -> int:
    return len(os.path.commonprefix([a, b]))


class Sheet:
    """One paragraph as it is now: our pending changes marked, everything else plain."""

    def __init__(self, n: int, p: Any, ours: Set[dc.Owner]):
        self.n = n
        self.tokens = dc.tokens(p, ours)
        self.views: List[str] = []  # accepted, rejected
        self.seen: List[List[int]] = []  # per view: how many of its letters come before each token
        self.at: List[int] = []  # accepted view: the token of each letter
        for gone in ('-', '+'):
            letters, before = [], []
            for k, (letter, kind, _) in enumerate(self.tokens):
                before.append(len(letters))
                if kind != gone:
                    letters.append(letter)
                    if gone == '-':
                        self.at.append(k)
            before.append(len(letters))
            self.views.append(''.join(letters))
            self.seen.append(before)
        self.changes = self.blocks()
        self.undone: List[Tuple[int, int, str]] = []  # accepted places found so far: (first, after, the old words)

    def restore(self) -> None:
        """A third view, as the paragraph was before our changes: with the accepted places given their old words back."""
        letters, before, skip = [], [], 0
        old = {a: (b, words) for a, b, words in self.undone}
        for k in range(len(self.tokens) + 1):
            before.append(len(letters))
            if k in old:
                letters.extend(old[k][1])
                skip = max(skip, old[k][0])
            if k >= skip and k < len(self.tokens) and self.tokens[k][1] != '+':
                letters.append(self.tokens[k][0])
        self.views[2:], self.seen[2:] = [''.join(letters)], [before]

    def blocks(self) -> List[Tuple[int, int, dc.Owner, str, str]]:
        """(first token, after the last, owner, deleted text, inserted text) of each run of our changes."""
        out, k = [], 0
        while k < len(self.tokens):
            owner = self.tokens[k][2]
            j = k + 1
            if owner is not None:
                while j < len(self.tokens) and self.tokens[j][2] == owner:
                    j += 1
                part = self.tokens[k:j]
                out.append((k, j, owner, ''.join(t[0] for t in part if t[1] == '-'), ''.join(t[0] for t in part if t[1] == '+')))
            k = j
        return out

    def context(self, first: int, after: int, prefix: str, suffix: str) -> Tuple[int, int, int]:
        """How well tokens ``first``..``after`` sit between prefix and suffix: (quality, left, right).

        2: both sides are whole. 1: one side is whole and long enough, or both begin to agree. 0: not the place."""
        left = right = 0
        start = end = False
        for view, seen in zip(self.views, self.seen):
            head, tail = view[:seen[first]], view[seen[after]:]
            left, right = max(left, shared_end(head, prefix)), max(right, shared_start(tail, suffix))
            start, end = start or not head, end or not tail
        whole_left = left == len(prefix) and (left > 0 or start)
        whole_right = right == len(suffix) and (right > 0 or end)
        if whole_left and whole_right:
            return 2, left, right
        if (whole_left and left >= 8) or (whole_right and right >= 8):
            return 1, left, right
        near = 0 < min(4, len(prefix)) <= left and 0 < min(4, len(suffix)) <= right
        return int(near), left, right


def nameless(name: str) -> bool:
    """What Word leaves of an author when it removes personal information on saving."""
    return name.strip().casefold() in ('', 'author')


NAMES_REMOVED = ('Word removed the names from the changes in this file, so for {} suggestion(s) it cannot be told whether '
                 'you accepted or rejected them. They are left as they stand in the file. To keep the names: in Word, '
                 'turn off "Remove personal information from file properties on save".')


def decide(article: Article, edits: List[Tuple[Json, dc.Owner]]) -> List[str]:
    """The state of each edit: pending, accepted, rejected, changed, or nameless (still marked in the file, but
    without its author's name, so nothing is known about a decision).

    Every place that could be the edit is scored by the words around it; the best places are given out first,
    and no place is given twice. An edit left without a place is looked for again once its accepted
    neighbours, which changed the words around it, are known."""
    ours = {owner for _, owner in edits}
    ours |= {owner for part in {e['part'] for e, _ in edits} for p in article.parts.get(part, [])
             for el in p.iter(W + 'ins', W + 'del') for owner in [(el.get(W + 'author', ''), el.get(W + 'date', ''))]
             if nameless(owner[0])}
    sheets = {part: [Sheet(n, p, ours) for n, p in enumerate(article.parts.get(part, []))]
              for part in {e['part'] for e, _ in edits}}
    states = ['changed'] * len(edits)
    done: Set[int] = set()
    claimed: Dict[Tuple[str, int], List[Tuple[int, int]]] = {}
    while True:
        before = len(done)
        found = places_of(sheets, edits, done)
        for _, i, state, part, n, a, b in sorted(found, key=lambda x: x[0], reverse=True):
            spans = claimed.setdefault((part, n), [])
            if i in done or any((a, b) == (c, d) or (a < d and c < b) for c, d in spans):
                continue
            done.add(i)
            spans.append((a, b))
            states[i] = state
            if state == 'accepted':
                edit = edits[i][0]
                first, last, _ = dc.trim(edit['quote'], edit['replacement'], [])
                sheets[part][n].undone.append((a, b, edit['quote'][first:last]))
        if len(done) == before or len(done) == len(edits):
            return states
        for part_sheets in sheets.values():
            for sheet in part_sheets:
                if sheet.undone:
                    sheet.restore()


Candidate = Tuple[Tuple[int, ...], int, str, str, int, int, int]  # rank, edit, state, part, paragraph, first, after


def places_of(sheets: Dict[str, List[Sheet]], edits: List[Tuple[Json, dc.Owner]], done: Set[int]) -> List[Candidate]:
    """Every place each edit not yet placed could be."""
    found: List[Candidate] = []
    for i, (edit, owner) in enumerate(edits):
        if i in done:
            continue
        first, last, new = dc.trim(edit['quote'], edit['replacement'], [])
        old = edit['quote'][first:last]
        prefix, suffix = edit['prefix'] + edit['quote'][:first], edit['quote'][last:] + edit['suffix']
        part = edit['part']

        def add(state: str, sheet: Sheet, a: int, b: int, quality: int, pending: int, exact: int, around: int, size: int) -> None:
            rank = (quality, pending, exact, around, size, -abs(sheet.n - edit['p']))
            found.append((rank, i, state, part, sheet.n, a, b))

        for sheet in sheets[part]:
            for a, b, whose, deleted, inserted in sheet.changes:
                if whose != owner and not nameless(whose[0]):
                    continue
                exact, p0, s0 = 0, prefix, suffix
                # a note mark inside the words can make the change narrower than the words that differ
                for k in range(shared_start(old, new) + 1):
                    m = 0
                    while m <= min(len(old), len(new)) - k and (m == 0 or old[-m] == new[-m]):
                        if (old[k:len(old) - m], new[k:len(new) - m]) == (deleted, inserted):
                            exact, p0, s0 = 1, prefix + old[:k], old[len(old) - m:] + suffix
                            break
                        m += 1
                    if exact:
                        break
                quality, left, right = sheet.context(a, b, p0, s0)
                if whose == owner and (exact or quality):
                    add('pending', sheet, a, b, max(quality, 1), 1, exact, left + right, len(deleted + inserted))
                elif whose != owner and quality and (exact or (old in deleted and new in inserted)):
                    add('nameless', sheet, a, b, quality, 1, exact, left + right, len(deleted + inserted))
            for state, needle in (('accepted', new), ('rejected', old)):
                text = sheet.views[0]
                if needle not in text:
                    continue
                if needle:
                    starts = [m.start() for m in re.finditer('(?={})'.format(re.escape(needle)), text)]
                else:  # nothing was added or removed here: look where the words before or after it are
                    head, tail = prefix[-4:], suffix[:4]
                    near = {m.start() + len(head) for m in re.finditer('(?={})'.format(re.escape(head)), text)} if head else set()
                    near |= {m.start() for m in re.finditer('(?={})'.format(re.escape(tail)), text)} if tail else set()
                    starts = sorted(near) if head or tail else [0]
                for at in starts:
                    a = sheet.at[at] if at < len(sheet.at) else len(sheet.tokens)
                    b = sheet.at[at + len(needle) - 1] + 1 if needle else a
                    if any(t[1] != '=' for t in sheet.tokens[a:b]):
                        continue
                    quality, left, right = sheet.context(a, b, prefix, suffix)
                    # an empty needle fits anywhere, so both sides must agree
                    if quality and (needle or quality == 2 or (left >= min(4, len(prefix)) and right >= min(4, len(suffix))
                                                             and left and right)):
                        add(state, sheet, a, b, quality, 0, 1, left + right, len(needle))

    return found


def overall(states: List[str]) -> str:
    if 'nameless' in states:
        return 'changed'
    if 'pending' in states:
        return 'pending'
    if 'accepted' in states and 'rejected' in states:
        return 'mixed'
    return 'changed' if 'changed' in states else states[0]


def suggestion_states(article: Article, known: List[Json]) -> Tuple[List[Json], List[str]]:
    """The state of every suggestion, and what to tell the author about it."""
    edits: Dict[str, Tuple[Json, dc.Owner]] = {}  # the same change under two ids is in the file once
    keys: List[Tuple[str, List[str]]] = []
    for item in known:
        owner = (item.get('revisionAuthor') or item['author'], item.get('revisionDate') or '')
        mine = []
        for edit in item['edits']:
            key = json.dumps([owner, edit], sort_keys=True)
            edits.setdefault(key, (edit, owner))
            mine.append(key)
        if mine:
            keys.append((item['id'], mine))
    state = dict(zip(edits, decide(article, list(edits.values()))))
    unnamed = sum('nameless' in [state[k] for k in mine] for _, mine in keys)
    return ([{'id': cid, 'state': overall([state[k] for k in mine]),
              'edits': ['changed' if state[k] == 'nameless' else state[k] for k in mine]} for cid, mine in keys],
            [NAMES_REMOVED.format(unnamed)] if unnamed else [])


def read(path: str, known: Any = None) -> Json:
    known = check_known([] if known is None else known)
    article = Article(dc.Package(path))
    threads, _ = file_comments(article)
    missing = match_threads(threads, known)
    keys = ('id', 'wordId', 'paraId', 'parent', 'author', 'date', 'body', 'part', 'p', 'quote', 'occurrence', 'resolved')
    reply_keys = ('wordId', 'paraId', 'parent', 'author', 'date', 'body', 'own')
    out = [dict({k: t[k] for k in keys if k in t}, replies=[{k: r[k] for k in reply_keys} for r in t['replies']])
           for t in threads]
    suggestions, warnings = suggestion_states(article, known)
    result: Json = {'v': 1, 'sha256': dc.sha256_of(path), 'threads': out, 'suggestions': suggestions, 'missing': missing}
    if warnings:
        result['warnings'] = warnings
    return result


def load(path: str) -> Any:
    try:
        if path == '-':
            return json.loads(sys.stdin.buffer.read().decode('utf-8-sig'))
        with open(path, encoding='utf-8-sig') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        raise dc.Refused('The list of changes cannot be read: {}'.format(path))


def say(text: str) -> None:
    sys.stdout.buffer.write(text.encode('utf-8'))
    sys.stdout.buffer.flush()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or '').split('\n')[0])
    sub = parser.add_subparsers(dest='command', required=True)
    one = sub.add_parser('dump', help='print one JSON line per paragraph')
    one.add_argument('file')
    two = sub.add_parser('apply', help='write suggestions, comments, replies and resolved marks into a new copy')
    two.add_argument('file')
    two.add_argument('input', help='JSON file, or - for standard input')
    two.add_argument('out', help='the new Word file; it must not exist')
    three = sub.add_parser('read', help='print the comments, replies and what became of the suggestions')
    three.add_argument('file')
    three.add_argument('--known', help='JSON file from `aw comments list --known`, or - for standard input')
    args = parser.parse_args(argv)
    try:
        if args.command == 'dump':
            say(dump(args.file))
        elif args.command == 'read':
            say(json.dumps(read(args.file, load(args.known) if args.known else None), ensure_ascii=False) + '\n')
        else:
            say(json.dumps(apply(args.file, load(args.input), args.out), ensure_ascii=False) + '\n')
        return 0
    except dc.Refused as problem:
        if args.command == 'apply':
            say(json.dumps({'v': 1, 'wrote': False, 'out': None, 'sha256': None, 'written': [], 'skipped': [],
                            'error': str(problem)}, ensure_ascii=False) + '\n')
        print(problem, file=sys.stderr)
        return problem.code


if __name__ == '__main__':
    sys.exit(main())
