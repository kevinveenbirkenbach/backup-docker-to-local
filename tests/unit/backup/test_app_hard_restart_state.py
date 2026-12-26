"""A hard restart spares the compose projects torn down before the backup."""

from __future__ import annotations

import fcntl
import io
import os
import subprocess
import tempfile
import threading
import unittest
from contextlib import nullcontext, redirect_stderr, redirect_stdout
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

            def fake_run(cmd, **_):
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

    def test_a_project_that_cannot_be_locked_is_kept(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            run = mock.Mock()
            with mock.patch.object(
                compose, "fcntl", **{"flock.side_effect": OSError("no locks")}
            ):
                kept, out = probe(td, ["mailu"], COMPOSE, new=run)

        self.assertEqual(kept, ["mailu"])
        run.assert_not_called()
        self.assertIn("cannot read or lock", out)
        self.assertIn("no locks", out)
        self.assertIn("mailu: compose cannot tell its state", out)

    def test_the_probe_waits_for_a_hard_restart_in_progress(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            fd = os.open(project / compose.RESTART_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            torn_down = mock.Mock(returncode=0, stdout="", stderr="")
            result: dict[str, list[str]] = {}

            def run_probe() -> None:
                result["kept"], _ = probe(
                    td, ["mailu"], COMPOSE, return_value=torn_down
                )

            thread = threading.Thread(target=run_probe)
            thread.start()
            thread.join(0.5)
            waiting = thread.is_alive()
            (project / compose.RESTART_PENDING).touch()
            os.close(fd)
            thread.join(5)

        self.assertTrue(waiting)
        self.assertEqual(result["kept"], ["mailu"])


def locked_by_another(project: Path) -> bool:
    fd = os.open(project / compose.RESTART_LOCK, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def restart(
    project: Path, up_error: Exception | None
) -> tuple[list[tuple[str, bool, bool]], str, bool]:
    seen: list[tuple[str, bool, bool]] = []
    marker = project / compose.RESTART_PENDING

    def fake_run(cmd, check):
        seen.append((cmd[4], marker.exists(), locked_by_another(project)))
        if cmd[4] == "up" and up_error is not None:
            raise up_error

    out = io.StringIO()
    with (
        mock.patch.object(compose.shutil, "which", return_value=COMPOSE),
        mock.patch.object(compose.subprocess, "run", new=fake_run),
        redirect_stdout(out),
        redirect_stderr(out),
    ):
        done = compose.hard_restart_docker_services(str(project))
    return seen, out.getvalue(), done


class TestHardRestartMarksItsOwnRun(unittest.TestCase):
    def test_the_mark_and_the_lock_span_down_and_up(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            seen, _, done = restart(project, None)
            left = (project / compose.RESTART_PENDING).exists()
            locked = locked_by_another(project)

        self.assertEqual(seen, [("down", True, True), ("up", True, True)])
        self.assertTrue(done)
        self.assertFalse(left)
        self.assertFalse(locked)

    def test_only_the_backup_user_can_open_the_lock_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            restart(project, None)
            mode = (project / compose.RESTART_LOCK).stat().st_mode

        self.assertEqual(mode & 0o777, 0o600)

    def test_a_failed_up_leaves_the_mark_and_releases_the_lock(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            with self.assertRaises(subprocess.CalledProcessError):
                restart(project, subprocess.CalledProcessError(1, ["up", "-d"]))
            left = (project / compose.RESTART_PENDING).exists()
            locked = locked_by_another(project)
            run = mock.Mock()
            kept, _ = probe(td, ["mailu"], COMPOSE, new=run)

        self.assertTrue(left)
        self.assertFalse(locked)
        self.assertEqual(kept, ["mailu"])
        run.assert_not_called()

    def test_a_later_restart_clears_the_mark_an_earlier_run_left(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            (project / compose.RESTART_PENDING).touch()
            seen, _, _ = restart(project, None)
            left = (project / compose.RESTART_PENDING).exists()

        self.assertEqual(seen, [("down", True, True), ("up", True, True)])
        self.assertFalse(left)

    def test_a_mark_that_cannot_be_written_does_not_stop_the_restart(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            with mock.patch.object(
                compose.Path, "touch", side_effect=PermissionError("read-only")
            ):
                seen, out, _ = restart(project, None)

        self.assertEqual(seen, [("down", False, True), ("up", False, True)])
        self.assertIn("cannot mark the hard restart", out)
        self.assertIn("read-only", out)

    def test_a_mark_that_cannot_be_removed_does_not_stop_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            with mock.patch.object(
                compose.Path, "unlink", side_effect=PermissionError("read-only")
            ):
                seen, out, _ = restart(project, None)

        self.assertEqual(seen, [("down", True, True), ("up", True, True)])
        self.assertIn("cannot remove the pending mark", out)
        self.assertIn("read-only", out)

    def test_a_project_that_cannot_be_locked_is_not_torn_down(self) -> None:
        for target, patch in (
            ("fcntl", {"flock.side_effect": OSError("no locks")}),
            ("os", {"open.side_effect": PermissionError("read-only")}),
        ):
            with self.subTest(target=target), tempfile.TemporaryDirectory() as td:
                project = setup_compose_dir(Path(td), "mailu")
                with mock.patch.object(compose, target, **patch):
                    seen, out, done = restart(project, None)
                left = (project / compose.RESTART_PENDING).exists()

                self.assertEqual(seen, [])
                self.assertFalse(done)
                self.assertFalse(left)
                self.assertIn(f"ERROR: cannot lock {project}", out)
                self.assertIn("hard restart is skipped", out)

    def test_a_project_that_cannot_be_locked_is_reported_and_the_next_restarted(
        self,
    ) -> None:
        seen: list[tuple[str, str]] = []

        def fake_run(cmd, check):
            seen.append((Path(cmd[2]).name, cmd[4]))

        real_open = os.open

        def refuse_mailu(path, flags, mode):
            if Path(path).parent.name == "mailu":
                raise PermissionError("read-only")
            return real_open(path, flags, mode)

        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            setup_compose_dir(Path(td), "stalwart")
            with (
                mock.patch.object(compose.shutil, "which", return_value=COMPOSE),
                mock.patch.object(compose.subprocess, "run", new=fake_run),
                mock.patch.object(compose.os, "open", new=refuse_mailu),
                mock.patch.object(compose, "wait_for_startup"),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                skipped = compose.handle_docker_compose_services(
                    td, ["mailu", "stalwart"]
                )

        self.assertEqual(skipped, ["mailu"])
        self.assertEqual(seen, [("stalwart", "down"), ("stalwart", "up")])

    def test_a_failed_restart_is_reported_and_the_next_project_restarted(
        self,
    ) -> None:
        seen: list[tuple[str, str]] = []

        def fake_run(cmd, check):
            seen.append((Path(cmd[2]).name, cmd[4]))
            if seen[-1] == ("mailu", "up"):
                raise subprocess.CalledProcessError(1, cmd)

        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            setup_compose_dir(Path(td), "stalwart")
            with (
                mock.patch.object(compose.shutil, "which", return_value=COMPOSE),
                mock.patch.object(compose.subprocess, "run", new=fake_run),
                mock.patch.object(compose, "wait_for_startup"),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                skipped = compose.handle_docker_compose_services(
                    td, ["mailu", "stalwart"]
                )

        self.assertEqual(skipped, ["mailu"])
        self.assertIn(("stalwart", "up"), seen)

    def test_a_mark_that_cannot_be_removed_still_restarts_the_next_project(
        self,
    ) -> None:
        seen: list[tuple[str, str]] = []

        def fake_run(cmd, check):
            seen.append((Path(cmd[2]).name, cmd[4]))

        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            setup_compose_dir(Path(td), "stalwart")
            with (
                mock.patch.object(compose.shutil, "which", return_value=COMPOSE),
                mock.patch.object(compose.subprocess, "run", new=fake_run),
                mock.patch.object(
                    compose.Path, "unlink", side_effect=PermissionError("read-only")
                ),
                mock.patch.object(compose, "wait_for_startup"),
                redirect_stdout(io.StringIO()),
            ):
                compose.handle_docker_compose_services(td, ["mailu", "stalwart"])

        self.assertCountEqual(
            seen,
            [
                ("mailu", "down"),
                ("mailu", "up"),
                ("stalwart", "down"),
                ("stalwart", "up"),
            ],
        )


class TestHardRestartWaitsForStartup(unittest.TestCase):
    def wait(self, starting: list[list[str]], clock: list[float]) -> tuple[int, str]:
        out = io.StringIO()
        with (
            mock.patch.object(compose, "starting_containers", side_effect=starting),
            mock.patch.object(compose.time, "monotonic", side_effect=clock),
            mock.patch.object(compose.time, "sleep") as sleep,
            redirect_stdout(out),
        ):
            compose.wait_for_startup("/compose/mailu")
        return sleep.call_count, out.getvalue()

    def test_a_started_project_is_not_waited_for(self) -> None:
        self.assertEqual(self.wait([[]], [0]), (0, ""))

    def test_it_waits_until_every_container_has_started(self) -> None:
        sleeps, out = self.wait([["web", "db"], ["web"], []], [0, 1, 2])
        self.assertEqual(sleeps, 2)
        self.assertEqual(out, "")

    def test_a_container_that_never_starts_does_not_block_the_run(self) -> None:
        sleeps, out = self.wait(
            [["web"], ["web"]], [0, 1, compose.STARTUP_LIMIT_SECONDS]
        )
        self.assertEqual(sleeps, 1)
        self.assertIn("still starting", out)
        self.assertIn("web", out)

    def test_only_a_hard_restarted_project_is_waited_for_and_first(self) -> None:
        seen: list[tuple[str, str]] = []

        def restart(dir_path: str) -> bool:
            seen.append(("restart", Path(dir_path).name))
            return True

        with tempfile.TemporaryDirectory() as td:
            setup_compose_dir(Path(td), "mailu")
            setup_compose_dir(Path(td), "wiki")
            with (
                mock.patch.object(
                    compose,
                    "wait_for_startup",
                    side_effect=lambda path: seen.append(("wait", Path(path).name)),
                ),
                mock.patch.object(compose, "hard_restart_docker_services", restart),
                redirect_stdout(io.StringIO()),
            ):
                compose.handle_docker_compose_services(td, ["mailu"])

        self.assertEqual(seen, [("wait", "mailu"), ("restart", "mailu")])


def drive(
    kept: list[str],
    skipped: list[str],
    *,
    extra: tuple[str, ...] = (),
    overrides: dict | None = None,
) -> tuple[list[tuple], int, str]:
    """
    Args:
        kept: the projects the probe before the backup picks.
        skipped: the projects whose hard restart was refused.
        extra: more arguments of the command line; a later one wins.
        overrides: names in ``app`` replaced after the stubs below.

    Returns:
        What happened to the projects and containers in order, the exit code
        and what main wrote to stderr.
    """
    events: list[tuple] = []
    err = io.StringIO()

    def record_probe(parent, names):
        events.append(("probe", parent, list(names)))
        return kept

    def record_status(containers, status):
        events.append((status, list(containers)))

    def record_restart(parent, names):
        events.append(("restart", parent, list(names)))
        return skipped

    with (
        mock.patch("sys.argv", [*ARGV, *extra]),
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
        mock.patch.multiple(app, **overrides) if overrides else nullcontext(),
        redirect_stdout(io.StringIO()),
        redirect_stderr(err),
    ):
        code = app.main()
    return events, code, err.getvalue()


class TestHardRestartSparesATornDownProject(unittest.TestCase):
    def test_a_torn_down_project_is_not_brought_back(self) -> None:
        events, code, _ = drive(["mailu"], [])
        self.assertEqual(events[0], ("probe", "/compose", ["mailu", "stalwart"]))
        self.assertEqual(events[-1], ("restart", "/compose", ["mailu"]))
        self.assertEqual(code, 0)

    def test_the_state_is_read_before_any_container_stops(self) -> None:
        events, _, _ = drive(["mailu"], [])
        self.assertEqual(
            [event[0] for event in events], ["probe", "stop", "start", "restart"]
        )

    def test_a_skipped_hard_restart_fails_the_run(self) -> None:
        _, code, err = drive(["mailu"], ["mailu"])
        self.assertEqual(code, 1)
        self.assertIn("hard restart of 1 project(s) failed", err)
        self.assertIn("mailu", err)


if __name__ == "__main__":
    unittest.main()
