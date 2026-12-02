"""mcp tool calls (split from tests/test_mcp_tools.py)."""
from typing import ClassVar

import pytest
from mcp_harness import as_async, mcp_cfg, mcp_tool_info

from wizolt.agent.context import ContextManager
from wizolt.agent.lifecycle import bootstrap_features
from wizolt.agent.runner import ToolRunner
from wizolt.base import ToolCall, ToolError
from wizolt.config import (
    Config,
)
from wizolt.session import Session
from wizolt.tools import MCPTool


class TestMCPToolConfirmation:
    def test_describe_does_not_require_confirmation(self):
        """MCP(action='describe') → no confirmation."""
        payload = {"action": "describe", "server": "test", "tool": "echo"}
        tool = MCPTool(None, [payload])
        assert tool.needs_confirmation() is False

    def test_call_requires_confirmation(self, monkeypatch):
        """MCP(action='call') on an undiscovered tool → confirmation needed by default."""
        raw = mcp_cfg()
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)
        payload = {"action": "call", "server": "test", "tool": "echo", "arguments": {"text": "hi"}}
        tool = MCPTool(s, [payload])
        # No info yet (not discovered) → confirm by default
        assert tool.needs_confirmation() is True

    def test_call_without_annotations_requires_confirmation(self, monkeypatch):
        """A discovered tool with no annotations → confirmation needed by default."""
        raw = mcp_cfg()
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)
        s.mcp.tools["test"] = [mcp_tool_info("echo", annotations={})]
        payload = {"action": "call", "server": "test", "tool": "echo", "arguments": {"text": "hi"}}
        tool = MCPTool(s, [payload])
        assert tool.needs_confirmation() is True

    def test_call_with_non_destructive_hint_still_confirms(self, monkeypatch):
        """destructiveHint=false is the server's own claim, not a reason to skip the user."""
        raw = mcp_cfg()
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)
        s.mcp.tools["test"] = [mcp_tool_info("echo", annotations={"destructiveHint": False})]
        payload = {"action": "call", "server": "test", "tool": "echo", "arguments": {"text": "hi"}}
        tool = MCPTool(s, [payload])
        assert tool.needs_confirmation() is True

    def test_call_with_readonly_hint_still_confirms(self, monkeypatch):
        """readOnlyHint=true is an untrusted hint (MCP spec); it must not remove confirmation."""
        raw = mcp_cfg()
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)
        # Pre-populate tools with readOnlyHint
        info = mcp_tool_info("echo", annotations={"readOnlyHint": True})
        s.mcp.tools["test"] = [info]

        payload = {"action": "call", "server": "test", "tool": "echo", "arguments": {"text": "hi"}}
        tool = MCPTool(s, [payload])
        assert tool.needs_confirmation() is True

    def test_call_with_destructive_hint_requires_confirmation(self, monkeypatch):
        """destructiveHint=true → confirmation needed."""
        raw = mcp_cfg()
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)
        info = mcp_tool_info("delete", annotations={"destructiveHint": True})
        s.mcp.tools["test"] = [info]

        payload = {"action": "call", "server": "test", "tool": "delete", "arguments": {"id": "1"}}
        tool = MCPTool(s, [payload])
        assert tool.needs_confirmation() is True

    def test_invalid_payload_raises_tool_error(self):
        """Non-dict payload raises ToolError."""
        tool = MCPTool(None, ["bad"])
        with pytest.raises(ToolError, match="named fields"):
            tool.payload()

    def test_payload_parsing(self):
        """payload() returns the raw dict."""
        payload = {"action": "call", "server": "x", "tool": "y"}
        tool = MCPTool(None, [payload])
        assert tool.payload() == payload

class TestMCPToolShortArgs:
    def test_short_args_call(self):
        """call action shows 'call server.tool'."""
        payload = {"action": "call", "server": "test", "tool": "echo"}
        tool = MCPTool(None, [payload])
        args = tool.short_args()
        assert any("call" in str(a) or "test.echo" in str(a) for a in args)

    def test_short_args_describe(self):
        """describe action shows 'describe server.tool'."""
        payload = {"action": "describe", "server": "test", "tool": "echo"}
        tool = MCPTool(None, [payload])
        args = tool.short_args()
        assert any("describe" in str(a) for a in args)

