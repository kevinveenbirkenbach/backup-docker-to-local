from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

import atheris
from pandas.errors import ParserError

with atheris.instrument_imports(include=["baudolo"]):
    from baudolo.backup.dumps import load_databases_df
    from baudolo.databases import (
        CLUSTER_ROW,
        COLUMNS,
        DELIMITER,
        DatabasesCsvError,
        validate_database,
    )

_HEADER = (DELIMITER.join(COLUMNS) + "\n").encode()
_SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
_CSV_PATH = Path(tempfile.mkdtemp(prefix="baudolo-fuzz-")) / "databases.csv"


def test_one_input(data: bytes) -> None:
    _CSV_PATH.write_bytes(_HEADER + data)
    try:
        df = load_databases_df(str(_CSV_PATH))
    except (ParserError, UnicodeDecodeError):
        return
    for instance in df["instance"].unique():
        entries = df[df["instance"] == instance]
        for row in entries.itertuples(index=False):
            (getattr(row, "username", "") or "").strip()
            (getattr(row, "password", "") or "").strip()
            try:
                name = validate_database(
                    getattr(row, "database", ""), instance=instance
                )
            except DatabasesCsvError:
                continue
            assert name == CLUSTER_ROW or _SAFE_NAME.fullmatch(name), name


def main() -> None:
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
