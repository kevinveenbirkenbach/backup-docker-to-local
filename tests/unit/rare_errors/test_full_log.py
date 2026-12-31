from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, main

from ._full_log_driver import EXIT_CODE

ROOT = Path(__file__).resolve().parents[3]


BUFFERED = {
    name: value for name, value in os.environ.items() if name != "PYTHONUNBUFFERED"
}


class TestLogFileThatCannotBeWritten(TestCase):
    def test_the_exit_code_of_the_run_stays(self) -> None:
        for streams in (("stdout",), ("stderr",), ("stdout", "stderr")):
            with self.subTest(streams), tempfile.TemporaryFile() as log:
                done = subprocess.run(
                    [sys.executable, "-m", "tests.unit.rare_errors._full_log_driver"],
                    cwd=ROOT,
                    env=BUFFERED,
                    check=False,
                    **{"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
                    | dict.fromkeys(streams, log),
                )
                self.assertEqual(done.returncode, EXIT_CODE, done.stderr)


if __name__ == "__main__":
    main()
