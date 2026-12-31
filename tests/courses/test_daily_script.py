import fcntl
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "courses-daily.sh.example"
SOURCES = SCRIPT.parents[1] / "src" / "scripts" / "courses"


# A developer's own settings must never steer a test run into the real course folder.
PRIVATE_ENV = ("COURSES_ENV_FILE", "COURSES_ONLY", "COURSES_NO_SYNC", "COURSES_NO_CALENDAR", "COURSES_SYNC_DEST")


def clean_env():
    return {k: v for k, v in os.environ.items() if k not in PRIVATE_ENV}


def read_logs(term, pattern="daily-*.log"):
    """Every matching log in name order: a run over midnight writes more than one."""
    return "".join(p.read_text() for p in sorted((term / "logs").glob(pattern)))


def run_dry(tmp_path, chrome_running, extra_env=None, queue=False, handoff=False, extra_courses=()):
    home = tmp_path / "home"
    term = home / ".academic-writer" / "courses" / "term"
    (term / "queue").mkdir(parents=True)
    (term / "term.json").write_text(json.dumps({"term": "t"}))
    (term / "cohen.json").write_text(json.dumps({"slug": "cohen"}))
    for course in extra_courses:
        (term / f"{course['slug']}.json").write_text(json.dumps(course))
    if queue:
        (term / "queue" / "job.json").write_text("{}")
    if handoff:
        (term / "queue" / "extract" / "handoff").mkdir(parents=True)
        (term / "queue" / "extract" / "handoff" / "cohen-source-aaaaaaaa.json").write_text("{}")
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    pgrep = stubs / "pgrep"
    pgrep.write_text(f"#!/bin/sh\nexit {0 if chrome_running else 1}\n")
    pgrep.chmod(0o755)
    env = {**clean_env(), "HOME": str(home), "COURSES_TERM_DIR": str(term), "COURSES_DRY": "1",
           "PATH": f"{stubs}:{os.environ['PATH']}", **(extra_env or {})}
    out = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    return out, [line for line in out.stdout.splitlines() if line.startswith("PLAN: ")]


def test_syntax():
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0


def test_chrome_running_plans_watch_in_order(tmp_path):
    out, plans = run_dry(tmp_path, True, queue=True)
    assert out.returncode == 0, out.stderr
    keys = ["courses.py daily", "claude -p --chrome", "lemida-coverage-check", "courses.py wispr-scan", "refs.py --registry", "extract-enqueue",
            "extract-queue", "lesson-notes --pending", "toc_audit.py --all", "chores digest", "dates_page.py --all --apply", "courses-sync-nanoclaw.sh"]
    idx = [next(i for i, p in enumerate(plans) if k in p) for k in keys]
    assert idx == sorted(idx) and len(plans) == len(keys)
    watch = plans[1]
    assert "lemida-coverage-check --date" in plans[2] and "--run-id" in plans[2] and "courses.py" in plans[2]
    assert "courses.py wispr-scan" in plans[3]
    assert plans[4].endswith("fetch-queue") and "refs.py --registry" in plans[4]
    assert plans[5].endswith("extract-enqueue") and "refs.py --registry" in plans[5]  # every new text is queued for OCR (2026-11-09)
    assert plans[6].endswith("extract-queue") and "refs.py --registry" in plans[6]
    assert "/academic-writer:courses watch-lemida --all --run-id " in watch
    assert "--model sonnet" in watch and "--plugin-dir" in watch
    for tool in ("mcp__claude-in-chrome__*", "Bash(rclone:*)", "Bash(pdftoppm:*)", "Bash(screencapture:*)", "Bash(trove ms show:*)"):
        assert tool in watch
    for tool in ("pdftotext", "pandoc", "trove items", "tesseract", "aw:"):  # the watch only downloads: no extraction, no Trove upload
        assert tool not in watch
    assert not any("chores add" in p for p in plans)
    assert not any("bookmarks" in p for p in plans)  # the Chrome bookmarks step is gone (it crashes Chrome; a dashboard replaces it)


def test_steps_that_write_trove_allow_the_named_writer_commands():
    """A write starts with TROVE_WRITER=..., which the plain `Bash(trove items:*)` pattern does not match."""
    lines = [ln for ln in SCRIPT.read_text(encoding="utf-8").splitlines() if "Bash(trove items:*)" in ln]
    assert sorted(ln.split("=", 1)[0] for ln in lines) == ["EXTRACT_TOOLS", "LESSON_TOOLS"]
    for line in lines:
        assert "Bash(TROVE_WRITER=course-pages trove items:*)" in line
        # only the extract step copies source texts
        assert ("Bash(TROVE_WRITER=source-copy trove items:*)" in line) == line.startswith("EXTRACT_TOOLS=")


def test_chrome_missing_adds_manual_chore_and_skips_watch(tmp_path):
    out, plans = run_dry(tmp_path, False)
    assert out.returncode == 0, out.stderr
    assert not any("claude -p --chrome" in p for p in plans)
    chore = next(i for i, p in enumerate(plans) if "chores add --kind manual" in p)
    assert "Open Chrome logged in to Lemida so tonight's scan can run" in plans[chore]
    assert chore == 1 and "courses.py daily" in plans[0]
    assert any("lemida-coverage-check" in p for p in plans)  # the coverage check runs even when the watch was skipped
    assert not any("lesson-notes" in p for p in plans)  # no queued jobs


def test_courses_only_is_appended_to_the_prompt(tmp_path):
    _, plans = run_dry(tmp_path, True, {"COURSES_ONLY": "cohen kane"})
    assert "watch-lemida cohen kane --run-id " in next(p for p in plans if "claude -p --chrome" in p)
    coverage = next(p for p in plans if "lemida-coverage-check" in p)
    assert '--courses "cohen kane"' in coverage


