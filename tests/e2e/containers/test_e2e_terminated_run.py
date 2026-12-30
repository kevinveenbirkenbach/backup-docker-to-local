from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from tests.e2e.helpers import (
    cleanup_docker,
    create_minimal_compose_dir,
    require_docker,
    run,
    unique,
)

STOP_SECONDS = 4
SLOW_STOP = f"trap 'sleep {STOP_SECONDS}; exit 0' TERM; while :; do sleep 0.2; done"


class TestE2ETerminatedRun(unittest.TestCase):
    def setUp(self) -> None:
        require_docker()
        self.name = unique("baudolo-e2e-terminated-run")
        self.volume = f"{self.name}-vol"
        self.base = Path(tempfile.mkdtemp(prefix=f"{self.name}-"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.addCleanup(cleanup_docker, containers=[self.name], volumes=[self.volume])
        command = ["docker", "run", "-d", "--name", self.name]
        command += ["-v", f"{self.volume}:/data", "alpine:3.20", "sh", "-c", SLOW_STOP]
        run(command)

    def state(self) -> str:
        command = ["docker", "inspect", "-f", "{{.State.Status}}", self.name]
        return run(command).stdout.strip()

    def wait_for(self, output: Path, text: str) -> None:
        deadline = time.monotonic() + 60
        while text not in output.read_text():
            self.assertLess(time.monotonic(), deadline, output.read_text())
            time.sleep(0.05)

    def end_group(self, backup: subprocess.Popen) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(backup.pid, signal.SIGKILL)
        backup.wait()

    def test_a_signal_to_the_unit_during_docker_stop_leaves_no_container_down(
        self,
    ) -> None:
        output = self.base / "output"
        with output.open("w") as sink:
            backup = subprocess.Popen(
                [
                    "baudolo",
                    "--compose-dir",
                    create_minimal_compose_dir(str(self.base)),
                    "--repo-name",
                    self.name,
                    "--backups-dir",
                    str(self.base / "backups"),
                    "--only-files",
                ],
                stdout=sink,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        self.addCleanup(self.end_group, backup)
        self.wait_for(output, f"docker stop {self.name}")
        time.sleep(1)
        os.killpg(backup.pid, signal.SIGTERM)
        code = backup.wait(60)
        time.sleep(STOP_SECONDS + 1)
        self.assertEqual(self.state(), "running", output.read_text())
        self.assertGreater(code, 0, output.read_text())


if __name__ == "__main__":
    unittest.main()
