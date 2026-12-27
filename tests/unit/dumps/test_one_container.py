from __future__ import annotations

import contextlib
import io
import tempfile
from pathlib import Path
from unittest import TestCase, main, mock

import pandas as pd

from baudolo.backup import db, dumps
from baudolo.backup.shell import BackupError
from baudolo.databases import COLUMNS

FIRST = "app_database.1.first"
SECOND = "app_database.2.second"
ROWS = [("app", name, "app", "secret") for name in ("blog", "shop")]


class TestDumpsOfOneContainer(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.volume = Path(tmp.name) / "20260101" / "data"
        self.removed_at: tuple[str, str] | None = None

    def dump(self, command: list[str], out_file: str, **_) -> None:
        container = next(arg for arg in command if arg in (FIRST, SECOND))
        name = command[command.index("-d") + 1]
        if (container, name) == self.removed_at:
            raise BackupError(f"No such container: {container}", 1)
        Path(out_file).write_text(container, encoding="utf-8")

    def back_up(self) -> dumps.VolumeOutcome:
        with (
            mock.patch.object(db, "execute_to_gzip", side_effect=self.dump),
            mock.patch.object(
                dumps, "container_engine", return_value=("postgres", "pg_dumpall")
            ),
            mock.patch.object(dumps, "is_listed", return_value=False),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return dumps.backup_dumps_for_volume(
                containers=[FIRST, SECOND],
                vol_dir=str(self.volume),
                databases_df=pd.DataFrame(ROWS, columns=list(COLUMNS)),
                database_containers=[],
            )

    def saved(self) -> dict[str, str]:
        return {
            str(path.relative_to(self.volume)): path.read_text(encoding="utf-8")
            for path in self.volume.rglob("*")
            if path.is_file()
        }

    def whole_set_of(self, container: str) -> dict[str, str]:
        return {f"sql/{name}.backup.sql.gz": container for _, name, _, _ in ROWS}

    def test_a_second_container_removed_half_way_replaces_no_dump(self) -> None:
        self.removed_at = (SECOND, "shop")
        self.assertTrue(self.back_up().dumped)
        self.assertEqual(self.saved(), self.whole_set_of(FIRST))

    def test_a_first_container_removed_half_way_leaves_no_dump(self) -> None:
        self.removed_at = (FIRST, "shop")
        self.assertTrue(self.back_up().dumped)
        self.assertEqual(self.saved(), self.whole_set_of(SECOND))


if __name__ == "__main__":
    main()
