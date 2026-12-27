from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from tests.e2e.helpers import (
    cleanup_docker,
    create_minimal_compose_dir,
    require_docker,
    run,
    unique,
    write_databases_csv,
)

PLUGIN_IMAGE = "docker:cli"
PLUGIN = "/usr/local/libexec/docker/cli-plugins/docker-compose"
COMPOSE_FILE = """\
services:
  app:
    image: alpine:3.20
    init: true
    command: ["sleep", "${NAP}"]
    volumes: ["data:/data"]
volumes:
  data:
"""


class TestE2EPlainDockerCompose(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.name = unique("baudolo-e2e-plain-compose")
        cls.base = Path(tempfile.mkdtemp(prefix=f"{cls.name}-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.base, ignore_errors=True)
        cls.env = {"DOCKER_CONFIG": str(cls.base / "docker")}
        cls.install_plugin(cls.base / "docker" / "cli-plugins")
        cls.compose_dir = Path(create_minimal_compose_dir(str(cls.base)))
        cls.project = cls.compose_dir / cls.name
        folder = cls.base / "project"
        folder.mkdir()
        cls.project.symlink_to(folder)
        (cls.project / "compose.yml").write_text(COMPOSE_FILE, encoding="utf-8")
        (cls.project / ".env").write_text("NAP=infinity\n", encoding="utf-8")
        write_databases_csv(str(cls.base / "databases.csv"), [])

    @classmethod
    def install_plugin(cls, folder: Path) -> None:
        folder.mkdir(parents=True)
        holder = f"{cls.name}-plugin"
        cls.addClassCleanup(cleanup_docker, containers=[holder], volumes=[])
        run(["docker", "create", "--name", holder, PLUGIN_IMAGE])
        run(["docker", "cp", f"{holder}:{PLUGIN}", str(folder)])

    def setUp(self) -> None:
        self.assertIsNone(shutil.which("compose"))
        self.addCleanup(self.compose, "down", "--volumes", "--timeout", "0")
        self.compose("up", "--detach")

    def compose(self, *args: str) -> str:
        file = str(self.project / "compose.yml")
        command = ["docker", "compose", "--file", file, *args]
        return run(command, env=self.env).stdout

    def containers(self) -> list[str]:
        return self.compose("ps", "--quiet", "--status", "running").split()

    def back_up(self, repo_name: str) -> int:
        return run(
            [
                "baudolo",
                "--compose-dir",
                str(self.compose_dir),
                "--hard-restart-projects",
                self.name,
                "--repo-name",
                repo_name,
                "--databases-csv",
                str(self.base / "databases.csv"),
                "--backups-dir",
                str(self.base / "backups"),
                "--images-no-stop-required",
                "alpine:3.20",
            ],
            env=self.env,
        ).returncode

    def test_a_named_project_is_taken_down_and_brought_up(self) -> None:
        before = self.containers()
        self.assertEqual(self.back_up("restarted"), 0)
        after = self.containers()
        self.assertEqual((len(before), len(after)), (1, 1))
        self.assertNotEqual(before, after)

    def test_a_project_taken_down_before_the_backup_stays_down(self) -> None:
        self.compose("down")
        self.assertEqual(self.back_up("spared"), 0)
        self.assertEqual(self.containers(), [])


if __name__ == "__main__":
    unittest.main()
