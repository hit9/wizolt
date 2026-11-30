"""ACP transport: JSON-RPC framing, dispatch and correlation over real stdio pipes.

The connection is exercised through its actual pipe transport (os.pipe fed into sys.stdin/stdout),
so framing, the full-duplex reader and request correlation are the real behavior under test.
"""

import asyncio
import json
import os
import sys
from types import SimpleNamespace

from wizolt.ui.acp.transport import METHOD_NOT_FOUND, Connection, RpcError


class PipeHarness:
    def __init__(self, conn, in_w, reader, read_transport):
        self.conn = conn
        self._in_w = in_w
        self._reader = reader
        self._read_transport = read_transport

    def feed(self, frame):
        os.write(self._in_w, (json.dumps(frame) + "\n").encode())

    def feed_raw(self, data):
        os.write(self._in_w, data)

    async def read(self):
        line = await asyncio.wait_for(self._reader.readline(), 3)
        return json.loads(line)

    def eof(self):
        if self._in_w is not None:
            os.close(self._in_w)
            self._in_w = None

    async def close(self):
        self.eof()
        await self.conn.close()
        self._read_transport.close()


async def make_harness(monkeypatch, on_request, on_notification):
    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=os.fdopen(in_r, "rb", buffering=0)))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=os.fdopen(out_w, "wb", buffering=0)))
    conn = Connection(on_request, on_notification)
    await conn.start()
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    read_transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(out_r, "rb", buffering=0))
    return PipeHarness(conn, in_w, reader, read_transport)


async def test_request_response_roundtrip(monkeypatch):
    async def on_request(method, params):
        assert method == "ping"
        return {"pong": params.get("n")}

    harness = await make_harness(monkeypatch, on_request, lambda *_: None)
    try:
        harness.feed({"jsonrpc": "2.0", "id": 7, "method": "ping", "params": {"n": 3}})
        response = await harness.read()
        assert response == {"jsonrpc": "2.0", "id": 7, "result": {"pong": 3}}
    finally:
        await harness.close()


async def test_non_ascii_frames_stay_raw_utf8(monkeypatch):
    async def on_request(method, params):
        return {"text": params["text"]}

    harness = await make_harness(monkeypatch, on_request, lambda *_: None)
    try:
        harness.feed({"jsonrpc": "2.0", "id": 1, "method": "echo", "params": {"text": "你好，世界"}})
        line = await asyncio.wait_for(harness._reader.readline(), 3)
        assert "你好，世界".encode() in line  # raw UTF-8 on the wire, not \uXXXX escapes
        assert b"\\u" not in line
        assert json.loads(line)["result"]["text"] == "你好，世界"
    finally:
        await harness.close()


async def test_notification_dispatch_without_response(monkeypatch):
    seen = []
    harness = await make_harness(monkeypatch, lambda *_: None, lambda m, p: seen.append((m, p)))
    try:
        harness.feed({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": "s"}})
        await asyncio.sleep(0.05)
        assert seen == [("session/cancel", {"sessionId": "s"})]
    finally:
        await harness.close()


async def test_parse_error(monkeypatch):
    harness = await make_harness(monkeypatch, lambda *_: None, lambda *_: None)
    try:
        harness.feed_raw(b"this is not json\n")
        response = await harness.read()
        assert response["error"]["code"] == -32700
        assert response["id"] is None
    finally:
        await harness.close()


async def test_handler_rpc_error_becomes_error_frame(monkeypatch):
    async def on_request(method, params):
        raise RpcError(METHOD_NOT_FOUND, "nope")

    harness = await make_harness(monkeypatch, on_request, lambda *_: None)
    try:
        harness.feed({"jsonrpc": "2.0", "id": 1, "method": "unknown", "params": {}})
        response = await harness.read()
        assert response["error"]["code"] == METHOD_NOT_FOUND
    finally:
        await harness.close()


async def test_agent_to_client_request_correlation(monkeypatch):
    harness = await make_harness(monkeypatch, lambda *_: None, lambda *_: None)
    try:
        pending = asyncio.ensure_future(harness.conn.request("session/request_permission", {"x": 1}))
        outgoing = await harness.read()
        assert outgoing["method"] == "session/request_permission"
        request_id = outgoing["id"]
        harness.feed({"jsonrpc": "2.0", "id": request_id, "result": {"outcome": "selected"}})
        assert await asyncio.wait_for(pending, 3) == {"outcome": "selected"}
    finally:
        await harness.close()


async def test_slow_handler_does_not_block_the_reader(monkeypatch):
    release = asyncio.Event()
    seen = []

    async def on_request(method, params):
        await release.wait()
        return {"done": True}

    harness = await make_harness(monkeypatch, on_request, lambda m, p: seen.append(m))
    try:
        harness.feed({"jsonrpc": "2.0", "id": 1, "method": "slow", "params": {}})
        harness.feed({"jsonrpc": "2.0", "method": "session/cancel", "params": {}})
        await asyncio.sleep(0.05)
        assert seen == ["session/cancel"]  # the notification arrived while the request was parked
        release.set()
        assert (await harness.read())["result"] == {"done": True}
    finally:
        await harness.close()


async def test_eof_ends_serve(monkeypatch):
    harness = await make_harness(monkeypatch, lambda *_: None, lambda *_: None)
    try:
        serving = asyncio.ensure_future(harness.conn.serve())
        harness.eof()
        await asyncio.wait_for(serving, 3)
    finally:
        await harness.close()


async def test_large_frame_and_oversize_recovery(monkeypatch):
    from wizolt.ui.acp import transport

    monkeypatch.setattr(transport, "MAX_FRAME_BYTES", 128 * 1024)

    async def size(method, params):
        return len(params["text"])

    harness = await make_harness(monkeypatch, size, lambda *_: None)
    try:
        for request_id, length in enumerate((100_000, 400_000, 1)):
            await asyncio.to_thread(harness.feed, {"jsonrpc": "2.0", "id": request_id, "method": "size", "params": {"text": "x" * length}})
            response = await harness.read()
            if length > transport.MAX_FRAME_BYTES:
                assert response["error"]["code"] == transport.INVALID_REQUEST
            else:
                assert response["result"] == length
    finally:
        harness.eof()
        await harness.close()
