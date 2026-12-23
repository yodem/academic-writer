"""Replace the three episode files in the output folder as one set, or not at all. Standard library only.

The new files are built in a staging folder inside the output folder. ``publish`` moves the old set into a backup
folder, moves the new set in, and then commits by renaming the backup folder to a trash name, which is one step.
A journal in the backup folder, written before the first move, records which of the old files existed. So at any
moment the disk alone says how to get back: ``recover`` is used both when a move fails and at the start of the next
render after a killed one, and it can itself be stopped and run again. Only the names below are ever touched.

A matching name proves nothing: a folder is deleted only when it is ours. Each working folder we make holds a MARKER
folder (made in one step, removed last), so a deletion that is cut short stays provable; an empty folder with one of
our names is only ever removed with rmdir. A backup with a readable journal of ours is ours too.
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import sys
import uuid
from pathlib import Path
from typing import Iterator, List

sys.path.insert(0, str(Path(__file__).resolve().parent / "workers"))
import procs  # noqa: E402

NAMES = ("episode.mp3", "chapters.json", "show-notes.md")  # the audio first: a player is likeliest to hold it
STAGING = ".episode-staging-"
BACKUP = ".episode-backup"
TRASH = ".episode-trash-"
LOCK = ".episode-render.lock"
KEPT = "new-episode-"  # finished files kept for the author; never cleaned up
JOURNAL = "journal.json"
MARKER = ".made-by-academic-writer"
WINDOWS = os.name == "nt"
_LOCK_BYTE = 1 << 30  # Windows locks a byte far past the process number, which stays readable
# what a lock that is really held answers (the last two are Windows); any other error: the drive has no locks
_HELD = {errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES, errno.EDEADLK, getattr(errno, "EDEADLOCK", errno.EDEADLK)}


class PublishError(Exception):
    pass


def _move(src: Path, dst: Path) -> None:
    os.replace(str(src), str(dst))


def _sync(path: Path) -> None:
    with open(str(path), "rb+") as fh:
        os.fsync(fh.fileno())


def try_lock(fd: int, at: int = _LOCK_BYTE) -> bool:
    """False only when somebody else holds the lock. On a drive that cannot lock files the work goes on without
    one, and one line says so."""
    try:
        if WINDOWS:
            import msvcrt
            os.lseek(fd, at, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno in _HELD:
            return False
        procs.tell("This drive cannot lock files, so do not start a second run on it until this one has finished.")
    return True


@contextlib.contextmanager
def locked(out: Path) -> Iterator[None]:
    """One render per output folder. The system drops the lock when its process ends, however it ends, so a file
    left behind by a dead render never blocks the next one. The file holds the process number for the message."""
    path = out / LOCK
    foreign = PublishError("There is a file named %s in %s that this program did not write, so nothing was touched: "
                           "rename or move it, then run again." % (LOCK, out))
    while True:
        if os.path.islink(str(path)):
            raise foreign
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
        if not try_lock(fd):
            os.lseek(fd, 0, os.SEEK_SET)
            pid = os.read(fd, 20).decode("ascii", "replace").strip()
            os.close(fd)
            raise PublishError("Another render is running in this folder%s. Wait for it to finish, then run again."
                               % (" (process %s)" % pid if pid else ""))
        if WINDOWS:
            break
        try:
            if os.stat(str(path)).st_ino == os.fstat(fd).st_ino:
                break
        except OSError:
            pass
        os.close(fd)  # the render that held it removed the file while we opened it
    os.lseek(fd, 0, os.SEEK_SET)
    held = os.read(fd, 32)
    if held and not (held.isdigit() and len(held) < 32):  # ours holds a process number, or nothing yet
        os.close(fd)
        raise foreign
    try:
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, str(os.getpid()).encode("ascii"))
        yield
    finally:
        if WINDOWS:
            os.close(fd)
        with contextlib.suppress(OSError):
            path.unlink()
        if not WINDOWS:
            os.close(fd)


def mark(folder: Path) -> None:
    """Say that this working folder is ours. Call it right after making the folder."""
    (folder / MARKER).mkdir(exist_ok=True)


def remove_ours(folder: Path) -> None:
    """Delete a working folder that bears our mark, the mark last. Without the mark only an empty folder goes, and a
    link or a file is left alone, and so is a folder whose spoken parts have a record (kept after a peak failure)."""
    if os.path.islink(str(folder)) or not folder.is_dir() or any(folder.glob("parts-*/audio.json")):
        return
    with contextlib.suppress(OSError):
        if (folder / MARKER).is_dir():
            for entry in list(os.scandir(str(folder))):
                if entry.name == MARKER:
                    continue
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path, ignore_errors=True)
                else:
                    with contextlib.suppress(OSError):
                        os.unlink(entry.path)
            if os.listdir(str(folder)) == [MARKER]:  # something that could not be deleted keeps the mark
                (folder / MARKER).rmdir()
        folder.rmdir()


def _discard(backup: Path) -> None:
    """Drop the backup in one step (the rename), then delete it at leisure."""
    mark(backup)  # one saved by an earlier version has none
    trash = backup.parent / (TRASH + uuid.uuid4().hex)
    _move(backup, trash)
    remove_ours(trash)


def refuse_folders(folder: Path) -> None:
    """A folder where an episode file goes is the author's: it is never moved and never deleted."""
    for name in NAMES:
        if (folder / name).is_dir():
            raise PublishError("There is a folder named %s in %s, where a file of the episode goes: rename or move "
                               "that folder, then run again." % (name, folder))


