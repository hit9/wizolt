"""JSON-RPC 2.0 over newline-delimited stdio: frames in, frames out, request correlation.

Pure protocol, no wizolt knowledge. The server registers a request handler and a notification
handler. Full-duplex by construction: the reader never waits on a handler, so a `session/cancel`
notification arrives while a `session/prompt` turn is still running; one writer task serializes
outgoing frames, and a synchronous hook callback only enqueues -- it never blocks on the peer.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
from collections.abc import Awaitable, Callable
from typing import Any

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
REQUEST_CANCELLED = -32800
# Includes base64 expansion of a 20 MB image and room for surrounding prompt blocks.
MAX_FRAME_BYTES = 32 * 1024 * 1024


class RpcError(Exception):
    """A JSON-RPC error the handler chose to return, with its wire code and message."""

    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def to_json(self) -> dict:
        error: dict = {"code": self.code, "message": self.message}
        if self.data is not None:
            error["data"] = self.data
        return error


class _WriteProtocol(asyncio.Protocol):
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport


class Connection:
    """One stdio peer. `start` wires the pipes; `serve` runs until the peer closes stdin."""

    def __init__(
        self,
        on_request: Callable[[str, dict], Awaitable[Any]],
        on_notification: Callable[[str, dict], None],
    ):
        self._on_request = on_request
        self._on_notification = on_notification
        self._out: asyncio.Queue[dict] = asyncio.Queue()
        self._pending: dict[int, asyncio.Future] = {}
        self._tasks: set[asyncio.Task] = set()
        self._next_id = 0
        self._reader: asyncio.StreamReader | None = None
        self._read_pipe: asyncio.ReadTransport | None = None
        self._write: asyncio.WriteTransport | None = None
        self._reader_task: asyncio.Task | None = None
        self._writer_task: asyncio.Task | None = None

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=MAX_FRAME_BYTES)
        self._read_pipe, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
        self._reader = reader
        write_transport, _ = await loop.connect_write_pipe(_WriteProtocol, sys.stdout.buffer)
        self._write = write_transport
        self._writer_task = asyncio.ensure_future(self._write_loop())
        self._reader_task = asyncio.ensure_future(self._read_loop())

    def send_notification(self, method: str, params: dict) -> None:
        """Queue a notification. Safe from any synchronous callback on the owning loop."""
        self._out.put_nowait({"jsonrpc": "2.0", "method": method, "params": params})

    async def request(self, method: str, params: dict) -> Any:
        """Send a request to the peer and await its response. Cancelling the awaiter drops the
        correlation, so a late response is ignored rather than resolving a dead wait."""
        loop = asyncio.get_running_loop()
        self._next_id += 1
        request_id = self._next_id
        future: asyncio.Future = loop.create_future()
        self._pending[request_id] = future
        self._out.put_nowait({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            return await future
        finally:
            self._pending.pop(request_id, None)

    async def serve(self) -> None:
        """Block until the peer closes stdin, then settle every task this connection owns."""
        assert self._reader_task is not None
        try:
            await self._reader_task
        finally:
            await self.close()

    async def close(self) -> None:
        for task in (self._reader_task, self._writer_task, *tuple(self._tasks)):
            if task is not None and not task.done():
                task.cancel()
        for task in (self._reader_task, self._writer_task, *tuple(self._tasks)):
            if task is not None:
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        for future in self._pending.values():
            if not future.done():
                future.cancel()
        self._pending.clear()
        if self._read_pipe is not None:
            self._read_pipe.close()
        if self._write is not None:
            self._write.close()

    async def _write_loop(self) -> None:
        assert self._write is not None
        while True:
            frame = await self._out.get()
            # Raw UTF-8: \uXXXX escapes triple the size of CJK text. dumps still escapes every
            # control character, so a frame stays exactly one line.
            data = json.dumps(frame, ensure_ascii=False) + "\n"
            self._write.write(data.encode("utf-8"))

    async def _read_loop(self) -> None:
        assert self._reader is not None
        while True:
            try:
                line = await self._reader.readuntil(b"\n")
            except asyncio.LimitOverrunError as error:
                # Discard exactly one oversized frame. Its tail is never a new request.
                while True:
                    await self._reader.readexactly(error.consumed)
                    try:
                        await self._reader.readuntil(b"\n")
                        break
                    except asyncio.LimitOverrunError as overrun:
                        error = overrun
                    except asyncio.IncompleteReadError:
                        return
                self._send_error(None, INVALID_REQUEST, "Frame too large")
                continue
            except asyncio.IncompleteReadError:
                return
            line = line.strip()
            if not line:
                continue
            try:
                frame = json.loads(line)
            except (ValueError, RecursionError):
                self._send_error(None, PARSE_ERROR, "Parse error")
                continue
            if not isinstance(frame, dict) or frame.get("jsonrpc") != "2.0":
                self._send_error(None, INVALID_REQUEST, "Invalid Request")
                continue
            if "method" in frame:
                method = frame["method"]
                if not isinstance(method, str):
                    self._send_error(None, INVALID_REQUEST, "Invalid method")
                    continue
                params = frame.get("params", {})
                if not isinstance(params, dict):
                    if "id" in frame:
                        self._send_error(frame["id"], INVALID_PARAMS, "Invalid params")
                    continue
                if "id" in frame:
                    task = asyncio.ensure_future(self._handle_request(frame["id"], method, params))
                    self._tasks.add(task)
                    task.add_done_callback(self._tasks.discard)
                    # Start requests in wire order before dispatching a buffered cancel.
                    await asyncio.sleep(0)
                else:
                    self._on_notification(method, params)
            elif type(frame.get("id")) is int:
                self._resolve(frame)

    def _resolve(self, frame: dict) -> None:
        future = self._pending.pop(frame["id"], None)
        if future is None or future.done():
            return
        if "error" in frame:
            error = frame["error"] if isinstance(frame["error"], dict) else {}
            future.set_exception(RpcError(error.get("code", INTERNAL_ERROR), error.get("message", "error"), error.get("data")))
        else:
            future.set_result(frame.get("result"))

    async def _handle_request(self, request_id: Any, method: str, params: dict) -> None:
        try:
            result = await self._on_request(method, params)
        except RpcError as error:
            self._send_error(request_id, error.code, error.message, error.data)
        except asyncio.CancelledError:
            self._send_error(request_id, REQUEST_CANCELLED, "Request cancelled")
            raise
        except Exception as error:  # noqa: BLE001 - a handler failure is the peer's error response.
            self._send_error(request_id, INTERNAL_ERROR, str(error))
        else:
            self._out.put_nowait({"jsonrpc": "2.0", "id": request_id, "result": result})

    def _send_error(self, request_id: Any, code: int, message: str, data: Any = None) -> None:
        error: dict = {"code": code, "message": message}
        if data is not None:
            error["data"] = data
        self._out.put_nowait({"jsonrpc": "2.0", "id": request_id, "error": error})
