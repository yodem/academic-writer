"""docx_review.py read: threads, replies, resolved marks and what the author did with each suggestion.

The documents are built from invented text, and Word's own rewriting of a saved file is imitated here.
"""
import json
import os
import random
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from lxml import etree

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _awbuild import bundle_aw, clean_env  # noqa: E402
from test_docx_review import (  # noqa: E402
    W, W14, W15, apply, build, cid, com, para, plan, root, run, sug, valid)

import docx_comments as dc  # noqa: E402  (test_docx_review put the script folders on the path)
import docx_review as review  # noqa: E402

READER = Path(__file__).resolve().parent.parent / 'src' / 'scripts' / 'docx-read-review.py'


# ---------------------------------------------------------------- unpacking a hostile file

def _member(path, name, data, compression=zipfile.ZIP_DEFLATED):
    """The document with one more member."""
    with zipfile.ZipFile(path, 'a') as z:
        z.writestr(name, data, compression)


def _understate(path, name, size):
    """Make the central directory state ``size`` bytes for a member that is larger."""
    raw = bytearray(Path(path).read_bytes())
    at = raw.find(b'PK\x01\x02')
    while at >= 0:
        length = struct.unpack_from('<H', raw, at + 28)[0]
        if bytes(raw[at + 46:at + 46 + length]) == name.encode():
            struct.pack_into('<I', raw, at + 24, size)
        at = raw.find(b'PK\x01\x02', at + 4)
    Path(path).write_bytes(bytes(raw))


@pytest.mark.parametrize('name', ['word/big.xml', 'word/media/big.bin'])
def test_a_member_larger_than_it_states_is_refused_and_nothing_is_written(tmp_path, monkeypatch, name):
    src = build(tmp_path / 'a.docx', [para(run('שלום עולם'))])
    _member(src, name, b'<a>' + b'x' * 400_000 + b'</a>')
    _understate(src, name, 10)
    monkeypatch.setattr(dc, 'MAX_XML_BYTES', 100_000)
    monkeypatch.setattr(dc, 'MAX_TOTAL_BYTES', 200_000)
    out = tmp_path / 'out.docx'
    with pytest.raises(dc.Refused) as refused:
        review.apply(src, plan(comments=[com(1, 0, 'עולם')]), str(out))
    assert str(refused.value) == dc.TOO_LARGE and not out.exists()


def test_a_compression_word_never_uses_is_refused_and_nothing_is_written(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('שלום עולם'))])
    _member(src, 'word/media/a.bin', b'x' * 100, zipfile.ZIP_BZIP2)
    out = tmp_path / 'out.docx'
    with pytest.raises(dc.Refused):
        review.apply(src, plan(comments=[com(1, 0, 'עולם')]), str(out))
    assert not out.exists() and sorted(os.listdir(str(tmp_path))) == ['a.docx']


# ---------------------------------------------------------------- what the store knows, and what Word does on save

def known_from(src, data, result):
    """$defs.known for what apply wrote, as `aw comments list --known` would give it."""
    lines = {(x['part'], x['p']): x['text'] for x in map(json.loads, review.dump(src).splitlines())}
    comments = {c['id']: c for c in data['comments']}
    out = []
    for w in result['written']:
        edits = []
        for s in data['suggestions']:
            if s['id'] != w['id'] or not w['revisionIds']:
                continue
            text, start = lines[(s['part'], s['p'])], -1
            for _ in range(s.get('occurrence', 1)):
                start = text.index(s['quote'], start + 1)
            end = start + len(s['quote'])
            edits.append({'part': s['part'], 'p': s['p'], 'quote': s['quote'], 'prefix': text[max(0, start - 32):start],
                          'suffix': text[end:end + 32], 'occurrence': s.get('occurrence', 1), 'replacement': s['replacement']})
        item = {'id': w['id'], 'reviewer': 'logic', 'author': w['author'], 'date': w['date'], 'wordId': w['wordId'],
                'paraId': w['paraId'], 'body': comments.get(w['id'], {}).get('body', ''), 'replies': w['replies'],
                'revisionIds': w['revisionIds'], 'edits': edits}
        if w['revisionIds']:
            item.update(revisionAuthor=w['author'], revisionDate=w['date'])
        out.append(item)
    valid('known', out)
    return out


