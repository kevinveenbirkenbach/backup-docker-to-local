from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import TYPE_CHECKING
from unittest import mock

from baudolo.backup import app, layout
from baudolo.backup.dumps import VolumeOutcome
from baudolo.backup.shell import BackupError
from baudolo.backup.volume import Backing
from baudolo.generation import MANIFEST_FILE
from tests.unit.stamp.full_disk import full_disk

from . import REQUIRED_PAIRS

if TYPE_CHECKING:
    from collections.abc import Callable

BROKEN = "broken"
LATER = "later"
PROBE_ERROR = "docker exec probe exited 1"
UNCOPIED = "uncopied"
DETACHED = "detached"


def command_line(backups_dir: str, extra: str) -> list[str]:
    argv = ["baudolo"]
    for flag, value in REQUIRED_PAIRS:
        argv += [flag, backups_dir if flag == "--backups-dir" else value]
    if extra:
        argv.append(extra)
    return argv


def drive(
    backups_dir: str,
    volumes: list[str],
    dump_error: Exception,
    *,
    extra: str = "",
    overrides: dict | None = None,
) -> dict:
    """Run main() over real generation directories and stubbed docker calls.

    Args:
        backups_dir: real directory the generation is written into.
        volumes: the volumes docker reports.
        dump_error: what the dump step raises for the volume ``BROKEN``, after
            leaving a partial file in its directory.
        extra: one more flag of the command line.
        overrides: names in ``app`` replaced after the stubs below.

    Returns:
        ``rc`` main's return value, ``copied`` the volumes whose files were
        copied, ``entries`` and ``volumes`` the generation's entries and its
        manifest volumes, ``stamped`` the entries at stamp time or None without
        a stamp, ``stderr`` what main wrote there.
    """
    argv = command_line(backups_dir, extra)
    copied: list[str] = []
    stamped: list[list[str]] = []

    def entries(version_dir: str | Path) -> list[str]:
        return sorted(path.name for path in Path(version_dir).iterdir())

    def dumps(*, containers, vol_dir, databases_df, database_containers):
        if Path(vol_dir).name == BROKEN:
            Path(vol_dir).mkdir()
            (Path(vol_dir) / "partial.sql.gz").write_bytes(b"half")
            raise dump_error
        return VolumeOutcome(database=False, dumped=False)

    def copy(_versions_dir, volume_name, _volume_dir, **_given):
        if volume_name == UNCOPIED:
            raise BackupError("rsync exit code 23")
        copied.append(volume_name)

    def inspect(volume_name):
        return Backing("" if volume_name == DETACHED else "/data")

    stderr = io.StringIO()
    with (
        mock.patch("sys.argv", argv),
        mock.patch.object(app, "get_machine_id", return_value="machine"),
        mock.patch.object(app, "load_databases_df", return_value=None),
        mock.patch.object(app, "docker_volume_names", return_value=volumes),
        mock.patch.object(app, "containers_using_volume", return_value=["c"]),
        mock.patch.object(app, "volume_is_fully_ignored", return_value=False),
        mock.patch.object(app, "backup_dumps_for_volume", side_effect=dumps),
        mock.patch.object(app, "inspect_backing", side_effect=inspect),
        mock.patch.object(app, "backup_volume", side_effect=copy),
        mock.patch.object(app, "backup_changes", side_effect=copy),
        mock.patch.object(
            app,
            "stamp_directory",
            side_effect=lambda path: stamped.append(entries(path)),
        ),
        mock.patch.object(app, "handle_docker_compose_services", return_value=[]),
        mock.patch.multiple(app, **overrides)
        if overrides
        else contextlib.nullcontext(),
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(stderr),
    ):
        rc = app.main()
    (manifest,) = Path(backups_dir).rglob(MANIFEST_FILE)
    return {
        "rc": rc,
        "copied": copied,
        "entries": entries(manifest.parent),
        "volumes": sorted(json.loads(manifest.read_text())["volumes"]),
        "stamped": stamped[0] if stamped else None,
        "stderr": stderr.getvalue(),
    }


