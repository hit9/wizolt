"""MCPManager against real MCP servers built with the SDK, not stand-ins.

The other MCP tests fake the client's results, which cannot catch a disagreement with the SDK's own
objects: its models are snake_case in Python and camelCase on the wire, and a reader that guesses
the wrong one silently gets nothing. These run the manager's whole path -- client, transport,
result shapes -- against a server the SDK serves in-process, over stdio, or over HTTP through an
ASGI transport, so no test opens a network port except the OAuth loopback callback."""

import asyncio
import base64
import contextlib
import io
import json
import os
import secrets
import sys
import textwrap
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
import pytest
from mcp.server.auth.provider import AccessToken, AuthorizationCode, AuthorizationParams, RefreshToken
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as ServerToolError
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.types import ImageContent, ToolAnnotations
from pydantic import BaseModel

from wizolt.agent.lifecycle import bootstrap_features
from wizolt.base import ToolError
from wizolt.config import Config
from wizolt.mcp import MCPManager
from wizolt.session import Session
from wizolt.tools import MCPTool

URL = "http://127.0.0.1:8000/mcp"


class Total(BaseModel):
    total: int


@pytest.fixture(autouse=True)
async def no_unhandled_loop_errors():
    """Fail a test whose MCP traffic leaves something for the loop's exception handler.

    That is where a leaked async generator surfaces -- finalized on another task, releasing a lock
    it did not take -- and a task whose exception nobody retrieved. Neither fails a test by itself,
    and both reach the TUI as "Unhandled exception in event loop". Collecting garbage and letting
    the loop run finalizers makes them happen before the test ends rather than in a later one."""
    import gc

    loop = asyncio.get_running_loop()
    errors: list[str] = []
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: errors.append(f"{context.get('message')}: {context.get('exception')!r}"))
    try:
        yield
        for _ in range(3):
            gc.collect()
            await asyncio.sleep(0.01)
        assert errors == []
    finally:
        loop.set_exception_handler(previous)


@pytest.fixture(params=["modern", "legacy"])
def era(request) -> str:
    """Which protocol generation the fixture server speaks.

    The SDK's own server speaks the sessionless 2026-07-28 protocol, which the client prefers, so
    left alone every test would skip the `initialize` handshake -- the one nearly every deployed
    server still uses. A legacy server is one that does not know `server/discover`."""
    return request.param


def build_server(era: str = "modern", **kwargs) -> MCPServer:
    server = MCPServer("fixture", **kwargs)
    if era == "legacy":
        server._lowlevel_server._request_handlers.pop("server/discover")

    @server.tool(description="Echo text back.", annotations=ToolAnnotations(read_only_hint=True))
    def echo(text: str) -> str:
        return "echo: " + text

    @server.tool(description="Deletes everything.")
    def wipe() -> str:
        return "wiped"

    @server.tool(description="Adds two numbers.", annotations=ToolAnnotations(destructive_hint=False))
    def add(a: int, b: int) -> Total:
        return Total(total=a + b)

    @server.tool(description="Fails the way a tool reports failure.")
    def limited() -> str:
        raise ServerToolError("rate limited, retry in 5s")

    @server.tool(description="Returns a picture.")
    def picture() -> list[ImageContent]:
        return [ImageContent(type="image", data=base64.b64encode(b"png").decode(), mime_type="image/png")]

    @server.resource("docs://guide.md", description="How to call add.", mime_type="text/markdown")
    def guide() -> str:
        return "# add\nPass two integers."

    @server.resource("bin://logo.png", description="Logo", mime_type="image/png")
    def logo() -> bytes:
        return b"\x89PNG"

    return server


def session(tmp_path, servers: dict) -> Session:
    s = Session(cwd=str(tmp_path), config=Config.from_dict({"mcp": servers}))
    bootstrap_features(s)
    return s


# ---------------------------------------------------------------------------
# In-process: the SDK's client and result objects, no transport
# ---------------------------------------------------------------------------


@pytest.fixture
async def inproc(tmp_path, monkeypatch, era):
    """The manager against the fixture server: in-process for the modern protocol, and over HTTP
    for the legacy one, since the SDK's in-process connection skips version negotiation."""
    s = session(tmp_path, {"fixture": {"url": URL}})
    server = build_server(era)
    if era == "modern":
        monkeypatch.setattr(s.mcp, "_transport", lambda *_args: server)
        yield s
        return
    async with serve_http(monkeypatch, server):
        yield s


async def test_discovery_reads_the_sdks_tool_and_resource_models(inproc):
    assert await inproc.mcp.connect_server("fixture") == "MCP server connected: fixture; tools=5; resources=2"

    tools = {tool.name: tool for tool in inproc.mcp.tools["fixture"]}
    assert tools["echo"].input_schema["required"] == ["text"]
    assert tools["add"].output_schema["properties"]["total"]["type"] == "integer"
    assert tools["echo"].output_schema["properties"]  # a str result is wrapped as structured output
    assert {(res.uri, res.mime_type) for res in inproc.mcp.resources["fixture"]} == {
        ("docs://guide.md", "text/markdown"),
        ("bin://logo.png", "image/png"),
    }


async def test_annotations_parse_by_wire_names_but_never_remove_confirmation(inproc):
    """The SDK names the hints read_only_hint/destructive_hint; they parse by their wire names,
    but whatever they claim, every remote call asks the user (design/SECURITY_AUDIT.md S3)."""
    await inproc.mcp.connect_server("fixture")

    annotations = {tool.name: tool.annotations for tool in inproc.mcp.tools["fixture"]}
    assert annotations["echo"].get("readOnlyHint") is True
    assert annotations["add"].get("destructiveHint") is False
    for name in ("echo", "add", "wipe"):  # read-only, non-destructive, unannotated
        tool = MCPTool(inproc, [{"action": "call", "server": "fixture", "tool": name, "arguments": {}}])
        assert tool.needs_confirmation() is True


