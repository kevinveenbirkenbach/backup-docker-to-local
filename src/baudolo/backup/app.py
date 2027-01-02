"""Back up every Docker volume of a host into a timestamped generation."""

from __future__ import annotations

import sys
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from baudolo.output import lasting_output
from baudolo.restart_state import as_locks_free, name_unnamed_marks
from baudolo.signals import END_REQUEST

from .cli import parse_args
from .compose import (
    compose_projects_with_containers,
    handle_docker_compose_services,
    projects_left_down,
)
from .docker import (
    change_containers_status,
    containers_using_volume,
    docker_volume_names,
    filter_stoppable,
)
from .dumps import VolumeOutcome, backup_dumps_for_volume, load_databases_df
from .layout import (
    create_version_directory,
    create_volume_directory,
    discard_volume_directory,
    get_machine_id,
    stamp_directory,
    write_manifest,
)
from .policy import requires_stop, volume_is_fully_ignored
from .shell import BackupError
from .snapshot import snapshot_source, volume_snapshot
from .volume import backup_changes, backup_volume, clock_set_back, inspect_backing

if TYPE_CHECKING:
    from argparse import Namespace
    from collections.abc import Callable

    from pandas import DataFrame

    from .volume import Backing


def finish_generation(
    version_dir: str, outcomes: dict[str, VolumeOutcome], failed: list[str]
) -> bool:
    """
    Args:
        version_dir: the generation directory.
        outcomes: per volume name, what the run captured of it.
        failed: names of the volumes whose backup failed.

    Returns:
        False when the manifest, or a stamp that was due, could not be written.
    """
    try:
        write_manifest(version_dir, outcomes)
        if outcomes and not failed:
            stamp_directory(version_dir)
            return True
    except (OSError, ValueError, RecursionError) as error:
        print(
            f"ERROR: {version_dir} gets no stamp, because a file in it could not "
            "be hashed, or its manifest or stamp could not be written. Fix the "
            f"cause below and run the backup again.\n{error}",
            file=sys.stderr,
            flush=True,
        )
        return False

    reason = "a volume failed" if failed else "no volume was backed up"
    print(
        f"WARNING: {version_dir} gets no stamp, because {reason}.",
        file=sys.stderr,
        flush=True,
    )
    return True


@dataclass(frozen=True)
class Run:
    """What all volumes of one backup run share.

    Args:
        args: the command line.
        versions_dir: the folder of all generations.
        version_dir: the generation of this run.
        databases_df: the rows of databases.csv, None without dumps.
        resolve_source: maps a path into the snapshot, None without one.
        stopped: containers the run stopped that do not run again.
        not_started: containers that did not start after a copy.
    """

    args: Namespace
    versions_dir: str
    version_dir: str
    databases_df: DataFrame | None
    resolve_source: Callable[[str], str] | None
    stopped: set[str] = field(default_factory=set)
    not_started: list[str] = field(default_factory=list)


def copy_stopped(
    run: Run, backing: Backing, live: Callable[..., None], containers: list[str]
) -> None:
    """
    Args:
        run: the backup run.
        backing: the volume.
        live: copies the volume from its own store, told whether the copy is
            authoritative.
        containers: the containers using the volume.

    Raises:
        BackupError: no copy of the volume could be made.
        InterruptedError: a signal told the run to end. The containers run.
    """
    failure = None
    began, started = time.time(), time.monotonic()
    try:
        live(authoritative=False)
    except BackupError as error:
        failure = error
    END_REQUEST.refuse()
    if failure is not None:
        print(
            f"WARNING: live pre-copy of volume '{backing.name}' failed; "
            f"the copy with its containers stopped replaces it.\n{failure}",
            flush=True,
        )
    stoppable = filter_stoppable(containers)
    run.stopped.update(stoppable)
    try:
        change_containers_status(stoppable, "stop")
        if not backing.detached:
            trusted = (
                failure is None
                and backing.on_this_host
                and not clock_set_back(began, started)
            )
            live(**{"copied_since": began} if trusted else {"authoritative": True})
        elif failure is None:
            print(
                f"WARNING: volume '{backing.name}' has a store of its own, which "
                "docker unmounted with its containers; keeping the live copy.",
                flush=True,
            )
        else:
            raise BackupError(
                f"docker unmounted the store of volume '{backing.name}' with its "
                "containers, and its live copy failed"
            )
    finally:
        if not run.args.shutdown:
            start_again(run, stoppable)


def start_again(run: Run, containers: list[str]) -> None:
    """
    Args:
        run: the backup run; it remembers containers that do not start, so the
            copy made while they were stopped stays.
        containers: the containers stopped for a copy.
    """
    try:
        change_containers_status(containers, "start")
    except (BackupError, OSError) as error:
        run.not_started.extend(containers)
        print(
            f"ERROR: not all of {', '.join(containers)} started after the copy. "
            f"Repair the cause below, then run docker start for them.\n{error}",
            file=sys.stderr,
            flush=True,
        )
        return
    run.stopped.difference_update(containers)


