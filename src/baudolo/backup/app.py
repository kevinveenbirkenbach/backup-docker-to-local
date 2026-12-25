"""Back up every Docker volume of a host into a timestamped generation."""

from __future__ import annotations

import sys
from contextlib import ExitStack
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from .cli import parse_args
from .compose import compose_projects_with_containers, handle_docker_compose_services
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
from .volume import backup_volume, inspect_backing

if TYPE_CHECKING:
    from collections.abc import Callable


def finish_generation(
    version_dir: str, outcomes: dict[str, VolumeOutcome], failed: list[str]
) -> None:
    """
    Args:
        version_dir: the generation directory.
        outcomes: per volume name, what the run captured of it.
        failed: names of the volumes whose backup failed.
    """
    write_manifest(version_dir, outcomes)
    if outcomes and not failed:
        stamp_directory(version_dir)
        return

    reason = "a volume failed" if failed else "no volume was backed up"
    print(
        f"WARNING: {version_dir} gets no stamp, because {reason}.",
        file=sys.stderr,
        flush=True,
    )


def copy_stopped(
    volume_name: str,
    copy: Callable[..., None],
    containers: list[str],
    *,
    keep_stopped: bool,
) -> None:
    """
    Args:
        volume_name: the volume, for the warning.
        copy: copies the volume, told whether the copy is authoritative.
        containers: the containers using the volume.
        keep_stopped: leave the containers stopped after the copy.
    """
    try:
        copy(authoritative=False)
    except BackupError as error:
        print(
            f"WARNING: live pre-copy of volume '{volume_name}' failed; "
            f"the copy with its containers stopped replaces it.\n{error}",
            flush=True,
        )
    stoppable = filter_stoppable(containers)
    try:
        change_containers_status(stoppable, "stop")
        copy(authoritative=True)
    finally:
        if not keep_stopped:
            change_containers_status(stoppable, "start")


def report_problems(version_dir: str, failed: list[str], skipped: list[str]) -> int:
    """
    Args:
        version_dir: the generation directory.
        failed: names of the volumes whose backup failed.
        skipped: names of the projects that were not hard-restarted.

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
            f"ERROR: {len(skipped)} project(s) could not be locked and were not "
            f"hard-restarted: {', '.join(skipped)}. Repair the cause "
            "printed with each of them above, then run the backup again.",
            file=sys.stderr,
            flush=True,
        )
    return 1 if failed or skipped else 0


def main() -> int:
    args = parse_args()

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

    outcomes: dict[str, VolumeOutcome] = {}
    failed: list[str] = []

    with ExitStack() as stack:
        resolve_source = None
        if args.snapshot:
            resolve_source = stack.enter_context(
                volume_snapshot(args.snapshot, args.snapshot_subject, backup_time)
            )

        for volume_name in docker_volume_names():
            print(f"Start backup routine for volume: {volume_name}", flush=True)

            if volume_name in args.volumes_no_backup_required:
                print(
                    f"Skipping volume '{volume_name}' entirely (declared no-backup).",
                    flush=True,
                )
                continue

            containers = containers_using_volume(volume_name)

            if volume_is_fully_ignored(containers, args.images_no_backup_required):
                print(
                    f"Skipping volume '{volume_name}' entirely (all linked containers are ignored).",
                    flush=True,
                )
                continue

            vol_dir = create_volume_directory(version_dir, volume_name)

            outcome = VolumeOutcome(database=False, dumped=False)
            if not args.only_files:
                try:
                    outcome = backup_dumps_for_volume(
                        containers=containers,
                        vol_dir=vol_dir,
                        databases_df=databases_df,
                        database_containers=args.database_containers,
                    )
                except BackupError as error:
                    discard_volume_directory(vol_dir)
                    failed.append(volume_name)
                    print(
                        f"ERROR: backup of volume '{volume_name}' failed; it is "
                        f"left out of this generation.\n{error}",
                        file=sys.stderr,
                        flush=True,
                    )
                    continue
            outcomes[volume_name] = outcome

            if args.only_sql and outcome.database:
                if not outcome.dumped:
                    print(
                        f"WARNING: only-sql requested but no DB dump was produced for DB volume '{volume_name}'. "
                        "Falling back to file backup.",
                        flush=True,
                    )
                else:
                    continue

            backing = inspect_backing(volume_name)
            live_source = backing.source

            def copy(
                *,
                authoritative: bool,
                source: str = live_source,
                volume: str = volume_name,
                target: str = vol_dir,
            ) -> None:
                backup_volume(
                    versions_dir,
                    volume,
                    target,
                    authoritative=authoritative,
                    source=source,
                )

            if resolve_source is not None:
                source, reason = snapshot_source(
                    resolve_source, backing, args.snapshot_subject
                )
                if source is not None:
                    copy(authoritative=True, source=source)
                else:
                    print(
                        f"WARNING: volume '{volume_name}' is not in the snapshot "
                        f"({reason}); copying it live instead.",
                        flush=True,
                    )
                    copy(authoritative=False)
                continue

            if not requires_stop(containers, args.images_no_stop_required):
                copy(authoritative=False)
                continue

            copy_stopped(volume_name, copy, containers, keep_stopped=args.shutdown)

    finish_generation(version_dir, outcomes, failed)
    print("Finished volume backups.", flush=True)

    print("Handling Docker Compose services...", flush=True)
    skipped = handle_docker_compose_services(args.compose_dir, restartable)
    return report_problems(version_dir, failed, skipped)