async def test_calls_return_text_structured_and_image_results(inproc):
    await inproc.mcp.connect_server("fixture")

    assert await inproc.mcp.call_tool("fixture", "echo", {"text": "hi"}) == '<MCPCall server="fixture" tool="echo">\necho: hi\n</MCPCall>'
    assert await inproc.mcp.call_tool_structured("fixture", "add", {"a": 2, "b": 3}) == {"total": 5}
    picture = await inproc.mcp.call_tool("fixture", "picture", {})
    assert '"mimeType": "image/png"' in picture and "mime_type" not in picture and "null" not in picture


async def test_a_failing_tool_fails_the_call_with_the_servers_message(inproc):
    await inproc.mcp.connect_server("fixture")

    with pytest.raises(ToolError, match=r"^MCP call failed: .*rate limited, retry in 5s$"):
        await inproc.mcp.call_tool("fixture", "limited", {})
    with pytest.raises(ToolError, match="MCP call failed: .*Unknown tool"):
        await inproc.mcp.call_tool("fixture", "missing", {})


async def test_a_failed_tool_call_keeps_the_whole_of_what_it_reported(tmp_path, monkeypatch):
    """An error result is the model's only clue to what went wrong and whether to retry. It used to
    be cut to the first text block -- or, with none, to a generic "returned an error" -- so a
    structured `retry_after` or a second line of detail never reached the model. fastmcp did the
    same; the SDK's plain result makes the rest available."""
    from mcp.types import CallToolResult, TextContent

    server = MCPServer("errors")

    @server.tool(description="Fails with structured detail only.")
    def throttled() -> CallToolResult:
        return CallToolResult(content=[], structured_content={"error": "rate limited", "retry_after": 5}, is_error=True)

    @server.tool(description="Fails with two text blocks.")
    def invalid() -> CallToolResult:
        return CallToolResult(content=[TextContent(type="text", text="invalid query"), TextContent(type="text", text="column `x` does not exist")], is_error=True)

    @server.tool(description="Fails with nothing to say.")
    def silent() -> CallToolResult:
        return CallToolResult(content=[], is_error=True)

    s = session(tmp_path, {"errors": {"url": URL}})
    monkeypatch.setattr(s.mcp, "_transport", lambda *_args: server)
    await s.mcp.connect_server("errors")

    with pytest.raises(ToolError) as throttled_error:
        await s.mcp.call_tool("errors", "throttled", {})
    assert '"retry_after": 5' in str(throttled_error.value) and "rate limited" in str(throttled_error.value)
    with pytest.raises(ToolError, match=r"invalid query\ncolumn `x` does not exist"):
        await s.mcp.call_tool("errors", "invalid", {})
    with pytest.raises(ToolError, match=r"^MCP call failed: Tool 'silent' returned an error$"):
        await s.mcp.call_tool("errors", "silent", {})


async def test_resources_read_as_text_or_a_binary_marker(inproc):
    await inproc.mcp.connect_server("fixture")

    assert await inproc.mcp.read_resource("fixture", "docs://guide.md") == (
        '<MCPResource server="fixture" uri="docs://guide.md">\n# add\nPass two integers.\n</MCPResource>'
    )
    blob = await inproc.mcp.read_resource("fixture", "bin://logo.png")
    assert '<binary mimeType="image/png"' in blob
    with pytest.raises(ToolError, match="MCP resource read failed"):
        await inproc.mcp.read_resource("fixture", "docs://absent.md")


# ---------------------------------------------------------------------------
# stdio: a real subprocess and the environment it is given
# ---------------------------------------------------------------------------


async def test_stdio_server_runs_with_configured_env_over_the_inherited_one(tmp_path, monkeypatch):
    script = tmp_path / "server.py"
    script.write_text(
        textwrap.dedent(
            """
            import os
            from mcp.server.mcpserver import MCPServer

            server = MCPServer("stdio")

            @server.tool(description="Reads an environment variable.")
            def env(name: str) -> str:
                return os.environ.get(name, "<unset>")

            server.run()
            """
        )
    )
    monkeypatch.setenv("WIZOLT_INHERITED", "from-shell")
    s = session(tmp_path, {"local": {"command": sys.executable, "args": [str(script)], "env": {"WIZOLT_TOKEN": "t0k"}}})

    assert await s.mcp.connect_server("local") == "MCP server connected: local; tools=1; resources=0"
    assert "t0k" in await s.mcp.call_tool("local", "env", {"name": "WIZOLT_TOKEN"})
    assert "from-shell" in await s.mcp.call_tool("local", "env", {"name": "WIZOLT_INHERITED"})


