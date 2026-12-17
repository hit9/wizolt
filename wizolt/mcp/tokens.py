"""Filesystem-backed token storage for MCP OAuth credentials."""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
import time
from typing import TYPE_CHECKING, ClassVar

from wizolt.base import Json, run_blocking

if TYPE_CHECKING:
    from mcp.shared.auth import OAuthClientInformationFull, OAuthToken


# RFC 7591: the method a client that requests none is registered with, and what an older wizolt
# login therefore stores on servers that follow the default.
LEGACY_AUTH_METHOD = "client_secret_basic"
LEGACY_REGISTRATION_COLLECTION = "mcp-oauth-registration-policy"


class MCPFileTokenStore:
    DEFAULT_COLLECTION = "default_collection"
    _locks: ClassVar[dict[str, threading.Lock]] = {}
    _locks_guard: ClassVar[threading.Lock] = threading.Lock()

    def __init__(self, path: str):
        self.path = os.path.abspath(os.path.expanduser(path))
        with self._locks_guard:
            self.lock = self._locks.setdefault(self.path, threading.Lock())

    @classmethod
    def for_data_dir(cls, directory: str) -> MCPFileTokenStore:
        return cls(os.path.join(directory, "mcp-oauth", "tokens.json"))

    @contextlib.contextmanager
    def transaction(self):
        """Hold the store for one read-modify-write, against this process and every other.

        Every wizolt process shares one token file, and each write reads it, changes one entry, and
        replaces it. With only a thread lock, two processes read the same version and the later
        replace dropped the other's login; both also staged into the same `.tmp`, so one's rename
        could fail -- failing a login -- or publish the other's half-written file. An exclusive
        `flock` on a sibling `.lock` file, never unlinked, serializes them. It is held for one small
        JSON read and write, on a worker thread."""
        with self.lock:
            directory = os.path.dirname(self.path)
            os.makedirs(directory, mode=0o700, exist_ok=True)
            fd = os.open(self.path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield
            finally:
                os.close(fd)  # closing the descriptor releases the flock

    def token_key(self, server_url: str, suffix: str) -> str:
        return server_url.rstrip("/") + suffix

    async def has_server_tokens(self, server_url: str) -> bool:
        return await run_blocking(lambda: self._has_server_tokens_sync(server_url))

    async def clear_server(self, server_url: str) -> None:
        await run_blocking(lambda: self._clear_server_sync(server_url))

    def _has_server_tokens_sync(self, server_url: str) -> bool:
        key = self.token_key(server_url, "/tokens")
        collection = "mcp-oauth-token"
        with self.transaction():
            entry = self.load().get(collection, {}).get(key)
            return bool(entry and not self.expired(entry))

    def _clear_server_sync(self, server_url: str) -> None:
        with self.transaction():
            data = self.load()
            self._drop_server_entries(data, server_url)
            self.save(data)

    async def drop_legacy_registration(self, server_url: str) -> bool:
        """Drop credentials registered before wizolt asked for a public client at the token endpoint.

        RFC 7591 registers a client that requests no `token_endpoint_auth_method` as
        `client_secret_basic`, so an older wizolt login holds secret-based credentials. Its token
        requests then send that secret in the Authorization header while a `client_id` stays in the
        body, which strict servers refuse, and only a fresh registration fixes it -- the user must
        not have to delete the token file. Dropping the credentials here makes the next login
        register the server again under the current policy.

        A server may still register the client with a secret method whatever is asked. Every
        registration this policy makes is marked when stored (`MCPServerTokens.set_client_info`),
        so only unmarked secret credentials -- an older wizolt's -- are dropped, never the fresh
        ones a login just obtained."""

        return await run_blocking(lambda: self._drop_legacy_registration_sync(server_url))

    def _drop_legacy_registration_sync(self, server_url: str) -> bool:
        policy_key = self.token_key(server_url, "/registration_policy")
        client_key = self.token_key(server_url, "/client_info")
        with self.transaction():
            data = self.load()
            if data.get(LEGACY_REGISTRATION_COLLECTION, {}).get(policy_key):
                return False
            client_info = (data.get("mcp-oauth-client-info", {}).get(client_key) or {}).get("value")
            if not isinstance(client_info, dict) or client_info.get("token_endpoint_auth_method") != LEGACY_AUTH_METHOD:
                return False
            self._drop_server_entries(data, server_url)
            data.setdefault(LEGACY_REGISTRATION_COLLECTION, {})[policy_key] = {"value": {"replaced_auth_method": LEGACY_AUTH_METHOD}, "expires_at": None}
            self.save(data)
            return True

    def _drop_server_entries(self, data: dict[str, dict[str, Json]], server_url: str) -> None:
        """Remove one server's whole credential set from a loaded store."""
        for collection, key in (
            ("mcp-oauth-token", self.token_key(server_url, "/tokens")),
            ("mcp-oauth-client-info", self.token_key(server_url, "/client_info")),
            ("mcp-oauth-token-expiry", self.token_key(server_url, "/token_expiry")),
        ):
            data.get(collection, {}).pop(key, None)

    async def get(self, key: str, *, collection: str | None = None) -> Json | None:
        (value,) = await self.read_entries((collection or self.DEFAULT_COLLECTION, key))
        return value

    async def read_entries(self, *keys: tuple[str, str]) -> list[Json | None]:
        def read() -> list[Json | None]:
            with self.transaction():
                data = self.load()
                values = []
                changed = False
                for collection, key in keys:
                    entries = data.get(collection, {})
                    entry = entries.get(key)
                    if entry is not None and self.expired(entry):
                        del entries[key]
                        entry = None
                        changed = True
                    value = entry.get("value") if entry else None
                    values.append(value if isinstance(value, dict) else None)
                if changed:
                    self.save(data)
                return values

        return await run_blocking(read)

    async def put(self, key: str, value: Json, *, collection: str | None = None, ttl: float | None = None) -> None:
        await self.write_entries({(collection or self.DEFAULT_COLLECTION, key): value}, ttl=ttl)

    async def write_entries(self, entries: dict[tuple[str, str], Json], *, ttl: float | None) -> None:
        def write() -> None:
            expires_at = time.time() + ttl if ttl is not None else None
            with self.transaction():
                data = self.load()
                for (collection, key), value in entries.items():
                    data.setdefault(collection, {})[key] = {"value": value, "expires_at": expires_at}
                self.save(data)

        await run_blocking(write)

    async def delete(self, key: str, *, collection: str | None = None) -> bool:
        return await run_blocking(lambda: self._delete_sync(key, collection=collection or self.DEFAULT_COLLECTION))

    def _delete_sync(self, key: str, *, collection: str) -> bool:
        with self.transaction():
            data = self.load()
            removed = data.get(collection, {}).pop(key, None) is not None
            if removed:
                self.save(data)
            return removed

    @staticmethod
    def expired(entry: Json) -> bool:
        expires_at = entry.get("expires_at")
        return isinstance(expires_at, int | float) and expires_at <= time.time()

    def load(self) -> dict[str, dict[str, Json]]:
        try:
            with open(self.path, encoding="utf-8") as file:
                data = json.load(file)
        except FileNotFoundError:
            return {}
        except (OSError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def save(self, data: dict[str, dict[str, Json]]) -> None:
        directory = os.path.dirname(self.path)
        os.makedirs(directory, mode=0o700, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(directory, 0o700)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            try:
                file = os.fdopen(fd, "w", encoding="utf-8")
            except Exception:
                # os.fdopen doesn't close fd on failure; do it ourselves so the descriptor doesn't leak.
                os.close(fd)
                raise
            with file:
                json.dump(data, file, ensure_ascii=False, sort_keys=True)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        os.replace(tmp, self.path)
        with contextlib.suppress(OSError):
            os.chmod(self.path, 0o600)


class MCPServerTokens:
    """One server's view of the store, in the shape the MCP SDK's `TokenStorage` protocol calls.

    The keys and collections are the ones fastmcp wrote, so a login made before the switch to the
    SDK still loads. The absolute expiry is kept beside the token because the token's own
    `expires_in` is relative to when it was issued and means nothing after a restart."""

    TOKEN_TTL: ClassVar[int] = 60 * 60 * 24 * 365  # the refresh token may outlive the access token

    def __init__(self, store: MCPFileTokenStore, server_url: str):
        self.store = store
        self.server_url = server_url
        self.token_key = ("mcp-oauth-token", store.token_key(server_url, "/tokens"))
        self.expiry_key = ("mcp-oauth-token-expiry", store.token_key(server_url, "/token_expiry"))

    async def status(self) -> str:
        """Local credential state only. Never contact a server or start a refresh."""
        if not os.path.exists(self.store.path):
            return "logged_out"
        value, expiry = await self.store.read_entries(self.token_key, self.expiry_key)
        if not value or not value.get("access_token"):
            return "logged_out"
        expires_at = (expiry or {}).get("expires_at")
        if isinstance(expires_at, int | float) and expires_at <= time.time():
            return "refreshable" if value.get("refresh_token") else "expired"
        return "logged_in"

    async def load_tokens(self) -> tuple[OAuthToken | None, float | None]:
        """Read one generation of credentials from the two legacy storage entries."""
        from mcp.shared.auth import OAuthToken

        value, expiry = await self.store.read_entries(self.token_key, self.expiry_key)
        expires_at = (expiry or {}).get("expires_at")
        tokens = OAuthToken.model_validate(value) if value else None
        return tokens, float(expires_at) if isinstance(expires_at, int | float) else None

    async def get_tokens(self) -> OAuthToken | None:
        tokens, _ = await self.load_tokens()
        return tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        expires_at = time.time() + tokens.expires_in if tokens.expires_in is not None else None
        await self.store.write_entries({self.token_key: tokens.model_dump(mode="json"), self.expiry_key: {"expires_at": expires_at}}, ttl=self.TOKEN_TTL)

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        from mcp.shared.auth import OAuthClientInformationFull

        value = await self.store.get(self.store.token_key(self.server_url, "/client_info"), collection="mcp-oauth-client-info")
        return OAuthClientInformationFull.model_validate(value) if value else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        # Mark the registration as made under the current policy before the credentials land, so
        # a concurrent initialization never mistakes a server-forced secret method for a legacy
        # one; see `MCPFileTokenStore.drop_legacy_registration`.
        await self.store.put(
            self.store.token_key(self.server_url, "/registration_policy"),
            {"auth_method": client_info.token_endpoint_auth_method},
            collection=LEGACY_REGISTRATION_COLLECTION,
        )
        expires_at = client_info.client_secret_expires_at
        await self.store.put(
            self.store.token_key(self.server_url, "/client_info"),
            client_info.model_dump(mode="json"),
            collection="mcp-oauth-client-info",
            ttl=expires_at - time.time() if expires_at else None,
        )

    async def drop_legacy_registration(self) -> bool:
        """Drop this server's stored credentials when they predate the public-client request; see
        `MCPFileTokenStore.drop_legacy_registration`. True when they were dropped."""

        return await self.store.drop_legacy_registration(self.server_url)
