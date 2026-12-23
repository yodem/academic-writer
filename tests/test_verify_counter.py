"""scripts/verify must count the aw CLI tests on every supported Node version.

`node --test` prints `# pass N` (TAP) by default before Node 24 when its output is piped, and `i pass N`
(the spec reporter, with U+2139) from Node 24 on. The script is run for real with stub tools on PATH.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")


def _run_verify(tmp_path, cli_output):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    shutil.copy2(ROOT / "scripts" / "verify", repo / "scripts" / "verify")
    for folder in ("src/hooks/node_modules", "src/cli/node_modules"):
        (repo / folder).mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (tmp_path / "cli.txt").write_text(cli_output, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {
        "python3": "echo '3 passed in 0.1s'",
        "npm": 'case "$*" in *test:cli*) cat "%s";; esac' % (tmp_path / "cli.txt"),
        "node": ":", "jq": ":", "bash": ":",
    }
    for name, body in stubs.items():
        path = bin_dir / name
        path.write_text("#!/bin/sh\n%s\n" % body, encoding="utf-8")
        path.chmod(0o755)
    return subprocess.run([BASH, "scripts/verify"], cwd=repo, capture_output=True, text=True,
                          env={"PATH": "%s:/usr/bin:/bin" % bin_dir, "HOME": str(tmp_path)})


@pytest.mark.parametrize("line", ["# pass 7", "\u2139 pass 7"], ids=["node22", "node24"])
def test_node24_and_node22_pass_counts_are_read(tmp_path, line):
    done = _run_verify(tmp_path, line + "\n")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "verify: PASS" in done.stdout


@pytest.mark.parametrize("line", ["# pass 0", "\u2139 pass 0", "no count at all"])
def test_node24_count_of_zero_or_none_still_fails(tmp_path, line):
    done = _run_verify(tmp_path, line + "\n")
    assert done.returncode != 0
    assert "verify: FAIL tests" in done.stdout
