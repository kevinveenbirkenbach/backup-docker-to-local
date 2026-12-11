from __future__ import annotations

from .fixtures import latest_version_dir
from .process import docker_exec, run


def restore_latest_mariadb(case: type) -> None:
    """
    Args:
        case: the test class after its backup ran; reads db_container,
            db_volume, db_name, db_user, db_password, backups_dir and
            repo_name, sets hash and version to the latest backup, drops
            table t over TCP, then restores the dump with --empty, the
            password over stdin.
    """
    case.hash, case.version = latest_version_dir(case.backups_dir, case.repo_name)
    docker_exec(
        case.db_container,
        f'mariadb -h 127.0.0.1 -u{case.db_user} -e "DROP TABLE {case.db_name}.t;"',
        secrets={"MYSQL_PWD": case.db_password},
        check=True,
    )
    run(
        [
            "baudolo-restore",
            "mariadb",
            case.db_volume,
            case.hash,
            case.version,
            "--backups-dir",
            case.backups_dir,
            "--repo-name",
            case.repo_name,
            "--container",
            case.db_container,
            "--db-name",
            case.db_name,
            "--db-user",
            case.db_user,
            "--db-password-stdin",
            "--empty",
        ],
        stdin_text=case.db_password,
    )


def restored_mariadb_value(case: object) -> str:
    """
    Args:
        case: the test case; reads db_container, db_name, db_user and
            db_password.

    Returns:
        Column v of row id=1 in table t, read over TCP.
    """
    done = docker_exec(
        case.db_container,
        (
            f"mariadb -h 127.0.0.1 -u{case.db_user} "
            f'-N -e "SELECT v FROM {case.db_name}.t WHERE id=1;"'
        ),
        secrets={"MYSQL_PWD": case.db_password},
        check=True,
    )
    return (done.stdout or "").strip()
