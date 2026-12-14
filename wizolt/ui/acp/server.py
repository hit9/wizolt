"""ACP v1 agent side: protocol methods over one connection, one wizolt session per sessionId.

The server owns session assembly and the fixed shutdown order (stop new turns, cancel and await
the active turn, close agent resources, release the lease). It drives `Agent.run` directly on the
connection's loop -- the embedding boundary DESIGN.md describes -- and never imports the terminal
stack. Capabilities are declared honestly: baseline chat, tools, approval and cancel, session
load/list/resume/close, approval modes, model switching, slash commands and image prompts;
`_session/steering` appends to the running turn only; elicitation is used when the client supports it, and client fs/terminal are not advertised.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from wizolt.agent.engine import Agent
from wizolt.agent.lifecycle import close_agent_resources, create_session, load_session
from wizolt.base import ConfigError, WizoltError, __version__, run_blocking
from wizolt.config import PROVIDER_API_CHOICES, Config, ConfigFile, RuntimeSettings
from wizolt.image import IMAGE_MARKER, MAX_IMAGE_BYTES, ImageRef, UserInput
from wizolt.model import ModelClient
from wizolt.model.discovery import discover_models
from wizolt.providers.sync import CatalogRuntime
from wizolt.session import SessionBusyError, SessionSnapshotStore
from wizolt.session.overrides import apply_set_value, realign_reasoning, record_provider_override
from wizolt.ui.acp.bridge import AcpBridge
from wizolt.ui.acp.transport import INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, Connection, RpcError
from wizolt.ui.reports import catalog_status, config_report, skills_listing

if TYPE_CHECKING:
    from wizolt.agent.subagents import AgentEntry, Subagents
    from wizolt.config import ProviderConfig
    from wizolt.session import QueuedInput, Session

PROTOCOL_VERSION = 1

# Approval modes map to the runtime yolo toggle; the runner reads it live on each tool call.
_MODES = (
    {"id": "default", "name": "Default", "description": "Approve mutating tools before they run"},
    {"id": "yolo", "name": "YOLO", "description": "Auto-approve mutating tools"},
)
# The commands this frontend can run without a terminal picker; invoked as "/name args" prompts.
_COMMANDS = (
    {"name": "model", "description": "Switch the active model", "input": {"hint": "model name"}},
    {"name": "provider", "description": "Switch the active provider", "input": {"hint": "provider name"}},
    {"name": "reason", "description": "Set the reasoning effort", "input": {"hint": "effort level"}},
    {"name": "api", "description": "Set the request API wire", "input": {"hint": "auto|chat|responses|anthropic"}},
    {"name": "yolo", "description": "Toggle auto-approval of mutating tools"},
    {"name": "strict", "description": "Toggle strict tool calling"},
    {"name": "status", "description": "Show model, context usage and mode"},
    {"name": "name", "description": "Show or set the session name", "input": {"hint": "name"}},
    {"name": "language", "description": "Show or set the reply language", "input": {"hint": "language or auto"}},
    {"name": "set", "description": "Set a runtime config key", "input": {"hint": "KEY VALUE"}},
    {"name": "ps", "description": "List active background jobs"},
    {"name": "mcp", "description": "MCP server status, or /mcp tools [server]"},
    {"name": "skills", "description": "List installed skills"},
    {"name": "config", "description": "Show the effective provider and runtime config"},
    {"name": "catalog", "description": "Show the active provider catalog status"},
    {"name": "models", "description": "Discover the provider's remote models"},
    {"name": "compact", "description": "Compact the conversation context at the next turn"},
)


@dataclass
class _Entry:
    session: Session
    agent: Agent
    bridge: AcpBridge
    discovery: asyncio.Task | None = None
    turn: asyncio.Task | None = None
    prompts: set[asyncio.Task] = field(default_factory=set)
    config_writes: set[asyncio.Task] = field(default_factory=set)
    refreshes: set[asyncio.Task] = field(default_factory=set)

    def cancel_prompts(self) -> None:
        # A second cancellation can interrupt an async cleanup already unwinding.
        tasks = self.prompts if self.turn is None else self.prompts | {self.turn}
        for task in tasks:
            if not task.cancelling():
                task.cancel()


class AcpSubagents:
    """Wire the subagent group's seams to ACP: announce each child on its parent, route the child's
    events through its own bridge, and drive child turns with ``Agent.run``. Reuses the group's
    existing ``on_created``/``on_changed``/``on_archived``/``driver`` callbacks -- the terminal wires
    the same seams, so the subagent core is unchanged."""

    def __init__(self, connection: Connection, group: Subagents, bridge_factory: Callable[[Agent], AcpBridge]):
        self._connection = connection
        self._group = group
        self._bridge_factory = bridge_factory
        self._bridges: dict[str, AcpBridge] = {}
        group.on_created = self._attach
        group.on_changed = self._changed
        group.on_archived = self._archived
        group.driver = self._drive

    async def _attach(self, agent: Agent) -> None:
        session = agent.session
        self._bridges[session.uid] = self._bridge_factory(agent)
        entry = self._group.entry(session.uid)
        self._announce(entry.parent, {"sessionUpdate": "subagent_update", "sessionId": session.uid, "title": session.agent_name, "cwd": session.cwd})

    def _changed(self, entry: AgentEntry) -> None:
        uid = entry.agent.session.uid
        if uid in self._bridges:
            self._announce(entry.parent, {"sessionUpdate": "subagent_update", "sessionId": uid})

    async def _archived(self, uid: str) -> None:
        self._bridges.pop(uid, None)

    async def _drive(self, agent: Agent, queued: QueuedInput) -> None:
        await self._bridges[agent.session.uid].run_turn(queued.user_input())

    def _announce(self, parent: str, update: dict) -> None:
        self._connection.send_notification("session/update", {"sessionId": parent, "update": update})


class AcpServer:
    def __init__(self, connection: Connection | None = None, *, config_path: str | None = None, yolo: bool = False):
        self._connection = connection
        self._config_path = config_path
        self._yolo = yolo
        self._subagents = False
        self._elicitation = False
        self._notices = False
        self._compaction = False
        self._sessions: dict[str, _Entry] = {}
        self._discovered_models: dict[str, tuple[str, ...]] = {}
        self._model_lookups: dict[str, asyncio.Task] = {}
        self._closing: set[asyncio.Task] = set()

    async def serve(self) -> None:
        """Own the connection lifecycle: wire stdio, serve until the peer closes, then shut down."""
        if self._connection is None:
            self._connection = Connection(self.handle_request, self.handle_notification)
        await self._connection.start()
        try:
            await self._connection.serve()
        finally:
            await self.close()

    async def handle_request(self, method: str, params: dict) -> Any:
        if method == "initialize":
            return self._initialize(params)
        if method == "session/new":
            return await self._session_new(params)
        if method == "session/prompt":
            return await self._session_prompt(params)
        if method == "_session/steering":
            return self._session_steering(params)
        if method == "session/list":
            return await self._session_list(params)
        if method == "session/load":
            return await self._restore_session(params, replay=True)
        if method == "session/resume":
            return await self._restore_session(params, replay=False)
        if method == "session/close":
            return await self._session_close(params)
        if method == "session/delete":
            return await self._session_delete(params)
        if method == "session/set_mode":
            return self._session_set_mode(params)
        if method == "session/set_config_option":
            return await self._session_set_config_option(params)
        raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def handle_notification(self, method: str, params: dict) -> None:
        if method == "session/cancel":
            entry = self._sessions.get(str(params.get("sessionId", "")))
            if entry is not None:
                entry.cancel_prompts()
        # `notifications/initialized` and any other notification need no response.

    def _initialize(self, params: dict) -> dict:
        client = params.get("clientCapabilities") or {}
        self._elicitation = (client.get("elicitation") or {}).get("form") is not None
        self._subagents = client.get("subagents") is not None
        session_caps = client.get("session") or {}
        self._notices = session_caps.get("notices") is not None
        self._compaction = session_caps.get("compaction") is not None
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "agentCapabilities": {
                "loadSession": True,
                "sessionCapabilities": {"list": {}, "resume": {}, "close": {}, "delete": {}},
                "promptCapabilities": {"image": True, "audio": False, "embeddedContext": True},
            },
            "authMethods": [],
            "agentInfo": {"name": "wizolt", "version": __version__},
            "_meta": {"steering": {"supported": True, "idleBehavior": "promptRequired"}},
        }

    def _session_steering(self, params: dict) -> dict:
        """Append text to the running turn only. An idle, ended or cancelling turn leaves the
        input unconsumed (`promptRequired`): starting the next turn stays the client's decision,
        unlike session/prompt. Plain user text -- no slash commands, answers or approvals."""
        entry = self._sessions.get(str(params.get("sessionId", "")))
        if entry is None:
            raise RpcError(INVALID_PARAMS, "Unknown session")
        blocks = params.get("prompt")
        if not isinstance(blocks, list) or len(blocks) != 1 or not isinstance(blocks[0], dict):
            raise RpcError(INVALID_PARAMS, "steering requires a single text content block")
        block = blocks[0]
        if block.get("type") != "text":
            raise RpcError(INVALID_PARAMS, f"Unsupported steering content block: {block.get('type')}")
        text = block.get("text")
        if not isinstance(text, str) or not text.strip():
            raise RpcError(INVALID_PARAMS, "steering text must be a non-empty string")
        try:
            UserInput(text)  # stray image/paste markers would abort the turn's pending drain later
        except ValueError as error:
            raise RpcError(INVALID_PARAMS, str(error)) from error
        meta = params.get("_meta") or {}
        if not isinstance(meta, dict):
            raise RpcError(INVALID_PARAMS, "_meta must be an object")
        steering_meta = meta.get("steering") or {}
        if not isinstance(steering_meta, dict):
            raise RpcError(INVALID_PARAMS, "_meta.steering must be an object")
        behavior = steering_meta.get("idleBehavior", "promptRequired")
        if behavior != "promptRequired":
            raise RpcError(INVALID_PARAMS, f"Unsupported steering idleBehavior: {behavior}")
        # Check-and-enqueue shares one event loop step (no await in between), so a turn cannot
        # end mid-check and swallow the input into a fresh turn. Mirrors the headless _steer.
        if entry.turn is None or entry.turn.done() or entry.turn.cancelling():
            return {"outcome": "promptRequired", "reason": "noRunningTurn"}
        entry.session.enqueue_user_input(text, steering=True)
        return {"outcome": "injected"}

    async def _session_new(self, params: dict) -> dict:
        cwd = self._cwd(params)
        session = create_session(path=self._config_path, yolo=self._yolo, cwd=cwd)
        return await self._open_session(session, replay=False)

    @staticmethod
    def _cwd(params: dict) -> str:
        cwd = params.get("cwd")
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            raise RpcError(INVALID_PARAMS, "session requires an absolute cwd")
        return cwd

    def _bridge(self, agent: Agent) -> AcpBridge:
        assert self._connection is not None
        agent.session.ask_available = self._elicitation
        agent.session.next_hints_available = False
        return AcpBridge(self._connection, agent.session.uid, agent, elicitation=self._elicitation, notices=self._notices, compaction=self._compaction)

    async def _open_session(self, session: Session, *, replay: bool) -> dict:
        assert self._connection is not None
        entry = None
        try:
            session.ensure_ownership()
            agent = Agent(session)
            entry = _Entry(session, agent, self._bridge(agent))
            if self._subagents and session.subagents is not None:
                AcpSubagents(self._connection, session.subagents, self._bridge)
            if session.resumed:
                # A persisted steering note belonged to a turn that no longer exists; it must not
                # ride the restored session's first prompt.
                session.pending_user_inputs = [item for item in session.pending_user_inputs if not item.steering]
                if session.subagents is not None:
                    await session.subagents.restore()
            elif session.skills is not None:
                await run_blocking(session.skills.reload)
            entry.discovery = asyncio.create_task(self._discover_mcp(session))
            await agent.start_session()
            if replay:
                entry.bridge.replay_history()
            # The first configOptions must already offer the provider's discovered models, so a
            # client can pick one before its first prompt. Discovery is bounded (up to 10 seconds) and falls back to the configured list on failure.
            await self._refresh_models(session)
            self._announce_commands(session.uid)
            result = {"modes": self._modes_state(session), "configOptions": self._config_options(session)}
            if not session.resumed:
                result["sessionId"] = session.uid
        except BaseException:
            if entry is None:
                session.close()
            else:
                await self._settle_entry(entry)
            raise
        self._sessions[session.uid] = entry
        return result

    async def _discover_mcp(self, session: Session) -> None:
        if session.mcp is not None:
            await session.mcp.discover_auto()

    async def _session_prompt(self, params: dict) -> dict:
        entry = self._sessions.get(str(params.get("sessionId", "")))
        if entry is None:
            raise RpcError(INVALID_PARAMS, "Unknown session")
        task = asyncio.create_task(self._dispatch_prompt(entry, params.get("prompt")))
        entry.prompts.add(task)
        try:
            return await task
        except asyncio.CancelledError:
            # The turn owns model/tool cleanup. Its response follows the final updates.
            if entry.turn is not None and entry.turn.cancelling():
                await asyncio.gather(entry.turn, return_exceptions=True)
            return {"stopReason": "cancelled"}
        finally:
            entry.prompts.discard(task)

    async def _dispatch_prompt(self, entry: _Entry, blocks: object) -> dict:
        if not isinstance(blocks, list) or not all(isinstance(block, dict) for block in blocks):
            raise RpcError(INVALID_PARAMS, "prompt requires a list of content blocks")
        user_input = await self._prompt_input(entry.session, blocks)
        if self._sessions.get(entry.session.uid) is not entry:
            raise RpcError(INVALID_PARAMS, "Session closed")
        if len(blocks) == 1 and blocks[0].get("type") == "text" and user_input.startswith("/"):
            return await self._run_command(entry, user_input)
        if entry.turn is None or entry.turn.done():
            entry.turn = asyncio.create_task(self._run_prompt(entry, user_input))
        else:
            entry.session.enqueue_user_input(user_input)
        return await asyncio.shield(entry.turn)

    async def _run_prompt(self, entry: _Entry, user_input: UserInput) -> dict:
        try:
            while True:
                await entry.bridge.run_turn(user_input)
                # Input can arrive after the last model request has claimed the inbox.
                pending = next((item for item in entry.session.pending_user_inputs if not item.next_turn and not item.commands), None)
                if pending is None:
                    return {"stopReason": "end_turn"}
                entry.session.pending_user_inputs.remove(pending)
                user_input = pending.user_input()
        except asyncio.CancelledError:
            return {"stopReason": "cancelled"}
        except Exception as error:
            raise RpcError(-32603, str(error)) from error
        finally:
            # Steering notes belong to this turn alone: a cancelled or failed turn must not leave
            # them queued for the next prompt. session/prompt follow-ups keep their queue.
            entry.session.pending_user_inputs = [item for item in entry.session.pending_user_inputs if not item.steering]

    async def _prompt_input(self, session: Session, blocks: list) -> UserInput:
        parts: list[str] = []
        images: list[ImageRef] = []
        for block in blocks:
            kind = block.get("type")
            if kind == "text":
                parts.append(str(block.get("text", "")))
            elif kind == "image":
                images.append(await self._load_image(session, block))
                parts.append(IMAGE_MARKER)
            elif kind == "resource_link":
                parts.append(f"[resource: {block.get('name', '')}]({block.get('uri', '')})")
            elif kind == "resource":
                resource = block.get("resource") or {}
                if not isinstance(resource, dict):
                    raise RpcError(INVALID_PARAMS, "resource must be an object")
                if isinstance(resource.get("text"), str):
                    parts.append(str(resource["text"]))
                elif "blob" in resource and str(resource.get("mimeType", "")).startswith("image/"):
                    images.append(await self._load_image(session, {"data": resource["blob"]}))
                    parts.append(IMAGE_MARKER)
                else:
                    raise RpcError(INVALID_PARAMS, "Expected a text or image resource")
            else:
                raise RpcError(INVALID_PARAMS, f"Unsupported content block: {kind}")
        text = "\n\n".join(part for part in parts if part)
        try:
            return UserInput(text, tuple(images))
        except ValueError as error:
            raise RpcError(INVALID_PARAMS, str(error)) from error

    async def _load_image(self, session: Session, block: dict) -> ImageRef:
        """Decode an ACP image block into a stored session asset through a temporary file the
        image pipeline inspects and copies; the returned ref owns no source path afterwards."""
        data = block.get("data")
        if not isinstance(data, str) or not data:
            raise RpcError(INVALID_PARAMS, "image block requires base64 data")
        if len(data) > 4 * ((MAX_IMAGE_BYTES + 2) // 3):
            raise RpcError(INVALID_PARAMS, "Image exceeds the size limit")
        with tempfile.NamedTemporaryFile(prefix="acp-image-") as source:

            def decode() -> None:
                try:
                    source.write(base64.b64decode(data, validate=True))
                except ValueError as error:
                    raise RpcError(INVALID_PARAMS, "image block data is not valid base64") from error
                source.flush()

            await run_blocking(decode)
            try:
                return await session.images.load(source.name)
            except WizoltError as error:
                raise RpcError(INVALID_PARAMS, str(error)) from error

    def _load_config(self) -> tuple[Config, RuntimeSettings, CatalogRuntime]:
        data = ConfigFile.load(self._config_path)
        catalog = CatalogRuntime(Config.data_dir_from(data))
        config = Config.from_dict(data, policy=catalog.policy, path=ConfigFile.resolve_path(self._config_path))
        settings = RuntimeSettings.from_dict(data, yolo=self._yolo)
        return config, settings, catalog

    async def _session_list(self, params: dict) -> dict:
        data = ConfigFile.load(self._config_path)
        data_dir = Config.data_dir_from(data)
        cwd = str(params.get("cwd") or "")
        entries = await run_blocking(lambda: SessionSnapshotStore.list_sessions(data_dir, cwd, all_projects=not cwd))
        sessions = [
            {
                "sessionId": entry.uid,
                "cwd": entry.cwd,
                "title": entry.label(),
                "updatedAt": datetime.fromtimestamp(entry.updated_at, tz=UTC).isoformat(),
            }
            for entry in entries
        ]
        return {"sessions": sessions}

    async def _restore_session(self, params: dict, *, replay: bool) -> dict:
        """session/load (replay the transcript) and session/resume (restore context only) share
        assembly; load_session takes the writable lease and reloads skills before returning."""
        cwd = self._cwd(params)
        session_id = str(params.get("sessionId") or "")
        if not session_id or os.path.basename(session_id) != session_id:
            raise RpcError(INVALID_PARAMS, "session requires a sessionId and an absolute cwd")
        if session_id in self._sessions:
            raise RpcError(INVALID_REQUEST, "Session already active")
        assert self._connection is not None
        config, settings, catalog = self._load_config()
        try:
            session = load_session(session_id, config=config, settings=settings, cwd=cwd, catalog=catalog, project_only=True)
        except SessionBusyError as error:
            raise RpcError(INVALID_REQUEST, str(error)) from error
        except WizoltError as error:
            raise RpcError(INVALID_PARAMS, str(error)) from error
        return await self._open_session(session, replay=replay)

    def _modes_state(self, session: Session) -> dict:
        return {
            "currentModeId": "yolo" if session.settings.yolo else "default",
            "availableModes": [dict(mode) for mode in _MODES],
        }

    def _config_options(self, session: Session) -> list[dict]:
        provider = session.config.provider
        discovered = self._discovered_models.get(self._models_key(session), ())
        models = [m for m in dict.fromkeys([*provider.available_models, *discovered, provider.model]) if m]
        return [
            self._select("model", "Model", provider.model, models, "model"),
            self._select("provider", "Provider", session.config.active_provider, list(session.config.providers)),
            self._select("reasoning", "Reasoning", provider.reasoning, session.policy.reasoning_choices(provider)),
            self._select("api", "API", provider.api, PROVIDER_API_CHOICES),
        ]

    @staticmethod
    def _models_key(session: Session) -> str:
        # The /models listing depends on the endpoint, the credentials, the wire and the entry's
        # own headers. Hash the identity so the cache never holds a printable copy of the key.
        provider = session.config.provider
        resolved = session.policy.resolve(provider)
        headers = ModelClient.request_headers(provider, resolved.headers, session.uid)
        identity = json.dumps([resolved.base_url, provider.key, provider.api, headers], sort_keys=True)
        return hashlib.sha256(identity.encode()).hexdigest()

    async def _refresh_models(self, session: Session, *, force: bool = False) -> tuple[str, ...] | None:
        """Cache the provider's discovered models for the option list. Best-effort: a failure
        caches nothing, so the configured models remain and a later provider switch retries;
        ``force`` refetches but keeps the last good entry on failure. Concurrent callers share
        one in-flight listing per provider identity."""
        provider = session.config.provider
        key = self._models_key(session)
        if not force and key in self._discovered_models:
            return self._discovered_models[key]
        lookup = self._model_lookups.get(key)
        if lookup is None:
            # A snapshot: the entry stays mutable while the listing is in flight, and the
            # cache key must keep describing the identity the request actually used.
            lookup = asyncio.create_task(self._lookup_models(session, replace(provider, headers=dict(provider.headers)), key))
            self._model_lookups[key] = lookup
            lookup.add_done_callback(lambda _task: self._model_lookups.pop(key, None))
        # A cancelled waiter (session close) must not cancel the shared listing.
        return await asyncio.shield(lookup)

    async def _lookup_models(self, session: Session, provider: ProviderConfig, key: str) -> tuple[str, ...] | None:
        try:
            async with asyncio.timeout(min(provider.timeout, 10)):
                discovered = await discover_models(session.policy, session.uid, provider)
        except TimeoutError:
            return None
        # Store under the identity the listing was fetched for, even if the originating
        # session already switched away: other waiters may still need it, and the option
        # list reads by the current identity, so it can never surface under another provider.
        if discovered is not None:
            self._discovered_models[key] = discovered
        return discovered

    @staticmethod
    def _select(option_id: str, name: str, current: str, values: list[str] | tuple[str, ...], category: str | None = None) -> dict:
        option = {"id": option_id, "name": name, "type": "select", "currentValue": current, "options": [{"value": v, "name": v} for v in values]}
        if category is not None:
            option["category"] = category
        return option

    def _announce_commands(self, session_id: str) -> None:
        assert self._connection is not None
        self._connection.send_notification(
            "session/update",
            {"sessionId": session_id, "update": {"sessionUpdate": "available_commands_update", "availableCommands": [dict(c) for c in _COMMANDS]}},
        )

    def _announce_config(self, session: Session) -> None:
        assert self._connection is not None
        self._connection.send_notification(
            "session/update",
            {"sessionId": session.uid, "update": {"sessionUpdate": "config_option_update", "configOptions": self._config_options(session)}},
        )

    def _session_set_mode(self, params: dict) -> dict:
        entry = self._sessions.get(str(params.get("sessionId", "")))
        if entry is None:
            raise RpcError(INVALID_PARAMS, "Unknown session")
        mode_id = str(params.get("modeId", ""))
        if mode_id not in {mode["id"] for mode in _MODES}:
            raise RpcError(INVALID_PARAMS, f"Unknown mode: {mode_id}")
        entry.session.settings.yolo = mode_id == "yolo"
        assert self._connection is not None
        self._connection.send_notification(
            "session/update",
            {"sessionId": entry.session.uid, "update": {"sessionUpdate": "current_mode_update", "currentModeId": mode_id}},
        )
        return {}

    async def _session_set_config_option(self, params: dict) -> dict:
        entry = self._sessions.get(str(params.get("sessionId", "")))
        if entry is None:
            raise RpcError(INVALID_PARAMS, "Unknown session")
        config_id = str(params.get("configId", ""))
        value = params.get("value")
        if not isinstance(value, str) or not value:
            raise RpcError(INVALID_PARAMS, "config option value must be a non-empty string")
        session = entry.session
        self._set_option(session, config_id, value)
        if config_id in {"provider", "api"}:
            # The receipt must already list the new provider's models: a client sets the model
            # immediately after switching provider, and a later async update would race it.
            refresh = asyncio.create_task(self._refresh_models(session))
            entry.refreshes.add(refresh)
            try:
                await refresh
            except asyncio.CancelledError:
                if self._sessions.get(session.uid) is entry:
                    raise
                raise RpcError(INVALID_PARAMS, "Session closed") from None
            finally:
                entry.refreshes.discard(refresh)
            if self._sessions.get(session.uid) is not entry:
                raise RpcError(INVALID_PARAMS, "Session closed")
        write = asyncio.create_task(session.save_snapshot())
        entry.config_writes.add(write)
        try:
            await write
        finally:
            entry.config_writes.discard(write)
        self._announce_config(session)
        return {"configOptions": self._config_options(session)}

    def _set_option(self, session: Session, config_id: str, value: str) -> str:
        if config_id == "model":
            return self._set_model(session, value)
        if config_id == "provider":
            return self._set_provider(session, value)
        if config_id == "reasoning":
            return self._set_reasoning(session, value)
        if config_id == "api":
            return self._set_api(session, value)
        raise RpcError(INVALID_PARAMS, f"Unknown config option: {config_id}")

    def _set_model(self, session: Session, model: str) -> str:
        provider = session.config.provider
        provider.model = model
        record_provider_override(session, "model", model)
        lines = ["Set provider.model = " + model]
        if realigned := realign_reasoning(session):
            lines.append(realigned)
        return "\n".join(lines)

    def _set_reasoning(self, session: Session, value: str) -> str:
        choices = session.policy.reasoning_choices(session.config.provider)
        if not value or value not in choices:
            raise RpcError(INVALID_PARAMS, "Usage: /reason " + "|".join(choices))
        session.config.provider.reasoning = value
        record_provider_override(session, "reasoning", value)
        return "Set provider.reasoning = " + value

    def _set_provider(self, session: Session, name: str) -> str:
        if name not in session.config.providers:
            raise RpcError(INVALID_PARAMS, "Unknown provider: " + name)
        session.config.active_provider = name
        record_provider_override(session, "active_provider", name)
        lines = ["Set provider = " + name]
        if realigned := realign_reasoning(session):
            lines.append(realigned)
        return "\n".join(lines)

    def _set_api(self, session: Session, value: str) -> str:
        if value not in PROVIDER_API_CHOICES:
            raise RpcError(INVALID_PARAMS, "Usage: /api " + "|".join(PROVIDER_API_CHOICES))
        session.config.provider.api = value
        record_provider_override(session, "api", value)
        return "Set provider.api = " + value

    def _status_text(self, session: Session) -> str:
        provider = session.config.provider
        fill = session.context_fill()
        return "\n".join(
            [
                f"provider: {session.config.active_provider}",
                f"model: {provider.model}",
                f"api: {provider.api}",
                f"reasoning: {provider.reasoning}",
                f"context: {fill['used']}/{fill['budget']} ({fill['percent']}%)",
                f"mode: {'yolo' if session.settings.yolo else 'default'}",
            ]
        )

    def _set_language(self, session: Session, args: str) -> str:
        if not args:
            return "Reply language: " + session.settings.language
        try:
            language = RuntimeSettings.clean_language(args)
        except ConfigError as error:
            return str(error)
        session.settings.language = language
        return "Reply language reset to auto" if language == "auto" else "Reply language set: " + language

    def _ps_text(self, session: Session) -> str:
        running = session.running_jobs()
        if not running:
            return f"No active jobs ({len(session.jobs)} total)."
        return "Active jobs:\n" + "\n".join(f"{job.id} {job.status} {job.elapsed():.1f}s {job.command[:80]}" for job in running)

    def _mcp_text(self, session: Session, args: str) -> str:
        mcp = session.mcp
        if mcp is None:
            return "MCP not configured"
        parts = args.split()
        if not parts:
            return mcp.render_server_status()
        if parts[0] == "tools":
            return mcp.render_tool_listing(parts[1] if len(parts) > 1 else None)
        return "Try /mcp or /mcp tools [server]"

    async def _run_command(self, entry: _Entry, text: str) -> dict:
        name, _, args = text[1:].partition(" ")
        name, args = name.strip(), args.strip()
        session = entry.session
        try:
            if name in {"model", "provider", "reason", "api"}:
                if not args:
                    raise RpcError(INVALID_PARAMS, f"Usage: /{name} VALUE")
                result = self._set_option(session, "reasoning" if name == "reason" else name, args)
                if name in {"provider", "api"}:
                    await self._refresh_models(session)
                await session.save_snapshot()
                self._announce_config(session)
            elif name == "yolo":
                self._session_set_mode({"sessionId": session.uid, "modeId": "default" if session.settings.yolo else "yolo"})
                result = "yolo: " + ("on" if session.settings.yolo else "off")
            elif name == "strict":
                provider = session.config.provider
                provider.strict_tools = not provider.strict_tools
                result = "strict_tools: " + ("on" if provider.strict_tools else "off")
            elif name == "compact":
                session.context_compact_requested = True
                await session.save_snapshot()
                result = "Compaction requested; it runs at the next turn."
            elif name == "name":
                if not args:
                    result = f"Session name: {session.name or '(unnamed)'}"
                else:
                    result = "Session named: " + session.rename(args)
                    await session.save_snapshot()
                    entry.bridge.emit_info(title=session.name)
            elif name == "language":
                result = self._set_language(session, args)
            elif name == "set":
                result = apply_set_value(session, args)
            elif name == "ps":
                result = self._ps_text(session)
            elif name == "mcp":
                result = self._mcp_text(session, args)
            elif name == "skills":
                result = skills_listing(session) if args in ("", "list") else "Skill trust/reload stays in the terminal"
            elif name == "config":
                result = config_report(session)
            elif name == "catalog":
                result = catalog_status(session) if args in ("", "status") else "Catalog sync stays in the terminal"
            elif name == "models":
                # A deliberate refresh: refetch and show the same list the picker offers. A
                # failed refresh keeps the last good listing in the picker.
                key = self._models_key(session)
                discovered = await self._refresh_models(session, force=True)
                if key != self._models_key(session):
                    result = "Provider changed during refresh."
                elif discovered is not None:
                    result = "Discovered models:\n" + "\n".join(discovered) if discovered else "The provider returned no models."
                    self._announce_config(session)
                elif cached := self._discovered_models.get(key):
                    result = "Refresh failed; keeping the last listing:\n" + "\n".join(cached)
                else:
                    result = "No remote models discovered (check the provider url/key)"
            elif name == "status":
                result = self._status_text(session)
            else:
                result = f"Unknown command: /{name}"
        except RpcError as error:
            result = error.message
        entry.bridge.message(result)
        return {"stopReason": "end_turn"}

    async def _session_close(self, params: dict) -> dict:
        entry = self._sessions.pop(str(params.get("sessionId") or ""), None)
        if entry is None:
            raise RpcError(INVALID_PARAMS, "Unknown session")
        closing = asyncio.create_task(self._settle_entry(entry))
        self._closing.add(closing)
        closing.add_done_callback(self._closing.discard)
        await asyncio.shield(closing)
        return {}

    async def _session_delete(self, params: dict) -> dict:
        uid = str(params.get("sessionId") or "")
        if not uid:
            raise RpcError(INVALID_PARAMS, "sessionId is required")
        if uid in self._sessions:
            raise RpcError(INVALID_PARAMS, "session is open; close it before deleting")
        data_dir = Config.data_dir_from(ConfigFile.load(self._config_path))
        try:
            deleted = await run_blocking(lambda: SessionSnapshotStore.delete_session(data_dir, uid))
        except SessionBusyError as error:
            raise RpcError(INVALID_REQUEST, str(error)) from error
        if not deleted:
            raise RpcError(INVALID_PARAMS, f"Unknown session: {uid}")
        return {}

    async def _settle_entry(self, entry: _Entry) -> None:
        prompts = tuple(entry.prompts)
        entry.cancel_prompts()
        for refresh in tuple(entry.refreshes):
            refresh.cancel()
        if entry.turn is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await entry.turn
        await asyncio.gather(*prompts, *entry.config_writes, *entry.refreshes, return_exceptions=True)
        if entry.discovery is not None:
            entry.discovery.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await entry.discovery
        with contextlib.suppress(Exception):
            await close_agent_resources(entry.agent, reason="prompt_input_exit")
        with contextlib.suppress(Exception):
            entry.session.close()

    async def close(self) -> None:
        """Settle every session in the fixed order. The connection has already cancelled and
        awaited the turn tasks; what remains is resource shutdown and lease release."""
        for entry in self._sessions.values():
            await self._settle_entry(entry)
        self._sessions.clear()
        await asyncio.gather(*self._closing)
        lookups = tuple(self._model_lookups.values())
        for lookup in lookups:
            lookup.cancel()
        await asyncio.gather(*lookups, return_exceptions=True)
