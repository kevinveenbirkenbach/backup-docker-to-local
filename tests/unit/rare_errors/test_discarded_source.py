from __future__ import annotations

import contextlib
import io
import tempfile
from pathlib import Path
from unittest import TestCase, main, mock

from baudolo.restore import __main__ as cli

SOURCES = (
    ".discarded-data",
    ".discarded-data/",
    "./.discarded-data",
    ".discarded-data/files/..",
)


class TestDiscardedSource(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.backups = tmp.name
        folder = Path(tmp.name) / "machine" / "stack" / "20260101" / ".discarded-data"
        for part in ("files", "sql"):
            (folder / part).mkdir(parents=True)
        for dump in ("app.backup.sql.gz", "db.cluster.backup.sql.gz"):
            (folder / "sql" / dump).write_bytes(b"half")

    def restore(self, engine: str, volume: str, *extra: str) -> tuple[int, str, list]:
        err = io.StringIO()
        targets = mock.Mock()
        argv = [engine, volume, "machine", "20260101", "--repo-name", "stack"]
        with (
            mock.patch.multiple(
                cli,
                restore_volume_files=targets.files,
                restore_postgres_sql=targets.postgres,
                restore_cluster_sql=targets.cluster,
                restore_mariadb_sql=targets.mariadb,
            ),
            contextlib.redirect_stderr(err),
        ):
            targets.files.return_value = 0
            code = cli.main([*argv, "--backups-dir", self.backups, *extra])
        return code, err.getvalue(), targets.mock_calls

    def assert_refused(self, engine: str, volume: str, *extra: str) -> None:
        code, err, calls = self.restore(engine, volume, *extra)
        self.assertEqual((code, calls), (1, []), err)
        self.assertIn("partial copy", err)

    def test_no_files_come_from_it(self) -> None:
        for source in SOURCES:
            with self.subTest(source):
                self.assert_refused("files", "data", "--source-volume", source)

    def test_no_dump_comes_from_it(self) -> None:
        engine_args = ("--container", "db", "--db-password", "secret", "--empty")
        for engine, extra in (
            ("postgres", ("--db-name", "app")),
            ("mariadb", ("--db-name", "app")),
            ("cluster", ("--instance", "db", "--db-user", "postgres")),
        ):
            with self.subTest(engine):
                self.assert_refused(engine, ".discarded-data", *engine_args, *extra)


if __name__ == "__main__":
    main()