@pytest.mark.parametrize("chrome", [True, False])
def test_dry_run_writes_no_log(tmp_path, chrome):
    run_dry(tmp_path, chrome)
    assert not list((tmp_path / "home").rglob("daily-*.log"))


def run_live_with_failing_bookmarks(tmp_path, refs_exit=0):
    """Run the script for real (no COURSES_DRY) against a stub repo whose courses.py fails only `bookmarks`."""
    home = tmp_path / "home"
    term = home / ".academic-writer" / "courses" / "term"
    (term / "queue").mkdir(parents=True)
    repo = tmp_path / "repo"
    courses = repo / "src" / "scripts" / "courses" / "courses.py"
    courses.parent.mkdir(parents=True)
    courses.write_text("import sys\nsys.exit(5 if 'bookmarks' in sys.argv else 0)\n")
    shutil.copy(SOURCES / "nightly.py", courses.parent / "nightly.py")
    (courses.parent / "refs.py").write_text(f"import sys\nsys.exit({refs_exit})\n")
    (repo / "tools").mkdir()
    (repo / "tools" / "toc_audit.py").write_text("import sys\nsys.exit(0)\n")
    (repo / "tools" / "dates_page.py").write_text("")
    sync = home / ".academic-writer" / "bin" / "courses-sync-nanoclaw.sh"
    sync.parent.mkdir(parents=True)
    sync.write_text("#!/bin/sh\nexit 0\n")
    sync.chmod(0o755)
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    pgrep = stubs / "pgrep"
    pgrep.write_text("#!/bin/sh\nexit 1\n")  # Chrome not running: no claude call, a chore is added instead
    pgrep.chmod(0o755)
    env = {**clean_env(), "HOME": str(home), "COURSES_TERM_DIR": str(term), "ACADEMIC_WRITER_REPO": str(repo),
           "PATH": f"{stubs}:{os.environ['PATH']}"}
    env.pop("COURSES_DRY", None)
    out = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    return out, read_logs(term)


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_bookmarks_step_is_never_run(tmp_path):
    out, log = run_live_with_failing_bookmarks(tmp_path)  # the stub courses.py would exit 5 on `bookmarks`
    assert out.returncode == 1, out.stderr + log
    assert "deadlines=failed extras=ok" in log
    assert "bookmarks" not in log
    assert "-- nanoclaw-sync exit=0" in log
    assert log.index("-- digest") < log.index("-- nanoclaw-sync")


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_fetch_queue_failure_is_counted_but_later_steps_run(tmp_path):
    out, log = run_live_with_failing_bookmarks(tmp_path, refs_exit=1)
    assert "extras=failed" in log
    assert "-- fetch-queue exit=1" in log and "-- nanoclaw-sync exit=0" in log
    assert log.index("-- wispr-scan exit") < log.index("-- fetch-queue") < log.index("-- digest")


def test_extract_handoff_step_runs_only_when_python_left_something_for_claude(tmp_path):
    _, plans = run_dry(tmp_path / "none", True)
    assert not any("extract-handoff" in p for p in plans)
    _, plans = run_dry(tmp_path / "some", True, handoff=True)
    idx = [i for i, p in enumerate(plans) if "extract-queue" in p or "extract-handoff" in p]
    assert [("extract-queue" in plans[i]) for i in idx] == [True, False] and idx[1] == idx[0] + 1
    step = plans[idx[1]]
    assert "claude -p" in step and "--model sonnet" in step and "pdftotext" not in step and "Bash(pdftoppm:*)" in step


def test_subagent_model_is_set_near_academic_home_and_no_keychain_key_is_read():
    text = SCRIPT.read_text(encoding="utf-8")
    line = 'export CLAUDE_CODE_SUBAGENT_MODEL="${CLAUDE_CODE_SUBAGENT_MODEL:-sonnet}"'
    assert 0 < text.index(line) - text.index("export ACADEMIC_HOME=") < 200
    assert "security find-generic-password" not in text and "export ANNAS_ARCHIVE_KEY" not in text


def test_nothing_drains_queue_sources_directly():
    """The add-source Trove jobs (queue/sources) are ingested only after their text was extracted (extract-enqueue -> c4/c5)."""
    script = SCRIPT.read_text(encoding="utf-8")
    code = "\n".join(ln for ln in script.splitlines() if not ln.lstrip().startswith("#"))
    assert "queue/sources" not in code and "queue/\\*" not in code
    skill = (SCRIPT.parents[1] / "src" / "skills" / "courses" / "phases" / "term.md").read_text(encoding="utf-8")
    watch = (SCRIPT.parents[1] / "src" / "skills" / "courses" / "references" / "lemida-watch.md").read_text(encoding="utf-8")
    for text in (skill, watch):
        assert "queue/sources" in text  # documented ...
    assert "waits for the text" in skill and "Nothing reads `queue/sources/*.json` directly" in skill  # ... as waiting for extraction
    assert "drain queue/sources" not in skill.lower() and "process queue/sources" not in skill.lower()


def test_daily_dry_skips_finished(tmp_path):
    old = {"slug": "oldcourse", "status": "finished", "book_id": "BOOK-OLD-123"}
    out, plans = run_dry(tmp_path, True, queue=True, extra_courses=[old])
    assert out.returncode == 0, out.stderr
    assert "oldcourse" not in out.stdout and "BOOK-OLD-123" not in out.stdout
    assert any("courses.py daily" in p for p in plans)  # the run itself still plans its steps


def test_lemida_coverage_step_runs_right_after_watch(tmp_path):
    _, plans = run_dry(tmp_path, True)
    watch = next(i for i, p in enumerate(plans) if "claude -p --chrome" in p)
    coverage = next(i for i, p in enumerate(plans) if "lemida-coverage-check" in p)
    assert coverage == watch + 1
    assert "courses.py" in plans[coverage] and f"--date {datetime.now().strftime('%Y-%m-%d')}" in plans[coverage]


