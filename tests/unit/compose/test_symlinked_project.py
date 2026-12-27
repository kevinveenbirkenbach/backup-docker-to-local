from __future__ import annotations

import contextlib
import io
import tempfile
from pathlib import Path
from unittest import TestCase, main, mock

from baudolo.backup import compose
from tests.unit.backup.compose_fixture import setup_compose_dir


class TestSymlinkedProject(TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.compose_dir = Path(tmp.name).resolve()
        self.folder = setup_compose_dir(self.compose_dir, "mailu-2026")
        self.link = self.compose_dir / "mailu"
        self.link.symlink_to(self.folder)

    def test_plain_docker_compose_gets_the_name_of_the_link(self) -> None:
        with (
            mock.patch.object(compose.shutil, "which", new={"docker": "docker"}.get),
            mock.patch.object(compose.subprocess, "run") as run,
            mock.patch.object(compose, "starting_containers", return_value=[]) as ask,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            compose.handle_docker_compose_services(
                str(self.compose_dir), [self.link.name]
            )
        call = ["docker", "compose", "--project-directory", str(self.link)]
        self.assertEqual(
            [each.args[0] for each in run.call_args_list],
            [[*call, "down"], [*call, "up", "-d"]],
        )
        self.assertEqual(
            {each.args[0] for each in ask.call_args_list},
            {str(self.link), str(self.folder)},
        )


if __name__ == "__main__":
    main()
