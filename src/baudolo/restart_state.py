from __future__ import annotations

import fcntl
import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from baudolo.signals import END_REQUEST

if TYPE_CHECKING:
    from collections.abc import Iterator

RESTART_PENDING = ".baudolo-hard-restart-pending"
RESTART_LOCK = ".baudolo-hard-restart.lock"
LOCK_POLL_SECONDS = 0.2


def _lock_now(fd: int) -> bool:
    """
    Args:
        fd: the open lock file.

    Returns:
        False when another run holds the lock.
    """
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def project_lock(dir_path: str, *, gives_up: bool) -> Iterator[None]:
    """
    Args:
        dir_path: the compose project directory, whose lock file is created
            readable by the backup's user only and locked until the block ends.
        gives_up: whether a signal ends the wait for a run that holds the lock.

    Raises:
        OSError: the lock file cannot be opened or locked.
        InterruptedError: the wait was given up.
    """
    fd = os.open(
        Path(dir_path) / RESTART_LOCK,
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        while not _lock_now(fd):
            if gives_up:
                END_REQUEST.refuse()
            time.sleep(LOCK_POLL_SECONDS)
        yield
    finally:
        os.close(fd)


def _locked_elsewhere(dir_path: str) -> bool:
    """
    Args:
        dir_path: the compose project directory.

    Returns:
        Whether another run holds the lock of the project now.
    """
    try:
        fd = os.open(
            Path(dir_path) / RESTART_LOCK, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
        )
    except OSError:
        return False
    try:
        return not _lock_now(fd)
    except OSError:
        return False
    finally:
        os.close(fd)


def as_locks_free(parent_directory: str, names: list[str]) -> Iterator[str]:
    """
    Args:
        parent_directory: the directory holding one compose project dir per name.
        names: the project dir names chosen for a hard restart.

    Yields:
        Each project once, always one whose lock no other run holds at that
        moment, so that the wait for one delays no other.
    """
    waiting = {str(Path(parent_directory) / name): name for name in names}
    while waiting:
        free = next((path for path in waiting if not _locked_elsewhere(path)), None)
        if free is None:
            time.sleep(LOCK_POLL_SECONDS)
            continue
        yield waiting.pop(free)


def _named_mark(dir_path: str) -> Path:
    """
    Args:
        dir_path: the compose project directory.

    Returns:
        The pending mark that carries the name of the project dir.
    """
    path = Path(dir_path)
    return path / f"{RESTART_PENDING}-{path.name}"


def own_mark(dir_path: str) -> Path:
    """
    Args:
        dir_path: the compose project directory.

    Returns:
        The pending mark a hard restart of this name writes. The wrapper runs
        every name of a folder as one project, plain `docker compose` runs each
        name as a project of its own.
    """
    if shutil.which("compose"):
        return Path(dir_path) / RESTART_PENDING
    return _named_mark(dir_path)


def marks_found(dir_path: str) -> list[Path]:
    """
    Args:
        dir_path: the compose project directory.

    Returns:
        The marks that make this name pending: the one that carries its name,
        and the one without a name, which counts for every name of the folder.
    """
    marks = (Path(dir_path) / RESTART_PENDING, _named_mark(dir_path))
    return [mark for mark in marks if os.path.lexists(mark)]


def name_unnamed_marks(parent_directory: str, names: list[str]) -> set[str]:
    """
    Args:
        parent_directory: the directory holding one compose project dir per name.
        names: the project dir names chosen for a hard restart. Each one for
            which a mark without a name counts gets its own mark, because the
            first restart of its folder clears the one without a name.

    Returns:
        The names that are pending and got no mark of their own.
    """
    unmarked = set()
    for name in names:
        dir_path = str(Path(parent_directory) / name)
        if os.path.lexists(Path(dir_path) / RESTART_PENDING) and not mark_pending(
            own_mark(dir_path)
        ):
            unmarked.add(name)
    return unmarked


def mark_pending(pending: Path) -> bool:
    """
    Args:
        pending: the mark in the project dir.

    Returns:
        False when the mark cannot be written.
    """
    try:
        os.close(
            os.open(
                pending, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
            )
        )
    except OSError as error:
        print(
            f"cannot mark the hard restart of {pending.parent} as pending: "
            f"{error}. If it does not finish, the next backup may take the "
            "project for torn down and leave it down.",
            flush=True,
        )
        return False
    return True


def _clear_pending(pending: Path) -> None:
    """
    Args:
        pending: the mark in the project dir.
    """
    try:
        pending.unlink(missing_ok=True)
    except OSError as error:
        print(f"cannot remove the pending mark {pending}: {error}", flush=True)


def clear_marks(dir_path: str) -> None:
    """
    Args:
        dir_path: the compose project directory whose hard restart finished.
    """
    for mark in marks_found(dir_path):
        _clear_pending(mark)