def rewrite(path, change, drop=()):
    """The file after ``change(name, root)`` ran over every XML part, as if Word had saved it."""
    with zipfile.ZipFile(path) as z:
        files = [(i.filename, z.read(i)) for i in z.infolist() if i.filename not in drop]
    with zipfile.ZipFile(path, 'w') as z:
        for name, data in files:
            if name.startswith('word/') and name.endswith('.xml'):
                tree = etree.fromstring(data)
                change(name, tree)
                data = etree.tostring(tree)
            z.writestr(name, data)


def word_saves(path, new_para_ids=False):
    """New w:id numbers everywhere, rsid attributes, one run per two letters, no commentsIds."""
    numbers = {}

    def change(name, tree):
        for el in tree.iter(W + 'comment', W + 'commentRangeStart', W + 'commentRangeEnd', W + 'commentReference',
                            W + 'ins', W + 'del'):
            if el.get(W + 'id') is not None:
                kind = 'revision' if el.tag in (W + 'ins', W + 'del') else 'comment'
                numbers.setdefault((kind, el.get(W + 'id')), str(len(numbers) + 700))
                el.set(W + 'id', numbers[(kind, el.get(W + 'id'))])
        if new_para_ids:
            for el in tree.iter():
                for key in (W14 + 'paraId', W15 + 'paraId', W15 + 'paraIdParent'):
                    if el.get(key):
                        el.set(key, '{:08X}'.format(int(el.get(key), 16) ^ 0x1234))
        if name == 'word/document.xml':
            for r in list(tree.iter(W + 'r')):
                texts = [c for c in r if c.tag in (W + 't', W + 'delText')]
                if len(texts) != 1 or len(texts[0].text or '') < 3:
                    continue
                whole, at = texts[0].text, r
                texts[0].text = whole[:2]
                for k in range(2, len(whole), 2):
                    new = etree.fromstring(etree.tostring(r))
                    new.find(texts[0].tag).text = whole[k:k + 2]
                    new.set(W + 'rsidR', '00AB12CD')
                    at.addnext(new)
                    at = new

    rewrite(path, change, drop=('word/commentsIds.xml',))


def decide_changes(path, verdict, only=None):
    """Accept or reject tracked changes; ``only(element)`` picks which."""
    def change(name, tree):
        for el in list(tree.iter(W + 'ins', W + 'del')):
            if only and not only(el):
                continue
            if (el.tag == W + 'ins') == (verdict == 'accept'):
                for x in el.iter(W + 'delText'):
                    x.tag = W + 't'
                for child in list(el):
                    el.addprevious(child)
            el.getparent().remove(el)
    rewrite(path, change)


def edit_text(path, old, new, paragraph=0):
    """The author types over ``old`` in one paragraph, with tracking off."""
    def change(name, tree):
        if name != 'word/document.xml':
            return
        p = list(tree.iter(W + 'p'))[paragraph]
        texts = list(p.iter(W + 't'))
        whole = ''.join(t.text or '' for t in texts)
        assert old in whole
        texts[0].text = whole.replace(old, new, 1)
        for t in texts[1:]:
            t.text = ''
    rewrite(path, change)


def read(path, known):
    result = review.read(path, known)
    valid('readResult', result)
    return result


def states(result):
    return {s['id']: s['state'] for s in result['suggestions']}


def written(tmp_path, paragraphs, suggestions, comments=()):
    src = build(tmp_path / 'a.docx', [para(run(t)) for t in paragraphs])
    data = plan(suggestions=list(suggestions), comments=list(comments))
    result, out = apply(src, data)
    return out, known_from(src, data, result)


# ---------------------------------------------------------------- suggestions

TEXT = 'הילד ראה את הבית הגדול ואמר שהוא גדול מאוד בעיניו.'
KINDS = {  # quote, replacement, what stays beside the place
    'replace': ('הבית הגדול', 'הבית הרחב'),
    'insert': ('ואמר שהוא', 'ואמר מיד שהוא'),
    'delete': ('גדול מאוד', 'גדול'),
}


@pytest.mark.parametrize('kind', sorted(KINDS))
@pytest.mark.parametrize('verdict', ['pending', 'accepted', 'rejected'])
def test_the_state_of_a_suggestion_after_word_saved_the_file(tmp_path, kind, verdict):
    quote, new = KINDS[kind]
    out, known = written(tmp_path, ['פתיחה.', TEXT], [sug(1, 1, quote, new)])
    if verdict != 'pending':
        decide_changes(out, verdict[:-2])
    word_saves(out)
    result = read(out, known)
    assert result['suggestions'] == [{'id': cid(1), 'state': verdict, 'edits': [verdict]}]


