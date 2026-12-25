import subprocess
import unittest

from .helpers import (
    POSTGRES_DATA_DIR,
    POSTGRES_IMAGE,
    backup_run,
    cleanup_docker,
    create_minimal_compose_dir,
    docker_exec,
    docker_run,
    ensure_empty_dir,
    latest_version_dir,
    require_docker,
    run,
    unique,
    wait_for_postgres,
    write_databases_csv,
)

ROLES_SQL = """
CREATE ROLE queue_owner;
CREATE ROLE app LOGIN;
GRANT queue_owner TO app;
ALTER DATABASE appdb OWNER TO app;
GRANT CREATE ON DATABASE appdb TO queue_owner;
GRANT CREATE ON SCHEMA public TO queue_owner;
"""

MIGRATION_SQL = """
CREATE TABLE public.own (id int PRIMARY KEY);
SET ROLE queue_owner;
CREATE SCHEMA queue;
CREATE TABLE queue.log (id int PRIMARY KEY);
CREATE TABLE public.jobs (id int PRIMARY KEY);
INSERT INTO public.jobs VALUES (1), (2);
CREATE FUNCTION public.job_count() RETURNS bigint LANGUAGE sql
  AS 'SELECT count(*) FROM public.jobs';
"""


class TestE2EPostgresEmptySecondOwner(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.repo_name = unique("baudolo-e2e-postgres-empty-second-owner")
        cls.backups_dir = f"/tmp/{cls.repo_name}/Backups"
        ensure_empty_dir(cls.backups_dir)
        cls.pg_container = f"{cls.repo_name}-pg"
        cls.pg_volume = f"{cls.repo_name}-pg-vol"
        cls.addClassCleanup(
            cleanup_docker, containers=[cls.pg_container], volumes=[cls.pg_volume]
        )

        run(["docker", "volume", "create", cls.pg_volume])
        docker_run(
            [
                "--name",
                cls.pg_container,
                "-e",
                "POSTGRES_DB=appdb",
                "-v",
                f"{cls.pg_volume}:{POSTGRES_DATA_DIR}",
                POSTGRES_IMAGE,
            ],
            secrets={"POSTGRES_PASSWORD": "pgpw"},
        )
        wait_for_postgres(cls.pg_container)
        cls.psql("postgres", ROLES_SQL)
        cls.psql("app", MIGRATION_SQL)

        databases_csv = f"/tmp/{cls.repo_name}/databases.csv"
        write_databases_csv(databases_csv, [(cls.pg_container, "appdb", "app", "pgpw")])
        backup_run(
            backups_dir=cls.backups_dir,
            repo_name=cls.repo_name,
            compose_dir=create_minimal_compose_dir(f"/tmp/{cls.repo_name}"),
            databases_csv=databases_csv,
            database_containers=[cls.pg_container],
            images_no_stop_required=[POSTGRES_IMAGE],
        )

    @classmethod
    def psql(cls, user: str, sql: str) -> str:
        return docker_exec(
            cls.pg_container,
            f"psql -v ON_ERROR_STOP=1 -q -t -A -U {user} -d appdb",
            secrets={},
            check=True,
            stdin_text=sql,
        ).stdout.strip()

    def restore_over_the_populated_database(
        self, user: str
    ) -> subprocess.CompletedProcess:
        return run(
            [
                "baudolo-restore",
                "postgres",
                self.pg_volume,
                *latest_version_dir(self.backups_dir, self.repo_name),
                "--backups-dir",
                self.backups_dir,
                "--repo-name",
                self.repo_name,
                "--container",
                self.pg_container,
                "--db-name",
                "appdb",
                "--db-user",
                user,
                "--db-password-stdin",
                "--empty",
            ],
            check=False,
            stdin_text="pgpw",
        )

    def test_the_app_login_replaces_the_objects_of_its_second_role(self) -> None:
        self.psql("app", "DELETE FROM public.jobs WHERE id = 2;")
        restored = self.restore_over_the_populated_database("app")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(self.psql("app", "SELECT public.job_count();"), "2")

    def test_a_superuser_does_not_take_the_objects_from_the_app(self) -> None:
        self.psql("app", "DELETE FROM public.jobs WHERE id = 1;")
        refused = self.restore_over_the_populated_database("postgres")
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(self.psql("app", "SELECT public.job_count();"), "1")


if __name__ == "__main__":
    unittest.main()
