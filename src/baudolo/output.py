from __future__ import annotations

import os
import select
import sys
from contextlib import (
    ExitStack,
    contextmanager,
    redirect_stderr,
    redirect_stdout,
    suppress,
)
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

STANDARD_FDS = (1, 2)
UNREAD = select.POLLERR | select.POLLHUP


def drop_unread_output() -> None:
    """Point stdout and stderr to the null device when their reader has gone."""
    poll = select.poll()
    for fd in STANDARD_FDS:
        poll.register(fd, 0)
    for fd, event in poll.poll(0):
        if event & UNREAD:
            with suppress(OSError), Path(os.devnull).open("wb") as null:
                os.dup2(null.fileno(), fd)


class LastingStream:
    """
    Args:
        stream: where the text goes. Text that cannot be written there is lost,
            and no error ends the caller.
    """

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def write(self, text: str) -> int:
        self._attempt(partial(self._stream.write, text))
        return len(text)

    def flush(self) -> None:
        self._attempt(self._stream.flush)

    def _attempt(self, action: Callable[[], object]) -> None:
        try:
            action()
        except OSError:
            drop_unread_output()


def _flush_or_discard(stream: TextIO) -> None:
    """
    Args:
        stream: flushed now. When that fails, its file descriptor gets the null
            device, so that the interpreter does not exit with 120.
    """
    try:
        stream.flush()
    except OSError:
        with suppress(OSError), Path(os.devnull).open("wb") as null:
            os.dup2(null.fileno(), stream.fileno())


@contextmanager
def lasting_output() -> Iterator[None]:
    """
    Yields:
        While the block runs, a print that fails ends nothing, and what cannot
        be written at its end does not change the exit code.
    """
    with ExitStack() as stack:
        for redirect, stream in (
            (redirect_stdout, sys.stdout),
            (redirect_stderr, sys.stderr),
        ):
            if stream is not None:
                stack.callback(_flush_or_discard, stream)
                stack.enter_context(redirect(LastingStream(stream)))
        yield