def _run_id_of(plan):
    tokens = plan.replace("'", " ").split()
    return tokens[tokens.index("--run-id") + 1]


def test_watch_and_coverage_share_one_run_id(tmp_path):
    _, plans = run_dry(tmp_path, True)
    watch = next(p for p in plans if "claude -p --chrome" in p)
    coverage = next(p for p in plans if "lemida-coverage-check" in p)
    run_id = _run_id_of(watch)
    assert run_id and run_id == _run_id_of(coverage)
    assert run_id.startswith(datetime.now().strftime("%Y-%m-%d"))  # date + time + pid, unique per run
    assert run_id.split("-")[-1].isdigit() and len(run_id) > len("2026-01-01T000000-1")


def test_coverage_is_unscoped_without_courses_only(tmp_path):
    _, plans = run_dry(tmp_path, True)
    coverage = next(p for p in plans if "lemida-coverage-check" in p)
    assert "--courses" not in coverage


def test_coverage_contract_documents_run_id_and_complete_notifications():
    skill = (SCRIPT.parents[1] / "src" / "skills" / "courses" / "phases" / "term.md").read_text(encoding="utf-8")
    watch = (SCRIPT.parents[1] / "src" / "skills" / "courses" / "references" / "lemida-watch.md").read_text(encoding="utf-8")
    assert '"run_id"' in skill and "--run-id" in skill
    assert '"complete": true' in skill and "notifications.complete" in skill
    assert "run_id" in watch and "complete" in watch


def run_extract_only(tmp_path, *, dry, jobs=0, handoff=False, refs_body="import sys\nsys.exit(0)\n", hold_lock=False,
                     lock_wait="0", claude_body="", without=()):
    """`courses-daily.sh --extract-only` against a stub repo; claude is a stub that records its prompt."""
    home = tmp_path / "home"
    term = home / ".academic-writer" / "courses" / "term"
    (term / "queue" / "extract").mkdir(parents=True)
    for n in range(jobs):
        (term / "queue" / "extract" / f"2026102{n}T000000-cohen.json").write_text("{}")
    if handoff:
        (term / "queue" / "extract" / "ingest").mkdir()
        (term / "text.md").write_text("t")
        (term / "queue" / "extract" / "ingest" / "cohen-aaaaaaaa.json").write_text(json.dumps({"text": str(term / "text.md")}))
    holder = None
    if hold_lock:  # another run holds the flock until this process exits
        (term / "locks").mkdir(parents=True)
        holder = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'a')\n"
                                   "fcntl.flock(f, fcntl.LOCK_EX)\nprint('held', flush=True)\ntime.sleep(60)\n",
                                   str(term / "locks" / "extract.lock")], stdout=subprocess.PIPE, text=True)
        assert holder.stdout.readline().strip() == "held"
    repo = tmp_path / "repo"
    scripts = repo / "src" / "scripts" / "courses"
    scripts.mkdir(parents=True)
    (scripts / "courses.py").write_text("import sys\nsys.exit(0)\n")
    (scripts / "refs.py").write_text(refs_body)
    shutil.copy(SOURCES / "nightly.py", scripts / "nightly.py")
    (repo / "tools").mkdir()
    (repo / "tools" / "toc_audit.py").write_text("")
    (repo / "tools" / "dates_page.py").write_text("")
    for name in without:
        (repo / name).unlink()
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    (stubs / "osascript").write_text("#!/bin/sh\nexit 0\n")
    (stubs / "osascript").chmod(0o755)
    calls = tmp_path / "claude-calls"
    (stubs / "claude").write_text(f"#!/bin/sh\necho \"ARGS $*\" >> {calls}\ncat >> {calls}\necho >> {calls}\n{claude_body}\nexit 0\n")
    (stubs / "claude").chmod(0o755)
    env = {**clean_env(), "HOME": str(home), "COURSES_TERM_DIR": str(term), "ACADEMIC_WRITER_REPO": str(repo),
           "EXTRACT_PY": "/usr/bin/python3", "EXTRACT_LOCK_WAIT": lock_wait, "PATH": f"{stubs}:{os.environ['PATH']}"}
    env.pop("COURSES_DRY", None)
    if dry:
        env["COURSES_DRY"] = "1"
    try:
        out = subprocess.run(["bash", str(SCRIPT), "--extract-only"], env=env, capture_output=True, text=True, timeout=60)
    finally:
        if holder:
            holder.kill()
            holder.wait()
    return out, term, read_logs(term, "extract-now-*.log"), (calls.read_text() if calls.exists() else "")


def test_extract_only_without_a_job_is_silent(tmp_path):
    out, term, log, calls = run_extract_only(tmp_path, dry=False, handoff=True)
    assert out.returncode == 0 and out.stdout == "" and log == "" and calls == ""  # an old ingest file alone never wakes Claude
    assert not (term / "logs").exists()


def test_extract_only_dry_plans_c4_and_c5_and_nothing_else(tmp_path):
    out, _, _, _ = run_extract_only(tmp_path, dry=True, jobs=1, handoff=True)
    plans = [ln for ln in out.stdout.splitlines() if ln.startswith("PLAN: ")]
    assert out.returncode == 0, out.stderr
    assert len(plans) == 2 and plans[0].endswith("extract-queue") and "extract-handoff" in plans[1]


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_extract_only_runs_c4_then_c5_and_releases_the_lock(tmp_path):
    drain = ("import pathlib,sys\nreg=pathlib.Path(sys.argv[2])\nq=reg/'queue'/'extract'\n(q/'done').mkdir(exist_ok=True)\n"
             "(q/'ingest').mkdir(exist_ok=True)\nfor j in q.glob('*.json'):\n    (q/'ingest'/j.name).write_text(__import__('json').dumps({'text': __file__}))\n"
             "    j.rename(q/'done'/j.name)\n")
    out, term, log, calls = run_extract_only(tmp_path, dry=False, jobs=2, refs_body=drain)
    assert out.returncode == 0, out.stderr + log
    assert log.index("-- extract-queue exit=0") < log.index("-- extract-handoff exit=0")
    assert log.count("-- extract-queue exit") == 1  # the queue emptied: one round
    assert calls.count("/academic-writer:courses extract-handoff") == 1
    assert_lock_free(term)


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_extract_only_does_not_loop_on_a_job_c4_cannot_finish(tmp_path):
    out, _, log, _ = run_extract_only(tmp_path, dry=False, jobs=1, refs_body="import sys\nsys.exit(1)\n")
    assert out.returncode == 1
    assert log.count("-- extract-queue exit=1") == 1


