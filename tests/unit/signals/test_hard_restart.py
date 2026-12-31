from __future__ import annotations

import contextlib
import fcntl
import io
import signal
import subprocess
from functools import partial
from unittest import main, mock

from baudolo import restart_state
from baudolo.backup import app, compose
from baudolo.signals import END_REQUEST
from tests.unit.backup.compose_fixture import TwoProjects
from tests.unit.backup.test_app_hard_restart_state import COMPOSE

HELD = "4f2a"


def forget_the_signal() -> None:
    with END_REQUEST.listening():
        pass


class TestHardRestartAfterASignal(TwoProjects):
    def setUp(self) -> None:
        super().setUp()
        self.signal_at: str | None = None
        self.down: set[str] = set()
        self.step = compose.handle_docker_compose_services
        self.held_lock: io.IOBase | None = None
        self.slept = 0
        self.addCleanup(forget_the_signal)

    def lock_by_another_run(self) -> None:
        self.held_lock = (self.compose_dir / "mailu" / restart_state.RESTART_LOCK).open(
            "w"
        )
        self.addCleanup(self.held_lock.close)
        fcntl.flock(self.held_lock, fcntl.LOCK_EX)

    def sleep(self, _seconds: float) -> None:
        self.slept += 1
        if self.slept == 1:
            signal.raise_signal(signal.SIGTERM)
        elif self.slept == 3:
            self.held_lock.close()

    def compose(self, command: list[str], **_) -> mock.Mock:
        _, verb = self.note(command)
        if verb == self.signal_at:
            self.signal_at = None
            signal.raise_signal(signal.SIGTERM)
            raise subprocess.CalledProcessError(143, command)
        return mock.Mock(returncode=0, stdout=f"{HELD}\n", stderr="")

    def starting(self, _project_dir: str) -> list[str]:
        if self.signal_at == "wait":
            signal.raise_signal(signal.SIGTERM)
            return ["web"]
        return []

    def restart(self) -> tuple[list[str], str]:
        err = io.StringIO()
        with (
            mock.patch.object(compose.shutil, "which", return_value=COMPOSE),
            mock.patch.object(compose.subprocess, "run", new=self.compose),
            mock.patch.object(compose, "starting_containers", new=self.starting),
            mock.patch.object(compose, "down_container_ids", return_value=self.down),
            mock.patch.object(compose.time, "sleep", new=self.sleep),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(err),
            END_REQUEST.listening(),
        ):
            skipped = self.step(str(self.compose_dir), ["mailu", "wiki"])
        return skipped, err.getvalue()

    def test_a_down_that_was_ended_is_waited_for_before_up(self) -> None:
        self.signal_at = "down"
        skipped, err = self.restart()
        self.assertEqual(
            self.ran, [("mailu", "down"), ("mailu", "down"), ("mailu", "up")]
        )
        self.assertEqual(skipped, ["wiki"])
        self.assertIn("SIGTERM", err)

    def test_an_up_that_was_ended_is_repeated(self) -> None:
        self.signal_at = "up"
        skipped, _ = self.restart()
        self.assertEqual(
            self.ran, [("mailu", "down"), ("mailu", "up"), ("mailu", "up")]
        )
        self.assertEqual(skipped, ["wiki"])

    def test_a_running_project_is_not_taken_down_any_more(self) -> None:
        self.signal_at = "wait"
        skipped, _ = self.restart()
        self.assertEqual((skipped, self.ran), (["mailu", "wiki"], []))

    def test_the_wait_for_another_run_ends_before_the_backup(self) -> None:
        self.lock_by_another_run()
        self.step = compose.compose_projects_with_containers
        with self.assertRaisesRegex(InterruptedError, "SIGTERM"):
            self.restart()
        self.assertEqual(self.slept, 1)

    def test_a_signal_after_the_mark_still_keeps_the_project_up(self) -> None:
        mark = compose.mark_pending

        def mark_then_end(pending) -> None:
            mark(pending)
            signal.raise_signal(signal.SIGTERM)

        with mock.patch.object(compose, "mark_pending", new=mark_then_end):
            self.restart()
        self.assertEqual(self.ran, [("mailu", "up")])

    def test_a_project_left_down_waits_for_another_run(self) -> None:
        self.lock_by_another_run()
        self.down = {HELD}
        skipped, _ = self.restart()
        self.assertEqual((skipped, self.ran), ([], [("mailu", "up"), ("wiki", "up")]))

    def test_a_project_the_run_left_down_is_only_brought_up(self) -> None:
        self.signal_at = "wait"
        self.down = {HELD}
        skipped, _ = self.restart()
        self.assertEqual((skipped, self.ran), ([], [("mailu", "up"), ("wiki", "up")]))

    def test_a_running_project_is_left_alone_after_the_wait_for_another_run(
        self,
    ) -> None:
        self.lock_by_another_run()
        skipped, err = self.restart()
        self.assertEqual((skipped, self.ran), (["mailu", "wiki"], []))
        self.assertIn("SIGTERM", err)
        self.assertFalse(
            (self.compose_dir / "mailu" / restart_state.RESTART_PENDING).exists()
        )

    def test_a_project_another_run_holds_is_recovered_last(self) -> None:
        self.lock_by_another_run()
        self.down = {HELD}
        self.step = partial(app.restart_projects, stamped=False)
        ran_before_the_wait: list[list[tuple[str, str]]] = []
        wait = self.sleep

        def sleep(seconds: float) -> None:
            ran_before_the_wait.append(list(self.ran))
            wait(seconds)

        self.sleep = sleep
        skipped, _ = self.restart()
        self.assertEqual(skipped, [])
        wiki = [("wiki", "down"), ("wiki", "up")]
        self.assertEqual(ran_before_the_wait[0], wiki)
        self.assertEqual(self.ran, [*wiki, ("mailu", "up")])

    def test_of_two_held_projects_the_one_freed_first_is_recovered_first(
        self,
    ) -> None:
        self.lock_by_another_run()
        wiki_lock = (self.compose_dir / "wiki" / restart_state.RESTART_LOCK).open("w")
        self.addCleanup(wiki_lock.close)
        fcntl.flock(wiki_lock, fcntl.LOCK_EX)
        self.down = {HELD}
        self.step = partial(app.restart_projects, stamped=False)

        def sleep(_seconds: float) -> None:
            self.slept += 1
            wiki_lock.close()
            if ("wiki", "up") in self.ran or self.slept > 50:
                self.held_lock.close()

        self.sleep = sleep
        self.restart()
        self.assertEqual([name for name, _ in self.ran], ["wiki"] * 2 + ["mailu"] * 2)


if __name__ == "__main__":
    main()
