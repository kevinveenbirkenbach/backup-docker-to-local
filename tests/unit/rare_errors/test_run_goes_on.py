from __future__ import annotations

import contextlib
import io
import tempfile
from unittest import TestCase, main, mock

from baudolo.backup import layout
from baudolo.backup.shell import BackupError
from tests.unit.backup.test_app_hard_restart_state import drive as drive_projects
from tests.unit.backup.test_app_volume_failure import BROKEN, LATER, drive

NO_MEMORY = OSError(12, "Cannot allocate memory")


class TestRunGoesOn(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.backups_dir = tmp.name

    def test_a_docker_start_that_cannot_run_is_reported(self) -> None:
        def change(_containers: list[str], status: str) -> None:
            if status == "start":
                raise NO_MEMORY

        run = drive(
            self.backups_dir,
            [LATER],
            BackupError("unused"),
            overrides={
                "requires_stop": mock.Mock(return_value=True),
                "filter_stoppable": mock.Mock(return_value=["web"]),
                "change_containers_status": change,
            },
        )
        self.assertEqual((run["rc"], run["volumes"]), (1, [LATER]))
        self.assertRegex(run["stderr"], "containers started after their copy: web")

    def test_an_rm_that_cannot_run_fails_only_its_volume(self) -> None:
        with mock.patch.object(layout, "execute_shell_command", side_effect=NO_MEMORY):
            run = drive(
                self.backups_dir,
                [BROKEN, LATER],
                BackupError("dump failed"),
                overrides={"requires_stop": mock.Mock(return_value=False)},
            )
        self.assertEqual((run["rc"], run["volumes"]), (1, [LATER]))
        self.assertNotIn(BROKEN, run["entries"])
        self.assertIn("Cannot allocate memory", run["stderr"])

    def test_an_error_that_ends_the_run_leaves_no_named_project_down(self) -> None:
        restarted = mock.Mock(return_value=[])
        with (
            self.assertRaisesRegex(ValueError, "databases.csv"),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            drive_projects(
                ["mailu", "stalwart"],
                [],
                extra=("--shutdown",),
                overrides={
                    "docker_volume_names": mock.Mock(return_value=["mail", "web"]),
                    "backup_dumps_for_volume": mock.Mock(
                        side_effect=[mock.Mock(), ValueError("bad databases.csv")]
                    ),
                    "projects_left_down": lambda _dir, names: [
                        name for name in names if name == "mailu"
                    ],
                    "handle_docker_compose_services": restarted,
                },
            )
        restarted.assert_called_once_with("/compose", ["mailu"])


if __name__ == "__main__":
    main()
