from __future__ import annotations

import contextlib
import io
import os
import signal
import tempfile
import threading
import time
from pathlib import Path
from unittest import TestCase, main, mock

from baudolo.backup import shell, volume
from baudolo.signals import END_REQUEST

LONG = ["sleep", "60"]


class TestEndRequest(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dump = Path(tmp.name) / "blog.gz"
        quiet = contextlib.redirect_stdout(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def signal_soon(self) -> None:
        timer = threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGTERM))
        timer.start()
        self.addCleanup(timer.join)

    def test_a_copy_a_probe_and_a_dump_end_with_the_signal(self) -> None:
        for name, command in (
            ("copy", lambda: shell.execute_shell_command(LONG)),
            ("probe", lambda: shell.execute_probe(LONG)),
            ("dump", lambda: shell.execute_to_gzip(LONG, str(self.dump))),
        ):
            with self.subTest(name), END_REQUEST.listening():
                started = time.monotonic()
                with (
                    self.assertRaises(shell.BackupError),
                    END_REQUEST.ending_children(),
                ):
                    self.signal_soon()
                    command()
                self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(list(self.dump.parent.iterdir()), [])

    def test_a_command_that_starts_after_the_signal_ends_too(self) -> None:
        started = time.monotonic()
        with (
            END_REQUEST.listening(),
            self.assertRaises(shell.BackupError),
            END_REQUEST.ending_children(),
        ):
            signal.raise_signal(signal.SIGTERM)
            shell.execute_shell_command(LONG)
        self.assertLess(time.monotonic() - started, 30)

    def test_a_command_outside_of_a_copy_runs_to_its_end(self) -> None:
        with END_REQUEST.listening():
            self.signal_soon()
            shell.execute_shell_command(["sleep", "1.5"])
            self.assertTrue(END_REQUEST.received)
            with self.assertRaisesRegex(InterruptedError, "SIGTERM"):
                END_REQUEST.refuse()

    def test_a_failure_with_a_signal_each_time_is_given_up(self) -> None:
        def fail() -> None:
            signal.raise_signal(signal.SIGTERM)
            raise shell.BackupError("no such image", 1)

        with END_REQUEST.listening(), self.assertRaises(shell.BackupError):
            shell.outlast_signals(fail, any_failure=False)

    def test_a_look_through_the_previous_copy_ends_with_the_signal(self) -> None:
        versions = self.dump.parent
        (versions / "20260101" / "data" / "files").mkdir(parents=True)
        with (
            END_REQUEST.listening(),
            mock.patch.object(volume, "execute_shell_command") as rsync,
            self.assertRaisesRegex(InterruptedError, "SIGTERM"),
        ):
            signal.raise_signal(signal.SIGTERM)
            volume.backup_volume(
                str(versions),
                "data",
                str(versions / "20260102" / "data"),
                authoritative=False,
                source=f"{versions}/",
            )
        rsync.assert_not_called()

    def test_a_signal_that_is_ignored_stays_ignored(self) -> None:
        before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGHUP, before)
        with END_REQUEST.listening():
            signal.raise_signal(signal.SIGHUP)
            self.assertFalse(END_REQUEST.received)

    def test_the_handlers_are_put_back(self) -> None:
        before = signal.getsignal(signal.SIGTERM)
        with END_REQUEST.listening():
            self.assertNotEqual(signal.getsignal(signal.SIGTERM), before)
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)


if __name__ == "__main__":
    main()
