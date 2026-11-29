"""ACP v1 agent side: protocol methods over one connection, one wizolt session per sessionId.

The server owns session assembly and the fixed shutdown order (stop new turns, cancel and await
the active turn, close agent resources, release the lease). It drives `Agent.run` directly on the
connection's loop -- the embedding boundary DESIGN.md describes -- and never imports the terminal
stack. Capabilities are declared honestly: baseline chat, tools, approval and cancel, session
load/list/resume/close, approval modes, model switching, slash commands and image prompts;
elicitation is used when the client supports it, and client fs/terminal are not advertised.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from wizolt.agent.engine import Agent
from wizolt.agent.lifecycle import close_agent_resources, create_session, load_session
from wizolt.base import WizoltError, __version__, run_blocking
from wizolt.config import Config, ConfigFile, RuntimeSettings
from wizolt.image import IMAGE_MARKER, ImageRef, UserInput
from wizolt.providers.sync import CatalogRuntime
from wizolt.session import SessionBusyError, SessionSnapshotStore
from wizolt.session.overrides import realign_reasoning, record_provider_override
from wizolt.ui.acp.bridge import AcpBridge
from wizolt.ui.acp.transport import INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, Connection, RpcError

if TYPE_CHECKING:
    from wizolt.session import Session

PROTOCOL_VERSION = 1

# Approval modes map to the runtime yolo toggle; the runner reads it live on each tool call.
_MODES = (
    {"id": "default", "name": "Default", "description": "Approve mutating tools before they run"},
    {"id": "yolo", "name": "YOLO", "description": "Auto-approve mutating tools"},
)
# The commands this frontend can run without a terminal picker; invoked as "/name args" prompts.
_COMMANDS = (
    {"name": "model", "description": "Switch the active model", "input": {"hint": "model name"}},
    {"name": "reason", "description": "Set the reasoning effort", "input": {"hint": "effort level"}},
    {"name": "compact", "description": "Compact the conversation context at the next turn"},
)


@dataclass
class _Entry:
    session: Session
    agent: Agent
    bridge: AcpBridge
    discovery: asyncio.Task | None = None
    turn: asyncio.Task | None = None


class AcpServer:
    def __init__(self, connection: Connection | None = None, *, config_path: str | None = None, yolo: bool = False):
        self._connection = connection
        self._config_path = config_path
        self._yolo = yolo
        self._elicitation = False
        self._sessions: dict[str, _Entry] = {}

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
        if method == "session/list":
            return await self._session_list(params)
        if method == "session/load":
            return await self._restore_session(params, replay=True)
        if method == "session/resume":
            return await self._restore_session(params, replay=False)
        if method == "session/close":
            return await self._session_close(params)
        if method == "session/set_mode":
            return self._session_set_mode(params)
        if method == "session/set_config_option":
            return self._session_set_config_option(params)
        raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def handle_notification(self, method: str, params: dict) -> None:
        if method == "session/cancel":
            entry = self._sessions.get(str(params.get("sessionId", "")))
            if entry is not None:
                entry.agent.cancel()
        # `notifications/initialized` and any other notification need no response.

    def _initialize(self, params: dict) -> dict:
        client = params.get("clientCapabilities") or {}
        self._elicitation = client.get("elicitation") is not None
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "agentCapabilities": {
                "loadSession": True,
                "sessionCapabilities": {"list": {}, "resume": {}, "close": {}},
                "promptCapabilities": {"image": True, "audio": False, "embeddedContext": False},
            },
            "authMethods": [],
            "agentInfo": {"name": "wizolt", "version": __version__},
        }

    async def _session_new(self, params: dict) -> dict:
        cwd = str(params.get("cwd", ""))
        if not cwd:
            raise RpcError(INVALID_PARAMS, "session/new requires an absolute cwd")
        assert self._connection is not None
        session = create_session(path=self._config_path, yolo=self._yolo, cwd=cwd)
        try:
            session.ensure_ownership()
            session.next_hints_available = False  # no chip UI over ACP; don't offer an invisible tool
            agent = Agent(session)
            bridge = AcpBridge(self._connection, session.uid, agent, elicitation=self._elicitation)
            if session.skills is not None:
                await run_blocking(session.skills.reload)
            discovery = asyncio.ensure_future(self._discover_mcp(session))
            await agent.start_session()
        except BaseException:
            session.close()
            raise
        self._sessions[session.uid] = _Entry(session, agent, bridge, discovery)
        # ACP passes mcpServers here; this revision uses wizolt's own configured servers, so the
        # list is accepted and ignored rather than silently merged into a different config model.
        self._announce_commands(session.uid)
        return {"sessionId": session.uid, "modes": self._modes_state(session), "configOptions": self._config_options(session)}

    async def _discover_mcp(self, session: Session) -> None:
        if session.mcp is not None:
            await session.mcp.discover_auto()

    async def _session_prompt(self, params: dict) -> dict:
        entry = self._sessions.get(str(params.get("sessionId", "")))
        if entry is None:
            raise RpcError(INVALID_PARAMS, "Unknown session")
        user_input = await self._prompt_input(entry.session, params.get("prompt") or [])
        text = str(user_input)
        if text.startswith("/"):
            return self._run_command(entry, text)
        if entry.agent.turn_active:
            # Steering: a prompt that arrives mid-turn joins the running turn as a queued follow-up
            # (the terminal's typed-ahead path) rather than being rejected. Its response stays pending
            # until that turn ends, then carries the turn's stop reason.
            entry.session.enqueue_user_input(user_input)
            turn = entry.turn
            if turn is not None:
                return await asyncio.shield(turn)
            return {"stopReason": "end_turn"}
        entry.bridge.begin_turn()
        entry.turn = asyncio.current_task()
        answer = ""
        stop_reason = "end_turn"
        try:
            answer = await entry.agent.run(user_input)
        except asyncio.CancelledError:
            stop_reason = "cancelled"
        except Exception as error:
            entry.bridge.finish_turn("")
            raise RpcError(-32603, str(error)) from error
        finally:
            entry.turn = None
        entry.bridge.finish_turn(answer)
        return {"stopReason": stop_reason}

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
                if "text" in resource:
                    parts.append(str(resource["text"]))
            else:
                raise RpcError(INVALID_PARAMS, f"Unsupported content block: {kind}")
        text = "\n\n".join(part for part in parts if part)
        return UserInput(text, tuple(images))

    async def _load_image(self, session: Session, block: dict) -> ImageRef:
        """Decode an ACP image block into a stored session asset through a temporary file the
        image pipeline inspects and copies; the returned ref owns no source path afterwards."""
        data = block.get("data")
        if not isinstance(data, str) or not data:
            raise RpcError(INVALID_PARAMS, "image block requires base64 data")
        try:
            raw = base64.b64decode(data, validate=True)
        except ValueError as error:
            raise RpcError(INVALID_PARAMS, "image block data is not valid base64") from error
        path = await run_blocking(lambda: self._write_temp(raw))
        try:
            return await session.images.load(path)
        except WizoltError as error:
            raise RpcError(INVALID_PARAMS, str(error)) from error
        finally:
            await run_blocking(lambda: os.path.exists(path) and os.unlink(path))

    @staticmethod
    def _write_temp(raw: bytes) -> str:
        fd, path = tempfile.mkstemp(prefix="acp-image-")
        with os.fdopen(fd, "wb") as file:
            file.write(raw)
        return path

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
        cwd = str(params.get("cwd") or "")
        session_id = str(params.get("sessionId") or "")
        if not cwd or not session_id:
            raise RpcError(INVALID_PARAMS, "session requires a sessionId and an absolute cwd")
        if session_id in self._sessions:
            raise RpcError(INVALID_REQUEST, "Session already active")
        assert self._connection is not None
        config, settings, catalog = self._load_config()
        try:
            session = load_session(session_id, config=config, settings=settings, cwd=cwd, catalog=catalog)
        except SessionBusyError as error:
            raise RpcError(INVALID_REQUEST, str(error)) from error
        except WizoltError as error:
            raise RpcError(INVALID_PARAMS, str(error)) from error
        try:
            session.next_hints_available = False
            agent = Agent(session)
            bridge = AcpBridge(self._connection, session.uid, agent, elicitation=self._elicitation)
            discovery = asyncio.ensure_future(self._discover_mcp(session))
            await agent.start_session()
        except BaseException:
            session.close()
            raise
        self._sessions[session.uid] = _Entry(session, agent, bridge, discovery)
        if replay:
            bridge.replay_history()
        self._announce_commands(session.uid)
        return {"modes": self._modes_state(session), "configOptions": self._config_options(session)}

    def _modes_state(self, session: Session) -> dict:
        return {
            "currentModeId": "yolo" if session.settings.yolo else "default",
            "availableModes": [dict(mode) for mode in _MODES],
        }

    def _config_options(self, session: Session) -> list[dict]:
        provider = session.config.provider
        models = [m for m in dict.fromkeys([*provider.available_models, provider.model]) if m]
        return [
            {
                "id": "model",
                "name": "Model",
                "category": "model",
                "type": "select",
                "currentValue": provider.model,
                "options": [{"value": m, "name": m} for m in models],
            }
        ]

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

    def _session_set_config_option(self, params: dict) -> dict:
        entry = self._sessions.get(str(params.get("sessionId", "")))
        if entry is None:
            raise RpcError(INVALID_PARAMS, "Unknown session")
        config_id = str(params.get("configId", ""))
        if config_id != "model":
            raise RpcError(INVALID_PARAMS, f"Unknown config option: {config_id}")
        value = params.get("value")
        if not isinstance(value, str) or not value:
            raise RpcError(INVALID_PARAMS, "model value must be a non-empty string")
        self._set_model(entry.session, value)
        self._announce_config(entry.session)
        return {"configOptions": self._config_options(entry.session)}

    def _set_model(self, session: Session, model: str) -> str:
        provider = session.config.provider
        provider.model = model
        record_provider_override(session, "model", model)
        lines = ["Set provider.model = " + model]
        if realigned := realign_reasoning(session):
            lines.append(realigned)
        return "\n".join(lines)

    def _set_reasoning(self, session: Session, value: str) -> str:
        if not value:
            return "Usage: /reason LEVEL"
        choices = session.policy.reasoning_choices(session.config.provider)
        if value not in choices:
            return "Usage: /reason " + "|".join(choices)
        session.config.provider.reasoning = value
        record_provider_override(session, "reasoning", value)
        return "Set provider.reasoning = " + value

    def _run_command(self, entry: _Entry, text: str) -> dict:
        name, _, args = text[1:].partition(" ")
        name, args = name.strip(), args.strip()
        session = entry.session
        if name == "model":
            if not args:
                result = "Usage: /model MODEL"
            else:
                result = self._set_model(session, args)
                self._announce_config(session)
        elif name == "reason":
            result = self._set_reasoning(session, args)
        elif name == "compact":
            session.context_compact_requested = True
            result = "Compaction requested; it runs at the next turn."
        else:
            result = f"Unknown command: /{name}"
        entry.bridge.message(result)
        return {"stopReason": "end_turn"}

    async def _session_close(self, params: dict) -> dict:
        entry = self._sessions.pop(str(params.get("sessionId") or ""), None)
        if entry is None:
            raise RpcError(INVALID_PARAMS, "Unknown session")
        await self._settle_entry(entry)
        return {}

    async def _settle_entry(self, entry: _Entry) -> None:
        entry.agent.cancel()
        if entry.turn is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await entry.turn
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
