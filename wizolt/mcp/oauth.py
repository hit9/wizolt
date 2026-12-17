"""MCP OAuth login: the SDK's OAuth provider plus the browser hand-off and loopback callback it leaves to the client.

Imports the MCP SDK at module scope, so only `MCPManager` operations import this, off the loop."""

from __future__ import annotations

import asyncio
import contextlib
import os
import secrets
import socket
import sys
import threading
import webbrowser
from collections.abc import AsyncGenerator, Awaitable, Callable
from urllib.parse import parse_qs, urlsplit

import anyio
import httpx2
from mcp.client.auth import OAuthClientProvider
from mcp.client.auth.oauth2 import OAuthContext
from mcp.client.auth.utils import (
    build_oauth_authorization_server_metadata_discovery_urls,
    create_oauth_metadata_request,
    handle_auth_metadata_response,
    issuers_match,
)
from mcp.shared.auth import AuthorizationCodeResult, OAuthClientMetadata
from mcp.shared.inbound import MCP_PROTOCOL_VERSION_HEADER

from wizolt.mcp.tokens import MCPServerTokens

CALLBACK_PAGE = (
    "<!doctype html><html><head><meta charset='utf-8'><title>wizolt</title></head>"
    "<body style='font-family:sans-serif'><p>{message}</p><p>You can close this tab and return to wizolt.</p></body></html>"
)


def parse_callback(query: str) -> AuthorizationCodeResult:
    """Validate both callback paths without reflecting server-provided error text."""
    params = parse_qs(query, keep_blank_values=True, errors="strict", max_num_fields=64)
    if "error" in params:
        raise RuntimeError("authorization denied")
    if any(len(values) != 1 for values in params.values()):
        raise ValueError("Duplicate OAuth callback parameters")
    fields = {key: values[0] for key, values in params.items()}
    if not fields.get("code") or not fields.get("state"):
        raise ValueError("Missing OAuth code or state")
    # The SDK compares state, checks the issuer and exchanges the code with its PKCE verifier.
    return AuthorizationCodeResult(code=fields["code"], state=fields["state"], iss=fields.get("iss"))