@pytest.mark.parametrize('verdict, typed, expect', [
    ('accept', ('הרחב', 'הרחב והישן'), 'accepted'),
    ('accept', ('הבית', 'אותו הבית'), 'accepted'),
    ('reject', ('הגדול', 'הגדול והישן'), 'rejected'),
    ('accept', ('הרחב', 'העתיק'), 'changed'),  # both words stand elsewhere or nowhere: the place was rewritten
    ('reject', ('הגדול', 'העתיק'), 'changed'),
])
def test_the_author_types_beside_or_over_a_decided_place(tmp_path, verdict, typed, expect):
    text = 'הבית הרחב נמכר, ואז ראה את הבית הגדול ליד הנהר, לא רק את הבית הרחב.'
    out, known = written(tmp_path, [text], [sug(1, 0, 'את הבית הגדול', 'את הבית הרחב')])
    decide_changes(out, verdict)
    place = text.index('את הבית הגדול')
    old, new = typed
    now = visible_text(out)[place:]
    edit_text(out, now, now.replace(old, new, 1))
    word_saves(out)
    assert states(read(out, known)) == {cid(1): expect}


def visible_text(path, paragraph=0):
    return json.loads(review.dump(path).splitlines()[paragraph])['text']


def test_the_same_fix_twice_is_told_apart_and_edits_can_be_mixed(tmp_path):
    first, other = 'כתב העורך כי הדבר ידוע לכל קורא.', 'ענה המבקר כי הדבר ידוע רק למעטים.'
    out, known = written(tmp_path, [first, other], [sug(1, 0, 'הדבר ידוע', 'הדבר מוכר'), sug(1, 1, 'הדבר ידוע', 'הדבר מוכר'),
                                                    sug(2, 1, 'למעטים', 'ליחידים')])
    ids = {e.get(W + 'id') for e in list(root(out).iter(W + 'p'))[0].iter(W + 'ins', W + 'del')}
    decide_changes(out, 'accept', only=lambda e: e.get(W + 'id') in ids)
    word_saves(out)
    result = read(out, known)
    assert result['suggestions'][0] == {'id': cid(1), 'state': 'pending', 'edits': ['accepted', 'pending']}
    decide_changes(out, 'reject')
    assert read(out, known)['suggestions'] == [{'id': cid(1), 'state': 'mixed', 'edits': ['accepted', 'rejected']},
                                               {'id': cid(2), 'state': 'rejected', 'edits': ['rejected']}]


def test_an_edit_between_words_that_were_decided_is_still_placed(tmp_path):
    out, known = written(tmp_path, ['כי איש זקן בא'], [sug(1, 0, 'איש', 'אדם'), sug(2, 0, 'זקן', 'ישיש')])
    ids = set(known[0]['revisionIds'])
    decide_changes(out, 'accept', only=lambda e: e.get(W + 'id') in ids)
    decide_changes(out, 'reject')
    assert states(read(out, known)) == {cid(1): 'accepted', cid(2): 'rejected'}


@pytest.mark.parametrize('shape, expect', [('split', 'accepted'), ('merged', 'accepted'), ('deleted', 'changed')])
def test_a_paragraph_that_was_split_merged_or_deleted(tmp_path, shape, expect):
    text = 'בתחילה נדון המקור הראשון. אחר כך נדונה המסורת המאוחרת בהרחבה.'
    out, known = written(tmp_path, ['פתיחה קצרה.', text, 'סיום.'], [sug(1, 1, 'המסורת המאוחרת', 'המסורת הקדומה')])
    decide_changes(out, 'accept')

    def change(name, tree):
        if name != 'word/document.xml':
            return
        body = tree.find(W + 'body')
        paragraphs = body.findall(W + 'p')
        target = paragraphs[1]
        if shape == 'deleted':
            body.remove(target)
        elif shape == 'merged':
            for child in target:
                paragraphs[0].append(child)
            body.remove(target)
        else:
            whole = ''.join(t.text or '' for t in target.iter(W + 't'))
            half = whole.index('אחר')
            for text_run in target.findall(W + 'r'):
                target.remove(text_run)
            target.append(etree.fromstring('<w:r xmlns:w="{}"><w:t>{}</w:t></w:r>'.format(W[1:-1], whole[:half])))
            rest = etree.SubElement(body, W + 'p')
            rest.append(etree.fromstring('<w:r xmlns:w="{}"><w:t>{}</w:t></w:r>'.format(W[1:-1], whole[half:])))
            target.addnext(rest)

    rewrite(out, change)
    assert states(read(out, known)) == {cid(1): expect}


