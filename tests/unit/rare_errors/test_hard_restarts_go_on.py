from __future__ import annotations

import contextlib
import io
import subprocess
from unittest import main, mock

from baudolo import restart_state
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
        self.assertTrue(
            (self.compose_dir / "mailu" / restart_state.RESTART_PENDING).exists()
        )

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

    def test_a_project_nothing_can_tell_about_is_only_brought_up(self) -> None:
        self.docker.side_effect = BackupError("no answer", 1)
        for down_ids, ps_exit in (
            ({"side_effect": BackupError("no ids", 1)}, 0),
            ({"return_value": set()}, 1),
        ):
            with self.subTest(ps_exit=ps_exit):
                self.ran.clear()
                skipped, err = self.restart_blind(ps_exit, down_ids)
                self.assertEqual((skipped, self.ran), (["mailu"], [("mailu", "up")]))
                self.assertIn("no answer", err)

    def restart_blind(self, ps_exit: int, down_ids: dict) -> tuple[list[str], str]:
        def ask(command: list[str], **_) -> mock.Mock:
            self.note(command)
            return mock.Mock(returncode=ps_exit, stdout=f"{HELD}\n", stderr="")

        out = io.StringIO()
        with (
            mock.patch.object(compose.shutil, "which", return_value=COMPOSE),
            mock.patch.object(compose.subprocess, "run", new=ask),
            mock.patch.object(compose, "starting_containers", new=self.docker),
            mock.patch.object(compose, "down_container_ids", **down_ids),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        ):
            skipped = compose.handle_docker_compose_services(
                str(self.compose_dir), ["mailu"]
            )
        return skipped, out.getvalue()

    def left_down_while(self, down: set[str], change) -> list[str]:
        def ask(_command: list[str], **_kwargs) -> mock.Mock:
            change(down)
            return mock.Mock(returncode=0, stdout=f"{HELD}\n", stderr="")

        with (
            mock.patch.object(compose.shutil, "which", return_value=COMPOSE),
            mock.patch.object(compose.subprocess, "run", new=ask),
            mock.patch.object(
                compose, "down_container_ids", side_effect=lambda: set(down)
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return compose.projects_left_down(str(self.compose_dir), ["mailu"])

    def test_a_container_that_exits_while_compose_is_asked_is_down(self) -> None:
        self.assertEqual(
            self.left_down_while(set(), lambda down: down.add(HELD)), ["mailu"]
        )

    def test_a_container_that_starts_while_compose_is_asked_is_not_down(self) -> None:
        self.assertEqual(self.left_down_while({HELD}, set.clear), [])

    def test_a_host_that_lost_compose_reports_every_project(self) -> None:
        self.wrapper = None
        skipped, _ = self.restart("mailu", "wiki")
        self.assertEqual(skipped, ["mailu", "wiki"])


if __name__ == "__main__":
    main()
