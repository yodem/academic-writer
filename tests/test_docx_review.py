"""docx_review.py: numbered paragraphs out, suggestions and comments into a new Word copy.

The documents are built here from raw WordprocessingML with invented text. Rejecting a suggestion is
done by code of this file, not by the code under test.
"""
import copy
import io
import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import jsonschema
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from lxml import etree

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / 'src' / 'scripts' / 'docx_review.py'
SCHEMA = json.loads((ROOT / 'src' / 'schemas' / 'review-comment.schema.json').read_text(encoding='utf-8'))
sys.path.insert(0, str(SCRIPT.parent))
import docx_review as review  # noqa: E402

W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
W14_NS = 'http://schemas.microsoft.com/office/word/2010/wordml'
W15_NS = 'http://schemas.microsoft.com/office/word/2012/wordml'
CID_NS = 'http://schemas.microsoft.com/office/word/2016/wordml/cid'
W, W14, W15, CID = ('{%s}' % n for n in (W_NS, W14_NS, W15_NS, CID_NS))
NS = ('xmlns:w="{}" xmlns:w14="{}" xmlns:w15="{}" xmlns:w16cid="{}" '
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
      'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"').format(W_NS, W14_NS, W15_NS, CID_NS)
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
OTHER = 'w:author="Dana" w:date="2026-01-01T00:00:00Z"'
REF = '<w:r><w:rPr><w:rStyle w:val="FootnoteReference"/></w:rPr><w:footnoteReference w:id="{}"/></w:r>'
OFFICE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.'


def t(text):
    return '<w:t xml:space="preserve">{}</w:t>'.format(text)


def run(text, props=''):
    return '<w:r>{}{}</w:r>'.format('<w:rPr>{}</w:rPr>'.format(props) if props else '', t(text))


def para(*content):
    return '<w:p>{}</w:p>'.format(''.join(content))


def build(path, paragraphs, notes=None, parts=None, first='[Content_Types].xml'):
    """A small .docx. ``parts``: name -> (content type ending or full, relationship type, xml)."""
    notes = notes if notes is not None else {1: 'לוי, הגן הנעול, עמ\' 12.'}
    parts = dict(parts or {})
    parts['footnotes.xml'] = (TYPE + 'footnotes+xml', OFFICE + 'footnotes', '<w:footnotes {}>{}{}</w:footnotes>'.format(
        NS, '<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>',
        ''.join('<w:footnote w:id="{}">{}</w:footnote>'.format(n, para('<w:r><w:footnoteRef/></w:r>', run(text)))
                for n, text in notes.items())))
    parts['styles.xml'] = (TYPE + 'styles+xml', OFFICE + 'styles', (
        '<w:styles {}><w:style w:type="paragraph" w:styleId="1"><w:name w:val="heading 1"/></w:style>'
        '<w:style w:type="paragraph" w:styleId="Sub"><w:name w:val="Sub"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr></w:style>'
        '<w:style w:type="paragraph" w:styleId="Own"><w:name w:val="Own"/><w:basedOn w:val="Sub"/></w:style></w:styles>').format(NS))
    files = {
        '[Content_Types].xml': '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/><Default Extension="png" ContentType="image/png"/>'
            '<Override PartName="/word/document.xml" ContentType="{}document.main+xml"/>{}</Types>'.format(TYPE, ''.join(
                '<Override PartName="/word/{}" ContentType="{}"/>'.format(n, c) for n, (c, _, _) in parts.items())),
        '_rels/.rels': '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="{}officeDocument" Target="word/document.xml"/></Relationships>'.format(OFFICE),
        'word/document.xml': '<w:document {}><w:body>{}<w:sectPr/></w:body></w:document>'.format(NS, ''.join(paragraphs)),
        'word/media/image1.png': b'\x89PNG not really',
        'word/_rels/document.xml.rels': '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '{}</Relationships>'.format(''.join('<Relationship Id="rId{}" Type="{}" Target="{}"/>'.format(k + 1, r, n)
                                               for k, (n, (_, r, _)) in enumerate(parts.items()))),
    }
    files.update({'word/' + n: x for n, (_, _, x) in parts.items()})
    with zipfile.ZipFile(str(path), 'w', zipfile.ZIP_DEFLATED) as out:
        for name in sorted(files, key=lambda n: n != first):
            data = files[name]
            out.writestr(name, data if isinstance(data, bytes) else HEAD + data)
    return str(path)


def cid(n):
    return 'c-{:012x}'.format(n)


def plan(**lists):
    return dict({'v': 1, 'suggestions': [], 'comments': [], 'replies': [], 'resolved': []}, **lists)


def sug(n, p, quote, new, author='Grammar (Claude)', part='body', **more):
    return dict(id=cid(n), author=author, part=part, p=p, quote=quote, replacement=new, **more)


def com(n, p, quote, body='סיבה', author='Logic (Claude)', part='body', **more):
    return dict(id=cid(n), author=author, part=part, p=p, quote=quote, body=body, **more)


def valid(name, value):
    jsonschema.Draft202012Validator(dict(SCHEMA, **{'$ref': '#/$defs/' + name})).validate(value)


def apply(src, data, out=None):
    out = str(out or Path(src).with_name('out.docx'))
    valid('applyInput', data)
    result = review.apply(src, data, out)
    valid('applyResult', result)
    return result, out


def root(path, name='word/document.xml'):
    with zipfile.ZipFile(path) as z:
        return etree.fromstring(z.read(name))


def names(path):
    with zipfile.ZipFile(path) as z:
        return z.namelist()


