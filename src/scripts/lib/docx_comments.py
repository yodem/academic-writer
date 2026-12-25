"""Word comments and tracked suggestions at the XML level (lxml, Python 3.9).

Used by ``docx_review.py``. It knows how to:

* open a .docx as a set of parts, refuse unsafe or damaged files, and write a new copy that keeps
  every untouched part byte for byte, in the same order;
* read a paragraph as plain text with every tracked change accepted, and map text offsets to runs;
* split runs at exact offsets, so a quote may cross runs and nothing else in the run is lost;
* mark text as deleted or inserted, also inside somebody else's insertion;
* add comments, replies and resolved marks, merging into the comment parts the file already has;
* find where each comment sits, and read a paragraph with chosen tracked changes still marked;
* undo its own changes and compare the result with the original.

Relationship and content types come from Microsoft's Open XML SDK (data/parts/*.json) and [MS-DOCX].
"""
from __future__ import annotations

import copy
import hashlib
import os
import posixpath
import re
import tempfile
import zipfile
import zlib
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple
from xml.parsers import expat

from lxml import etree

W_NS = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
W14_NS = 'http://schemas.microsoft.com/office/word/2010/wordml'
W15_NS = 'http://schemas.microsoft.com/office/word/2012/wordml'
CID_NS = 'http://schemas.microsoft.com/office/word/2016/wordml/cid'
MC_NS = 'http://schemas.openxmlformats.org/markup-compatibility/2006'
M_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/math'
CT_NS = 'http://schemas.openxmlformats.org/package/2006/content-types'
REL_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'
W, W14, W15, CID, MC = ('{%s}' % n for n in (W_NS, W14_NS, W15_NS, CID_NS, MC_NS))
SPACE = '{http://www.w3.org/XML/1998/namespace}space'

OFFICE_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
WORD_TYPE = 'application/vnd.openxmlformats-officedocument.wordprocessingml.'
# kind -> (file name, relationship type, content type)
PARTS = {
    'comments': ('comments.xml', OFFICE_REL + 'comments', WORD_TYPE + 'comments+xml'),
    'extended': ('commentsExtended.xml', 'http://schemas.microsoft.com/office/2011/relationships/commentsExtended',
                 WORD_TYPE + 'commentsExtended+xml'),
    'ids': ('commentsIds.xml', 'http://schemas.microsoft.com/office/2016/09/relationships/commentsIds',
            WORD_TYPE + 'commentsIds+xml'),
    'people': ('people.xml', 'http://schemas.microsoft.com/office/2011/relationships/people',
               WORD_TYPE + 'people+xml'),
    'footnote': ('footnotes.xml', OFFICE_REL + 'footnotes', WORD_TYPE + 'footnotes+xml'),
    'endnote': ('endnotes.xml', OFFICE_REL + 'endnotes', WORD_TYPE + 'endnotes+xml'),
    'styles': ('styles.xml', OFFICE_REL + 'styles', WORD_TYPE + 'styles+xml'),
}

R, T, P = W + 'r', W + 't', W + 'p'
REVISIONS = (W + 'ins', W + 'del', W + 'moveFrom', W + 'moveTo')
GONE = (W + 'del', W + 'moveFrom')
LETTERS = {W + 'tab': '\t', W + 'cr': '\n', W + 'noBreakHyphen': '\u2011', W + 'softHyphen': '\u00ad'}
NOTE_REFS = {W + 'footnoteReference': 'footnote', W + 'endnoteReference': 'endnote'}
# things in the text that take no letters but that the reader sees: an edit never moves or removes them
FIXED = set(NOTE_REFS) | {W + 'drawing', W + 'pict', W + 'object', W + 'ptab', MC + 'AlternateContent'}
MATH = ('{%s}oMath' % M_NS, '{%s}oMathPara' % M_NS)
HEBREW = re.compile('[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]')
_LATIN = 'A-Za-z\u00c0-\u024f'
# Latin words, with a name in brackets after them: "Grammar (Claude)"
LATIN = re.compile("([{0}](?:[{0}0-9 .,'\u2019-]*[{0}0-9])?(?: \\([{0}][{0}0-9 .-]*\\))?)".format(_LATIN))
# characters XML cannot hold
NOT_XML = re.compile('[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]')
MAX_ID = 2 ** 31 - 1
# safety limits on what a file unpacks to, far above any real book
MAX_XML_BYTES = 100 * 1024 * 1024  # one XML part
MAX_TOTAL_BYTES = 500 * 1024 * 1024  # all parts, pictures included
CHUNK = 64 * 1024


class Refused(Exception):
    """A problem to tell the author about in plain words; ``code`` is the exit code."""

    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- the file

TOO_LARGE = 'The Word file is far larger inside than any real document, so it was not opened.'


class _Doctype(Exception):
    pass


class _PrologDone(Exception):
    pass


def refuse_doctype(data: bytes, name: str) -> None:
    """Refuse a part with a DTD. Reads only what comes before the first element, in any encoding; builds nothing."""
    def doctype(*_: Any) -> None:
        raise _Doctype

    def element(*_: Any) -> None:
        raise _PrologDone

    reader = expat.ParserCreate()
    reader.StartDoctypeDeclHandler = doctype
    reader.StartElementHandler = element
    try:
        reader.Parse(data, True)
    except _PrologDone:
        return
    except _Doctype:
        raise Refused('The Word file holds something Word never writes (a DTD in "{}"), so it was not opened.'.format(name))
    except (expat.ExpatError, ValueError, LookupError):
        pass
    raise _damaged(name)


