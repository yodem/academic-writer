"""After drafting, no step rewrites the article: its changes are suggestions on the Word file.

Runs the real program (bundled from src/cli) on an invented Hebrew draft with footnotes. Only the model call of
`aw synthesize` is replaced. Needs node and `cd src/cli && npm ci`.
"""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess
import sys
import zipfile

import pytest
from lxml import etree

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import _awbuild  # noqa: E402

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
FIRST = 'הסופר שלח את המכתב בחורף.[^a] התשובה בוששה לבוא.'
SECOND = 'הארכיון שמר את הטיוטה,, אך איש לא קרא בה.[^b]'
DRAFT = '{}\n\n{}\n\n[^a]: ראו לוי, אגרות, עמ\' 7.\n[^b]: כהן, הארכיון, עמ\' 3.\n'.format(FIRST, SECOND).encode('utf-8')

HARNESS = """
import { synthesizeAll, __stubs } from %(synthesize)s;
import { setPathArguments } from %(paths)s;
setPathArguments(process.argv.slice(2));
__stubs({ gen: async () => [{ unitId: 'u1', paragraphIndex: 0, before: %(first)s, after: %(after)s, reason: 'מעבר' }] });
await synthesizeAll({ runId: 'w1' });
"""


def texts(docx: pathlib.Path, mode: str) -> list:
    """Each paragraph with every tracked change undone ('reject') or made ('accept'); a footnote mark is ^."""
    root = etree.fromstring(zipfile.ZipFile(docx).read('word/document.xml'))
    drop = W + ('ins' if mode == 'reject' else 'del')
    out = []
    for p in root.iter(W + 'p'):
        out.append(''.join('^' if el.tag == W + 'footnoteReference' else (el.text or '')
                           for el in p.iter(W + 't', W + 'delText', W + 'footnoteReference')
                           if not any(a.tag == drop for a in el.iterancestors())))
    return out


@pytest.fixture(scope='module')
def built(tmp_path_factory):
    dest = tmp_path_factory.mktemp('aw')
    aw = _awbuild.bundle_aw(dest)
    # aw looks for its scripts beside its own folder
    shutil.copytree(_awbuild.ROOT / 'src' / 'scripts', dest / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
    entry = dest / 'synth.ts'
    entry.write_text(HARNESS % {
        'synthesize': json.dumps(str(_awbuild.CLI / 'src' / 'synthesize.ts')),
        'paths': json.dumps(str(_awbuild.CLI / 'src' / 'paths.ts')),
        'first': json.dumps(FIRST),
        'after': json.dumps(FIRST.replace('התשובה בוששה', 'ואולם התשובה בוששה')),
    }, encoding='utf-8')
    synth = dest / 'synth.mjs'
    script = _awbuild._BUILD_SCRIPT % {
        'esbuild': json.dumps(_awbuild.esbuild_entry().as_uri()), 'entry': json.dumps(str(entry)),
        'outfile': json.dumps(str(synth)), 'banner': json.dumps(_awbuild.BANNER)}
    done = subprocess.run(['node', '--input-type=module', '-e', script], cwd=_awbuild.CLI, capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stderr
    return aw, synth


def test_from_drafts_to_edits_every_change_is_a_suggestion(built, tmp_path):
    aw, synth = built
    project = tmp_path / 'proj'
    drafts = project / '.academic-helper' / 'drafts'
    drafts.mkdir(parents=True)
    (project / 'articles').mkdir()
    draft = drafts / 'u1.md'
    draft.write_bytes(DRAFT)
    outline = project / '.academic-helper' / 'outline.json'
    outline.write_text(json.dumps({'title': 'אגרות', 'units': [{'id': 'u1'}]}), encoding='utf-8')
    env = _awbuild.clean_env()
    where = ['--project-dir', str(project), '--data-dir', str(tmp_path / 'data')]

    def run(*args, code=0):
        done = subprocess.run(['node', str(aw), *where, *args], env=env, capture_output=True, encoding='utf-8', timeout=180)
        assert done.returncode == code, done.stderr
        return done.stdout

    done = subprocess.run(['node', str(synth), *where], env=env, capture_output=True, encoding='utf-8', timeout=120)
    assert done.returncode == 0, done.stderr
    assert draft.read_bytes() == DRAFT

    word = project / 'articles' / 'letters.docx'
    docx_args = ('docx', '--outline', str(outline), '--run', 'w1', '--out', str(word))
    run(*docx_args)
    original = word.read_bytes()
    finished = json.loads(run('suggest', 'finish', '--article', str(word), '--run', 'w1'))
    review = project / finished['word']
    assert review.name == 'letters.review-1.docx' and finished['notApplied'] == []
    assert word.read_bytes() == original and draft.read_bytes() == DRAFT
    assert texts(review, 'reject') == texts(word, 'reject')
    accepted = '\n'.join(texts(review, 'accept'))
    assert 'ואולם התשובה בוששה' in accepted and 'את הטיוטה, אך' in accepted

    # an edit of the current Word file is suggestions too, and the file is left as it was
    old = project / 'edit-old.md'
    assert json.loads(run('suggest', 'text', '--article', str(word), '--out', str(old)))['word'] == 'articles/letters.review-1.docx'
    new = project / 'edit-new.md'
    new.write_text(old.read_text(encoding='utf-8').replace('איש לא קרא בה', 'איש לא עיין בה'), encoding='utf-8')
    why = project / 'why.txt'
    why.write_text('מילה מדויקת יותר', encoding='utf-8')
    current = review.read_bytes()
    edited = json.loads(run('suggest', 'compare', '--article', str(word), '--old', str(old), '--new', str(new), '--instruction-file', str(why)))
    second = project / edited['word']
    assert second.name == 'letters.review-2.docx' and edited['suggestions'] == 1
    assert review.read_bytes() == current
    assert texts(second, 'reject') == texts(word, 'reject')
    assert 'איש לא עיין בה' in '\n'.join(texts(second, 'accept'))

    # finishing again never takes a used name
    remade = json.loads(run(*docx_args).splitlines()[-1])  # generate-docx.py prints first
    assert pathlib.Path(remade['docx']).name == 'letters-2.docx'
    assert word.read_bytes() == original

    # a Word file that is open is left alone
    (second.parent / ('~$' + second.name)).write_bytes(b'x')
    run('suggest', 'compare', '--article', str(word), '--old', str(old), '--new', str(new), '--instruction-file', str(why), code=3)