def visible(p, mode):
    """Text and note marks of a paragraph: 'accept' or 'reject' for every tracked change in it."""
    skip = {'accept': ('del', 'moveFrom'), 'reject': ('ins', 'moveTo')}[mode]
    out = []

    def go(el):
        for c in el:
            name = etree.QName(c).localname
            if name in skip or name in ('pPr', 'rPr'):
                continue
            if name in ('t', 'delText'):
                out.append(c.text or '')
            elif name == 'tab':
                out.append('\t')
            elif name == 'br':
                out.append('\n')
            elif name == 'footnoteReference':
                out.append('[{}]'.format(c.get(W + 'id')))
            else:
                go(c)
    go(p)
    return ''.join(out)


def reject_ours(tree, ids):
    tree = copy.deepcopy(tree)
    for el in list(tree.iter(W + 'ins', W + 'del')):
        if el.get(W + 'id') in ids:
            if el.tag == W + 'del':
                for x in el.iter(W + 'delText'):
                    x.tag = W + 't'
                for c in list(el):
                    el.addprevious(c)
            el.getparent().remove(el)
    return tree


def texts(tree, mode='accept'):
    return [visible(p, mode) for p in tree.iter(W + 'p')]


def revision_ids(result):
    return {i for w in result['written'] for i in w['revisionIds']}


def comment_text(path, word_id):
    c = next(c for c in root(path, 'word/comments.xml') if c.get(W + 'id') == word_id)
    return '\n'.join(''.join(x.text or '' for x in p.iter(W + 't')) for p in c.iter(W + 'p'))


def rows(path):
    return {e.get(W15 + 'paraId'): (e.get(W15 + 'paraIdParent'), e.get(W15 + 'done'))
            for e in root(path, 'word/commentsExtended.xml')}


def commented(path, word_id):
    """The accepted text between the two range marks of a comment."""
    out, on = [], False
    for el in root(path).iter():
        if el.tag == W + 'commentRangeStart' and el.get(W + 'id') == word_id:
            on = True
        elif el.tag == W + 'commentRangeEnd' and el.get(W + 'id') == word_id:
            return ''.join(out)
        elif on and el.tag == W + 't':
            out.append(el.text or '')


def old_comment(n, body, para_id=None, author='Yotam'):
    return ('<w:comment w:id="{}" w:author="{}" w:date="2026-01-01T00:00:00Z" w:initials="Y"><w:p{}>{}</w:p></w:comment>'.format(
        n, author, ' w14:paraId="{}"'.format(para_id) if para_id else '', run(body)))


def marked(n, text):
    return ('<w:commentRangeStart w:id="{0}"/>{1}<w:commentRangeEnd w:id="{0}"/>'
            '<w:r><w:commentReference w:id="{0}"/></w:r>').format(n, run(text))


def with_comments(xml, extended=None, ids=None, people=None):
    ms = 'http://schemas.microsoft.com/office/'
    parts = {'comments.xml': (TYPE + 'comments+xml', OFFICE + 'comments', xml)}
    if extended:
        parts['commentsExtended.xml'] = (TYPE + 'commentsExtended+xml', ms + '2011/relationships/commentsExtended',
                                         '<w15:commentsEx {}>{}</w15:commentsEx>'.format(NS, extended))
    if ids:
        parts['commentsIds.xml'] = (TYPE + 'commentsIds+xml', ms + '2016/09/relationships/commentsIds',
                                    '<w16cid:commentsIds {}>{}</w16cid:commentsIds>'.format(NS, ids))
    if people:
        parts['people.xml'] = (TYPE + 'people+xml', ms + '2011/relationships/people',
                               '<w15:people {}>{}</w15:people>'.format(NS, people))
    return parts


# ---------------------------------------------------------------- dump

def test_dump_gives_the_schema_lines_with_text_as_if_all_changes_were_accepted(tmp_path):
    src = build(tmp_path / 'a.docx', [
        '<w:p><w:pPr><w:pStyle w:val="1"/></w:pPr>{}</w:p>'.format(run('מבוא')),
        para(run('אחת '), '<w:del w:id="7" {}><w:r><w:delText>ישן</w:delText></w:r></w:del>'.format(OTHER),
             '<w:ins w:id="8" {}>{}</w:ins>'.format(OTHER, run('חדש')), REF.format(1),
             '<w:r><w:tab/>', t('א'), '<w:br/><w:noBreakHyphen/><w:softHyphen/><w:br w:type="page"/></w:r>'),
        '<w:tbl><w:tr><w:tc>{}</w:tc></w:tr></w:tbl>'.format(para(run('תא'))),
        '<w:p><w:pPr><w:pStyle w:val="Own"/></w:pPr></w:p>',
        para(run('לפני'), '<w:r><w:pict><w:txbxContent>{}</w:txbxContent></w:pict></w:r>'.format(para(run('בתיבה'))), run(' אחרי')),
        para('<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> REF x </w:instrText></w:r>'
             '<w:r><w:fldChar w:fldCharType="separate"/></w:r>', run('5'), '<w:r><w:fldChar w:fldCharType="end"/></w:r>'),
    ])
    done = subprocess.run([sys.executable, str(SCRIPT), 'dump', src], stdout=subprocess.PIPE, check=True)
    lines = [json.loads(x) for x in done.stdout.decode('utf-8').splitlines()]
    for line in lines:
        valid('paragraph', line)
    assert [(x['part'], x['p'], x['text']) for x in lines] == [
        ('body', 0, 'מבוא'), ('body', 1, 'אחת חדש\tא\n\u2011\u00ad'), ('body', 2, 'תא'), ('body', 3, ''),
        ('body', 4, 'לפני אחרי'), ('body', 5, 'בתיבה'), ('body', 6, '5'), ('footnote:1', 0, "לוי, הגן הנעול, עמ' 12.")]
    assert [x['heading'] for x in lines[:4]] == [1, None, None, 2]
    assert lines[1]['notes'] == ['footnote:1'] and 'notes' not in lines[0]


# ---------------------------------------------------------------- suggestions