def _damaged(name: str) -> Refused:
    return Refused('The Word file looks damaged: its part "{}" cannot be read. '
                   'Open it in Word, save it again and retry.'.format(name))


def parse(data: bytes, name: str) -> Any:
    if len(data) > MAX_XML_BYTES:
        raise Refused(TOO_LARGE)
    refuse_doctype(data, name)
    # huge_tree only lifts the parser's own limits (long texts); the size limit and the DTD check came first
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=True)
    try:
        return etree.fromstring(data, parser)
    except etree.XMLSyntaxError:
        raise _damaged(name)


def sha256_of(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as fh:
        for block in iter(lambda: fh.read(CHUNK), b''):
            digest.update(block)
    return digest.hexdigest()


def unpack(zf: zipfile.ZipFile) -> Dict[str, bytes]:
    """Every member of the zip, counted as it comes out: the sizes the file states are not trusted."""
    infos = zf.infolist()
    if any(i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for i in infos):
        raise Refused('The Word file is packed in a way Word never uses, so it was not opened.')
    out: Dict[str, bytes] = {}
    total = 0
    for info in infos:
        limit = MAX_XML_BYTES if info.filename.lower().endswith(('.xml', '.rels')) else MAX_TOTAL_BYTES
        # zipfile cuts a member at its stated size; raised here, so what is really inside is seen and counted
        unbounded = copy.copy(info)
        unbounded.file_size = 1 << 62
        blocks, size = [], 0
        with zf.open(unbounded) as fh:
            for block in iter(lambda: fh.read(CHUNK), b''):
                size += len(block)
                total += len(block)
                if size > limit or total > MAX_TOTAL_BYTES:
                    raise Refused(TOO_LARGE)
                blocks.append(block)
        if size != info.file_size:
            raise _damaged(info.filename)
        out[info.filename] = b''.join(blocks)
    return out


def serialize(root: Any) -> bytes:
    return etree.tostring(root.getroottree(), xml_declaration=True, encoding='UTF-8', standalone=True)


class Package:
    """The parts of one .docx. Only parts named in ``changed`` are written anew."""

    def __init__(self, path: str):
        try:
            with zipfile.ZipFile(path) as zf:
                self.infos = zf.infolist()
                self.data = unpack(zf)
        except FileNotFoundError:
            raise Refused('The Word file was not found: {}'.format(path))
        except PermissionError:
            raise Refused('The Word file cannot be read. If it is open in Word, close it and try again.', 3)
        except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, OSError, EOFError):
            raise Refused('This is not a Word file that can be read (.docx, without a password).')
        if len(self.data) != len(self.infos):
            raise Refused('The Word file looks damaged: it holds the same part twice.')
        self.changed: Set[str] = set()
        self.roots: Dict[str, Any] = {}
        for name in self.data:
            if name.lower().endswith(('.xml', '.rels')):
                self.roots[name] = parse(self.data[name], name)
        main = self._targets('_rels/.rels', '').get(OFFICE_REL + 'officeDocument')
        if '[Content_Types].xml' not in self.roots or main not in self.roots \
                or self.roots[main].tag != W + 'document' or self.roots[main].find(W + 'body') is None:
            raise Refused('This is not a Word document this tool can read. '
                          'In Word, save it as an ordinary "Word Document (.docx)" and retry.')
        self.main: str = main
        self.folder = posixpath.dirname(main)
        self.rels = posixpath.join(self.folder, '_rels', posixpath.basename(main) + '.rels')
        targets = self._targets(self.rels, self.folder)
        self.parts = {kind: targets[rel] for kind, (_, rel, _) in PARTS.items()
                      if targets.get(rel) in self.roots}

    def _targets(self, rels: str, folder: str) -> Dict[str, str]:
        out: Dict[str, str] = {}
        if rels in self.roots:
            for r in self.roots[rels].iter('{%s}Relationship' % REL_NS):
                if r.get('TargetMode') != 'External':
                    target = r.get('Target', '')
                    path = target.lstrip('/') if target.startswith('/') else posixpath.join(folder, target)
                    out.setdefault(r.get('Type', ''), posixpath.normpath(path))
        return out

    def root(self, kind: str) -> Any:
        """Parsed root of 'body' or of a kind in PARTS; None when the file has no such part."""
        if kind == 'body':
            return self.roots[self.main]
        return self.roots.get(self.parts.get(kind, ''))

    def name(self, kind: str) -> str:
        return self.main if kind == 'body' else self.parts[kind]

    def replace(self, kind: str, root: Any) -> None:
        name = self.name(kind)
        self.roots[name] = root
        self.changed.add(name)

    def add(self, kind: str, root: Any) -> None:
        """A new part, with its content type and its relationship."""
        file, rel, ctype = PARTS[kind]
        stem, n = file[:-4], 1
        name = posixpath.join(self.folder, file)
        taken = {k.lower() for k in self.data}
        while name.lower() in taken:
            n += 1
            name = posixpath.join(self.folder, '{}{}.xml'.format(stem, n))
        types = self.roots['[Content_Types].xml']
        etree.SubElement(types, '{%s}Override' % CT_NS, PartName='/' + name, ContentType=ctype)
        if self.rels not in self.roots:
            self.roots[self.rels] = etree.Element('{%s}Relationships' % REL_NS, nsmap={None: REL_NS})
            self.data[self.rels] = b''
        rels = self.roots[self.rels]
        used, k = {r.get('Id') for r in rels}, 1
        while 'rId{}'.format(k) in used:
            k += 1
        etree.SubElement(rels, '{%s}Relationship' % REL_NS, Id='rId{}'.format(k), Type=rel,
                         Target=posixpath.basename(name))
        self.data[name] = b''
        self.roots[name] = root
        self.parts[kind] = name
        self.changed |= {name, self.rels, '[Content_Types].xml'}

    def write(self, target: Any) -> None:
        """Write the copy: content types first, then the order of the original, new parts last."""
        infos = {i.filename: i for i in self.infos}
        names = sorted(self.data, key=lambda n: n != '[Content_Types].xml')
        with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as out:
            for name in names:
                old = infos.get(name)
                info = zipfile.ZipInfo(name, old.date_time if old else (1980, 1, 1, 0, 0, 0))
                info.compress_type = old.compress_type if old else zipfile.ZIP_DEFLATED
                info.external_attr = old.external_attr if old else 0
                out.writestr(info, serialize(self.roots[name]) if name in self.changed else self.data[name])


