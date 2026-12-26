"""Docker unmounts a volume's own store when its last container stops."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from tests.e2e.helpers import (
    backup_path,
    cleanup_docker,
    create_minimal_compose_dir,
    latest_version_dir,
    require_docker,
    run,
    unique,
    write_databases_csv,
)


class TestE2EFilesOwnStore(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        require_docker()
        cls.prefix = unique("baudolo-e2e-own-store")
        base = tempfile.TemporaryDirectory(prefix=cls.prefix)
        cls.addClassCleanup(base.cleanup)
        cls.base = Path(base.name)
        cls.backups_dir = str(cls.base / "Backups")
        compose_dir = create_minimal_compose_dir(base.name)

        cls.used = f"{cls.prefix}-used"
        cls.idle = f"{cls.prefix}-idle"
        cls.app = f"{cls.prefix}-app"
        for volume in (cls.used, cls.idle):
            cls._create_with_own_store(volume)
        mount = f"{cls.used}:/data"
        image = "alpine:3.20"
        run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                cls.app,
                "-v",
                mount,
                image,
                "sleep",
                "infinity",
            ]
        )

        databases_csv = str(cls.base / "databases.csv")
        write_databases_csv(databases_csv, [])
        options = {
            "--compose-dir": compose_dir,
            "--hard-restart-projects": "none",
            "--repo-name": cls.prefix,
            "--databases-csv": databases_csv,
            "--backups-dir": cls.backups_dir,
            "--database-containers": "none",
            "--images-no-stop-required": "none",
        }
        words = [word for option in options.items() for word in option]
        cls.result = run([*cls._beside_the_daemon(), "baudolo", *words])
        cls.version = latest_version_dir(cls.backups_dir, cls.prefix)[1]

    @classmethod
    def _beside_the_daemon(cls) -> tuple[str, ...]:
        """
        Returns:
            The start of a command in a container that sees the mounts of the
            daemon, as a host does. The container of the tests does not.
        """
        machine_id = cls.base / "machine-id"
        shutil.copy("/etc/machine-id", machine_id)
        volumes = "/var/lib/docker/volumes"
        binds = (
            f"{cls.base}:{cls.base}",
            f"{volumes}:{volumes}:rslave",
            f"{machine_id}:/etc/machine-id:ro",
        )
        return (
            "docker",
            "run",
            "--rm",
            "--network=host",
            "--env=DOCKER_HOST=tcp://127.0.0.1:2375",
            *(f"--volume={bind}" for bind in binds),
            os.environ["E2E_IMAGE"],
        )

    @classmethod
    def _create_with_own_store(cls, volume: str) -> None:
        store = cls.base / "stores" / volume
        store.mkdir(parents=True)
        (store / "payload.txt").write_text(volume, encoding="utf-8")
        options = ["type=none", "o=bind", f"device={store}"]
        words = [word for option in options for word in ("--opt", option)]
        run(["docker", "volume", "create", *words, volume])

    @classmethod
    def tearDownClass(cls) -> None:
        cleanup_docker(containers=[cls.app], volumes=[cls.used, cls.idle])

    def _saved(self, volume: str) -> Path:
        return backup_path(self.backups_dir, self.prefix, self.version, volume)

    def test_the_stop_did_not_empty_the_copy(self) -> None:
        payload = self._saved(self.used) / "files" / "payload.txt"
        self.assertEqual(payload.read_text(encoding="utf-8"), self.used)
        self.assertIn("keeping the live copy", self.result.stdout)

    def test_an_unmounted_store_is_left_out_instead_of_saved_empty(self) -> None:
        self.assertFalse(self._saved(self.idle).exists())
        self.assertIn(
            f"volume '{self.idle}' has a store of its own", self.result.stdout
        )

    def test_the_app_runs_again(self) -> None:
        state = run(["docker", "inspect", "-f", "{{.State.Running}}", self.app])
        self.assertEqual(state.stdout.strip(), "true")


if __name__ == "__main__":
    unittest.main()