def test_suggestion_across_runs_keeps_marks_and_everything_untouched(tmp_path):
    rich = para('<w:bookmarkStart w:id="40" w:name="b"/>', run('הגן '), run('הג', '<w:b/>'), run('בוה מאוד'), REF.format(1),
                '<w:bookmarkEnd w:id="40"/><w:r><w:tab/></w:r><w:hyperlink r:id="rId9">', run('קישור'), '</w:hyperlink>',
                '<w:r><w:drawing/></w:r>', '<w:r><w:br/></w:r>', run('סוף'))
    other = para(run('פסקה '), '<w:r>', t('אחרת'), '<w:footnoteReference w:id="1"/>', t(' כאן'), '</w:r>')
    src = build(tmp_path / 'a.docx', [rich, other])
    result, out = apply(src, plan(suggestions=[sug(1, 0, 'הגבוה', 'הרחב')], comments=[com(1, 0, 'הגבוה', author='Grammar (Claude)')]))
    before, after = root(src), root(out)
    assert texts(after) == ['הגן הרחב מאוד[1]\tקישור\nסוף', 'פסקה אחרת[1] כאן']
    assert texts(reject_ours(after, revision_ids(result))) == texts(before)
    c14 = lambda tree, n: etree.tostring(list(tree.iter(W + 'p'))[n], method='c14n')
    assert c14(before, 1) == c14(after, 1)
    for tag in ('bookmarkStart', 'bookmarkEnd', 'hyperlink', 'drawing', 'footnoteReference'):
        assert len(list(after.iter(W + tag))) == len(list(before.iter(W + tag))), tag
    entry = result['written'][0]
    assert commented(out, entry['wordId']) == 'הרחב'
    assert len(entry['revisionIds']) == len(list(after.iter(W + 'ins', W + 'del')))


def test_untouched_parts_are_byte_for_byte_and_in_order_with_content_types_first(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('שלום עולם'))], first='word/media/image1.png')
    assert names(src)[0] != '[Content_Types].xml'
    _, out = apply(src, plan(comments=[com(1, 0, 'עולם')]))
    assert names(out)[0] == '[Content_Types].xml'
    old = [n for n in names(src) if n != '[Content_Types].xml']
    assert [n for n in names(out) if n in old] == old
    changed = {'[Content_Types].xml', 'word/_rels/document.xml.rels', 'word/document.xml'}
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(out) as b:
        for name in set(old) - changed:
            assert a.read(name) == b.read(name), name


def test_new_parts_carry_the_real_types_and_relationships(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('שלום עולם'))])
    _, out = apply(src, plan(comments=[com(1, 0, 'עולם')]))
    types = {e.get('PartName'): e.get('ContentType') for e in root(out, '[Content_Types].xml')}
    rels = {e.get('Target'): e.get('Type') for e in root(out, 'word/_rels/document.xml.rels')}
    ms = 'http://schemas.microsoft.com/office/'
    for file, rel in (('comments', OFFICE + 'comments'), ('commentsExtended', ms + '2011/relationships/commentsExtended'),
                      ('commentsIds', ms + '2016/09/relationships/commentsIds'), ('people', ms + '2011/relationships/people')):
        assert types['/word/{}.xml'.format(file)] == TYPE + file + '+xml'
        assert rels[file + '.xml'] == rel
    ids = [e.get('Id') for e in root(out, 'word/_rels/document.xml.rels')]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize('quote, new, expect', [
    ('גבוהה. והשער', 'גבוהה מאוד. והשער', 'החומה גבוהה מאוד.[1] והשער נעול'),
    ('גבוהה.', 'גבוהה. מאוד.', 'החומה גבוהה.[1] מאוד. והשער נעול'),      # an added sentence comes after the mark
    ('גבוהה. והשער', 'נמוכה והדלת', 'החומה נמוכה והדלת[1] נעול'),          # the mark follows the new words
    ('גבוהה. ', '', 'החומה [1]והשער נעול'),
])
def test_a_note_mark_inside_the_changed_words_survives(tmp_path, quote, new, expect):
    src = build(tmp_path / 'a.docx', [para('<w:r>', t('החומה גבוהה.'), '<w:footnoteReference w:id="1"/>', t(' והשער נעול'), '</w:r>')])
    result, out = apply(src, plan(suggestions=[sug(1, 0, quote, new)]))
    assert texts(root(out)) == [expect]
    assert texts(reject_ours(root(out), revision_ids(result))) == texts(root(src))


def test_a_punctuation_change_beside_a_note_mark_leaves_the_word_alone(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('כתב לוי'), REF.format(1), run(', ואמר'))])
    _, out = apply(src, plan(suggestions=[sug(1, 0, 'לוי, ואמר', 'לוי. ואמר')]))
    assert texts(root(out)) == ['כתב לוי[1]. ואמר']


def test_suggestion_inside_somebody_elses_insertion(tmp_path):
    theirs = '<w:ins w:id="50" {}>{}</w:ins>'.format(OTHER, run('הבית הגדול והלבן', '<w:rtl/>'))
    gone = '<w:del w:id="51" {}><w:r><w:delText>ישן</w:delText></w:r></w:del>'.format(OTHER)
    src = build(tmp_path / 'a.docx', [para(run('ראינו את '), theirs, gone, run(' מרחוק'))])
    result, out = apply(src, plan(suggestions=[sug(1, 0, 'הגדול', 'הקטן')], comments=[com(1, 0, 'הגדול')]))
    after = root(out)
    assert texts(after) == ['ראינו את הבית הקטן והלבן מרחוק']
    assert texts(after, 'reject') == texts(root(src), 'reject') == ['ראינו את ישן מרחוק']
    back = reject_ours(after, revision_ids(result))
    assert texts(back) == texts(root(src))
    mine = [e for e in after.iter(W + 'ins') if e.get(W + 'id') in revision_ids(result)]
    assert [e.getparent().tag for e in mine] == [W + 'p']
    assert {'50', '51'} <= {e.get(W + 'id') for e in back.iter(W + 'ins', W + 'del')}
    assert {e.get(W + 'author') for e in back.iter(W + 'ins', W + 'del')} == {'Dana'}
    for el in after.iter(W + 'commentRangeStart', W + 'commentRangeEnd', W + 'commentReference'):
        assert not [a for a in el.iterancestors() if a.tag in (W + 'ins', W + 'del')]


