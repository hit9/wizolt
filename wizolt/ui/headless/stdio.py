"""Bounded JSONL input and flushed event output for pipes and shell redirections."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from typing import BinaryIO, Literal

_LINE_LIMIT = 65536


@contextmanager
def _pipe(stream: BinaryIO, mode: Literal["rb", "wb"]) -> Iterator[BinaryIO | None]:
    fd = stream.fileno()
    kind = os.fstat(fd).st_mode
    if not (stat.S_ISFIFO(kind) or stat.S_ISSOCK(kind) or stream.isatty()):
        yield None
        return
    # asyncio takes ownership and sets O_NONBLOCK on the shared open file description.
    # Keep the inherited descriptor open and restore its mode for the invoking shell.
    blocking = os.get_blocking(fd)
    with open(fd, mode, buffering=0, closefd=False) as pipe:
        try:
            yield pipe
        finally:
            os.set_blocking(fd, blocking)


class _WriteProtocol(asyncio.Protocol):
    def __init__(self, on_disconnect: Callable[[], None]) -> None:
        self.on_disconnect = on_disconnect
        self.finishing = False
        self.closed = asyncio.get_running_loop().create_future()

    def connection_lost(self, exc: Exception | None) -> None:
        if not self.finishing:
            self.on_disconnect()
            if exc is None:
                exc = BrokenPipeError("stdout closed by the caller")
        if exc is None:
            self.closed.set_result(None)
        else:
            self.closed.set_exception(exc)


@asynccontextmanager
async def event_output(stream: BinaryIO, on_disconnect: Callable[[], None]) -> AsyncIterator[Callable[[dict], None]]:
    with _pipe(stream, "wb") as pipe:
        transport = None
        protocol = _WriteProtocol(on_disconnect)
        if pipe is not None:
            transport, _ = await asyncio.get_running_loop().connect_write_pipe(lambda: protocol, pipe)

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
                protocol.finishing = True
                transport.close()
                await protocol.closed  # buffered frames must reach the pipe before asyncio.run exits


async def commands(stream: BinaryIO) -> AsyncGenerator[dict | None, None]:
    """Yield a command or None for malformed input. Discard oversized lines through their newline."""
    with _pipe(stream, "rb") as pipe:
        transport = None
        reader = None
        if pipe is not None:
            reader = asyncio.StreamReader()
            protocol = asyncio.StreamReaderProtocol(reader)
            transport, _ = await asyncio.get_running_loop().connect_read_pipe(lambda: protocol, pipe)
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
                        yield command if isinstance(command, dict) else None
                    pending.clear()
                    oversized = False
                if not chunk:
                    return
        finally:
            if transport is not None:
                transport.close()