def word_owner_file(path: str) -> Optional[str]:
    """The small file Word keeps beside a document while it is open, or None.

    Word writes ``~$`` and the name; from a long name it drops the first one or two letters."""
    folder, name = os.path.split(os.path.abspath(path))
    stem = len(os.path.splitext(name)[0])
    for short in {name, name[max(0, min(2, stem - 6)):]}:
        owner = os.path.join(folder, '~$' + short)
        if os.path.exists(owner):
            return owner
    return None


def refuse_open(path: str) -> None:
    owner = word_owner_file(path)
    if owner:
        raise Refused('The file "{}" is open in Word. Save it, close it and try again. (If it is not open, Word left '
                      'the file "{}" behind; delete that one.)'.format(os.path.basename(path), os.path.basename(owner)), 3)


def refuse_existing(path: str) -> None:
    if os.path.lexists(path):
        raise Refused('There is already a file named "{}". Nothing was written over it; choose another name.'.format(
            os.path.basename(path)), 4)


def _discard(path: str) -> None:
    """Delete a file that is not wanted. One that cannot be deleted never hides why it was not wanted."""
    try:
        os.unlink(path)
    except OSError:
        pass


def write_new(path: str, write: Callable[[Any], None], check: Callable[[str], None], before: Callable[[str], None] = lambda _: None) -> str:
    """Write a file that did not exist: a temporary file in the same folder, checked, then renamed. ``before`` gets its sha256
    just before the new name is taken. Returns the sha256."""
    folder = os.path.dirname(os.path.abspath(path))
    if not os.path.isdir(folder):
        raise Refused('The folder for the new file does not exist: {}'.format(folder))
    try:
        fd, tmp = tempfile.mkstemp(prefix='.aw-review-', suffix='.tmp', dir=folder)
    except OSError:
        raise Refused('The new file cannot be written in this folder: {}'.format(folder))
    try:
        try:
            with os.fdopen(fd, 'wb') as fh:
                write(fh)
            check(tmp)
            digest = sha256_of(tmp)
            refuse_open(path)
            before(digest)
            try:  # claim the name first, so a file that appeared meanwhile is never written over
                claim = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            except FileExistsError:
                refuse_existing(path)
                raise
            mode = os.fstat(claim).st_mode & 0o777
            os.close(claim)
            try:
                os.chmod(tmp, mode)
                os.replace(tmp, path)
            except OSError:
                _discard(path)
                raise
            return digest
        finally:
            _discard(tmp)
    except OSError:
        raise Refused('The new file could not be written: {}'.format(path))


# ---------------------------------------------------------------- reading a paragraph

def above(el: Any, tags: Sequence[str], stop: str = P) -> Optional[Any]:
    """The outermost ancestor of ``el`` with one of ``tags``, not looking past the nearest ``stop``."""
    found, el = None, el.getparent()
    while el is not None and el.tag != stop:
        if el.tag in tags:
            found = el
        el = el.getparent()
    return found


def letters(child: Any) -> Optional[str]:
    """The text one child of a run stands for; None for everything that is not text."""
    if child.tag == T:
        return child.text or ''
    if child.tag == W + 'br':
        return None if child.get(W + 'type') == 'page' else '\n'
    if child.tag == W + 'sym':
        try:
            return chr(int(child.get(W + 'char', ''), 16))
        except ValueError:
            return None
    return LETTERS.get(child.tag)


def pieces(el: Any) -> Iterator[Any]:
    """Runs and equations of a paragraph in reading order, with deleted text and nested paragraphs left out."""
    for child in el:
        if child.tag == R or child.tag in MATH:
            yield child
        elif isinstance(child.tag, str) and child.tag not in GONE and child.tag not in (W + 'pPr', P, MC + 'Fallback'):
            yield from pieces(child)


def run_text(run: Any) -> str:
    return ''.join(letters(c) or '' for c in run) if run.tag == R else ''


def text_of(p: Any) -> str:
    return ''.join(run_text(r) for r in pieces(p))


def spans(p: Any) -> List[Tuple[int, int, Any]]:
    """(start, end, run) of each piece; an equation or a run without text has start == end."""
    out, pos = [], 0
    for r in pieces(p):
        n = len(run_text(r))
        out.append((pos, pos + n, r))
        pos += n
    return out


