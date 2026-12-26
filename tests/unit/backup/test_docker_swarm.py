import re
import unittest
from unittest.mock import patch

from baudolo.backup import docker as docker_mod
from baudolo.backup.shell import BackupError


class TestIsSwarmTask(unittest.TestCase):
    @patch.object(docker_mod, "execute_shell_command", return_value=["task-id-123"])
    def test_true_when_task_label_present(self, _mock) -> None:
        self.assertTrue(docker_mod.is_swarm_task("c1"))

    @patch.object(docker_mod, "execute_shell_command", return_value=[""])
    def test_false_when_label_empty(self, _mock) -> None:
        self.assertFalse(docker_mod.is_swarm_task("c1"))

    @patch.object(docker_mod, "execute_shell_command", return_value=[])
    def test_false_when_no_output(self, _mock) -> None:
        self.assertFalse(docker_mod.is_swarm_task("c1"))

    @patch.object(
        docker_mod,
        "execute_shell_command",
        side_effect=[BackupError("gone"), []],
    )
    def test_vanished_container_counts_as_not_stoppable(self, _mock) -> None:
        # A container removed between listing and inspect must not abort the
        # whole backup run; treating it as a swarm task keeps it out of every
        # stop/start and image-inspect path.
        self.assertTrue(docker_mod.is_swarm_task("gone-container"))

    @patch.object(
        docker_mod,
        "execute_shell_command",
        side_effect=[BackupError("daemon hiccup"), ["still-here"]],
    )
    def test_inspect_failure_on_existing_container_still_fails(self, _mock) -> None:
        # If the container still exists, an inspect failure must keep failing
        # the run: silently skipping the stop would back up a hot volume and
        # report green without the stop guarantee.
        with self.assertRaises(BackupError):
            docker_mod.is_swarm_task("still-here")


def daemon_with(*names: str):
    """
    Args:
        names: the containers it knows; it inspects none of them.

    Returns:
        A stand-in for ``execute_shell_command`` that reads a name filter as a
        pattern, as docker does.
    """

    def run(command: list[str]) -> list[str]:
        if command[1] != "ps":
            raise BackupError("No such container", 1)
        patterns = [arg[len("name=") :] for arg in command if arg.startswith("name=")]
        return [n for n in names if all(re.search(p, n) for p in patterns)]

    return run


class TestRemovedContainer(unittest.TestCase):
    def test_a_similar_name_does_not_stand_in_for_a_removed_container(self) -> None:
        for other in ("app-1", "app.10", "my-app.1"):
            with (
                self.subTest(other=other),
                patch.object(docker_mod, "execute_shell_command", daemon_with(other)),
            ):
                self.assertTrue(docker_mod.is_swarm_task("app.1"))

    def test_a_container_that_is_still_there_is_found_among_similar_ones(self) -> None:
        daemon = daemon_with("app-1", "app.1")
        with (
            patch.object(docker_mod, "execute_shell_command", daemon),
            self.assertRaises(BackupError),
        ):
            docker_mod.is_swarm_task("app.1")


class TestFilterStoppable(unittest.TestCase):
    @patch.object(docker_mod, "is_swarm_task", side_effect=[False, True, False])
    def test_mixed_list_keeps_order_and_drops_tasks(self, _mock) -> None:
        result = docker_mod.filter_stoppable(["plain-1", "swarm-task", "plain-2"])
        self.assertEqual(result, ["plain-1", "plain-2"])


if __name__ == "__main__":
    unittest.main()
