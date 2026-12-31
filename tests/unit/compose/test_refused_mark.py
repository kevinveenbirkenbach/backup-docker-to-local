"""A pending mark that cannot be written stops no hard restart."""

from __future__ import annotations

import io
import os
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import TestCase, main, mock

from baudolo import restart_state as state
from baudolo.backup import app, compose
from tests.unit.backup.compose_fixture import setup_compose_dir
from tests.unit.backup.test_app_hard_restart_state import restart


def refused_marks():
    """
    Returns:
        A patch that lets no pending mark be created.
    """
    real_open = os.open

    def refuse(path, *args, **kwargs):
        if Path(path).name.startswith(state.RESTART_PENDING):
            raise PermissionError("read-only")
        return real_open(path, *args, **kwargs)

    return mock.patch.object(state.os, "open", new=refuse)


class TestHardRestartWithoutItsMark(TestCase):
    def test_a_mark_that_cannot_be_written_does_not_stop_the_restart(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "mailu")
            with refused_marks():
                seen, out, _ = restart(project, None)

        self.assertEqual(seen, [("down", False, True), ("up", False, True)])
        self.assertIn("cannot mark the hard restart", out)
        self.assertIn("read-only", out)

    def test_a_pending_name_that_gets_no_own_mark_is_still_restarted(self) -> None:
        ran: list[tuple[str, str]] = []

        def fake_run(cmd, **_):
            if cmd[4] in ("down", "up"):
                ran.append((Path(cmd[3]).name, cmd[4]))
            return mock.Mock(returncode=0, stdout="")

        with tempfile.TemporaryDirectory() as td:
            project = setup_compose_dir(Path(td), "blog")
            (Path(td) / "staging").symlink_to(project)
            (project / state.RESTART_PENDING).touch()
            with (
                refused_marks(),
                mock.patch.object(
                    compose.shutil,
                    "which",
                    new=lambda name: None if name == "compose" else "/usr/bin/docker",
                ),
                mock.patch.object(compose, "down_container_ids", return_value=set()),
                mock.patch.object(compose, "wait_for_startup"),
                mock.patch.object(compose.subprocess, "run", new=fake_run),
                redirect_stdout(io.StringIO()),
                redirect_stderr(io.StringIO()),
            ):
                skipped = app.restart_projects(td, ["blog", "staging"], stamped=False)

        self.assertEqual(skipped, [])
        self.assertEqual(
            ran,
            [("blog", "down"), ("blog", "up"), ("staging", "down"), ("staging", "up")],
        )


if __name__ == "__main__":
    main()