def test_new_numbers_are_above_every_number_in_every_part(tmp_path):
    src = build(tmp_path / 'a.docx', [para(marked(3, 'שלום'), run(' עולם גדול'))], notes={900: 'הערה'}, parts=with_comments(
        '<w:comments {}>{}</w:comments>'.format(NS, old_comment(3, 'מה?') + old_comment(1200, 'יתום'))))
    result, out = apply(src, plan(suggestions=[sug(1, 0, 'גדול', 'קטן')], comments=[com(1, 0, 'גדול'), com(2, 0, 'עולם')]))
    new = revision_ids(result) | {w['wordId'] for w in result['written']}
    assert len(new) == 4 and min(map(int, new)) > 1200


def test_two_different_replacements_become_one_comment_with_both(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('הילדה הלך הביתה'))])
    result, out = apply(src, plan(
        suggestions=[sug(1, 0, 'הלך', 'הלכה'), sug(2, 0, 'הלך', 'פסעה', author='Hebrew (Claude)')],
        comments=[com(1, 0, 'הלך', 'אי התאמה במין'), com(2, 0, 'הלך', 'משלב', author='Hebrew (Claude)')]))
    assert not list(root(out).iter(W + 'ins', W + 'del'))
    assert [(s['id'], s['reason']) for s in result['skipped']] == [(cid(n), 'conflicting-replacements') for n in (1, 2)]
    assert len({w['wordId'] for w in result['written']}) == 1 and len(root(out, 'word/comments.xml')) == 1
    body = comment_text(out, result['written'][0]['wordId'])
    assert ['Grammar (Claude)'] == [x.text for x in root(out, 'word/comments.xml').iter(W + 't') if 'Grammar' in x.text]
    for part in ('הלכה', 'פסעה', 'אי התאמה במין', 'משלב', 'Grammar (Claude)', 'Hebrew (Claude)'):
        assert part in body


def test_the_same_suggestion_twice_is_written_once_and_reported_for_both(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('הילדה הלך הביתה'))])
    result, out = apply(src, plan(suggestions=[sug(1, 0, 'הלך', 'הלכה'), sug(2, 0, 'הלך', 'הלכה', author='Proofread (Claude)')]))
    assert len(list(root(out).iter(W + 'ins'))) == 1
    one, two = result['written']
    assert one['revisionIds'] == two['revisionIds'] != [] and one['wordId'] is None


def test_what_cannot_be_written_is_reported_with_its_reason(tmp_path):
    field = ('<w:r><w:fldChar w:fldCharType="begin"/></w:r><w:r><w:instrText> ADDIN ZOTERO </w:instrText></w:r>'
             '<w:r><w:fldChar w:fldCharType="separate"/></w:r>{}<w:r><w:fldChar w:fldCharType="end"/></w:r>').format(run('(לוי 1999)'))
    src = build(tmp_path / 'a.docx', [para(run('דג דג אכל את הלחם ')), para(run('ראו '), field)])
    before = Path(src).read_bytes()
    result, out = apply(src, plan(
        suggestions=[sug(1, 0, 'דג', 'חתול'), sug(2, 9, 'דג', 'חתול'), sug(3, 0, 'אין כזה', 'א'), sug(4, 0, 'אכל את', 'בלע את'),
                     sug(5, 0, 'את הלחם', 'את העוגה'), sug(6, 0, 'הלחם', 'הלחם'), sug(7, 1, '1999', '1998'),
                     sug(8, 0, 'הנעול', 'הפתוח', part='footnote:1')],
        comments=[com(9, 0, 'דג', occurrence=3), com(10, 0, 'x', part='footnote:77'),
                  com(8, 0, 'הנעול', part='footnote:1')],
        replies=[dict(id=cid(11), author='Revision (Claude)', wordId='99', paraId=None, body='תשובה')],
        resolved=[dict(id=cid(12), wordId='99', resolved=True)]))
    assert {(s['id'], s['what'], s['reason']) for s in result['skipped']} == {
        (cid(1), 'suggestion', 'ambiguous-quote'), (cid(2), 'suggestion', 'no-paragraph'), (cid(3), 'suggestion', 'quote-not-found'),
        (cid(5), 'suggestion', 'overlap'), (cid(6), 'suggestion', 'no-change'), (cid(7), 'suggestion', 'unsupported-content'),
        (cid(8), 'suggestion', 'note-edit'), (cid(9), 'comment', 'quote-not-found'), (cid(10), 'comment', 'no-paragraph'),
        (cid(8), 'comment', 'no-note-mark'), (cid(11), 'reply', 'no-parent-comment'), (cid(12), 'resolved', 'no-parent-comment')}
    assert [w['id'] for w in result['written']] == [cid(4)]
    assert Path(src).read_bytes() == before


def test_of_two_additions_at_one_place_the_later_is_listed_and_the_rest_is_written(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('א ג וגם סוף'))])
    result, out = apply(src, plan(suggestions=[sug(1, 0, 'א', 'א ב'), sug(2, 0, ' ג', 'ד ג'), sug(3, 0, 'סוף', 'קץ')], comments=[com(2, 0, 'ג וגם')]))
    assert texts(root(out)) == ['א ב ג וגם קץ']
    assert [(s['id'], s['what'], s['reason']) for s in result['skipped']] == [(cid(2), 'suggestion', 'overlap')]


def test_nothing_to_write_makes_no_file(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('שלום'))])
    result, out = apply(src, plan(suggestions=[sug(1, 0, 'שלום', 'שלום')]))
    assert result['wrote'] is False and result['out'] is None and not os.path.exists(out)