def fixed_marks(p: Any) -> List[Tuple[int, Optional[str]]]:
    """(offset, 'footnote:3' or None) of the note marks, pictures and equations of a paragraph."""
    out: List[Tuple[int, Optional[str]]] = []
    for start, _, piece in spans(p):
        if piece.tag != R:
            out.append((start, None))
            continue
        for child in piece:
            if child.tag in FIXED:
                out.append((start, '{}:{}'.format(NOTE_REFS[child.tag], child.get(W + 'id')) if child.tag in NOTE_REFS else None))
            start += len(letters(child) or '')
    return out


def fixed_places(p: Any) -> List[int]:
    return [offset for offset, _ in fixed_marks(p)]


def note_marks(p: Any) -> List[Tuple[str, Any]]:
    """('footnote:3', reference element) of each note marked in a body paragraph, in order."""
    return [('{}:{}'.format(NOTE_REFS[c.tag], c.get(W + 'id')), c)
            for r in pieces(p) if r.tag == R for c in r if c.tag in NOTE_REFS]


def notes(root: Any, kind: str) -> List[Tuple[str, Any]]:
    """(id, element) of each real note, separators left out, in file order."""
    return [(el.get(W + 'id'), el) for el in root.findall(W + kind)
            if el.get(W + 'type') not in ('separator', 'continuationSeparator', 'continuationNotice')]


def field_runs(root: Any) -> Set[Any]:
    """Runs whose text Word computes (cross-references, citation managers, contents); links are not counted.

    Word writes such text anew when it updates the field, so an edit there would vanish."""
    out: Set[Any] = set()
    stack: List[List[Any]] = []  # [field code, are we in its result]
    for el in root.iter(W + 'fldChar', W + 'instrText', T, W + 'fldSimple'):
        if el.tag == W + 'fldChar':
            kind = el.get(W + 'fldCharType')
            if kind == 'begin':
                stack.append(['', False])
            elif stack and kind == 'separate':
                stack[-1][1] = True
            elif stack and kind == 'end':
                stack.pop()
        elif el.tag == W + 'instrText':
            if stack:
                stack[-1][0] += el.text or ''
        elif el.tag == W + 'fldSimple':
            if not el.get(W + 'instr', '').strip().upper().startswith('HYPERLINK'):
                out.update(el.iter(R))
        elif any(shown and not code.strip().upper().startswith('HYPERLINK') for code, shown in stack):
            out.add(el.getparent())
    return out


# ---------------------------------------------------------------- splitting runs

def _regroup(run: Any, groups: List[List[Any]]) -> List[Any]:
    """Spread the children of a run over one run per group. The first group stays in ``run`` itself."""
    out, rpr = [run], run.find(W + 'rPr')
    at = run
    for group in groups[1:]:
        new = etree.Element(R, dict(run.attrib))
        if rpr is not None:
            new.append(copy.deepcopy(rpr))
        for child in group:
            new.append(child)
        at.addnext(new)
        at = new
        out.append(new)
    return out


def split_run(run: Any, cuts: Sequence[int]) -> None:
    """Split a run at text offsets inside it. What has no text stays with the text before it."""
    groups: List[List[Any]] = [[]]
    left, pos = sorted(cuts), 0
    for child in [c for c in run if c.tag != W + 'rPr']:
        text = letters(child) or ''
        while left and text and left[0] <= pos:
            groups.append([])
            left.pop(0)
        while left and left[0] < pos + len(text):  # only w:t is longer than one letter
            k = left.pop(0) - pos
            rest = etree.Element(T, dict(child.attrib))
            rest.text = text[k:]
            child.text = text[:k]
            for t in (child, rest):
                t.set(SPACE, 'preserve')
            groups[-1].append(child)
            groups.append([])
            child, text, pos = rest, text[k:], pos + k
        groups[-1].append(child)
        pos += len(text)
    _regroup(run, groups)


def isolate(run: Any) -> None:
    """Split a run so that text and everything else (a note mark, a picture) sit in separate runs."""
    groups: List[List[Any]] = []
    last = None
    for child in [c for c in run if c.tag != W + 'rPr']:
        is_text = letters(child) is not None
        if not groups or is_text != last:
            groups.append([])
        groups[-1].append(child)
        last = is_text
    if len(groups) > 1:
        _regroup(run, groups)


def cut(p: Any, offsets: Sequence[int], edited: Sequence[Tuple[int, int]], ids: Ids) -> None:
    """Make run borders at ``offsets`` and set apart what is not text inside the ``edited`` ranges."""
    for a, b, r in spans(p):
        inner = sorted({o - a for o in offsets if a < o < b})
        if inner:
            split_run(r, inner)
    for a, b, r in spans(p):
        if a < b and any(a < j and b > i for i, j in edited):
            isolate(r)
    seen: Set[str] = set()
    for change in p.iter(W + 'rPrChange'):  # a split run with a tracked format change repeats its number
        if change.get(W + 'id') in seen:
            change.set(W + 'id', ids.new())
        seen.add(change.get(W + 'id'))


# ---------------------------------------------------------------- tracked changes

