"""The three episode files are replaced as one set or not at all, and bad input is refused before any audio."""
import copy
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PODCAST = ROOT / "src" / "scripts" / "podcast"
FIX = ROOT / "tests" / "fixtures" / "podcast"

sys.path.insert(0, str(PODCAST))
import assemble  # noqa: E402
import backends  # noqa: E402
import procs  # noqa: E402
import publish  # noqa: E402
import render  # noqa: E402

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
                                  reason="ffmpeg/ffprobe not installed")
NAMES = publish.NAMES
OLD = {name: ("old " + name).encode() for name in NAMES}
NEW = {name: ("new " + name).encode() for name in NAMES}
MOVES = 7  # three old files aside, three new files in, one commit


def setup(tmp_path, old=NAMES):
    out = tmp_path / "out"
    out.mkdir()
    for name in old:
        (out / name).write_bytes(OLD[name])
    (out / "episode.json").write_bytes(b"mine")
    (out / "work").mkdir()
    return out


def staged(out):
    staging = out / (publish.STAGING + "x")
    staging.mkdir()
    publish.mark(staging)  # as the renderer does
    for name in NAMES:
        (staging / name).write_bytes(NEW[name])
    return staging


def files(out):
    return {name: (out / name).read_bytes() for name in NAMES if (out / name).exists()}


def old_set(old=NAMES):
    return {name: OLD[name] for name in old}


def extras(out):
    return sorted(p.name for p in out.iterdir() if p.name not in NAMES + ("episode.json", "work"))


def fail_at(monkeypatch, n, exc):
    real, count = publish._move, [0]

    def move(src, dst):
        count[0] += 1
        if count[0] == n:
            raise exc
        real(src, dst)
    monkeypatch.setattr(publish, "_move", move)
    return count


def test_publish_replaces_the_set(tmp_path):
    out = setup(tmp_path)
    staging = staged(out)
    publish.publish(out, staging)
    shutil.rmtree(staging)
    assert files(out) == NEW and extras(out) == []


@pytest.mark.parametrize("old", [NAMES, ("chapters.json",), ()], ids=["full", "partial", "none"])
@pytest.mark.parametrize("exc", [OSError("disk"), KeyboardInterrupt(), procs.Stopped(15)],
                         ids=["oserror", "ctrl_c", "sigterm"])
def test_a_failure_at_any_move_restores_exactly_what_was_there(tmp_path, monkeypatch, old, exc):
    for n in range(1, len(old) + len(NAMES) + 2):
        base = tmp_path / str(n)
        base.mkdir()
        out = setup(base, old)
        staging = staged(out)
        fail_at(monkeypatch, n, exc)
        with pytest.raises((publish.PublishError, type(exc))):
            publish.publish(out, staging)
        monkeypatch.undo()
        shutil.rmtree(staging)
        assert files(out) == old_set(old), "move %d" % n
        assert extras(out) == [], "move %d" % n


def test_a_second_failure_while_putting_the_old_set_back_is_retried(tmp_path, monkeypatch):
    out = setup(tmp_path)
    staging = staged(out)
    real, count = publish._move, [0]

    def move(src, dst):
        count[0] += 1
        if count[0] in (6, 8):  # the last new file, then the second move of the way back
            raise KeyboardInterrupt
        real(src, dst)
    monkeypatch.setattr(publish, "_move", move)
    with pytest.raises(KeyboardInterrupt):
        publish.publish(out, staging)
    assert files(out) == OLD


@pytest.mark.parametrize("n", range(1, MOVES + 1))
def test_a_file_open_in_another_program_keeps_both_sets(tmp_path, monkeypatch, n):
    out = setup(tmp_path)
    staging = staged(out)
    fail_at(monkeypatch, n, PermissionError(13, "in use"))
    with pytest.raises(publish.PublishError) as err:
        publish.publish(out, staging)
    monkeypatch.undo()
    assert files(out) == OLD
    assert "open in another program" in str(err.value)
    [kept] = [p for p in out.iterdir() if p.name.startswith(publish.KEPT)]
    assert str(kept) in str(err.value) and files(kept) == NEW
    publish.recover(out)
    publish.clean(out)
    assert files(kept) == NEW and files(out) == OLD


