#!/usr/bin/env python3
"""Read an article as numbered paragraphs, and write reviewers' suggestions and comments into a new Word copy.

    docx_review.py dump  ARTICLE.docx                  one JSON line per paragraph
    docx_review.py apply ARTICLE.docx INPUT.json OUT.docx   (INPUT "-" reads standard input)

The JSON shapes are in src/schemas/review-comment.schema.json: ``dump`` prints $defs.paragraph lines,
``apply`` takes $defs.applyInput and prints $defs.applyResult. Paragraph numbers start at 0.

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
from typing import Any, Dict, List, Optional, Tuple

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
    args = parser.parse_args(argv)
    try:
        if args.command == 'dump':
            say(dump(args.file))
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