def trim(old: str, new: str, fixed: Sequence[int]) -> Tuple[int, int, str]:
    """Narrow a replacement to the words that differ: (start, end, new text), offsets in ``old``.

    A note mark, picture or equation (``fixed`` offsets) inside those words stays out of the change
    when the letters on one side of it are the same."""
    a, b = re.findall(r'\s+|\S+', old), re.findall(r'\s+|\S+', new)
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    j = 0
    while j < n - i and a[-1 - j] == b[-1 - j]:
        j += 1
    start, end = len(''.join(a[:i])), len(''.join(a[:len(a) - j]))
    text = ''.join(b[i:len(b) - j])
    for m in sorted(fixed, reverse=True):
        if start < m < end and text.startswith(old[start:m]):
            start, text = m, text[m - start:]
    for m in sorted(fixed):
        if start < m < end and text.endswith(old[m:end]):
            end, text = m, text[:len(text) - (end - m)]
    return start, end, text


class Ids:
    """New numbers above every w:id in every part."""

    def __init__(self, roots: Dict[str, Any]):
        self.last = 0
        for root in roots.values():
            for el in root.iter():
                value = el.get(W + 'id') if isinstance(el.tag, str) else None
                if value and re.fullmatch(r'\d+', value):
                    self.last = max(self.last, int(value))

    def new(self) -> str:
        if self.last >= MAX_ID:
            raise Refused('The numbering inside this Word file is used up. Copy the text into a new Word file and retry.')
        self.last += 1
        return str(self.last)


def _place(node: Any, new: Any, ids: Ids, before: bool = False) -> None:
    """Put a tracked insertion beside ``node``. One sitting straight inside another insertion (of anybody)
    is taken out of it, by splitting that insertion in two as Word does."""
    while node.getparent().tag in REVISIONS:
        outer = node.getparent()
        rest = ([node] + list(node.itersiblings())) if before else list(node.itersiblings())
        kept = [c for c in outer if c not in rest]
        if rest and kept:
            half = etree.Element(outer.tag, dict(outer.attrib))
            half.set(W + 'id', ids.new())
            outer.addnext(half)
            for c in rest:
                half.append(c)
            node = half if before else outer
        else:
            node = outer
    if before:
        node.addprevious(new)
    else:
        node.addnext(new)


def fill(run: Any, text: str) -> None:
    """Text as the children of a run: tabs, line breaks and the two special hyphens become their own elements."""
    names = {'\t': 'tab', '\n': 'br', '\u2011': 'noBreakHyphen', '\u00ad': 'softHyphen'}
    for bit in re.split('([\t\n\u2011\u00ad])', text):
        if bit in names:
            etree.SubElement(run, W + names[bit])
        elif bit:
            t = etree.SubElement(run, T)
            t.text = bit
            t.set(SPACE, 'preserve')


class Edit:
    """One replacement in a paragraph: ``quote`` range and the narrower changed range, as text offsets."""

    def __init__(self, start: int, end: int, first: int, last: int, new: str, author: str):
        self.start, self.end, self.first, self.last, self.new, self.author = start, end, first, last, new, author
        self.ids: List[str] = []


def apply_edits(p: Any, edits: Sequence[Edit], ids: Ids, date: str) -> Tuple[Dict[Any, Any], Dict[Any, Any]]:
    """Write tracked changes into a paragraph already cut at their borders.

    Returns (head, tail): the insertion written right before, or right after, a run."""
    head: Dict[Any, Any] = {}
    tail: Dict[Any, Any] = {}
    runs = spans(p)
    texts = [(a, b, r) for a, b, r in runs if b > a]

    def revision(tag: str, edit: Edit) -> Any:
        el = etree.Element(W + tag)
        for key, value in (('id', ids.new()), ('author', edit.author), ('date', date)):
            el.set(W + key, value)
        edit.ids.append(el.get(W + 'id'))
        return el

    for edit in edits:
        hits = [(a, b, r) for a, b, r in texts if a >= edit.first and b <= edit.last]
        wrap = None
        for _, _, r in hits:
            if wrap is None or r.getprevious() is not wrap:
                wrap = revision('del', edit)
                r.addprevious(wrap)
            wrap.append(r)
            for t in r.iter(T):
                t.tag = W + 'delText'
                t.set(SPACE, 'preserve')
        if not edit.new:
            continue
        ahead = False
        if hits:  # after the deleted text, but before the first note mark inside it
            stops = [a for a, b, r in runs if edit.first < a < edit.last and a == b and
                     (r.tag != R or any(c.tag in FIXED for c in r))]
            run = [r for _, b, r in hits if not stops or b <= stops[0]][-1]
            node = above(run, (W + 'del',))
        else:
            ahead = edit.first == edit.start
            if ahead:
                run = [r for a, _, r in texts if a >= edit.first][0]
            else:
                run = [r for _, b, r in texts if b <= edit.first][-1]
            node = run
            if not ahead:  # words added after a word that carries a note mark go after the mark
                for a, b, r in runs:
                    if a == b == edit.first and r.tag == R and any(c.tag in NOTE_REFS for c in r):
                        node = r
        model = run
        if HEBREW.search(edit.new):
            near = [r for _, _, r in hits] + [run] + [r for _, _, r in texts]
            model = next((r for r in near if r.find(W + 'rPr/' + W + 'rtl') is not None), run)
        ins = revision('ins', edit)
        new = etree.SubElement(ins, R)
        rpr = model.find(W + 'rPr')
        if rpr is not None:
            rpr = copy.deepcopy(rpr)
            for change in rpr.findall(W + 'rPrChange'):
                rpr.remove(change)
            new.append(rpr)
        fill(new, edit.new)
        _place(node, ins, ids, ahead)
        (head if ahead else tail)[run] = ins
    return head, tail