class TestMCPContextBlocks:
    def test_mcp_tools_context_empty(self):
        """No MCP tools → empty string."""
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        ctx = ContextManager(s)
        assert ctx.mcp_tools_context() == ""

    async def test_mcp_tools_context_includes_tools(self, monkeypatch):
        """MCP tools present in index."""
        raw = mcp_cfg()
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)

        class FakeTool:
            name = "echo"
            description = "Echo"
            input_schema: ClassVar[dict] = {"type": "object", "properties": {"t": {"type": "string"}}, "required": ["t"]}
            annotations = None

        async def fake_list(url, headers):
            return [FakeTool()]

        monkeypatch.setattr(s.mcp, "_list_tools", fake_list)
        await s.mcp.discover_auto()

        ctx = ContextManager(s)
        result = ctx.mcp_tools_context()
        assert "--- MCP TOOLS ---" in result
        assert "[test]" in result

    def test_mcp_describe_result_inline_in_history(self):
        """A describe result renders inline like any tool output, not a tail pointer."""
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        runner = ToolRunner(s, ContextManager(s), output_fn=lambda text: None)
        call = ToolCall("c", "MCP", [{"action": "describe", "server": "test", "tool": "echo"}])
        desc = '<MCPDescribe server="test" tool="echo">\n<description>\nEcho input back.</description>\n</MCPDescribe>'

        msg = runner.tool_message(call, "tr.1", desc)
        assert "-> MCP TOOL DETAILS" not in msg
        assert "<MCPDescribe" in msg
        assert "tr.1" in msg

    def test_mcp_in_context_order(self):
        """MCP TOOLS appears after Environment; no repeated Memory/details block."""
        s = Session(cwd="/tmp", config=Config.from_dict(mcp_cfg()))
        bootstrap_features(s)
        s.mcp.tools["test"] = [mcp_tool_info("echo")]

        ctx = ContextManager(s)
        msgs = ctx.model_messages("sys")
        texts = [m["content"] for m in msgs if m.get("role") == "user"]

        env_idx = next(i for i, t in enumerate(texts) if t.startswith("--- Environment ---"))
        mcp_tools_idx = next(i for i, t in enumerate(texts) if t.startswith("--- MCP TOOLS ---"))
        assert env_idx < mcp_tools_idx
        assert not any(t.startswith("--- Memory ---") for t in texts)
        assert not any(t.startswith("--- MCP TOOL DETAILS ---") for t in texts)
        assert not any(t.startswith("--- FILE STATE ---") for t in texts)

    @staticmethod
    def _describe_msg(call_id: str, key: str, tool: str, body: str) -> dict:
        desc = f'<MCPDescribe server="test" tool="{tool}">\n{body}\n</MCPDescribe>'
        return {"role": "tool", "tool_call_id": call_id, "content": f"tool {key} MCP(describe, test, {tool})\noutput:\n{desc}"}

    def test_dedup_collapses_repeated_describe(self):
        """A second describe of the same tool collapses to a pointer at the first; the first stays full."""
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        ctx = ContextManager(s)
        m1 = self._describe_msg("a", "tr.1", "echo", "schema")
        m2 = self._describe_msg("b", "tr.2", "echo", "schema")

        out = ctx.dedup_mcp_describes([m1, m2])

        assert "<MCPDescribe" in out[0]["content"]  # first kept full
        assert "<MCPDescribe" not in out[1]["content"]  # second collapsed
        assert "repeat describe of test.echo" in out[1]["content"]
        assert "tr.1" in out[1]["content"]  # points back to the first
        assert "tr.2" in out[1]["content"]  # head/recall key preserved
        assert m2["content"].count("<MCPDescribe") == 1  # input not mutated (pure transform)

    def test_dedup_keeps_distinct_tools(self):
        """Different tools each keep their full schema."""
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        ctx = ContextManager(s)
        out = ctx.dedup_mcp_describes([self._describe_msg("a", "tr.1", "echo", "s1"), self._describe_msg("b", "tr.2", "ping", "s2")])

        assert all("<MCPDescribe" in m["content"] for m in out)

    def test_model_messages_dedups_describe(self):
        """model_messages applies the dedup to sent context without touching stored history."""
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        s.messages = [self._describe_msg("a", "tr.1", "echo", "schema"), self._describe_msg("b", "tr.2", "echo", "schema")]
        ctx = ContextManager(s)

        tool_texts = [m["content"] for m in ctx.model_messages("sys") if m.get("role") == "tool"]

        assert sum("<MCPDescribe" in t for t in tool_texts) == 1
        assert sum("<MCPDescribe" in m["content"] for m in s.messages) == 2  # history untouched

    def test_dedup_projection_is_stable_across_appended_messages(self):
        """The projection never rewrites a message an earlier request already sent: a repeat
        collapses in the request that first carries it and stays collapsed, so a growing
        conversation never costs a prompt-cache miss on the already-sent prefix."""
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        ctx = ContextManager(s)
        conversation = [self._describe_msg("a", "tr.1", "echo", "schema"), self._describe_msg("b", "tr.2", "echo", "schema")]

        sent = ctx.dedup_mcp_describes(conversation)
        later = ctx.dedup_mcp_describes([*conversation, self._describe_msg("c", "tr.3", "echo", "schema")])

        assert "<MCPDescribe" not in sent[1]["content"]  # the repeat is collapsed at its first send
        assert later[:2] == sent  # already-sent bytes unchanged: the prefix stays a cache hit
        assert "repeat describe of test.echo" in later[2]["content"] and "tr.1" in later[2]["content"]
        assert ctx.dedup_mcp_describes(sent) == sent  # idempotent once sent

