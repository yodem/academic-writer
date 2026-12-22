"""Replace the three episode files in the output folder as one set, or not at all. Standard library only.

The new files are built in a staging folder inside the output folder. ``publish`` moves the old set into a backup
folder, moves the new set in, and then commits by renaming the backup folder to a trash name, which is one step.
A journal in the backup folder, written before the first move, records which of the old files existed. So at any
moment the disk alone says how to get back: ``recover`` is used both when a move fails and at the start of the next
render after a killed one, and it can itself be stopped and run again. Only the names below are ever touched.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Iterator, List

NAMES = ("episode.mp3", "chapters.json", "show-notes.md")  # the audio first: a player is likeliest to hold it
STAGING = ".episode-staging-"
BACKUP = ".episode-backup"
TRASH = ".episode-trash-"
LOCK = ".episode-render.lock"
KEPT = "new-episode-"  # finished files kept for the author; never cleaned up
JOURNAL = "journal.json"
WINDOWS = os.name == "nt"
_LOCK_BYTE = 1 << 30  # Windows locks a byte far past the process number, which stays readable


class PublishError(Exception):
    pass


def _move(src: Path, dst: Path) -> None:
    os.replace(str(src), str(dst))


def _sync(path: Path) -> None:
    with open(str(path), "rb+") as fh:
        os.fsync(fh.fileno())


def _try_lock(fd: int) -> bool:
    try:
        if WINDOWS:
            import msvcrt
            os.lseek(fd, _LOCK_BYTE, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


@contextlib.contextmanager
def locked(out: Path) -> Iterator[None]:
    """One render per output folder. The system drops the lock when its process ends, however it ends, so a file
    left behind by a dead render never blocks the next one. The file holds the process number for the message."""
    path = out / LOCK
    while True:
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
        if not _try_lock(fd):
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


def _discard(backup: Path) -> None:
    """Drop the backup in one step (the rename), then delete it at leisure."""
    trash = backup.parent / (TRASH + uuid.uuid4().hex)
    _move(backup, trash)
    shutil.rmtree(str(trash), ignore_errors=True)


def recover(out: Path, keep_complete: bool = True) -> None:
    """Finish an interrupted publish: put the old set back, unless (``keep_complete``) every new file had arrived."""
    backup = out / BACKUP
    if not backup.is_dir():
        return
    try:
        journal = json.loads((backup / JOURNAL).read_text(encoding="utf-8"))
        old: List[str] = list(journal["old"])
        staging = out / str(journal["staging"])
    except (OSError, ValueError, KeyError, TypeError):
        _discard(backup)  # the journal is written before the first move, so nothing was moved
        return
    complete = (keep_complete and staging.is_dir() and all((out / n).exists() for n in NAMES)
                and not any((staging / n).exists() for n in NAMES))
    if not complete:
        for name in NAMES:
            new_there = (((backup / name).exists() or name not in old) and (out / name).exists()
                         and not (staging / name).exists())
            if new_there:  # back to staging, so the finished file is not lost
                if staging.is_dir():
                    _move(out / name, staging / name)
                elif name not in old:
                    (out / name).unlink()
            if (backup / name).exists():
                _move(backup / name, out / name)
    _discard(backup)


def clean(out: Path) -> None:
    """Remove what dead renders left. Call it only while holding the lock, after ``recover``."""
    for path in out.iterdir():
        if path.name.startswith((STAGING, TRASH)) and path.is_dir():
            shutil.rmtree(str(path), ignore_errors=True)


def _restore(out: Path) -> None:
    try:
        recover(out, keep_complete=False)
    except BaseException:  # a stop signal while putting the old set back: later ones are ignored, so once more
        with contextlib.suppress(OSError):  # still blocked: the journal stays and the next run finishes it
            recover(out, keep_complete=False)


def _keep(out: Path, staging: Path) -> str:
    """Give the finished new files a visible folder of their own; return the sentence that says where."""
    if not all((staging / n).exists() for n in NAMES):
        return ""
    kept = out / (KEPT + uuid.uuid4().hex[:8])
    try:
        os.replace(str(staging), str(kept))
    except OSError:  # staging is removed after us, so copy; never name a folder that will not be there
        try:
            shutil.copytree(str(staging), str(kept))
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
        backup.mkdir()
        old = [n for n in NAMES if (out / n).exists()]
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
