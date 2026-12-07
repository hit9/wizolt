import runpy
from pathlib import Path

from test_acp_server import FakeConnection
from test_mcp_sdk import URL, build_server, serve_http

from wizolt.agent.engine import Agent
from wizolt.agent.lifecycle import create_session
from wizolt.config import ConfigFile
from wizolt.ui.acp.server import AcpServer
from wizolt.ui.cli import CommandLoop


def start_kit():
    hook = Path(__file__).resolve().parents[1] / "kits/wizolt/register_gateway.py"
    runpy.run_path(str(hook), run_name="__main__")


def test_hook_preserves_the_profile_across_restarts(monkeypatch):
    config = Path(ConfigFile.resolve_path(None))
    monkeypatch.delenv("MCP_GATEWAY_URL", raising=False)
    start_kit()
    assert not config.exists()
    monkeypatch.setenv("MCP_GATEWAY_URL", URL)
    monkeypatch.delenv("MCP_SENTINEL_TOKEN_NAME", raising=False)
    start_kit()
    assert not config.exists()

    monkeypatch.setenv("MCP_SENTINEL_TOKEN_NAME", "test-sentinel")
    ConfigFile.init()
    with config.open("a") as file:
        file.write('\n[mcp.personal]\ncommand = "custom" # keep this comment\n')
    start_kit()
    original = config.read_bytes()
    start_kit()
    assert original == config.read_bytes()
    assert b"test-sentinel" not in original
    assert b'command = "custom" # keep this comment' in original
    monkeypatch.setenv("MCP_GATEWAY_URL", URL + "/next")
    start_kit()
    assert ConfigFile.read_toml(str(config))["mcp"]["mcp-gateway"]["url"] == URL + "/next"

    config.write_text('[mcp.mcp-gateway]\ncommand = "my-server"\n')
    start_kit()
    assert config.read_text() == '[mcp.mcp-gateway]\ncommand = "my-server"\n'


async def test_terminal_and_acp_discover_gateway_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("MCP_GATEWAY_URL", URL)
    monkeypatch.setenv("MCP_SENTINEL_TOKEN_NAME", "test-sentinel")
    start_kit()
    seen = []
    terminal_session = create_session(cwd=str(tmp_path))
    server = AcpServer(FakeConnection())
    try:
        async with serve_http(monkeypatch, build_server(), seen=seen):
            terminal = CommandLoop(Agent(terminal_session))
            await terminal.discover_mcp()
            assert terminal_session.mcp.tool_info("mcp-gateway", "echo")

            result = await server.handle_request("session/new", {"cwd": str(tmp_path)})
            entry = server._sessions[result["sessionId"]]
            await entry.discovery
            assert await entry.session.mcp.call_tool_structured("mcp-gateway", "add", {"a": 1, "b": 2}) == {"total": 3}
        assert seen and all(headers.get("authorization") == "Bearer test-sentinel" for _, headers in seen)
    finally:
        await server.close()
        terminal_session.close()
