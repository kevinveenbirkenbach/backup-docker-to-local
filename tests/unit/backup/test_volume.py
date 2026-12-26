"""Contract of the rsync invocation that copies a volume."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from baudolo.backup import volume as mod
from baudolo.backup.shell import BackupError


class TestDetachedStore(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.mountpoint = tmp.name

    def test_an_empty_plain_volume_is_not_detached(self) -> None:
        self.assertFalse(mod.Backing(self.mountpoint).detached)

    def test_an_own_store_without_a_file_is_detached(self) -> None:
        for own in ({"options": {"type": "nfs"}}, {"driver": "rexray"}):
            with self.subTest(own=own):
                self.assertTrue(mod.Backing(self.mountpoint, **own).detached)

    def test_an_own_store_with_a_file_is_not_detached(self) -> None:
        (Path(self.mountpoint) / "data").touch()
        backing = mod.Backing(self.mountpoint, options={"type": "nfs"})
        self.assertFalse(backing.detached)

    def test_a_missing_or_unknown_mountpoint_is_detached(self) -> None:
        for mountpoint in ("", f"{self.mountpoint}/gone"):
            with self.subTest(mountpoint=mountpoint):
                self.assertTrue(mod.Backing(mountpoint, driver="rexray").detached)
        self.assertTrue(mod.Backing("").detached)

    def test_a_store_that_cannot_be_read_is_an_error(self) -> None:
        backing = mod.Backing(self.mountpoint, driver="rexray", name="shared")
        with (
            mock.patch.object(mod.os, "scandir", side_effect=OSError("stale handle")),
            self.assertRaisesRegex(BackupError, "shared"),
        ):
            _ = backing.detached


class TestBackupVolume(unittest.TestCase):
    def copy(self, **kwargs) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            defaults = {
                "versions_dir": tmp,
                "volume_name": "demo",
                "volume_dir": str(Path(tmp) / "gen" / "demo"),
                "authoritative": False,
                "source": "/var/lib/docker/volumes/demo/_data/",
            }
            defaults.update(kwargs)
            with mock.patch.object(mod, "execute_shell_command") as run:
                mod.backup_volume(
                    defaults.pop("versions_dir"),
                    defaults.pop("volume_name"),
                    defaults.pop("volume_dir"),
                    **defaults,
                )
            return run.call_args[0][0]

    def test_the_quick_check_pass_carries_no_checksum(self) -> None:
        self.assertNotIn("--checksum", self.copy(authoritative=False))

    def test_the_authoritative_pass_compares_by_content(self) -> None:
        self.assertIn("--checksum", self.copy(authoritative=True))

    def test_it_reads_from_the_given_source(self) -> None:
        command = self.copy(source="/snapshot/volumes/demo/_data/")
        self.assertIn("/snapshot/volumes/demo/_data/", command)

    def test_it_always_deletes_what_the_source_no_longer_has(self) -> None:
        self.assertIn("--delete", self.copy())

    def test_it_carries_no_kernel_objects_into_a_generation(self) -> None:
        self.assertIn("--no-D", self.copy())

    def test_it_stores_the_metadata_a_restore_has_to_give_back(self) -> None:
        self.assertIn("-aHAX", self.copy())

    def test_it_keeps_no_twin_of_what_the_second_pass_replaces(self) -> None:
        command = self.copy(authoritative=True)
        self.assertEqual(command[:3], ["rsync", "-aHAX", "-P"])
        self.assertNotIn("--backup", command)

    def test_it_creates_the_destination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "gen" / "demo"
            with mock.patch.object(mod, "execute_shell_command"):
                mod.backup_volume(
                    tmp, "demo", str(dest), authoritative=False, source="/src/"
                )
            self.assertTrue((dest / "files").is_dir())

    def fail(self, returncode: int) -> None:
        error = BackupError("Output: file has vanished", returncode)
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(mod, "execute_shell_command", side_effect=error),
        ):
            mod.backup_volume(
                tmp, "demo", f"{tmp}/gen/demo", authoritative=False, source="/src/"
            )

    def test_a_file_that_vanished_on_the_way_is_no_failure(self) -> None:
        self.fail(24)

    def test_a_file_name_does_not_excuse_a_partial_copy(self) -> None:
        with self.assertRaises(BackupError):
            self.fail(23)

    def test_source_is_required(self) -> None:
        with self.assertRaises(TypeError):
            mod.backup_volume("/v", "demo", "/d", authoritative=False)

    def test_authoritative_is_required(self) -> None:
        with self.assertRaises(TypeError):
            mod.backup_volume("/v", "demo", "/d", source="/src/")


class TestSymlinkInThePreviousGeneration(unittest.TestCase):
    WHEN = 1_700_000_000

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.outside = self.write("outside/secret", b"OUTSIDE!")
        self.volume = self.root / "volume"
        self.kept = self.write("volume/kept", b"kept")
        self.versions = self.root / "versions"
        self.previous = self.versions / "20260101/demo/files"
        self.previous.mkdir(parents=True)
        (self.previous / "d").symlink_to(self.outside.parent)
        self.files = self.versions / "20260102/demo/files"

    def write(self, name: str, content: bytes) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        path.chmod(0o600)
        os.utime(path, (self.WHEN, self.WHEN))
        return path

    def backup(self, *, authoritative: bool = False) -> None:
        mod.backup_volume(
            str(self.versions),
            "demo",
            str(self.files.parent),
            authoritative=authoritative,
            source=f"{self.volume}/",
        )

    def assert_own_copy(self) -> None:
        copied = self.files / "d/secret"
        self.assertEqual(copied.read_bytes(), b"INSIDE!!")
        self.assertFalse(copied.samefile(self.outside))
        self.assertEqual((self.files / "kept").read_bytes(), b"kept")

    def test_a_folder_in_its_place_is_copied_from_the_volume(self) -> None:
        self.write("volume/d/secret", b"INSIDE!!")
        for authoritative in (False, True):
            with self.subTest(authoritative=authoritative):
                self.backup(authoritative=authoritative)
                self.assert_own_copy()

    def backup_while_the_folder_appears(self, error: BackupError | None) -> list:
        run = mod.execute_shell_command
        calls = []

        def changing(command: list[str]) -> None:
            calls.append(command)
            if len(calls) == 1:
                self.write("volume/d/secret", b"INSIDE!!")
            run(command)
            if error is not None and len(calls) == 1:
                raise error

        with mock.patch.object(mod, "execute_shell_command", side_effect=changing):
            self.backup()
        return calls

    def test_a_folder_that_appears_during_the_copy_is_copied_again(self) -> None:
        calls = self.backup_while_the_folder_appears(None)
        self.assertEqual([call[0] for call in calls], ["rsync", "rm", "rsync"])
        self.assert_own_copy()

    def test_a_copy_is_no_previous_generation_before_its_check(self) -> None:
        found = []

        def looking(_command: list[str]) -> None:
            found.append(mod.get_last_backup_dir(str(self.versions), "demo", ""))

        with mock.patch.object(mod, "execute_shell_command", side_effect=looking):
            self.backup()
        self.assertEqual(found, [f"{self.previous}/"])
        self.assertEqual(
            mod.get_last_backup_dir(str(self.versions), "demo", ""), f"{self.files}/"
        )

    def test_an_interrupted_copy_is_no_previous_generation(self) -> None:
        with (
            mock.patch.object(
                mod, "execute_shell_command", side_effect=KeyboardInterrupt
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.backup()
        self.assertEqual(
            mod.get_last_backup_dir(str(self.versions), "demo", ""),
            f"{self.previous}/",
        )

    def test_a_failed_copy_leaves_nothing_from_outside(self) -> None:
        with self.assertRaises(BackupError):
            self.backup_while_the_folder_appears(BackupError("partial", 23))
        self.assertFalse(self.files.exists())

    def test_an_unchanged_symlink_keeps_the_copy_incremental(self) -> None:
        (self.volume / "d").symlink_to(self.outside.parent)
        old = self.previous / "kept"
        old.write_bytes(b"kept")
        old.chmod(0o600)
        os.utime(old, (self.WHEN, self.WHEN))
        self.backup()
        self.assertTrue((self.files / "kept").samefile(old))
        self.assertTrue((self.files / "d").is_symlink())

    def test_a_previous_generation_it_cannot_read_is_left_out(self) -> None:
        self.write("volume/d/secret", b"INSIDE!!")
        with mock.patch.object(mod, "symlinks", side_effect=OSError(36, "too long")):
            self.backup()
        self.assert_own_copy()


class TestFolderCheck(unittest.TestCase):
    def test_a_path_it_cannot_read_counts_as_a_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(mod.has_folder_at(tmp, ["a" * 300]))

    def test_a_missing_path_and_a_file_are_no_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "file").touch()
            self.assertFalse(mod.has_folder_at(tmp, ["missing", "file", "file/below"]))


class TestSymlinks(unittest.TestCase):
    def test_it_finds_every_symlink_and_follows_none(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp)
            (tree / "a/b").mkdir(parents=True)
            (tree / "a/file").touch()
            (tree / "a/b/up").symlink_to(tree)
            (tree / "a/broken").symlink_to("nowhere")
            self.assertEqual(sorted(mod.symlinks(f"{tmp}/")), ["a/b/up", "a/broken"])


class TestLastBackupDir(unittest.TestCase):
    def test_it_ignores_the_generation_being_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            current = Path(tmp) / "20260101" / "demo" / "files"
            current.mkdir(parents=True)
            found = mod.get_last_backup_dir(tmp, "demo", str(current) + "/")
            self.assertIsNone(found)

    def test_it_finds_the_previous_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            older = Path(tmp) / "20260101" / "demo" / "files"
            older.mkdir(parents=True)
            current = Path(tmp) / "20260102" / "demo" / "files"
            current.mkdir(parents=True)
            found = mod.get_last_backup_dir(tmp, "demo", str(current) + "/")
            self.assertEqual(found, str(older) + "/")

    def test_a_first_run_has_no_predecessor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(mod.get_last_backup_dir(tmp, "demo", f"{tmp}/x/"))


if __name__ == "__main__":
    unittest.main()
