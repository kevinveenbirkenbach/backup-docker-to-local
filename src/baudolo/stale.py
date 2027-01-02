from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from baudolo.signals import END_REQUEST

if TYPE_CHECKING:
    from collections.abc import Iterator

READ_BYTES = 1 << 20
OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def entries_below(tree: str) -> Iterator[os.DirEntry[str]]:
    """
    Args:
        tree: the folder to walk, without following a symlink.

    Yields:
        Every entry below *tree* that is no folder.

    Raises:
        InterruptedError: a signal told the run to end.
        OSError: a folder could not be read.
    """
    pending = [tree]
    while pending:
        END_REQUEST.refuse()
        with os.scandir(pending.pop()) as found:
            entries = list(found)
        for entry in entries:
            if entry.is_dir(follow_symlinks=False):
                pending.append(entry.path)
            else:
                yield entry


def _same_content(original: Path, copied: str) -> bool:
    with (
        os.fdopen(os.open(original, OPEN_FLAGS), "rb") as left,
        os.fdopen(os.open(copied, OPEN_FLAGS), "rb") as right,
    ):
        while True:
            END_REQUEST.refuse()
            piece = left.read(READ_BYTES)
            if piece != right.read(READ_BYTES):
                return False
            if not piece:
                return True


def _is_stale(original: Path, copied: os.DirEntry[str], since: float) -> bool:
    try:
        found = original.lstat()
        return (
            copied.is_file(follow_symlinks=False)
            and stat.S_ISREG(found.st_mode)
            and found.st_ctime >= since
            and not _same_content(original, copied.path)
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
    for copied in entries_below(copy):
        END_REQUEST.refuse()
        original = Path(source) / os.path.relpath(copied.path, copy)
        if _is_stale(original, copied, since):
            Path(copied.path).unlink()
            dropped += 1
    return dropped
