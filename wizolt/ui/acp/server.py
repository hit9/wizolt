"""ACP v1 agent side: protocol methods over one connection, one wizolt session per sessionId.

The server owns session assembly and the fixed shutdown order (stop new turns, cancel and await
the active turn, close agent resources, release the lease). It drives `Agent.run` directly on the
connection's loop -- the embedding boundary DESIGN.md describes -- and never imports the terminal
stack. Capabilities are declared honestly: baseline chat, tools, approval and cancel, plus session
load/list/resume/close; modes, images and client fs/terminal are not advertised.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from wizolt.agent.engine import Agent
from wizolt.agent.lifecycle import close_agent_resources, create_session, load_session
from wizolt.base import WizoltError, __version__, run_blocking
from wizolt.config import Config, ConfigFile, RuntimeSettings
from wizolt.image import UserInput
from wizolt.providers.sync import CatalogRuntime
from wizolt.session import SessionBusyError, SessionSnapshotStore
from wizolt.ui.acp.bridge import AcpBridge
from wizolt.ui.acp.transport import INVALID_PARAMS, INVALID_REQUEST, METHOD_NOT_FOUND, Connection, RpcError

if TYPE_CHECKING:
    from wizolt.session import Session

PROTOCOL_VERSION = 1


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
        raise RpcError(METHOD_NOT_FOUND, f"Method not found: {method}")

    def handle_notification(self, method: str, params: dict) -> None:
        if method == "session/cancel":
            entry = self._sessions.get(str(params.get("sessionId", "")))
            if entry is not None:
                entry.agent.cancel()
        # `notifications/initialized` and any other notification need no response.

    def _initialize(self, params: dict) -> dict:
        return {
            "protocolVersion": PROTOCOL_VERSION,
            "agentCapabilities": {
                "loadSession": True,
                "sessionCapabilities": {"list": {}, "resume": {}, "close": {}},
                "promptCapabilities": {"image": False, "audio": False, "embeddedContext": False},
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
            bridge = AcpBridge(self._connection, session.uid, agent)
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
        return {"sessionId": session.uid}

    async def _discover_mcp(self, session: Session) -> None:
        if session.mcp is not None:
            await session.mcp.discover_auto()

    async def _session_prompt(self, params: dict) -> dict:
        entry = self._sessions.get(str(params.get("sessionId", "")))
        if entry is None:
            raise RpcError(INVALID_PARAMS, "Unknown session")
        if entry.agent.turn_active:
            raise RpcError(INVALID_REQUEST, "Session already has a turn in progress")
        text = self._prompt_text(params.get("prompt") or [])
        entry.bridge.begin_turn()
        entry.turn = asyncio.current_task()
        answer = ""
        stop_reason = "end_turn"
        try:
            answer = await entry.agent.run(UserInput(text))
        except asyncio.CancelledError:
            stop_reason = "cancelled"
        except Exception as error:
            entry.bridge.finish_turn("")
            raise RpcError(-32603, str(error)) from error
        finally:
            entry.turn = None
        entry.bridge.finish_turn(answer)
        return {"stopReason": stop_reason}

    @staticmethod
    def _prompt_text(blocks: list) -> str:
        parts: list[str] = []
        for block in blocks:
            kind = block.get("type")
            if kind == "text":
                parts.append(str(block.get("text", "")))
            elif kind == "resource_link":
                parts.append(f"[resource: {block.get('name', '')}]({block.get('uri', '')})")
            elif kind == "resource":
                resource = block.get("resource") or {}
                if "text" in resource:
                    parts.append(str(resource["text"]))
            else:
                raise RpcError(INVALID_PARAMS, f"Unsupported content block: {kind}")
        return "\n\n".join(part for part in parts if part)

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
            bridge = AcpBridge(self._connection, session.uid, agent)
            discovery = asyncio.ensure_future(self._discover_mcp(session))
            await agent.start_session()
        except BaseException:
            session.close()
            raise
        self._sessions[session.uid] = _Entry(session, agent, bridge, discovery)
        if replay:
            bridge.replay_history()
        return {}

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
