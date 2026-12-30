from __future__ import annotations

import signal
from functools import partial
from unittest import TestCase, main

from baudolo.databases import DatabasesCsvError
from baudolo.signals import END_REQUEST
from tests.unit.backup.test_app_hard_restart_state import drive


def fail(error: Exception, *_args, **_kwargs) -> None:
    signal.raise_signal(signal.SIGTERM)
    raise error


def forget_the_signal() -> None:
    with END_REQUEST.listening():
        pass


class TestExitCodeAfterASignal(TestCase):
    def setUp(self) -> None:
        self.addCleanup(forget_the_signal)

    def test_a_databases_csv_error_keeps_the_code_of_the_signal(self) -> None:
        for step, error in (
            ("load_databases_df", ValueError("Error tokenizing data")),
            ("backup_dumps_for_volume", DatabasesCsvError("invalid database name")),
            ("backup_dumps_for_volume", KeyError("instance")),
        ):
            with self.subTest(step=step, error=error):
                _, code, err = drive([], [], overrides={step: partial(fail, error)})
                self.assertEqual(code, 128 + signal.SIGTERM, err)
                self.assertIn(str(error), err)


if __name__ == "__main__":
    main()
