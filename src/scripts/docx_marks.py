#!/usr/bin/env python3
"""Where the footnote marks (and pictures and equations) sit in each body paragraph of a Word file.

    docx_marks.py ARTICLE.docx    one JSON line per paragraph that has any: {"p": 3, "marks": [17, 40]}

Offsets are into the paragraph text that ``docx_review.py dump`` prints, so that a suggestion can be kept
from spanning a mark. Reads only.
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
        marks = dc.fixed_places(paragraph)
        if marks:
            sys.stdout.write(json.dumps({'p': n, 'marks': marks}) + '\n')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
