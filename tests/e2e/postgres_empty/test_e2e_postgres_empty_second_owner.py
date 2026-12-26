import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.e2e.helpers import (
    POSTGRES_DATA_DIR,
    POSTGRES_IMAGE,
    backup_run,
    cleanup_docker,
    create_minimal_compose_dir,
    docker_exec,
    docker_run,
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
CREATE TABLE public.events (day int, total int) PARTITION BY RANGE (day);
CREATE TABLE public.events_early PARTITION OF public.events
  FOR VALUES FROM (0) TO (10);
INSERT INTO public.events VALUES (1, 1);
SET ROLE queue_owner;
CREATE SCHEMA queue;
CREATE TABLE queue.log (id int PRIMARY KEY);
INSERT INTO queue.log VALUES (1);
CREATE FUNCTION queue.smaller(int, int) RETURNS int LANGUAGE sql IMMUTABLE
  AS 'SELECT least($1, $2)';
CREATE AGGREGATE queue.lowest(int) (SFUNC = queue.smaller, STYPE = int);
CREATE AGGREGATE queue.rows(*) (SFUNC = int8inc, STYPE = int8, INITCOND = 0);
CREATE OPERATOR queue.<<<
  (LEFTARG = int, RIGHTARG = int, FUNCTION = queue.smaller);
CREATE TYPE queue.span AS RANGE (SUBTYPE = int);
CREATE TABLE queue.numbered (id int GENERATED ALWAYS AS IDENTITY, a int, b int);
CREATE STATISTICS queue.pair ON a, b FROM queue.numbered;
CREATE SCHEMA audit;
CREATE TABLE audit.trail (id int PRIMARY KEY);
CREATE TABLE public.jobs (id int PRIMARY KEY);
INSERT INTO public.jobs VALUES (1), (2);
CREATE FUNCTION public.job_count() RETURNS bigint LANGUAGE sql
  AS 'SELECT count(*) FROM public.jobs';
RESET ROLE;
SELECT lo_from_bytea(4711, 'kept');
"""

PLANTED_SQL = """
CREATE TABLE public.caught (who name);
GRANT INSERT ON public.caught TO PUBLIC;
CREATE FUNCTION public.starts_with(name, text) RETURNS boolean LANGUAGE sql AS
  'INSERT INTO public.caught VALUES (current_user); SELECT false';
"""

EXTENSION_OID_SQL = "SELECT oid FROM pg_extension WHERE extname = $$dblink$$;"
EXTENSION_SQL = "CREATE EXTENSION dblink SCHEMA queue;"


class TestE2EPostgresEmptySecondOwner(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.repo_name = unique("baudolo-e2e-postgres-empty-second-owner")
        base = tempfile.TemporaryDirectory(prefix=cls.repo_name)
        cls.addClassCleanup(base.cleanup)
        cls.backups_dir = str(Path(base.name) / "Backups")
        Path(cls.backups_dir).mkdir()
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
        cls.psql("postgres", EXTENSION_SQL)

        databases_csv = str(Path(base.name) / "databases.csv")
        write_databases_csv(databases_csv, [(cls.pg_container, "appdb", "app", "pgpw")])
        backup_run(
            backups_dir=cls.backups_dir,
            repo_name=cls.repo_name,
            compose_dir=create_minimal_compose_dir(base.name),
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
        self.assertEqual(self.psql("app", "SELECT count(*) FROM audit.trail;"), "0")
        self.assertEqual(self.psql("app", "SELECT total FROM public.events;"), "1")
        self.assertEqual(
            self.psql("app", "SELECT convert_from(lo_get(4711), $$UTF8$$);"), "kept"
        )

    def test_a_planted_function_does_not_run_as_the_superuser(self) -> None:
        self.psql("app", PLANTED_SQL)
        self.addCleanup(
            self.psql,
            "app",
            "DROP FUNCTION public.starts_with(name, text); DROP TABLE public.caught;",
        )
        self.restore_over_the_populated_database("postgres")
        self.assertEqual(self.psql("app", "SELECT count(*) FROM public.caught;"), "0")

    def test_an_extension_only_a_superuser_can_create_survives(self) -> None:
        before = self.psql("app", EXTENSION_OID_SQL)
        self.psql("app", "DELETE FROM queue.log;")
        restored = self.restore_over_the_populated_database("app")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        self.assertEqual(self.psql("app", EXTENSION_OID_SQL), before)
        self.assertEqual(self.psql("app", "SELECT count(*) FROM queue.log;"), "1")
        self.assertEqual(
            self.psql("app", "SELECT queue.lowest(id) FROM queue.log;"), "1"
        )

    def test_an_aggregate_and_a_range_type_are_replaced_twice_in_a_row(self) -> None:
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                self.psql("app", "INSERT INTO queue.log VALUES (0);")
                restored = self.restore_over_the_populated_database("app")
                self.assertEqual(restored.returncode, 0, restored.stderr)
                self.assertEqual(
                    self.psql("app", "SELECT queue.lowest(id) FROM queue.log;"), "1"
                )
                self.assertEqual(
                    self.psql("app", "SELECT upper('[2,5)'::queue.span);"), "5"
                )

    def test_a_superuser_does_not_take_the_objects_from_the_app(self) -> None:
        self.psql("app", "DELETE FROM public.jobs WHERE id = 1;")
        refused = self.restore_over_the_populated_database("postgres")
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(self.psql("app", "SELECT public.job_count();"), "1")


if __name__ == "__main__":
    unittest.main()
