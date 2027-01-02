#!/usr/bin/env python3
from __future__ import annotations

import os
import time
from pathlib import Path

if __name__ == "__main__":
    with (Path(os.environ["FAKE_DOCKER"]) / "log").open("a+") as log:
        log.seek(0)
        stopped = "stop\n" in log.readlines()
        copy = "stopped copy" if stopped else "live copy"
        log.write(f"{copy}\n")
    if copy == os.environ["FAKE_HANGS_AT"]:
        time.sleep(600)
