from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import TestCase, main

HERE = Path(__file__).resolve().parent
LIMIT_SECONDS = 30
SETTLE_SECONDS = 1.1


class TestTerminatedRun(TestCase):
    def setUp(self) -> None:
        for signum in (signal.SIGHUP, signal.SIGINT):
            before = signal.signal(signum, signal.SIG_DFL)
            self.addCleanup(signal.signal, signum, before)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.backups, self.state = base / "backups", base / "state"
        self.log, self.output = self.state / "log", base / "output"
        self.projects: list[str] = []
        self.both_streams = True
        tools = base / "bin"
        for folder in (self.state, tools):
            folder.mkdir()
        for tool in ("docker", "rsync"):
            (tools / tool).symlink_to(HERE / "fakes" / f"_{tool}.py")
        self.env = {
            **os.environ,
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "FAKE_DOCKER": str(self.state),
            "FAKE_HANGS_AT": "",
            "FAKE_STARTS_HANG": "0",
        }

    def back_up(self, hangs: str, *until: str) -> None:
        read_end, write_end = os.pipe()
        self.reader = subprocess.Popen(
            ["tee", str(self.output)], stdin=read_end, stdout=subprocess.DEVNULL
        )
        self.addCleanup(self.end_reader)
        os.close(read_end)
        with os.fdopen(write_end, "wb") as output:
            self.run_ = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "tests.unit.signals._run_driver",
                    "--compose-dir",
                    str(self.state),
                    "--backups-dir",
                    str(self.backups),
                    "--repo-name",
                    "stack",
                    "--only-files",
                    "--hard-restart-projects",
                    *self.projects,
                ],
                cwd=HERE.parents[2],
                env={**self.env, "FAKE_HANGS_AT": hangs},
                stdout=output if self.both_streams else subprocess.DEVNULL,
                stderr=output,
                start_new_session=True,
            )
        self.addCleanup(self.end_group)
        self.wait_for(*until)

    def end_group(self) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self.run_.pid, signal.SIGKILL)
        self.run_.wait()

    def end_reader(self) -> None:
        self.reader.kill()
        self.reader.wait()

    def steps(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def wait_for(self, *steps: str) -> None:
        deadline = time.monotonic() + LIMIT_SECONDS
        while self.steps()[: len(steps)] != list(steps):
            if time.monotonic() > deadline:
                self.fail(f"{self.steps()} instead of {steps}")
            time.sleep(0.02)

    def wait_until_the_container_settled(self) -> int:
        code = self.run_.wait(LIMIT_SECONDS)
        time.sleep(SETTLE_SECONDS)
        running = subprocess.run(
            [self.env["PATH"].split(os.pathsep)[0] + "/docker", "ps"],
            env=self.env,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertEqual(running, "app")
        return code

    def assert_ended_with_the_container_running(self) -> None:
        self.assertGreater(self.wait_until_the_container_settled(), 0)
        self.reader.wait(LIMIT_SECONDS)
        self.assertIn("volume(s) failed", self.output.read_text())
        (generation,) = (self.backups / "machine" / "stack").iterdir()
        self.assertEqual(
            [path.name for path in generation.iterdir()], ["manifest.json"]
        )

    def test_the_stopped_copy_ends_and_the_container_starts_again(self) -> None:
        self.back_up("stopped copy", "live copy", "stop", "stopped copy")
        self.run_.send_signal(signal.SIGTERM)
        self.assert_ended_with_the_container_running()
        self.assertEqual(self.steps()[3:], ["start"])
        self.assertIn("SIGTERM", self.output.read_text())

    def test_a_stop_whose_client_was_ended_too_is_waited_for(self) -> None:
        self.back_up("stopped copy", "live copy", "stop")
        os.killpg(self.run_.pid, signal.SIGTERM)
        self.assert_ended_with_the_container_running()

    def test_further_signals_do_not_break_the_start(self) -> None:
        before = ("live copy", "stop", "stopped copy")
        further = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)
        self.env["FAKE_STARTS_HANG"] = str(len(further))
        self.back_up("stopped copy", *before)
        os.killpg(self.run_.pid, signal.SIGTERM)
        for starts, signum in enumerate(further, start=1):
            self.wait_for(*before, *["start"] * starts)
            os.killpg(self.run_.pid, signum)
        self.assert_ended_with_the_container_running()
        self.assertEqual(self.steps()[3:], ["start"] * 4)

    def test_a_start_that_ends_with_a_signal_the_run_ignores_is_repeated(self) -> None:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        self.env["FAKE_STARTS_HANG"] = "1"
        steps = ["live copy", "stop", "stopped copy", "start"]
        self.back_up("", *steps)
        os.killpg(self.run_.pid, signal.SIGINT)
        self.assertEqual(self.wait_until_the_container_settled(), 0)
        self.assertEqual(self.steps(), [*steps, "start"])

    def test_a_reader_that_ends_with_the_signal_keeps_no_container_down(self) -> None:
        self.back_up("stopped copy", "live copy", "stop", "stopped copy")
        self.end_reader()
        os.killpg(self.run_.pid, signal.SIGINT)
        self.assertEqual(self.wait_until_the_container_settled(), 128 + signal.SIGINT)

    def test_a_reader_that_has_gone_ends_no_hard_restart(self) -> None:
        project = self.state / "mailu"
        project.mkdir()
        (project / "compose.yml").touch()
        self.projects = [project.name]
        copies = ["live copy", "stop", "stopped copy", "start"]
        for self.both_streams in (True, False):
            with self.subTest(both_streams=self.both_streams):
                self.back_up("")
                self.end_reader()
                self.assertEqual(self.wait_until_the_container_settled(), 0)
                self.assertEqual(self.steps(), [*copies, "down", "up"])
                self.log.unlink()

    def test_a_signal_during_the_list_of_volumes_is_reported(self) -> None:
        self.back_up("volume ls", "volume ls")
        os.killpg(self.run_.pid, signal.SIGTERM)
        code = self.wait_until_the_container_settled()
        self.assertEqual(code, 128 + signal.SIGTERM)
        self.reader.wait(LIMIT_SECONDS)
        output = self.output.read_text()
        self.assertIn("SIGTERM told the run to end", output)
        self.assertNotIn("Traceback", output)

    def test_a_signal_before_the_stop_stops_no_container(self) -> None:
        self.back_up("live copy", "live copy")
        self.run_.send_signal(signal.SIGTERM)
        self.assert_ended_with_the_container_running()
        self.assertEqual(self.steps(), ["live copy"])


if __name__ == "__main__":
    main()
