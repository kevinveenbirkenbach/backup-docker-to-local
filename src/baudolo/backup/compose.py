from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import time
from contextlib import ExitStack, contextmanager
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from baudolo.output import drop_unread_output
from baudolo.signals import END_REQUEST

from .docker import down_container_ids, starting_containers
from .shell import BackupError, outlast_signals

if TYPE_CHECKING:
    from collections.abc import Iterator

RESTART_PENDING = ".baudolo-hard-restart-pending"
RESTART_LOCK = ".baudolo-hard-restart.lock"
STARTUP_LIMIT_SECONDS = 300
STARTUP_POLL_SECONDS = 5
LOCK_POLL_SECONDS = 0.2


def _build_compose_cmd(project_dir: str, passthrough: list[str]) -> list[str]:
    """
    Build the compose command for this project directory.

    Policy:
    - If `compose` wrapper exists (Infinito.Nexus): use it and delegate ALL logic to it.
    - Else: use plain `docker compose` with --project-directory.
    - NO custom compose file/env detection in this project.
    - Plain `docker compose` names a project after its folder, so it gets the
      path as it is given and a symlink keeps its own name.
    """
    wrapper = shutil.which("compose")
    if wrapper:
        # "--" ensures wrapper stops parsing its own args.
        return [
            wrapper,
            "--chdir",
            str(Path(project_dir).resolve()),
            "--",
            *passthrough,
        ]

    docker = shutil.which("docker")
    if docker:
        return [
            docker,
            "compose",
            "--project-directory",
            str(Path(project_dir).absolute()),
            *passthrough,
        ]

    raise RuntimeError("Neither 'compose' nor 'docker' found in PATH")


def _find_compose_file(project_dir: str) -> Path | None:
    """
    Detect a compose file in `project_dir` (case-insensitive).

    Supported names:
    - compose.yml / compose.yaml
    - docker-compose.yml / docker-compose.yaml

    Raises:
        OSError: the directory or its parent cannot be read.
    """
    # Map lowercase filename -> actual Path (preserves original casing)
    try:
        by_lower = {
            p.name.lower(): p for p in Path(project_dir).iterdir() if p.is_file()
        }
    except (FileNotFoundError, NotADirectoryError):
        if not Path(project_dir).parent.is_dir():
            raise
        return None

    # Preferred order (policy decision)
    candidates = [
        "docker-compose.yml",
        "docker-compose.yaml",
        "compose.yml",
        "compose.yaml",
    ]

    for name in candidates:
        found = by_lower.get(name)
        if found is not None:
            return found

    return None


def _compose_container_ids(dir_path: str) -> str | None:
    """Ask compose for every container of a project, running or stopped.

    Args:
        dir_path: the compose project directory.

    Returns:
        The container IDs compose printed, or None when compose did not answer.
    """
    try:
        result = subprocess.run(
            _build_compose_cmd(dir_path, ["ps", "--all", "--quiet"]),
            check=False,
            capture_output=True,
            text=True,
            errors="backslashreplace",
        )
    except (OSError, RuntimeError) as error:
        print(f"compose ps did not start in {dir_path}: {error}", flush=True)
        return None
    if result.returncode != 0:
        print(
            f"compose ps exited {result.returncode} in {dir_path}:\n{result.stderr}",
            flush=True,
        )
        return None
    return result.stdout


def _project_state(dir_path: str, *, gives_up: bool) -> tuple[bool, str | None]:
    """
    Args:
        dir_path: the compose project directory.
        gives_up: see ``_project_lock``.

    Returns:
        Whether a hard restart of an earlier run did not finish, and the
        container IDs compose printed; None when it did not answer or a hard
        restart is pending.

    Raises:
        OSError: the project cannot be read or locked.
    """
    with _project_lock(dir_path, gives_up=gives_up):
        pending = (Path(dir_path) / RESTART_PENDING).exists()
        return pending, None if pending else _compose_container_ids(dir_path)