class TestVolumeFailure(unittest.TestCase):
    def setUp(self) -> None:
        keep_running = mock.patch.object(app, "requires_stop", return_value=False)
        keep_running.start()
        self.addCleanup(keep_running.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.backups_dir = tmp.name

    def run_over(self, *volumes: str) -> dict:
        error = BackupError(PROBE_ERROR, returncode=1)
        return drive(self.backups_dir, list(volumes), error)

    def test_the_run_exits_non_zero(self) -> None:
        self.assertNotEqual(self.run_over(BROKEN, LATER)["rc"], 0)

    def test_a_later_volume_is_still_copied(self) -> None:
        self.assertEqual(self.run_over(BROKEN, LATER)["copied"], [LATER])

    def test_a_volume_after_a_failed_copy_is_still_copied(self) -> None:
        run = self.run_over(UNCOPIED, LATER)
        self.assertNotEqual(run["rc"], 0)
        self.assertEqual((run["copied"], run["volumes"]), ([LATER], [LATER]))
        self.assertIsNone(run["stamped"])

    def test_a_volume_that_shows_no_store_is_left_out_without_a_failure(self) -> None:
        run = self.run_over(DETACHED, LATER)
        self.assertEqual(run["rc"], 0)
        self.assertEqual((run["copied"], run["volumes"]), ([LATER], [LATER]))
        self.assertEqual(run["stamped"], sorted([LATER, MANIFEST_FILE]))

    def test_a_store_this_run_unmounted_for_another_volume_is_a_failure(self) -> None:
        self.assert_failed(self.run_with_stops("--shutdown", lambda *_: None))

    def test_a_store_of_a_container_that_does_not_start_is_a_failure(self) -> None:
        def change(_containers, status):
            if status == "start":
                raise BackupError("docker start exit code 1")

        self.assert_failed(self.run_with_stops("", change))

    def test_a_store_without_a_container_is_no_failure_after_a_stop(self) -> None:
        run = self.run_with_stops("", lambda *_: None)
        self.assertEqual((run["rc"], run["volumes"]), (0, [LATER]))

    def run_with_stops(self, extra: str, change: Callable[..., None]) -> dict:
        with (
            mock.patch.object(app, "filter_stoppable", return_value=["c"]),
            mock.patch.object(app, "change_containers_status", side_effect=change),
            mock.patch.object(app, "requires_stop", return_value=True),
        ):
            error = BackupError(PROBE_ERROR)
            return drive(self.backups_dir, [LATER, DETACHED], error, extra=extra)

    def assert_failed(self, run: dict) -> None:
        self.assertNotEqual(run["rc"], 0)
        self.assertEqual(run["volumes"], [LATER])
        self.assertIsNone(run["stamped"])

    def test_the_generation_holds_nothing_of_the_failed_volume(self) -> None:
        run = self.run_over(BROKEN, LATER)
        self.assertEqual(run["entries"], sorted([LATER, MANIFEST_FILE]))
        self.assertEqual(run["volumes"], [LATER])

    def test_a_generation_with_a_failed_volume_gets_no_stamp(self) -> None:
        self.assertIsNone(self.run_over(LATER, BROKEN)["stamped"])

    def test_a_generation_without_any_volume_gets_no_stamp(self) -> None:
        run = self.run_over()
        self.assertIsNone(run["stamped"])
        self.assertIn("no stamp", run["stderr"])

    def test_the_stamp_of_a_whole_generation_covers_its_manifest(self) -> None:
        run = self.run_over(LATER)
        self.assertEqual(run["rc"], 0)
        self.assertEqual(run["stamped"], sorted([LATER, MANIFEST_FILE]))

    def test_the_failure_is_logged_with_volume_and_error(self) -> None:
        stderr = self.run_over(BROKEN, LATER)["stderr"]
        self.assertIn(BROKEN, stderr)
        self.assertIn(PROBE_ERROR, stderr)

    def test_an_error_other_than_backup_error_still_aborts_the_run(self) -> None:
        with self.assertRaises(RuntimeError):
            drive(self.backups_dir, [BROKEN, LATER], RuntimeError("bug"))
        self.assertEqual(list(Path(self.backups_dir).rglob(MANIFEST_FILE)), [])

    def run_with(self, volumes: list[str], **overrides) -> dict:
        error = BackupError(PROBE_ERROR, returncode=1)
        return drive(self.backups_dir, volumes, error, overrides=overrides)

    def test_a_folder_that_cannot_be_created_fails_only_its_volume(self) -> None:
        real = app.create_volume_directory

        def create(version_dir, volume_name):
            if volume_name == "uncreated":
                raise OSError(28, "No space left on device")
            return real(version_dir, volume_name)

        run = self.run_with(["uncreated", LATER], create_volume_directory=create)
        self.assertEqual((run["rc"], run["volumes"]), (1, [LATER]))
        self.assertEqual(run["entries"], sorted([LATER, MANIFEST_FILE]))

    def test_a_failed_ignore_check_leaves_out_only_its_volume(self) -> None:
        check = mock.Mock(
            side_effect=[BackupError("docker inspect exit code 1"), False]
        )
        run = self.run_with(["unchecked", LATER], volume_is_fully_ignored=check)
        self.assertEqual((run["rc"], run["volumes"]), (1, [LATER]))
        self.assertEqual(run["entries"], sorted([LATER, MANIFEST_FILE]))

    def test_a_stamp_that_cannot_be_written_fails_the_finished_run(self) -> None:
        unencodable = UnicodeEncodeError("utf-8", "\udcff", 0, 1, "surrogates")
        stamp = mock.Mock(side_effect=unencodable)
        run = self.run_with([LATER], stamp_directory=stamp)
        self.assertEqual((run["rc"], run["volumes"]), (1, [LATER]))
        self.assertIn("no stamp", run["stderr"])

    def test_a_file_name_that_is_not_utf8_gets_no_stamp(self) -> None:
        (Path(self.backups_dir) / os.fsdecode(b"\xff")).touch()
        outcomes = {LATER: VolumeOutcome(database=False, dumped=False)}
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertFalse(app.finish_generation(self.backups_dir, outcomes, []))

    def test_a_manifest_that_cannot_be_written_costs_the_stamp(self) -> None:
        outcomes = {LATER: VolumeOutcome(database=False, dumped=False)}
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), full_disk():
            stamped = app.finish_generation(self.backups_dir, outcomes, [])
        self.assertFalse(stamped)
        self.assertEqual(list(Path(self.backups_dir).iterdir()), [])
        self.assertIn("no stamp", stderr.getvalue())

    def test_a_volume_in_the_place_of_the_stamp_costs_only_the_stamp(self) -> None:
        taken = Path(self.backups_dir) / "directory_stemp.json"
        taken.mkdir()
        (taken / "files").mkdir()
        outcomes = {taken.name: VolumeOutcome(database=False, dumped=False)}
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertFalse(app.finish_generation(self.backups_dir, outcomes, []))
        self.assertTrue((taken / "files").is_dir())

    def test_a_folder_that_cannot_be_removed_does_not_end_the_run(self) -> None:
        refused = BackupError("rm exit code 1")
        with mock.patch.object(layout, "execute_shell_command", side_effect=refused):
            run = self.run_over(BROKEN, LATER)
        self.assertEqual((run["rc"], run["copied"]), (1, [LATER]))
        self.assertIn("could not be removed", run["stderr"])


if __name__ == "__main__":
    unittest.main()
