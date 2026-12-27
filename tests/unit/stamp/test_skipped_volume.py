from __future__ import annotations

import contextlib
import io
import shutil
import tempfile
from pathlib import Path
from unittest import TestCase, main, mock

import dirval

from baudolo.backup import layout
from baudolo.backup.shell import BackupError
from baudolo.generation import MANIFEST_FILE
from tests.unit.backup.test_app_volume_failure import DETACHED, LATER, drive

IGNORED = "ignored"


class TestStampAfterASkippedVolume(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.backups_dir = tmp.name

    def check(self, version_dir: Path) -> int:
        with (
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit) as caught,
        ):
            dirval.validate(version_dir)
        return caught.exception.code

    def back_up(self, skipped: str) -> Path:
        refused = BackupError("rm: Operation not permitted", 1)
        with mock.patch.object(layout, "execute_shell_command", side_effect=refused):
            run = drive(
                self.backups_dir,
                [skipped, LATER],
                BackupError("unused"),
                overrides={
                    "requires_stop": mock.Mock(return_value=False),
                    "stamp_directory": layout.stamp_directory,
                    "volume_is_fully_ignored": mock.Mock(
                        side_effect=[skipped == IGNORED, False]
                    ),
                },
            )
        self.assertEqual((run["rc"], run["volumes"]), (0, [LATER]))
        (manifest,) = Path(self.backups_dir).rglob(MANIFEST_FILE)
        return manifest.parent

    def assert_the_stamp_covers_no_leftover_of(self, skipped: str) -> None:
        version_dir = self.back_up(skipped)
        before = self.check(version_dir)
        for left in version_dir.iterdir():
            if left.is_dir() and left.name != LATER:
                shutil.rmtree(left)
        self.assertEqual((before, self.check(version_dir)), (0, 0))

    def test_a_volume_without_a_store(self) -> None:
        self.assert_the_stamp_covers_no_leftover_of(DETACHED)

    def test_a_volume_whose_containers_are_all_ignored(self) -> None:
        self.assert_the_stamp_covers_no_leftover_of(IGNORED)


if __name__ == "__main__":
    main()