@pytest.mark.parametrize("copy_works", [True, False])
def test_the_message_never_names_a_folder_that_will_be_removed(tmp_path, monkeypatch, copy_works):
    out = setup(tmp_path)
    staging = staged(out)
    fail_at(monkeypatch, 1, PermissionError(13, "in use"))
    real = publish.os.replace

    def replace(src, dst):
        if publish.KEPT in str(dst):
            raise PermissionError(13, "in use")
        real(src, dst)
    monkeypatch.setattr(publish.os, "replace", replace)
    if not copy_works:
        monkeypatch.setattr(publish.shutil, "copytree", boom)
    with pytest.raises(publish.PublishError) as err:
        publish.publish(out, staging)
    shutil.rmtree(staging)  # what the renderer does next
    if copy_works:
        [kept] = [p for p in out.iterdir() if p.name.startswith(publish.KEPT)]
        assert str(kept) in str(err.value) and files(kept) == NEW
    else:
        assert "kept in" not in str(err.value)


# A process that dies (SIGKILL, power cut) just before its n-th move: nothing of its own cleanup runs.
DIE = """
import os, sys
sys.path.insert(0, sys.argv[1])
import publish
from pathlib import Path
real, count, n = publish._move, [0], int(sys.argv[4])
def move(src, dst):
    count[0] += 1
    if count[0] == n:
        os._exit(9)
    real(src, dst)
publish._move = move
if sys.argv[3] == "publish":
    publish.publish(Path(sys.argv[2]), Path(sys.argv[2]) / (publish.STAGING + "x"))
else:
    publish.recover(Path(sys.argv[2]))
os._exit(0)
"""


def die(out, what, n):
    return subprocess.run([sys.executable, "-c", DIE, str(PODCAST), str(out), what, str(n)]).returncode


def recovered(out):
    publish.recover(out)
    publish.clean(out)
    return files(out)


@pytest.mark.parametrize("old", [NAMES, ("chapters.json",), ()], ids=["full", "partial", "none"])
def test_killed_at_any_move_the_next_run_finds_all_old_or_all_new(tmp_path, old):
    for n in range(1, len(old) + len(NAMES) + 2):
        base = tmp_path / str(n)
        base.mkdir()
        out = setup(base, old)
        staged(out)
        assert die(out, "publish", n) == 9
        want = NEW if n == len(old) + len(NAMES) + 1 else old_set(old)  # only the commit was left: all new
        assert recovered(out) == want, "move %d" % n
        assert extras(out) == [], "move %d" % n


def test_killed_again_during_recovery(tmp_path):
    for first in (3, 5, 6, MOVES):
        for second in range(1, 7):
            base = tmp_path / ("%d-%d" % (first, second))
            base.mkdir()
            out = setup(base)
            staged(out)
            die(out, "publish", first)
            die(out, "recover", second)
            assert recovered(out) == (NEW if first == MOVES else OLD), (first, second)
            assert extras(out) == []


def test_killed_after_the_commit_leaves_only_trash(tmp_path, monkeypatch):
    out = setup(tmp_path)
    staging = staged(out)
    monkeypatch.setattr(publish.shutil, "rmtree", lambda *a, **k: None)
    publish.publish(out, staging)
    monkeypatch.undo()
    assert recovered(out) == NEW and extras(out) == []


# ---- through the renderer -----------------------------------------------

def run(capsys, out, *extra, episode=FIX / "episode-en.json"):
    code = render.main([str(episode), "--backend", "fake", "--out", str(out),
                        "--evidence", str(FIX / "evidence.json"), *extra])
    return code, capsys.readouterr().err


def boom(*args, **kwargs):
    raise OSError("injected")


