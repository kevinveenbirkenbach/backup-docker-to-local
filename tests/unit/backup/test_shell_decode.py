import contextlib
import io
import unittest
from unittest import mock

from baudolo.backup import compose
from baudolo.backup.shell import execute_shell_command


class TestCommandOutputDecoding(unittest.TestCase):
    def test_a_byte_that_is_not_utf8_is_escaped_and_printable(self):
        with contextlib.redirect_stdout(io.StringIO()):
            lines = execute_shell_command(["printf", r"name-\377\n"])

        self.assertEqual(lines, ["name-\\xff"])
        lines[0].encode("utf-8")

    def test_compose_output_that_is_not_utf8_is_escaped(self):
        command = ["printf", r"id-\377\n"]
        with mock.patch.object(compose, "_build_compose_cmd", return_value=command):
            ids = compose._compose_container_ids("/srv/mailu")

        self.assertEqual(ids, "id-\\xff\n")


if __name__ == "__main__":
    unittest.main()
