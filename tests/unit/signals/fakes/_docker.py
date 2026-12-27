#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import NoReturn

STOP_SECONDS = 1
STATE = Path(os.environ["FAKE_DOCKER"])
EXITS_AT = STATE / "exits_at"
LOG = STATE / "log"
ANSWERS = {
    "volume ls": "data",
    "volume inspect": json.dumps({"Mountpoint": str(STATE), "Driver": "local"}),
    "inspect --format": "",
}


def exits_at() -> float | None:
    return float(EXITS_AT.read_text()) if EXITS_AT.exists() else None


def is_running() -> bool:
    due = exits_at()
    return due is None or time.time() < due


def stop() -> None:
    if exits_at() is None:
        new = EXITS_AT.with_suffix(".new")
        new.write_text(str(time.time() + STOP_SECONDS))
        new.replace(EXITS_AT)
    time.sleep(max(0, exits_at() - time.time()))


def start() -> None:
    if LOG.read_text().count("start") <= int(os.environ["FAKE_STARTS_HANG"]):
        time.sleep(600)
    if not is_running():
        EXITS_AT.unlink()


def note(step: str) -> None:
    with LOG.open("a") as log:
        log.write(f"{step}\n")


def end(signum: int, _frame: object) -> NoReturn:
    raise SystemExit(1 if sys.argv[1] == "start" else 128 + signum)


def compose(verb: str) -> None:
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    if verb == "ps":
        print("4f2a")
    else:
        print(verb, file=sys.stderr, flush=True)
        note(verb)


def main(args: list[str]) -> None:
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, end)
    question = " ".join(args[:2])
    if question == os.environ["FAKE_HANGS_AT"]:
        note(question)
        time.sleep(600)
    if args[0] in ("stop", "start"):
        note(args[0])
        {"stop": stop, "start": start}[args[0]]()
    elif args[0] == "compose":
        compose(args[3])
    elif args[0] == "ps":
        shown = is_running() and "health=starting" not in args
        print("app" if shown else "", end="")
    else:
        print(ANSWERS[question])


if __name__ == "__main__":
    main(sys.argv[1:])