def assert_lock_free(term):
    """The script released its flock: a fresh process can take it without waiting."""
    probe = subprocess.run([sys.executable, "-c", "import fcntl,sys\nf=open(sys.argv[1],'a')\n"
                            "fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n", str(term / "locks" / "extract.lock")])
    assert probe.returncode == 0


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_extract_only_skips_while_another_run_holds_the_lock(tmp_path):
    out, _, log, calls = run_extract_only(tmp_path, dry=False, jobs=1, hold_lock=True)
    assert out.returncode == 1 and "c4/c5 skipped" in log and calls == ""
    assert "-- extract-queue" not in log


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_a_lock_file_left_by_a_dead_run_does_not_block(tmp_path):
    term = tmp_path / "home" / ".academic-writer" / "courses" / "term"
    (term / "locks").mkdir(parents=True)
    (term / "locks" / "extract.lock").write_text("")
    (term / "locks" / "extract.lock.owner").write_text("99999 earlier")
    out, _, log, _ = run_extract_only(tmp_path, dry=False, jobs=1)
    assert out.returncode == 0 and "-- extract-queue exit=0" in log


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_a_stuck_job_left_beside_a_finished_one_is_not_retried(tmp_path):
    finish_first = ("import pathlib,sys\nq=pathlib.Path(sys.argv[2])/'queue'/'extract'\n(q/'done').mkdir(exist_ok=True)\n"
                    "(q/'ingest').mkdir(exist_ok=True)\n(q/'ingest'/'x.json').write_text(__import__('json').dumps({'text': __file__}))\n"
                    "j=sorted(q.glob('*.json'))[0]\nj.rename(q/'done'/j.name)\n")
    out, _, log, calls = run_extract_only(tmp_path, dry=False, jobs=2, refs_body=finish_first)
    assert out.returncode == 0, out.stderr + log
    assert log.count("-- extract-queue exit") == 1 and calls.count("extract-handoff") == 1


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_a_job_that_arrives_during_a_round_gets_a_second_round(tmp_path):
    late = ("import pathlib,sys\nq=pathlib.Path(sys.argv[2])/'queue'/'extract'\n(q/'done').mkdir(exist_ok=True)\n"
            "first=not (q/'done'/'late.json').exists() and not (q/'late.json').exists()\n"
            "[j.rename(q/'done'/j.name) for j in q.glob('*.json')]\n"
            "first and (q/'late.json').write_text('{}')\n")
    out, _, log, _ = run_extract_only(tmp_path, dry=False, jobs=1, refs_body=late)
    assert out.returncode == 0, out.stderr + log
    assert log.count("-- extract-queue exit=0") == 2


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_nightly_takes_the_extract_lock_around_c4(tmp_path):
    out, log = run_live_with_failing_bookmarks(tmp_path)
    assert "-- extract-queue exit=0" in log
    assert_lock_free(tmp_path / "home" / ".academic-writer" / "courses" / "term")


def test_new_steps_are_planned_trove_notes_and_calendar(tmp_path):
    home = tmp_path / "home"
    (home / ".academic-writer" / "bin").mkdir(parents=True)
    (home / ".academic-writer" / "bin" / "calendar-pending.py").write_text("")
    out, plans = run_dry(tmp_path, True)
    assert out.returncode == 0, out.stderr
    assert any("calendar-sync" in p for p in plans)  # the calendar step is planned when its helper exists
    assert any("dates_page.py --all --apply" in p for p in plans)  # every night: a line must leave when its date has passed
    assert not any("claude -p" in p and "trove-notes" in p for p in plans)


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_extract_step_has_no_subagents_and_its_leftover_book_locks_are_released(tmp_path):
    drain = ("import pathlib,sys\nreg=pathlib.Path(sys.argv[2])\nq=reg/'queue'/'extract'\n(q/'done').mkdir(exist_ok=True)\n"
             "(q/'ingest').mkdir(exist_ok=True)\nfor j in q.glob('*.json'):\n    (q/'ingest'/j.name).write_text(__import__('json').dumps({'text': __file__}))\n"
             "    j.rename(q/'done'/j.name)\n")
    # the stub Claude takes a book lock as this run and "dies" holding it; a lock of another holder stays
    stub = ('mkdir -p "$COURSES_TERM_DIR/locks/cohen.lock" "$COURSES_TERM_DIR/locks/kane.lock"\n'
            'echo "$BOOK_LOCK_SESSION" > "$COURSES_TERM_DIR/locks/cohen.lock/owner"\n'
            'echo someone-else > "$COURSES_TERM_DIR/locks/kane.lock/owner"')
    for helper in (False, True):
        root = tmp_path / ("with-helper" if helper else "no-helper")
        root.mkdir()
        if helper:  # the real book-lock.sh: it refuses to release a lock that is not the caller's
            bin_dir = root / "home" / ".academic-writer" / "bin"
            bin_dir.mkdir(parents=True)
            real = Path.home() / ".academic-writer" / "bin" / "book-lock.sh"
            (bin_dir / "book-lock.sh").write_text(real.read_text() if real.exists() else
                '#!/bin/bash\n[ "$(cat "$COURSES_LOCK_DIR/$2.lock/owner")" = "$3" ] || exit 1\nrm -rf "$COURSES_LOCK_DIR/$2.lock"\n')
            (bin_dir / "book-lock.sh").chmod(0o755)
        out, term, log, calls = run_extract_only(root, dry=False, jobs=1, refs_body=drain, claude_body=stub + "\nexit 1")
        assert out.returncode == 1, out.stderr + log  # the Claude step failed: counted
        assert '--disallowedTools Agent,Task' in calls
        assert not (term / "locks" / "cohen.lock").exists() and "released stale lock cohen" in log
        assert (term / "locks" / "kane.lock").exists() and "kane" not in log