def recover(out: Path, keep_complete: bool = True) -> None:
    """Finish an interrupted publish: put the old set back, unless (``keep_complete``) every new file had arrived."""
    backup = out / BACKUP
    if not os.path.lexists(str(backup)):
        return
    foreign = PublishError("There is a folder or file named %s in %s that this program cannot tell is its own, so "
                           "nothing was touched: rename or move it, then run again." % (BACKUP, out))
    if os.path.islink(str(backup)) or not backup.is_dir():
        raise foreign
    try:
        journal = json.loads((backup / JOURNAL).read_text(encoding="utf-8"))
        old, made_in = journal["old"], journal["staging"]
        if not (isinstance(old, list) and set(old) <= set(NAMES) and isinstance(made_in, str)
                and made_in.startswith(STAGING) and Path(made_in).name == made_in):
            raise ValueError("not our journal")
    except FileNotFoundError:  # the journal is there before the first move, so nothing was moved
        if (backup / MARKER).is_dir():
            _discard(backup)
            return
        try:
            backup.rmdir()  # empty: killed before it was marked
        except OSError:
            raise foreign
        return
    except (OSError, ValueError, KeyError, TypeError):
        raise PublishError("The record of an interrupted save could not be read, so nothing was touched: your last "
                           "episode is in %s. Close any program using that folder and run again, or copy your files "
                           "out of it and then delete it." % backup)
    refuse_folders(out)
    refuse_folders(backup)
    staging = out / made_in
    there = os.path.lexists  # a link that points nowhere from here is still a file to move
    complete = (keep_complete and staging.is_dir() and all(there(str(out / n)) for n in NAMES)
                and not any(there(str(staging / n)) for n in NAMES))
    if not complete:
        for name in NAMES:
            new_there = ((there(str(backup / name)) or name not in old) and there(str(out / name))
                         and not there(str(staging / name)))
            if new_there:  # back to staging, so the finished file is not lost
                if staging.is_dir():
                    _move(out / name, staging / name)
                elif name not in old:
                    (out / name).unlink()
            if there(str(backup / name)):
                _move(backup / name, out / name)
    _discard(backup)


def clean(out: Path) -> None:
    """Remove what dead renders left. Call it only while holding the lock, after ``recover``."""
    for path in out.iterdir():
        if path.name.startswith((STAGING, TRASH)):
            remove_ours(path)


def _restore(out: Path) -> None:
    try:
        recover(out, keep_complete=False)
    except BaseException:  # a stop signal while putting the old set back: later ones are ignored, so once more
        with contextlib.suppress(OSError, PublishError):  # still blocked: the journal stays and the next run finishes it
            recover(out, keep_complete=False)


def _keep(out: Path, staging: Path) -> str:
    """Give the finished new files a visible folder of their own; return the sentence that says where."""
    if not all(os.path.lexists(str(staging / n)) for n in NAMES):
        return ""
    kept = out / (KEPT + uuid.uuid4().hex[:8])
    try:
        with contextlib.suppress(FileNotFoundError):
            (staging / MARKER).rmdir()  # the author's folder is not a working folder
        os.replace(str(staging), str(kept))
    except OSError:  # staging is removed after us, so copy; never name a folder that will not be there
        with contextlib.suppress(OSError):
            mark(staging)
        try:
            shutil.copytree(str(staging), str(kept), ignore=shutil.ignore_patterns(MARKER))
        except FileExistsError:  # that name is someone's already
            return ""
        except OSError:
            shutil.rmtree(str(kept), ignore_errors=True)
            return ""
    return " The finished new episode is kept in %s." % kept


def publish(out: Path, staging: Path) -> None:
    """Replace NAMES in ``out`` with the files of the same names in ``staging`` (a folder inside ``out``)."""
    for name in NAMES:
        _sync(staging / name)
    backup = out / BACKUP
    try:
        refuse_folders(out)
        if os.path.lexists(str(backup)):
            raise PublishError("Something named %s appeared in %s while the episode was being made: rename or move "
                               "it, then run again." % (BACKUP, out))
    except PublishError as exc:  # appeared while the episode was being made
        raise PublishError(str(exc) + _keep(out, staging))
    try:
        backup.mkdir()
        mark(backup)
        old = [n for n in NAMES if os.path.lexists(str(out / n))]
        draft = backup / (JOURNAL + ".part")
        draft.write_text(json.dumps({"old": old, "staging": staging.name}), encoding="utf-8")
        _sync(draft)
        os.replace(str(draft), str(backup / JOURNAL))
        for name in old:
            _move(out / name, backup / name)
        for name in NAMES:
            _move(staging / name, out / name)
        _discard(backup)
    except PermissionError:
        _restore(out)
        state = ("the next run will put the old episode back" if backup.is_dir()
                 else "the old episode was left as it was")
        raise PublishError("One of the episode files is open in another program, so %s. Close that program and run "
                           "again.%s" % (state, _keep(out, staging)))
    except BaseException:
        _restore(out)
        raise
