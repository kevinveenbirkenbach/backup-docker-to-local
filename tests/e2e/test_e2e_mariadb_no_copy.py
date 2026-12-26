import unittest

from .helpers import (
    MARIADB_DATA_DIR,
    MARIADB_IMAGE,
    backup_path,
    backup_run,
    cleanup_docker,
    create_minimal_compose_dir,
    docker_exec,
    docker_run,
    ensure_empty_dir,
    require_docker,
    restore_latest_mariadb,
    restored_mariadb_value,
    run,
    unique,
    wait_for_mariadb,
    wait_for_mariadb_sql,
    write_databases_csv,
)


class TestE2EMariaDBNoCopy(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.prefix = unique("baudolo-e2e-mariadb-nocopy")
        cls.backups_dir = f"/tmp/{cls.prefix}/Backups"
        ensure_empty_dir(cls.backups_dir)
        cls.compose_dir = create_minimal_compose_dir(f"/tmp/{cls.prefix}")
        cls.repo_name = cls.prefix

        cls.db_container = f"{cls.prefix}-mariadb"
        cls.db_volume = f"{cls.prefix}-mariadb-vol"
        cls.containers = [cls.db_container]
        cls.volumes = [cls.db_volume]

        cls.db_name = "appdb"
        cls.db_user = "test"
        cls.db_password = "testpw"
        cls.root_password = "rootpw"

        run(["docker", "volume", "create", cls.db_volume])

        docker_run(
            [
                "--name",
                cls.db_container,
                "-e",
                f"MARIADB_DATABASE={cls.db_name}",
                "-e",
                f"MARIADB_USER={cls.db_user}",
                "-v",
                f"{cls.db_volume}:{MARIADB_DATA_DIR}",
                MARIADB_IMAGE,
            ],
            secrets={
                "MARIADB_ROOT_PASSWORD": cls.root_password,
                "MARIADB_PASSWORD": cls.db_password,
            },
        )

        wait_for_mariadb(
            cls.db_container, root_password=cls.root_password, timeout_s=90
        )
        wait_for_mariadb_sql(
            cls.db_container, user=cls.db_user, password=cls.db_password, timeout_s=90
        )

        cls.sql(
            "CREATE TABLE t (id INT PRIMARY KEY, v VARCHAR(50));"
            "INSERT INTO t VALUES (1,'ok');"
        )

        cls.databases_csv = f"/tmp/{cls.prefix}/databases.csv"
        write_databases_csv(
            cls.databases_csv,
            [(cls.db_container, cls.db_name, cls.db_user, cls.db_password)],
        )

        # only-sql => no files
        backup_run(
            backups_dir=cls.backups_dir,
            repo_name=cls.repo_name,
            compose_dir=cls.compose_dir,
            databases_csv=cls.databases_csv,
            database_containers=[cls.db_container],
            images_no_stop_required=[MARIADB_IMAGE],
            only_sql=True,
        )

        cls.sql("CREATE TABLE `late ``table` (id INT PRIMARY KEY);")
        restore_latest_mariadb(cls)

    @classmethod
    def sql(cls, statement: str) -> str:
        return docker_exec(
            cls.db_container,
            f"mariadb -h 127.0.0.1 -u{cls.db_user} -N {cls.db_name}",
            secrets={"MYSQL_PWD": cls.db_password},
            check=True,
            stdin_text=statement,
        ).stdout.strip()

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_docker(containers=cls.containers, volumes=cls.volumes)

    def test_files_backup_not_present(self) -> None:
        p = (
            backup_path(self.backups_dir, self.repo_name, self.version, self.db_volume)
            / "files"
        )
        self.assertFalse(p.exists(), f"Did not expect files backup dir at: {p}")

    def test_a_table_made_after_the_backup_is_gone(self) -> None:
        self.assertEqual(self.sql("SHOW TABLES;"), "t")

    def test_data_restored(self) -> None:
        self.assertEqual(restored_mariadb_value(self), "ok")