# --- the two results: deadlines and extras ---

WATCH_OK = "echo 'scan done'"


def run_job(tmp_path, *args, watch=WATCH_OK, coverage_rc=0, coverage_out="lemida coverage: complete", sync_rc=0,
            server_copy=True, toc_rc=0, refs_rc=0, calendar_rc=0, chrome=True, env_extra=None, sync_body=None, calendar_body=None, dates=""):
    """A full live run against stubs: claude, ssh, pgrep, the sync script and courses.py. Chores use the real module."""
    home = tmp_path / "home"
    term = home / ".academic-writer" / "courses" / "term"
    (term / "queue").mkdir(parents=True, exist_ok=True)
    (term / "term.json").write_text(json.dumps({"term": "t"}))
    repo = tmp_path / "repo"
    scripts = repo / "src" / "scripts" / "courses"
    if not scripts.exists():
        shutil.copytree(SOURCES.parents[1], repo / "src", ignore=shutil.ignore_patterns("node_modules", "__pycache__", "hooks", "cli", "mod"))
    real = scripts / "courses_real.py"
    if not real.exists():
        (scripts / "courses.py").rename(real)
    calls = tmp_path / "calls"
    (scripts / "courses.py").write_text(
        "import sys\n"
        "if __name__ == '__main__':\n"
        f"    open({str(calls)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "    if 'lemida-coverage-check' in sys.argv:\n"
        f"        print({coverage_out!r}); sys.exit({coverage_rc})\n"
        "    if sys.argv[1] not in ('chores',):\n"
        "        sys.exit(0)\n"
        "    from courses_real import main\n"
        f"    sys.exit(main(sys.argv[1:] + ['--registry', {str(term)!r}]))\n"
        "else:\n"
        "    from courses_real import *\n"
        "    from courses_real import _atomic_json, _atomic_write\n")
    (scripts / "refs.py").write_text(f"import sys\nsys.exit({refs_rc})\n")
    (repo / "tools").mkdir(exist_ok=True)
    (repo / "tools" / "dates_page.py").write_text(dates)
    (repo / "tools" / "toc_audit.py").write_text(
        f"import json,sys\nprint(json.dumps({{'books': [{{'label': 'x', 'ok': {toc_rc == 0}, 'no_hint': {[1] if toc_rc else []}}}]}}))\nsys.exit({toc_rc})\n")
    bin_dir = home / ".academic-writer" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    (bin_dir / "calendar-pending.py").write_text(calendar_body or f"import sys\nsys.exit({calendar_rc})\n")
    (bin_dir / "courses-sync-nanoclaw.sh").write_text(f"#!/bin/sh\n{sync_body or ''}\nexit {sync_rc}\n")
    (bin_dir / "courses-sync-nanoclaw.sh").chmod(0o755)
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    served = f"cat '{term}/digest/chores.json'" if server_copy else "echo old"
    for name, body in (("pgrep", f"exit {0 if chrome else 1}"), ("claude", f"cat >/dev/null\n{watch}"), ("ssh", served),
                       ("osascript", "exit 0")):
        (stubs / name).write_text(f"#!/bin/sh\n{body}\n")
        (stubs / name).chmod(0o755)
    env = {**clean_env(), "HOME": str(home), "COURSES_TERM_DIR": str(term), "ACADEMIC_WRITER_REPO": str(repo),
           "COURSES_SYNC_DEST": "user@host:folder", "JOB_TOKENS_BIN": str(tmp_path / "none"),
           "PATH": f"{stubs}:{os.environ['PATH']}", **(env_extra or {})}
    env.pop("COURSES_DRY", None)
    out = subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True, timeout=60)
    return out, read_logs(term), term


def last_line(log):
    return [ln for ln in log.splitlines() if ln.startswith("== done")][-1].split(" ", 3)[3]


def state_of(term):
    return json.loads((term / "nightly-status.json").read_text())


def chores_of(term):
    path = term / "chores.json"
    return json.loads(path.read_text()) if path.exists() else []


def test_clean_night_says_both_results_ok(tmp_path):
    out, log, term = run_job(tmp_path)
    assert out.returncode == 0, out.stderr + log
    assert last_line(log) == "failed=0 deadlines=ok extras=ok cause=none"
    assert state_of(term)["last_success"]["run_id"]
    digest = (term / "digest" / "chores.md").read_text()  # the copy the server got: written before the final result
    assert "אזהרה" not in digest and "המועדים נקראו לאחרונה" in digest


def test_a_clean_scan_that_mentions_a_limit_stays_ok(tmp_path):
    _, log, _ = run_job(tmp_path, watch="echo 'one page hit a rate limit, then loaded; earlier signed out'")
    assert last_line(log) == "failed=0 deadlines=ok extras=ok cause=none"


def test_extras_failure_does_not_fail_the_job_and_names_the_toc_cause(tmp_path):
    out, log, _ = run_job(tmp_path, refs_rc=1, toc_rc=1)
    assert out.returncode == 0, out.stderr + log
    assert last_line(log) == "failed=0 deadlines=ok extras=failed cause=other toc=no_hint"


