from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from baudolo.restore.dumpfile import open_dump
from baudolo.restore.run import docker_exec

from .statements import mark_top_level
from .version import guard

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator
    from typing import IO

_SUPERUSER_ONLY_PREFIXES = (b"COMMENT ON EXTENSION", b"ALTER DEFAULT PRIVILEGES")
_CREATE_SCHEMA = b"CREATE SCHEMA "
_EMPTY_PRECLEAN_SQL = Path(__file__).parent / "empty_preclean.sql"
_OWNED_SCHEMAS_SQL = Path(__file__).parent / "owned_schemas.sql"


def _accept_existing(statement: bytes, owned: frozenset[bytes]) -> bytes:
    """
    Args:
        statement: a whole CREATE SCHEMA statement with its trailing newline.
        owned: the CREATE SCHEMA statements of the schemas the login owns.

    Returns:
        The statement, accepting an existing schema when the login owns it.
    """
    if statement.rstrip(b"\r\n") not in owned:
        return statement
    return b"CREATE SCHEMA IF NOT EXISTS " + statement[len(_CREATE_SCHEMA) :]


def filter_superuser_only_lines(
    lines: Iterable[bytes], owned: frozenset[bytes]
) -> Iterator[bytes]:
    """Fit a dump to the replay by an app login.

    Args:
        lines: dump lines including their trailing newlines.
        owned: the CREATE SCHEMA statements of the schemas the login owns.
            They accept an existing schema, because one may be there already.

    Yields:
        Every line except those of top-level statements starting with a
        superuser-only prefix. Function bodies, literals and COPY data are
        passed through untouched: they may legally hold the same bytes.
    """
    dropping = False
    schema = b""
    for line, top in mark_top_level(lines):
        if top:
            if schema:
                yield _accept_existing(schema, owned)
                schema = b""
            dropping = line.startswith(_SUPERUSER_ONLY_PREFIXES)
        if dropping:
            continue
        if schema or (top and line.startswith(_CREATE_SCHEMA)):
            schema += line
            continue
        yield line
    if schema:
        yield _accept_existing(schema, owned)


def _owned_schemas(
    container: str, login: list[str], docker_env: dict[str, str]
) -> frozenset[bytes]:
    listed = docker_exec(
        container,
        ["psql", "-qtA0", "-v", "ON_ERROR_STOP=1", *login],
        stdin=_OWNED_SCHEMAS_SQL.read_bytes(),
        capture=True,
        docker_env=docker_env,
    )
    return frozenset(filter(None, listed.stdout.split(b"\0")))


def _prepare(sql_path: str, owned: frozenset[bytes], prepared: IO[bytes]) -> None:
    prepared.seek(0)
    with open_dump(sql_path) as dump:
        prepared.writelines(filter_superuser_only_lines(dump, owned))
    prepared.truncate()
    prepared.seek(0)


def restore_postgres_sql(
    *,
    container: str,
    db_name: str,
    user: str,
    password: str,
    sql_path: str,
    empty: bool,
    check_version: bool = True,
) -> None:
    if not Path(sql_path).is_file():
        raise FileNotFoundError(sql_path)

    if check_version:
        guard(
            sql_path=sql_path,
            engine="postgres",
            container=container,
            user=user,
            password=password,
            client=["psql", "-d", db_name],
        )

    docker_env = {"PGPASSWORD": password}
    login = ["-U", user, "-d", db_name]
    owned = _owned_schemas(container, login, docker_env)

    # Filter into a spooled temp file instead of building the whole dump in
    # memory: production dumps reach many GB and the previous read/splitlines/
    # join needed roughly three times the dump size in RSS.
    with tempfile.TemporaryFile() as filtered:
        _prepare(sql_path, owned, filtered)
        if empty:
            docker_exec(
                container,
                ["psql", "-v", "ON_ERROR_STOP=1", *login],
                stdin=_EMPTY_PRECLEAN_SQL.read_bytes(),
                docker_env=docker_env,
            )
            remaining = _owned_schemas(container, login, docker_env)
            if remaining != owned:
                _prepare(sql_path, remaining, filtered)
        docker_exec(
            container,
            ["psql", "--single-transaction", "-v", "ON_ERROR_STOP=1", *login],
            stdin=filtered,
            docker_env=docker_env,
        )

    print(f"PostgreSQL restore complete for db '{db_name}'.")
