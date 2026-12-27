from __future__ import annotations

import contextlib
import io
import subprocess
from unittest import main, mock

from baudolo.backup import compose
from baudolo.backup.shell import BackupError
from tests.unit.backup.compose_fixture import TwoProjects
from tests.unit.backup.test_app_hard_restart_state import COMPOSE

HELD = "4f2a"


class TestHardRestartsGoOn(TwoProjects):
    def setUp(self) -> None:
        super().setUp()
        self.wrapper: str | None = COMPOSE
        self.failing: tuple[str, str] | None = None
        self.docker = mock.Mock(return_value=[])
        self.down: set[str] = set()

    def add_unreadable(self) -> None:
        unreadable = self.compose_dir / "loop"
        unreadable.symlink_to(unreadable)

    def compose(self, command: list[str], **_) -> mock.Mock:
        if self.note(command) == self.failing:
            raise subprocess.CalledProcessError(1, command)
        return mock.Mock(returncode=0, stdout=f"{HELD}\n", stderr="")

    def restart(self, *names: str) -> tuple[list[str], str]:
        err = io.StringIO()
        with (
            mock.patch.object(compose.shutil, "which", return_value=self.wrapper),
            mock.patch.object(compose.subprocess, "run", new=self.compose),
            mock.patch.object(compose, "starting_containers", new=self.docker),
            mock.patch.object(compose, "down_container_ids", return_value=self.down),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
        ):
            parent = str(self.compose_dir)
            due = compose.compose_projects_with_containers(parent, list(names))
            return compose.handle_docker_compose_services(parent, due), err.getvalue()

    def whole(self, *names: str) -> list[tuple[str, str]]:
        return [(name, verb) for name in names for verb in ("down", "up")]

    def test_an_unreadable_neighbour_stops_no_hard_restart(self) -> None:
        self.add_unreadable()
        self.assertEqual(self.restart("mailu", "wiki"), ([], ""))
        self.assertEqual(self.ran, self.whole("mailu", "wiki"))

    def test_an_unreadable_project_fails_alone_and_is_named(self) -> None:
        self.add_unreadable()
        skipped, err = self.restart("loop", "mailu")
        self.assertEqual(skipped, ["loop"])
        self.assertIn("symbolic link", err)
        self.assertEqual(self.ran, self.whole("mailu"))

    def test_a_name_with_a_trailing_slash_is_restarted(self) -> None:
        self.assertEqual(self.restart("mailu/"), ([], ""))
        self.assertEqual(self.ran, self.whole("mailu"))

    def test_a_project_named_twice_is_restarted_once(self) -> None:
        self.assertEqual(self.restart("mailu", "mailu/"), ([], ""))
        self.assertEqual(self.ran, self.whole("mailu"))

    def test_a_missing_compose_dir_is_reported_for_every_name(self) -> None:
        self.compose_dir /= "mistyped"
        skipped, err = self.restart("mailu", "wiki")
        self.assertEqual((skipped, self.ran), (["mailu", "wiki"], []))
        self.assertIn("mistyped", err)

    def test_a_name_without_a_project_is_left_out(self) -> None:
        self.assertEqual(self.restart("absent", "mailu"), ([], ""))
        self.assertEqual(self.ran, self.whole("mailu"))

    def test_a_failed_down_still_brings_the_project_up(self) -> None:
        self.failing = ("mailu", "down")
        skipped, err = self.restart("mailu", "wiki")
        self.assertEqual(skipped, ["mailu"])
        self.assertIn("mailu", err)
        self.assertEqual(self.ran, self.whole("mailu", "wiki"))
        self.assertTrue((self.compose_dir / "mailu" / compose.RESTART_PENDING).exists())

    def test_a_project_that_may_still_start_is_not_taken_down(self) -> None:
        self.docker.side_effect = BackupError("no answer", 1)
        skipped, err = self.restart("mailu")
        self.assertEqual((skipped, self.ran), (["mailu"], []))
        self.assertIn("no answer", err)

    def test_a_project_left_down_comes_back_without_that_answer(self) -> None:
        self.docker.side_effect = BackupError("no answer", 1)
        self.down = {HELD}
        self.assertEqual(self.restart("mailu", "wiki"), ([], ""))
        self.assertEqual(self.ran, self.whole("mailu", "wiki"))

    def test_a_host_that_lost_compose_reports_every_project(self) -> None:
        self.wrapper = None
        skipped, _ = self.restart("mailu", "wiki")
        self.assertEqual(skipped, ["mailu", "wiki"])


if __name__ == "__main__":
    main()
