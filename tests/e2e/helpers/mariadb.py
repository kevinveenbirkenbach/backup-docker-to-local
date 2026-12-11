from __future__ import annotations

from .process import docker_exec, run


def drop_and_restore_mariadb(case: type) -> None:
    """
    Args:
        case: the test class after its backup ran; reads db_container,
            db_volume, db_name, db_user, db_password, hash, version,
            backups_dir and repo_name. Drops table t over TCP, then restores
            the dump with --empty, the password over stdin.
    """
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
