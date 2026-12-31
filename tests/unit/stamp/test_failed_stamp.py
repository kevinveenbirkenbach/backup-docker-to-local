from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from unittest import TestCase, main, mock

from baudolo import restart_state
from baudolo.backup import compose, docker
from baudolo.backup.shell import BackupError
from tests.unit.backup.compose_fixture import setup_compose_dir
from tests.unit.backup.test_app_hard_restart_state import COMPOSE, drive

DISK_FULL = OSError(28, "No space left on device")


@dataclass
class Container:
    project: str
    identifier: str
    state: str = "running"


class Host:
    def __init__(self) -> None:
        self.containers = {
            "mail": Container("mailu", "a1" * 32),
            "web": Container("stalwart", "b2" * 32),
        }
        self.brought_up: list[str] = []

    def change(self, names: list[str], status: str) -> None:
        for name in names:
            self.containers[name].state = {"stop": "exited", "start": "running"}[status]

    def docker(self, command: list[str]) -> list[str]:
        states = [arg[len("status=") :] for arg in command if arg.startswith("status=")]
        shown = 64 if "--no-trunc" in command else 12
        return [
            held.identifier[:shown]
            for held in self.containers.values()
            if held.state in states
        ]

    def compose(self, command: list[str], **_) -> mock.Mock:
        project, verb = Path(command[2]).name, command[4]
        if verb == "up":
            self.brought_up.append(project)
        own = [c.identifier for c in self.containers.values() if c.project == project]
        return mock.Mock(returncode=0, stdout="\n".join(own), stderr="")


class TestHardRestartAfterAFailedStamp(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.compose_dir = Path(tmp.name)
        for name in ("mailu", "stalwart"):
            setup_compose_dir(self.compose_dir, name)
        self.host = Host()
        self.ask_docker = mock.Mock(side_effect=self.host.docker)

    def run_without_stamp(self, *extra: str, **overrides) -> tuple[list[str], str]:
        with (
            mock.patch.object(compose.shutil, "which", return_value=COMPOSE),
            mock.patch.object(compose.subprocess, "run", new=self.host.compose),
            mock.patch.object(compose, "wait_for_startup"),
            mock.patch.object(docker, "execute_shell_command", self.ask_docker),
        ):
            _, code, err = drive(
                [],
                [],
                extra=("--compose-dir", str(self.compose_dir), *extra),
                overrides={
                    "stamp_directory": mock.Mock(side_effect=DISK_FULL),
                    "change_containers_status": self.host.change,
                    "compose_projects_with_containers": (
                        compose.compose_projects_with_containers
                    ),
                    "handle_docker_compose_services": (
                        compose.handle_docker_compose_services
                    ),
                    **overrides,
                },
            )
        self.assertEqual(code, 1)
        return sorted(self.host.brought_up), err

    def before_the_stamp_fails(self, change: mock.Mock) -> mock.Mock:
        def stamp(_version_dir: str) -> None:
            change()
            raise DISK_FULL

        return mock.Mock(side_effect=stamp)

    def test_a_running_project_is_not_restarted_and_is_named(self) -> None:
        restarted, err = self.run_without_stamp()
        self.assertEqual(restarted, [])
        self.assertIn("No space left", err)
        self.assertRegex(err, "no hard restart of mailu, stalwart")

    def test_a_project_the_run_shut_down_is_brought_back(self) -> None:
        restarted, err = self.run_without_stamp("--shutdown")
        self.assertEqual(restarted, ["mailu"])
        self.assertRegex(err, "no hard restart of stalwart")

    def test_a_manifest_that_fails_leaves_no_project_down(self) -> None:
        restarted, _ = self.run_without_stamp(
            "--shutdown", write_manifest=mock.Mock(side_effect=DISK_FULL)
        )
        self.assertEqual(restarted, ["mailu"])

    def test_a_project_that_did_not_start_after_its_copy_is_brought_back(self) -> None:
        def change(names: list[str], status: str) -> None:
            if status == "start":
                raise BackupError("docker start exit code 1")
            self.host.change(names, status)

        restarted, _ = self.run_without_stamp(change_containers_status=change)
        self.assertEqual(restarted, ["mailu"])

    def test_a_project_that_exits_after_its_start_is_brought_back(self) -> None:
        stamp = self.before_the_stamp_fails(lambda: self.host.change(["mail"], "stop"))
        restarted, _ = self.run_without_stamp(stamp_directory=stamp)
        self.assertEqual(restarted, ["mailu"])

    def test_a_project_that_restarts_again_and_again_is_brought_back(self) -> None:
        def change(names: list[str], status: str) -> None:
            self.host.change(names, status)
            if status == "start":
                self.host.containers["mail"].state = "restarting"

        restarted, _ = self.run_without_stamp(change_containers_status=change)
        self.assertEqual(restarted, ["mailu"])

    def test_a_project_an_earlier_run_left_down_is_brought_back(self) -> None:
        self.host.change(["web"], "stop")
        restarted, _ = self.run_without_stamp()
        self.assertEqual(restarted, ["stalwart"])

    def test_a_project_somebody_started_again_is_not_restarted(self) -> None:
        stamp = self.before_the_stamp_fails(lambda: self.host.change(["mail"], "start"))
        restarted, _ = self.run_without_stamp("--shutdown", stamp_directory=stamp)
        self.assertEqual(restarted, [])

    def test_a_project_taken_down_during_the_run_stays_down(self) -> None:
        stamp = self.before_the_stamp_fails(lambda: self.host.containers.pop("mail"))
        restarted, _ = self.run_without_stamp("--shutdown", stamp_directory=stamp)
        self.assertEqual(restarted, [])

    def test_an_unfinished_hard_restart_is_finished(self) -> None:
        (self.compose_dir / "stalwart" / restart_state.RESTART_PENDING).touch()
        restarted, _ = self.run_without_stamp()
        self.assertEqual(restarted, ["stalwart"])

    def test_a_docker_that_does_not_answer_leaves_no_project_down(self) -> None:
        self.ask_docker.side_effect = BackupError("daemon hiccup")
        restarted, _ = self.run_without_stamp("--shutdown")
        self.assertEqual(restarted, ["mailu", "stalwart"])

    def test_a_docker_that_cannot_be_started_leaves_no_project_down(self) -> None:
        self.ask_docker.side_effect = OSError(12, "Cannot allocate memory")
        restarted, _ = self.run_without_stamp("--shutdown")
        self.assertEqual(restarted, ["mailu", "stalwart"])

    def test_a_compose_that_does_not_answer_leaves_no_project_down(self) -> None:
        with mock.patch.object(compose, "_compose_container_ids", return_value=None):
            restarted, _ = self.run_without_stamp("--shutdown")
        self.assertEqual(restarted, ["mailu", "stalwart"])

    def test_an_unfinished_hard_restart_without_a_lock_is_reported(self) -> None:
        (self.compose_dir / "mailu" / restart_state.RESTART_PENDING).touch()
        (self.compose_dir / "mailu" / restart_state.RESTART_LOCK).mkdir()
        restarted, err = self.run_without_stamp()
        self.assertEqual(restarted, [])
        self.assertRegex(err, r"hard restart of 1 project\(s\) failed: mailu")


if __name__ == "__main__":
    main()
