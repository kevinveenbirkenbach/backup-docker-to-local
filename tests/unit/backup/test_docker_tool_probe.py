import contextlib
import io
import sys
import unittest
from unittest.mock import patch

from baudolo.backup import docker as docker_mod
from baudolo.backup.shell import BackupError

RUNC_NOT_FOUND = (
    b"OCI runtime exec failed: exec failed: unable to start container process: "
    b'exec: "pg_dumpall": executable file not found in $PATH'
)
CRUN_NOT_FOUND = (
    b"crun: executable file `pg_dumpall` not found in $PATH: No such file or directory"
)


class TestImageId(unittest.TestCase):
    def test_the_id_is_returned_without_surrounding_whitespace(self) -> None:
        with patch.object(
            docker_mod, "execute_shell_command", return_value=["sha256:abc \n"]
        ):
            self.assertEqual(docker_mod.image_id("c1"), "sha256:abc")


class TestHasTool(unittest.TestCase):
    def test_a_tool_that_runs_is_present(self) -> None:
        with patch.object(docker_mod, "execute_shell_command", return_value=[]):
            self.assertTrue(docker_mod.has_tool("c1", "pg_dumpall"))

    def test_a_tool_missing_from_the_image_is_absent(self) -> None:
        not_found = BackupError(
            'exec: "mysqldump": executable file not found in $PATH', 127
        )
        with patch.object(docker_mod, "execute_shell_command", side_effect=not_found):
            self.assertFalse(docker_mod.has_tool("c1", "mysqldump"))

    def test_a_missing_tool_reported_as_126_is_absent(self) -> None:
        for runtime_message in (RUNC_NOT_FOUND, CRUN_NOT_FOUND):
            with self.subTest(runtime_message=runtime_message):
                not_found = BackupError("exec failed", 126, runtime_message)
                with patch.object(
                    docker_mod, "execute_shell_command", side_effect=not_found
                ):
                    self.assertFalse(docker_mod.has_tool("c1", "pg_dumpall"))

    def test_a_failed_exec_is_not_read_as_a_missing_tool(self) -> None:
        """containerd timed out on the io pipes of a mariadb that ships the tool."""
        pipe_timeout = (
            b"DeadlineExceeded: failed to start io pipe copy: unable to copy pipes"
        )
        transient = BackupError(pipe_timeout.decode(), 126, pipe_timeout)
        with (
            patch.object(docker_mod, "execute_shell_command", side_effect=transient),
            self.assertRaises(BackupError),
        ):
            docker_mod.has_tool("c1", "mariadb-dump")

    def test_the_probe_needs_no_shell_in_the_image(self) -> None:
        """A distroless database ships no shell; `sh -c` would deny every tool."""
        captured = []

        def _capture(cmd):
            captured.append(cmd)
            return []

        with patch.object(docker_mod, "execute_shell_command", side_effect=_capture):
            docker_mod.has_tool("c1", "pg_dumpall")

        self.assertEqual(
            captured, [["docker", "exec", "c1", "pg_dumpall", "--version"]]
        )


class TestProbeExitCode(unittest.TestCase):
    def _probe_exiting(self, code: int, stderr: str = "") -> bool:
        argv = [
            sys.executable,
            "-c",
            f"import sys; sys.stderr.write({stderr!r}); sys.exit({code})",
        ]
        with (
            patch.object(docker_mod, "docker_exec_argv", return_value=argv),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return docker_mod.has_tool("c1", "mariadb-dump")

    def test_exit_127_of_the_real_command_reads_as_absent(self) -> None:
        self.assertFalse(self._probe_exiting(127))

    def test_any_other_exit_of_the_real_command_raises(self) -> None:
        with self.assertRaises(BackupError) as caught:
            self._probe_exiting(126)
        self.assertEqual(caught.exception.returncode, 126)

    def test_exit_126_with_the_runtime_not_found_message_reads_as_absent(
        self,
    ) -> None:
        self.assertFalse(
            self._probe_exiting(
                126, 'exec: "mariadb-dump": executable file not found in $PATH'
            )
        )


if __name__ == "__main__":
    unittest.main()