def copy_files(
    run: Run, backing: Backing, copy: Callable[..., None], containers: list[str]
) -> None:
    """
    Args:
        run: the backup run.
        backing: the volume.
        copy: copies the volume from ``source``, told whether the copy is
            authoritative.
        containers: the containers using the volume.
    """
    live = partial(copy, source=backing.source)
    if run.resolve_source is not None:
        source, reason = snapshot_source(
            run.resolve_source, backing, run.args.snapshot_subject
        )
        if source is not None:
            copy(authoritative=True, source=source)
            return
        print(
            f"WARNING: volume '{backing.name}' is not in the snapshot "
            f"({reason}); copying it live instead.",
            flush=True,
        )
    elif requires_stop(containers, run.args.images_no_stop_required):
        copy_stopped(run, backing, live, containers)
        return
    live(authoritative=False)


def copy_volume(run: Run, volume_name: str, vol_dir: str, **how: object) -> None:
    """
    Args:
        run: the backup run.
        volume_name: the volume.
        vol_dir: its folder in the generation.
        how: see ``backup_volume``, with ``copied_since`` see ``backup_changes``.
    """
    with END_REQUEST.ending_children():
        copy = backup_changes if "copied_since" in how else backup_volume
        copy(run.versions_dir, volume_name, vol_dir, **how)


def back_up_volume(
    run: Run, volume_name: str, vol_dir: str, containers: list[str]
) -> VolumeOutcome | None:
    """
    Args:
        run: the backup run.
        volume_name: the volume.
        vol_dir: its folder in the generation, created with its first file.
        containers: the containers using the volume.

    Returns:
        What was captured, or None when nothing of the volume was written.

    Raises:
        BackupError: the dump or the copy failed.
    """
    if volume_is_fully_ignored(containers, run.args.images_no_backup_required):
        print(
            f"Skipping volume '{volume_name}' entirely (all linked containers are ignored).",
            flush=True,
        )
        return None

    outcome = VolumeOutcome(database=False, dumped=False)
    if not run.args.only_files:
        with END_REQUEST.ending_children():
            outcome = backup_dumps_for_volume(
                containers=containers,
                vol_dir=vol_dir,
                databases_df=run.databases_df,
                database_containers=run.args.database_containers,
            )
    if run.args.only_sql and outcome.database:
        if outcome.dumped:
            return outcome
        print(
            f"WARNING: only-sql requested but no DB dump was produced for DB volume '{volume_name}'. "
            "Falling back to file backup.",
            flush=True,
        )

    backing = inspect_backing(volume_name)
    if backing.detached:
        if run.stopped.intersection(containers_using_volume(volume_name, stopped=True)):
            raise BackupError(
                f"docker unmounted the store of volume '{volume_name}' when this "
                "run stopped its containers for another volume, and they do not "
                "run again; start them, then run the backup without --shutdown"
            )
        print(
            f"WARNING: volume '{volume_name}' has a store of its own and shows no "
            "file: it is empty, or no container has it mounted. Its files are not "
            "in this generation.",
            flush=True,
        )
        return outcome if outcome.dumped else None
    vol_dir = create_volume_directory(run.version_dir, volume_name)
    copy = partial(copy_volume, run, volume_name, vol_dir)
    copy_files(run, backing, copy, containers)
    return outcome


def restart_projects(
    compose_dir: str, restartable: list[str], *, stamped: bool
) -> list[str]:
    """
    Args:
        compose_dir: the directory holding one compose project dir per name.
        restartable: the projects chosen for a hard restart.
        stamped: what ``finish_generation`` returned; after False only a project
            with a container that is down is restarted, and the others are named
            on stderr.

    Returns:
        The projects whose hard restart failed or was skipped.
    """
    print("Handling Docker Compose services...", flush=True)
    skipped: list[str] = []
    spared: list[str] = []
    unmarked = name_unnamed_marks(compose_dir, restartable)
    for name in as_locks_free(compose_dir, restartable):
        if (
            not stamped
            and name not in unmarked
            and not projects_left_down(compose_dir, [name])
        ):
            spared.append(name)
            continue
        skipped += handle_docker_compose_services(compose_dir, [name])
    if spared:
        print(
            f"WARNING: no hard restart of {', '.join(spared)}, because the "
            "generation got no stamp. No container of them is down. Fix the "
            "stamp error above and run the backup again.",
            file=sys.stderr,
            flush=True,
        )
    return skipped


def bring_projects_back(
    compose_dir: str,
    restartable: list[str],
    error: type[BaseException] | None,
    *_: object,
) -> None:
    """
    Args:
        compose_dir: the directory holding one compose project dir per name.
        restartable: the projects chosen for a hard restart.
        error: the kind of error that ends the run, None without one.
    """
    if error is not None:
        restart_projects(compose_dir, restartable, stamped=False)