# ---------------------------------------------------------------- comments, replies, resolved

def test_a_note_comment_sits_on_the_note_mark_and_quotes_the_note(tmp_path):
    src = build(tmp_path / 'a.docx', [para('<w:r>', t('הגן נעול.'), '<w:footnoteReference w:id="1"/>', t(' סוף'), '</w:r>')])
    result, out = apply(src, plan(suggestions=[sug(1, 0, "עמ' 12", "עמ' 13", part='footnote:1')],
                                  comments=[com(1, 0, "עמ' 12", 'העמוד שונה', part='footnote:1')]))
    entry = result['written'][0]
    lines = comment_text(out, entry['wordId']).split('\n')
    assert "עמ' 12" in lines[0] and lines[1] == 'העמוד שונה' and "עמ' 13" in lines[2]
    start = next(root(out).iter(W + 'commentRangeStart'))
    assert start.getnext().find(W + 'footnoteReference') is not None
    assert start.getnext().getnext().tag == W + 'commentRangeEnd'
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(out) as b:
        assert a.read('word/footnotes.xml') == b.read('word/footnotes.xml')


def noted_file(folder, extended='<w15:commentEx w15:paraId="0000AA01" w15:done="0"/>'):
    """The author's comment 1 stands on the words of a footnote, and nothing in the page text is commented."""
    src = build(folder / 'a.docx', [para(run('הגן נעול.'), REF.format(1))],
                parts=with_comments('<w:comments {}>{}</w:comments>'.format(NS, old_comment(1, 'איזה עמוד?', '0000AA01')), extended))

    def change(name, data):
        return data.replace(run("לוי, הגן הנעול, עמ' 12."), run('לוי, ') + marked(1, "הגן הנעול") + run(", עמ' 12.")) if name == 'word/footnotes.xml' else data
    with zipfile.ZipFile(src) as z:
        files = {n: z.read(n).decode('utf-8', 'surrogateescape') for n in z.namelist()}
    with zipfile.ZipFile(src, 'w', zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, change(name, data).encode('utf-8', 'surrogateescape'))
    return src


REPLY = plan(replies=[{'id': cid(1), 'author': 'Editor (Claude)', 'wordId': '1', 'paraId': '0000AA01', 'body': 'עמוד 12.'}],
             resolved=[{'id': cid(1), 'wordId': '1', 'paraId': '0000AA01', 'resolved': True}])


def test_a_reply_to_a_comment_in_a_footnote_stands_beside_it_in_the_note(tmp_path):
    src = noted_file(tmp_path)
    result, out = apply(src, REPLY)
    assert result['skipped'] == []
    [reply] = result['written'][0]['replies']
    note = root(out, 'word/footnotes.xml')
    for tag in ('commentRangeStart', 'commentRangeEnd', 'commentReference'):
        assert [e.get(W + 'id') for e in note.iter(W + tag)] == ['1', reply['wordId']]
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(out) as b:
        assert a.read('word/document.xml') == b.read('word/document.xml')
    [thread] = review.read(out)['threads']
    assert (thread['part'], thread['quote'], thread['resolved']) == ('footnote:1', 'הגן הנעול', True)
    assert [r['body'] for r in thread['replies']] == ['עמוד 12.']


def test_nothing_is_written_when_a_reply_would_change_the_note(tmp_path, monkeypatch):
    src = noted_file(tmp_path)
    real = review.dc.anchor_reply

    def careless(tree, parent, new):
        done = real(tree, parent, new)
        if done:
            next(e for e in tree.iter(W + 't') if 'לוי' in (e.text or '')).text = 'כהן, '
        return done
    monkeypatch.setattr(review.dc, 'anchor_reply', careless)
    with pytest.raises(review.dc.Refused) as caught:
        review.apply(src, REPLY, str(tmp_path / 'out.docx'))
    assert caught.value.code == 1 and [p.name for p in tmp_path.iterdir()] == ['a.docx']


def test_a_temporary_file_that_cannot_be_deleted_does_not_hide_why_nothing_was_written(tmp_path, monkeypatch):
    src = build(tmp_path / 'a.docx', [para(run('שלום'))])

    def check(self, tmp):
        raise review.dc.Refused('the reason', 1)

    def locked(path):
        raise PermissionError(path)
    monkeypatch.setattr(review.Apply, 'check', check)
    monkeypatch.setattr(review.dc.os, 'unlink', locked)
    with pytest.raises(review.dc.Refused) as caught:
        review.apply(src, plan(comments=[com(1, 0, 'שלום')]), str(tmp_path / 'out.docx'))
    assert (caught.value.code, str(caught.value)) == (1, 'the reason')


def test_a_comment_in_a_text_box_sits_on_the_box(tmp_path):
    box = '<w:r><w:pict><w:txbxContent>{}</w:txbxContent></w:pict></w:r>'.format(para(run('מילה בתיבה')))
    src = build(tmp_path / 'a.docx', [para(run('לפני'), box)])
    result, out = apply(src, plan(suggestions=[sug(1, 1, 'מילה', 'תיבה')], comments=[com(1, 1, 'מילה')]))
    assert result['skipped'][0]['reason'] == 'unsupported-content'
    start = next(root(out).iter(W + 'commentRangeStart'))
    assert start.getnext().find(W + 'pict') is not None
    assert comment_text(out, result['written'][0]['wordId']).startswith('"מילה"')