class LoopbackCallback:
    """A one-shot HTTP listener on 127.0.0.1 that receives the authorization server's redirect.

    The port is reserved when this is built, because the redirect URI it goes into is registered
    with the authorization server before the browser is opened."""

    def __init__(self) -> None:
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.socket.bind(("127.0.0.1", 0))
        self.port = self.socket.getsockname()[1]
        self.redirect_uri = f"http://localhost:{self.port}/callback"
        self.server: asyncio.Server | None = None
        self.result: asyncio.Future[AuthorizationCodeResult] | None = None

    async def start(self) -> None:
        self.result = asyncio.get_running_loop().create_future()
        self.server = await asyncio.start_server(self.handle, sock=self.socket)

    async def wait(self, timeout: float) -> AuthorizationCodeResult:
        assert self.result is not None, "start() before wait()"
        try:
            return await asyncio.wait_for(self.result, timeout)
        except TimeoutError:
            raise TimeoutError(f"no authorization callback within {int(timeout)}s") from None
        finally:
            await self.close()

    async def close(self) -> None:
        # Runs while the operation is being cancelled, which anyio keeps re-delivering to an
        # unshielded await: release the port first, then wait out the connections shielded. The
        # server owns the socket once started, so it closes it; a closed socket first breaks that.
        server, self.server = self.server, None
        if server is not None:
            server.close()
        self.socket.close()
        if server is not None:
            with anyio.CancelScope(shield=True):
                await server.wait_closed()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            request_line = await asyncio.wait_for(reader.readline(), 10)
            with contextlib.suppress(TimeoutError):
                while (await asyncio.wait_for(reader.readline(), 10)) not in (b"\r\n", b"\n", b""):
                    pass
            parts = request_line.decode("latin-1").split()
            target = urlsplit(parts[1]) if len(parts) >= 2 else None
            if target is None or target.path != "/callback":
                self.respond(writer, "404 Not Found", "Not found.")
                return
            if self.result is None or self.result.done():
                self.respond(writer, "409 Conflict", "This authorization was already handled.")
                return
            try:
                result = parse_callback(target.query)
            except RuntimeError as denied:
                self.result.set_exception(denied)
                self.respond(writer, "400 Bad Request", "Authorization denied.")
            except ValueError:
                self.respond(writer, "400 Bad Request", "Invalid OAuth callback.")
            else:
                self.result.set_result(result)
                self.respond(writer, "200 OK", "Authorization complete.")
            await writer.drain()
        except (OSError, TimeoutError, ValueError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    @staticmethod
    def respond(writer: asyncio.StreamWriter, status: str, message: str) -> None:
        body = CALLBACK_PAGE.format(message=message).encode()
        head = f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        writer.write(head.encode() + body)


class SingleMethodTokenAuth(OAuthContext):
    """The SDK's flow context, preparing a token request with one authentication method only.

    RFC 6749 §2.3 authenticates a client with the Authorization header or with request-body
    parameters, never both. The SDK's `prepare_token_auth` does move `client_secret` out of the
    body for `client_secret_basic`, but the code exchange and refresh put `client_id` in the body
    before calling it and it stays there, so a server that enforces the rule (Sentry, Notion,
    Supabase, Cloudflare) rejects the request as "Client must not use multiple authentication
    methods". wizolt requests a public client, so a secret-based registration is the server's
    doing; the body `client_id` is dropped to keep the request one method."""

    def prepare_token_auth(self, data: dict[str, str], headers: dict[str, str] | None = None) -> tuple[dict[str, str], dict[str, str]]:
        data, headers = super().prepare_token_auth(data, headers)
        if any(name.lower() == "authorization" and value.lower().startswith("basic ") for name, value in headers.items()):
            data = {key: value for key, value in data.items() if key != "client_id"}
        return data, headers


class WizoltOAuth(OAuthClientProvider):
    """The SDK provider bound to one server, its stored credentials, and wizolt's login policy.

    Only an interactive connect or explicit login may start authorization. Every other operation refreshes
    or fails with the message that tells the user to run it, so a background discovery never opens
    a browser nobody asked for.

    One provider serves one operation, and operations on a server run concurrently -- discovery
    lists tools and resources at once. Left alone, each would refresh an expired token with the
    same refresh token, and a server that rotates refresh tokens rejects every use after the first:
    the loser drops its credentials and fails as unauthenticated. `refresh_gate`, shared by every
    provider for the server, lets one refresh while the rest wait and then load what it stored."""

    def __init__(
        self,
        server_name: str,
        server_url: str,
        storage: MCPServerTokens,
        *,
        interactive: bool,
        notify: Callable[[str], None] | None,
        callback_timeout: float,
        refresh_gate: asyncio.Lock,
        read_callback: Callable[[], Awaitable[str]] | None = None,
    ):
        self.server_name = server_name
        self.storage = storage
        self.refresh_gate = refresh_gate
        self.interactive = interactive
        self.notify = notify
        self.callback_timeout = callback_timeout
        self.read_callback = read_callback
        self.callback = LoopbackCallback() if interactive and read_callback is None else None
        # A pasted redirect lands on the browser's machine. Pick a fresh loopback URI for
        # registration without binding a socket on the machine running wizolt.
        self.redirect_uri = "http://localhost/callback"
        if self.callback:
            self.redirect_uri = self.callback.redirect_uri
        elif interactive:
            self.redirect_uri = f"http://localhost:{49152 + secrets.randbelow(16384)}/callback"
        metadata = OAuthClientMetadata(
            client_name="wizolt",
            redirect_uris=[self.redirect_uri],  # pyright: ignore[reportArgumentType] - pydantic coerces the str
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            # A public client with PKCE, as the MCP spec requires of a client that cannot keep a
            # secret. RFC 7591 registers a client that asks for nothing as `client_secret_basic`,
            # and the resulting token requests then carried two authentication methods.
            token_endpoint_auth_method="none",
        )
        super().__init__(server_url, metadata, storage, redirect_handler=self.redirect, callback_handler=self.receive)
        # The SDK builds its own context; this is the one that prepares its token requests.
        self.context = SingleMethodTokenAuth(
            server_url=server_url,
            client_metadata=metadata,
            storage=storage,
            redirect_handler=self.redirect,
            callback_handler=self.receive,
        )

    async def _initialize(self) -> None:
        # Credentials registered before wizolt asked for a public client are replaced instead of
        # used: their token requests carried two authentication methods, and re-registering is what
        # lands them on the current policy.
        await self.storage.drop_legacy_registration()
        # The SDK treats a reloaded token as unexpired until the server rejects it, and a rejection
        # starts a full browser login rather than a refresh. Restoring the stored absolute expiry
        # lets an expired access token take the refresh path instead.
        tokens, expiry = await self.storage.load_tokens()
        self.context.current_tokens = tokens
        self.context.token_expiry_time = expiry if tokens and tokens.expires_in is not None else None
        self.context.client_info = await self.storage.get_client_info()
        self._initialized = True

    def needs_refresh(self) -> bool:
        return not self.context.is_token_valid() and self.context.can_refresh_token()

    async def _auth_flow(self, request: httpx2.Request) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        if request.method == "GET":
            # The transport's GET is the optional event stream for server-initiated messages, and
            # the SDK's flow holds its lock until a response's headers arrive. A server may hold
            # that GET without ever answering -- Metabase does, when it arrives beside
            # `notifications/initialized` -- and every request after it then waited on the lock
            # until the deadline. The stream gets the current token and nothing else: a refused
            # GET only means no server-initiated messages, and a POST refreshes or logs in.
            async with self.context.lock:
                if not self._initialized:
                    await self._initialize()
                if self.context.is_token_valid():
                    self._add_auth_header(request)
            yield request
            return
        async with self.context.lock:
            if not self._initialized:
                await self._initialize()
            stale = self.needs_refresh()
        if stale:
            async with self.refresh_gate:
                # Another operation may have refreshed while this one waited: its token is stored.
                await self._initialize()
                if self.needs_refresh():
                    self.context.protocol_version = request.headers.get(MCP_PROTOCOL_VERSION_HEADER)
                    # A fresh SDK context has no token endpoint and defaults to /token on
                    # the MCP host. Only the registered issuer can tell us where to refresh.
                    client = self.context.client_info
                    if client and client.issuer:
                        self.context.oauth_metadata = None
                        for url in build_oauth_authorization_server_metadata_discovery_urls(client.issuer, self.context.server_url):
                            retry, metadata = await handle_auth_metadata_response((yield create_oauth_metadata_request(url)))
                            if metadata:
                                if issuers_match(str(metadata.issuer), client.issuer):
                                    self.context.oauth_metadata = metadata
                                break
                            if not retry:
                                break
                        if self.context.oauth_metadata is None:
                            raise RuntimeError("Could not verify the OAuth issuer for token refresh")
                    await self._handle_refresh_response((yield await self._refresh_token()))
        # The SDK's flow now finds a valid token, or none -- a failed refresh clears it -- and
        # handles the request, including a 401, as it always does.
        flow = super()._auth_flow(request)
        try:
            outgoing = await anext(flow)
            while True:
                outgoing = await flow.asend((yield outgoing))
        except StopAsyncIteration:
            return
        finally:
            # httpx2 closes this flow once it has its response, so the SDK's is closed here, on
            # the same task. Left to the loop's generator finalizer it would release the SDK's
            # context lock from another task: "The current task is not holding this lock".
            await flow.aclose()

    async def redirect(self, authorization_url: str) -> None:
        if not self.interactive:
            raise RuntimeError("authentication required; run /mcp connect " + self.server_name)
        if self.callback:
            await self.callback.start()
        if self.notify:
            self.notify("Open this URL to authorize MCP server `" + self.server_name + "`:\n" + authorization_url)
        if self.callback and self.can_open_browser():
            # Launched, not awaited: `webbrowser.open` may block on the launcher, and neither the
            # wait for the callback nor a shutdown should wait on it. The link above is the path
            # that always works.
            threading.Thread(target=webbrowser.open, args=(authorization_url,), name="wizolt-oauth-browser", daemon=True).start()

    @staticmethod
    def can_open_browser() -> bool:
        """Whether a graphical browser can exist here.

        Without a display, `webbrowser` falls back to a console browser (lynx, w3m, www-browser)
        and waits for it to exit -- on the very terminal wizolt is drawing -- so a login over SSH or
        in a container shows the link instead."""
        if sys.platform in ("darwin", "win32"):
            return True
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))

    async def receive(self) -> AuthorizationCodeResult:
        if self.interactive and self.read_callback:
            url = (await asyncio.wait_for(self.read_callback(), self.callback_timeout)).strip()
            target, _, query = url.partition("?")
            if target != self.redirect_uri or "#" in url or not url.isprintable():
                raise ValueError("Unexpected OAuth callback URL")
            return parse_callback(query)
        assert self.callback is not None, "only an interactive login redirects"
        return await self.callback.wait(self.callback_timeout)

    async def aclose(self) -> None:
        """Release the reserved callback port when the login never reached the browser."""
        if self.callback is not None:
            await self.callback.close()
