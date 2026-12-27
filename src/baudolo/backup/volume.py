from __future__ import annotations

import json
import os
import pathlib
import stat
from dataclasses import dataclass, field

from baudolo.generation import FILES_DIR
from baudolo.signals import END_REQUEST

from .shell import BackupError, execute_shell_command

RSYNC_VANISHED = 24
UNCHECKED_DIR = "draft"


@dataclass(frozen=True)
class Backing:
    """Where a docker volume actually keeps its data.

    Args:
        mountpoint: the path the daemon reports.
        driver: the volume driver, ``local`` for the built-in one.
        options: the driver options; a non-empty map means the mountpoint is a
            mount target rather than the storage itself.
        name: the name of the volume, for messages.
    """

    mountpoint: str
    driver: str = "local"
    options: dict = field(default_factory=dict)
    name: str = ""

    @property
    def source(self) -> str:
        return f"{self.mountpoint}/"

    @property
    def detached(self) -> bool:
        """Whether the volume has a store of its own and shows no file of it.

        Raises:
            BackupError: the store is mounted and cannot be read.
        """
        if self.driver == "local" and not self.options and self.mountpoint:
            return False
        try:
            with os.scandir(self.mountpoint) as entries:
                return next(entries, None) is None
        except (FileNotFoundError, NotADirectoryError):
            return True
        except OSError as error:
            raise BackupError(f"cannot read volume '{self.name}': {error}") from error


def inspect_backing(volume_name: str) -> Backing:
    reported = execute_shell_command(
        ["docker", "volume", "inspect", "--format", "{{json .}}", volume_name]
    )[0]
    data = json.loads(reported)
    return Backing(
        data.get("Mountpoint") or "",
        data.get("Driver") or "",
        data.get("Options") or {},
        volume_name,
    )


def get_last_backup_dir(
    versions_dir: str, volume_name: str, current_backup_dir: str
) -> str | None:
    versions = sorted(os.listdir(versions_dir), reverse=True)
    for version in versions:
        candidate = f"{pathlib.Path(versions_dir) / version / volume_name / FILES_DIR}/"
        if candidate != current_backup_dir and pathlib.Path(candidate).is_dir():
            return candidate
    return None


def symlinks(tree: str) -> list[str]:
    """
    Args:
        tree: the folder to walk, without following a symlink.

    Returns:
        The path of every symlink below *tree*, relative to it.

    Raises:
        InterruptedError: a signal told the run to end.
    """
    found: list[str] = []
    pending = [tree]
    while pending:
        END_REQUEST.refuse()
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_symlink():
                    found.append(os.path.relpath(entry.path, tree))
                elif entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
    return found


def _is_folder(path: pathlib.Path) -> bool:
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def has_folder_at(tree: str, paths: list[str]) -> bool:
    """
    Args:
        tree: the folder the paths are relative to.
        paths: symlinks of the previous generation.

    Returns:
        True when one of *paths* is a real folder in *tree*, or cannot be read.
    """
    return any(_is_folder(pathlib.Path(tree) / path) for path in paths)


def _rsync(command: list[str]) -> None:
    try:
        execute_shell_command(command)
    except BackupError as e:
        if e.returncode != RSYNC_VANISHED:
            raise
        print("Warning: Some files vanished before transfer. Continuing.", flush=True)


def _rsync_linked(command: list[str], last: str, source: str, dest: str) -> bool:
    """
    Args:
        command: the rsync call without its two paths.
        last: the previous generation, whose unchanged files are hard-linked.
        dest: an existing folder. It carries another name until the copy is
            checked, so a run that is killed leaves no previous generation.

    Returns:
        False when *dest* holds no copy, because a symlink of *last* could have
        led rsync out of the generation, or *last* could not be read in full.
    """
    try:
        links = symlinks(last)
    except InterruptedError:
        raise
    except OSError as error:
        print(f"Warning: Copying without {last}: {error.strerror}", flush=True)
        return False
    if has_folder_at(source, links):
        return False
    unchecked = pathlib.Path(dest).rename(pathlib.Path(dest).parent / UNCHECKED_DIR)
    failure = None
    try:
        _rsync([*command, f"--link-dest={last}", source, f"{unchecked}/"])
    except BackupError as error:
        failure = error
    led_outside = has_folder_at(str(unchecked), links)
    if led_outside:
        execute_shell_command(["rm", "-rf", "--", str(unchecked)])
    else:
        unchecked.rename(dest)
    if failure is not None:
        raise failure
    return not led_outside


def backup_volume(
    versions_dir: str,
    volume_name: str,
    volume_dir: str,
    *,
    authoritative: bool,
    source: str,
) -> None:
    """Perform incremental file backup of a Docker volume.

    Args:
        authoritative: compare source and destination by content instead of by
            size and whole-second mtime. Required on a pass whose destination was
            already written from a live source, where a file can differ while
            both attributes still agree.
        source: directory to read from - the volume's mountpoint, or its path
            inside a snapshot.
    """
    dest = f"{pathlib.Path(volume_dir) / FILES_DIR}/"
    pathlib.Path(dest).mkdir(parents=True, exist_ok=True)

    last = get_last_backup_dir(versions_dir, volume_name, dest)
    cmd = ["rsync", "-aHAX", "-P", "--no-D", "--delete", "--delete-excluded"]
    if authoritative:
        cmd.append("--checksum")
    if last is None or not _rsync_linked(cmd, last, source, dest):
        _rsync([*cmd, source, dest])
