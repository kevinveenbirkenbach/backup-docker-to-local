from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from baudolo.backup import app
from baudolo.backup.dumps import VolumeOutcome
from baudolo.backup.shell import BackupError
from baudolo.backup.volume import Backing
from baudolo.generation import MANIFEST_FILE

from . import REQUIRED_PAIRS

BROKEN = "broken"
LATER = "later"
PROBE_ERROR = "docker exec probe exited 1"


def drive(backups_dir: str, volumes: list[str], dump_error: Exception) -> dict:
    """Run main() over real generation directories and stubbed docker calls.

    Args:
        backups_dir: real directory the generation is written into.
        volumes: the volumes docker reports.
        dump_error: what the dump step raises for the volume ``BROKEN``, after
            leaving a partial file in its directory.

    Returns:
        ``rc`` main's return value, ``copied`` the volumes whose files were
        copied, ``entries`` and ``volumes`` the generation's entries and its
        manifest volumes, ``stamped`` the entries at stamp time or None without
        a stamp, ``stderr`` what main wrote there.
    """
    argv = ["baudolo"]
    for flag, value in REQUIRED_PAIRS:
        argv += [flag, backups_dir if flag == "--backups-dir" else value]

    copied: list[str] = []
    stamped: list[list[str]] = []

    def entries(version_dir: str | Path) -> list[str]:
        return sorted(path.name for path in Path(version_dir).iterdir())

    def dumps(*, containers, vol_dir, databases_df, database_containers):
        if Path(vol_dir).name == BROKEN:
            (Path(vol_dir) / "partial.sql.gz").write_bytes(b"half")
            raise dump_error
        return VolumeOutcome(database=False, dumped=False)

    def copy(versions_dir, volume_name, volume_dir, *, authoritative, source):
        copied.append(volume_name)

    stderr = io.StringIO()
    with (
        mock.patch("sys.argv", argv),
        mock.patch.object(app, "get_machine_id", return_value="machine"),
        mock.patch.object(app, "load_databases_df", return_value=None),
        mock.patch.object(app, "docker_volume_names", return_value=volumes),
        mock.patch.object(app, "containers_using_volume", return_value=["c"]),
        mock.patch.object(app, "volume_is_fully_ignored", return_value=False),
        mock.patch.object(app, "backup_dumps_for_volume", side_effect=dumps),
        mock.patch.object(app, "inspect_backing", return_value=Backing("/data")),
        mock.patch.object(app, "requires_stop", return_value=False),
        mock.patch.object(app, "backup_volume", side_effect=copy),
        mock.patch.object(
            app,
            "stamp_directory",
            side_effect=lambda path: stamped.append(entries(path)),
        ),
        mock.patch.object(app, "handle_docker_compose_services", return_value=[]),
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(stderr),
    ):
        rc = app.main()
    (manifest,) = Path(backups_dir).rglob(MANIFEST_FILE)
    return {
        "rc": rc,
        "copied": copied,
        "entries": entries(manifest.parent),
        "volumes": sorted(json.loads(manifest.read_text())["volumes"]),
        "stamped": stamped[0] if stamped else None,
        "stderr": stderr.getvalue(),
    }


class TestVolumeFailure(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.backups_dir = tmp.name

    def run_over(self, *volumes: str) -> dict:
        error = BackupError(PROBE_ERROR, returncode=1)
        return drive(self.backups_dir, list(volumes), error)

    def test_the_run_exits_non_zero(self) -> None:
        self.assertNotEqual(self.run_over(BROKEN, LATER)["rc"], 0)

    def test_a_later_volume_is_still_copied(self) -> None:
        self.assertEqual(self.run_over(BROKEN, LATER)["copied"], [LATER])

    def test_the_generation_holds_nothing_of_the_failed_volume(self) -> None:
        run = self.run_over(BROKEN, LATER)
        self.assertEqual(run["entries"], sorted([LATER, MANIFEST_FILE]))
        self.assertEqual(run["volumes"], [LATER])

    def test_a_generation_with_a_failed_volume_gets_no_stamp(self) -> None:
        self.assertIsNone(self.run_over(LATER, BROKEN)["stamped"])

    def test_a_generation_without_any_volume_gets_no_stamp(self) -> None:
        run = self.run_over()
        self.assertIsNone(run["stamped"])
        self.assertIn("no stamp", run["stderr"])

    def test_the_stamp_of_a_whole_generation_covers_its_manifest(self) -> None:
        run = self.run_over(LATER)
        self.assertEqual(run["rc"], 0)
        self.assertEqual(run["stamped"], sorted([LATER, MANIFEST_FILE]))

    def test_the_failure_is_logged_with_volume_and_error(self) -> None:
        stderr = self.run_over(BROKEN, LATER)["stderr"]
        self.assertIn(BROKEN, stderr)
        self.assertIn(PROBE_ERROR, stderr)

    def test_an_error_other_than_backup_error_still_aborts_the_run(self) -> None:
        with self.assertRaises(RuntimeError):
            drive(self.backups_dir, [BROKEN, LATER], RuntimeError("bug"))
        self.assertEqual(list(Path(self.backups_dir).rglob(MANIFEST_FILE)), [])


if __name__ == "__main__":
    unittest.main()
