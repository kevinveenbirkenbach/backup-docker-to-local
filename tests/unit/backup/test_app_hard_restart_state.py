"""A hard restart spares the compose projects torn down before the backup."""

from __future__ import annotations

import io
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from baudolo.backup import app, compose
from baudolo.backup.volume import Backing

from . import BASE_ARGV
from .compose_fixture import setup_compose_dir

ARGV = [*BASE_ARGV, "--hard-restart-projects", "mailu", "stalwart"]


COMPOSE = "/usr/bin/compose"


def probe(
    td: str, names: list[str], which: str | None, **run_patch
) -> tuple[list[str], str]:
    out = io.StringIO()
    with (
        mock.patch.object(compose.shutil, "which", return_value=which),
        mock.patch.object(compose.subprocess, "run", **run_patch),
        redirect_stdout(out),
    ):
        kept = compose.compose_projects_with_containers(td, names)
    return kept, out.getvalue()


class TestComposeProjectsWithContainers(unittest.TestCase):
    def test_a_torn_down_project_is_left_out(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            parent = Path(td)
            mailu = setup_compose_dir(parent, "mailu")
            stalwart = setup_compose_dir(parent, "stalwart")
            (parent / "ghost").mkdir()
            listed = {str(mailu.resolve()): "4f2a\n", str(stalwart.resolve()): ""}
            commands: list[list[str]] = []

            def fake_run(cmd, check, capture_output, text):
                commands.append(cmd)
                return mock.Mock(returncode=0, stdout=listed[cmd[2]], stderr="")

            kept, out = probe(td, ["mailu", "stalwart", "ghost"], COMPOSE, new=fake_run)

        self.assertEqual(kept, ["mailu"])
        self.assertEqual(
            [cmd[4:] for cmd in commands], [["ps", "--all", "--quiet"]] * 2
        )
        self.assertIn("stalwart: compose holds no container of it", out)
        self.assertNotIn("mailu:", out)
        self.assertNotIn("ghost", out)

    def test_a_project_compose_cannot_read_is_restarted_as_before(self) -> None:
        failed = mock.Mock(returncode=15, stdout="", stderr="invalid compose file")
        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            kept, out = probe(td, ["mailu"], COMPOSE, return_value=failed)

        self.assertEqual(kept, ["mailu"])
        self.assertIn("compose ps exited 15", out)
        self.assertIn("invalid compose file", out)
        self.assertIn("mailu: compose cannot tell its state", out)

    def test_a_compose_that_does_not_start_is_restarted_as_before(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            kept, out = probe(
                td, ["mailu"], COMPOSE, side_effect=OSError("exec format error")
            )

        self.assertEqual(kept, ["mailu"])
        self.assertIn("compose ps did not start", out)
        self.assertIn("exec format error", out)
        self.assertIn("mailu: compose cannot tell its state", out)

    def test_a_host_without_compose_restarts_the_project_as_before(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            run = mock.Mock()
            kept, out = probe(td, ["mailu"], None, new=run)

        self.assertEqual(kept, ["mailu"])
        run.assert_not_called()
        self.assertIn("Neither 'compose' nor 'docker' found in PATH", out)
        self.assertIn("mailu: compose cannot tell its state", out)

    def test_an_unreadable_project_dir_is_restarted_as_before(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            run = mock.Mock()
            with mock.patch.object(
                compose, "_find_compose_file", side_effect=PermissionError("denied")
            ):
                kept, out = probe(td, ["mailu"], COMPOSE, new=run)

        self.assertEqual(kept, ["mailu"])
        run.assert_not_called()
        self.assertIn("cannot read", out)
        self.assertIn("denied", out)
        self.assertIn("mailu: compose cannot tell its state", out)

    def test_an_unfinished_hard_restart_is_retried(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mailu = setup_compose_dir(Path(td), "mailu")
            (mailu / compose.RESTART_PENDING).touch()
            run = mock.Mock()
            kept, out = probe(td, ["mailu"], COMPOSE, new=run)

        self.assertEqual(kept, ["mailu"])
        run.assert_not_called()
        self.assertIn("mailu: an earlier hard restart did not finish", out)
        self.assertIn(f"Delete {mailu / compose.RESTART_PENDING} to keep it down", out)


def restart(
    project: Path, up_error: Exception | None, during_up=None
) -> tuple[list[tuple[str, bool]], str]:
    seen: list[tuple[str, bool]] = []
    marker = project / compose.RESTART_PENDING

    def fake_run(cmd, check):
        seen.append((cmd[4], marker.exists()))
        if cmd[4] == "up" and during_up is not None:
            during_up(marker)
        if cmd[4] == "up" and up_error is not None:
            raise up_error

    out = io.StringIO()
    with (
        mock.patch.object(compose.shutil, "which", return_value=COMPOSE),
        mock.patch.object(compose.subprocess, "run", new=fake_run),
        redirect_stdout(out),
    ):
        compose.hard_restart_docker_services(str(project))
    return seen, out.getvalue()


class TestHardRestartMarksItsOwnRun(unittest.TestCase):
    def test_the_mark_spans_down_and_up_and_goes_after_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            seen, _ = restart(project, None)
            left = (project / compose.RESTART_PENDING).exists()

        self.assertEqual(seen, [("down", True), ("up", True)])
        self.assertFalse(left)

    def test_a_failed_up_leaves_the_mark_for_the_next_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            with self.assertRaises(subprocess.CalledProcessError):
                restart(project, subprocess.CalledProcessError(1, ["up", "-d"]))
            left = (project / compose.RESTART_PENDING).exists()
            run = mock.Mock()
            kept, _ = probe(td, ["mailu"], COMPOSE, new=run)

        self.assertTrue(left)
        self.assertEqual(kept, ["mailu"])
        run.assert_not_called()

    def test_a_mark_that_cannot_be_written_does_not_stop_the_restart(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            with mock.patch.object(
                compose.Path, "write_text", side_effect=PermissionError("read-only")
            ):
                seen, out = restart(project, None)

        self.assertEqual(seen, [("down", False), ("up", False)])
        self.assertIn("cannot mark the hard restart", out)
        self.assertIn("read-only", out)

    def test_a_mark_that_cannot_be_removed_does_not_stop_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            with mock.patch.object(
                compose.Path, "unlink", side_effect=PermissionError("read-only")
            ):
                seen, out = restart(project, None)

        self.assertEqual(seen, [("down", True), ("up", True)])
        self.assertIn("cannot remove the pending mark", out)
        self.assertIn("read-only", out)

    def test_an_overlapping_run_keeps_the_mark_it_wrote(self) -> None:
        def other_run_marks(marker: Path) -> None:
            marker.write_text("other run")

        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            restart(project, None, during_up=other_run_marks)
            marker = project / compose.RESTART_PENDING
            left = marker.read_text() if marker.exists() else None

        self.assertEqual(left, "other run")


def drive(kept: list[str]) -> list[tuple]:
    events: list[tuple] = []

    def record_probe(parent, names):
        events.append(("probe", parent, list(names)))
        return kept

    def record_status(containers, status):
        events.append((status, list(containers)))

    def record_restart(parent, names):
        events.append(("restart", parent, list(names)))

    with (
        mock.patch("sys.argv", ARGV),
        mock.patch.object(app, "get_machine_id", return_value="machine"),
        mock.patch.object(app, "create_version_directory", return_value="/gen"),
        mock.patch.object(app, "create_volume_directory", return_value="/gen/vol"),
        mock.patch.object(app, "load_databases_df"),
        mock.patch.object(app, "docker_volume_names", return_value=["mail"]),
        mock.patch.object(app, "containers_using_volume", return_value=["mail"]),
        mock.patch.object(app, "volume_is_fully_ignored", return_value=False),
        mock.patch.object(app, "backup_dumps_for_volume"),
        mock.patch.object(app, "inspect_backing", return_value=Backing("/data")),
        mock.patch.object(app, "backup_volume"),
        mock.patch.object(app, "write_manifest"),
        mock.patch.object(app, "stamp_directory"),
        mock.patch.object(app, "requires_stop", return_value=True),
        mock.patch.object(app, "filter_stoppable", return_value=["mail"]),
        mock.patch.object(app, "change_containers_status", side_effect=record_status),
        mock.patch.object(
            app, "compose_projects_with_containers", side_effect=record_probe
        ),
        mock.patch.object(
            app, "handle_docker_compose_services", side_effect=record_restart
        ),
        redirect_stdout(io.StringIO()),
    ):
        app.main()
    return events


class TestHardRestartSparesATornDownProject(unittest.TestCase):
    def test_a_torn_down_project_is_not_brought_back(self) -> None:
        events = drive(["mailu"])
        self.assertEqual(events[0], ("probe", "/compose", ["mailu", "stalwart"]))
        self.assertEqual(events[-1], ("restart", "/compose", ["mailu"]))

    def test_the_state_is_read_before_any_container_stops(self) -> None:
        events = drive(["mailu"])
        self.assertEqual(
            [event[0] for event in events], ["probe", "stop", "start", "restart"]
        )


if __name__ == "__main__":
    unittest.main()