def test_hebrew_comment_text_runs_right_to_left_and_names_the_reviewer(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('הגן סגור. הגן פתוח.'))])
    result, out = apply(src, plan(comments=[com(1, 0, 'הגן סגור', 'סתירה עם Levi 1999\nשורה שנייה', resolved=True,
                                                secondQuote={'part': 'body', 'p': 0, 'quote': 'הגן פתוח'})]))
    c = root(out, 'word/comments.xml')[0]
    assert c.get(W + 'author') == 'Logic (Claude)' and c.get(W + 'initials')
    paragraphs = c.findall(W + 'p')
    assert len(paragraphs) == 3 and all(p.find(W + 'pPr/' + W + 'bidi') is not None for p in paragraphs)
    for r in c.iter(W + 'r'):
        text = ''.join(x.text or '' for x in r.iter(W + 't'))
        if text:
            assert (r.find(W + 'rPr/' + W + 'rtl') is not None) == (re.search('[A-Za-z]', text) is None), text
    assert 'הגן פתוח' in comment_text(out, c.get(W + 'id'))
    last = paragraphs[-1].get(W14 + 'paraId')
    assert last == result['written'][0]['paraId'] and rows(out) == {last: (None, '1')}
    assert result['written'][0]['resolved'] is True


def test_old_comments_without_the_newer_parts_are_kept_and_get_a_reply(tmp_path):
    src = build(tmp_path / 'a.docx', [para(marked(3, 'שלום'), run(' עולם')), para(marked(5, 'עוד'))], parts=with_comments(
        '<w:comments xmlns:w="{}">{}{}</w:comments>'.format(
            W_NS, old_comment(3, 'למה?'), old_comment(5, 'שנייה', author='Dana'))))
    result, out = apply(src, plan(
        replies=[dict(id=cid(1), author='Revision (Claude)', wordId='3', paraId=None, body='כי כך')],
        resolved=[dict(id=cid(2), wordId='5', resolved=True)], comments=[com(3, 0, 'עולם')]))
    comments = root(out, 'word/comments.xml')
    assert [c.get(W + 'id') for c in comments][:2] == ['3', '5'] and len(comments) == 4
    assert [comment_text(out, n) for n in ('3', '5')] == ['למה?', 'שנייה']
    by = {w['id']: w for w in result['written']}
    para3, para5 = by[cid(1)]['paraId'], by[cid(2)]['paraId']
    reply = by[cid(1)]['replies'][0]
    assert by[cid(1)]['wordId'] == '3' and rows(out)[reply['paraId']] == (para3, '0')
    assert rows(out)[para3] == (None, '0') and rows(out)[para5] == (None, '1') and by[cid(2)]['resolved'] is True
    assert commented(out, reply['wordId']) == commented(out, '3') == 'שלום'
    assert len(rows(out)) == len(root(out, 'word/commentsIds.xml')) == 4
    assert {e.get(W15 + 'author') for e in root(out, 'word/people.xml')} == {'Revision (Claude)', 'Logic (Claude)'}


def test_existing_threads_ids_and_people_are_merged_not_replaced(tmp_path):
    src = build(tmp_path / 'a.docx', [para(marked(3, 'שלום'), marked(4, ' עולם'))], parts=with_comments(
        '<w:comments {}>{}{}</w:comments>'.format(NS, old_comment(3, 'למה?', '0000AAAA'), old_comment(4, 'ככה', '0000BBBB', 'Dana')),
        extended='<w15:commentEx w15:paraId="0000AAAA" w15:done="1"/>'
                 '<w15:commentEx w15:paraId="0000BBBB" w15:paraIdParent="0000AAAA" w15:done="1"/>',
        ids='<w16cid:commentId w16cid:paraId="0000AAAA" w16cid:durableId="11111111"/>'
            '<w16cid:commentId w16cid:paraId="0000BBBB" w16cid:durableId="22222222"/>',
        people='<w15:person w15:author="Yotam"><w15:presenceInfo w15:providerId="None" w15:userId="Yotam"/></w15:person>'))
    # the reply names the second comment, by paraId; Word threads have one level, so it joins the first one's thread
    result, out = apply(src, plan(
        replies=[dict(id=cid(1), author='Revision (Claude)', wordId='999', paraId='0000bbbb', body='תוקן')],
        resolved=[dict(id=cid(1), wordId='3', paraId='0000AAAA', resolved=False)]))
    entry = result['written'][0]
    assert (entry['wordId'], entry['paraId'], entry['resolved']) == ('3', '0000AAAA', False)
    new = entry['replies'][0]['paraId']
    assert rows(out) == {'0000AAAA': (None, '0'), '0000BBBB': ('0000AAAA', '0'), new: ('0000AAAA', '0')}
    ids = root(out, 'word/commentsIds.xml')
    assert [e.get(CID + 'durableId') for e in ids][:2] == ['11111111', '22222222'] and len(ids) == 3
    assert [e.get(W15 + 'author') for e in root(out, 'word/people.xml')] == ['Yotam', 'Revision (Claude)']
    assert names(out) == names(src)


def test_a_second_round_on_our_own_output(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('הילדה הלך הביתה'), REF.format(1))])
    one, first = apply(src, plan(suggestions=[sug(1, 0, 'הלך', 'הלכה לאט')], comments=[com(1, 0, 'הלך')]))
    entry = one['written'][0]
    two, second = apply(first, plan(
        suggestions=[sug(2, 0, 'לאט', 'מהר')], comments=[com(2, 0, 'הלכה לאט הביתה')],
        replies=[dict(id=cid(1), author='Revision (Claude)', wordId=entry['wordId'], paraId=entry['paraId'], body='טופל')],
        resolved=[dict(id=cid(1), wordId=entry['wordId'], paraId=entry['paraId'], resolved=True)]), tmp_path / 'two.docx')
    assert texts(root(second)) == ['הילדה הלכה מהר הביתה[1]']
    assert texts(reject_ours(root(second), revision_ids(two))) == texts(root(first))
    assert texts(root(second), 'reject') == texts(root(src))
    assert len(root(second, 'word/comments.xml')) == 3
    assert {w['id']: w['resolved'] for w in two['written']} == {cid(1): True, cid(2): False}


# ---------------------------------------------------------------- refusing