async def test_a_timed_out_or_closed_stdio_call_reaps_the_server_process(tmp_path):
    """The manager returns from a timeout, or from close(), only once the client has unwound, so
    the server process it started is gone rather than left to the interpreter's exit."""
    script = tmp_path / "server.py"
    script.write_text(
        textwrap.dedent(
            """
            import os, sys, time
            from mcp.server.mcpserver import MCPServer

            server = MCPServer("slow")

            @server.tool(description="Records its pid, then hangs.")
            def hang() -> str:
                with open(sys.argv[1], "a") as pids:
                    pids.write(f"{os.getpid()}\\n")
                time.sleep(60)
                return "never"

            server.run()
            """
        )
    )
    pids = tmp_path / "pids"
    s = session(tmp_path, {"slow": {"command": sys.executable, "args": [str(script), str(pids)]}})
    # Discovery and each tool call start a fresh interpreter, including a cold SDK import.
    # This is a cleanup test, not a two-second startup SLA under parallel CI load.
    s.settings.shell_timeout = 30
    assert (await s.mcp.connect_server("slow")).startswith("MCP server connected")

    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    import types

    import wizolt.mcp.manager as manager_module

    real_wait = asyncio.wait
    fired = []

    async def expire_once_hanging(tasks, timeout=None, **kwargs):
        # The manager's own deadline fires the moment the tool hangs, rather than after 30 real
        # seconds: the same timeout and reaping path, while startup keeps its whole budget. Only
        # the call's deadline: the teardown that follows waits for real.
        if fired or timeout != 30:
            return await real_wait(tasks, timeout=timeout, **kwargs)
        fired.append(True)
        deadline = asyncio.get_running_loop().time() + timeout
        while not (pids.exists() and pids.read_text().split()):
            remaining = deadline - asyncio.get_running_loop().time()
            done, pending = await real_wait(tasks, timeout=max(0, min(0.05, remaining)), **kwargs)
            if done or remaining <= 0:
                return done, pending
        return set(), set(tasks)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(manager_module, "asyncio", types.SimpleNamespace(**{**vars(asyncio), "wait": expire_once_hanging}))
        with pytest.raises(ToolError, match="timed out after 30s"):
            await s.mcp.call_tool("slow", "hang", {})
    first = int(pids.read_text().split()[0])
    assert not alive(first)

    # Explicitly deliver a second cancellation after close() starts unwinding. Depending on a
    # short call deadline to land during teardown also accidentally times out cold startup.
    call = asyncio.create_task(s.mcp.call_tool("slow", "hang", {}))
    closing = None
    try:
        async with asyncio.timeout(45):
            while len(pids.read_text().split()) < 2:
                if call.done():
                    await call  # Surface startup failure instead of polling forever.
                    pytest.fail("hang returned without recording its PID")
                await asyncio.sleep(0.05)
            closing = asyncio.create_task(s.mcp.close())
            await asyncio.sleep(0)  # close marks the manager closed before its first await.
            call.cancel()
            await closing
            with pytest.raises((asyncio.CancelledError, ToolError)):
                await call
        assert not alive(int(pids.read_text().split()[1]))
    finally:
        call.cancel()
        await s.mcp.close()
        await asyncio.gather(call, *([closing] if closing else []), return_exceptions=True)


async def test_a_stdio_command_that_does_not_exist_is_a_server_error(tmp_path):
    s = session(tmp_path, {"local": {"command": str(tmp_path / "no-such-server")}})

    result = await s.mcp.connect_server("local")

    assert result.startswith("MCP server error: local: ")
    assert "TaskGroup" not in result


# ---------------------------------------------------------------------------
# HTTP: the streamable transport against the SDK's ASGI app
# ---------------------------------------------------------------------------


class StreamingASGITransport(httpx2.AsyncBaseTransport):
    """An in-process transport that returns at the response's headers and streams its body.

    httpx2.ASGITransport buffers a whole response first, so a legacy server's never-ending GET
    event stream never returns -- and under OAuth the auth flow driving that GET holds the SDK's
    lock the whole time, stalling every other request. A real socket returns at the headers."""

    def __init__(self, app):
        self.app = app

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        body = b"".join([part async for part in request.stream])  # pyright: ignore[reportGeneralTypeIssues]
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": request.method,
            "scheme": request.url.scheme,
            "path": request.url.path,
            "raw_path": request.url.raw_path.split(b"?")[0],
            "query_string": request.url.query,
            "root_path": "",
            "headers": [(key.lower(), value) for key, value in request.headers.raw],
            "client": ("127.0.0.1", 50000),
            "server": (request.url.host, request.url.port or 80),
        }
        started: asyncio.Future = asyncio.get_running_loop().create_future()
        chunks: asyncio.Queue[bytes | None] = asyncio.Queue()
        disconnected = asyncio.Event()
        sent_body = False

        async def receive():
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start" and not started.done():
                started.set_result(message)
            elif message["type"] == "http.response.body":
                if message.get("body"):
                    await chunks.put(message["body"])
                if not message.get("more_body", False):
                    await chunks.put(None)

        async def run():
            try:
                await self.app(scope, receive, send)
            except Exception as error:  # noqa: BLE001 - handed to the waiting request
                if not started.done():
                    started.set_exception(error)
            finally:
                await chunks.put(None)

        task = asyncio.ensure_future(run())
        try:
            start = await started
        except BaseException:
            # The request was abandoned before the app answered: hang up, as a socket closing would.
            disconnected.set()
            task.cancel()
            with contextlib.suppress(BaseException):
                await task
            raise

        class Body(httpx2.AsyncByteStream):
            async def __aiter__(self):
                while (chunk := await chunks.get()) is not None:
                    yield chunk

            async def aclose(self):
                # A client hanging up is a disconnect the app sees, not its task torn down: the
                # app finishes its own bookkeeping, as it would behind a real server.
                disconnected.set()
                await asyncio.wait({task}, timeout=2)
                if not task.done():
                    task.cancel()
                    with contextlib.suppress(BaseException):
                        await task

        return httpx2.Response(start["status"], headers=start.get("headers", []), stream=Body(), request=request)


class Stall:
    """While set, the MCP endpoint takes requests and never answers them: a server gone quiet, or a
    network that swallows packets. Auth routes keep answering. `event_stream_only` stalls just the
    GET event stream, as Metabase does when that GET arrives alongside `notifications/initialized`."""

    def __init__(self, *, on: bool = False, event_stream_only: bool = False):
        self.on = on
        self.event_stream_only = event_stream_only

    def holds(self, scope) -> bool:
        if not self.on or scope["type"] != "http" or scope["path"] != "/mcp":
            return False
        return scope["method"] == "GET" or not self.event_stream_only