def inject(monkeypatch, stage):
    if stage == "speaking":
        def fail(*args, **kwargs):
            raise backends.BackendError("injected")
        from backends import fake
        monkeypatch.setattr(fake.Backend, "render_chunk", fail)
    elif stage == "joining":
        monkeypatch.setattr(assemble, "join", boom)
    elif stage == "encoding":
        real = assemble._run_capture

        def run_capture(cmd, seconds=None):
            if "-b:a" in cmd:
                raise assemble.AssembleError("injected")
            return real(cmd, seconds)
        monkeypatch.setattr(assemble, "_run_capture", run_capture)
    else:
        real_write = render.write_text

        def write(path, text):
            if path.name == stage:
                boom()
            real_write(path, text)
        monkeypatch.setattr(render, "write_text", write)


@needs_ffmpeg
@pytest.mark.parametrize("old", [NAMES, ()], ids=["rerender", "first_render"])
@pytest.mark.parametrize("stage", ["speaking", "joining", "encoding", "chapters.json", "show-notes.md"])
def test_a_failed_render_leaves_the_last_episode_alone(tmp_path, capsys, monkeypatch, stage, old):
    out = setup(tmp_path, old)
    inject(monkeypatch, stage)
    code, err = run(capsys, out)
    assert code == 1, err
    assert files(out) == old_set(old) and extras(out) == []


@needs_ffmpeg
def test_render_publishes_recovers_and_cleans_up(tmp_path, capsys):
    out = setup(tmp_path)
    staged(out)
    die(out, "publish", 5)
    (out / (publish.STAGING + "dead")).mkdir()
    code, err = run(capsys, out)
    assert code == 0, err
    assert set(files(out)) == set(NAMES) and files(out) != OLD and files(out) != NEW
    assert extras(out) == []


@needs_ffmpeg
def test_a_stop_during_publishing_puts_the_old_set_back(tmp_path, capsys, monkeypatch):
    out = setup(tmp_path)
    fail_at(monkeypatch, 5, procs.Stopped(15))
    code, err = run(capsys, out)
    assert code == 143, err
    assert files(out) == OLD and extras(out) == []


@needs_ffmpeg
def test_a_locked_episode_keeps_the_old_set_and_the_new_files(tmp_path, capsys, monkeypatch):
    out = setup(tmp_path)
    fail_at(monkeypatch, 1, PermissionError(13, "in use"))
    code, err = run(capsys, out)
    assert code == 1 and "open in another program" in err and "Traceback" not in err
    [kept] = [p for p in out.iterdir() if p.name.startswith(publish.KEPT)]
    assert files(out) == OLD and sorted(p.name for p in kept.iterdir()) == sorted(NAMES)


@needs_ffmpeg
def test_a_running_render_blocks_a_second_one(tmp_path, capsys):
    out = setup(tmp_path)
    with publish.locked(out):
        code, err = run(capsys, out)
        assert code == 1 and "Another render is running" in err and str(os.getpid()) in err
        assert files(out) == OLD
    assert extras(out) == []
    assert run(capsys, out)[0] == 0


def test_a_lock_left_by_a_dead_process_is_taken_over(tmp_path):
    (tmp_path / publish.LOCK).write_text("999999", encoding="utf-8")
    with publish.locked(tmp_path):
        pass
    assert list(tmp_path.iterdir()) == []


# ---- refused before any audio -------------------------------------------

def episode():
    return json.loads((FIX / "episode-en.json").read_text(encoding="utf-8"))


def evidence():
    return json.loads((FIX / "evidence.json").read_text(encoding="utf-8"))


def turn(ep, seg=0, n=0):
    return ep["segments"][seg]["turns"][n]


def claim_turn(ep):
    return next(t for s in ep["segments"] for t in s["turns"] if t["claims"])


def changed(make, fn):
    value = make()
    result = fn(value)
    return value if result is None else result


BAD_EPISODES = {
    "array": (lambda e: [e], "not valid"),
    "segments_not_a_list": (lambda e: e.update(segments={}), "segments"),
    "segment_not_an_object": (lambda e: e["segments"].append("x"), "segments"),
    "turn_not_an_object": (lambda e: e["segments"][0]["turns"].append(5), "s1"),
    "unknown_speaker": (lambda e: turn(e).update(speaker="nobody"), "t1"),
    "speaker_is_a_list": (lambda e: turn(e).update(speaker=["a"]), "t1"),
    "duplicate_turn_id": (lambda e: turn(e, 1).update(id="t1"), "t1"),
    "duplicate_segment_id": (lambda e: e["segments"][1].update(id="s1"), "s1"),
    "missing_slug": (lambda e: e.pop("slug") and None, "slug"),
    "unknown_field": (lambda e: turn(e).update(extra=1), "t1"),
    "claim_without_claims": (lambda e: claim_turn(e).update(claims=[]), "claims"),
}
BAD_EVIDENCE = {
    "array": lambda e: [],
    "no_passages": lambda e: {"sources": []},
    "passage_without_quote": lambda e: e["passages"][-1].pop("quote") and None,
    "unknown_passage": lambda e: e.update(passages=[]),
}


