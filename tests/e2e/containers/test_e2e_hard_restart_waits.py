import os
import tempfile
import unittest
from pathlib import Path

from tests.e2e.helpers import (
    cleanup_docker,
    create_minimal_compose_dir,
    ensure_empty_dir,
    require_docker,
    run,
    unique,
    write_databases_csv,
)

SLOW_START = "rm -f /ready; sleep 8; touch /ready; exec sleep infinity"
HEALTH = "docker inspect -f '{{.State.Health.Status}}'"


class TestE2EHardRestartWaits(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.name = unique("baudolo-e2e-hard-restart-waits")
        cls.volume = f"{cls.name}-vol"
        base = Path(tempfile.mkdtemp(prefix=f"{cls.name}-")).resolve()
        cls.compose_log = base / "compose.log"
        cls.addClassCleanup(cleanup_docker, containers=[cls.name], volumes=[cls.volume])

        compose_dir = create_minimal_compose_dir(str(base))
        project = Path(compose_dir) / "hardproj"
        project.mkdir()
        (project / "compose.yml").write_text("services: {}\n")
        cls.start_container(project)

        bin_dir = base / "bin"
        bin_dir.mkdir()
        cls.write_compose(bin_dir / "compose")
        cls.result = cls.backup(base, compose_dir, bin_dir)

    @classmethod
    def start_container(cls, project: Path) -> None:
        run(
            [
                "docker",
                "run",
                "-d",
                "--init",
                "--name",
                cls.name,
                "--label",
                f"com.docker.compose.project.working_dir={project}",
                "--health-cmd",
                "test -f /ready",
                "--health-interval",
                "1s",
                "--health-retries",
                "60",
                "-v",
                f"{cls.volume}:/data",
                "alpine:3.20",
                "sh",
                "-c",
                SLOW_START,
            ]
        )

    @classmethod
    def write_compose(cls, path: Path) -> None:
        path.write_text(
            "#!/bin/sh\n"
            "set -e\n"
            'case "$4" in\n'
            f"ps) docker ps -aq --filter name=^{cls.name}$ ;;\n"
            f"down) {HEALTH} {cls.name} >> {cls.compose_log} ;;\n"
            "esac\n"
        )
        path.chmod(0o755)

    @classmethod
    def backup(cls, base: Path, compose_dir: str, bin_dir: Path):
        backups_dir = f"{base}/Backups"
        ensure_empty_dir(backups_dir)
        databases_csv = f"{base}/databases.csv"
        write_databases_csv(databases_csv, [])
        return run(
            [
                "env",
                f"PATH={bin_dir}{os.pathsep}{os.environ['PATH']}",
                "baudolo",
                "--compose-dir",
                compose_dir,
                "--hard-restart-projects",
                "hardproj",
                "--repo-name",
                cls.name,
                "--databases-csv",
                databases_csv,
                "--backups-dir",
                backups_dir,
                "--database-containers",
                "dummy-db",
                "--images-no-stop-required",
                "redis:alpine",
            ]
        )

    def test_the_backup_restarted_the_container(self) -> None:
        self.assertIn(f"Start containers: {self.name}", self.result.stdout)

    def test_it_had_finished_starting_at_compose_down(self) -> None:
        self.assertEqual(self.compose_log.read_text(), "healthy\n")
