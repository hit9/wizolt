"""Bounded JSONL input and flushed event output for pipes and shell redirections."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import BinaryIO

_LINE_LIMIT = 65536


class _WriteProtocol(asyncio.Protocol):
    def __init__(self) -> None:
        self.closed = asyncio.get_running_loop().create_future()

    def connection_lost(self, exc: Exception | None) -> None:
        if exc is None:
            self.closed.set_result(None)
        else:
            self.closed.set_exception(exc)


@asynccontextmanager
async def event_output(stream: BinaryIO) -> AsyncIterator[Callable[[dict], None]]:
    transport = None
    protocol = _WriteProtocol()
    mode = os.fstat(stream.fileno()).st_mode
    if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode) or stream.isatty():
        transport, _ = await asyncio.get_running_loop().connect_write_pipe(lambda: protocol, stream)

    def emit(event: dict) -> None:
        data = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8", errors="backslashreplace")
        if transport is None:
            stream.write(data)
            stream.flush()
        else:
            transport.write(data)

    try:
        yield emit
    finally:
        if transport is not None:
            transport.close()
            await protocol.closed  # buffered frames must reach the pipe before asyncio.run exits


async def commands(stream: BinaryIO) -> AsyncGenerator[dict, None]:
    """Discard an oversized frame through its newline, including across read boundaries."""
    transport = None
    reader = None
    mode = os.fstat(stream.fileno()).st_mode
    if stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode) or stream.isatty():
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        transport, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: protocol, stream)
    pending = bytearray()
    oversized = False
    try:
        while True:
            chunk = await reader.read(_LINE_LIMIT) if reader is not None else await asyncio.to_thread(stream.read, _LINE_LIMIT)
            fragments = chunk.split(b"\n")
            for index, part in enumerate(fragments):
                if len(pending) + len(part) > _LINE_LIMIT:
                    oversized = True
                if not oversized:
                    pending.extend(part)
                if chunk and index == len(fragments) - 1:
                    continue
                if oversized:
                    print("Ignoring oversized stdin line", file=sys.stderr)
                elif pending.strip():
                    try:
                        command = json.loads(pending.decode("utf-8"))
                    except (ValueError, RecursionError):
                        command = None
                    if isinstance(command, dict):
                        yield command
                    else:
                        print("Ignoring malformed stdin line (expected JSON object)", file=sys.stderr)
                pending.clear()
                oversized = False
            if not chunk:
                return
    finally:
        if transport is not None:
            transport.close()
