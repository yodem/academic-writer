#!/usr/bin/env python3
"""Where the footnote marks (and pictures and equations) sit in each body paragraph of a Word file.

    docx_marks.py ARTICLE.docx    one JSON line per paragraph that has any:
                                  {"p": 3, "marks": [17, 40], "notes": ["footnote:2", null]}

Offsets are into the paragraph text that ``docx_review.py dump`` prints, so that a suggestion can be kept
from spanning a mark. They count UTF-16 units, as JavaScript does, because `aw suggest` cuts its strings with them.
``notes`` names the note of each mark, null for a picture or an equation. Reads only.
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lib'))
import docx_comments as dc  # noqa: E402
import docx_review  # noqa: E402


def main(argv):
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        article = docx_review.Article(dc.Package(argv[0]))
    except dc.Refused as problem:
        print(problem, file=sys.stderr)
        return problem.code
    for n, paragraph in enumerate(article.parts['body']):
        marks = dc.fixed_marks(paragraph)
        if marks:
            text = dc.text_of(paragraph)
            sys.stdout.write(json.dumps({'p': n, 'marks': [len(text[:at].encode('utf-16-le')) // 2 for at, _ in marks],
                                         'notes': [name for _, name in marks]}) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
