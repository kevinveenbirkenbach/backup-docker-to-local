from __future__ import annotations

import contextlib
import io
import subprocess
import tempfile
from pathlib import Path
from unittest import TestCase, main, mock

from baudolo import restart_state
from baudolo.backup import app, compose
from tests.unit.backup.compose_fixture import setup_compose_dir


class TestSymlinkedProject(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.compose_dir = Path(tmp.name).resolve()
        self.folder = setup_compose_dir(self.compose_dir, "mailu-2026")
        self.link = self.compose_dir / "mailu"
        self.link.symlink_to(self.folder)

    def test_plain_docker_compose_gets_the_name_of_the_link(self) -> None:
        with (
            mock.patch.object(compose.shutil, "which", new={"docker": "docker"}.get),
            mock.patch.object(compose.subprocess, "run") as run,
            mock.patch.object(compose, "starting_containers", return_value=[]) as ask,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            compose.handle_docker_compose_services(
                str(self.compose_dir), [self.link.name]
            )
        call = ["docker", "compose", "--project-directory", str(self.link)]
        self.assertEqual(
            [each.args[0] for each in run.call_args_list],
            [[*call, "down"], [*call, "up", "-d"]],
        )
        self.assertEqual(
            {each.args[0] for each in ask.call_args_list},
            {str(self.link), str(self.folder)},
        )


class TestPendingMarkOfALink(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.compose_dir = self.base / "compose"
        self.folder = setup_compose_dir(self.compose_dir, "blog")
        (self.compose_dir / "staging").symlink_to(self.folder)
        self.tools = {"docker": "docker"}
        self.failing = ""
        self.held = "4f2a\n"
        self.ran: list[list[str]] = []

    def compose(self, command: list[str], **_) -> mock.Mock:
        self.ran.append(command)
        if "up" in command and self.failing in command:
            raise subprocess.CalledProcessError(1, command)
        return mock.Mock(returncode=0, stdout=self.held, stderr="")

    def patched(self):
        stack = contextlib.ExitStack()
        for patch in (
            mock.patch.object(compose.shutil, "which", new=self.tools.get),
            mock.patch.object(compose.subprocess, "run", new=self.compose),
            mock.patch.object(compose, "starting_containers", return_value=[]),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            stack.enter_context(patch)
        return stack

    def restart(self, *names: str, fails: str = "") -> list[str]:
        self.failing = str(self.compose_dir / fails) if fails else ""
        with self.patched():
            return compose.handle_docker_compose_services(str(self.compose_dir), names)

    def retried(self, *names: str) -> list[str]:
        self.held = ""
        with self.patched():
            return compose.compose_projects_with_containers(
                str(self.compose_dir), names
            )

    def test_a_link_that_restarts_keeps_the_mark_of_its_folder(self) -> None:
        self.assertEqual(self.restart("blog", "staging", fails="blog"), ["blog"])
        self.assertEqual(self.retried("blog"), ["blog"])

    def test_a_folder_that_restarts_keeps_the_mark_of_its_link(self) -> None:
        self.assertEqual(self.restart("staging", "blog", fails="staging"), ["staging"])
        self.assertEqual(self.retried("staging"), ["staging"])

    def test_a_link_is_not_pending_because_its_folder_is(self) -> None:
        self.assertEqual(self.restart("blog", fails="blog"), ["blog"])
        self.assertEqual(self.retried("staging"), [])

    def test_a_mark_of_an_earlier_version_is_honoured_and_cleared(self) -> None:
        for name, target in (
            ("wiki", self.base / "apps" / "wiki"),
            ("shop", self.compose_dir / "shop-2026"),
        ):
            with self.subTest(target=target):
                folder = setup_compose_dir(target.parent, target.name)
                (self.compose_dir / name).symlink_to(folder)
                (folder / restart_state.RESTART_PENDING).touch()
                self.held = ""
                self.assertEqual(self.retried(name), [name])
                self.held = "4f2a\n"
                self.assertEqual(self.restart(name), [])
                self.assertEqual(self.retried(name), [])

    def test_a_mark_of_an_earlier_version_brings_back_every_name(self) -> None:
        (self.folder / restart_state.RESTART_PENDING).touch()
        self.held = ""
        with self.patched():
            app.restart_projects(
                str(self.compose_dir), ["blog", "staging"], stamped=False
            )
        self.assertEqual(
            [command[3] for command in self.ran if "up" in command],
            [str(self.compose_dir / "blog"), str(self.compose_dir / "staging")],
        )
        self.assertEqual(self.retried("blog", "staging"), [])

    def test_the_wrapper_runs_one_project_and_keeps_one_mark(self) -> None:
        self.tools = {"compose": "compose"}
        self.failing = str(self.folder)
        with self.patched():
            compose.handle_docker_compose_services(str(self.compose_dir), ["staging"])
        self.assertTrue((self.folder / restart_state.RESTART_PENDING).exists())
        self.failing = ""
        with self.patched():
            compose.handle_docker_compose_services(str(self.compose_dir), ["blog"])
        self.assertEqual(self.retried("blog"), [])


if __name__ == "__main__":
    main()
