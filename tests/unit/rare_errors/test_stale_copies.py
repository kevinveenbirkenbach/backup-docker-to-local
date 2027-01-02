from __future__ import annotations

import os
import signal
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase, main, mock

from baudolo import stale
from baudolo.backup import volume
from baudolo.backup.shell import BackupError
from baudolo.generation import COMPARED_FILE
from baudolo.signals import END_REQUEST

NOW = datetime.now(timezone.utc).astimezone()
WHEN = 1_700_000_000
LATER_THAN_EVERY_FILE = 2 * volume.CTIME_MARGIN_SECONDS
DEEPER_THAN_PYTHON_RECURSES = 1100


class StaleTest(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.volume = Path(tmp.name) / "volume"
        self.versions = Path(tmp.name) / "versions"
        self.files = self.generation(NOW)
        self.write("kept", b"kept")
        self.write("folder/log", b"first")
        self.read: list[str] = []
        same_content = stale._same_content

        def reading(original: Path, copied: str) -> bool:
            self.read.append(os.path.relpath(original, self.volume))
            return same_content(original, copied)

        patched = mock.patch.object(stale, "_same_content", side_effect=reading)
        patched.start()
        self.addCleanup(patched.stop)

    def generation(self, began: datetime) -> Path:
        name = began.strftime("%Y%m%d%H%M%S")
        return self.versions / name / "demo" / "files"

    def write(self, name: str, content: bytes) -> Path:
        path = self.volume / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        os.utime(path, (WHEN, WHEN))
        return path

    def copy(self, files: Path | None = None) -> None:
        volume.backup_volume(
            str(self.versions),
            "demo",
            str((files or self.files).parent),
            source=f"{self.volume}/",
            authoritative=False,
        )


class TestStoppedCopy(StaleTest):
    def copy_stopped(self, began: float) -> None:
        volume.backup_changes(
            str(self.versions),
            "demo",
            str(self.files.parent),
            source=f"{self.volume}/",
            copied_since=began,
        )

    def test_a_file_changed_within_the_same_second_is_copied_again(self) -> None:
        began = time.time()
        self.copy()
        self.write("folder/log", b"other")
        self.copy_stopped(began)
        self.assertEqual((self.files / "folder/log").read_bytes(), b"other")

    def test_all_names_of_one_file_are_copied_again(self) -> None:
        os.link(self.volume / "kept", self.volume / "twin")
        began = time.time()
        self.copy()
        self.write("kept", b"KEPT")
        self.copy_stopped(began)
        self.assertEqual((self.files / "twin").read_bytes(), b"KEPT")
        self.assertTrue((self.files / "twin").samefile(self.files / "kept"))

    def test_a_file_that_did_not_change_since_is_not_read(self) -> None:
        self.copy()
        with mock.patch.object(volume, "execute_shell_command") as rsync:
            self.copy_stopped(time.time() + LATER_THAN_EVERY_FILE)
        self.assertEqual(self.read, [])
        ((command,),) = [call.args for call in rsync.call_args_list]
        self.assertNotIn("--checksum", command)

    def test_only_the_files_that_changed_since_are_read(self) -> None:
        self.copy()
        time.sleep(0.1)
        began = time.time()
        time.sleep(0.1)
        self.write("folder/log", b"other")
        with mock.patch.object(volume, "CTIME_MARGIN_SECONDS", 0):
            self.copy_stopped(began)
        self.assertEqual(self.read, ["folder/log"])
        self.assertEqual((self.files / "folder/log").read_bytes(), b"other")

    def test_a_disk_without_nanoseconds_copies_nothing_again(self) -> None:
        os.utime(self.volume / "kept", ns=(WHEN * 10**9, WHEN * 10**9 + 123_456_789))
        began = time.time()
        self.copy()
        copied = self.files / "kept"
        os.utime(copied, (WHEN, WHEN))
        before = copied.stat().st_ino
        self.copy_stopped(began)
        self.assertEqual(copied.stat().st_ino, before)

    def test_a_signal_ends_the_comparison(self) -> None:
        began = time.time()
        self.copy()
        with (
            mock.patch.object(END_REQUEST, "_signum", 0),
            END_REQUEST.listening(),
            mock.patch.object(volume, "execute_shell_command"),
            self.assertRaisesRegex(InterruptedError, "SIGTERM"),
        ):
            signal.raise_signal(signal.SIGTERM)
            self.copy_stopped(began)

    def test_a_file_that_cannot_be_read_fails_the_copy(self) -> None:
        began = time.time()
        self.copy()
        with (
            mock.patch.object(stale, "_same_content", side_effect=OSError(5, "I/O")),
            self.assertRaisesRegex(BackupError, "cannot compare"),
        ):
            self.copy_stopped(began)


class TestClockSetBack(TestCase):
    def set_back_by(self, seconds: float) -> bool:
        return volume.clock_set_back(time.time() + seconds, time.monotonic())

    def test_a_step_beyond_the_margin_is_noticed(self) -> None:
        self.assertTrue(self.set_back_by(LATER_THAN_EVERY_FILE))

    def test_a_step_within_the_margin_is_covered_by_it(self) -> None:
        self.assertFalse(self.set_back_by(volume.CTIME_MARGIN_SECONDS / 2))

    def test_a_step_forward_hides_no_change(self) -> None:
        self.assertFalse(self.set_back_by(-LATER_THAN_EVERY_FILE))


class TestPreviousGeneration(StaleTest):
    def setUp(self) -> None:
        super().setUp()
        self.previous = self.generation(NOW - timedelta(hours=1))
        self.copy(self.previous)
        self.mark = self.previous.parent / COMPARED_FILE

    def test_a_file_changed_between_two_runs_is_copied_while_running(self) -> None:
        self.write("folder/log", b"other")
        self.copy()
        self.assertEqual((self.files / "folder/log").read_bytes(), b"other")
        self.assertEqual((self.previous / "folder/log").read_bytes(), b"first")
        self.assertTrue((self.files / "kept").samefile(self.previous / "kept"))

    def test_a_file_that_did_not_change_between_two_runs_is_not_read(self) -> None:
        with mock.patch.object(volume, "BASE_MARGIN_SECONDS", -LATER_THAN_EVERY_FILE):
            self.copy()
        self.assertEqual(self.read, [])

    def test_a_copy_that_was_not_compared_to_its_end_is_not_trusted(self) -> None:
        self.write("folder/log", b"other")
        middle = self.generation(NOW - timedelta(minutes=30))
        with (
            mock.patch.object(stale, "_same_content", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.copy(middle)
        self.assertEqual((middle / "folder/log").read_bytes(), b"first")
        self.copies_right_although_no_ctime_is_new()

    def test_a_copy_from_an_older_version_is_not_trusted(self) -> None:
        self.write("folder/log", b"other")
        self.mark.unlink()
        self.copies_right_although_no_ctime_is_new()

    def test_a_copy_from_the_future_is_not_trusted(self) -> None:
        self.write("folder/log", b"other")
        self.mark.write_text(f"{time.time() + LATER_THAN_EVERY_FILE}\n")
        self.copies_right_although_no_ctime_is_new()

    def copies_right_although_no_ctime_is_new(self) -> None:
        with mock.patch.object(volume, "BASE_MARGIN_SECONDS", -LATER_THAN_EVERY_FILE):
            self.copy()
        self.assertEqual((self.files / "folder/log").read_bytes(), b"other")


class TestDropStale(StaleTest):
    def test_nothing_outside_of_the_copy_is_removed(self) -> None:
        outside = self.write("../outside/secret", b"OUTSIDE!")
        self.write("link/secret", b"INSIDE!!")
        self.files.mkdir(parents=True)
        (self.files / "link").symlink_to(outside.parent)
        dropped = stale.drop_stale(str(self.volume), str(self.files), 0)
        self.assertEqual(dropped, 0)
        self.assertEqual(outside.read_bytes(), b"OUTSIDE!")

    def test_a_very_deep_folder_is_compared_to_its_end(self) -> None:
        trees = self.volume.parent / "deep"
        self.addCleanup(subprocess.run, ["rm", "-rf", "--", str(trees)], check=True)
        for name, content in (("source", b"other"), ("copy", b"first")):
            folder = trees / name
            folder.mkdir(parents=True)
            for _ in range(DEEPER_THAN_PYTHON_RECURSES):
                folder /= "d"
                folder.mkdir()
            (folder / "file").write_bytes(content)
        dropped = stale.drop_stale(str(trees / "source"), str(trees / "copy"), 0)
        self.assertEqual(dropped, 1)

    def test_a_pipe_in_the_place_of_a_file_does_not_hold_the_run(self) -> None:
        self.copy()
        (self.volume / "kept").unlink()
        os.mkfifo(self.volume / "kept")
        dropped = stale.drop_stale(str(self.volume), str(self.files), 0)
        self.assertEqual(dropped, 0)


if __name__ == "__main__":
    main()
