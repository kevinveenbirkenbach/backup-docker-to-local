from __future__ import annotations

import re
from functools import partial
from typing import TYPE_CHECKING

from .shell import (
    BackupError,
    execute_probe,
    execute_shell_command,
    outlast_signals,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

EXEC_NOT_FOUND = 127
EXEC_START_FAILED = 126
DOWN_STATES = ("created", "exited", "dead", "restarting")
MISSING_EXECUTABLE = re.compile(rb"executable file\b.*\bnot found")


def docker_exec_argv(
    container: str,
    argv: Sequence[str],
    *,
    interactive: bool = False,
    forward_env: Sequence[str] = (),
) -> list[str]:
    """The argv that runs *argv* inside *container*.

    Args:
        container: the container to run in.
        argv: the command, already split.
        interactive: keep stdin open, for a command that is fed a dump.
        forward_env: names of environment variables to hand to the container.
            Passed as bare ``-e NAME``, so docker copies the value out of this
            process's own environment; spelling ``-e NAME=value`` instead would
            publish a secret in the host's process list.

    Returns:
        The argv list.
    """
    forwarded = [arg for name in forward_env for arg in ("-e", name)]
    return [
        "docker",
        "exec",
        *(["-i"] if interactive else []),
        *forwarded,
        container,
        *argv,
    ]


def get_image_info(container: str) -> str:
    return execute_shell_command(
        ["docker", "inspect", "--format", "{{.Config.Image}}", container]
    )[0]


def image_id(container: str) -> str:
    """The container's image ID, identical for every replica of one image."""
    return execute_shell_command(
        ["docker", "inspect", "--format", "{{.Image}}", container]
    )[0].strip()


def has_tool(container: str, tool: str) -> bool:
    """Whether *tool* runs inside the container.

    Executes the binary rather than asking a shell for it: a distroless image
    has no shell, and `sh -c 'command -v'` would answer "absent" for every
    tool it ships.

    Returns:
        False only when the executable is missing from the image: exit code
        127, or 126 with the runtime's "executable file ... not found" on
        stderr. dockerd overwrites every failed exec start with 126
        (moby/moby#45795), so on daemons whose CLI does not map the missing
        executable to 127 the exit code alone cannot tell it from a
        transient failure.

    Raises:
        BackupError: the probe failed for any reason but a missing executable,
            e.g. a containerd io-pipe timeout. Reading that as "absent" would
            cache the image as no database and copy its files live instead of
            dumping them.
    """
    try:
        execute_probe(docker_exec_argv(container, [tool, "--version"]))
    except BackupError as error:
        if error.returncode == EXEC_NOT_FOUND:
            return False
        if error.returncode == EXEC_START_FAILED and MISSING_EXECUTABLE.search(
            error.stderr
        ):
            return False
        raise
    return True


def docker_volume_names() -> list[str]:
    return execute_shell_command(["docker", "volume", "ls", "--format", "{{.Name}}"])


def containers_using_volume(volume_name: str, *, stopped: bool = False) -> list[str]:
    """
    Args:
        volume_name: the volume.
        stopped: list its stopped containers as well.

    Returns:
        The names of the containers.
    """
    return execute_shell_command(
        [
            "docker",
            "ps",
            *(["--all"] if stopped else []),
            "--filter",
            f"volume={volume_name}",
            "--format",
            "{{.Names}}",
        ]
    )


def starting_containers(project_dir: str) -> list[str]:
    """
    Args:
        project_dir: the absolute directory compose runs the project in.

    Returns:
        The names of its containers whose health check has not passed yet.
    """
    return execute_shell_command(
        [
            "docker",
            "ps",
            "--filter",
            f"label=com.docker.compose.project.working_dir={project_dir}",
            "--filter",
            "health=starting",
            "--format",
            "{{.Names}}",
        ]
    )


def is_listed(container: str) -> bool:
    return container in execute_shell_command(
        ["docker", "ps", "--all", "--format", "{{.Names}}"]
    )


def down_container_ids() -> set[str]:
    """
    Returns:
        The full IDs of the containers that do not run now, also of those that
        docker starts again and again.
    """
    down = [f"status={state}" for state in DOWN_STATES]
    return set(
        execute_shell_command(
            [
                "docker",
                "ps",
                "--no-trunc",
                *(arg for state in down for arg in ("--filter", state)),
                "--format",
                "{{.ID}}",
            ]
        )
    )


def is_swarm_task(container: str) -> bool:
    """Swarm-managed task containers must never be stopped or started
    manually: the orchestrator replaces the stopped task and a later
    `docker start` fails on the detached overlay network. A container that
    vanished between listing and inspect (--rm one-shots, task-history GC)
    counts as not stoppable instead of aborting the whole backup run; if the
    container still exists the inspect failure re-raises, so a broken daemon
    keeps failing the run loudly instead of silently skipping the stop."""
    try:
        out = execute_shell_command(
            [
                "docker",
                "inspect",
                "--format",
                '{{index .Config.Labels "com.docker.swarm.task.id"}}',
                container,
            ]
        )
    except BackupError:
        if is_listed(container):
            raise
        return True
    return bool(out and out[0].strip())


def filter_stoppable(containers: list[str]) -> list[str]:
    """Containers baudolo may stop/start itself (everything but swarm tasks)."""
    stoppable = []
    for container in containers:
        if is_swarm_task(container):
            print(
                f"Skipping stop/start for swarm task container '{container}'.",
                flush=True,
            )
            continue
        stoppable.append(container)
    return stoppable


def change_containers_status(containers: list[str], status: str) -> None:
    """Stop or start a list of containers."""
    if not containers:
        print(f"No containers to {status}.", flush=True)
        return
    print(f"{status.capitalize()} containers: {' '.join(containers)}...", flush=True)
    outlast_signals(
        partial(execute_shell_command, ["docker", status, *containers]),
        any_failure=status == "start",
    )