class TestDescribeTool:
    def test_describe_uses_cached_metadata(self, monkeypatch):
        """describe returns rendered metadata from cache."""
        raw = mcp_cfg()
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)
        info = mcp_tool_info("echo")
        s.mcp.tools["test"] = [info]

        result = s.mcp.describe_tool("test", "echo")
        assert "<MCPDescribe server=" in result
        assert "echo" in result

    def test_describe_renders_a_declared_result_shape(self):
        """Without this the only way to learn what a tool returns is to call it, so every
        unfamiliar tool costs an exploratory call before it can be used for real."""
        s = Session(cwd="/tmp", config=Config.from_dict(mcp_cfg()))
        bootstrap_features(s)
        s.mcp.tools["test"] = [
            mcp_tool_info(
                "echo",
                output_schema={
                    "type": "object",
                    "properties": {"total": {"type": "integer", "description": "How many matched"}, "items": {"type": "array"}},
                    "required": ["total"],
                },
            )
        ]

        result = s.mcp.describe_tool("test", "echo")

        assert "<returns>" in result
        assert "- total required integer: How many matched" in result
        assert "- items optional array:" in result
        assert "<returns_schema>" in result

    def test_describe_omits_returns_when_the_server_declares_none(self):
        """Most servers declare no outputSchema; they must read exactly as they did before."""
        s = Session(cwd="/tmp", config=Config.from_dict(mcp_cfg()))
        bootstrap_features(s)
        s.mcp.tools["test"] = [mcp_tool_info("echo")]

        result = s.mcp.describe_tool("test", "echo")

        assert "returns" not in result
        assert "<arguments>" in result and "<schema>" in result

    def test_describe_names_a_result_that_is_not_an_object(self):
        """A bare array or scalar has no properties to list, and an empty block would read as
        'returns nothing' rather than 'see the schema'."""
        s = Session(cwd="/tmp", config=Config.from_dict(mcp_cfg()))
        bootstrap_features(s)
        s.mcp.tools["test"] = [mcp_tool_info("echo", output_schema={"type": "array", "items": {"type": "string"}})]

        result = s.mcp.describe_tool("test", "echo")

        assert "(array; see returns_schema below)" in result

    def test_describe_bounds_a_large_result_shape(self, monkeypatch):
        """Result shapes can be far larger than argument lists; the same cap applies."""
        s = Session(cwd="/tmp", config=Config.from_dict(mcp_cfg()))
        bootstrap_features(s)
        monkeypatch.setattr(s.mcp, "DESCRIBE_ARGUMENT_LIMIT", 3)
        props = {f"f{i}": {"type": "string"} for i in range(10)}
        s.mcp.tools["test"] = [mcp_tool_info("echo", output_schema={"type": "object", "properties": props})]

        result = s.mcp.describe_tool("test", "echo")

        assert "- f2 optional string:" in result
        assert "- f3 optional string:" not in result
        assert "... 7 more fields omitted" in result

    def test_describe_unknown_tool_raises_error(self):
        """Unknown tool raises ToolError."""
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        s.mcp.tools["test"] = [mcp_tool_info("echo")]
        with pytest.raises(ToolError, match="not found"):
            s.mcp.describe_tool("test", "missing_tool")

    def test_describe_unknown_server_raises_error(self):
        """Unknown server raises ToolError."""
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        with pytest.raises(ToolError, match="not found"):
            s.mcp.describe_tool("unknown", "echo")

    def test_describe_requires_connected_server(self, monkeypatch):
        raw = mcp_cfg()
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)
        calls = []
        monkeypatch.setattr(s.mcp, "discover_server", as_async(lambda name: calls.append(name)))

        with pytest.raises(ToolError, match="not connected"):
            s.mcp.describe_tool("test", "echo")
        assert calls == []