# ---------------------------------------------------------------- where a comment sits

def _marker(tag: str, cid: str) -> Any:
    el = etree.Element(W + tag)
    el.set(W + 'id', cid)
    return el


def _reference(cid: str) -> Any:
    run = etree.Element(R)
    run.append(_marker('commentReference', cid))
    return run


def _is_mark(el: Any) -> bool:
    return el is not None and (el.tag == W + 'commentRangeEnd' or (
        el.tag == R and el.find(W + 'commentReference') is not None and
        all(c.tag in (W + 'rPr', W + 'commentReference') for c in el)))


def _end(node: Any, cid: str) -> None:
    while _is_mark(node.getnext()):
        node = node.getnext()
    end = _marker('commentRangeEnd', cid)
    node.addnext(end)
    end.addnext(_reference(cid))


def outside(el: Any) -> Any:
    """The element itself, or the outermost tracked change around it: comment marks go outside those."""
    found = above(el, REVISIONS)
    return el if found is None else found


def anchor(first: Any, last: Any, cid: str) -> None:
    outside(first).addprevious(_marker('commentRangeStart', cid))
    _end(outside(last), cid)


def anchor_reply(root: Any, parent: str, cid: str) -> bool:
    """Give a reply the same range as the comment it answers; False when that comment marks no place."""
    def find(tag: str) -> Optional[Any]:
        return next((e for e in root.iter(W + tag) if e.get(W + 'id') == parent), None)
    ref = find('commentReference')
    if ref is None or ref.getparent().tag != R:
        return False
    start, end = find('commentRangeStart'), find('commentRangeEnd')
    run = outside(ref.getparent())
    if start is not None and end is not None:
        if outside(start) is start:
            start.addnext(_marker('commentRangeStart', cid))
        else:
            outside(start).addprevious(_marker('commentRangeStart', cid))
        _end(run, cid)
    else:
        run.addnext(_reference(cid))
    return True


# ---------------------------------------------------------------- the comment parts

def with_namespaces(root: Any, extra: Dict[str, str], ignorable: Sequence[str]) -> Any:
    """The same root with more namespaces declared, and those named in ``ignorable`` listed in mc:Ignorable."""
    have = {uri: prefix for prefix, uri in root.nsmap.items() if prefix}
    nsmap = dict(root.nsmap)
    for prefix, uri in extra.items():
        while uri not in have:
            if prefix not in nsmap:
                nsmap[prefix] = uri
                have[uri] = prefix
            prefix += 'x'
    if nsmap != root.nsmap:
        new = etree.Element(root.tag, dict(root.attrib), nsmap=nsmap)
        new.text = root.text
        for child in list(root):
            new.append(child)
        root = new
    listed = root.get(MC + 'Ignorable', '').split()
    missing = [have[uri] for uri in ignorable if have[uri] not in listed]
    if missing:
        root.set(MC + 'Ignorable', ' '.join(listed + missing))
    return root


def comment_text(texts: Sequence[str]) -> str:
    """The lines of a comment as they are written."""
    return '\n'.join(line for text in texts for line in NOT_XML.sub('', text).splitlines())


def comment_paragraphs(texts: Sequence[str]) -> List[Any]:
    """Comment text as Word paragraphs, right to left when it holds Hebrew."""
    out = []
    lines = comment_text(texts).split('\n')
    rtl = any(HEBREW.search(line) for line in lines)
    for n, line in enumerate(lines):
        p = etree.Element(P)
        if rtl:
            etree.SubElement(etree.SubElement(p, W + 'pPr'), W + 'bidi')
        if n == 0:
            etree.SubElement(etree.SubElement(p, R), W + 'annotationRef')
        for k, bit in enumerate(LATIN.split(line) if rtl else [line]):
            if bit:
                r = etree.SubElement(p, R)
                if rtl and k % 2 == 0:
                    etree.SubElement(etree.SubElement(r, W + 'rPr'), W + 'rtl')
                fill(r, bit)
        out.append(p)
    return out