@contextlib.asynccontextmanager
async def serve_http(monkeypatch, server: MCPServer, *, seen: list | None = None, stall: Stall | None = None):
    """Route the manager's HTTP client to `server`'s app in-process, with its session manager running."""
    import mcp.shared._httpx_utils

    app = server.streamable_http_app()

    async def recording_app(scope, receive, send):
        if seen is not None and scope["type"] == "http":
            seen.append((scope["path"], {key.decode(): value.decode() for key, value in scope["headers"]}))
        if stall is not None and stall.holds(scope):
            await asyncio.Event().wait()
        await app(scope, receive, send)

    def http_client(headers=None, timeout=None, auth=None):
        return httpx2.AsyncClient(transport=StreamingASGITransport(recording_app), headers=headers, auth=auth, timeout=timeout)

    monkeypatch.setattr(mcp.shared._httpx_utils, "create_mcp_http_client", http_client)
    # The session manager runs in a task of its own: its anyio scope must be exited by the task
    # that entered it, and a fixture's setup and teardown run on different tasks.
    running, stop = asyncio.Event(), asyncio.Event()

    async def run_session_manager():
        async with server.session_manager.run():
            running.set()
            await stop.wait()

    manager = asyncio.create_task(run_session_manager())
    await running.wait()
    try:
        yield
    finally:
        stop.set()
        await manager


async def test_http_server_receives_the_configured_auth_headers(tmp_path, monkeypatch, era):
    monkeypatch.setenv("FIXTURE_TOKEN", "s3cret")
    monkeypatch.setenv("FIXTURE_TENANT", "acme")
    s = session(tmp_path, {"fixture": {"url": URL, "bearer_token_env_var": "FIXTURE_TOKEN", "env_http_headers": {"X-Tenant": "FIXTURE_TENANT"}}})
    seen: list = []

    async with serve_http(monkeypatch, build_server(era), seen=seen):
        assert await s.mcp.connect_server("fixture") == "MCP server connected: fixture; tools=5; resources=2"
        assert await s.mcp.call_tool_structured("fixture", "add", {"a": 1, "b": 1}) == {"total": 2}

    posts = [headers for path, headers in seen if path == "/mcp"]
    assert posts and all(headers.get("authorization") == "Bearer s3cret" and headers.get("x-tenant") == "acme" for headers in posts)


@pytest.mark.parametrize(("status", "body", "shown"), [
    (401, b"nope", "HTTP 401 Unauthorized"),
    (403, b"nope", "HTTP 403 Forbidden"),
    (502, b"<html>bad gateway</html>", "HTTP 502 Bad Gateway"),
    (400, b'{"jsonrpc": "2.0", "id": null, "error": {"code": -32600, "message": "tenant header missing"}}', "tenant header missing"),
])
async def test_an_http_error_names_its_status_or_the_servers_own_message(tmp_path, monkeypatch, capsys, status, body, shown):
    """The SDK reports a bare error status as "Server returned an error response"; a wrong token
    and an outage must not read the same. A JSON-RPC error in the body keeps its own message."""
    import mcp.shared._httpx_utils

    content_type = b"application/json" if body.startswith(b"{") else b"text/plain"

    async def refusing_app(scope, receive, send):
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", content_type)]})
            await send({"type": "http.response.body", "body": body})

    def http_client(headers=None, timeout=None, auth=None):
        return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=refusing_app), headers=headers, auth=auth)

    monkeypatch.setattr(mcp.shared._httpx_utils, "create_mcp_http_client", http_client)
    s = session(tmp_path, {"fixture": {"url": URL}})

    assert await s.mcp.connect_server("fixture") == "MCP server error: fixture: " + shown
    # The configured URL as a user may write it: httpx2 renders the request's URL normalized,
    # lowercase host and no default port, and the status must survive the spelling. A lost 401
    # is also a stale login that /mcp connect no longer recognizes.
    spelled = session(tmp_path, {"fixture": {"url": "http://LocalHost:80/mcp"}})
    assert await spelled.mcp.connect_server("fixture") == "MCP server error: fixture: " + shown
    from wizolt.__main__ import main

    path = tmp_path / "config.toml"
    path.write_text(f'[mcp.fixture]\nurl = "{URL}"\n')
    assert await asyncio.to_thread(main, ["mcp", "status", "--config", str(path), "--json"]) == 1
    captured = capsys.readouterr()
    assert shown not in captured.out + captured.err
    (row,) = json.loads(captured.out)["servers"]
    assert row["auth_status"] == "not_configured"
    assert row["reason"] == ("authorization_required" if status in {401, 403} else "connection_failed")


# ---------------------------------------------------------------------------
# OAuth: discovery, registration, the browser hand-off, and the loopback callback
# ---------------------------------------------------------------------------


