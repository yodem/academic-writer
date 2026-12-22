"""The podcast scripts run under aw-python, which accepts Python 3.9: no newer syntax in any of them.

A worker runs in its engine's own venv, so a worker whose engine needs a newer Python (PINNED.json) is left out.
wcommon, the backends and every other script run in the main process and must stay 3.9-safe.
"""
import ast
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
PINNED = json.loads((PODCAST / "PINNED.json").read_text(encoding="utf-8"))["engines"]


def _min_python(spec):
    m = re.search(r">=\s*3\.(\d+)", spec or "")
    return int(m.group(1)) if m else 0


def main_process_files():
    out = []
    for path in sorted(PODCAST.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        m = re.fullmatch(r"(\w+)_worker\.py", path.name)
        if m and _min_python((PINNED.get(m.group(1)) or {}).get("requires_python")) > 9:
            continue
        out.append(path)
    return out


def test_the_list_covers_the_main_scripts_and_wcommon():
    names = {p.name for p in main_process_files()}
    for expected in ("assemble.py", "chunking.py", "install.py", "intent.py", "locate.py", "render.py",
                     "wcommon.py", "gemini.py", "bluetts.py", "edge.py", "kokoro.py", "fake.py", "__init__.py"):
        assert expected in names
    assert "bluetts_worker.py" not in names  # needs a newer Python than aw-python promises


@pytest.mark.parametrize("path", main_process_files(), ids=lambda p: str(p.relative_to(PODCAST)))
def test_parses_as_python_39(path):
    ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 9))


def test_no_text_mode_newline_argument_on_path_write_text():
    # Path.write_text(newline=...) only exists from Python 3.10
    for path in main_process_files():
        assert not re.search(r"write_text\(.*newline=", path.read_text(encoding="utf-8")), path.name


@pytest.mark.skipif(shutil.which("python3.9") is None, reason="python3.9 is not installed")
def test_compiles_under_a_real_python_39(tmp_path):
    files = [str(p) for p in main_process_files()]
    code = "import sys, py_compile\nfor f in sys.argv[1:]:\n    py_compile.compile(f, cfile=%r + '/x.pyc', doraise=True)\n" % str(tmp_path)
    done = subprocess.run([shutil.which("python3.9"), "-c", code] + files, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