class Comments:
    """The comments of a file: the ones it has, kept as they are, and the ones added."""

    def __init__(self, pkg: Package, seed: str):
        self.pkg, self.seed, self.count = pkg, seed, 0
        self.dirty = False
        self.para_ids: Set[int] = set()
        for root in pkg.roots.values():
            for el in root.iter():
                if isinstance(el.tag, str):
                    for key in (W14 + 'paraId', W15 + 'paraId', CID + 'paraId', CID + 'durableId'):
                        if el.get(key):
                            self.para_ids.add(_hex(el.get(key)))
        root = pkg.root('comments')
        self.root = root if root is not None else etree.Element(
            W + 'comments', nsmap={'w': W_NS, 'w14': W14_NS, 'mc': MC_NS})
        self.root = with_namespaces(self.root, {'w14': W14_NS, 'mc': MC_NS}, [W14_NS])
        extended, ids, people = pkg.root('extended'), pkg.root('ids'), pkg.root('people')
        self.extended = extended if extended is not None else etree.Element(W15 + 'commentsEx', nsmap={'w15': W15_NS})
        self.ids = ids if ids is not None else etree.Element(CID + 'commentsIds', nsmap={'w16cid': CID_NS})
        self.people = people if people is not None else etree.Element(W15 + 'people', nsmap={'w15': W15_NS})
        self.old = self.root.findall(W + 'comment')

    def _number(self) -> str:
        """A paraId or durable id: 8 hex digits, above 0 and below 0x7FFFFFFF, unused in the file."""
        while True:
            self.count += 1
            value = int(hashlib.sha256('{}:{}'.format(self.seed, self.count).encode()).hexdigest()[:8], 16) & MAX_ID
            if 0 < value < MAX_ID and value not in self.para_ids:
                self.para_ids.add(value)
                return '{:08X}'.format(value)

    @staticmethod
    def last_paragraph(comment: Any) -> Any:
        found = comment.findall('.//' + P)
        return found[-1] if found else etree.SubElement(comment, P)

    def para_id(self, comment: Any) -> str:
        """The paraId of a comment, given now when it has none."""
        p = self.last_paragraph(comment)
        if not p.get(W14 + 'paraId'):
            p.set(W14 + 'paraId', self._number())
        return p.get(W14 + 'paraId')

    def row(self, para: str) -> Optional[Any]:
        return next((e for e in self.extended.iter(W15 + 'commentEx') if _hex(e.get(W15 + 'paraId')) == _hex(para)), None)

    def _own_row(self, comment: Any) -> Any:
        para = self.para_id(comment)
        row = self.row(para)
        if row is None:
            row = etree.SubElement(self.extended, W15 + 'commentEx')
            row.set(W15 + 'paraId', para)
            row.set(W15 + 'done', '0')
        return row

    def thread(self, word_id: str, para_id: Optional[str]) -> Optional[Any]:
        """The existing comment that opens the thread of the one named, by paraId first and then by w:id."""
        by_para: Dict[int, Any] = {}
        for c in self.old:
            paragraphs = c.findall('.//' + P)
            if paragraphs and paragraphs[-1].get(W14 + 'paraId'):
                by_para.setdefault(_hex(paragraphs[-1].get(W14 + 'paraId')), c)
        found = by_para.get(_hex(para_id)) if para_id else None
        if found is None:
            found = next((c for c in self.old if c.get(W + 'id') == word_id), None)
        seen: Set[Any] = set()
        while found is not None and found not in seen:
            seen.add(found)
            paragraphs = found.findall('.//' + P)
            own = paragraphs[-1].get(W14 + 'paraId') if paragraphs else None
            row = self.row(own) if own else None
            up = by_para.get(_hex(row.get(W15 + 'paraIdParent'))) if row is not None and row.get(W15 + 'paraIdParent') else None
            if up is None:
                break
            found = up
        return found

    def add(self, cid: str, author: str, date: str, texts: Sequence[str], done: bool = False, parent: Any = None) -> str:
        """Add a comment, or a reply to ``parent``. Returns its paraId."""
        author = NOT_XML.sub('', author)
        comment = etree.SubElement(self.root, W + 'comment')
        initials = ''.join(word[0] for word in re.findall(r'\w+', author))[:3]
        for key, value in (('id', cid), ('author', author), ('date', date), ('initials', initials)):
            comment.set(W + key, value)
        for p in comment_paragraphs(texts):
            p.set(W14 + 'paraId', self._number())
            comment.append(p)
        row = self._own_row(comment)
        if parent is not None:
            row.set(W15 + 'paraIdParent', self.para_id(parent))
            done = self.is_done(parent)
        row.set(W15 + 'done', '1' if done else '0')
        if not any(e.get(W15 + 'author') == author for e in self.people.iter(W15 + 'person')):
            person = etree.SubElement(self.people, W15 + 'person')
            person.set(W15 + 'author', author)
            info = etree.SubElement(person, W15 + 'presenceInfo')
            info.set(W15 + 'providerId', 'None')
            info.set(W15 + 'userId', author)
        self.dirty = True
        return self.para_id(comment)

    def is_done(self, comment: Any) -> bool:
        row = self._own_row(comment)
        return row.get(W15 + 'done') in ('1', 'true', 'on')

    def set_done(self, comment: Any, done: bool) -> None:
        """Mark a thread, its replies included, as resolved or open again."""
        root = self._own_row(comment)
        own = _hex(root.get(W15 + 'paraId'))
        for row in self.extended.iter(W15 + 'commentEx'):
            if row is root or (row.get(W15 + 'paraIdParent') and _hex(row.get(W15 + 'paraIdParent')) == own):
                row.set(W15 + 'done', '1' if done else '0')
        self.dirty = True

    def save(self) -> None:
        if not self.dirty:
            return
        listed = {_hex(e.get(CID + 'paraId')) for e in self.ids.iter(CID + 'commentId')}
        for comment in self.root.findall(W + 'comment'):
            self._own_row(comment)
            para = self.para_id(comment)
            if _hex(para) not in listed:
                row = etree.SubElement(self.ids, CID + 'commentId')
                row.set(CID + 'paraId', para)
                row.set(CID + 'durableId', self._number())
        for kind, root in (('comments', self.root), ('extended', self.extended), ('ids', self.ids), ('people', self.people)):
            if kind not in self.pkg.parts:
                if len(root):
                    self.pkg.add(kind, root)
            elif serialize(root) != serialize(parse(self.pkg.data[self.pkg.parts[kind]], kind)):
                self.pkg.replace(kind, root)


def _hex(value: Optional[str]) -> int:
    try:
        return int(value or '', 16)
    except ValueError:
        return -1


# ---------------------------------------------------------------- reading back

Place = Tuple[int, int]  # paragraph number, offset in its accepted text


