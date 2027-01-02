from __future__ import annotations

import json
import os
import pathlib
import stat
import time
from dataclasses import dataclass, field

from baudolo.generation import COMPARED_FILE, FILES_DIR
from baudolo.stale import drop_stale, entries_below

from .shell import BackupError, execute_shell_command

RSYNC = ["rsync", "-aHAX", "-P", "--no-D", "--delete", "--delete-excluded"]
RSYNC_VANISHED = 24
UNCHECKED_DIR = "draft"
CTIME_MARGIN_SECONDS = 3600
BASE_MARGIN_SECONDS = 86400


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
    def on_this_host(self) -> bool:
        return self.driver == "local" and not self.options

    @property
    def detached(self) -> bool:
        """Whether the volume has a store of its own and shows no file of it.

        Raises:
            BackupError: the store is mounted and cannot be read.
        """
        if self.on_this_host and self.mountpoint:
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


def compared_since(last: str) -> float:
    """
    Args:
        last: the files of a volume in a generation, as get_last_backup_dir
            gives them.

    Returns:
        The first ctime, in seconds since the epoch, that a file changed after
        that copy can have; 0 when nothing says that the copy was compared.
    """
    try:
        began = float((pathlib.Path(last).parent / COMPARED_FILE).read_text())
    except (OSError, ValueError):
        return 0
    return began - BASE_MARGIN_SECONDS if began <= time.time() else 0


def clock_set_back(began: float, started: float) -> bool:
    """
    Args:
        began: ``time.time()`` at the start of a copy.
        started: ``time.monotonic()`` at the same moment.

    Returns:
        Whether a file changed since then can have a ctime older than the
        margin of ``backup_changes``.
    """
    passed = time.monotonic() - started
    return time.time() - began < passed - CTIME_MARGIN_SECONDS


def symlinks(tree: str) -> list[str]:
    """
    Args:
        tree: the folder to walk, without following a symlink.

    Returns:
        The path of every symlink below *tree*, relative to it.

    Raises:
        InterruptedError: a signal told the run to end.
    """
    return [
        os.path.relpath(entry.path, tree)
        for entry in entries_below(tree)
        if entry.is_symlink()
    ]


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


def _replace_stale(command: list[str], source: str, dest: str, since: float) -> None:
    """
    Args:
        command: the rsync call without its two paths.
        since: see ``drop_stale``.

    Raises:
        BackupError: a file could not be compared or copied.
    """
    try:
        dropped = drop_stale(source, dest, since)
    except InterruptedError:
        raise
    except OSError as error:
        raise BackupError(f"cannot compare {dest} with {source}: {error}") from error
    if dropped:
        _rsync([*command, source, dest])


def _places(
    versions_dir: str, volume_name: str, volume_dir: str
) -> tuple[str | None, str]:
    """
    Returns:
        The files of the volume in the previous generation, None without one,
        and the folder for them in this generation, which exists then.
    """
    dest = f"{pathlib.Path(volume_dir) / FILES_DIR}/"
    pathlib.Path(dest).mkdir(parents=True, exist_ok=True)
    return get_last_backup_dir(versions_dir, volume_name, dest), dest


def _copy(command: list[str], last: str | None, source: str, dest: str) -> None:
    """
    Args:
        command: the rsync call without its two paths.
        last: the previous generation, None without one.
    """
    if last is None or not _rsync_linked(command, last, source, dest):
        _rsync([*command, source, dest])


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
        authoritative: nothing writes to the source any more, so every file has
            to be right after this pass. It reads all files on both sides.
        source: directory to read from - the volume's mountpoint, or its path
            inside a snapshot.
    """
    began = time.time()
    last, dest = _places(versions_dir, volume_name, volume_dir)
    command = [*RSYNC, "--checksum"] if authoritative else RSYNC
    _copy(command, last, source, dest)
    if last is not None and not authoritative:
        _replace_stale(RSYNC, source, dest, compared_since(last))
    (pathlib.Path(volume_dir) / COMPARED_FILE).write_text(f"{began}\n")


def backup_changes(
    versions_dir: str,
    volume_name: str,
    volume_dir: str,
    *,
    source: str,
    copied_since: float,
) -> None:
    """Bring a copy up to date once nothing writes to the volume any more.

    Args:
        source: the volume's mountpoint.
        copied_since: when the ``backup_volume`` began that wrote the copy in
            full, in seconds since the epoch. Only files changed since then are
            compared by content.
    """
    last, dest = _places(versions_dir, volume_name, volume_dir)
    _copy(RSYNC, last, source, dest)
    _replace_stale(RSYNC, source, dest, copied_since - CTIME_MARGIN_SECONDS)
