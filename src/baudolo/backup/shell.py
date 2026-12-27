"""Running external commands without a shell.

Every command is an argv list. A database name, a password or a container name
therefore cannot close a quote and start a second command, which a formatted
string handed to ``shell=True`` allowed.
"""

from __future__ import annotations

import gzip
import os
import subprocess
import tempfile
import threading
import zlib
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from baudolo.signals import END_REQUEST, SIGNAL_EXIT_BASE

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

GZIP_LEVEL = 6
READ_BYTES = 1 << 20
SYNC_BYTES = 1 << 16
PROBE_SECONDS = 60
PROBE_STDERR_BYTES = 1 << 16
CLIENT_ATTEMPTS = 3
SIGNALLED_ATTEMPTS = 100


class BackupError(Exception):
    """Generic exception for backup errors.

    Args:
        message: what failed.
        returncode: the exit code of the command that failed, None when the
            error did not come from a command's exit.
        stderr: what the failed command wrote to stderr, empty when it wrote
            nothing or the error did not come from a command.
    """

    def __init__(
        self, message: str, returncode: int | None = None, stderr: bytes = b""
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


def _child_env(env: Mapping[str, str] | None) -> dict[str, str] | None:
    return None if env is None else {**os.environ, **env}


def _fail(command: Sequence[str], returncode: int, out: bytes, err: bytes) -> None:
    raise BackupError(
        f"Error in command: {' '.join(command)}\n"
        f"Output: {out}\nError: {err}\n"
        f"Exit code: {returncode}",
        returncode,
        err,
    )


def outlast_signals(run: Callable[[], object], *, any_failure: bool) -> None:
    """
    Args:
        run: starts a client of docker. It is started again when a signal ended
            it, or when it failed while the backup got a signal, whatever its
            exit code: docker goes on with what it was asked to do, and only a
            client that ends by itself has waited for the result. It is started
            up to CLIENT_ATTEMPTS times, and up to SIGNALLED_ATTEMPTS times more
            when the backup gets a signal during each of them.
        any_failure: start it again after every other failure as well.

    Raises:
        BackupError: *run* raised it for another reason, or at each attempt.
        CalledProcessError: likewise.
    """
    left = CLIENT_ATTEMPTS
    signalled = SIGNALLED_ATTEMPTS
    while True:
        signals_before = END_REQUEST.count
        try:
            run()
        except (BackupError, subprocess.CalledProcessError) as error:
            if END_REQUEST.count > signals_before:
                signalled -= 1
            elif any_failure or error.returncode not in range(SIGNAL_EXIT_BASE + 1):
                left -= 1
            else:
                raise
            if not left or not signalled:
                raise
        else:
            return


def execute_shell_command(
    command: Sequence[str], *, env: Mapping[str, str] | None = None
) -> list[str]:
    """Run *command* and return its stdout lines.

    Args:
        command: argv, the program first.
        env: variables added to the child's environment, for values that must
            not appear in the argv of a process listing.
    """
    command = list(command)
    print(" ".join(command), flush=True)
    process = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=_child_env(env)
    )
    with END_REQUEST.watching(process):
        out, err = process.communicate()
    if process.returncode != 0:
        _fail(command, process.returncode, out, err)
    return [line.decode("utf-8", "backslashreplace") for line in out.splitlines()]


def execute_probe(command: Sequence[str]) -> None:
    """
    Args:
        command: argv, the program first.

    Raises:
        BackupError: the program exited non-zero, or did not end within
            PROBE_SECONDS.
    """
    command = list(command)
    print(" ".join(command), flush=True)
    process = subprocess.Popen(
        command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
    )
    expired = threading.Event()

    def stop() -> None:
        expired.set()
        process.kill()

    timer = threading.Timer(PROBE_SECONDS, stop)
    timer.start()
    try:
        with END_REQUEST.watching(process):
            err = process.stderr.read(PROBE_STDERR_BYTES)
            process.stderr.close()
            returncode = process.wait()
    finally:
        timer.cancel()
    if expired.is_set() and returncode != 0:
        raise BackupError(
            f"Command did not end within {PROBE_SECONDS} s: {' '.join(command)}"
        )
    if returncode != 0:
        _fail(command, returncode, b"", err)


def is_sync_point(piece: bytes) -> bool:
    """
    Args:
        piece: a line of the dump, or a READ_BYTES slice of a longer one.

    Returns:
        True when a full flush follows *piece*, decided by its bytes alone, on
        average once per SYNC_BYTES of input.
    """
    return zlib.crc32(piece) % max(1, SYNC_BYTES // len(piece)) == 0


def _abort(process: subprocess.Popen, tmp: Path) -> None:
    process.kill()
    process.wait()
    tmp.unlink(missing_ok=True)


def execute_to_gzip(
    command: Sequence[str], out_file: str, *, env: Mapping[str, str] | None = None
) -> None:
    """
    Args:
        command: argv, the program first; its stdout is the dump.
        out_file: the final gzip path. The stream is written to
            ``<out_file>.tmp`` and renamed only after the command exited 0.
        env: variables added to the child's environment.

    Raises:
        BackupError: the command failed, or the file could not be written.
    """
    command = list(command)
    print(" ".join(command), flush=True)
    tmp = Path(f"{out_file}.tmp")
    with tempfile.TemporaryFile() as err_sink:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=err_sink, env=_child_env(env)
        )
        try:
            with (
                END_REQUEST.watching(process),
                tmp.open("wb") as raw,
                gzip.GzipFile(
                    filename="",
                    mode="wb",
                    fileobj=raw,
                    compresslevel=GZIP_LEVEL,
                    mtime=0,
                ) as packed,
            ):
                for piece in iter(partial(process.stdout.readline, READ_BYTES), b""):
                    packed.write(piece)
                    if is_sync_point(piece):
                        packed.flush(zlib.Z_FULL_FLUSH)
        except OSError as error:
            _abort(process, tmp)
            raise BackupError(f"Error writing {out_file}: {error}") from error
        except BaseException:
            _abort(process, tmp)
            raise
        finally:
            process.stdout.close()
        returncode = process.wait()
        err_sink.seek(0)
        err = err_sink.read()
    if returncode != 0:
        tmp.unlink()
        _fail(command, returncode, b"", err)
    tmp.replace(out_file)
