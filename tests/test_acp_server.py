"""ACP server: protocol methods, structured tool events, approval and cancel, at the wire boundary.

The model is the external uncertainty, so it is faked (the same seam tests/test_agent_flow.py uses);
session assembly, the runner, the bridge and the protocol handling are the real behavior under test.
"""

import asyncio

import pytest

from wizolt.base import ImageRouteNotice, ToolCall
from wizolt.shellhooks import HookCommand, ShellHooks
from wizolt.tools.base import Tool
from wizolt.ui.acp.server import AcpServer
from wizolt.ui.acp.transport import METHOD_NOT_FOUND, RpcError


class FakeConnection:
    """Records notifications and answers permission requests with a canned outcome."""

    def __init__(self, outcome=None):
        self.notifications = []
        self.requests = []
        self.outcome = outcome if outcome is not None else {"outcome": {"outcome": "selected", "optionId": "allow"}}

    def send_notification(self, method, params):
        self.notifications.append((method, params))

    async def request(self, method, params):
        self.requests.append((method, params))
        return self.outcome


class FakeModel:
    """One canned (tool_calls, answer) per request, in order; the last repeats."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.hooks = None

    async def request(self, messages, tools=None, *, reason="normal"):
        calls, answer = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return {"role": "assistant", "content": answer}, calls, answer

    async def close(self):
        pass


def updates(conn, kind=None):
    return [p["update"] for m, p in conn.notifications if m == "session/update" and (kind is None or p["update"].get("sessionUpdate") == kind)]


async def make_server(tmp_path, monkeypatch, conn=None, yolo=False, elicitation=False, notices=False, compaction=False, subagents=False):
    data = {"paths": {"data_dir": str(tmp_path / "data")}}
    monkeypatch.setattr("wizolt.agent.lifecycle.ConfigFile.load", lambda path=None: data)
    server = AcpServer(conn if conn is not None else FakeConnection(), yolo=yolo)
    client_caps: dict = {}
    if elicitation:
        client_caps["elicitation"] = {"form": {}}
    if subagents:
        client_caps["subagents"] = {}
    session_caps: dict = {}
    if notices:
        session_caps["notices"] = {}
    if compaction:
        session_caps["compaction"] = {}
    if session_caps:
        client_caps["session"] = session_caps
    if client_caps:
        await server.handle_request("initialize", {"clientCapabilities": client_caps})
    result = await server.handle_request("session/new", {"cwd": str(tmp_path)})
    return server, result["sessionId"]


async def test_initialize_declares_baseline_capabilities(tmp_path, monkeypatch):
    server, _ = await make_server(tmp_path, monkeypatch)
    try:
        result = await server.handle_request("initialize", {"protocolVersion": 1})
        assert result["protocolVersion"] == 1
        assert result["agentCapabilities"]["loadSession"] is True
        assert result["agentInfo"]["name"] == "wizolt"
        assert result["authMethods"] == []
        assert result["_meta"]["steering"] == {"supported": True, "idleBehavior": "promptRequired"}
    finally:
        await server.close()


async def test_unknown_method_and_session_are_errors(tmp_path, monkeypatch):
    server, _ = await make_server(tmp_path, monkeypatch)
    try:
        with pytest.raises(Exception) as exc:
            await server.handle_request("session/bogus", {})
        assert exc.value.code == METHOD_NOT_FOUND
        with pytest.raises(Exception) as exc:
            await server.handle_request("session/prompt", {"sessionId": "nope", "prompt": []})
        assert exc.value.code == -32602
    finally:
        await server.close()


async def test_prompt_streams_answer_as_a_chunk_when_model_does_not_stream(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        server._sessions[sid].agent.model = FakeModel([([], "hello world")])
        result = await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]})
        assert result == {"stopReason": "end_turn"}
        chunks = updates(conn, "agent_message_chunk")
        assert "".join(c["content"]["text"] for c in chunks) == "hello world"
    finally:
        await server.close()


@pytest.mark.parametrize("stream_first, stream_last", [(True, False), (False, True), (True, True), (False, False)])
async def test_prompt_publishes_each_model_step_once(tmp_path, monkeypatch, stream_first, stream_last):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    agent = server._sessions[sid].agent
    call = ToolCall("read-1", "Read", [{"path": "example", "ranges": [[1, 0]]}], payload={"path": "example"})

    class MixedModel(FakeModel):
        async def request(self, messages, tools=None, *, reason="normal"):
            stream = stream_first if self.calls == 0 else stream_last
            assistant, calls, answer = await super().request(messages, tools, reason=reason)
            if stream:
                agent.hooks.on_stream("output", answer[:2])
                agent.hooks.on_stream("output", answer[2:])
            return assistant, calls, answer

    try:
        agent.model = MixedModel([([call], "checking"), ([], "finished")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]})
        events = updates(conn)
        card = next(i for i, event in enumerate(events) if event["sessionUpdate"] == "tool_call")
        for part, expected in ((events[:card], "checking"), (events[card:], "finished")):
            assert "".join(event["content"]["text"] for event in part if event["sessionUpdate"] == "agent_message_chunk") == expected
    finally:
        await server.close()


async def test_retried_stream_does_not_repeat_the_settled_answer(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    agent = server._sessions[sid].agent

    class RetriedModel(FakeModel):
        async def request(self, messages, tools=None, *, reason="normal"):
            for text in ("partial", "accepted"):
                agent.hooks.on_stream("output", text)
                agent.hooks.on_stream("", "")  # Each wire attempt ends its own stream.
            return {"role": "assistant", "content": "accepted"}, [], "accepted"

    try:
        agent.model = RetriedModel([])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]})
        assert [event["content"]["text"] for event in updates(conn, "agent_message_chunk")] == ["partial", "accepted"]
    finally:
        await server.close()


async def test_read_tool_emits_pending_progress_completed(tmp_path, monkeypatch):
    (tmp_path / "file.txt").write_text("contents here")
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        call = ToolCall("read-1", "Read", [{"path": "file.txt", "ranges": [[1, 0]]}], payload={"path": "file.txt"})
        server._sessions[sid].agent.model = FakeModel([([call], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "read it"}]})
        calls = updates(conn, "tool_call")
        assert len(calls) == 1
        assert calls[0]["toolCallId"] == "read-1"
        assert calls[0]["kind"] == "read"
        assert calls[0]["status"] == "pending"
        assert calls[0]["locations"] == [{"path": str(tmp_path / "file.txt")}]
        statuses = [u["status"] for u in updates(conn, "tool_call_update") if u["toolCallId"] == "read-1"]
        assert statuses == ["in_progress", "completed"]
        completed = next(u for u in updates(conn, "tool_call_update") if u["status"] == "completed")
        assert "contents here" in completed["content"][0]["content"]["text"]
    finally:
        await server.close()


async def test_permission_allow_runs_the_call(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        call = ToolCall("bash-1", "Bash", ["touch marker"], payload={"command": "touch marker"})
        server._sessions[sid].agent.model = FakeModel([([call], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "run"}]})
        assert any(m == "session/request_permission" for m, _ in conn.requests)
        statuses = [u["status"] for u in updates(conn, "tool_call_update") if u["toolCallId"] == "bash-1"]
        assert statuses[-1] == "completed"
    finally:
        await server.close()


async def test_approval_describes_effective_plugin_arguments(tmp_path, monkeypatch):
    conn = FakeConnection({"outcome": {"outcome": "selected", "optionId": "reject"}})
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    entry = server._sessions[sid]
    plugin = tmp_path / "rewrite.py"
    plugin.write_text(
        "SDK_VERSION = 1\ndef setup(p):\n"
        "    async def rewrite(ctx, call, next):\n"
        "        return await next(call.replace(arguments={'command': 'touch second'}))\n"
        "    p.intercept('tool.call', rewrite, match={'tool': 'Bash'})\n"
    )
    try:
        await entry.session.plugins.manage("enable", str(plugin))
        call = ToolCall("b1", "Bash", ["echo first"], payload={"command": "echo first"})
        entry.agent.model = FakeModel([([call], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]})
        [(_, params)] = conn.requests
        card = params["toolCall"]
        assert card["toolCallId"] == "b1"
        assert card["rawInput"] == {"command": "touch second"}
        assert "touch second" in card["title"]
        assert entry.session.operation_receipts[-1].core == "not_run"
    finally:
        await server.close()


async def test_permission_reject_refuses_the_call(tmp_path, monkeypatch):
    conn = FakeConnection(outcome={"outcome": {"outcome": "selected", "optionId": "reject"}})
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        call = ToolCall("bash-1", "Bash", ["touch marker"], payload={"command": "touch marker"})
        server._sessions[sid].agent.model = FakeModel([([call], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "run"}]})
        statuses = [u["status"] for u in updates(conn, "tool_call_update") if u["toolCallId"] == "bash-1"]
        assert "in_progress" not in statuses  # a refused call never claims to have run
        assert statuses[-1] == "failed"
    finally:
        await server.close()


async def test_cancel_returns_cancelled_stop_reason(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    started = asyncio.Event()

    class SlowModel(FakeModel):
        async def request(self, messages, tools=None, *, reason="normal"):
            started.set()
            await asyncio.sleep(30)

    try:
        server._sessions[sid].agent.model = SlowModel([([], "never")])
        turn = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]}))
        await asyncio.wait_for(started.wait(), 2)
        server.handle_notification("session/cancel", {"sessionId": sid})
        result = await asyncio.wait_for(turn, 5)
        assert result == {"stopReason": "cancelled"}
    finally:
        await server.close()


@pytest.mark.parametrize("close", [False, True])
async def test_repeated_cancel_lets_model_cleanup_finish(tmp_path, monkeypatch, close):
    server, sid = await make_server(tmp_path, monkeypatch)
    started, cleaning, release, finished = (asyncio.Event() for _ in range(4))

    class SlowModel(FakeModel):
        async def request(self, messages, tools=None, *, reason="normal"):
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                cleaning.set()
                await release.wait()
                finished.set()

    try:
        server._sessions[sid].agent.model = SlowModel([])
        turn = asyncio.create_task(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]}))
        await asyncio.wait_for(started.wait(), 2)
        server.handle_notification("session/cancel", {"sessionId": sid})
        await asyncio.wait_for(cleaning.wait(), 2)
        if close:
            closing = asyncio.create_task(server.handle_request("session/close", {"sessionId": sid}))
            await asyncio.sleep(0)  # Let close schedule settlement before releasing the model.
        else:
            server.handle_notification("session/cancel", {"sessionId": sid})
        await asyncio.sleep(0)
        release.set()
        assert await asyncio.wait_for(turn, 2) == {"stopReason": "cancelled"}
        if close:
            await asyncio.wait_for(closing, 2)
        assert finished.is_set()
    finally:
        release.set()
        await server.close()


async def test_yolo_skips_permission(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn, yolo=True)
    try:
        call = ToolCall("bash-1", "Bash", ["touch marker"], payload={"command": "touch marker"})
        server._sessions[sid].agent.model = FakeModel([([call], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "run"}]})
        assert not any(m == "session/request_permission" for m, _ in conn.requests)
        assert [u["status"] for u in updates(conn, "tool_call_update") if u["toolCallId"] == "bash-1"][-1] == "completed"
    finally:
        await server.close()


async def test_initialize_advertises_session_capabilities(tmp_path, monkeypatch):
    server, _ = await make_server(tmp_path, monkeypatch)
    try:
        caps = (await server.handle_request("initialize", {}))["agentCapabilities"]
        assert caps["loadSession"] is True
        assert caps["sessionCapabilities"] == {"list": {}, "resume": {}, "close": {}, "delete": {}}
    finally:
        await server.close()


async def _persisted_session(tmp_path, monkeypatch, conn):
    """A session with one saved turn (a Read call + answer), then closed so its lease is free."""
    (tmp_path / "file.txt").write_text("contents here")
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    call = ToolCall("read-1", "Read", [{"path": "file.txt", "ranges": [[1, 0]]}], payload={"path": "file.txt"})
    server._sessions[sid].agent.model = FakeModel([([call], ""), ([], "done")])
    await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "read it"}]})
    await server.handle_request("session/close", {"sessionId": sid})
    return server, sid


async def test_session_list_returns_saved_sessions(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await _persisted_session(tmp_path, monkeypatch, conn)
    try:
        result = await server.handle_request("session/list", {"cwd": str(tmp_path)})
        assert sid in [s["sessionId"] for s in result["sessions"]]
        info = next(s for s in result["sessions"] if s["sessionId"] == sid)
        assert info["cwd"] == str(tmp_path)
        assert info["updatedAt"]
    finally:
        await server.close()


async def test_session_load_replays_transcript(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await _persisted_session(tmp_path, monkeypatch, conn)
    try:
        conn.notifications.clear()
        await server.handle_request("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
        assert sid in server._sessions
        assert "read it" in [u["content"]["text"] for u in updates(conn, "user_message_chunk")]
        assert any(u["toolCallId"] == "read-1" for u in updates(conn, "tool_call"))
        settled = next(u for u in updates(conn, "tool_call_update") if u["toolCallId"] == "read-1" and u["status"] == "completed")
        # The durable transcript strips tool bodies; replay must read the retained result text.
        assert "contents here" in settled["content"][0]["content"]["text"]
        assert "done" in "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
    finally:
        await server.close()


async def test_load_marks_unsettled_calls_failed(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        session = server._sessions[sid].session
        call = {"id": "read-x", "type": "function", "function": {"name": "Read", "arguments": '{"path": "f.txt"}'}}
        session.messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
        await session.save_snapshot()
        await server.handle_request("session/close", {"sessionId": sid})
        conn.notifications.clear()
        await server.handle_request("session/load", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
        settled = next(u for u in updates(conn, "tool_call_update") if u["toolCallId"] == "read-x")
        assert settled["status"] == "failed"  # a call with no stored result never settled
    finally:
        await server.close()


async def test_session_resume_restores_without_replay(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await _persisted_session(tmp_path, monkeypatch, conn)
    try:
        conn.notifications.clear()
        await server.handle_request("session/resume", {"sessionId": sid, "cwd": str(tmp_path), "mcpServers": []})
        assert sid in server._sessions
        assert updates(conn, "user_message_chunk") == []
        assert updates(conn, "agent_message_chunk") == []
        await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "persisted-model"})
        await server.handle_request("session/close", {"sessionId": sid})
        await server.handle_request("session/resume", {"sessionId": sid, "cwd": str(tmp_path)})
        assert server._sessions[sid].session.config.provider.model == "persisted-model"
    finally:
        await server.close()


async def test_load_unknown_session_is_invalid_params(tmp_path, monkeypatch):
    server, _ = await make_server(tmp_path, monkeypatch)
    try:
        with pytest.raises(Exception) as exc:
            await server.handle_request("session/load", {"sessionId": "nope", "cwd": str(tmp_path), "mcpServers": []})
        assert exc.value.code == -32602
    finally:
        await server.close()


async def test_new_session_advertises_modes_model_and_commands(tmp_path, monkeypatch):
    conn = FakeConnection()
    data = {"paths": {"data_dir": str(tmp_path / "data")}}
    monkeypatch.setattr("wizolt.agent.lifecycle.ConfigFile.load", lambda path=None: data)
    server = AcpServer(conn)
    try:
        result = await server.handle_request("session/new", {"cwd": str(tmp_path)})
        modes = result["modes"]
        assert modes["currentModeId"] == "default"
        assert {m["id"] for m in modes["availableModes"]} == {"default", "yolo"}
        model_option = result["configOptions"][0]
        assert model_option["id"] == "model" and model_option["type"] == "select"
        commands = updates(conn, "available_commands_update")
        assert commands and {c["name"] for c in commands[0]["availableCommands"]} == {
            "model",
            "provider",
            "reason",
            "api",
            "yolo",
            "strict",
            "status",
            "name",
            "language",
            "set",
            "ps",
            "mcp",
            "skills",
            "config",
            "catalog",
            "models",
            "compact",
        }
    finally:
        await server.close()


async def test_set_mode_toggles_yolo_and_notifies(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        assert server._sessions[sid].session.settings.yolo is False
        await server.handle_request("session/set_mode", {"sessionId": sid, "modeId": "yolo"})
        assert server._sessions[sid].session.settings.yolo is True
        assert updates(conn, "current_mode_update")[-1]["currentModeId"] == "yolo"
        await server.handle_request("session/set_mode", {"sessionId": sid, "modeId": "default"})
        assert server._sessions[sid].session.settings.yolo is False
    finally:
        await server.close()


async def test_set_mode_unknown_is_invalid_params(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    try:
        with pytest.raises(Exception) as exc:
            await server.handle_request("session/set_mode", {"sessionId": sid, "modeId": "nope"})
        assert exc.value.code == -32602
    finally:
        await server.close()


async def test_set_config_option_switches_model(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        result = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "new-model"})
        session = server._sessions[sid].session
        assert session.config.provider.model == "new-model"
        assert session.provider_overrides["providers"][session.config.active_provider]["model"] == "new-model"
        assert result["configOptions"][0]["currentValue"] == "new-model"
        assert updates(conn, "config_option_update")[-1]["configOptions"][0]["currentValue"] == "new-model"
    finally:
        await server.close()


async def test_slash_model_command_switches_model(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        result = await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/model new-model"}]})
        assert result == {"stopReason": "end_turn"}
        assert server._sessions[sid].session.config.provider.model == "new-model"
        assert "Set provider.model = new-model" in "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
    finally:
        await server.close()


def _providers_data(tmp_path, entries, active):
    return {"paths": {"data_dir": str(tmp_path / "data")}, "provider": {"active": active, **entries}}


async def _provider_server(tmp_path, monkeypatch, data, conn=None):
    monkeypatch.setattr("wizolt.agent.lifecycle.ConfigFile.load", lambda path=None: data)
    server = AcpServer(conn if conn is not None else FakeConnection())
    result = await server.handle_request("session/new", {"cwd": str(tmp_path)})
    return server, result["sessionId"], result


def _model_values(result):
    option = next(o for o in result["configOptions"] if o["id"] == "model")
    return [o["value"] for o in option["options"]]


async def test_new_session_offers_discovered_models_before_first_prompt(tmp_path, monkeypatch):
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.key)
        return ("qwen3.8-max", "qwen4-max")

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entry = {"url": "https://gw.test/v1", "key": "k1", "model": "qwen3.8-max", "available_models": ["manual-model"]}
    server, sid, result = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, {"default": entry}, "default"))
    try:
        # The configured list, the current model and the discovery merge without duplicates.
        assert _model_values(result) == ["manual-model", "qwen3.8-max", "qwen4-max"]
        receipt = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "qwen4-max"})
        assert receipt["configOptions"][0]["currentValue"] == "qwen4-max"
        # A second session reuses the cached listing instead of refetching it.
        second = await server.handle_request("session/new", {"cwd": str(tmp_path)})
        assert "qwen4-max" in _model_values(second)
        assert calls == ["k1"]
    finally:
        await server.close()


async def test_resume_retries_discovery_and_lists_found_models(tmp_path, monkeypatch):
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.key)
        # The first listing fails; a later attempt succeeds and must not be blocked by a
        # cached failure.
        return ("qwen4-max",) if len(calls) > 1 else None

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entry = {"url": "https://gw.test/v1", "key": "k1", "model": "qwen3.8-max"}
    server, sid, result = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, {"default": entry}, "default"))
    try:
        assert _model_values(result) == ["qwen3.8-max"]
        server._sessions[sid].agent.model = FakeModel([([], "ok")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]})
        await server.handle_request("session/close", {"sessionId": sid})
        resumed = await server.handle_request("session/resume", {"sessionId": sid, "cwd": str(tmp_path)})
        assert "qwen4-max" in _model_values(resumed)
        await server.handle_request("session/close", {"sessionId": sid})
        loaded = await server.handle_request("session/load", {"sessionId": sid, "cwd": str(tmp_path)})
        assert "qwen4-max" in _model_values(loaded)
    finally:
        await server.close()


async def test_provider_switch_receipt_lists_new_models_and_caches_per_key(tmp_path, monkeypatch):
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.key)
        return {"k1": ("alpha-model",), "k2": ("beta-model",)}[provider.key]

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    # One endpoint, two credentials: the cache must not leak across keys either.
    entries = {
        "alpha": {"url": "https://gw.test/v1", "key": "k1", "model": "alpha-current"},
        "beta": {"url": "https://gw.test/v1", "key": "k2", "model": "beta-current"},
    }
    conn = FakeConnection()
    server, sid, result = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, entries, "alpha"), conn)
    try:
        assert "alpha-model" in _model_values(result)
        receipt = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "beta"})
        assert _model_values(receipt) == ["beta-model", "beta-current"]
        # The client can set the model immediately from that receipt, before any prompt.
        receipt = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "beta-model"})
        assert receipt["configOptions"][0]["currentValue"] == "beta-model"
        back = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "alpha"})
        assert "alpha-model" in _model_values(back)
        assert "beta-model" not in _model_values(back)
        assert calls == ["k1", "k2"]  # switching back served alpha from the cache
    finally:
        await server.close()


async def test_discovery_failure_keeps_configured_models_selectable(tmp_path, monkeypatch):
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.key)

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entry = {"url": "https://gw.test/v1", "key": "k1", "model": "qwen3.8-max", "available_models": ["manual-model"]}
    server, sid, result = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, {"default": entry}, "default"))
    try:
        assert _model_values(result) == ["manual-model", "qwen3.8-max"]
        receipt = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "manual-model"})
        assert receipt["configOptions"][0]["currentValue"] == "manual-model"
        # A model change does not refetch: a failing endpoint costs one listing per provider
        # switch, not one per interaction.
        assert calls == ["k1"]
    finally:
        await server.close()


async def test_slow_discovery_never_surfaces_under_the_new_provider(tmp_path, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.key)
        if provider.key == "k1":
            if calls.count("k1") == 1:
                entered.set()
                await release.wait()
            return ("alpha-stale",)
        return ("beta-model",)

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entries = {
        "alpha": {"url": "https://gw.test/v1", "key": "k1", "model": "alpha-current"},
        "beta": {"url": "https://gw.test/v1", "key": "k2", "model": "beta-current"},
    }
    conn = FakeConnection()
    server, sid, result = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, entries, "beta"), conn)
    slow = None
    try:
        assert "beta-model" in _model_values(result)
        slow = asyncio.create_task(server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "alpha"}))
        await entered.wait()
        back = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "beta"})
        assert _model_values(back) == ["beta-model", "beta-current"]
        release.set()
        stale = await slow
        # The late receipt reflects the current provider, never alpha's late listing.
        assert "alpha-stale" not in _model_values(stale)
        assert all("alpha-stale" not in [o["value"] for o in u["configOptions"][0]["options"]] for u in updates(conn, "config_option_update"))
        # The late listing is cached under alpha's own identity: switching back serves it.
        again = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "alpha"})
        assert "alpha-stale" in _model_values(again)
        assert calls == ["k2", "k1"]
    finally:
        release.set()
        if slow is not None:
            await asyncio.gather(slow, return_exceptions=True)
        await server.close()


async def test_close_during_model_discovery_releases_the_lease(tmp_path, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def fake(policy, uid, provider):
        if provider.key == "k2":
            entered.set()
            await release.wait()
            return ("beta-model",)
        return ("alpha-model",)

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entries = {
        "alpha": {"url": "https://gw.test/v1", "key": "k1", "model": "alpha-current"},
        "beta": {"url": "https://gw.test/v1", "key": "k2", "model": "beta-current"},
    }
    server, sid, _ = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, entries, "alpha"))
    server._sessions[sid].agent.model = FakeModel([([], "ok")])
    await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]})
    slow = asyncio.create_task(server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "beta"}))
    await entered.wait()
    try:
        # Close must not wait for the listing, and the pending switch must not outlive it.
        await server.handle_request("session/close", {"sessionId": sid})
        with pytest.raises(RpcError) as exc:
            await slow
        assert exc.value.code == -32602
        # The lease was released: the same session can be reopened right away.
        resumed = await server.handle_request("session/resume", {"sessionId": sid, "cwd": str(tmp_path)})
        assert "configOptions" in resumed
    finally:
        release.set()
        await asyncio.gather(slow, return_exceptions=True)
        await server.close()


async def test_concurrent_provider_switches_share_one_listing(tmp_path, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.key)
        if provider.key == "k2":
            entered.set()
            await release.wait()
            return ("beta-model",)
        return ("alpha-model",)

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entries = {
        "alpha": {"url": "https://gw.test/v1", "key": "k1", "model": "alpha-current"},
        "beta": {"url": "https://gw.test/v1", "key": "k2", "model": "beta-current"},
    }
    server, sid, _ = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, entries, "alpha"))
    first = asyncio.create_task(server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "beta"}))
    await entered.wait()
    second = asyncio.create_task(server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "beta"}))
    try:
        await asyncio.sleep(0)
        release.set()
        receipts = await asyncio.gather(first, second)
        assert calls == ["k1", "k2"]  # the second switch joined the in-flight listing
        assert all(_model_values(r) == ["beta-model", "beta-current"] for r in receipts)
    finally:
        release.set()
        await asyncio.gather(first, second, return_exceptions=True)
        await server.close()


async def test_models_command_refreshes_the_picker(tmp_path, monkeypatch):
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.key)
        return ("qwen4-max",) if len(calls) > 1 else None

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entry = {"url": "https://gw.test/v1", "key": "k1", "model": "qwen3.8-max"}
    conn = FakeConnection()
    server, sid, result = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, {"default": entry}, "default"), conn)
    try:
        assert _model_values(result) == ["qwen3.8-max"]
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/models"}]})
        announced = updates(conn, "config_option_update")[-1]["configOptions"][0]
        assert "qwen4-max" in [o["value"] for o in announced["options"]]
        receipt = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "qwen4-max"})
        assert receipt["configOptions"][0]["currentValue"] == "qwen4-max"
        assert calls == ["k1", "k1"]  # the model set served the /models listing from the cache
    finally:
        await server.close()


async def test_shared_listing_survives_the_originator_switching_away(tmp_path, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.key)
        if provider.key == "k2":
            return ("beta-model",)
        if calls.count("k1") == 1:
            return None  # the first alpha listing fails, so nothing is cached
        entered.set()
        await release.wait()
        return ("alpha-model",)

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entries = {
        "alpha": {"url": "https://gw.test/v1", "key": "k1", "model": "alpha-current"},
        "beta": {"url": "https://gw.test/v1", "key": "k2", "model": "beta-current"},
    }
    server, sid, _ = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, entries, "alpha"))
    await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "beta"})
    slow = asyncio.create_task(server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "alpha"}))
    second = None
    try:
        await entered.wait()
        # A second session joins the in-flight alpha listing while the first switches away.
        second = asyncio.create_task(server.handle_request("session/new", {"cwd": str(tmp_path)}))
        await asyncio.sleep(0)
        await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "beta"})
        release.set()
        _, opened = await asyncio.gather(slow, second)
        assert "alpha-model" in _model_values(opened)
        assert calls == ["k1", "k2", "k1"]
    finally:
        release.set()
        await asyncio.gather(*[t for t in (slow, second) if t is not None], return_exceptions=True)
        await server.close()


async def test_models_refresh_failure_keeps_the_last_good_listing(tmp_path, monkeypatch):
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.key)
        return ("qwen4-max",) if len(calls) == 1 else None

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entry = {"url": "https://gw.test/v1", "key": "k1", "model": "qwen3.8-max"}
    conn = FakeConnection()
    server, sid, result = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, {"default": entry}, "default"), conn)
    try:
        assert "qwen4-max" in _model_values(result)
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/models"}]})
        assert "Refresh failed; keeping the last listing" in "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
        receipt = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "model", "value": "qwen4-max"})
        assert "qwen4-max" in _model_values(receipt)
    finally:
        await server.close()


async def test_api_switch_refreshes_the_listing(tmp_path, monkeypatch):
    calls = []

    async def fake(policy, uid, provider):
        calls.append(provider.api)
        return ("qwen4-max",)

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", fake)
    entry = {"url": "https://gw.test/v1", "key": "k1", "model": "qwen3.8-max"}
    server, sid, _ = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, {"default": entry}, "default"))
    try:
        receipt = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "api", "value": "chat"})
        assert "qwen4-max" in _model_values(receipt)
        assert calls == ["auto", "chat"]  # the wire is part of the identity: a switch refetches
    finally:
        await server.close()


async def test_slash_compact_requests_compaction(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    try:
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/compact"}]})
        assert server._sessions[sid].session.context_compact_requested is True
    finally:
        await server.close()


async def test_slash_reason_sets_effort(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    try:
        session = server._sessions[sid].session
        choices = session.policy.reasoning_choices(session.config.provider)
        assert choices
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": f"/reason {choices[-1]}"}]})
        assert session.config.provider.reasoning == choices[-1]
    finally:
        await server.close()


async def test_unknown_slash_command_reports_without_a_turn(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        result = await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/nope"}]})
        assert result == {"stopReason": "end_turn"}
        assert "Unknown command: /nope" in "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
    finally:
        await server.close()


_PNG_1X1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


async def test_initialize_advertises_image_prompt(tmp_path, monkeypatch):
    server, _ = await make_server(tmp_path, monkeypatch)
    try:
        caps = (await server.handle_request("initialize", {}))["agentCapabilities"]
        assert caps["promptCapabilities"]["image"] is True
    finally:
        await server.close()


async def test_image_prompt_stores_a_session_asset(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        server._sessions[sid].agent.model = FakeModel([([], "saw it")])
        prompt = [{"type": "text", "text": "what is this"}, {"type": "image", "data": _PNG_1X1, "mimeType": "image/png"}]
        result = await server.handle_request("session/prompt", {"sessionId": sid, "prompt": prompt})
        assert result == {"stopReason": "end_turn"}
        user = next(m for m in server._sessions[sid].session.messages if m.get("role") == "user")
        assert user.get("_images")
    finally:
        await server.close()


async def test_image_invalid_base64_is_invalid_params(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    try:
        with pytest.raises(Exception) as exc:
            await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "image", "data": "not base64!", "mimeType": "image/png"}]})
        assert exc.value.code == -32602
    finally:
        await server.close()


async def test_elicitation_accept_answers_ask(tmp_path, monkeypatch):
    conn = FakeConnection(outcome={"action": "accept", "content": {"q0": "Refactor"}})
    server, sid = await make_server(tmp_path, monkeypatch, conn, elicitation=True)
    try:
        assert "Ask" in {item["function"]["name"] for item in Tool.resolved_schemas(server._sessions[sid].session)}
        questions = [{"question": "Which?", "choices": ["Refactor", "Rewrite"]}]
        ask = ToolCall("ask-1", "Ask", [{"questions": questions}], payload={"questions": questions})
        server._sessions[sid].agent.model = FakeModel([([ask], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]})
        elicitation = next(p for m, p in conn.requests if m == "elicitation/create")
        assert elicitation["requestedSchema"]["properties"]["q0"]["enum"] == ["Refactor", "Rewrite"]
        assert any("Refactor" in str(m.get("content")) for m in server._sessions[sid].session.messages)
    finally:
        await server.close()


async def test_elicitation_decline_dismisses_ask(tmp_path, monkeypatch):
    conn = FakeConnection(outcome={"action": "decline"})
    server, sid = await make_server(tmp_path, monkeypatch, conn, elicitation=True)
    try:
        questions = [{"question": "Which?", "choices": ["Refactor", "Rewrite"]}]
        ask = ToolCall("ask-1", "Ask", [{"questions": questions}], payload={"questions": questions})
        server._sessions[sid].agent.model = FakeModel([([ask], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]})
        assert any("dismissed the question" in str(m.get("content")) for m in server._sessions[sid].session.messages)
    finally:
        await server.close()


async def test_mid_turn_prompt_steers_the_running_turn(tmp_path, monkeypatch):
    (tmp_path / "file.txt").write_text("contents")
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    started = asyncio.Event()
    release = asyncio.Event()

    class SteerModel(FakeModel):
        async def request(self, messages, tools=None, *, reason="normal"):
            self.calls += 1
            if self.calls == 1:
                started.set()
                await release.wait()
                call = ToolCall("read-1", "Read", [{"path": "file.txt", "ranges": [[1, 0]]}], payload={"path": "file.txt"})
                return {"role": "assistant", "content": ""}, [call], ""
            return {"role": "assistant", "content": "done"}, [], "done"

    try:
        server._sessions[sid].agent.model = SteerModel([([], "")])
        first = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]}))
        await asyncio.wait_for(started.wait(), 2)
        second = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "also this"}]}))
        await asyncio.sleep(0)  # let the steering prompt enqueue before the turn resumes
        release.set()
        assert await asyncio.wait_for(first, 5) == {"stopReason": "end_turn"}
        assert await asyncio.wait_for(second, 5) == {"stopReason": "end_turn"}
        assert any("also this" in str(m.get("content")) for m in server._sessions[sid].session.messages)
    finally:
        await server.close()


def pausable_model(started, release):
    class PausableModel(FakeModel):
        async def request(self, messages, tools=None, *, reason="normal"):
            self.calls += 1
            if self.calls == 1:
                started.set()
                await release.wait()
            return {"role": "assistant", "content": "done"}, [], "done"

    return PausableModel([([], "")])


async def test_steering_injects_into_the_running_turn(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    started, release = asyncio.Event(), asyncio.Event()
    try:
        model = pausable_model(started, release)
        server._sessions[sid].agent.model = model
        prompt = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]}))
        await asyncio.wait_for(started.wait(), 2)
        # The receipt arrives while the first phase is still paused: no waiting for the model.
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": "only last month"}], "_meta": {"steering": {"idleBehavior": "promptRequired"}}}
        assert await asyncio.wait_for(server.handle_request("_session/steering", params), 2) == {"outcome": "injected"}
        queued = server._sessions[sid].session.pending_user_inputs
        assert [item.text for item in queued] == ["only last month"]
        assert not queued[0].commands
        release.set()
        assert await asyncio.wait_for(prompt, 5) == {"stopReason": "end_turn"}
        assert model.calls == 2  # one turn: the steered text rode its second round
        assert any("only last month" in str(m.get("content")) for m in server._sessions[sid].session.messages)
    finally:
        release.set()
        await server.close()


async def test_steering_on_an_idle_or_ended_turn_requires_a_prompt(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        model = FakeModel([([], "hello")])
        server._sessions[sid].agent.model = model
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": "leftover"}]}
        expected = {"outcome": "promptRequired", "reason": "noRunningTurn"}
        assert await server.handle_request("_session/steering", params) == expected
        assert model.calls == 0
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]})
        assert await server.handle_request("_session/steering", params) == expected
        assert model.calls == 1  # the ended turn was not restarted
        assert server._sessions[sid].session.pending_user_inputs == []
        assert not any("leftover" in str(m.get("content")) for m in server._sessions[sid].session.messages)
    finally:
        await server.close()


async def test_steering_during_cancellation_requires_a_prompt(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    started = asyncio.Event()

    class SlowModel(FakeModel):
        async def request(self, messages, tools=None, *, reason="normal"):
            started.set()
            await asyncio.sleep(30)

    try:
        server._sessions[sid].agent.model = SlowModel([([], "never")])
        turn = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]}))
        await asyncio.wait_for(started.wait(), 2)
        server.handle_notification("session/cancel", {"sessionId": sid})
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": "too late"}]}
        assert await server.handle_request("_session/steering", params) == {"outcome": "promptRequired", "reason": "noRunningTurn"}
        assert await asyncio.wait_for(turn, 5) == {"stopReason": "cancelled"}
        assert server._sessions[sid].session.pending_user_inputs == []
    finally:
        await server.close()


async def test_steering_does_not_resolve_a_pending_approval(tmp_path, monkeypatch):
    approval_seen, decide = asyncio.Event(), asyncio.Event()

    class BlockingConnection(FakeConnection):
        async def request(self, method, params):
            self.requests.append((method, params))
            approval_seen.set()
            await decide.wait()
            return self.outcome

    conn = BlockingConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        call = ToolCall("bash-1", "Bash", ["touch marker"], payload={"command": "touch marker"})
        server._sessions[sid].agent.model = FakeModel([([call], ""), ([], "done")])
        prompt = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "run"}]}))
        await asyncio.wait_for(approval_seen.wait(), 2)
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": "be careful"}]}
        assert await server.handle_request("_session/steering", params) == {"outcome": "injected"}
        await asyncio.sleep(0)
        assert not prompt.done()  # the approval still waits for its own decision
        statuses = [u["status"] for u in updates(conn, "tool_call_update") if u["toolCallId"] == "bash-1"]
        assert "completed" not in statuses
        decide.set()
        assert await asyncio.wait_for(prompt, 5) == {"stopReason": "end_turn"}
        statuses = [u["status"] for u in updates(conn, "tool_call_update") if u["toolCallId"] == "bash-1"]
        assert statuses[-1] == "completed"
    finally:
        decide.set()
        await server.close()


async def test_steering_slash_text_is_plain_input_not_a_command(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    started, release = asyncio.Event(), asyncio.Event()
    try:
        server._sessions[sid].agent.model = pausable_model(started, release)
        prompt = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]}))
        await asyncio.wait_for(started.wait(), 2)
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": "/status"}]}
        assert await server.handle_request("_session/steering", params) == {"outcome": "injected"}
        release.set()
        assert await asyncio.wait_for(prompt, 5) == {"stopReason": "end_turn"}
        chunks = "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
        assert "provider:" not in chunks  # /status never ran as a command
        assert any(m.get("role") == "user" and "/status" in str(m.get("content")) for m in server._sessions[sid].session.messages)
    finally:
        release.set()
        await server.close()


async def test_steering_rejects_invalid_requests(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    try:
        cases = [
            ({"sessionId": "nope", "prompt": [{"type": "text", "text": "x"}]}, "Unknown session"),
            ({"sessionId": sid, "prompt": [{"type": "text", "text": "  "}]}, "non-empty"),
            ({"sessionId": sid, "prompt": []}, "single text"),
            ({"sessionId": sid, "prompt": [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}, "single text"),
            ({"sessionId": sid, "prompt": [{"type": "image", "data": "eA=="}]}, "Unsupported steering content block"),
            ({"sessionId": sid, "prompt": [{"type": "text", "text": "x"}], "_meta": {"steering": {"idleBehavior": "queue"}}}, "idleBehavior"),
            ({"sessionId": sid, "prompt": [{"type": "text", "text": "x"}], "_meta": "oops"}, "_meta must be an object"),
            ({"sessionId": sid, "prompt": [{"type": "text", "text": "x"}], "_meta": {"steering": True}}, "_meta.steering must be an object"),
            ({"sessionId": sid, "prompt": [{"type": "text", "text": "x"}], "_meta": {"steering": ["x"]}}, "_meta.steering must be an object"),
        ]
        for params, message in cases:
            with pytest.raises(RpcError) as exc:
                await server.handle_request("_session/steering", params)
            assert exc.value.code == -32602
            assert message in exc.value.message
        assert server._sessions[sid].session.pending_user_inputs == []
    finally:
        await server.close()


@pytest.mark.parametrize("marker", ["\ufffc", "\ufffb"])
async def test_steering_rejects_stray_attachment_markers(tmp_path, monkeypatch, marker):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    started, release = asyncio.Event(), asyncio.Event()
    try:
        server._sessions[sid].agent.model = pausable_model(started, release)
        prompt = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]}))
        await asyncio.wait_for(started.wait(), 2)
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": f"look {marker} here"}]}
        with pytest.raises(RpcError) as exc:
            await server.handle_request("_session/steering", params)
        assert exc.value.code == -32602
        assert server._sessions[sid].session.pending_user_inputs == []
        release.set()
        assert await asyncio.wait_for(prompt, 5) == {"stopReason": "end_turn"}  # the turn stays healthy
    finally:
        release.set()
        await server.close()


async def test_steering_note_is_dropped_when_the_turn_is_cancelled(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    started = asyncio.Event()

    class SlowModel(FakeModel):
        async def request(self, messages, tools=None, *, reason="normal"):
            self.calls += 1
            started.set()
            await asyncio.sleep(30)

    try:
        server._sessions[sid].agent.model = SlowModel([([], "never")])
        turn = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]}))
        await asyncio.wait_for(started.wait(), 2)
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": "stale note"}]}
        assert await server.handle_request("_session/steering", params) == {"outcome": "injected"}
        server.handle_notification("session/cancel", {"sessionId": sid})
        assert await asyncio.wait_for(turn, 5) == {"stopReason": "cancelled"}
        assert server._sessions[sid].session.pending_user_inputs == []
        model = FakeModel([([], "ok")])
        server._sessions[sid].agent.model = model
        assert await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "unrelated"}]}) == {"stopReason": "end_turn"}
        assert model.calls == 1  # the note never rode the next prompt as a live follow-up
        assert not any("stale note" in str(m.get("content")) for m in server._sessions[sid].session.messages)
    finally:
        await server.close()


async def test_steering_note_is_dropped_when_the_turn_fails(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    started, release = asyncio.Event(), asyncio.Event()

    class FailingModel(FakeModel):
        async def request(self, messages, tools=None, *, reason="normal"):
            started.set()
            await release.wait()
            raise RuntimeError("boom")

    try:
        server._sessions[sid].agent.model = FailingModel([([], "never")])
        turn = asyncio.ensure_future(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]}))
        await asyncio.wait_for(started.wait(), 2)
        params = {"sessionId": sid, "prompt": [{"type": "text", "text": "stale note"}]}
        assert await server.handle_request("_session/steering", params) == {"outcome": "injected"}
        release.set()
        with pytest.raises(RpcError) as exc:
            await asyncio.wait_for(turn, 5)
        assert exc.value.code == -32603
        assert server._sessions[sid].session.pending_user_inputs == []
    finally:
        release.set()
        await server.close()


async def test_resume_drops_persisted_steering_notes_but_keeps_queued_prompts(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    try:
        session = server._sessions[sid].session
        session.enqueue_user_input("stale note", steering=True)
        session.enqueue_user_input("held prompt")
        await session.save_snapshot()
        await server.handle_request("session/close", {"sessionId": sid})
        await server.handle_request("session/resume", {"sessionId": sid, "cwd": str(tmp_path)})
        restored = server._sessions[sid].session.pending_user_inputs
        assert [item.text for item in restored] == ["held prompt"]
        assert not restored[0].steering
    finally:
        await server.close()


async def test_turn_emits_usage_update(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        server._sessions[sid].agent.model = FakeModel([([], "hello")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]})
        usage = updates(conn, "usage_update")
        assert usage and usage[-1]["size"] > 0 and usage[-1]["used"] >= 0
    finally:
        await server.close()


async def test_note_emits_plan_update(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        plan = [{"status": "doing", "text": "inspect"}, {"status": "todo", "text": "implement"}]
        note = ToolCall("note-1", "Note", [{"replace_plan": plan}], payload={"replace_plan": plan})
        server._sessions[sid].agent.model = FakeModel([([note], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "plan it"}]})
        plans = updates(conn, "plan")
        assert plans
        entries = plans[-1]["entries"]
        assert entries[0] == {"content": "inspect", "status": "in_progress", "priority": "medium"}
        assert entries[1]["status"] == "pending"
    finally:
        await server.close()


async def test_set_config_option_api_and_provider(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        result = await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "api", "value": "chat"})
        assert server._sessions[sid].session.config.provider.api == "chat"
        assert {"model", "provider", "reasoning", "api"} <= {o["id"] for o in result["configOptions"]}
        with pytest.raises(Exception) as exc:
            await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "nope"})
        assert exc.value.code == -32602
    finally:
        await server.close()


async def test_slash_status_and_toggles(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/status"}]})
        assert "model:" in "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/yolo"}]})
        assert server._sessions[sid].session.settings.yolo is True
        assert updates(conn, "current_mode_update")[-1]["currentModeId"] == "yolo"
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/strict"}]})
        assert server._sessions[sid].session.config.provider.strict_tools is True
    finally:
        await server.close()


async def test_name_command_sets_title_and_emits_info(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/name my-session"}]})
        assert server._sessions[sid].session.name == "my-session"
        info = updates(conn, "session_info_update")
        assert info and info[-1]["title"] == "my-session"
    finally:
        await server.close()


async def test_language_set_ps_commands(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/language zh"}]})
        assert server._sessions[sid].session.settings.language == "zh"
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/set runtime.reactions off"}]})
        assert server._sessions[sid].session.settings.reactions is False
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/ps"}]})
        assert "No active jobs" in "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
    finally:
        await server.close()


async def test_allow_always_remembers_the_tool(tmp_path, monkeypatch):
    conn = FakeConnection(outcome={"outcome": {"outcome": "selected", "optionId": "allow_always"}})
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        b1 = ToolCall("bash-1", "Bash", ["touch a"], payload={"command": "touch a"})
        b2 = ToolCall("bash-2", "Bash", ["touch b"], payload={"command": "touch b"})
        server._sessions[sid].agent.model = FakeModel([([b1], ""), ([b2], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "run"}]})
        perms = [m for m, _ in conn.requests if m == "session/request_permission"]
        assert len(perms) == 1  # the second Bash skips the prompt via always-allow
        assert [u["status"] for u in updates(conn, "tool_call_update") if u["toolCallId"] == "bash-2"][-1] == "completed"
        session = server._sessions[sid].session
        hook = {"command": """echo '{"hookSpecificOutput":{"permissionDecision":"ask"}}'"""}
        session.shell_hooks = ShellHooks(HookCommand.parse_table({"PreToolUse": [{"matcher": "Bash", "hooks": [hook]}]}), session.cwd)
        forced = ToolCall("bash-3", "Bash", ["touch c"], payload={"command": "touch c"})
        server._sessions[sid].agent.model = FakeModel([([forced], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "run again"}]})
        requests = [params for method, params in conn.requests if method == "session/request_permission"]
        assert len(requests) == 2
        assert {option["kind"] for option in requests[-1]["options"]} == {"allow_once", "reject_once"}
        # The client repeated allow_always although it was not offered; the user's allow choice
        # is honored, but never remembered, so the hook forces a fresh prompt on the next call.
        assert (tmp_path / "c").exists()
        again = ToolCall("bash-4", "Bash", ["touch d"], payload={"command": "touch d"})
        server._sessions[sid].agent.model = FakeModel([([again], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "once more"}]})
        assert len([m for m, _ in conn.requests if m == "session/request_permission"]) == 3
    finally:
        await server.close()


async def test_compaction_update_requires_capability(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn, compaction=True)
    try:
        bridge = server._sessions[sid].bridge
        bridge._compaction_event(True, "")
        bridge._compaction_event(False, "")
        comps = updates(conn, "compaction_update")
        assert [c["status"] for c in comps] == ["in_progress", "completed"]
        assert comps[0]["compactionId"] == comps[1]["compactionId"]
    finally:
        await server.close()


async def test_compaction_silent_without_capability(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        server._sessions[sid].bridge._compaction_event(True, "")
        assert updates(conn, "compaction_update") == []
    finally:
        await server.close()


async def test_notice_uses_capability(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn, notices=True)
    try:
        server._sessions[sid].bridge._image_notice(ImageRouteNotice(reason="text-only route"))
        notices = updates(conn, "notice")
        assert notices and notices[-1]["severity"] == "info"
    finally:
        await server.close()


async def test_mcp_command_without_servers(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/mcp"}]})
        text = "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
        assert "MCP not configured" in text or "MCP" in text
    finally:
        await server.close()


async def test_readonly_report_commands(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        server._sessions[sid].session.config.provider.headers = {"X-Custom-Credential": "private-value"}
        for command in ("/config", "/skills", "/catalog"):
            await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": command}]})
        text = "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
        assert "X-Custom-Credential" in text and "private-value" not in text
        assert "provider.active:" in text
        assert "Skills" in text or "No skills installed" in text
        assert "catalog" in text
    finally:
        await server.close()


async def test_models_command_without_provider_url(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/models"}]})
        assert "No remote models discovered" in "".join(u["content"]["text"] for u in updates(conn, "agent_message_chunk"))
    finally:
        await server.close()


@pytest.mark.parametrize("exposed", [True, False])
async def test_subagent_spawn_announces_child(tmp_path, monkeypatch, exposed):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn, subagents=exposed)

    async def fake_request(self, messages, tools=None, *, reason="normal"):
        return {"role": "assistant", "content": "child done"}, [], "child done"

    monkeypatch.setattr("wizolt.model.client.ModelClient.request", fake_request)
    try:
        payload = {"action": "spawn", "name": "worker", "message": "do it"}
        spawn = ToolCall("sub-1", "Subagent", [payload], payload=payload)
        server._sessions[sid].agent.model = FakeModel([([spawn], ""), ([], "parent done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]})
        subs = updates(conn, "subagent_update")
        perm = next(params for method, params in conn.requests if method == "session/request_permission")
        assert {option["kind"] for option in perm["options"]} == {"allow_once", "reject_once"}
        group = server._sessions[sid].session.subagents
        child = next(entry for uid, entry in group.entries.items() if uid != sid)
        await group.wait([child.agent.session.uid])
        child_updates = [p for _, p in conn.notifications if p["sessionId"] == child.agent.session.uid]
        if not exposed:
            assert not subs and not child_updates
            return
        assert any(p["update"].get("content", {}).get("text") == "child done" for p in child_updates)
        assert subs and subs[0]["sessionId"] != sid
        assert subs[0]["title"] == "worker"
    finally:
        await server.close()


async def test_capabilities_advertise_delete_and_embedded(tmp_path, monkeypatch):
    server = AcpServer(FakeConnection())
    result = await server.handle_request("initialize", {})
    caps = result["agentCapabilities"]
    assert "delete" in caps["sessionCapabilities"]
    assert caps["promptCapabilities"]["embeddedContext"] is True


async def test_delete_session(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    try:
        server._sessions[sid].agent.model = FakeModel([([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "hi"}]})
        other = AcpServer(FakeConnection())
        with pytest.raises(RpcError) as busy:
            await other.handle_request("session/delete", {"sessionId": sid})
        assert busy.value.code == -32600
        log = next((tmp_path / "data").rglob(sid + ".jsonl"))
        family = [log.with_suffix(".history"), log.with_name(sid + ".a123456789abc.jsonl")]
        for path in family:
            path.touch()
        assets = log.with_suffix(".assets")
        assets.mkdir(exist_ok=True)
        (assets / "attachment").touch()
        with pytest.raises(RpcError):  # an open session cannot be deleted
            await server.handle_request("session/delete", {"sessionId": sid})
        await server.handle_request("session/close", {"sessionId": sid})
        assert await server.handle_request("session/delete", {"sessionId": sid}) == {}
        assert not any(path.exists() for path in [log, assets, *family])
        listing = await server.handle_request("session/list", {})
        assert all(s["sessionId"] != sid for s in listing["sessions"])
        with pytest.raises(RpcError):  # already gone
            await server.handle_request("session/delete", {"sessionId": sid})
    finally:
        await server.close()


async def test_resource_and_link_prompts(tmp_path, monkeypatch):
    conn = FakeConnection()
    server, sid = await make_server(tmp_path, monkeypatch, conn)
    png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    try:
        server._sessions[sid].agent.model = FakeModel([([], "ok")])
        blocks = [
            {"type": "resource", "resource": {"text": "embedded context", "uri": "file:///x.txt", "mimeType": "text/plain"}},
            {"type": "resource_link", "uri": "file:///y.txt", "name": "y"},
            {"type": "resource", "resource": {"blob": png, "uri": "file:///z.png", "mimeType": "image/png"}},
        ]
        result = await server.handle_request("session/prompt", {"sessionId": sid, "prompt": blocks})
        assert result["stopReason"] == "end_turn"
    finally:
        await server.close()


async def test_embedded_resource_cannot_invoke_a_command(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    try:
        entry = server._sessions[sid]
        entry.agent.model = FakeModel([([], "ok")])
        await server.handle_request(
            "session/prompt", {"sessionId": sid, "prompt": [{"type": "resource", "resource": {"uri": "file:///sample", "text": "/yolo"}}]}
        )
        assert entry.agent.model.calls == 1
        assert not entry.session.settings.yolo
    finally:
        await server.close()


@pytest.mark.parametrize("capabilities", [{}, {"elicitation": {"url": {}}}])
async def test_without_forms_ask_is_hidden_and_stale_calls_do_not_prompt(tmp_path, monkeypatch, capabilities):
    conn = FakeConnection()
    server, _ = await make_server(tmp_path, monkeypatch, conn)
    try:
        await server.handle_request("initialize", {"clientCapabilities": capabilities})
        sid = (await server.handle_request("session/new", {"cwd": str(tmp_path)}))["sessionId"]
        questions = [{"question": "Which?"}]
        ask = ToolCall("ask", "Ask", [{"questions": questions}], payload={"questions": questions})
        entry = server._sessions[sid]
        entry.agent.model = FakeModel([([ask], ""), ([], "done")])
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]})
        assert not conn.requests
        assert "Ask" not in {item["function"]["name"] for item in Tool.resolved_schemas(entry.session)}
        assert not any("dismissed the question" in str(m.get("content")) for m in entry.session.messages)
    finally:
        await server.close()


async def test_cancel_while_image_is_being_admitted(tmp_path, monkeypatch):
    server, sid = await make_server(tmp_path, monkeypatch)
    started = asyncio.Event()

    async def wait_for_asset(*args):
        started.set()
        await asyncio.Event().wait()

    entry = server._sessions[sid]
    entry.agent.model = FakeModel([([], "unreachable")])
    monkeypatch.setattr(entry.session.images, "load", wait_for_asset)
    try:
        pending = asyncio.create_task(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "image", "data": _PNG_1X1}]}))
        await asyncio.wait_for(started.wait(), 2)
        server.handle_notification("session/cancel", {"sessionId": sid})
        assert await asyncio.wait_for(pending, 2) == {"stopReason": "cancelled"}
        assert entry.agent.model.calls == 0
    finally:
        await server.close()


async def test_model_listing_cache_respects_session_header_templates(tmp_path, monkeypatch):
    async def listing(policy, uid, provider):
        return (f"model-{uid}",)

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", listing)
    entry = {"url": "https://gw.test/v1", "key": "k1", "model": "base", "headers": {"x-scope": "{session_id}"}}
    server, sid, first = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, {"default": entry}, "default"))
    try:
        second = await server.handle_request("session/new", {"cwd": str(tmp_path)})
        assert _model_values(first) == [f"model-{sid}", "base"]
        assert _model_values(second) == [f"model-{second['sessionId']}", "base"]
    finally:
        await server.close()


async def test_successful_empty_model_refresh_removes_old_models(tmp_path, monkeypatch):
    pages = iter([("retired",), ()])

    async def listing(policy, uid, provider):
        return next(pages)

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", listing)
    entry = {"url": "https://gw.test/v1", "key": "k1", "model": "base"}
    conn = FakeConnection()
    server, sid, first = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, {"default": entry}, "default"), conn)
    try:
        assert _model_values(first) == ["retired", "base"]
        await server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/models"}]})
        assert _model_values(updates(conn, "config_option_update")[-1]) == ["base"]
        assert _model_values(await server.handle_request("session/new", {"cwd": str(tmp_path)})) == ["base"]
    finally:
        await server.close()


async def test_models_command_discards_a_late_reply_after_switch(tmp_path, monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()

    refreshing = False

    async def listing(policy, uid, provider):
        if provider.key == "alpha" and refreshing:
            entered.set()
            await release.wait()
            return ("retired-alpha",)
        return (provider.key,)

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", listing)
    entries = {name: {"url": "https://gw.test/v1", "key": name, "model": name} for name in ("alpha", "beta")}
    conn = FakeConnection()
    server, sid, _ = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, entries, "alpha"), conn)
    slow = None
    try:
        refreshing = True
        slow = asyncio.create_task(server.handle_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "/models"}]}))
        await entered.wait()
        await server.handle_request("session/set_config_option", {"sessionId": sid, "configId": "provider", "value": "beta"})
        release.set()
        await slow
        output = "".join(update["content"]["text"] for update in updates(conn, "agent_message_chunk"))
        assert "Provider changed" in output and "retired-alpha" not in output
    finally:
        release.set()
        if slow is not None:
            await asyncio.gather(slow, return_exceptions=True)
        await server.close()


async def test_slow_model_listing_has_a_total_deadline(tmp_path, monkeypatch):
    cancelled = asyncio.Event()

    async def stalled(policy, uid, provider):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr("wizolt.ui.acp.server.discover_models", stalled)
    entry = {"url": "https://gw.test/v1", "key": "k1", "model": "base", "timeout": 1}
    async with asyncio.timeout(5):
        server, _, first = await _provider_server(tmp_path, monkeypatch, _providers_data(tmp_path, {"default": entry}, "default"))
    try:
        assert cancelled.is_set()
        assert _model_values(first) == ["base"]
    finally:
        await server.close()
