"""ACP v1 agent side: protocol methods over one connection, one wizolt session per sessionId.

The server owns session assembly and the fixed shutdown order (stop new turns, cancel and await
the active turn, close agent resources, release the lease). It drives `Agent.run` directly on the
connection's loop -- the embedding boundary DESIGN.md describes -- and never imports the terminal
stack. Capabilities are declared honestly: this revision is baseline chat, tools, approval and
cancel; session load/list, modes, images and client fs/terminal are not advertised.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from wizolt.agent.engine import Agent
from wizolt.agent.lifecycle import close_agent_resources, create_session
from wizolt.base import __version__, run_blocking
from wizolt.image import UserInput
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
                "loadSession": False,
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

    async def close(self) -> None:
        """Settle every session in the fixed order. The connection has already cancelled and
        awaited the turn tasks; what remains is resource shutdown and lease release."""
        for entry in self._sessions.values():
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
        self._sessions.clear()
