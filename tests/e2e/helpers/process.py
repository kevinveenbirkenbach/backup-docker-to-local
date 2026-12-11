"""Process, docker and readiness helpers for the e2e suite."""

from __future__ import annotations

import os
import subprocess
import time
import uuid
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping


def run(
    cmd: list[str],
    *,
    capture: bool = True,
    check: bool = True,
    stdin_text: str | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """
    Args:
        cmd: argv, the program first.
        capture: keep stdout and stderr on the result.
        check: raise on a non-zero exit.
        stdin_text: text fed to the command's stdin, e.g. a password for
            ``--db-password-stdin``.
        env: variables added to the child's environment, for a password that
            ``docker run/exec -e NAME`` forwards without it entering the argv.
    """
    try:
        return subprocess.run(
            cmd,
            check=check,
            text=True,
            capture_output=capture,
            input=stdin_text,
            env=None if env is None else {**os.environ, **env},
        )
    except subprocess.CalledProcessError as e:
        # Print captured output so failing E2E tests are "live" / debuggable in CI logs
        print(">>> command failed:", " ".join(cmd))
        print(">>> exit code:", e.returncode)
        if e.stdout:
            print(">>> STDOUT:\n" + e.stdout)
        if e.stderr:
            print(">>> STDERR:\n" + e.stderr)
        raise


def sh(
    cmd: str, *, capture: bool = True, check: bool = True
) -> subprocess.CompletedProcess:
    return run(["sh", "-lc", cmd], capture=capture, check=check)


def _forward(secrets: Mapping[str, str]) -> list[str]:
    return [arg for name in secrets for arg in ("-e", name)]


def docker_run(
    args: list[str], *, secrets: Mapping[str, str]
) -> subprocess.CompletedProcess:
    """
    Args:
        args: the ``docker run -d`` arguments, the image among them.
        secrets: variables the container gets by name, their values only in
            the docker CLI's environment, never in its argv.
    """
    return run(["docker", "run", "-d", *_forward(secrets), *args], env=secrets)


def docker_exec(
    container: str,
    script: str,
    *,
    secrets: Mapping[str, str],
    check: bool,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess:
    """
    Args:
        container: the container to run *script* in.
        script: the ``sh -lc`` command line, free of any password.
        secrets: variables the command gets by name, e.g. ``MYSQL_PWD``.
        check: raise on a non-zero exit.
        stdin_text: text fed to the command's stdin; keeps stdin open.
    """
    interactive = [] if stdin_text is None else ["-i"]
    return run(
        [
            "docker",
            "exec",
            *interactive,
            *_forward(secrets),
            container,
            "sh",
            "-lc",
            script,
        ],
        check=check,
        stdin_text=stdin_text,
        env=secrets,
    )


def unique(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def require_docker() -> None:
    run(["docker", "version"], capture=True, check=True)


def machine_hash() -> str:
    out = sh("sha256sum /etc/machine-id | awk '{print $1}'").stdout.strip()
    if len(out) < 16:
        raise RuntimeError("Could not determine machine hash from /etc/machine-id")
    return out


def wait_for_log(container: str, pattern: str, timeout_s: int = 60) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        p = run(["docker", "logs", container], capture=True, check=False)
        if pattern in (p.stdout or ""):
            return
        time.sleep(1)
    raise TimeoutError(f"Timed out waiting for log pattern '{pattern}' in {container}")


def wait_for_postgres(
    container: str, *, user: str = "postgres", timeout_s: int = 90
) -> None:
    """
    Docker-outside-of-Docker friendly readiness: check from inside the DB container.
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        p = run(
            [
                "docker",
                "exec",
                container,
                "sh",
                "-lc",
                f"pg_isready -U {user} -h localhost",
            ],
            capture=True,
            check=False,
        )
        if p.returncode == 0:
            return
        time.sleep(1)
    raise TimeoutError(
        f"Timed out waiting for Postgres readiness in container {container}"
    )


def wait_for_mariadb(
    container: str, *, root_password: str, timeout_s: int = 90
) -> None:
    """
    Readiness probe for MariaDB, as root over the socket.

    The entrypoint drops root@127.0.0.1, so root is socket-only, and it
    installs root@localhost without unix_socket auth: a probe without the
    password only passes in the init window before the password is set.
    `@@skip_networking` must be 0 so the entrypoint's temporary server,
    which shuts down right after init, does not count as ready.
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        p = docker_exec(
            container,
            'mariadb -uroot --protocol=socket -N -e "SELECT @@skip_networking;"',
            secrets={"MYSQL_PWD": root_password},
            check=False,
        )
        if p.returncode == 0 and p.stdout.strip() == "0":
            return
        time.sleep(1)
    raise TimeoutError(
        f"Timed out waiting for MariaDB readiness in container {container}"
    )


def wait_for_mariadb_sql(
    container: str, *, user: str, password: str, timeout_s: int = 90
) -> None:
    """
    SQL login readiness for the *dedicated test user* over TCP.

    This is separate from wait_for_mariadb(root) because root may be socket-only,
    while the tests use a normal user that should work via TCP.
    """
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        p = docker_exec(
            container,
            f'mariadb -h 127.0.0.1 -u{user} -e "SELECT 1;"',
            secrets={"MYSQL_PWD": password},
            check=False,
        )
        if p.returncode == 0:
            return
        time.sleep(1)
    raise TimeoutError(
        f"Timed out waiting for MariaDB SQL login readiness in container {container}"
    )