@pytest.mark.parametrize('name', ['', 'Author'])
@pytest.mark.parametrize('kind', sorted(KINDS))
def test_without_names_a_waiting_suggestion_never_reads_as_decided(tmp_path, name, kind):
    """Word can remove the names and dates from tracked changes when it saves."""
    quote, new = KINDS[kind]
    out, known = written(tmp_path, ['פתיחה.', TEXT, 'סיום קצר.'], [sug(1, 1, quote, new), sug(2, 2, 'קצר', 'ארוך')])
    decide_changes(out, 'accept', only=lambda e: 'קצר' in ''.join(e.itertext()) or 'ארוך' in ''.join(e.itertext()))

    def forget(part, tree):
        for el in tree.iter(W + 'ins', W + 'del'):
            el.set(W + 'author', name)
            el.attrib.pop(W + 'date', None)

    rewrite(out, forget)
    word_saves(out)
    result = read(out, known)
    assert states(result) == {cid(1): 'changed', cid(2): 'accepted'}  # the second one was decided, and that still shows
    [warning] = result['warnings']
    assert 'names' in warning and '1 suggestion' in warning
    decide_changes(out, 'accept')
    assert states(read(out, known)) == {cid(1): 'accepted', cid(2): 'accepted'} and 'warnings' not in read(out, known)


def test_the_plain_reader_opens_a_file_through_the_same_limits(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('שלום עולם'))])
    rewrite(src, lambda name, tree: None)
    with zipfile.ZipFile(src) as z:
        files = {i.filename: z.read(i) for i in z.infolist()}
    files['word/document.xml'] = b'<!DOCTYPE a [<!ENTITY b "c">]>' + files['word/document.xml']
    with zipfile.ZipFile(src, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)
    done = subprocess.run([sys.executable, str(READER), src, '--json'], capture_output=True, text=True, encoding='utf-8')
    assert done.returncode == 2 and not done.stdout and 'DTD' in done.stderr and 'Traceback' not in done.stderr


@pytest.mark.parametrize('part', ['word/commentsExtended.xml', 'word/comments.xml', 'word/footnotes.xml'])
def test_the_plain_reader_says_that_a_part_is_cut_off(tmp_path, part):
    src = build(tmp_path / 'a.docx', [para(run('שלום עולם'))])
    out = apply(src, plan(comments=[com(1, 0, 'שלום')]))[1]
    with zipfile.ZipFile(out) as z:
        files = {i.filename: z.read(i) for i in z.infolist()}
    files[part] = files[part][:-12]
    with zipfile.ZipFile(out, 'w') as z:
        for name, data in files.items():
            z.writestr(name, data)
    done = subprocess.run([sys.executable, str(READER), out, '--json'], capture_output=True, text=True, encoding='utf-8')
    assert done.returncode == 2 and not done.stdout and 'damaged' in done.stderr and 'Traceback' not in done.stderr


@pytest.mark.parametrize('change', [{'paraId': 7}, {'wordId': ['1']}, {'edits': [
    {'part': 'body', 'p': True, 'quote': 'א', 'prefix': '', 'suffix': '', 'replacement': 'ב'}]}])
def test_a_list_of_earlier_comments_with_values_of_another_kind_is_refused(tmp_path, change):
    src = build(tmp_path / 'a.docx', [para(run('שלום עולם'))])
    item = dict({'id': cid(1), 'author': 'א', 'body': 'ב', 'wordId': '1', 'paraId': None, 'replies': [], 'edits': [], 'revisionIds': []}, **change)
    with pytest.raises(review.dc.Refused):
        review.read(src, [item])


# ---------------------------------------------------------------- threads

def person_comment(path, number, author, body, on=0, parent_para=None, para_id=None):
    """A comment somebody typed in Word, on the whole of one paragraph; with ``parent_para`` a reply."""
    para_id = para_id or '{:08X}'.format(0x100 + number)

    def change(name, tree):
        if name == 'word/comments.xml':
            tree.append(etree.fromstring(
                '<w:comment xmlns:w="{}" xmlns:w14="{}" w:id="{}" w:author="{}" w:date="2026-03-01T10:00:00Z">'
                '<w:p w14:paraId="{}"><w:r><w:t>{}</w:t></w:r></w:p></w:comment>'.format(
                    W[1:-1], W14[1:-1], number, author, para_id, body)))
        elif name == 'word/commentsExtended.xml':
            row = etree.SubElement(tree, W15 + 'commentEx')
            row.set(W15 + 'paraId', para_id)
            row.set(W15 + 'done', '0')
            if parent_para:
                row.set(W15 + 'paraIdParent', parent_para)
        elif name == 'word/document.xml':
            p = list(tree.iter(W + 'p'))[on]
            start = etree.Element(W + 'commentRangeStart')
            end = etree.Element(W + 'commentRangeEnd')
            ref = etree.Element(W + 'r')
            etree.SubElement(ref, W + 'commentReference').set(W + 'id', str(number))
            for el in (start, end):
                el.set(W + 'id', str(number))
            p.insert(1 if p.find(W + 'pPr') is not None else 0, start)
            p.append(end)
            p.append(ref)

    rewrite(path, change)