def test_signed_out_puts_one_line_on_top_and_keeps_the_last_good_date(tmp_path):
    run_job(tmp_path)
    good = state_of(tmp_path / "home/.academic-writer/courses/term")
    out, log, term = run_job(tmp_path, watch="echo 'Chrome is signed out: the guest page'; exit 1", coverage_rc=1,
                             coverage_out="cohen: not visited by the watch")
    assert out.returncode == 1, out.stderr + log
    assert last_line(log) == "failed=1 deadlines=failed extras=ok cause=signed-out coverage=signed-out"
    state = state_of(term)
    assert state["last_success"] == good["last_success"] and state["read_at"] == good["read_at"]
    digest = (term / "digest" / "chores.md").read_text()
    assert "אזהרה" in digest and digest.index("Sign in to Lemida") < digest.index("run-now --deadlines")
    assert [c["status"] for c in chores_of(term)] == ["open"]
    run_job(tmp_path)  # signed in again: the line closes itself
    assert [c["status"] for c in chores_of(term)] == ["done"]
    assert "אזהרה" not in (term / "digest" / "chores.md").read_text()


@pytest.mark.parametrize("said,cause", [("You've hit your weekly limit", "usage-limit"),
                                        ("Output blocked by content filtering policy", "refused")])
def test_watch_failure_causes(tmp_path, said, cause):
    out, log, _ = run_job(tmp_path, watch=f'echo "{said}"; exit 1', coverage_rc=1, coverage_out="coverage file missing: x")
    assert out.returncode == 1
    assert f"cause={cause}" in last_line(log) and f"coverage={cause}" in last_line(log)


def test_simultaneous_and_partial_failures_are_listed_per_stage(tmp_path):
    out, log, _ = run_job(tmp_path, coverage_rc=1, calendar_rc=1, sync_rc=1, toc_rc=1,
                          coverage_out="events.complete is not true\nevent 3 listed but has no chore")
    assert out.returncode == 1
    for line in ("result coverage=ok", "result notifications=ok", "result events=failed cause=gap", "result handins=ok",
                 "result calendar=failed", "result transfer=failed", "result extras=failed"):
        assert line in log, line
    assert "coverage=gaps:2 toc=no_hint" in last_line(log)


def test_a_server_copy_that_differs_is_a_stale_transfer(tmp_path):
    out, log, term = run_job(tmp_path, server_copy=False)
    assert out.returncode == 1 and "result transfer=failed" in log
    assert "last_success" not in state_of(term)
    assert "אזהרה" in (term / "digest" / "chores.md").read_text()


def test_stages_that_were_never_recorded_are_failures(tmp_path):
    sys.path.insert(0, str(SOURCES))
    import nightly
    res = nightly.evaluate({}, nightly._coverage_gaps(tmp_path / "no-log"))
    assert res["deadlines"] == "failed" and all(s.get("absent") or not s["ok"] for n, s in res["stages"].items() if n != "extras")


def test_interim_result_waits_for_local_writes_unless_one_failed(tmp_path):
    sys.path.insert(0, str(SOURCES))
    import nightly
    stages = {name: [("ok", "", "")] for name in ("authentication", "scan", "coverage", "calendar")}
    gaps = ({"coverage": 0, "notifications": 0, "events": 0, "handins": 0}, True)
    assert nightly.evaluate(stages, gaps, interim=True)["deadlines"] == "ok"
    assert nightly.evaluate(stages, gaps)["deadlines"] == "failed"
    stages["local-writes"] = [("failed", "other", "")]
    assert nightly.evaluate(stages, gaps, interim=True)["deadlines"] == "failed"


