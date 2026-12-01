"""MCP OAuth: wizolt registers as a public client and sends one authentication method per token request."""

import asyncio
import json
from urllib.parse import parse_qs

from mcp.client.auth.utils import create_client_registration_request
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from wizolt.mcp import MCPFileTokenStore
from wizolt.mcp.oauth import WizoltOAuth
from wizolt.mcp.tokens import MCPServerTokens

URL = "https://mcp.sentry.dev/mcp"
METABASE_URL = "https://metabase.orionarm.ai/mcp"


def oauth_provider(store: MCPFileTokenStore, *, interactive: bool = False, url: str = URL) -> WizoltOAuth:
    return WizoltOAuth("sentry", url, MCPServerTokens(store, url), interactive=interactive, notify=None, callback_timeout=5, refresh_gate=asyncio.Lock())


def client_info(method: str) -> OAuthClientInformationFull:
    return OAuthClientInformationFull(
        client_id="cid",
        client_secret=None if method == "none" else "s3cret",
        token_endpoint_auth_method=method,
        redirect_uris=["http://localhost:1/callback"],
    )


async def seed_legacy_client_info(store: MCPFileTokenStore, url: str, method: str) -> None:
    """Store client info the way an older wizolt wrote it: no registration-policy marker."""
    await store.put(store.token_key(url, "/client_info"), client_info(method).model_dump(mode="json"), collection="mcp-oauth-client-info")


async def test_registration_requests_a_public_client(tmp_path):
    """RFC 7591 defaults an unrequested method to `client_secret_basic`; asking for `none` is what
    keeps the server from issuing a secret the token request must authenticate with."""
    provider = oauth_provider(MCPFileTokenStore(str(tmp_path / "tokens.json")))
    metadata = provider.context.client_metadata

    assert metadata.token_endpoint_auth_method == "none"
    request = create_client_registration_request(None, metadata, "https://mcp.sentry.dev")
    assert json.loads(request.content)["token_endpoint_auth_method"] == "none"


async def test_basic_client_authentication_drops_the_body_client_id(tmp_path):
    """A server that registers the client with a secret anyway gets one authentication method: the
    SDK leaves `client_id` in the body beside its Basic header, which strict servers reject."""
    provider = oauth_provider(MCPFileTokenStore(str(tmp_path / "tokens.json")))
    provider.context.client_info = client_info("client_secret_basic")

    request = await provider._exchange_token_authorization_code("code", "verifier")

    assert request.headers["authorization"].startswith("Basic ")
    assert "client_id" not in parse_qs(request.content.decode())


async def test_public_client_authentication_sends_the_body_client_id_only(tmp_path):
    provider = oauth_provider(MCPFileTokenStore(str(tmp_path / "tokens.json")))
    provider.context.client_info = client_info("none")

    request = await provider._exchange_token_authorization_code("code", "verifier")

    assert "authorization" not in request.headers
    assert parse_qs(request.content.decode())["client_id"] == ["cid"]


async def test_basic_client_refresh_drops_the_body_client_id(tmp_path):
    """The refresh request carries the same two methods as the code exchange; it gets the same fix."""
    provider = oauth_provider(MCPFileTokenStore(str(tmp_path / "tokens.json")))
    provider.context.client_info = client_info("client_secret_basic")
    provider.context.current_tokens = OAuthToken(access_token="a", refresh_token="r")

    request = await provider._refresh_token()

    assert request.headers["authorization"].startswith("Basic ")
    assert "client_id" not in parse_qs(request.content.decode())


async def test_public_client_refresh_keeps_the_body_client_id(tmp_path):
    provider = oauth_provider(MCPFileTokenStore(str(tmp_path / "tokens.json")))
    provider.context.client_info = client_info("none")
    provider.context.current_tokens = OAuthToken(access_token="a", refresh_token="r")

    request = await provider._refresh_token()

    assert "authorization" not in request.headers
    assert parse_qs(request.content.decode())["client_id"] == ["cid"]


async def test_legacy_secret_registration_is_replaced_before_it_is_used(tmp_path):
    """A login stored before wizolt asked for a public client carries `client_secret_basic`, and its
    token requests are the ones servers refuse. It is dropped at initialization so the next login
    registers the server again -- no token file to delete by hand."""
    store = MCPFileTokenStore(str(tmp_path / "tokens.json"))
    tokens = MCPServerTokens(store, URL)
    await tokens.set_tokens(OAuthToken(access_token="a", expires_in=3600, refresh_token="r"))
    await seed_legacy_client_info(store, URL, "client_secret_basic")
    provider = oauth_provider(store, interactive=True)
    try:
        await provider._initialize()
    finally:
        await provider.aclose()

    assert provider.context.client_info is None
    assert await tokens.load_tokens() == (None, None)


async def test_a_fresh_secret_registration_is_kept(tmp_path):
    """Some servers register a secret method whatever the client asks for. The flow marks what it
    stores, so the next initialization keeps the login just made instead of dropping it as legacy."""
    store = MCPFileTokenStore(str(tmp_path / "tokens.json"))
    tokens = MCPServerTokens(store, URL)
    provider = oauth_provider(store, interactive=True)
    try:
        await provider._initialize()  # nothing stored yet: nothing to drop, no marker written
        # What the flow stores when the server forces a secret method despite the public request.
        await tokens.set_client_info(client_info("client_secret_basic"))
        await tokens.set_tokens(OAuthToken(access_token="fresh", expires_in=3600, refresh_token="r2"))
    finally:
        await provider.aclose()

    provider = oauth_provider(store, interactive=True)
    try:
        await provider._initialize()
    finally:
        await provider.aclose()

    assert provider.context.client_info.client_id == "cid"
    assert (await tokens.load_tokens())[0].access_token == "fresh"


async def test_concurrent_initializations_drop_legacy_credentials_once(tmp_path):
    """Operations on a server run concurrently, in this process and others sharing the token file:
    the transaction and the marker let exactly one of them replace the legacy credentials."""
    store = MCPFileTokenStore(str(tmp_path / "tokens.json"))
    tokens = MCPServerTokens(store, URL)
    await tokens.set_tokens(OAuthToken(access_token="a", expires_in=3600, refresh_token="r"))
    await seed_legacy_client_info(store, URL, "client_secret_basic")

    results = await asyncio.gather(*(store.drop_legacy_registration(URL) for _ in range(4)))

    assert results.count(True) == 1


async def test_public_client_credentials_survive_initialization(tmp_path):
    """A server already registered with `none` keeps its login; the cleanup is for secret methods."""
    store = MCPFileTokenStore(str(tmp_path / "tokens.json"))
    tokens = MCPServerTokens(store, METABASE_URL)
    await tokens.set_client_info(client_info("none"))
    await tokens.set_tokens(OAuthToken(access_token="a", expires_in=3600, refresh_token="r"))
    provider = oauth_provider(store, url=METABASE_URL)

    await provider._initialize()

    assert provider.context.client_info.client_id == "cid"
    assert (await tokens.load_tokens())[0].access_token == "a"