@pytest.mark.parametrize('new_para_ids', [False, True])
def test_threads_keep_their_store_ids_and_a_name_alone_makes_no_comment_ours(tmp_path, new_para_ids):
    out, known = written(tmp_path, ['הגן הגדול והגן הקטן.'], [], [
        com(1, 0, 'הגן', 'הערה ראשונה', occurrence=2), com(2, 0, 'הקטן', 'הערה שנייה')])
    person_comment(out, 40, 'Logic (Claude)', 'שאלה שלי')
    word_saves(out, new_para_ids)
    result = read(out, known)
    by_body = {t['body']: t for t in result['threads']}
    assert [by_body[b]['id'] for b in ('הערה ראשונה', 'הערה שנייה', 'שאלה שלי')] == [cid(1), cid(2), None]
    assert (by_body['הערה ראשונה']['quote'], by_body['הערה ראשונה']['occurrence']) == ('הגן', 2)
    assert by_body['הערה שנייה']['wordId'] != known[1]['wordId'] and result['missing'] == []


def test_replies_resolved_marks_and_deleted_comments(tmp_path):
    out, known = written(tmp_path, ['משפט אחד.', 'משפט שני.'], [], [com(1, 0, 'אחד', 'למה?'), com(2, 1, 'שני', 'ומה?')])
    person_comment(out, 41, 'Dana', 'כי כך', parent_para=known[0]['paraId'])
    result, second = apply(out, plan(
        replies=[{'id': cid(1), 'author': 'Editor (Claude)', 'wordId': known[0]['wordId'], 'paraId': known[0]['paraId'],
                  'body': 'תוקן'}],
        resolved=[{'id': cid(1), 'wordId': known[0]['wordId'], 'paraId': known[0]['paraId'], 'resolved': True}]),
        tmp_path / 'b.docx')
    known[0]['replies'] = result['written'][0]['replies']

    def delete_second(name, tree):
        for el in list(tree.iter(W + 'comment', W + 'commentRangeStart', W + 'commentRangeEnd', W + 'commentReference')):
            text = ''.join(t.text or '' for t in el.iter(W + 't'))
            if (el.tag == W + 'comment' and text == 'ומה?') or (el.tag != W + 'comment' and el.get(W + 'id') == known[1]['wordId']):
                gone = el.getparent() if el.tag == W + 'commentReference' else el
                gone.getparent().remove(gone)

    rewrite(second, delete_second)
    got = read(second, known)
    [thread] = got['threads']
    assert thread['id'] == cid(1) and thread['resolved'] is True and got['missing'] == [cid(2)]
    assert [(r['author'], r['body'], r['own'], r['parent']) for r in thread['replies']] == [
        ('Dana', 'כי כך', False, thread['wordId']), ('Editor (Claude)', 'תוקן', True, thread['wordId'])]

    items = json.loads(subprocess.check_output([sys.executable, str(READER), second, '--json']))['items']
    found = {i['text']: i for i in items if i['kind'] == 'comment'}
    assert found['למה?']['resolved'] is True and 'parent' not in found['למה?']
    assert found['תוקן']['parent'] == found['כי כך']['parent'] == found['למה?']['id']


def test_a_comment_in_somebody_elses_insertion_and_one_on_a_note(tmp_path):
    theirs = '<w:ins w:id="50" w:author="Dana" w:date="2026-01-01T00:00:00Z">{}</w:ins>'.format(run('מילים שנוספו כאן'))
    src = build(tmp_path / 'a.docx', [para(run('לפני '), theirs, '<w:r><w:footnoteReference w:id="1"/></w:r>')],
                notes={1: 'ראו שם, עמוד 4.'})
    data = plan(comments=[com(1, 0, 'שנוספו'), com(2, 0, 'עמוד 4', part='footnote:1')])
    result, out = apply(src, data)
    got = {t['id']: t for t in read(out, known_from(src, data, result))['threads']}
    assert got[cid(1)]['quote'] == 'מילים שנוספו כאן'  # it covers the whole insertion
    assert (got[cid(2)]['part'], got[cid(2)]['p'], got[cid(2)]['quote']) == ('body', 0, '')


