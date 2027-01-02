from __future__ import annotations

import os
import stat
from pathlib import Path

from baudolo.signals import END_REQUEST

READ_BYTES = 1 << 20
OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def _raise(error: OSError) -> None:
    raise error


def _same_content(original: Path, name: str, folder: int) -> bool:
    with (
        os.fdopen(os.open(original, OPEN_FLAGS), "rb") as left,
        os.fdopen(os.open(name, OPEN_FLAGS, dir_fd=folder), "rb") as right,
    ):
        while True:
            END_REQUEST.refuse()
            piece = left.read(READ_BYTES)
            if piece != right.read(READ_BYTES):
                return False
            if not piece:
                return True


def _is_stale(original: Path, name: str, folder: int, since: float) -> bool:
    copied = os.stat(name, dir_fd=folder, follow_symlinks=False)
    try:
        found = original.lstat()
        return (
            stat.S_ISREG(copied.st_mode)
            and stat.S_ISREG(found.st_mode)
            and found.st_ctime >= since
            and not _same_content(original, name, folder)
        )
    except (FileNotFoundError, NotADirectoryError):
        return False


def drop_stale(source: str, copy: str, since: float) -> int:
    """
    Args:
        source: the folder that was copied.
        copy: its copy, walked without following a symlink.
        since: the first ctime that counts, in seconds since the epoch. Files of
            *source* with an older one are not read.

    Returns:
        How many files of *copy* were removed because their content differed.

    Raises:
        InterruptedError: a signal told the run to end.
        OSError: a file could not be read.
    """
    dropped = 0
    for path, _folders, names, folder in os.fwalk(copy, onerror=_raise):
        original = Path(source) / os.path.relpath(path, copy)
        for name in names:
            END_REQUEST.refuse()
            if _is_stale(original / name, name, folder, since):
                os.unlink(name, dir_fd=folder)
                dropped += 1
    return dropped
