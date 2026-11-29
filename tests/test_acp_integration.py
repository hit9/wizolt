"""End-to-end ACP: the real serve() loop over real stdio pipes, with only the model faked.

Proves the entry wiring — transport dispatch, session assembly, the bridge and the turn loop —
works together, not just as isolated units.
"""

import asyncio
import json
import os
import sys
from types import SimpleNamespace

from wizolt.ui.acp.server import AcpServer


async def test_serve_roundtrip_over_pipes(tmp_path, monkeypatch):
    data = {"paths": {"data_dir": str(tmp_path / "data")}}
    monkeypatch.setattr("wizolt.agent.lifecycle.ConfigFile.load", lambda path=None: data)

    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_request(self, messages, tools=None, *, reason="normal"):
        if started.is_set():
            return {"role": "assistant", "content": "follow-up received"}, [], "follow-up received"
        started.set()
        await release.wait()
        return {"role": "assistant", "content": "hi there"}, [], "hi there"

    monkeypatch.setattr("wizolt.model.client.ModelClient.request", fake_request)

    in_r, in_w = os.pipe()
    out_r, out_w = os.pipe()
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=os.fdopen(in_r, "rb", buffering=0)))
    monkeypatch.setattr(sys, "stdout", SimpleNamespace(buffer=os.fdopen(out_w, "wb", buffering=0)))
    loop = asyncio.get_running_loop()
    reader = asyncio.StreamReader()
    read_transport, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), os.fdopen(out_r, "rb", buffering=0))

    notifications = []

    responses = {}

    async def read_response(request_id):
        while request_id not in responses:
            frame = json.loads(await asyncio.wait_for(reader.readline(), 5))
            if "result" in frame or "error" in frame:
                responses[frame["id"]] = frame
            if "method" in frame:
                notifications.append(frame)
        return responses.pop(request_id)

    def send(request_id, method, params):
        os.write(in_w, (json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}) + "\n").encode())

    server = AcpServer()
    serving = asyncio.ensure_future(server.serve())
    try:
        send(1, "initialize", {"protocolVersion": 1})
        assert (await read_response(1))["result"]["protocolVersion"] == 1
        send(2, "session/new", {"cwd": str(tmp_path), "mcpServers": []})
        session_id = (await read_response(2))["result"]["sessionId"]
        send(3, "session/prompt", {"sessionId": session_id, "prompt": [{"type": "text", "text": "hello"}]})
        await asyncio.wait_for(started.wait(), 5)
        send(4, "session/prompt", {"sessionId": session_id, "prompt": [{"type": "text", "text": "one more thing"}]})
        # A subsequent immediate request is a wire-level barrier for the follow-up's admission.
        send(5, "session/set_mode", {"sessionId": session_id, "modeId": "default"})
        assert (await read_response(5))["result"] == {}
        release.set()
        replies = [await read_response(3), await read_response(4)]
        assert [reply["result"] for reply in replies] == [{"stopReason": "end_turn"}] * 2
        chunks = [
            n["params"]["update"]["content"]["text"]
            for n in notifications
            if n["method"] == "session/update" and n["params"]["update"].get("sessionUpdate") == "agent_message_chunk"
        ]
        assert chunks == ["hi there", "follow-up received"]
    finally:
        os.close(in_w)  # EOF ends serve()
        await asyncio.wait_for(serving, 5)
        read_transport.close()