def comment_marks(container: Any) -> Dict[str, Dict[str, Place]]:
    """Comment w:id -> where its 'start', 'end' and 'ref' sit, counting the paragraphs of ``container``."""
    number = {p: n for n, p in enumerate(container.iter(P))}
    length: Dict[int, int] = {}
    found: Dict[str, Dict[str, Place]] = {}
    waiting: List[str] = []  # ranges that start between two paragraphs
    last: List[int] = []
    names = {W + 'commentRangeStart': 'start', W + 'commentRangeEnd': 'end', W + 'commentReference': 'ref'}

    def mark(el: Any, at: Optional[int]) -> None:
        cid, what = el.get(W + 'id'), names[el.tag]
        if cid is None:
            return
        if at is None:
            if what == 'start':
                waiting.append(cid)
                return
            if not last:
                return
            at = last[-1]
        found.setdefault(cid, {}).setdefault(what, (at, length.get(at, 0)))

    def walk(el: Any, at: Optional[int], counted: bool) -> None:
        for child in el:
            if not isinstance(child.tag, str) or child.tag in (W + 'pPr', W + 'rPr', MC + 'Fallback'):
                continue
            if child.tag == P:
                n = number[child]
                length[n] = 0
                for cid in waiting:
                    found.setdefault(cid, {}).setdefault('start', (n, 0))
                del waiting[:]
                walk(child, n, True)
                last.append(n)
            elif child.tag in names:
                mark(child, at)
            elif child.tag == R:
                for c in child:
                    if c.tag in names:
                        mark(c, at)
                    elif letters(c) is not None:
                        if counted and at is not None:
                            length[at] += len(letters(c) or '')
                    else:
                        walk(c, at, False)  # a picture or text box: its paragraphs count themselves
            else:
                walk(child, at, counted and child.tag not in GONE and child.tag not in MATH)

    walk(container, None, True)
    return found


Owner = Tuple[str, str]  # author and date of a tracked change
Token = Tuple[str, str, Optional[Owner]]  # letter, '=' plain, '+' inserted or '-' deleted, whose change


def tokens(p: Any, ours: Set[Owner]) -> List[Token]:
    """The letters of a paragraph with the tracked changes of ``ours`` still marked.

    Anybody else's insertions read as plain text and their deletions are left out, as in ``text_of``."""
    out: List[Token] = []

    def walk(el: Any, kind: str, owner: Optional[Owner]) -> None:
        for child in el:
            if child.tag == R:
                for c in child:
                    text = (c.text or '') if c.tag == W + 'delText' else letters(c)
                    out.extend((letter, kind, owner) for letter in text or '')
            elif isinstance(child.tag, str) and child.tag not in (W + 'pPr', W + 'rPr', P, MC + 'Fallback') + MATH:
                key = (child.get(W + 'author', ''), child.get(W + 'date', ''))
                if child.tag in (W + 'ins', W + 'del') and key in ours:
                    walk(child, '+' if child.tag == W + 'ins' else '-', key)
                elif child.tag not in GONE:
                    walk(child, kind, owner)

    walk(p, '=', None)
    return out


# ---------------------------------------------------------------- the round trip

def undo(root: Any, revisions: Set[str], comments: Set[str]) -> None:
    """Reject the tracked changes and drop the comments with these ids, in place."""
    for el in list(root.iter(W + 'ins', W + 'del')):
        if el.get(W + 'id') not in revisions:
            continue
        if el.tag == W + 'del':
            for t in el.iter(W + 'delText'):
                t.tag = T
            for child in list(el):
                el.addprevious(child)
        el.getparent().remove(el)
    for el in list(root.iter(W + 'commentRangeStart', W + 'commentRangeEnd', W + 'commentReference')):
        if el.get(W + 'id') in comments:
            gone = el.getparent() if el.tag == W + 'commentReference' else el
            gone.getparent().remove(gone)


def canonical(root: Any) -> bytes:
    """The document in a form where a split run or a split insertion looks the same as a whole one."""
    def look(el: Any) -> Tuple[Any, ...]:
        rpr = el.find(W + 'rPr') if el.tag == R else None
        return (el.tag, sorted(el.attrib.items()), b'' if rpr is None else etree.tostring(rpr, method='c14n', with_tail=False))

    for change in root.iter(W + 'rPrChange'):
        change.attrib.pop(W + 'id', None)
    stack = [root]
    while stack:
        parent = stack.pop()
        if not isinstance(parent.tag, str):
            continue
        if parent.tag in (T, W + 'delText'):
            parent.set(SPACE, 'preserve')
        elif parent.tag != W + 'instrText' and not (parent.text or '').strip():
            parent.text = None
        prev = prev_look = None
        for child in list(parent):
            if not (child.tail or '').strip():
                child.tail = None
            if child.tag in REVISIONS and len(child):
                child.attrib.pop(W + 'id', None)
            if child.tag not in REVISIONS + (R, T) or (child.tag in REVISIONS and not len(child)):
                prev = None
                continue
            now = (T,) if child.tag == T else look(child)
            if prev is None or now != prev_look:
                prev, prev_look = child, now
            elif child.tag == T:
                prev.text = (prev.text or '') + (child.text or '')
                parent.remove(child)
            else:
                for c in list(child):
                    if c.tag != W + 'rPr':
                        prev.append(c)
                parent.remove(child)
        stack.extend(parent)
    return etree.tostring(root, method='c14n')