def compose_projects_with_containers(
    parent_directory: str, names: list[str]
) -> list[str]:
    """Pick the compose projects that still hold a container.

    Args:
        parent_directory: the directory holding one compose project dir per name.
        names: the project dir names to check.

    Returns:
        The names, in their given order, whose project dir holds a compose file
        and a container in any state, a hard restart of an earlier run that did
        not finish, or a state compose cannot tell; a hard restart brings
        exactly these back. A project torn down with `compose down` is left
        out.

    Raises:
        InterruptedError: a signal told the run to end during the wait for a
            hard restart by another run.
    """
    kept = []
    for name in names:
        dir_path = str(Path(parent_directory) / name)
        try:
            if _find_compose_file(dir_path) is None:
                continue
            pending, ids = _project_state(dir_path, gives_up=True)
        except InterruptedError:
            raise
        except OSError as error:
            print(f"cannot read or lock {dir_path}: {error}", flush=True)
            pending = False
            ids = None
        if pending:
            print(
                f"{name}: an earlier hard restart did not finish, so the backup "
                f"restarts it again. Delete {Path(dir_path) / RESTART_PENDING} "
                "to keep it down.",
                flush=True,
            )
            kept.append(name)
        elif ids is None:
            print(
                f"{name}: compose cannot tell its state, so the backup restarts it "
                "as before.",
                flush=True,
            )
            kept.append(name)
        elif ids.strip():
            kept.append(name)
        else:
            print(
                f"{name}: compose holds no container of it, so the backup leaves it "
                "down instead of restarting it.",
                flush=True,
            )
    return kept


def projects_left_down(parent_directory: str, names: list[str]) -> list[str]:
    """
    Args:
        parent_directory: the directory holding one compose project dir per name.
        names: the project dir names chosen for a hard restart.

    Returns:
        The names, in their given order, that hold a container which does not
        run now, or whose hard restart of an earlier run did not finish. When
        docker or compose cannot tell, a name is kept. A project torn down with
        ``compose down`` holds no container and is left out.
    """
    try:
        down = down_container_ids()
    except (BackupError, OSError) as error:
        print(f"docker cannot tell which containers are down: {error}", flush=True)
        return names
    left = []
    for name in names:
        dir_path = str(Path(parent_directory) / name)
        try:
            _, held = _project_state(dir_path, gives_up=False)
        except OSError as error:
            print(f"cannot read or lock {dir_path}: {error}", flush=True)
            held = None
        if held is None or not down.isdisjoint(held.split()):
            left.append(name)
    return left