def flatten(path, keep_ids=False):
    """What a program that knows nothing of threads leaves: no links, no resolved marks, no paragraph ids."""
    def change(name, tree):
        for el in tree.iter():
            for key in (W14 + 'paraId', W14 + 'textId'):
                if not keep_ids:
                    el.attrib.pop(key, None)
    rewrite(path, change, drop=('word/commentsExtended.xml', 'word/commentsIds.xml'))


@pytest.mark.parametrize('keep_ids', [False, True])
def test_replies_another_program_flattened_are_known_again(tmp_path, keep_ids):
    out, known = written(tmp_path, ['משפט אחד.', 'משפט שני.'], [], [com(1, 0, 'אחד', 'למה?'), com(2, 1, 'שני', 'ומה?')])
    person_comment(out, 41, 'Dana', 'כי כך', parent_para=known[0]['paraId'])
    marks = [{'id': cid(n), 'wordId': known[n - 1]['wordId'], 'paraId': known[n - 1]['paraId']} for n in (1, 2)]
    result, second = apply(out, plan(replies=[dict(m, author='Editor (Claude)', body='תוקן') for m in marks],
                                     resolved=[dict(marks[0], resolved=True)]), tmp_path / 'b.docx')
    for item, entry in zip(known, result['written']):
        item['replies'] = [dict(r, own=True, author='Editor (Claude)', date=entry['date'], body='תוקן') for r in entry['replies']]
    known[0]['replies'].append({'wordId': '41', 'paraId': None, 'own': False, 'author': 'Dana', 'date': '2026-03-01T10:00:00Z', 'body': 'כי כך'})
    valid('known', known)
    assert 'warnings' not in read(second, known)
    flatten(second, keep_ids)
    word_saves(second)
    got = read(second, known)
    assert [(t['id'], t['resolved'], t.get('resolvedUnknown')) for t in got['threads']] == [(cid(1), False, True), (cid(2), False, True)]
    assert [sorted((r['body'], r['own']) for r in t['replies']) for t in got['threads']] == [[('כי כך', False), ('תוקן', True)], [('תוקן', True)]]
    [warning] = got['warnings']
    assert 'Another program' in warning and '3 earlier replies' in warning


# ---------------------------------------------------------------- never a wrong decision

@pytest.mark.parametrize('verdict, quote, new, typed', [
    ('accept', 'הזה', 'הזה אכן', (' אכן', ' המודפס אכן')),
    ('reject', 'החשוב הזה', 'החשוב', (' הזה', ' המודפס הזה')),
])
def test_words_typed_beside_an_addition_or_a_deletion_never_turn_the_decision_round(tmp_path, verdict, quote, new, typed):
    out, known = written(tmp_path, ['החוקר קבע שהספר החשוב הזה המוכר לקוראים נדפס בעיר'], [sug(1, 0, quote, new)])
    decide_changes(out, verdict)
    edit_text(out, *typed)
    assert states(read(out, known)) == {cid(1): 'changed'}


def other_dates(path, how):
    def change(name, tree):
        for el in tree.iter(W + 'ins', W + 'del'):
            date = el.get(W + 'date')
            if how == 'gone':
                el.attrib.pop(W + 'date', None)
            else:
                el.set(W + 'date', {'no zone': date[:-1], 'whole minutes': date[:17] + '00Z', 'today': '2031-05-05T05:05:05Z'}[how])
    rewrite(path, change)


@pytest.mark.parametrize('how', ['no zone', 'whole minutes', 'today', 'gone'])
@pytest.mark.parametrize('kind', sorted(KINDS))
def test_a_waiting_suggestion_still_waits_when_a_program_rewrote_the_dates(tmp_path, monkeypatch, kind, how):
    monkeypatch.setenv('AW_FIXED_NOW', '2026-12-01T10:20:33Z')
    quote, new = KINDS[kind]
    out, known = written(tmp_path, ['פתיחה.', TEXT, 'סיום קצר.'], [sug(1, 1, quote, new), sug(2, 2, 'קצר', 'ארוך')])
    decide_changes(out, 'reject', only=lambda e: ''.join(e.itertext()) in ('קצר.', 'ארוך.', 'קצר', 'ארוך'))
    other_dates(out, how)
    assert states(read(out, known)) == {cid(1): 'pending', cid(2): 'rejected'}