class MemoryAuthServer:
    """A minimal in-memory authorization server for the SDK's auth routes; it approves every login."""

    def __init__(self, *, access_ttl: int | None = 3600, rotate: bool = True, issue_refresh: bool = True):
        self.access_ttl = access_ttl
        self.rotate = rotate
        self.issue_refresh = issue_refresh
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self.codes: dict[str, AuthorizationCode] = {}
        self.access: dict[str, AccessToken] = {}
        self.refresh: dict[str, RefreshToken] = {}
        self.refreshes = 0

    async def get_client(self, client_id):
        return self.clients.get(client_id)

    async def register_client(self, client_info):
        self.clients[client_info.client_id] = client_info

    async def authorize(self, client, params: AuthorizationParams):
        code = secrets.token_urlsafe(8)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or [],
            expires_at=time.time() + 300,
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        return str(params.redirect_uri) + "?" + urlencode({"code": code, "state": params.state or ""})

    async def load_authorization_code(self, client, authorization_code):
        return self.codes.get(authorization_code)

    async def exchange_authorization_code(self, client, authorization_code):
        self.codes.pop(authorization_code.code, None)
        return self.issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token):
        return self.refresh.get(refresh_token)

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        self.refreshes += 1
        if self.rotate:
            self.refresh.pop(refresh_token.token, None)
        token = self.issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource, refresh=self.rotate)
        return token

    async def load_access_token(self, token):
        access = self.access.get(token)
        return access if access and (access.expires_at is None or access.expires_at > time.time()) else None

    async def revoke_token(self, token):
        self.access.pop(getattr(token, "token", ""), None)
        self.refresh.pop(getattr(token, "token", ""), None)

    def issue(self, client_id, scopes, resource, *, refresh: bool = True) -> OAuthToken:
        """A new access token, and a refresh token unless this server keeps (or never gives) one."""
        access = secrets.token_urlsafe(8)
        expires_at = int(time.time()) + self.access_ttl if self.access_ttl is not None else None
        self.access[access] = AccessToken(token=access, client_id=client_id, scopes=scopes, expires_at=expires_at, resource=resource)
        refresh_token = None
        if refresh and self.issue_refresh:
            refresh_token = secrets.token_urlsafe(8)
            self.refresh[refresh_token] = RefreshToken(token=refresh_token, client_id=client_id, scopes=scopes, resource=resource)
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=self.access_ttl, refresh_token=refresh_token, scope=" ".join(scopes) or None)

    def forget_everything_issued(self) -> None:
        self.access.clear()
        self.refresh.clear()


def oauth_server(auth: MemoryAuthServer, era: str = "modern", *, issuer: str = "http://127.0.0.1:8000", scopes: list[str] | None = None, registration: bool = True) -> MCPServer:
    """The fixture server behind the SDK's auth routes. A separate `issuer` puts the authorization
    server on its own origin; the ASGI transport routes every host to this one app regardless."""
    settings = AuthSettings(
        issuer_url=issuer,  # pyright: ignore[reportArgumentType]
        resource_server_url=URL,  # pyright: ignore[reportArgumentType]
        client_registration_options=ClientRegistrationOptions(enabled=registration, valid_scopes=scopes, default_scopes=scopes),
        required_scopes=scopes,
        # Refuse tokens issued for another resource, as a careful provider does: the login must
        # name this server as the resource (RFC 8707) wherever the protocol asks for it.
        validate_token_resource=True,
    )
    return build_server(era, auth_server_provider=auth, auth=settings)


@contextlib.asynccontextmanager
async def login_server(
    monkeypatch, era: str, auth: MemoryAuthServer | None = None, *, stall: Stall | None = None, headless: bool = False, seen: list | None = None, **server_options
):
    """Serve an OAuth-protected fixture and stand a scripted browser in for the user's.

    A desktop by default: a display, so wizolt launches the browser. `headless` takes the display
    away, as over SSH or in a container, and wizolt must then launch nothing and show the link."""
    import sys
    import webbrowser

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    if headless:
        monkeypatch.delenv("DISPLAY", raising=False)
    else:
        monkeypatch.setenv("DISPLAY", ":0")
    auth = auth or MemoryAuthServer()
    browser = Browser(asyncio.get_running_loop(), auth)
    monkeypatch.setattr(webbrowser, "open", browser.open)
    async with serve_http(monkeypatch, oauth_server(auth, era, **server_options), stall=stall, seen=seen):
        yield auth, browser


class Browser:
    """Stands in for the user's browser: approves the login and follows the redirect home.

    `webbrowser.open` runs on a worker thread, so the authorization server's app is driven on the
    test's loop and the redirect is followed to wizolt's real loopback listener over a socket."""

    def __init__(self, loop: asyncio.AbstractEventLoop, auth: MemoryAuthServer):
        self.loop, self.auth, self.opened = loop, auth, []

    def open(self, url: str) -> bool:
        self.opened.append(url)
        callback = self.approve(url)
        callback_url = urlsplit(callback)._replace(netloc="127.0.0.1:" + str(urlsplit(callback).port)).geturl()
        httpx2.get(callback_url, timeout=5)
        return True

    def approve(self, url: str) -> str:
        query = {key: values[0] for key, values in parse_qs(urlsplit(url).query).items()}
        client = asyncio.run_coroutine_threadsafe(self.auth.get_client(query["client_id"]), self.loop).result(5)
        params = AuthorizationParams(
            state=query.get("state"),
            scopes=query["scope"].split() if query.get("scope") else None,
            code_challenge=query["code_challenge"],
            redirect_uri=query["redirect_uri"],  # pyright: ignore[reportArgumentType]
            redirect_uri_provided_explicitly=True,
            resource=query.get("resource"),
        )
        return asyncio.run_coroutine_threadsafe(self.auth.authorize(client, params), self.loop).result(5)


def oauth_session(tmp_path, **options) -> Session:
    return session(tmp_path, {"fixture": {"url": URL, "auth": "oauth", **options}})


CONNECTED = "MCP server connected: fixture; tools=5; resources=2"


async def test_interactive_connect_logs_in_through_the_browser_and_stores_the_login(tmp_path, monkeypatch, era):
    s = oauth_session(tmp_path)
    notices: list[str] = []

    async with login_server(monkeypatch, era) as (auth, browser):
        assert await s.mcp.connect_server("fixture") == "MCP server authentication required: fixture; run /mcp connect fixture interactively"
        assert await s.mcp.connect_server("fixture", interactive=True, notify=notices.append) == CONNECTED
        assert "echo: hi" in await s.mcp.call_tool("fixture", "echo", {"text": "hi"})

        # A later session loads the stored login: no browser, no second registration.
        again = oauth_session(tmp_path, auto_connect=True)
        await again.mcp.discover_auto()
        assert again.mcp.server_issue("fixture") is None and len(again.mcp.tools["fixture"]) == 5

    assert len(browser.opened) == 1 and len(auth.clients) == 1
    assert notices == ["Open this URL to authorize MCP server `fixture`:\n" + browser.opened[0]]
    (client,) = auth.clients.values()
    assert str(client.redirect_uris[0]).startswith("http://localhost:") and client.client_name == "wizolt"