def _lock_now(fd: int) -> bool:
    """
    Args:
        fd: the open lock file.

    Returns:
        False when another run holds the lock.
    """
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def _project_lock(dir_path: str, *, gives_up: bool) -> Iterator[None]:
    """Hold an exclusive lock on the project's lock file until the block ends.

    The lock file is created readable by the backup's user only.

    Args:
        dir_path: the compose project directory.
        gives_up: whether a signal ends the wait for a run that holds the lock.

    Raises:
        OSError: the lock file cannot be opened or locked.
        InterruptedError: the wait was given up.
    """
    fd = os.open(
        Path(dir_path) / RESTART_LOCK,
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        while not _lock_now(fd):
            if gives_up:
                END_REQUEST.refuse()
            time.sleep(LOCK_POLL_SECONDS)
        yield
    finally:
        os.close(fd)


def _mark_pending(pending: Path) -> None:
    """Create the pending mark.

    Args:
        pending: the mark in the project dir.
    """
    try:
        pending.touch()
    except OSError as error:
        print(
            f"cannot mark the hard restart of {pending.parent} as pending: "
            f"{error}. If it does not finish, the next backup may take the "
            "project for torn down and leave it down.",
            flush=True,
        )


def _clear_pending(pending: Path) -> None:
    """Remove the pending mark.

    Args:
        pending: the mark in the project dir.
    """
    try:
        pending.unlink(missing_ok=True)
    except OSError as error:
        print(f"cannot remove the pending mark {pending}: {error}", flush=True)


def _starting(dir_path: str) -> list[str]:
    """
    Args:
        dir_path: the compose project directory. The wrapper runs compose in its
            resolved path, plain compose in the path as it is given.

    Returns:
        The names of its containers whose health check has not passed yet.
    """
    path = Path(dir_path)
    return [
        name
        for place in sorted({str(path.absolute()), str(path.resolve())})
        for name in starting_containers(place)
    ]


def wait_for_startup(dir_path: str) -> None:
    """
    Args:
        dir_path: the compose project directory. Its containers get up to
            STARTUP_LIMIT_SECONDS to finish starting, because `compose down`
            in the middle of it can leave their data half-written. After a
            signal no `compose down` follows, so the wait ends.
    """
    deadline = time.monotonic() + STARTUP_LIMIT_SECONDS
    while not END_REQUEST.received and (starting := _starting(dir_path)):
        if time.monotonic() >= deadline:
            print(
                f"WARNING: still starting after {STARTUP_LIMIT_SECONDS} s: "
                f"{' '.join(starting)}. The hard restart goes on.",
                flush=True,
            )
            return
        time.sleep(STARTUP_POLL_SECONDS)


def _wait_until_it_may_go_down(parent_directory: str, name: str) -> None:
    """
    Args:
        parent_directory: the directory holding one compose project dir per name.
        name: the project dir name.

    Raises:
        BackupError: docker cannot tell whether the project is still starting,
            and none of its containers is down.
        OSError: likewise, or a signal told the run to end.
    """
    try:
        wait_for_startup(str(Path(parent_directory) / name))
        END_REQUEST.refuse()
    except (BackupError, OSError) as error:
        if not projects_left_down(parent_directory, [name]):
            raise
        print(
            f"WARNING: {name} is brought back, because a container of it is down, "
            f"although: {error}",
            flush=True,
        )


def _change_project(command: list[str]) -> None:
    """
    Args:
        command: a compose call. It writes to the output of the backup itself.

    Raises:
        CalledProcessError: compose failed.
    """
    print(">>> " + " ".join(command), flush=True)
    drop_unread_output()
    subprocess.run(command, check=True)


def hard_restart_docker_services(dir_path: str) -> bool:
    """Run `down` and `up -d` for a project under its lock and pending mark.

    Args:
        dir_path: the compose project directory. After a signal it is only
            brought up.

    Returns:
        False when the project cannot be locked; it is then neither torn down
        nor brought up.

    Raises:
        CalledProcessError: `down` or `up` failed; `up` runs in both cases.
    """
    print(f"Hard restart compose services in: {dir_path}", flush=True)

    down_cmd = _build_compose_cmd(dir_path, ["down"])
    up_cmd = _build_compose_cmd(dir_path, ["up", "-d"])
    pending = Path(dir_path) / RESTART_PENDING

    with ExitStack() as stack:
        try:
            stack.enter_context(_project_lock(dir_path, gives_up=False))
        except OSError as error:
            print(
                f"ERROR: cannot lock {dir_path}: {error}. Its hard restart is skipped.",
                file=sys.stderr,
                flush=True,
            )
            return False
        _mark_pending(pending)

        try:
            if not END_REQUEST.received:
                outlast_signals(partial(_change_project, down_cmd), any_failure=False)
        finally:
            outlast_signals(partial(_change_project, up_cmd), any_failure=False)
        _clear_pending(pending)
    return True


def handle_docker_compose_services(
    parent_directory: str,
    hard_restart_required: list[str],
) -> list[str]:
    """Hard-restart the named projects that hold a compose file.

    Args:
        parent_directory: the directory holding one compose project dir per name.
        hard_restart_required: the project dir names to hard-restart.

    Returns:
        The names whose hard restart failed, or was skipped because they cannot
        be locked, or because a signal told the run to end and none of their
        containers is down.
    """
    skipped = []
    named = {str(Path(parent_directory) / name): name for name in hard_restart_required}
    for dir_path, name in named.items():
        print(f"Checking directory: {dir_path}", flush=True)
        try:
            if _find_compose_file(dir_path) is None:
                print("No supported compose file found. Skipping.", flush=True)
                continue
            print(f"{name}: hard restart required.", flush=True)
            _wait_until_it_may_go_down(parent_directory, name)
            done = hard_restart_docker_services(dir_path)
        except (
            BackupError,
            OSError,
            RuntimeError,
            subprocess.CalledProcessError,
        ) as error:
            print(
                f"ERROR: the hard restart of {dir_path} failed: {error}",
                file=sys.stderr,
                flush=True,
            )
            done = False
        if not done:
            skipped.append(name)
    return skipped
