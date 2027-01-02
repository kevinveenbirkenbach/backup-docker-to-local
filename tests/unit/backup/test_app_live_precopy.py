"""Contract of app.main's live copy when no snapshot is taken."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from baudolo.backup import app
from baudolo.backup.shell import BackupError
from baudolo.backup.volume import Backing

from . import BASE_ARGV


def drive(
    *,
    stop: bool,
    fail_live: bool,
    fail_stopped: bool = False,
    fail_status: str | None = None,
    backing: Backing | None = None,
) -> tuple[int, list[str]]:
    """Run main() over one volume with one container.

    Args:
        stop: the container has to stop for the copy.
        fail_live: the live copy fails.
        fail_stopped: the copy with the container stopped fails.
        fail_status: the change of the container that fails, stop or start.
        backing: the volume; a store of its own loses its files on the stop,
            as docker unmounts it then.

    Returns:
        The exit code, and the copies and container changes in their order.
    """
    backing = backing or Backing("/var/lib/docker/volumes/vol/_data")
    events: list[str] = []

    def record(versions_dir, volume_name, volume_dir, *, authoritative, source):
        events.append("authoritative" if authoritative else "live")
        if fail_stopped if authoritative else fail_live:
            raise BackupError("rsync exit code 23")

    def record_changes(versions_dir, volume_name, volume_dir, *, source, copied_since):
        events.append("changed")
        if fail_stopped:
            raise BackupError("rsync exit code 23")

    def change(containers, status):
        events.append(status)
        if status == fail_status:
            raise BackupError(f"docker {status} exit code 1")
        if status == "stop" and backing.options:
            for path in Path(backing.mountpoint).iterdir():
                path.unlink()

    with (
        mock.patch("sys.argv", BASE_ARGV),
        mock.patch.object(app, "get_machine_id", return_value="machine"),
        mock.patch.object(app, "create_version_directory", return_value="/gen"),
        mock.patch.object(app, "create_volume_directory", return_value="/gen/vol"),
        mock.patch.object(app, "load_databases_df", return_value=None),
        mock.patch.object(app, "docker_volume_names", return_value=["vol"]),
        mock.patch.object(app, "containers_using_volume", return_value=["c"]),
        mock.patch.object(app, "volume_is_fully_ignored", return_value=False),
        mock.patch.object(app, "backup_dumps_for_volume", return_value=(False, False)),
        mock.patch.object(
            app,
            "discard_volume_directory",
            side_effect=lambda _: events.append("discard"),
        ),
        mock.patch.object(app, "inspect_backing", return_value=backing),
        mock.patch.object(app, "requires_stop", return_value=stop),
        mock.patch.object(app, "filter_stoppable", return_value=["c"]),
        mock.patch.object(app, "change_containers_status", side_effect=change),
        mock.patch.object(app, "write_manifest"),
        mock.patch.object(app, "stamp_directory"),
        mock.patch.object(app, "handle_docker_compose_services", return_value=[]),
        mock.patch.object(app, "backup_volume", side_effect=record),
        mock.patch.object(app, "backup_changes", side_effect=record_changes),
    ):
        return app.main(), events


class TestLivePreCopy(unittest.TestCase):
    def test_a_failed_pre_copy_is_replaced_by_the_stopped_copy(self) -> None:
        self.assertEqual(
            drive(stop=True, fail_live=True),
            (0, ["live", "stop", "authoritative", "start"]),
        )

    def test_a_clock_that_was_set_back_compares_every_file(self) -> None:
        with mock.patch.object(app, "clock_set_back", return_value=True):
            self.assertEqual(
                drive(stop=True, fail_live=False),
                (0, ["live", "stop", "authoritative", "start"]),
            )

    def test_a_failed_stopped_copy_starts_the_containers_again(self) -> None:
        self.assertEqual(
            drive(stop=True, fail_live=False, fail_stopped=True),
            (1, ["live", "stop", "changed", "start", "discard"]),
        )

    def test_a_container_that_does_not_start_again_keeps_the_copy(self) -> None:
        self.assertEqual(
            drive(stop=True, fail_live=False, fail_status="start"),
            (1, ["live", "stop", "changed", "start"]),
        )

    def test_a_failed_stop_starts_the_containers_again(self) -> None:
        self.assertEqual(
            drive(stop=True, fail_live=False, fail_status="stop"),
            (1, ["live", "stop", "start", "discard"]),
        )

    def test_a_failed_live_copy_without_a_stop_fails_the_volume(self) -> None:
        self.assertEqual(drive(stop=False, fail_live=True), (1, ["live", "discard"]))

    def test_a_volume_without_a_stop_is_copied_live_once(self) -> None:
        self.assertEqual(drive(stop=False, fail_live=False), (0, ["live"]))


class TestOwnStore(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        (Path(tmp.name) / "data").touch()
        self.backing = Backing(tmp.name, options={"type": "nfs"})

    def test_a_store_unmounted_by_the_stop_keeps_the_live_copy(self) -> None:
        self.assertEqual(
            drive(stop=True, fail_live=False, backing=self.backing),
            (0, ["live", "stop", "start"]),
        )

    def test_a_store_unmounted_by_the_stop_fails_without_a_live_copy(self) -> None:
        self.assertEqual(
            drive(stop=True, fail_live=True, backing=self.backing),
            (1, ["live", "stop", "start", "discard"]),
        )

    def test_a_store_with_a_clock_of_its_own_is_compared_in_full(self) -> None:
        backing = Backing(self.backing.mountpoint, driver="rexray")
        self.assertEqual(
            drive(stop=True, fail_live=False, backing=backing),
            (0, ["live", "stop", "authoritative", "start"]),
        )


if __name__ == "__main__":
    unittest.main()