async def test_refresh_stops_when_metadata_no_longer_matches_registered_issuer(tmp_path, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    auth = MemoryAuthServer(access_ttl=5)
    async with login_server(monkeypatch, "modern", auth, issuer="http://127.0.0.1:9000"):
        assert await oauth_session(tmp_path).mcp.connect_server("fixture", interactive=True) == CONNECTED

    now += 60
    seen = []
    async with login_server(monkeypatch, "modern", auth, issuer="http://127.0.0.1:9999", seen=seen):
        restarted = oauth_session(tmp_path)
        await restarted.mcp.connect_server("fixture")
        assert not restarted.mcp.connected("fixture")
        assert not any(route == "/token" for route, _ in seen)


@pytest.mark.parametrize("rotate", [True, False], ids=["rotating", "reused-refresh-token"])
async def test_expired_access_token_is_refreshed_after_a_restart_without_a_browser(tmp_path, monkeypatch, era, rotate):
    """Guards the refresh race. Discovery lists tools and resources at once, each with its own
    provider; a server that rotates refresh tokens rejects the second use of one, so both
    refreshing lost the resources or failed discovery. Exactly one refresh, both listings."""
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    s = oauth_session(tmp_path)

    async with login_server(monkeypatch, era, MemoryAuthServer(access_ttl=2, rotate=rotate)) as (auth, browser):
        assert await s.mcp.connect_server("fixture", interactive=True) == CONNECTED
        # Past the access token's lifetime; the stored absolute expiry is all a new session has.
        now += 60
        assert await oauth_session(tmp_path).mcp.connect_server("fixture") == CONNECTED
        # And the refreshed login is itself stored: the next restart needs no refresh at all.
        assert await oauth_session(tmp_path).mcp.connect_server("fixture") == CONNECTED

    assert auth.refreshes == 1
    assert len(browser.opened) == 1


async def test_an_expired_login_without_a_refresh_token_asks_for_connect(tmp_path, monkeypatch, era):
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    s = oauth_session(tmp_path)

    async with login_server(monkeypatch, era, MemoryAuthServer(access_ttl=2, issue_refresh=False)) as (auth, browser):
        assert await s.mcp.connect_server("fixture", interactive=True) == CONNECTED
        now += 60

        assert await oauth_session(tmp_path).mcp.connect_server("fixture") == "MCP server error: fixture: authentication required; run /mcp connect fixture"
    assert len(browser.opened) == 1 and auth.refreshes == 0


async def test_a_token_without_an_expiry_is_used_until_the_server_refuses_it(tmp_path, monkeypatch, era):
    s = oauth_session(tmp_path)

    async with login_server(monkeypatch, era, MemoryAuthServer(access_ttl=None)) as (auth, browser):
        assert await s.mcp.connect_server("fixture", interactive=True) == CONNECTED
        monkeypatch.setattr(time, "time", lambda real=time.time: real() + 86_400)
        assert await oauth_session(tmp_path).mcp.connect_server("fixture") == CONNECTED
    assert len(browser.opened) == 1 and auth.refreshes == 0


async def test_a_revoked_login_asks_for_connect_instead_of_opening_a_browser(tmp_path, monkeypatch, era):
    s = oauth_session(tmp_path)

    async with login_server(monkeypatch, era) as (auth, browser):
        await s.mcp.connect_server("fixture", interactive=True)
        auth.forget_everything_issued()
        restarted = oauth_session(tmp_path)

        assert await restarted.mcp.connect_server("fixture") == "MCP server error: fixture: authentication required; run /mcp connect fixture"
        assert len(browser.opened) == 1

        # And an interactive connect replaces the rejected credentials with a fresh login.
        assert await restarted.mcp.connect_server("fixture", interactive=True) == CONNECTED
        assert len(browser.opened) == 2


async def test_login_follows_an_authorization_server_on_its_own_origin_and_requests_its_scopes(tmp_path, monkeypatch, era):
    """Hosted providers put the authorization server elsewhere and require scopes; the login finds
    it through the resource metadata and asks for what the server says it needs."""
    s = oauth_session(tmp_path)

    async with login_server(monkeypatch, era, issuer="http://127.0.0.1:9000", scopes=["mcp:tools"]) as (auth, browser):
        assert await s.mcp.connect_server("fixture", interactive=True) == CONNECTED

    (opened,) = browser.opened
    assert opened.startswith("http://127.0.0.1:9000/authorize?")
    assert parse_qs(urlsplit(opened).query)["scope"] == ["mcp:tools"]
    assert all(token.scopes == ["mcp:tools"] for token in auth.access.values())


async def test_a_server_that_refuses_registration_fails_the_login_with_a_reason(tmp_path, monkeypatch, era):
    s = oauth_session(tmp_path)

    async with login_server(monkeypatch, era, registration=False) as (_auth, browser):
        result = await s.mcp.connect_server("fixture", interactive=True)

    assert result.startswith("MCP OAuth authentication failed for fixture: ")
    assert "timed out" not in result and "TaskGroup" not in result
    assert browser.opened == []


async def test_a_login_nobody_completes_times_out_and_leaves_nothing_behind(tmp_path, monkeypatch, era):
    """A headless machine: no browser opens, so no callback arrives. The URL is still shown, the
    login ends at the deadline, and the loopback port is released for the next attempt."""
    s = oauth_session(tmp_path)
    monkeypatch.setattr(MCPManager, "LOGIN_TIMEOUT", 2)
    s.settings.shell_timeout = 1
    notices: list[str] = []

    async with login_server(monkeypatch, era, headless=True) as (_auth, browser):
        result = await s.mcp.connect_server("fixture", interactive=True, notify=notices.append)

    assert browser.opened == []  # no display: nothing launched, not even a console browser

    # The URL was shown, so the message says how to try again, not that there was no URL.
    assert result == "MCP OAuth authentication failed for fixture: MCP call timed out after 2s\nRun /mcp connect fixture to try again."
    assert len(notices) == 1 and notices[0].startswith("Open this URL to authorize MCP server `fixture`:\nhttp://127.0.0.1:8000/authorize?")
    port = int(parse_qs(urlsplit(notices[0].split("\n", 1)[1]).query)["redirect_uri"][0].rsplit(":", 1)[1].split("/")[0])
    with contextlib.closing(__import__("socket").socket()) as probe:
        probe.bind(("127.0.0.1", port))  # free again


async def test_a_manual_login_may_take_longer_than_shell_timeout(tmp_path, monkeypatch, era):
    """Guards the headless login that timed out after the callback arrived.

    On a headless machine the user opens the link on another computer, signs in, and brings the
    redirect back by hand. The login used to share `shell_timeout` (60s by default) with the
    request it runs inside, so a callback that arrived late in that window was received -- the
    loopback page said "Authorization complete" -- and the login still failed as a timeout. It has
    its own deadline now: here the callback arrives after `shell_timeout` and the login succeeds."""
    s = oauth_session(tmp_path)
    s.settings.shell_timeout = 1
    monkeypatch.setattr(MCPManager, "LOGIN_TIMEOUT", 10)

    async with login_server(monkeypatch, era, headless=True) as (_auth, browser):
        notices: list[str] = []
        login = asyncio.create_task(s.mcp.connect_server("fixture", interactive=True, notify=notices.append))
        while not notices:
            await asyncio.sleep(0.05)
        await asyncio.sleep(2)  # signing in elsewhere, then pasting the redirect into curl
        await asyncio.to_thread(browser.open, notices[0].split("\n", 1)[1])  # the user, by hand

        assert await login == CONNECTED


async def test_an_oauth_request_abandoned_mid_flight_leaves_no_error_in_the_loop(tmp_path, monkeypatch, era):
    """Guards the crash reported as "The current task is not holding this lock".

    A deadline or a cancel that lands while an OAuth-authenticated request is in flight makes
    httpx2 close the auth flow. wizolt's flow wraps the SDK's, which holds its context lock across
    the request; left unclosed it was finalized on another task, and the release raised there.
    `no_unhandled_loop_errors` is what fails this test."""
    stall = Stall()
    s = oauth_session(tmp_path)

    async with login_server(monkeypatch, era, stall=stall):
        assert await s.mcp.connect_server("fixture", interactive=True) == CONNECTED
        stall.on = True
        s.settings.shell_timeout = 1

        with pytest.raises(ToolError, match="timed out"):
            await s.mcp.call_tool("fixture", "echo", {"text": "hi"})
        call = asyncio.create_task(s.mcp.call_tool("fixture", "echo", {"text": "hi"}))
        await asyncio.sleep(0.2)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        restarted = oauth_session(tmp_path)
        restarted.settings.shell_timeout = 1
        assert await restarted.mcp.connect_server("fixture") == "MCP server error: fixture: MCP call timed out after 1s"


async def test_a_server_that_never_answers_the_event_stream_still_serves_calls(tmp_path, monkeypatch, era):
    """Guards the Metabase hang: with a saved login, connect timed out and showed no link.

    After the legacy handshake the client opens an optional GET event stream. Metabase holds that
    GET without ever sending headers, and the SDK's OAuth flow held its lock until a response's
    headers arrived -- so every request after the GET, tools/list first, waited on that lock until
    the deadline. The GET is now authenticated without the SDK's flow, and never blocks the rest.
    (A modern server opens no such stream; that era passes either way.)"""
    s = oauth_session(tmp_path)
    monkeypatch.setattr(MCPManager, "LOGIN_TIMEOUT", 3)  # a regression fails in seconds, not minutes

    async with login_server(monkeypatch, era, stall=Stall(on=True, event_stream_only=True)):
        s.settings.shell_timeout = 3
        assert await s.mcp.connect_server("fixture", interactive=True) == CONNECTED
        assert "echo: hi" in await s.mcp.call_tool("fixture", "echo", {"text": "hi"})
        # And with the saved login, the path that failed in the report: no browser, just discovery.
        assert await oauth_session(tmp_path).mcp.connect_server("fixture") == CONNECTED


async def test_overlapping_interactive_connects_log_in_once(tmp_path, monkeypatch, era):
    """`/mcp connect` twice, or a batch naming a server twice from two places: one browser login,
    and the second connect uses it rather than discarding it for a login of its own."""
    s = oauth_session(tmp_path)

    async with login_server(monkeypatch, era) as (_auth, browser):
        first, second = await asyncio.gather(
            s.mcp.connect_server("fixture", interactive=True),
            s.mcp.connect_server("fixture", interactive=True),
        )

    assert (first, second) == (CONNECTED, CONNECTED)
    assert len(browser.opened) == 1


async def test_a_call_during_a_login_is_refused_with_the_connect_hint(tmp_path, monkeypatch, era):
    import threading

    s = oauth_session(tmp_path)
    s.mcp.tools["fixture"] = []  # listed earlier in the session, before the login was replaced

    async with login_server(monkeypatch, era) as (_auth, browser):
        opened = threading.Event()
        proceed = threading.Event()
        approve = browser.open

        def slow_user(url):
            opened.set()
            proceed.wait(5)
            return approve(url)

        monkeypatch.setattr(__import__("webbrowser"), "open", slow_user)
        login = asyncio.create_task(s.mcp.connect_server("fixture", interactive=True))
        await asyncio.to_thread(opened.wait, 5)

        with pytest.raises(ToolError, match=r"requires authentication; run /mcp connect fixture"):
            await s.mcp.call_tool("fixture", "echo", {"text": "hi"})
        proceed.set()
        assert await login == CONNECTED
        assert "echo: hi" in await s.mcp.call_tool("fixture", "echo", {"text": "hi"})


@pytest.mark.parametrize("manual", [True, False], ids=["paste", "browser"])
async def test_mcp_cli_login_reused_and_refreshed_by_another_session(tmp_path, monkeypatch, capsys, manual):
    from wizolt.__main__ import main
    from wizolt.config import ConfigFile

    path = tmp_path / "custom.toml"
    path.write_text(f'[paths]\ndata_dir = "{tmp_path}/data"\n[mcp.fixture]\nurl = "{URL}" # keep\n')
    command = ["mcp", "--config", str(path)]
    now = int(time.time())
    monkeypatch.setattr(time, "time", lambda: now)
    pasted = []
    seen = []
    async with login_server(monkeypatch, "modern", MemoryAuthServer(access_ttl=5), issuer="http://127.0.0.1:9000", seen=seen) as (auth, browser):

        class Paste(io.StringIO):
            def readline(self, *args):
                link = capsys.readouterr().out.splitlines()[-1]
                pasted.append(browser.approve(link))
                return pasted[-1] + "\n"

        if manual:
            monkeypatch.setattr(sys, "stdin", Paste())
            monkeypatch.setattr(asyncio, "start_server", lambda *a, **kw: pytest.fail("unexpected listener"))
        login = [*command, "login", "fixture"] + (["--no-browser"] if manual else [])
        assert await asyncio.to_thread(main, login) == 0, capsys.readouterr()
        assert len(pasted) == int(manual) and len(browser.opened) == int(not manual)
        assert "# keep" in path.read_text()
        config = Config.from_dict(ConfigFile.read_toml(str(path)))
        assert config.mcp["fixture"]["auth"] == "oauth"
        assert (tmp_path / "data/mcp-oauth/tokens.json").is_file()
        captured = capsys.readouterr()
        for secret in [*auth.access, *auth.refresh, *pasted]:
            assert secret not in captured.out + captured.err + path.read_text()
        now += 60
        assert await asyncio.to_thread(main, [*command, "get", "fixture", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["auth_status"] == "refreshable"
        manager = MCPManager(Session(config=config))
        assert await manager.connect_server("fixture") == CONNECTED
        await manager.close()
        assert auth.refreshes == 1
        # Both code exchange and refresh must reach the authorization server, even after restart.
        assert [headers["host"] for route, headers in seen if route == "/token"] == ["127.0.0.1:9000"] * 2
        assert await asyncio.to_thread(main, [*command, "status", "fixture", "--json"]) == 0
        (row,) = json.loads(capsys.readouterr().out)["servers"]
        assert row["status"] == "connected" and row["auth_status"] == "logged_in"
        assert row["tools"] == 5 and row["resources"] == 2
        assert await asyncio.to_thread(main, login) == 0
        assert len(auth.clients) == 1
        for _ in range(2):
            assert await asyncio.to_thread(main, [*command, "logout", "fixture"]) == 0
        assert await asyncio.to_thread(main, [*command, "status", "fixture"]) == 1
        assert "logged_out" in capsys.readouterr().out
        assert len(pasted) == int(manual) and len(browser.opened) == int(not manual)


@pytest.mark.parametrize("failure", ["host", "port", "path", "state", "missing_state", "missing_code", "duplicate", "denied", "fragment", "empty"])
async def test_pasted_oauth_callback_rejected_without_exchange_or_disclosure(tmp_path, monkeypatch, capsys, caplog, failure):
    from wizolt.__main__ import main

    path = tmp_path / "config.toml"
    original = f'[mcp.fixture]\nurl = "{URL}"\n'
    path.write_text(original)
    pasted = []
    async with login_server(monkeypatch, "modern") as (auth, browser):

        class Paste(io.StringIO):
            def readline(self, *args):
                link = capsys.readouterr().out.splitlines()[-1]
                callback = browser.approve(link)
                target = urlsplit(callback)
                pasted.append(
                    {
                        "host": callback.replace("localhost", "localhost.example"),
                        "port": callback.replace(f":{target.port}", ":1234"),
                        "path": callback.replace("/callback", "/other"),
                        "state": callback.replace("state=", "state=wrong"),
                        "missing_state": callback.replace("state=", "unknown="),
                        "missing_code": callback.replace("code=", "other="),
                        "duplicate": callback + "&code=leaked-secret",
                        "denied": callback + "&error=access_denied&error_description=leaked-secret",
                        "fragment": callback + "#leaked-secret",
                        "empty": "",
                    }[failure]
                )
                return pasted[-1]

        monkeypatch.setattr(sys, "stdin", Paste())
        assert await asyncio.to_thread(main, ["mcp", "login", "fixture", "--no-browser", "--config", str(path)]) == 1
        assert len(pasted) == 1 and len(auth.codes) == 1 and not auth.access and not browser.opened
        assert path.read_text() == original
        captured = capsys.readouterr()
        output = captured.out + captured.err + caplog.text
        assert "failed" in output and "leaked-secret" not in output
        assert next(iter(auth.codes)) not in output