def random_author(tmp_path, seed):
    """One article, random suggestions, and an author who does random things in Word. Returns what was read, what is true,
    whether words were typed beside the places, and the replies the author wrote that the reading does not hold once as theirs."""
    r = random.Random(seed)
    few = 'אמר הבית גדול קטן את של כי לא רק עוד ספר חכם, נהר. מאוד'.split()
    many = ['מ' + ''.join(chr(0x5d0 + (i * 7 + j * j * i) % 27) for j in range(4)) + str(i) for i in range(400)]
    words = r.choice([few, many])
    paragraphs = [' '.join(r.choice(words) for _ in range(r.randint(4, 30))) for _ in range(2)]
    suggestions = []
    for p, text in enumerate(paragraphs):
        tokens, i = text.split(' '), r.randrange(2)
        while i < len(tokens) and len(suggestions) < 5:
            span, start = tokens[i:i + r.randint(1, 2)], len(' '.join(tokens[:i])) + (1 if i else 0)
            quote = ' '.join(span)
            new = r.choice([' '.join(['חדש'] + span[1:]), quote + ' אכן', span[0] if len(span) > 1 else quote + '!'])
            suggestions.append(sug(len(suggestions) + 1, p, quote, new, occurrence=sum(text.startswith(quote, k) for k in range(start + 1))))
            i += len(span) + r.randint(1, 4)
    out, known = written(tmp_path, paragraphs, suggestions, [
        com(n + 1, s['p'], s['quote'], occurrence=s['occurrence']) for n, s in enumerate(suggestions)])
    truth, typing = {k['id']: 'pending' for k in known}, False
    owners = {k['id']: set(k['revisionIds']) for k in known}

    def typed(name, tree):
        if name == 'word/document.xml':
            runs = [t for run_ in tree.iter(W + 'r') if run_.getparent().tag == W + 'p' for t in run_.findall(W + 't') if t.text]
            for t in r.sample(runs, min(len(runs), r.randint(1, 3))):
                extra = r.choice(['והנה', 'אולם', 'כידוע לכול'])
                t.text = extra + ' ' + t.text if r.random() < .5 else t.text + ' ' + extra
                t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')

    def retold(name, tree):
        if name == 'word/comments.xml':
            for t in r.sample(list(tree.iter(W + 't')), 1):
                t.text = r.choice(['אחרת לגמרי', t.text + ' ועוד'])

    for sitting in range(r.randint(1, 2)):
        for cid_, state in truth.items():
            if state == 'pending':
                truth[cid_] = r.choice(['pending', 'accepted', 'rejected'])
                decide_changes(out, truth[cid_][:-2], only=lambda e: truth[cid_] != 'pending' and e.get(W + 'id') in owners[cid_])
        for act in r.sample(['type', 'retell', 'flatten', 'dates'], r.randint(0, 4)):
            if act == 'type':
                typing = True
                rewrite(out, typed)
            elif act == 'retell':
                rewrite(out, retold)
            elif act == 'flatten':
                flatten(out)
            elif act == 'dates':
                other_dates(out, 'gone' if sitting else r.choice(['no zone', 'whole minutes', 'today', 'gone']))
        got = read(out, known)
        for item, answer in zip(known, got['suggestions']):  # what the store keeps of a reading
            for edit, state in zip(item['edits'], answer['edits']):
                if state != 'pending':
                    edit['state'] = state
    s = random.Random(-seed - 1)  # of its own, so the rest of each author stays what it was
    paras = [t['paraId'] for t in read(out, known)['threads']]
    said = ['תגובה {} {}'.format(seed, n) for n in range(s.randint(0, 4))] if paras else []
    for n, body in enumerate(said):
        person_comment(out, 9000 + n, 'Dana', body, on=s.randrange(2), parent_para=s.choice(paras), para_id='{:08X}'.format(0x7000 + n))
    word_saves(out, r.random() < .5)
    got = read(out, known)
    heard = [t['body'] for t in got['threads'] if t['id'] is None] + [a['body'] for t in got['threads'] for a in t['replies'] if not a['own']]
    return states(got), truth, typing, [body for body in said if heard.count(body) != 1]


def test_random_authors_never_get_a_wrong_decision(tmp_path):
    """The answer is the true one, or "changed". AW_REVIEW_AUTHORS sets how many authors are tried."""
    for seed in range(int(os.environ.get('AW_REVIEW_AUTHORS', '300'))):
        folder = tmp_path / str(seed)
        folder.mkdir()
        got, truth, typing, unheard = random_author(folder, seed)
        assert unheard == [], seed
        for name, state in got.items():
            assert state in ((truth[name], 'changed') if typing else (truth[name],)), (seed, name)