def command(*args, data=None):
    done = subprocess.run([sys.executable, str(SCRIPT)] + [str(a) for a in args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          input=None if data is None else json.dumps(data).encode('utf-8'))
    result = json.loads(done.stdout.decode('utf-8'))
    valid('applyResult', result)
    return done.returncode, result


@pytest.mark.parametrize('owner', ['~$ticle-one.docx', '~$article-one.docx', '~$t.docx'])
def test_a_file_open_in_word_is_refused(tmp_path, owner):
    src = build(tmp_path / 'article-one.docx', [para(run('שלום'))])
    (tmp_path / owner).write_bytes(b'x')
    code, result = command('apply', src, '-', tmp_path / 'out.docx', data=plan(comments=[com(1, 0, 'שלום')]))
    if owner == '~$t.docx':  # belongs to another document
        assert code == 0
        (tmp_path / '~$out2.docx').write_bytes(b'x')
        code, result = command('apply', src, '-', tmp_path / 'out2.docx', data=plan(comments=[com(1, 0, 'שלום')]))
        assert not (tmp_path / 'out2.docx').exists()
    else:
        assert not (tmp_path / 'out.docx').exists()
    assert code == 3 and result['wrote'] is False and 'open in Word' in result['error']


def test_an_existing_file_is_never_written_over(tmp_path):
    src = build(tmp_path / 'a.docx', [para(run('שלום'))])
    (tmp_path / 'out.docx').write_bytes(b'mine')
    data = plan(comments=[com(1, 0, 'שלום')])
    for target in (tmp_path / 'out.docx', src):
        kept = Path(target).read_bytes()
        code, result = command('apply', src, '-', target, data=data)
        assert code == 4 and result['wrote'] is False and Path(target).read_bytes() == kept


def test_a_file_that_appears_during_the_work_is_not_written_over(tmp_path, monkeypatch):
    src, out = build(tmp_path / 'a.docx', [para(run('שלום'))]), tmp_path / 'out.docx'
    real = review.Apply.check
    monkeypatch.setattr(review.Apply, 'check', lambda self, tmp: (real(self, tmp), out.write_bytes(b'theirs')))
    with pytest.raises(review.dc.Refused) as caught:
        review.apply(src, plan(comments=[com(1, 0, 'שלום')]), str(out))
    assert caught.value.code == 4 and out.read_bytes() == b'theirs'
    assert sorted(p.name for p in tmp_path.iterdir()) == ['a.docx', 'out.docx']


def test_nothing_is_written_when_rejecting_does_not_give_the_original(tmp_path, monkeypatch):
    src = build(tmp_path / 'a.docx', [para(run('שלום עולם'), REF.format(1)), para(run('עוד'))])
    real = review.dc.apply_edits

    def careless(p, edits, ids, date):
        ref = next(p.iter(W + 'footnoteReference'))
        ref.getparent().getparent().remove(ref.getparent())  # what the older builder did to note marks
        return real(p, edits, ids, date)
    monkeypatch.setattr(review.dc, 'apply_edits', careless)
    with pytest.raises(review.dc.Refused) as caught:
        review.apply(src, plan(suggestions=[sug(1, 0, 'עולם', 'חבר')]), str(tmp_path / 'out.docx'))
    assert caught.value.code == 1 and [p.name for p in tmp_path.iterdir()] == ['a.docx']


def test_unsafe_or_damaged_files_and_bad_input_are_refused(tmp_path):
    good = build(tmp_path / 'a.docx', [para(run('שלום'))])
    data = plan(comments=[com(1, 0, 'שלום')])
    bomb = tmp_path / 'dtd.docx'
    with zipfile.ZipFile(good) as z, zipfile.ZipFile(str(bomb), 'w') as out:
        for name in z.namelist():
            body = z.read(name)
            if name == 'word/footnotes.xml':
                body = body.replace(b'?>\n', b'?>\n<!DOCTYPE x [<!ENTITY a "b">]>', 1)
            out.writestr(name, body)
    (tmp_path / 'text.docx').write_bytes(b'not a zip')
    for src, sent in ((bomb, data), (tmp_path / 'text.docx', data), (tmp_path / 'none.docx', data),
                      (good, dict(data, v=2)), (good, plan(comments=[com(1, -1, 'שלום')])),
                      (good, plan(comments=[com(1, 0, 'שלום', occurence=1)]))):
        code, result = command('apply', src, '-', tmp_path / 'out.docx', data=sent)
        assert code == 2 and result['error'] and not (tmp_path / 'out.docx').exists()


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-16'])
@pytest.mark.parametrize('part', ['word/document.xml', 'word/footnotes.xml'])
def test_a_doctype_is_refused_before_any_tree_is_built(tmp_path, monkeypatch, encoding, part):
    good, bad = build(tmp_path / 'a.docx', [para(run('שלום'))]), str(tmp_path / 'bad.docx')
    entities = '<!ENTITY e0 "ha">' + ''.join('<!ENTITY e{} "{}">'.format(n, '&e{};'.format(n - 1) * 10) for n in range(1, 12))
    with zipfile.ZipFile(good) as z, zipfile.ZipFile(bad, 'w') as out:
        for name in z.namelist():
            body = z.read(name)
            if name == part:
                text = body.decode('utf-8').replace('UTF-8', encoding.upper())
                text = text.replace('?>\n', '?>\n<!DOCTYPE w [{}]>'.format(entities), 1).replace('</w:t>', '&e11;</w:t>', 1)
                body = text.encode(encoding)
            out.writestr(name, body)
    built = []
    real = review.dc.etree.fromstring
    monkeypatch.setattr(review.dc.etree, 'fromstring', lambda data, *a: (built.append(bytes(data)), real(data, *a))[1])
    with pytest.raises(review.dc.Refused) as caught:
        review.apply(bad, plan(comments=[com(1, 0, 'שלום')]), str(tmp_path / 'out.docx'))
    assert caught.value.code == 2 and 'DTD in "{}"'.format(part) in str(caught.value)
    assert not [x for x in built if 'DOCTYPE'.encode(encoding)[-14:] in x]
    assert sorted(p.name for p in tmp_path.iterdir()) == ['a.docx', 'bad.docx']


@pytest.mark.parametrize('limit', ['MAX_XML_BYTES', 'MAX_TOTAL_BYTES'])
def test_a_file_that_unpacks_to_too_much_is_refused(tmp_path, monkeypatch, limit):
    src = build(tmp_path / 'a.docx', [para(run('א' * 5000))])
    monkeypatch.setattr(review.dc, limit, 4000)
    with pytest.raises(review.dc.Refused) as caught:
        review.apply(src, plan(comments=[com(1, 0, 'א', occurrence=1)]), str(tmp_path / 'out.docx'))
    assert caught.value.code == 2 and 'larger' in str(caught.value) and [p.name for p in tmp_path.iterdir()] == ['a.docx']


def test_a_large_hebrew_document_still_works(tmp_path):
    line = 'הגן בסיפור הוא מקום סגור והחומה שומרת עליו מפני הרחוב. ' * 40
    src = build(tmp_path / 'a.docx', [para(run(line, '<w:rtl/>'), REF.format(1))] * 3000 + [para(run('סוף דבר'))])
    assert len(etree.tostring(root(src), encoding='utf-8')) > 10 * 1024 * 1024
    result, out = apply(src, plan(suggestions=[sug(1, 3000, 'סוף', 'סיום')]))
    assert result['wrote'] and texts(root(out))[-1] == 'סיום דבר'


# ---------------------------------------------------------------- the round trip, on many documents

WORDS = st.text(alphabet='אבגד. ,a', min_size=1, max_size=9)
PROPS = st.sampled_from(['', '<w:b/>', '<w:rtl/>', '<w:rPr/>'.replace('<w:rPr/>', '<w:i/><w:rtl/>')])


@st.composite
def bits(draw):
    kind = draw(st.sampled_from(['run'] * 5 + ['mark', 'mixed', 'ins', 'del', 'tab', 'link', 'bookmark', 'draw']))
    text, props = draw(WORDS), draw(PROPS)
    return {
        'run': run(text, props), 'mark': REF.format(1), 'tab': '<w:r><w:tab/></w:r>',
        'mixed': '<w:r>{}<w:footnoteReference w:id="1"/>{}<w:br/>{}</w:r>'.format(t(text), t(text[::-1]), t('סוף')),
        'ins': '<w:ins w:id="60" {}>{}{}</w:ins>'.format(OTHER, run(text, props), run(text[::-1])),
        'del': '<w:del w:id="61" {}><w:r><w:delText>{}</w:delText></w:r></w:del>'.format(OTHER, text),
        'link': '<w:hyperlink w:anchor="b">{}</w:hyperlink>'.format(run(text)),
        'bookmark': '<w:bookmarkStart w:id="70" w:name="b"/><w:bookmarkEnd w:id="70"/>', 'draw': '<w:r><w:drawing/></w:r>',
    }[kind]


@settings(max_examples=250, deadline=None, database=None, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(data=st.data())
def test_round_trip_on_any_document(tmp_path, data):
    paragraphs = data.draw(st.lists(st.lists(bits(), max_size=6).map(lambda b: para(*b)), min_size=1, max_size=3))
    folder = tmp_path / str(len(list(tmp_path.iterdir())))
    folder.mkdir()
    src = build(folder / 'a.docx', paragraphs)
    dumped = [json.loads(x) for x in review.dump(src).splitlines()]
    suggestions, comments = [], []
    for n in range(data.draw(st.integers(1, 5))):
        line = data.draw(st.sampled_from([x for x in dumped if x['text']]))
        a = data.draw(st.integers(0, len(line['text']) - 1))
        quote = line['text'][a:data.draw(st.integers(a + 1, len(line['text'])))]
        found = [i for i in range(len(line['text'])) if line['text'].startswith(quote, i)]
        spot = dict(part=line['part'], occurrence=found.index(a) + 1)
        if data.draw(st.booleans()):
            suggestions.append(sug(n, line['p'], quote, data.draw(st.one_of(WORDS, st.just(''), st.just(quote + ' א'))), **spot))
        if data.draw(st.booleans()):
            comments.append(com(n, line['p'], quote, **spot))
    result, out = apply(src, plan(suggestions=suggestions, comments=comments))
    if not result['wrote']:
        return
    before, after = root(src), root(out)
    assert texts(reject_ours(after, revision_ids(result))) == texts(before)
    assert texts(after, 'reject') == texts(before, 'reject')
    marks = lambda tree: [re.findall(r'\[1\]', x) for x in texts(tree)]
    assert marks(after) == marks(before)
    failed = {s['id'] for s in result['skipped'] if s['what'] == 'suggestion'}
    for s in suggestions:
        if s['id'] not in failed and len(suggestions) == 1:
            line = next(x for x in dumped if (x['part'], x['p']) == (s['part'], s['p']))['text']
            at = [i for i in range(len(line)) if line.startswith(s['quote'], i)][s['occurrence'] - 1]
            now = json.loads(review.dump(out).splitlines()[s['p']])['text']
            assert now == line[:at] + s['replacement'] + line[at + len(s['quote']):]
    for el in after.iter(W + 'commentRangeStart', W + 'commentRangeEnd', W + 'commentReference'):
        assert not [x for x in el.iterancestors() if x.tag in (W + 'ins', W + 'del')]
    new = [e.get(W + 'id') for e in after.iter(W + 'ins', W + 'del') if int(e.get(W + 'id')) > 70]
    assert len(new) == len(set(new))
    order = [(e.tag, e.get(W + 'id')) for e in after.iter(W + 'commentRangeStart', W + 'commentRangeEnd')]
    for w in result['written']:
        if w['wordId']:
            assert order.index((W + 'commentRangeStart', w['wordId'])) < order.index((W + 'commentRangeEnd', w['wordId']))
