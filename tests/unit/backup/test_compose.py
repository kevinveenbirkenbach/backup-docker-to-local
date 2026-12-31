from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

from .compose_fixture import setup_compose_dir as _setup_compose_dir

WRAPPER = "/usr/local/bin/compose"
DOCKER = "/usr/bin/docker"


class TestCompose(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from baudolo.backup import compose as mod

        cls.compose_mod = mod

    def test_find_compose_file_supports_all_valid_names_case_insensitive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)

            variants = [
                "compose.yml",
                "compose.yaml",
                "docker-compose.yml",
                "docker-compose.yaml",
                "docker-compose.yAml",
            ]

            for i, name in enumerate(variants):
                d = _setup_compose_dir(
                    tmp_path,
                    name=f"project{i}",
                    compose_name=name,
                )
                found = self.compose_mod._find_compose_file(str(d))
                self.assertIsNotNone(found)
                self.assertEqual(found.name, name)

    def test_find_compose_file_returns_none_when_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            d = tmp_path / "empty"
            d.mkdir(parents=True, exist_ok=True)

            found = self.compose_mod._find_compose_file(str(d))
            self.assertIsNone(found)

    def built_command(
        self, tools: dict[str, str], passthrough: list[str]
    ) -> tuple[str, list[str]]:
        """
        Args:
            tools: the programs on the PATH.
            passthrough: what compose is asked to do.

        Returns:
            The project directory and the command built for it.
        """
        with tempfile.TemporaryDirectory() as td:
            d = _setup_compose_dir(
                Path(td), with_override=True, with_ca_override=True, env_layout=".env"
            )
            with patch.object(self.compose_mod.shutil, "which", tools.get):
                cmd = self.compose_mod._build_compose_cmd(str(d), passthrough)
            return str(d.resolve()), cmd

    def test_build_cmd_uses_wrapper_when_present(self) -> None:
        project, cmd = self.built_command({"compose": WRAPPER}, ["up", "-d"])
        self.assertEqual(cmd, [WRAPPER, "--chdir", project, "--", "up", "-d"])

    def test_build_cmd_fallback_uses_plain_docker_compose(self) -> None:
        passthrough = ["up", "-d", "--force-recreate"]
        project, cmd = self.built_command({"docker": DOCKER}, passthrough)
        self.assertEqual(
            cmd, [DOCKER, "compose", "--project-directory", project, *passthrough]
        )

    def assert_hard_restart(
        self,
        tools: dict[str, str],
        before: list[str],
        after: list[str],
        env_layout: str,
    ) -> None:
        """
        Args:
            tools: the programs on the PATH.
            before: the compose call up to the project directory.
            after: the arguments between the project directory and the action.
            env_layout: see ``setup_compose_dir``.
        """
        with tempfile.TemporaryDirectory() as td:
            d = _setup_compose_dir(
                Path(td),
                with_override=True,
                with_ca_override=True,
                env_layout=env_layout,
            )
            with (
                patch.object(self.compose_mod.shutil, "which", tools.get),
                patch.object(self.compose_mod.subprocess, "run") as run,
            ):
                self.compose_mod.hard_restart_docker_services(str(d), take_down=True)
            command = [*before, str(d.resolve()), *after]

        self.assertEqual(
            run.call_args_list,
            [
                call([*command, "down"], check=True),
                call([*command, "up", "-d"], check=True),
            ],
        )

    def test_hard_restart_calls_run_twice_with_correct_cmds_wrapper(self) -> None:
        self.assert_hard_restart(
            {"compose": WRAPPER}, [WRAPPER, "--chdir"], ["--"], ".env"
        )

    def test_hard_restart_calls_run_twice_with_correct_cmds_fallback(self) -> None:
        self.assert_hard_restart(
            {"docker": DOCKER},
            [DOCKER, "compose", "--project-directory"],
            [],
            ".env/env",
        )
