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
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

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
STORIES = ('body', 'footnote', 'endnote')  # the parts that can hold a comment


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
        quote = item['quote']
        found = hits(text, quote)
        n = item.get('occurrence')
        if not found or (n or 1) > len(found):
            self.skip(item, what, 'quote-not-found')
            return None
        if n is None and len(found) > 1:
            self.skip(item, what, 'ambiguous-quote', 'The quote appears {} times in the paragraph.'.format(len(found)))
            return None
        start = found[(n or 1) - 1]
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
            if any(start < b and end > a for a, b in taken.get(n, [])) or (edit.first == edit.last and any(
                    other.first == other.last == edit.first for other in self.edits.get(n, []))):
                reason = 'overlap'  # also two additions at one point: nothing says which comes first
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
            self.pkg.changed.add(self.pkg.main)
            para = self.comments.add(cid, thread['author'], self.date, thread['texts'], thread['resolved'])
            self.new_comments.append(cid)
            for sid in thread['ids']:
                entry = self.item(sid, thread['author'])
                if entry['wordId'] is None or thread['own']:
                    entry.update(wordId=cid, paraId=para, resolved=thread['resolved'], body=dc.comment_text(thread['texts']))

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

    def anchor_reply(self, parent: str, cid: str) -> bool:
        """Put a reply beside the comment it answers, in the page text or in a note."""
        for kind in STORIES:
            root = self.pkg.root(kind)
            if root is not None and dc.anchor_reply(root, parent, cid):
                self.pkg.changed.add(self.pkg.name(kind))
                return True
        return False

    def write_marks(self) -> None:
        for reply in self.data['replies']:
            thread = self.comments.thread(reply['wordId'], reply.get('paraId'))
            if thread is None:
                self.skip(reply, 'reply', 'no-parent-comment')
                continue
            cid = self.ids.new()
            if not self.anchor_reply(thread.get(W + 'id'), cid):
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
        for kind in STORIES:
            if self.pkg.root(kind) is None or self.pkg.name(kind) not in self.pkg.changed:
                continue
            dc.undo(made.root(kind), set(self.revisions), set(self.new_comments))
            original = dc.parse(self.pkg.data[self.pkg.name(kind)], self.pkg.name(kind))
            if dc.canonical(made.root(kind)) == dc.canonical(original):
                continue
            raise dc.Refused('Nothing was written: rejecting the suggestions would not give back the original document.', 1)

    def run(self, out: str, record: Optional[str] = None) -> Json:
        self.plan()
        self.write_body()
        self.write_marks()
        result: Json = {'v': 1, 'wrote': False, 'out': None, 'sha256': None, 'written': [], 'skipped': self.skipped}
        if not self.written:
            return result
        for entry in self.written.values():
            entry['revisionIds'] = [i for e in entry.pop('edits', []) for i in e.ids]
        if self.revisions:
            self.pkg.changed.add(self.pkg.main)
        self.comments.save()
        result.update(wrote=True, out=out, written=list(self.written.values()))

        def note(digest: str) -> None:
            """The result is on the disk before the new file has its name, so a stop in between can be finished later."""
            result['sha256'] = digest
            if record:
                with open(record + '.tmp', 'w', encoding='utf-8') as fh:
                    json.dump(result, fh, ensure_ascii=False)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(record + '.tmp', record)

        dc.write_new(out, self.pkg.write, self.check, note)
        return result


def stamp() -> str:
    """The date of every new mark: AW_FIXED_NOW when set, so two runs can be compared."""
    return os.environ.get('AW_FIXED_NOW') or datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def apply(path: str, data: Any, out: str, record: Optional[str] = None) -> Json:
    data = check_input(data)
    dc.refuse_existing(out)
    dc.refuse_open(path)
    dc.refuse_open(out)
    return Apply(path, data, stamp()).run(out, record)


# ---------------------------------------------------------------- read: the comments

