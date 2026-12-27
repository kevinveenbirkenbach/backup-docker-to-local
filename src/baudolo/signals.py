from __future__ import annotations

import signal
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Iterator
    from types import FrameType

ENDING_SIGNALS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)
SIGNAL_EXIT_BASE = 128


class EndRequest:
    def __init__(self) -> None:
        self._signum = 0
        self.count = 0
        self._child: subprocess.Popen | None = None
        self._ends_children = False

    @property
    def received(self) -> bool:
        return self._signum != 0

    @property
    def reason(self) -> str:
        return f"{signal.Signals(self._signum).name} told the run to end"

    @property
    def exit_code(self) -> int:
        """
        Returns:
            0 without a signal, else the code a shell gives a program that the
            first signal ended.
        """
        return SIGNAL_EXIT_BASE + self._signum if self.received else 0

    def refuse(self) -> None:
        """
        Raises:
            InterruptedError: a signal told the run to end.
        """
        if self.received:
            raise InterruptedError(self.reason)

    def _receive(self, signum: int, _frame: FrameType | None) -> None:
        self._signum = self._signum or signum
        self.count += 1
        self._end_child()

    def _end_child(self) -> None:
        if self._ends_children and self._child is not None:
            self._child.kill()

    @contextmanager
    def listening(self) -> Iterator[None]:
        """
        Yields:
            While the block runs, a signal is noted instead of ending the
            process. One that is ignored stays ignored.
        """
        self._signum = 0
        replaced = {
            signum: signal.signal(signum, self._receive)
            for signum in ENDING_SIGNALS
            if signal.getsignal(signum) is not signal.SIG_IGN
        }
        try:
            yield
        finally:
            for signum, handler in replaced.items():
                signal.signal(signum, handler)

    @contextmanager
    def ending_children(self) -> Iterator[None]:
        """
        Yields:
            While the block runs, a signal ends the command it waits for.

        Raises:
            InterruptedError: a signal told the run to end before the block.
        """
        self.refuse()
        self._ends_children = True
        try:
            yield
        finally:
            self._ends_children = False

    @contextmanager
    def watching(self, process: subprocess.Popen) -> Iterator[None]:
        """
        Args:
            process: the command the block waits for.
        """
        self._child = process
        if self.received:
            self._end_child()
        try:
            yield
        finally:
            self._child = None


END_REQUEST = EndRequest()