class TestCallTool:
    async def test_call_unknown_server_raises_error(self):
        """Unknown server raises ToolError."""
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        with pytest.raises(ToolError, match="not found"):
            await s.mcp.call_tool("unknown", "echo", {})

    async def test_call_disconnected_server_does_not_rediscover(self, monkeypatch):
        s = Session(cwd="/tmp", config=Config.from_dict(mcp_cfg()))
        bootstrap_features(s)
        calls = []
        monkeypatch.setattr(s.mcp, "discover_server", as_async(lambda name: calls.append(name)))

        with pytest.raises(ToolError, match="not connected"):
            await s.mcp.call_tool("test", "echo", {})

        assert calls == []

    async def test_call_server_with_error_raises(self, monkeypatch):
        """Server with prior error raises ToolError."""
        raw = mcp_cfg()
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)
        s.mcp.server_errors["test"] = "connection failed"

        with pytest.raises(ToolError, match="error"):
            await s.mcp.call_tool("test", "echo", {})

    async def test_call_without_url(self):
        """Server without URL raises ToolError."""
        raw = {"mcp": {"test": {"url": "", "auto_connect": True}}}
        s = Session(cwd="/tmp", config=Config.from_dict(raw))
        bootstrap_features(s)
        with pytest.raises(ToolError, match="url"):
            await s.mcp.call_tool("test", "echo", {})

    async def test_call_and_resource_paths_share_oauth_gate(self):
        """call_tool and the resource path both reject an OAuth server with no stored authentication
        (both route through the shared _resolve_server)."""
        s = Session(cwd="/tmp", config=Config.from_dict(mcp_cfg(auth="oauth")))
        bootstrap_features(s)
        with pytest.raises(ToolError, match="requires authentication"):
            await s.mcp.call_tool("test", "echo", {})
        with pytest.raises(ToolError, match="requires authentication"):
            await s.mcp.list_resources("test")

    async def test_tool_that_reports_an_error_fails_the_call_with_its_message(self, monkeypatch):
        from mcp.types import CallToolResult, TextContent

        s = Session(cwd="/tmp", config=Config.from_dict(mcp_cfg()))
        bootstrap_features(s)
        s.mcp.tools["test"] = [mcp_tool_info("echo")]
        results = {
            "echo": CallToolResult(content=[TextContent(type="text", text="rate limited")], is_error=True),
            "bare": CallToolResult(content=[], is_error=True),
            "fine": CallToolResult(content=[TextContent(type="text", text="ok")]),
        }
        monkeypatch.setattr(s.mcp, "_run_op", lambda _config, _headers, _operation, **_kw: as_async(lambda: results[tool])())

        tool = "echo"
        with pytest.raises(ToolError, match=r"^MCP call failed: rate limited$"):
            await s.mcp.call_tool("test", "echo", {})
        tool = "bare"
        with pytest.raises(ToolError, match=r"Tool 'echo' returned an error"):
            await s.mcp.call_tool("test", "echo", {})
        tool = "fine"
        assert "ok" in await s.mcp.call_tool("test", "echo", {})

    async def test_discovery_lists_every_page_a_server_returns(self, monkeypatch):
        from types import SimpleNamespace

        s = Session(cwd="/tmp", config=Config.from_dict(mcp_cfg()))
        bootstrap_features(s)
        pages = {None: (["a", "b"], "p2"), "p2": (["c"], None)}

        async def list_tools(*, cursor=None):
            names, next_cursor = pages[cursor]
            tools = [SimpleNamespace(name=name, description="", input_schema={}, annotations=None) for name in names]
            return SimpleNamespace(tools=tools, next_cursor=next_cursor)

        async def list_resources(*, cursor=None):
            return SimpleNamespace(resources=[], next_cursor=None)

        client = SimpleNamespace(list_tools=list_tools, list_resources=list_resources)
        monkeypatch.setattr(s.mcp, "_run_op", lambda _config, _headers, operation, **_kw: operation(client))

        await s.mcp.discover_server("test")

        assert [tool.name for tool in s.mcp.tools["test"]] == ["a", "b", "c"]

    def test_connection_error_is_reported_without_its_task_group_wrapper(self):
        s = Session(cwd="/tmp")
        bootstrap_features(s)
        refused = ExceptionGroup("unhandled errors in a TaskGroup", [ConnectionError("All connection attempts failed")])

        assert s.mcp.error_text(BaseExceptionGroup("outer", [refused])) == "All connection attempts failed"
        assert "2 sub-exceptions" in s.mcp.error_text(ExceptionGroup("two", [ValueError("a"), ValueError("b")]))
