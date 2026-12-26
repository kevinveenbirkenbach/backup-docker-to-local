"""Contract of where a backup run puts its directories."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dirval

from baudolo.backup import layout as mod
from baudolo.backup.shell import BackupError
from baudolo.backup.volume import get_last_backup_dir
from baudolo.restore.dumpfile import locate
from baudolo.restore.files import restore_volume_files
from baudolo.restore.paths import BackupPaths
from tests.unit.stamp.full_disk import full_disk


class TestVersionDirectory(unittest.TestCase):
    def test_it_creates_the_generation_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            created = mod.create_version_directory(tmp, "20260731020304")
            self.assertTrue(Path(created).is_dir())
            self.assertEqual(Path(created).name, "20260731020304")

    def test_it_refuses_a_generation_another_run_already_claimed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mod.create_version_directory(tmp, "20260731")
            with self.assertRaises(BackupError) as caught:
                mod.create_version_directory(tmp, "20260731")
            self.assertIn("20260731", str(caught.exception))

    def test_it_creates_missing_parents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            nested = str(Path(tmp) / "machine" / "repo")
            created = mod.create_version_directory(nested, "20260731")
            self.assertTrue(Path(created).is_dir())


class TestVolumeDirectory(unittest.TestCase):
    def test_it_nests_the_volume_under_the_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            created = mod.create_volume_directory(tmp, "postgres_data")
            self.assertEqual(Path(created).parent, Path(tmp))
            self.assertTrue(Path(created).is_dir())


class TestFolderThatCannotBeRemoved(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.versions = Path(tmp.name) / "machine" / "stack"
        self.whole = self.write("20260101")
        self.failed = self.write("20260102")
        self.saved = BackupPaths("demo", "machine", "20260102", "stack", tmp.name)

    def write(self, version: str) -> Path:
        volume = self.versions / version / "demo"
        (volume / "files").mkdir(parents=True)
        (volume / "sql").mkdir()
        (volume / "sql" / "appdb.backup.sql.gz").write_bytes(b"half")
        return volume

    def discard(self) -> str:
        stderr = io.StringIO()
        refused = BackupError("rm: Operation not permitted", 1)
        with (
            mock.patch.object(mod, "execute_shell_command", side_effect=refused),
            contextlib.redirect_stderr(stderr),
        ):
            mod.discard_volume_directory(str(self.failed))
        return stderr.getvalue()

    def test_a_later_run_links_to_the_generation_before_it(self) -> None:
        self.discard()
        found = get_last_backup_dir(str(self.versions), "demo", "")
        self.assertEqual(found, f"{self.whole / 'files'}/")

    def test_a_restore_finds_neither_its_files_nor_its_dump(self) -> None:
        self.discard()
        with (
            mock.patch("baudolo.restore.files.docker_volume_exists") as docker,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            docker.side_effect = AssertionError("the restore went on")
            self.assertEqual(restore_volume_files("demo", self.saved.files_dir()), 2)
        with self.assertRaises(FileNotFoundError):
            locate(self.saved.sql_file("appdb"))

    def test_the_report_names_the_folder_that_is_left(self) -> None:
        report = self.discard()
        (left,) = self.failed.parent.iterdir()
        self.assertIn(str(left), report)
        self.assertIn("Operation not permitted", report)

    def test_a_folder_that_cannot_be_marked_either_is_reported(self) -> None:
        with mock.patch.object(
            mod.pathlib.Path, "rename", side_effect=PermissionError("immutable")
        ):
            report = self.discard()
        self.assertIn(f"Do not restore from {self.failed}", report)
        self.assertIn("immutable", report)


class TestStamp(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.version_dir = Path(tmp.name)
        (self.version_dir / "demo").mkdir()

    def stamp_on_a_full_disk(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()), full_disk():
            mod.stamp_directory(str(self.version_dir))

    def test_a_stamp_that_was_written_in_part_does_not_stay(self) -> None:
        with self.assertRaises(OSError):
            self.stamp_on_a_full_disk()
        self.assertEqual([p.name for p in self.version_dir.iterdir()], ["demo"])

    def test_a_partial_stamp_that_cannot_be_removed_is_named(self) -> None:
        refused = PermissionError("read-only")
        with (
            mock.patch.object(mod.pathlib.Path, "unlink", side_effect=refused),
            self.assertRaisesRegex(OSError, "by hand") as caught,
        ):
            self.stamp_on_a_full_disk()
        (partial,) = (p for p in self.version_dir.iterdir() if p.name != "demo")
        self.assertIn(str(partial), str(caught.exception))
        self.assertIn("read-only", str(caught.exception))

    def test_a_whole_stamp_stays_valid(self) -> None:
        with contextlib.redirect_stdout(io.StringIO()):
            mod.stamp_directory(str(self.version_dir))
            with self.assertRaises(SystemExit) as caught:
                dirval.validate(str(self.version_dir))
        self.assertEqual(caught.exception.code, 0)


class TestMachineId(unittest.TestCase):
    def test_it_takes_the_hash_without_the_filename(self) -> None:
        digest = "a" * 64
        with mock.patch.object(
            mod, "execute_shell_command", return_value=[f"{digest}  /etc/machine-id"]
        ):
            self.assertEqual(mod.get_machine_id(), digest)


if __name__ == "__main__":
    unittest.main()
