"""docx_review.py read: threads, replies, resolved marks and what the author did with each suggestion.

The documents are built from invented text, and Word's own rewriting of a saved file is imitated here.
"""
import os
import struct
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_docx_review import build, com, para, plan, run  # noqa: E402

import docx_comments as dc  # noqa: E402  (test_docx_review put the script folders on the path)
import docx_review as review  # noqa: E402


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