def refused(monkeypatch, capsys, tmp_path, ep, ev):
    def no_engine(*args, **kwargs):
        raise AssertionError("an engine was used")
    monkeypatch.setattr(backends, "get", no_engine)
    (tmp_path / "ep.json").write_text(json.dumps(ep), encoding="utf-8")
    (tmp_path / "ev.json").write_text(ev if isinstance(ev, str) else json.dumps(ev), encoding="utf-8")
    code = render.main([str(tmp_path / "ep.json"), "--backend", "fake", "--out", str(tmp_path / "o"),
                        "--evidence", str(tmp_path / "ev.json")])
    err = capsys.readouterr().err
    assert code == 1, err
    assert not (tmp_path / "o").exists() and "Traceback" not in err
    return err


@pytest.fixture(params=["with_jsonschema", "without_jsonschema"])
def maybe_jsonschema(request, monkeypatch):
    if request.param == "without_jsonschema":
        monkeypatch.setitem(sys.modules, "jsonschema", None)


@pytest.mark.parametrize("case", BAD_EPISODES)
def test_a_bad_episode_is_refused_before_any_audio(tmp_path, capsys, monkeypatch, maybe_jsonschema, case):
    fn, word = BAD_EPISODES[case]
    err = refused(monkeypatch, capsys, tmp_path, changed(episode, fn), evidence())
    assert word in err and len(err.strip().splitlines()) == 2  # the process number and one plain line


@pytest.mark.parametrize("case", BAD_EVIDENCE)
def test_bad_evidence_is_refused_before_any_audio(tmp_path, capsys, monkeypatch, maybe_jsonschema, case):
    err = refused(monkeypatch, capsys, tmp_path, episode(), changed(evidence, BAD_EVIDENCE[case]))
    assert "evidence" in err


def test_unreadable_evidence_names_no_traceback(tmp_path, capsys, monkeypatch):
    assert "evidence" in refused(monkeypatch, capsys, tmp_path, episode(), "{not json")


def test_an_unknown_passage_names_the_turn_and_the_passage(tmp_path, capsys, monkeypatch):
    ep = episode()
    claim_turn(ep)["claims"][0]["passages"] = ["p-nowhere"]
    err = refused(monkeypatch, capsys, tmp_path, ep, evidence())
    assert claim_turn(ep)["id"] in err and "p-nowhere" in err


def test_the_gate_does_not_crash_on_odd_shapes():
    for odd in ([], "x", None, {"segments": 4}, {"segments": [1]}, {"segments": [{"turns": [1]}]}):
        assert render.gate(odd) == []


