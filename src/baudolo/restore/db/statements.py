"""Tell the statements of a PostgreSQL dump from the text they carry."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

_OPENER = re.compile(
    rb"""--|'|"|\$(?:[A-Za-z_\x80-\xff][A-Za-z0-9_\x80-\xff]*)?\$""",
)


def _open_quote(line: bytes, quote: bytes) -> bytes:
    """
    Args:
        line: a dump line outside a COPY data block.
        quote: the quote the line starts in, empty for none.

    Returns:
        The quote still open at the end of the line, empty for none. pg_dump
        doubles quotes and backslashes, so no escape can hide a closing one.
    """
    at = 0
    while True:
        if quote:
            at = line.find(quote, at)
            if at < 0:
                return quote
            at += len(quote)
        found = _OPENER.search(line, at)
        if not found or found.group() == b"--":
            return b""
        quote, at = found.group(), found.end()


def mark_top_level(lines: Iterable[bytes]) -> Iterator[tuple[bytes, bool]]:
    """
    Args:
        lines: lines of a pg_dump or pg_dumpall stream with their newlines.

    Yields:
        Every line, and whether it starts outside of quoted text, function
        bodies and COPY data. Only such a line can start a statement; the rest
        holds what the users of the database wrote.
    """
    quote = b""
    copying = in_data = False
    for line in lines:
        if in_data:
            yield line, False
            in_data = line.rstrip(b"\r\n") != b"\\."
            continue
        top = not quote
        yield line, top
        if top:
            copying = line.startswith(b"COPY ")
        quote = _open_quote(line, quote)
        in_data = (
            copying and not quote and line.rstrip(b"\r\n").endswith(b"FROM stdin;")
        )
