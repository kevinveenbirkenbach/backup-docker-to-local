"""Where a backup run puts its files, and how a finished run is stamped."""

from __future__ import annotations

import json
import pathlib
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING

from dirval import create_stamp_file
from dirval.core import STAMP_FILENAME

from baudolo.generation import MANIFEST_FILE, manifest_document

from .shell import BackupError, execute_shell_command

if TYPE_CHECKING:
    from collections.abc import Iterator

DISCARDED_PREFIX = ".discarded-"


def get_machine_id() -> str:
    return execute_shell_command(["sha256sum", "/etc/machine-id"])[0][0:64]


@contextmanager
def _whole_or_absent(path: pathlib.Path) -> Iterator[None]:
    """
    Args:
        path: the file the block writes.

    Raises:
        OSError: the file could not be written. No part of it stays, unless the
            message names it.
    """
    try:
        yield
    except OSError as error:
        try:
            path.unlink(missing_ok=True)
        except OSError as refused:
            raise OSError(
                f"{error}\n{path} is not whole and could not be removed; "
                f"remove it by hand: {refused}"
            ) from error
        raise


def stamp_directory(version_dir: str) -> None:
    """
    Use dirval as a Python library to stamp the directory (no CLI dependency).

    Raises:
        OSError: the stamp could not be written, or dirval refused to write it.
    """
    try:
        with _whole_or_absent(pathlib.Path(version_dir) / STAMP_FILENAME):
            create_stamp_file(version_dir)
    except SystemExit as error:
        raise OSError(
            f"dirval refused to stamp {version_dir}, exit code {error.code}"
        ) from error


def create_version_directory(versions_dir: str, backup_time: str) -> str:
    version_dir = str(pathlib.Path(versions_dir) / backup_time)
    try:
        pathlib.Path(version_dir).mkdir(parents=True)
    except FileExistsError:
        raise BackupError(
            f"generation {backup_time} already exists at {version_dir}; "
            "another run claimed this second - refusing to write into it, "
            "since the mirroring copy would replace the files of that generation"
        ) from None
    return version_dir


def create_volume_directory(version_dir: str, volume_name: str) -> str:
    path = pathlib.Path(version_dir) / volume_name
    path.mkdir(parents=True, exist_ok=True)
    return str(path)


def discard_volume_directory(volume_dir: str) -> None:
    """
    Args:
        volume_dir: the directory of a volume whose backup failed, which may be
            absent; neither a restore nor a later ``--link-dest`` may find its
            partial dump. One that cannot be removed gets a name that no volume
            can have, because the name of a docker volume never starts with a
            dot.
    """
    try:
        execute_shell_command(["rm", "-rf", "--", volume_dir])
    except (BackupError, OSError) as error:
        left = pathlib.Path(volume_dir)
        marked = left.with_name(f"{DISCARDED_PREFIX}{left.name}")
        try:
            left.rename(marked)
        except FileNotFoundError:
            return
        except OSError as refused:
            print(
                f"ERROR: {volume_dir} could not be removed or renamed. Do not "
                f"restore from {volume_dir}, and remove it by hand before the "
                f"next backup, which could build on it.\n{error}\n{refused}",
                file=sys.stderr,
                flush=True,
            )
            return
        print(
            f"ERROR: {volume_dir} could not be removed. It is now {marked}, where "
            "no restore and no later backup looks for it; remove it by hand.\n"
            f"{error}",
            file=sys.stderr,
            flush=True,
        )


def write_manifest(version_dir: str, volumes: dict[str, dict[str, bool]]) -> str:
    """Record the generation's layout and per-volume outcome.

    Written before the directory is stamped, so the stamp covers it.

    Args:
        version_dir: the generation directory.
        volumes: per volume name, ``database`` and ``dumped``.

    Returns:
        The path written.
    """
    path = pathlib.Path(version_dir) / MANIFEST_FILE
    with _whole_or_absent(path), path.open("w", encoding="utf-8") as handle:
        json.dump(manifest_document(volumes), handle, indent=2, sort_keys=True)
        handle.write("\n")
    return str(path)