def test_the_built_in_check_agrees_with_the_schema_file():
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads(render.find_schema().read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    cases = [episode(), json.loads((FIX / "episode-he.json").read_text(encoding="utf-8"))]
    for key in ("title", "slug", "language", "format", "sources", "hosts", "segments"):
        cases.append(changed(episode, lambda e, k=key: e.pop(k) and None))
        cases.append(changed(episode, lambda e, k=key: e.update({k: 7})))
    for key in ("id", "speaker", "text", "kind", "claims", "audit"):
        cases.append(changed(episode, lambda e, k=key: turn(e).pop(k) and None))
        cases.append(changed(episode, lambda e, k=key: turn(e).update({k: ""})))
    cases.append(changed(episode, lambda e: turn(e).update(id="a b")))
    cases.append(changed(episode, lambda e: e.update(slug="Not A Slug")))
    for case in cases:
        ok = validator.is_valid(case)
        try:
            render.check_schema(case, schema, schema, "the episode")
            mine = True
        except render.RenderError:
            mine = False
        assert mine == ok, case


# ---- what is never deleted ----------------------------------------------

def interrupted(tmp_path, journal):
    """A killed publish: the only copy of the old set is in the backup, with ``journal`` as its record."""
    out = setup(tmp_path, old=())
    staged(out)
    backup = out / publish.BACKUP
    backup.mkdir()
    for name in NAMES:
        (backup / name).write_bytes(OLD[name])
    if journal is not None:
        (backup / publish.JOURNAL).write_text(journal, encoding="utf-8")
    return out


def everything(out):
    return sorted((str(p.relative_to(out)), p.read_bytes() if p.is_file() else b"") for p in out.rglob("*"))


@pytest.mark.parametrize("journal", ["", "{", '{"old": []}', '{"old": "x", "staging": "a"}',
                                     '{"old": [], "staging": "../x"}', "unreadable"])
def test_a_damaged_record_of_a_save_stops_and_touches_nothing(tmp_path, monkeypatch, journal):
    out = interrupted(tmp_path, journal)
    if journal == "unreadable":
        def denied(self, *args, **kwargs):
            raise PermissionError(13, "in use")
        monkeypatch.setattr(Path, "read_text", denied)
    before = everything(out)
    with pytest.raises(publish.PublishError) as caught:
        publish.recover(out)
    assert str(out / publish.BACKUP) in str(caught.value) and everything(out) == before


@pytest.mark.parametrize("where", ["out", "backup"])
def test_recovery_never_moves_a_folder_named_like_an_episode_file(tmp_path, where):
    out = interrupted(tmp_path, json.dumps({"old": list(NAMES), "staging": publish.STAGING + "x"}))
    target = (out if where == "out" else out / publish.BACKUP) / NAMES[0]
    if where == "backup":
        target.unlink()
    target.mkdir()
    (target / "thesis").write_bytes(b"years")
    before = everything(out)
    with pytest.raises(publish.PublishError):
        publish.recover(out)
    assert everything(out) == before


@pytest.mark.parametrize("name", NAMES)
def test_publish_refuses_a_folder_named_like_an_episode_file(tmp_path, name):
    out = setup(tmp_path, old=[n for n in NAMES if n != name])
    (out / name).mkdir()
    (out / name / "thesis").write_bytes(b"years")
    with pytest.raises(publish.PublishError) as caught:
        publish.publish(out, staged(out))
    assert name in str(caught.value) and (out / name / "thesis").read_bytes() == b"years"
    assert [p for p in out.iterdir() if p.name.startswith(publish.KEPT)]


def test_a_folder_in_the_way_is_refused_before_any_audio(tmp_path, capsys, monkeypatch):
    out = setup(tmp_path, old=())
    (out / "show-notes.md").mkdir()
    monkeypatch.setattr(backends, "get", boom)
    code, err = run(capsys, out)
    assert code == 1 and "show-notes.md" in err and (out / "show-notes.md").is_dir()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need rights on Windows")
@pytest.mark.parametrize("fail", [5, 6, 7])
def test_a_relative_link_survives_a_failed_publish(tmp_path, monkeypatch, fail):
    out = setup(tmp_path)
    (out / "work" / "real").write_bytes(OLD[NAMES[0]])
    (out / NAMES[0]).unlink()
    (out / NAMES[0]).symlink_to(Path("work") / "real")
    staging = staged(out)
    fail_at(monkeypatch, fail, OSError(5, "injected"))
    with pytest.raises(OSError):
        publish.publish(out, staging)
    assert (out / NAMES[0]).is_symlink() and files(out) == OLD


@pytest.mark.skipif(os.name == "nt", reason="POSIX locks")
@pytest.mark.parametrize("code", ["ENOTSUP", "EOPNOTSUPP", "ENOLCK", "ENOSYS", "EINVAL"])
def test_a_drive_without_file_locks_renders_and_says_so(tmp_path, monkeypatch, capsys, code):
    import errno
    import fcntl

    def refuse(*args):
        raise OSError(getattr(errno, code), "no locks")
    monkeypatch.setattr(fcntl, "flock", refuse)
    with publish.locked(tmp_path):
        pass
    assert capsys.readouterr().err.count("\n") == 1


# ---- a matching name proves nothing -------------------------------------

def theirs(folder):
    folder.mkdir(parents=True)
    (folder / "thesis.docx").write_bytes(b"years of work")
    (folder / "sub").mkdir()
    (folder / "sub" / "notes").write_bytes(b"notes")
    return everything(folder)


@pytest.mark.parametrize("name", [publish.STAGING + "notes", publish.TRASH + "old"])
def test_a_folder_that_only_has_our_prefix_is_left_alone(tmp_path, name):
    out = setup(tmp_path)
    before = theirs(out / name)
    publish.recover(out)
    publish.clean(out)
    assert everything(out / name) == before


@pytest.mark.parametrize("kind", ["folder", "file", "link"])
def test_a_backup_that_is_not_ours_stops_and_is_not_touched(tmp_path, kind):
    out = setup(tmp_path)
    backup = out / publish.BACKUP
    if kind == "file":
        backup.write_bytes(b"mine")
    else:
        theirs(backup if kind == "folder" else out / "work" / "real")
        if kind == "link":
            if os.name == "nt":
                pytest.skip("symlinks need rights on Windows")
            backup.symlink_to(out / "work" / "real")
    before = everything(out)
    with pytest.raises(publish.PublishError) as caught:
        publish.recover(out)
    publish.clean(out)
    assert publish.BACKUP in str(caught.value) and everything(out) == before


@needs_ffmpeg
def test_a_backup_that_is_not_ours_stops_before_any_audio(tmp_path, capsys, monkeypatch):
    out = setup(tmp_path)
    before = theirs(out / publish.BACKUP)
    from backends import fake
    monkeypatch.setattr(fake.Backend, "render_chunk", boom)
    code, err = run(capsys, out)
    assert code == 1 and publish.BACKUP in err and files(out) == OLD
    assert everything(out / publish.BACKUP) == before


@pytest.mark.parametrize("name", [publish.BACKUP, publish.STAGING + "a", publish.TRASH + "a"])
def test_an_empty_folder_of_ours_is_removed(tmp_path, name):
    out = setup(tmp_path)
    (out / name).mkdir()  # killed between making it and marking it
    publish.recover(out)
    publish.clean(out)
    assert extras(out) == [] and files(out) == OLD


@pytest.mark.parametrize("what", ["publish", "staging"])
def test_killed_between_making_a_folder_and_marking_it(tmp_path, what):
    out = setup(tmp_path)
    staged(out)
    code = "import os, sys; sys.path.insert(0, sys.argv[1]); import publish; from pathlib import Path\n" \
           "publish.mark = lambda folder: os._exit(9)\n" \
           "out = Path(sys.argv[2]); publish.publish(out, out / (publish.STAGING + 'x'))"
    if what == "staging":
        (out / (publish.STAGING + "y")).mkdir()
    else:
        assert subprocess.run([sys.executable, "-c", code, str(PODCAST), str(out)]).returncode == 9
        assert (out / publish.BACKUP).is_dir()
    assert recovered(out) == OLD and extras(out) == []


def test_a_deletion_cut_short_stays_ours_and_is_finished(tmp_path, monkeypatch):
    out = setup(tmp_path)
    staging = staged(out)
    (staging / "parts-1").mkdir()
    (staging / "parts-1" / "chunk").write_bytes(b"x")
    real, count = publish.os.unlink, [0]

    def unlink(path, *args, **kwargs):
        count[0] += 1
        if count[0] == 2:
            raise KeyboardInterrupt
        real(path, *args, **kwargs)
    monkeypatch.setattr(publish.os, "unlink", unlink)
    with pytest.raises(KeyboardInterrupt):
        publish.remove_ours(staging)
    monkeypatch.undo()
    assert (staging / publish.MARKER).is_dir()
    publish.clean(out)
    assert extras(out) == []


def test_a_backup_saved_without_a_mark_is_still_recovered(tmp_path):
    out = interrupted(tmp_path, json.dumps({"old": list(NAMES), "staging": publish.STAGING + "x"}))
    assert not (out / publish.BACKUP / publish.MARKER).exists()
    publish.recover(out)
    assert files(out) == OLD and not (out / publish.BACKUP).exists()


@pytest.mark.parametrize("rename", [True, False])
def test_the_folder_of_kept_new_files_has_no_mark(tmp_path, monkeypatch, rename):
    out = setup(tmp_path)
    staging = staged(out)
    fail_at(monkeypatch, 1, PermissionError(13, "in use"))
    real = publish.os.replace

    def replace(src, dst):
        if not rename and publish.KEPT in str(dst):
            raise PermissionError(13, "in use")
        real(src, dst)
    monkeypatch.setattr(publish.os, "replace", replace)
    with pytest.raises(publish.PublishError):
        publish.publish(out, staging)
    [kept] = [p for p in out.iterdir() if p.name.startswith(publish.KEPT)]
    assert sorted(p.name for p in kept.iterdir()) == sorted(NAMES)
    publish.remove_ours(staging)  # what the renderer does next
    assert not staging.exists()


@needs_ffmpeg
def test_saved_lines_go_but_the_authors_files_beside_them_stay(tmp_path):
    out = setup(tmp_path, old=())
    lines = out / "work" / "edge-lines"
    lines.mkdir()
    (lines / ("a" * 64 + ".wav")).write_bytes(b"saved")
    (lines / ("b" * 64 + ".12.part")).write_bytes(b"half")
    (lines / "interview.wav").write_bytes(b"mine")
    render.drop_saved_lines(out, {"backend": "edge", "parts": []})
    assert [p.name for p in lines.iterdir()] == ["interview.wav"]


# Dies just before its n-th file operation of any kind, not only a move.
DIE_ANYWHERE = """
import os, sys
sys.path.insert(0, sys.argv[1])
import publish
from pathlib import Path
out, what, n, count = sys.argv[2], sys.argv[3], int(sys.argv[4]), [0]
def hook(event, args):
    if event in ("os.rename", "os.remove", "os.mkdir", "os.rmdir") or event == "open" and out in str(args[0]):
        count[0] += 1
        if count[0] == n:
            os._exit(9)
sys.addaudithook(hook)
if what == "publish":
    publish.publish(Path(out), Path(out) / (publish.STAGING + "x"))
else:
    publish.recover(Path(out))
    publish.clean(Path(out))
os._exit(0)
"""


def die_anywhere(out, what, n):
    return subprocess.run([sys.executable, "-c", DIE_ANYWHERE, str(PODCAST), str(out), what, str(n)]).returncode


def test_killed_between_any_two_file_operations_twice(tmp_path):
    first, code = 0, 9
    while code == 9:
        first += 1
        base = tmp_path / str(first)
        base.mkdir()
        out = setup(base)
        staged(out)
        code = die_anywhere(out, "publish", first)
        snapshot = base / "snapshot"
        shutil.copytree(str(out), str(snapshot))
        assert recovered(out) in (OLD, NEW) and extras(out) == [], first
        second, again = 0, code
        while again == 9:
            second += 3  # every third operation of the recovery, shifted by the first kill, to stay quick
            copy = base / ("again-%d" % second)
            shutil.copytree(str(snapshot), str(copy))
            again = die_anywhere(copy, "recover", second - first % 3)
            assert recovered(copy) in (OLD, NEW) and extras(copy) == [], (first, second)
    assert first > MOVES


@pytest.mark.parametrize("kind", ["text", "link"])
def test_a_lock_file_that_is_not_ours_is_refused_and_unchanged(tmp_path, kind):
    path = tmp_path / publish.LOCK
    if kind == "text":
        path.write_text("my own notes", encoding="utf-8")
    else:
        if os.name == "nt":
            pytest.skip("symlinks need rights on Windows")
        (tmp_path / "mine").write_text("my own notes", encoding="utf-8")
        path.symlink_to(tmp_path / "mine")
    with pytest.raises(publish.PublishError, match="did not write"):
        with publish.locked(tmp_path):
            pass
    assert path.read_text(encoding="utf-8") == "my own notes"