def test_a_second_invocation_does_nothing(tmp_path):
    lock = tmp_path / "home/.academic-writer/courses/term/locks"
    lock.mkdir(parents=True)
    holder = subprocess.Popen([sys.executable, "-c", "import fcntl,sys,time\nf=open(sys.argv[1],'a')\n"
                               "fcntl.flock(f, fcntl.LOCK_EX)\nprint('held', flush=True)\ntime.sleep(60)\n",
                               str(lock / "nightly.lock")], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        out, log, term = run_job(tmp_path)
    finally:
        holder.kill()
        holder.wait()
    assert out.returncode == 0 and "another nightly run" in out.stdout
    assert not (tmp_path / "calls").exists()  # no step ran


def test_retry_redoes_only_what_failed_and_only_once(tmp_path):
    run_job(tmp_path, sync_rc=1)
    calls = tmp_path / "calls"
    calls.write_text("")
    out, log, term = run_job(tmp_path, "--retry")
    assert out.returncode == 0, out.stderr + log
    assert "lemida-coverage-check" not in calls.read_text() and "wispr-scan" not in calls.read_text()
    assert last_line(log) == "failed=0 deadlines=ok extras=ok cause=none"
    size = len(log)
    assert len(run_job(tmp_path, "--retry")[1]) == size  # nothing to retry


def test_retry_leaves_a_signed_out_night_alone_and_deadlines_only_skips_extras(tmp_path):
    _, log, _ = run_job(tmp_path, watch="echo signed out; exit 1", coverage_rc=1, coverage_out="cohen: not visited by the watch")
    assert len(run_job(tmp_path, "--retry")[1]) == len(log)
    (tmp_path / "calls").write_text("")
    out, log, _ = run_job(tmp_path, "--deadlines-only")
    assert out.returncode == 0, out.stderr + log
    assert "wispr-scan" not in (tmp_path / "calls").read_text() and "deadlines=ok" in last_line(log)


def test_housekeeping_keeps_one_open_note_in_its_own_section(tmp_path):
    term = tmp_path / "home/.academic-writer/courses/term"
    term.mkdir(parents=True)
    old = [{"id": f"a{n}", "kind": "manual", "course": "general", "ref": f"toc-audit-2026-12-0{n}", "title": "old",
            "status": "open", "created": "2026-12-01T00:00:00+02:00", "updated": "2026-12-01T00:00:00+02:00"} for n in (1, 2)]
    old.append({**old[0], "id": "b1", "ref": "handoff-blocked-x", "title": "keep"})
    (term / "chores.json").write_text(json.dumps(old))
    for _ in range(2):
        run_job(tmp_path, toc_rc=1)
    stored = chores_of(term)
    assert len(stored) == 4  # history kept
    assert sorted(c["ref"] for c in stored if c["status"] == "open") == ["handoff-blocked-x", "toc-audit"]
    digest = (term / "digest" / "chores.md").read_text()
    assert digest.index("keep") < digest.index("## תחזוקה") < digest.index("ToC audit failed")


def test_a_run_killed_before_the_server_copy_is_retried(tmp_path):
    out, _, term = run_job(tmp_path, sync_body="kill -9 $PPID")
    assert out.returncode != 0
    assert state_of(term)["last_run"]["finished"] is False and "last_success" not in state_of(term)
    out, log, _ = run_job(tmp_path, "--retry")
    assert out.returncode == 0, out.stderr + log
    assert "(retry)" in log and last_line(log) == "failed=0 deadlines=ok extras=ok cause=none"
    assert state_of(term)["last_run"]["finished"] is True and state_of(term)["last_success"]


def test_a_run_killed_in_the_scan_is_retried(tmp_path):
    run_job(tmp_path)
    term = tmp_path / "home/.academic-writer/courses/term"
    good = state_of(term)
    out, _, _ = run_job(tmp_path, watch="kill -9 $PPID")
    assert out.returncode != 0
    state = state_of(term)
    assert state["last_run"]["finished"] is False and state["last_run"]["deadlines"] == "failed"
    assert state["last_run"]["extras"] == good["last_run"]["extras"]
    assert state["last_success"] == good["last_success"] and state["read_at"] == good["read_at"]
    due = subprocess.run([sys.executable, str(SOURCES / "nightly.py"), "retry-due", "--term-dir", str(term)],
                         capture_output=True, text=True)
    assert due.returncode == 0 and due.stdout.strip() == "scan"
    out, log, _ = run_job(tmp_path, "--retry")
    assert out.returncode == 0, out.stderr + log
    assert "(retry)" in log and last_line(log) == "failed=0 deadlines=ok extras=ok cause=none"
    assert state_of(term)["last_run"]["finished"] is True


def test_a_retry_that_meets_a_working_night_leaves_its_record(tmp_path):
    run_job(tmp_path)
    term = tmp_path / "home/.academic-writer/courses/term"
    run_job(tmp_path, watch="kill -9 $PPID")  # leaves the start record, as a run still working has it
    record = state_of(term)["last_run"]
    with (term / "locks" / "nightly.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        out, _, _ = run_job(tmp_path, "--retry")
    assert out.returncode == 0 and "another nightly run" in out.stdout
    assert state_of(term)["last_run"] == record


def test_a_preflight_failure_marks_the_last_good_data_stale(tmp_path):
    _, before, term = run_job(tmp_path)
    good = state_of(term)
    out, log, _ = run_job(tmp_path, env_extra={"ACADEMIC_WRITER_REPO": str(tmp_path / "gone")})
    assert out.returncode == 3, out.stderr + log
    added = log[len(before):].splitlines()
    assert len(added) == 1 and "deadlines=failed" in added[0] and "preflight" in added[0]
    state = state_of(term)
    assert state["last_run"]["deadlines"] == "failed"
    assert state["last_success"] == good["last_success"] and state["read_at"] == good["read_at"]
    assert "אזהרה" in (term / "digest" / "chores.md").read_text()


def test_the_run_lock_stays_with_the_script_and_a_locked_night_is_recorded(tmp_path):
    # something Claude leaves running must not keep the next night out
    out, log, term = run_job(tmp_path, watch="sleep 30 >/dev/null 2>&1 &")
    lock = term / "locks" / "nightly.lock"
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # free again, or this raises
        before = log
        out, log, _ = run_job(tmp_path)
    assert out.returncode == 0, out.stderr + log
    added = log[len(before):].splitlines()
    assert len(added) == 1 and "another nightly run is working" in added[0]
    last = state_of(term)["last_run"]
    assert last["deadlines"] == "failed" and last["reason"] == "locked"


@pytest.mark.parametrize("left,calendar", [(False, "result calendar=ok"), (True, "result calendar=failed cause=usage-limit")])
def test_a_calendar_step_that_ends_with_an_error_is_judged_by_the_check(tmp_path, left, calendar):
    seen, scanned = tmp_path / "listed", tmp_path / "scanned"
    pending = (f"import os\nfirst = not os.path.exists({str(seen)!r})\nopen({str(seen)!r}, 'w').close()\n"
               f"if first or {left}:\n    print('{{\"id\": \"c1\"}}')\n")
    watch = f"[ -e '{scanned}' ] && {{ echo \"You've hit your weekly limit\"; exit 1; }}; touch '{scanned}'; {WATCH_OK}"
    out, log, _ = run_job(tmp_path, watch=watch, calendar_body=pending)
    assert "-- calendar-sync exit=1" in log and calendar in log, log
    assert out.returncode == (1 if left else 0), out.stderr + log


@pytest.mark.parametrize("mode", [(), ("--deadlines-only",), ("--retry",)])
def test_a_second_start_leaves_a_working_run_alone_but_marks_a_stuck_one(tmp_path, mode):
    run_job(tmp_path)
    term = tmp_path / "home/.academic-writer/courses/term"
    run_job(tmp_path, watch="kill -9 $PPID")  # the start record of a run that has not finished
    status, digest = term / "nightly-status.json", term / "digest" / "chores.md"
    before = status.read_text(), digest.read_text()
    with (term / "locks" / "nightly.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run_job(tmp_path, *mode)
        assert (status.read_text(), digest.read_text()) == before
        state = state_of(term)
        state["last_run"]["at"] = (datetime.now().astimezone() - timedelta(hours=12)).isoformat(timespec="seconds")
        status.write_text(json.dumps(state))
        run_job(tmp_path, *mode)
    assert state_of(term)["last_run"]["reason"] == "locked" and "אזהרה" in digest.read_text()


def test_sign_out_words_in_a_scan_that_ended_well_leave_a_gap_a_gap(tmp_path):
    out, log, term = run_job(tmp_path, watch="echo 'no course page looked signed out'", coverage_rc=1,
                             coverage_out="cohen: not visited by the watch")
    assert out.returncode == 1
    assert last_line(log) == "failed=1 deadlines=failed extras=ok cause=gap coverage=gaps:1"
    assert not [c for c in chores_of(term) if c["ref"] == "lemida-signin"]


def test_the_sign_in_chore_counts_after_a_scan_that_ended_well():
    sys.path.insert(0, str(SOURCES))
    import nightly
    stages = {"scan": [("ok", "", "")], "coverage": [("failed", "gap", "")]}
    gaps = ({"coverage": 1, "notifications": 0, "events": 0, "handins": 0}, True)
    assert nightly.evaluate(stages, gaps, signed_out=True)["cause"] == "signed-out"


@pytest.mark.parametrize("line", ["stale report: run_id a is not this run (b)",
                                  "coverage file dated 'x', expected y (stale report)"])
def test_a_stale_report_is_not_a_usable_report(tmp_path, line):
    sys.path.insert(0, str(SOURCES))
    import nightly
    log = tmp_path / "coverage.log"
    log.write_text(line + "\ncohen: not visited by the watch\n")
    assert nightly._coverage_gaps(log)[1] is False


@pytest.mark.parametrize("gone,code", [(("src/scripts/courses/nightly.py", "tools/toc_audit.py"), 0),
                                       (("src/scripts/courses/refs.py",), 3), (("src/scripts/courses/courses.py",), 3)])
def test_extract_only_requires_only_the_files_it_uses(tmp_path, gone, code):
    out, _, _, _ = run_extract_only(tmp_path, dry=False, jobs=1, without=gone)
    assert out.returncode == code, out.stdout + out.stderr


@pytest.mark.parametrize("mode", ["deadlines", "retry"])
def test_a_run_without_the_extras_keeps_their_cause(tmp_path, capsys, mode):
    sys.path.insert(0, str(SOURCES))
    import nightly
    term, stages, report = tmp_path / "term", tmp_path / "stages", tmp_path / "coverage"
    report.write_text("lemida coverage: complete\n")
    good = "".join(f"{n}\tok\t\t\n" for n in ("authentication", "scan", "coverage", "local-writes", "calendar", "transfer"))

    def run(run_mode, extra="", text=good):
        stages.write_text(text + extra)
        args = ["--term-dir", str(term), "--run-id", run_mode, "--mode", run_mode]
        nightly.main(["start", *args])
        nightly.main(["result", *args, "--stages", str(stages), "--coverage-log", str(report),
                      "--since", "2026-12-22T00:00:00+0200"])
        return capsys.readouterr().out.strip().splitlines()[-1], state_of(term)["last_run"]

    run("full", "extras\tfailed\tusage-limit\t\n")
    for _ in range(2):
        line, last = run(mode)
        assert line == "deadlines=ok extras=failed cause=usage-limit"
        assert (last["cause"], last["extras_cause"], last["deadlines_cause"]) == ("usage-limit", "usage-limit", "none")
    line, last = run(mode, text=good.replace("calendar\tok\t", "calendar\tfailed\trefused"))
    assert line == "deadlines=failed extras=failed cause=refused"
    assert (last["cause"], last["extras_cause"], last["deadlines_cause"]) == ("refused", "usage-limit", "refused")
    line, last = run("full")
    assert line == "deadlines=ok extras=ok cause=none"
    assert (last["cause"], last["extras_cause"], last["deadlines_cause"]) == ("none", "none", "none")


def test_a_missed_deadlines_run_keeps_the_cause_of_the_extras(tmp_path):
    _, _, term = run_job(tmp_path, refs_rc=1)
    run_job(tmp_path, "--deadlines-only", env_extra={"ACADEMIC_WRITER_REPO": str(tmp_path / "gone")})
    assert state_of(term)["last_run"]["extras_cause"] == "other"
    _, log, _ = run_job(tmp_path, "--deadlines-only")
    assert last_line(log) == "failed=0 deadlines=ok extras=failed cause=other"


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
def test_a_failed_dates_page_is_an_extra_that_failed_and_never_hides_the_deadlines(tmp_path):
    out, log, _ = run_job(tmp_path, dates="import sys\nprint('kane: ERROR the contents list fails the audit')\nsys.exit(1)\n")
    assert "-- dates-page exit=1" in log and "kane: ERROR" in log
    assert "deadlines=ok extras=failed" in last_line(log)


@pytest.mark.skipif(not Path("/usr/bin/python3").exists(), reason="script hardcodes /usr/bin/python3")
@pytest.mark.parametrize("coverage_rc, read", [(0, True), (1, False)])
def test_the_dates_page_finds_tonights_result_in_the_status_file(tmp_path, coverage_rc, read):
    term = tmp_path / "home" / ".academic-writer" / "courses" / "term"
    body = f"import json\nprint('read tonight:', bool(json.load(open({str(term / 'nightly-status.json')!r})).get('read_at')))\n"
    _, log, _ = run_job(tmp_path, coverage_rc=coverage_rc, coverage_out="gap" if coverage_rc else "lemida coverage: complete", dates=body)
    assert f"read tonight: {read}" in log
