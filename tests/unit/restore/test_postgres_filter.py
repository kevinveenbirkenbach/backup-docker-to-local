import unittest.mock
from types import SimpleNamespace

from baudolo.restore.db import postgres as mod


def _filter(raw: bytes, *owned: bytes) -> bytes:
    lines = raw.splitlines(keepends=True)
    return b"".join(mod.filter_superuser_only_lines(lines, frozenset(owned)))


class TestFilterSuperuserOnlyLines(unittest.TestCase):
    def test_drops_superuser_only_statements(self) -> None:
        raw = (
            b"CREATE TABLE t (id int);\n"
            b"COMMENT ON EXTENSION pg_trgm IS 'trigram';\n"
            b"ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO x;\n"
            b"INSERT INTO t VALUES (1);\n"
        )
        self.assertEqual(
            _filter(raw),
            b"CREATE TABLE t (id int);\nINSERT INTO t VALUES (1);\n",
        )

    def test_copy_data_rows_are_never_filtered(self) -> None:
        raw = (
            b"COPY public.snippets (body) FROM stdin;\n"
            b"COMMENT ON EXTENSION looks like sql but is data\n"
            b"ALTER DEFAULT PRIVILEGES stored as text\n"
            b"\\.\n"
            b"ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM y;\n"
        )
        self.assertEqual(
            _filter(raw),
            b"COPY public.snippets (body) FROM stdin;\n"
            b"COMMENT ON EXTENSION looks like sql but is data\n"
            b"ALTER DEFAULT PRIVILEGES stored as text\n"
            b"\\.\n",
        )

    def test_consecutive_copy_blocks_keep_state(self) -> None:
        raw = (
            b"COPY public.a (v) FROM stdin;\n"
            b"row-a\n"
            b"\\.\n"
            b"COMMENT ON EXTENSION dropme IS 'x';\n"
            b"COPY public.b (v) FROM stdin;\n"
            b"COMMENT ON EXTENSION kept-as-data\n"
            b"\\.\n"
        )
        out = _filter(raw)
        self.assertNotIn(b"dropme", out)
        self.assertIn(b"COMMENT ON EXTENSION kept-as-data\n", out)

    def test_a_schema_that_survived_the_preclean_is_no_error(self) -> None:
        body = (
            b"CREATE FUNCTION public.f() RETURNS void LANGUAGE sql AS $$\n"
            b"-- Name: ext; Type: SCHEMA; Schema: -; Owner: -\n"
            b"CREATE SCHEMA ext;\n"
            b"$$;\n"
        )
        self.assertEqual(
            _filter(b"CREATE SCHEMA ext;\n" + body, b"CREATE SCHEMA ext;"),
            b"CREATE SCHEMA IF NOT EXISTS ext;\n" + body,
        )

    def test_a_schema_of_another_role_still_stops_the_replay(self) -> None:
        raw = b"CREATE SCHEMA other;\n"
        self.assertEqual(_filter(raw, b"CREATE SCHEMA ext;"), raw)

    def owned(self, listed: bytes) -> frozenset:
        with unittest.mock.patch.object(
            mod, "docker_exec", return_value=SimpleNamespace(stdout=listed)
        ):
            return mod._owned_schemas("db", ["-U", "app"], {})

    def test_a_schema_name_with_a_newline_stands_for_itself_only(self) -> None:
        raw = b"CREATE SCHEMA other;\nCREATE SCHEMA ext;\n"
        listed = b'CREATE SCHEMA "a\nCREATE SCHEMA other;";\0CREATE SCHEMA ext;\0'
        self.assertEqual(
            _filter(raw, *self.owned(listed)),
            b"CREATE SCHEMA other;\nCREATE SCHEMA IF NOT EXISTS ext;\n",
        )

    def test_an_owned_schema_name_with_a_newline_may_exist_already(self) -> None:
        name = b'"a\nCREATE SCHEMA other;";'
        self.assertEqual(
            _filter(
                b"CREATE SCHEMA " + name + b"\nCREATE SCHEMA other;\n",
                *self.owned(b"CREATE SCHEMA " + name + b"\0"),
            ),
            b"CREATE SCHEMA IF NOT EXISTS " + name + b"\nCREATE SCHEMA other;\n",
        )

    def test_a_blank_line_is_no_schema(self) -> None:
        raw = b"SELECT 1;\n\nSELECT 2;\n"
        self.assertEqual(_filter(raw, *self.owned(b"CREATE SCHEMA ext;\0")), raw)

    def test_text_in_a_literal_or_a_body_is_never_dropped(self) -> None:
        raw = (
            b"COMMENT ON TABLE t IS 'it''s $$ \n"
            b"ALTER DEFAULT PRIVILEGES x';\n"
            b"CREATE FUNCTION f() RETURNS text LANGUAGE sql AS $_$\n"
            b"COMMENT ON EXTENSION a$_$;\n"
            b'CREATE VIEW "v\nCOMMENT ON EXTENSION b" AS SELECT 1;\n'
        )
        self.assertEqual(_filter(raw), raw)

    def test_a_dropped_statement_goes_with_all_its_lines(self) -> None:
        raw = b"COMMENT ON EXTENSION a IS 'one\ntwo';\nSELECT 1;\n"
        self.assertEqual(_filter(raw), b"SELECT 1;\n")

    def test_a_table_name_with_a_newline_does_not_hide_its_data(self) -> None:
        raw = b'COPY public."a\nb" (v) FROM stdin;\nCOMMENT ON EXTENSION is data\n\\.\n'
        self.assertEqual(_filter(raw), raw)

    def test_everything_else_passes_through_verbatim(self) -> None:
        raw = (
            b"SET statement_timeout = 0;\n"
            b"CREATE EXTENSION IF NOT EXISTS pg_trgm;\n"
            b"GRANT ALL ON SCHEMA public TO app;\n"
        )
        self.assertEqual(_filter(raw), raw)


if __name__ == "__main__":
    unittest.main()