def check_known(data: Any) -> List[Json]:
    """The parts of $defs.known that ``read`` uses."""
    wrong = dc.Refused('The list of earlier comments is not in the expected form.')
    if not isinstance(data, list):
        raise wrong
    for item in data:
        if not (isinstance(item, dict) and all(isinstance(item.get(k), str) for k in ('id', 'author', 'body'))
                and all(item.get(k) is None or isinstance(item[k], str) for k in ('wordId', 'paraId'))
                and all(isinstance(item.get(k), list) for k in ('replies', 'edits', 'revisionIds'))
                and all(isinstance(r, dict) for r in item['replies'])
                and all(isinstance(e, dict) and isinstance(e.get('p'), int) and not isinstance(e['p'], bool) and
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
        threads[c] = dict(info[c], id=None, parent=None, order=order, replies=[], loose=found is None,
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


UNLINKED = ('Another program saved this file without the links between comments and replies. The {} earlier replies that now stand '
            'as separate comments were recognised and are not read as new ones, and what was marked resolved stays as it was '
            'recorded. A reply that somebody wrote there reads as a new comment. To keep the links, save with Word.')


def match_threads(threads: List[Json], known: List[Json]) -> Tuple[List[str], int]:
    """Give each thread its store id, and mark our replies. Returns the ids whose thread is not in the file, and how many
    known replies stood as threads of their own; those are taken out of ``threads`` and put back under their comment.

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

    def holds(thread: Json, item: Json) -> bool:
        return bool(item['body'].strip()) and plain_lines(item['body']).strip() in plain_lines(thread['body'])

    passes: List[Callable[[Json, Json], bool]] = [
        lambda t, k: same_para(t['paraId'], k.get('paraId')) and text_fit(t, k) > 0,
        lambda t, k: same_para(t['paraId'], k.get('paraId')),
        lambda t, k: t['wordId'] == k.get('wordId') and t['author'] == k['author'] and text_fit(t, k) > 0,
        lambda t, k: t['author'] == k['author'] and t['date'] == k.get('date') and text_fit(t, k) > 0,
        lambda t, k: t['author'] == k['author'] and t['date'] == k.get('date') and holds(t, k),  # words typed inside it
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

    def same_reply(there: Json, r: Json) -> bool:
        if same_para(there['paraId'], r.get('paraId')) or (not r.get('paraId') and there['wordId'] == r.get('wordId')):
            return True
        if 'body' not in r or there['author'] != r.get('author') or not (there['date'] == r.get('date') or r.get('own', True)):
            return False
        return plain_lines(there['body']) == plain_lines(r['body'])

    lost: List[Tuple[Json, Any]] = []  # known replies that are not in their thread
    for key, items in groups.items():
        replies = threads[taken[key]]['replies'] if key in taken else []
        for r in (r for item in items for r in item['replies']):
            here = [reply for reply in replies if same_reply(reply, r)]
            for reply in here:
                reply['own'] = r.get('own', True)
            if not here:
                lost.append((r, key))
    flat = []
    for thread in [t for t in threads if t['id'] is None and not t['replies']]:
        found = next((x for x in lost if same_reply(thread, x[0])), None)
        if found is None:
            continue
        lost.remove(found)
        flat.append(thread)
        r, key = found
        if key in taken:
            top = threads[taken[key]]
            top['replies'].append(dict({k: thread[k] for k in ('wordId', 'paraId', 'author', 'date', 'body')},
                                       parent=top['wordId'], own=r.get('own', True)))
    missing = [item['id'] for key, items in groups.items() if key not in taken for item in items if item.get('wordId')]
    threads[:] = [t for t in threads if not any(t is x for x in flat)]
    return missing, len(flat)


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

    def context(self, first: int, after: int, befores: Sequence[str], afters: Sequence[str], edges: Tuple[bool, bool]) -> Tuple[int, int]:
        """How well tokens ``first``..``after`` sit between the words that stood around the edit: (quality, how much agrees).

        3: both sides are whole. 2: both agree for STRONG letters or up to the edge of the paragraph. 1: one side is
        whole and long, or both agree for some letters. 0: not the place."""
        left, whole_left = self.side(first, befores, True, edges[0])
        right, whole_right = self.side(after, afters, False, edges[1])
        around = left + right + (whole_left + whole_right) * CONTEXT
        if whole_left and whole_right:
            return 3, around
        if (whole_left or left >= STRONG) and (whole_right or right >= STRONG):
            return 2, around
        if (whole_left and left >= STRONG) or (whole_right and right >= STRONG) or min(left, right) >= 2 * STRONG // 3:
            return 1, around
        return 0, around

    def side(self, k: int, wanted: Sequence[str], left: bool, edge: bool) -> Tuple[int, bool]:
        """The most letters that agree on one side of token ``k``, and whether a whole side does."""
        best, whole = 0, False
        for view, seen in zip(self.views, self.seen):
            for want in wanted:
                reach = len(want) + 1
                text = view[max(0, seen[k] - reach):seen[k]] if left else view[seen[k]:seen[k] + reach]
                n = shared_end(text, want) if left else shared_start(text, want)
                best = max(best, n)
                # one that ended at the edge of the paragraph must end there now too
                whole = whole or (n == len(want) and (n == len(text) if edge else n >= STRONG))
        return best, whole


def _limits() -> Json:
    try:
        return json.loads((Path(__file__).resolve().parent.parent / 'thresholds.json').read_text(encoding='utf-8'))['review']
    except OSError:  # the script was copied without the rest of the plugin
        return {}


CONTEXT = _limits().get('contextChars', 32)  # letters the store keeps on each side of an edit
STRONG = _limits().get('decisionChars', 12)  # letters that must agree on a side that is not whole


def nameless(name: str) -> bool:
    """What Word leaves of an author when it removes personal information on saving."""
    return name.strip().casefold() in ('', 'author')


NAMES_REMOVED = ('Word removed the names from the changes in this file, so for {} suggestion(s) it cannot be told whether '
                 'you accepted or rejected them. They are left as they stand in the file. To keep the names: in Word, '
                 'turn off "Remove personal information from file properties on save".')


class Known:
    """One edit the store wrote: the words it took out and put in, and what stood around them."""

    def __init__(self, edit: Json, owner: dc.Owner):
        self.edit, self.owner, self.part, self.p = edit, owner, edit['part'], edit['p']
        first, last, self.new = dc.trim(edit['quote'], edit['replacement'], [])
        self.old = edit['quote'][first:last]
        self.before, self.after = edit['prefix'] + edit['quote'][:first], edit['quote'][last:] + edit['suffix']
        self.befores, self.afters = [self.before], [self.after]
        self.olds = [self.old]
        # fewer letters than the store keeps: the paragraph began, or ended, there
        self.edges = (len(edit['prefix']) < CONTEXT, len(edit['suffix']) < CONTEXT)
        # when one text holds the other, words typed beside the place can make one look like the other
        self.nested = self.old in self.new or self.new in self.old

    def exact(self, deleted: str, inserted: str) -> Optional[Tuple[str, str]]:
        """What stands before and after a change that is this edit; a note mark inside the words can make it narrower than the
        words that differ."""
        old, new = self.old, self.new
        for k in range(shared_start(old, new) + 1):
            m = 0
            while m <= min(len(old), len(new)) - k and (m == 0 or old[-m] == new[-m]):
                if (old[k:len(old) - m], new[k:len(new) - m]) == (deleted, inserted):
                    return old[:k], old[len(old) - m:]
                m += 1
        return None

    def part_of(self, deleted: str, inserted: str) -> bool:
        """The change can hold this edit, or what is left of it."""
        def fits(mine: str, there: str) -> bool:
            return not mine or not there or mine in there or there in mine
        return fits(self.old, deleted) and fits(self.new, inserted) and bool((self.old and deleted) or (self.new and inserted))


def place_in(full: str, other: Known) -> Optional[Tuple[int, int, str]]:
    """Where another edit of the same paragraph stands in ``full``, taken in or not, and the other words for that place."""
    best: Tuple[int, Optional[Tuple[int, int, str]]] = (STRONG - 1, None)
    for was, now in ((other.old, other.new), (other.new, other.old)):
        theirs, at = other.before + was + other.after, len(other.before)
        for shift in range(at + len(was) - len(full), at + 1):  # theirs[shift] stands at full[0]
            a, b = max(0, shift), min(len(theirs), shift + len(full))
            if b - a > best[0] and theirs[a:b] == full[a - shift:b - shift]:
                best = (b - a, (at - shift, at - shift + len(was), now))
    return best[1]


def with_neighbours(edits: List[Known]) -> None:
    """The words around an edit, and those it took out, as they read when the author decided the other edits near it either way."""
    paragraphs: Dict[Tuple[str, int], List[Known]] = {}
    for one in edits:
        paragraphs.setdefault((one.part, one.p), []).append(one)
    for one in edits:
        first = len(one.before)
        sides: Tuple[List[Tuple[int, int, str]], List[Tuple[int, int, str]], List[Tuple[int, int, str]]] = ([], [], [])
        for other in paragraphs[(one.part, one.p)]:
            if other is one:
                continue
            # a later edit knows the text with this one taken in
            for mine in dict.fromkeys((one.old, one.new)):
                found = place_in(one.before + mine + one.after, other)
                if found is None:
                    continue
                a, b, words = found
                after = first + len(mine)
                if b <= first and (a < b or a < first):
                    sides[0].append((a, b, words))
                elif a >= after and (a < b or a > after):
                    sides[2].append((a - after, b - after, words))
                elif first <= a and b <= after and mine == one.old and (a < b or first < a < after):
                    sides[1].append((a - first, b - first, words))
                break

        def ways(text: str, near: List[Tuple[int, int, str]]) -> List[str]:
            out = [text]
            for k in range(1, 1 << len(near)):
                now = text
                for i, (a, b, words) in sorted(enumerate(near), key=lambda x: x[1], reverse=True):
                    if k >> i & 1:
                        now = now[:a] + words + now[b:]
                out.append(now)
            return list(dict.fromkeys(out))

        one.befores = ways(one.before, sorted(sides[0], reverse=True)[:4])
        one.afters = ways(one.after, sorted(sides[2])[:4])
        one.olds = [x for x in ways(one.old, sorted(sides[1])[:4]) if x != one.new]


def hits(text: str, words: str) -> List[int]:
    out, at = [], text.find(words)
    while at >= 0:
        out.append(at)
        at = text.find(words, at + 1)
    return out


def is_word(letter: str) -> bool:
    return unicodedata.category(letter)[0] in 'LNM'


Place = Tuple[int, int, int, str, int, int, int]  # quality, letters that agree, size, state, paragraph, first token, after the last


def decide(article: Article, edits: List[Tuple[Json, dc.Owner]]) -> List[str]:
    """The state of each edit: pending, accepted, rejected, changed, or nameless (still marked in the file, but
    without its author's name, so nothing is known about a decision).

    First every change that is still marked goes to the edit that made it: by author and date, and when another program
    rewrote the dates, by author and text. Then the places of the others are looked for by the words around them. A decision
    is reported only when nothing speaks for the opposite one and no mark that could be this edit is left; otherwise it is
    "changed", because a wrong decision is worse than none."""
    known = [Known(edit, owner) for edit, owner in edits]
    with_neighbours(known)
    authors = {k.owner[0] for k in known}
    parts = {k.part for k in known}
    ours = {owner for part in parts for p in article.parts.get(part, []) for el in p.iter(W + 'ins', W + 'del')
            for owner in [(el.get(W + 'author', ''), el.get(W + 'date', ''))] if owner[0] in authors or nameless(owner[0])}
    sheets = {part: [Sheet(n, p, ours) for n, p in enumerate(article.parts.get(part, []))] for part in parts}
    # decided on an earlier reading: never asked again. One that was "changed" may still have its mark in the file
    settled = [k.edit.get('state') or '' for k in known]
    states = [state if state != 'changed' else '' for state in settled]
    open_edits = [i for i, state in enumerate(states) if not state]

    marks = []
    for i in open_edits:
        k = known[i]
        for sheet in sheets[k.part]:
            for a, b, whose, deleted, inserted in sheet.changes:
                named = whose[0] == k.owner[0]
                if not named and not nameless(whose[0]):
                    continue
                kept = k.exact(deleted, inserted)
                if kept is None and not k.part_of(deleted, inserted):
                    continue
                quality, around = sheet.context(a, b, [x + (kept or ('', ''))[0] for x in k.befores], [(kept or ('', ''))[1] + x for x in k.afters], k.edges)
                if quality or (named and kept):
                    marks.append(((named, kept is not None, whose == k.owner, quality, around, -abs(sheet.n - k.p)), i, (k.part, sheet.n, a, b)))
    taken: Dict[Tuple[str, int, int, int], bool] = {}  # mark -> whether it is exactly one edit
    holder: Dict[Tuple[str, int, int], Set[int]] = {}  # token -> the edits that wait there
    marks.sort(key=lambda x: x[0], reverse=True)
    unclear: Set[Tuple[str, int, int, int]] = set()
    for n, (rank, i, mark) in enumerate(marks):
        exact = bool(rank[1])
        if states[i] or mark in taken and (exact or taken[mark]):
            continue
        if not rank[3]:  # the words around it are all new: it is this edit's only when no other comes close
            if mark in unclear or any(mark == other and not states[j] and rank[4] - again[4] < CONTEXT for again, j, other in marks[n + 1:]):
                unclear.add(mark)
                continue
        taken[mark] = exact
        states[i] = 'pending' if rank[0] else 'nameless'
        for token in range(mark[2], mark[3]):
            holder.setdefault((mark[0], mark[1], token), set()).add(i)

    # edits decided on an earlier reading take their places too, so that no other edit is given them
    earlier = [i for i in range(len(known)) if i not in set(open_edits)]
    places: Dict[int, List[Place]] = {i: places_of(sheets[known[i].part], known[i], holder) for i in range(len(known)) if not states[i] or i in earlier}
    for i in earlier:
        places[i] = [place for place in places[i] if place[3] == states[i]]
    given: Dict[int, Place] = {}

    def clash(i: int, place: Place, j: int) -> bool:
        """Two edits of one round never share a place. A later one can stand around, or inside, the words of an earlier one."""
        other = given[j]
        (a, b), (c, d) = place[5:], other[5:]
        if known[i].part != known[j].part or place[4] != other[4] or not ((a, b) == (c, d) or (a < d and c < b)):
            return False
        if known[i].owner != known[j].owner and all(getattr(known[i], x) == getattr(known[j], x) for x in ('old', 'new', 'before', 'after')):
            return False  # the same change, offered again
        return known[i].owner == known[j].owner or (a, b) == (c, d) or not ((a <= c and d <= b) or (c <= a and b <= d))

    ranked = sorted((((i in earlier,) + place[:3] + (-abs(place[4] - known[i].p),), i, place) for i, found in places.items() for place in found), key=lambda x: x[0], reverse=True)
    for _, i, place in ranked:
        if i not in given and not any(clash(i, place, j) for j in given):
            given[i] = place
            states[i] = place[3]
    for i, place in given.items():
        k = known[i]
        if i in earlier:
            continue
        against = any(other[3] != place[3] and other[0] >= place[0] and not any(clash(i, other, j) for j in given if j != i) for other in places[i])
        for n, sheet in ((sheet.n, sheet) for sheet in sheets[k.part]):
            for a, b, whose, deleted, inserted in sheet.changes:
                if (k.part, n, a, b) not in taken and (whose[0] == k.owner[0] or nameless(whose[0])) and (k.exact(deleted, inserted) or k.part_of(deleted, inserted)):
                    against = True
        if against:
            states[i] = 'changed'
    return [was or state or 'changed' for was, state in zip(settled, states)]


def places_of(sheets: List[Sheet], k: Known, holder: Dict[Tuple[str, int, int], Set[int]]) -> List[Place]:
    """Every place where the edit could have been decided, and which way."""
    found: List[Place] = []
    heads, tails = {x[-STRONG:] for x in k.befores if x}, {x[:STRONG] for x in k.afters if x}
    for sheet in sheets:
        text = sheet.views[0]
        for state, needle in [('accepted', k.new)] + [('rejected', old) for old in k.olds]:
            if needle:
                starts = hits(text, needle)
            else:  # nothing was added or removed here: look where the words before and after it are
                near = {0, len(text)}
                near.update(start + len(head) for head in heads for start in hits(text, head))
                near.update(start for tail in tails for start in hits(text, tail))
                starts = sorted(near)
            for at in starts:
                end = at + len(needle)
                # letters typed onto a word make it another word
                if needle and any(is_word(x) and is_word(y) and not (was and is_word(was)) for x, y, was in (
                        (text[at - 1:at] or ' ', needle[0], k.before[-1:]), (text[end:end + 1] or ' ', needle[-1], k.after[:1]))):
                    continue
                a = sheet.at[at] if at < len(sheet.at) else len(sheet.tokens)
                b = sheet.at[end - 1] + 1 if needle else a
                # marks inside the words belong to other suggestions, which still wait
                if any(sheet.tokens[t][1] != '=' and (k.part, sheet.n, t) not in holder for t in range(a, b)):
                    continue
                quality, around = sheet.context(a, b, k.befores, k.afters, k.edges)
                # one side is enough only in the paragraph the edit was made in
                if quality >= (2 if k.nested or sheet.n != k.p else 1):
                    found.append((quality, around, len(needle), state, sheet.n, a, b))
    return found


def overall(states: List[str]) -> str:
    if 'nameless' in states:
        return 'changed'
    if 'pending' in states:
        return 'pending'
    if 'accepted' in states and 'rejected' in states:
        return 'mixed'
    return 'changed' if 'changed' in states or not states else states[0]


def suggestion_states(article: Article, known: List[Json]) -> Tuple[List[Json], List[str]]:
    """The state of every suggestion, and what to tell the author about it."""
    edits: Dict[str, Tuple[Json, dc.Owner]] = {}  # the same change under two ids is in the file once
    keys: List[Tuple[str, List[str]]] = []
    for item in known:
        mine = []
        for edit in item['edits']:
            owner = (edit.get('author') or item.get('revisionAuthor') or item['author'], edit.get('date') or item.get('revisionDate') or '')
            key = json.dumps([owner, edit], sort_keys=True)
            edits.setdefault(key, (edit, owner))
            mine.append(key)
        if mine:
            keys.append((item['id'], mine))
    state = dict(zip(edits, decide(article, list(edits.values()))))
    unnamed = sum('nameless' in [state[k] for k in mine] for _, mine in keys)
    # an edit decided on an earlier reading says nothing about the ones that waited until now
    waited = {cid: [k for k in mine if not edits[k][0].get('state')] or mine for cid, mine in keys}
    return ([{'id': cid, 'state': overall([state[k] for k in waited[cid]]),
              'edits': ['changed' if state[k] == 'nameless' else state[k] for k in mine]} for cid, mine in keys],
            [NAMES_REMOVED.format(unnamed)] if unnamed else [])


def read(path: str, known: Any = None) -> Json:
    known = check_known([] if known is None else known)
    article = Article(dc.Package(path))
    threads, _ = file_comments(article)
    missing, flat = match_threads(threads, known)
    unlinked = any(t['id'] and t['loose'] for t in threads)
    for t in threads:
        if t['loose']:
            t['resolvedUnknown'] = True
    keys = ('id', 'wordId', 'paraId', 'parent', 'author', 'date', 'body', 'part', 'p', 'quote', 'occurrence', 'resolved', 'resolvedUnknown')
    reply_keys = ('wordId', 'paraId', 'parent', 'author', 'date', 'body', 'own')
    out = [dict({k: t[k] for k in keys if k in t}, replies=[{k: r[k] for k in reply_keys} for r in t['replies']])
           for t in threads]
    suggestions, warnings = suggestion_states(article, known)
    if flat or unlinked:
        warnings = [UNLINKED.format(flat)] + warnings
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
    two.add_argument('--record', help='write the result here too, just before the new Word file gets its name')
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
            say(json.dumps(apply(args.file, load(args.input), args.out, args.record), ensure_ascii=False) + '\n')
        return 0
    except dc.Refused as problem:
        if args.command == 'apply':
            say(json.dumps({'v': 1, 'wrote': False, 'out': None, 'sha256': None, 'written': [], 'skipped': [],
                            'error': str(problem)}, ensure_ascii=False) + '\n')
        print(problem, file=sys.stderr)
        return problem.code


if __name__ == '__main__':
    sys.exit(main())
