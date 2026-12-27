#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    copy = "stopped copy" if "--checksum" in sys.argv else "live copy"
    with (Path(os.environ["FAKE_DOCKER"]) / "log").open("a") as log:
        log.write(f"{copy}\n")
    if copy == os.environ["FAKE_HANGS_AT"]:
        time.sleep(600)
