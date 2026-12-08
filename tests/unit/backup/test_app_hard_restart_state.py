"""A hard restart brings back only the compose projects that ran before the backup."""

from __future__ import annotations

import io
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


class TestRunningComposeProjects(unittest.TestCase):
    def test_only_projects_with_a_running_container_are_picked(self) -> None:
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

            with (
                mock.patch.object(
                    compose.shutil, "which", return_value="/usr/bin/compose"
                ),
                mock.patch.object(compose.subprocess, "run", fake_run),
            ):
                running = compose.running_compose_projects(
                    td, ["mailu", "stalwart", "ghost"]
                )

        self.assertEqual(running, ["mailu"])
        self.assertEqual(
            [cmd[4:] for cmd in commands],
            [["ps", "--quiet", "--status", "running"]] * 2,
        )

    def test_a_project_compose_cannot_read_is_restarted_as_before(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            failed = mock.Mock(returncode=15, stdout="", stderr="invalid compose file")
            out = io.StringIO()
            with (
                mock.patch.object(
                    compose.shutil, "which", return_value="/usr/bin/compose"
                ),
                mock.patch.object(compose.subprocess, "run", return_value=failed),
                redirect_stdout(out),
            ):
                running = compose.running_compose_projects(td, ["mailu"])

        self.assertEqual(running, ["mailu"])
        self.assertIn("mailu: compose ps exited 15", out.getvalue())
        self.assertIn("invalid compose file", out.getvalue())


def drive(running: list[str]) -> tuple[list[tuple], str]:
    events: list[tuple] = []

    def record_running(parent, names):
        events.append(("running", parent, list(names)))
        return running

    def record_status(containers, status):
        events.append((status, list(containers)))

    def record_restart(parent, names):
        events.append(("restart", parent, list(names)))

    out = io.StringIO()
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
        mock.patch.object(app, "running_compose_projects", side_effect=record_running),
        mock.patch.object(
            app, "handle_docker_compose_services", side_effect=record_restart
        ),
        redirect_stdout(out),
    ):
        app.main()
    return events, out.getvalue()


class TestHardRestartKeepsTheFoundState(unittest.TestCase):
    def test_a_stopped_project_is_not_brought_back(self) -> None:
        events, _out = drive(["mailu"])
        self.assertEqual(events[-1], ("restart", "/compose", ["mailu"]))

    def test_the_state_is_read_before_any_container_stops(self) -> None:
        events, _out = drive(["mailu"])
        self.assertEqual(
            [event[0] for event in events], ["running", "stop", "start", "restart"]
        )

    def test_the_stopped_project_is_named_in_the_log(self) -> None:
        _events, out = drive(["mailu"])
        self.assertIn("stalwart: no container of it runs", out)
        self.assertNotIn("mailu: no container of it runs", out)


if __name__ == "__main__":
    unittest.main()