# ---------------------------------------------------------------- with the real store

def test_the_store_takes_in_what_was_read(tmp_path):
    aw = bundle_aw(tmp_path / 'aw')
    folder = tmp_path / 'project'
    (folder / '.academic-helper').mkdir(parents=True)
    text = 'המחבר טוען כי המקור מאוחר, והראיה חלשה מאוד לדעתי.'
    src = build(folder / 'a.docx', [para(run(text))])

    def store(*args):
        done = subprocess.run(['node', str(aw), 'comments', args[0], '--article', 'a.docx'] + list(args[1:]), cwd=str(folder),
                              env=clean_env(CLAUDE_PROJECT_DIR=str(folder)), capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    def save(name, value):
        (folder / name).write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), encoding='utf-8')
        return name

    def remark(quote, new, body):
        return {'reviewer': 'hebrew', 'kind': 'problem', 'category': 'wording', 'severity': 'low', 'part': 'body', 'p': 0,
                'quote': quote, 'body': body, 'replacement': new}

    save('dump.jsonl', review.dump(src))
    ids = store('add', '--paragraphs', 'dump.jsonl', '--comments',
                save('new.json', [remark('טוען', 'גורס', 'מדויק יותר'), remark('חלשה מאוד', 'חלשה', 'מיותר')]))['added']
    places = [('טוען', 'גורס', 'מדויק יותר'), ('חלשה מאוד', 'חלשה', 'מיותר')]
    result, out = apply(src, plan(
        suggestions=[dict(id=i, author='Hebrew (Claude)', part='body', p=0, quote=q, replacement=n) for i, (q, n, _) in zip(ids, places)],
        comments=[dict(id=i, author='Hebrew (Claude)', part='body', p=0, quote=q, body=b) for i, (q, _, b) in zip(ids, places)]),
        folder / 'a.review-1.docx')
    store('mark', '--result', save('result.json', result))

    first = {e.get(W + 'id') for e in root(out).iter(W + 'ins', W + 'del') if e.get(W + 'id') in result['written'][0]['revisionIds']}
    decide_changes(out, 'accept', only=lambda e: e.get(W + 'id') in first)
    decide_changes(out, 'reject')
    person_comment(out, 60, 'Dana', 'ומה עם התאריך?')
    person_comment(out, 61, 'Dana', 'לא בטוחה', parent_para=result['written'][0]['paraId'])
    word_saves(out)
    got = read(out, store('list', '--known'))
    assert states(got) == {ids[0]: 'accepted', ids[1]: 'rejected'}
    save('dump.jsonl', review.dump(out))
    args = ('import', '--read', save('read.json', got), '--paragraphs', 'dump.jsonl', '--file', 'a.review-1.docx')
    taken = store(*args)
    assert len(taken['added']) == 1 and taken['replies'] == 1
    status = {c['id']: c['status'] for c in store('list')}
    assert status[ids[1]] == 'rejected' and status[taken['added'][0]] == 'open' and status[ids[0]] == 'open'
    again = store(*args)
    assert (again['added'], again['replies']) == ([], 0)
    assert [t['id'] for t in read(out, store('list', '--known'))['threads'] if t['author'] == 'Dana'] == taken['added']


def test_the_read_command(tmp_path):
    out, known = written(tmp_path, ['משפט אחד.'], [], [com(1, 0, 'אחד')])
    (tmp_path / 'known.json').write_text(json.dumps(known), encoding='utf-8')
    script = str(READER.with_name('docx_review.py'))
    done = subprocess.run([sys.executable, script, 'read', out, '--known', str(tmp_path / 'known.json')], capture_output=True)
    assert done.returncode == 0 and json.loads(done.stdout)['threads'][0]['id'] == cid(1)
    (tmp_path / 'known.json').write_text('[{"id": 1}]', encoding='utf-8')
    bad = subprocess.run([sys.executable, script, 'read', out, '--known', str(tmp_path / 'known.json')], capture_output=True)
    assert bad.returncode == 2 and not bad.stdout


def test_an_insertion_and_a_replacement_that_start_at_the_same_place_are_both_written(tmp_path):
    out, known = written(tmp_path, ['a.'], [sug(1, 0, 'a', 'a א'), sug(2, 0, '.', 'a')])
    assert visible_text(out) == 'a אa'
