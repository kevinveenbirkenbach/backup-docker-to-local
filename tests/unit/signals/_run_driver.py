from __future__ import annotations

import shutil
from unittest import mock

from baudolo.backup import app

WHICH = shutil.which


def which_without_wrapper(name: str) -> str | None:
    """
    Args:
        name: the program looked up.

    Returns:
        Its path; None for the compose wrapper of the host, so that the fake
        docker answers every compose call.
    """
    return None if name == "compose" else WHICH(name)


if __name__ == "__main__":
    with (
        mock.patch.object(app, "get_machine_id", return_value="machine"),
        mock.patch.object(shutil, "which", which_without_wrapper),
    ):
        raise SystemExit(app.main())
