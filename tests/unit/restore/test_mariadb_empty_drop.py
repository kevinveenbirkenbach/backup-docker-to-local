import tempfile
import unittest
from unittest.mock import MagicMock, patch

from baudolo.databases import DatabasesCsvError
from baudolo.restore.db import mariadb as mariadb_mod


class TestMariadbEmptyDrop(unittest.TestCase):
    def test_drops_run_in_one_session_with_fk_checks_off(self) -> None:
        calls = []

        def _capture(container, argv, **kwargs):
            calls.append(argv)
            result = MagicMock()
            names = ("users", "fetches", "a b", "x`; DROP TABLE y; -- ")
            result.stdout = "\n".join(n.encode().hex() for n in names).encode()
            return result

        with tempfile.NamedTemporaryFile(suffix=".sql") as sql:
            sql.write(b"CREATE TABLE t (id int);\n")
            sql.flush()
            with (
                patch.object(mariadb_mod, "docker_exec", side_effect=_capture),
                patch.object(mariadb_mod, "docker_exec_stream"),
                patch.object(mariadb_mod, "_pick_client", return_value="mariadb"),
            ):
                mariadb_mod.restore_mariadb_sql(
                    container="db",
                    db_name="mailu",
                    user="mailu",
                    password="pw",
                    sql_path=sql.name,
                    empty=True,
                    check_version=False,
                )

        drop_calls = [argv for argv in calls if any("DROP TABLE" in a for a in argv)]
        self.assertEqual(len(drop_calls), 1, f"expected ONE drop session: {calls}")
        for argv in calls:
            self.assertIn("--default-character-set=utf8mb4", argv)
        drop_sql = drop_calls[0][-1]
        self.assertTrue(drop_sql.startswith("SET FOREIGN_KEY_CHECKS=0; "))
        self.assertIn("DROP TABLE IF EXISTS `mailu`.`users`;", drop_sql)
        self.assertIn("DROP TABLE IF EXISTS `mailu`.`fetches`;", drop_sql)
        self.assertIn("DROP TABLE IF EXISTS `mailu`.`a b`;", drop_sql)
        self.assertIn(
            "DROP TABLE IF EXISTS `mailu`.`x``; DROP TABLE y; -- `;", drop_sql
        )
        self.assertTrue(drop_sql.endswith("SET FOREIGN_KEY_CHECKS=1;"))

    def test_a_table_name_with_a_backslash_drops_nothing(self) -> None:
        listed = MagicMock()
        listed.stdout = "\n".join(
            name.encode().hex() for name in ("users", "a` \\! id #")
        ).encode()
        with (
            patch.object(mariadb_mod, "docker_exec", return_value=listed) as executed,
            self.assertRaises(ValueError),
        ):
            mariadb_mod._drop_tables("db", "mysql", "mailu", "mailu", {})
        executed.assert_called_once()

    def test_a_database_name_that_is_no_name_is_refused(self) -> None:
        with (
            patch.object(mariadb_mod, "docker_exec") as executed,
            self.assertRaises(DatabasesCsvError),
        ):
            mariadb_mod.restore_mariadb_sql(
                container="db",
                db_name="mailu`; --",
                user="mailu",
                password="pw",
                sql_path="unused.sql",
                empty=True,
            )
        executed.assert_not_called()


if __name__ == "__main__":
    unittest.main()