def report_failed_volume(volume_name: str, error: Exception) -> None:
    """
    Args:
        volume_name: the volume.
        error: why its backup failed.
    """
    print(
        f"ERROR: backup of volume '{volume_name}' failed; it is left out of this "
        "generation. Repair the cause below, then run the backup again.\n"
        f"{error}",
        file=sys.stderr,
        flush=True,
    )


def report_problems(
    version_dir: str, failed: list[str], skipped: list[str], not_started: list[str]
) -> int:
    """
    Args:
        version_dir: the generation directory.
        failed: names of the volumes whose backup failed.
        skipped: names of the projects whose hard restart failed or was skipped.
        not_started: names of the containers that did not start after a copy.

    Returns:
        The exit code of the run.
    """
    if failed:
        print(
            f"ERROR: {len(failed)} volume(s) failed and are missing from "
            f"{version_dir}: {', '.join(failed)}. Repair the cause printed "
            "with each of them above, then run the backup again.",
            file=sys.stderr,
            flush=True,
        )
    if skipped:
        print(
            f"ERROR: the hard restart of {len(skipped)} project(s) failed: "
            f"{', '.join(skipped)}. Repair the cause printed with each of them "
            "above, then run the backup again.",
            file=sys.stderr,
            flush=True,
        )
    if not_started:
        print(
            f"ERROR: not all of these containers started after their copy: "
            f"{', '.join(not_started)}. Repair the cause printed with each of "
            "them above, then run docker start for them.",
            file=sys.stderr,
            flush=True,
        )
    return 1 if failed or skipped or not_started else 0


def back_up_volumes(run: Run) -> tuple[dict[str, VolumeOutcome], list[str]]:
    """
    Args:
        run: the backup run.

    Returns:
        What was captured of each volume, and the names of the volumes that
        failed.
    """
    outcomes: dict[str, VolumeOutcome] = {}
    failed: list[str] = []
    for volume_name in docker_volume_names():
        print(f"Start backup routine for volume: {volume_name}", flush=True)

        if volume_name in run.args.volumes_no_backup_required:
            print(
                f"Skipping volume '{volume_name}' entirely (declared no-backup).",
                flush=True,
            )
            continue

        vol_dir = str(Path(run.version_dir) / volume_name)
        try:
            END_REQUEST.refuse()
            containers = containers_using_volume(volume_name)
            outcome = back_up_volume(run, volume_name, vol_dir, containers)
        except (BackupError, OSError) as error:
            discard_volume_directory(vol_dir)
            failed.append(volume_name)
            report_failed_volume(volume_name, error)
            continue
        if outcome is not None:
            outcomes[volume_name] = outcome
    return outcomes, failed


def main() -> int:
    args = parse_args()
    with lasting_output(), END_REQUEST.listening():
        try:
            code = back_up(args)
        except (BackupError, OSError, ValueError, KeyError) as error:
            if not END_REQUEST.received:
                raise
            print(f"ERROR: {error}", file=sys.stderr, flush=True)
            code = END_REQUEST.exit_code
        if END_REQUEST.received:
            print(
                f"ERROR: {END_REQUEST.reason}. If it left something out, that is "
                "named above; run the backup again for it.",
                file=sys.stderr,
                flush=True,
            )
        return END_REQUEST.exit_code or code


def back_up(args: Namespace) -> int:
    """
    Args:
        args: the command line.

    Returns:
        The exit code of the run, without regard to a signal.
    """
    machine_id = get_machine_id()
    # Local wall clock on purpose: generations sort by this name, and UTC would
    # order new ones before the existing ones wherever the offset is positive.
    backup_time = datetime.now().strftime("%Y%m%d%H%M%S")  # noqa: DTZ005

    versions_dir = str(Path(args.backups_dir) / machine_id / args.repo_name)
    version_dir = create_version_directory(versions_dir, backup_time)

    databases_df = None if args.only_files else load_databases_df(args.databases_csv)

    restartable = compose_projects_with_containers(
        args.compose_dir, args.hard_restart_projects
    )

    print("💾 Start volume backups...", flush=True)

    with ExitStack() as stack:
        stack.push(partial(bring_projects_back, args.compose_dir, restartable))
        resolve_source = None
        if args.snapshot:
            resolve_source = stack.enter_context(
                volume_snapshot(args.snapshot, args.snapshot_subject, backup_time)
            )

        run = Run(args, versions_dir, version_dir, databases_df, resolve_source)
        outcomes, failed = back_up_volumes(run)

    stamped = finish_generation(version_dir, outcomes, failed)
    print("Finished volume backups.", flush=True)

    skipped = restart_projects(args.compose_dir, restartable, stamped=stamped)
    return report_problems(version_dir, failed, skipped, run.not_started) or int(
        not stamped
    )
