"""One agent's presentation seam, translated to ACP.

UiHooks reports become `session/update` notifications; the structured approval seam becomes a
`session/request_permission` round-trip. Presentation only -- this never touches session state
or the turn. Textual log output is dropped: the editor renders from the structured events, and
the final answer arrives either streamed or as one chunk when the provider does not stream.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from wizolt.agent.hooks import ToolEvent
from wizolt.base import ToolCall
from wizolt.tools import TOOL_REGISTRY, tooloutput
from wizolt.ui.acp.transport import Connection

if TYPE_CHECKING:
    from wizolt.agent.engine import Agent
    from wizolt.tools.base import Tool

# ACP tool kinds, by the built-in that produced the call. Anything unmapped is "other".
_KINDS = {
    "Read": "read",
    "ViewImage": "read",
    "Edit": "edit",
    "Bash": "execute",
    "Job": "execute",
    "ToolScript": "execute",
    "Grep": "search",
    "Glob": "search",
    "Note": "think",
    "Subagent": "think",
    "web_search": "fetch",
}


class AcpBridge:
    def __init__(self, connection: Connection, session_id: str, agent: Agent):
        self._connection = connection
        self._session_id = session_id
        self._agent = agent
        self._session = agent.session
        # Tool calls announced but not yet settled, so a cancelled turn can close every card it
        # left open instead of stranding a spinner in the editor.
        self._open: dict[str, None] = {}
        self._saw_output = False
        hooks = agent.hooks
        hooks.on_stream = self._stream
        hooks.on_tool_event = self._tool_event
        hooks.permission_request = self._permission
        agent.output_fn = self._sink
        agent.final_output_fn = self._sink
        agent.tools.output_fn = self._sink
        agent.tools.input_fn = self._input

    def begin_turn(self) -> None:
        self._saw_output = False
        self._open.clear()

    def finish_turn(self, answer: str) -> None:
        """Close any card the turn left open (cancellation settles calls into history without a
        runner event), and publish the answer once if it never streamed."""
        for call_id in tuple(self._open):
            self._update(call_id, "failed")
        self._open.clear()
        if answer and not self._saw_output:
            self._chunk("agent_message_chunk", answer)

    def _sink(self, _output: object) -> None:
        """The textual log has no reader here; the structured events carry the turn."""

    async def _input(self, _prompt: str = "") -> None:
        # No line input exists over ACP. Approvals use the permission seam; an Ask free-text
        # page reads None as a dismissal, which is the honest answer this client can give.
        return None

    def _update(self, tool_call_id: str, status: str, content: list | None = None) -> None:
        update: dict = {"sessionUpdate": "tool_call_update", "toolCallId": tool_call_id, "status": status}
        if content is not None:
            update["content"] = content
        self._notify(update)

    def _chunk(self, kind: str, text: str) -> None:
        self._notify({"sessionUpdate": kind, "content": {"type": "text", "text": text}})

    def _notify(self, update: dict) -> None:
        self._connection.send_notification("session/update", {"sessionId": self._session_id, "update": update})

    def _stream(self, kind: str, delta: str) -> None:
        if not delta:
            return
        if kind == "output":
            self._saw_output = True
            self._chunk("agent_message_chunk", delta)
        elif kind == "reasoning":
            self._chunk("agent_thought_chunk", delta)

    def _tool_event(self, event: ToolEvent) -> None:
        if event.phase == "pending":
            self._open[event.call_id] = None
            tool_class = TOOL_REGISTRY.get(event.name)
            try:
                args = tool_class.payload_args(event.arguments) if tool_class is not None else []
            except Exception:  # noqa: BLE001 - a malformed payload still gets a card, with a generic title.
                args = []
            call = ToolCall(event.call_id, event.name, args, payload=event.arguments)
            self._notify(
                {
                    "sessionUpdate": "tool_call",
                    "toolCallId": event.call_id,
                    "title": tooloutput.short_call(self._session, call),
                    "kind": _KINDS.get(event.name, "other"),
                    "status": "pending",
                    "locations": [{"path": self._session.resolve_path(path)} for path in call.paths()],
                    "rawInput": event.arguments,
                }
            )
        elif event.phase == "in_progress":
            self._update(event.call_id, "in_progress")
        else:
            self._open.pop(event.call_id, None)
            status = "completed" if event.phase == "completed" else "failed"
            content = [{"type": "content", "content": {"type": "text", "text": event.output}}] if event.output else None
            self._update(event.call_id, status, content)

    async def _permission(self, call: ToolCall, _tool: Tool) -> tuple[bool, str]:
        result = await self._connection.request(
            "session/request_permission",
            {
                "sessionId": self._session_id,
                "toolCall": {"toolCallId": call.id},
                "options": [
                    {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
                    {"optionId": "reject", "name": "Reject", "kind": "reject_once"},
                ],
            },
        )
        outcome = (result or {}).get("outcome", {})
        if outcome.get("outcome") == "selected" and outcome.get("optionId") == "allow":
            return True, ""
        # A reject or a cancelled prompt is a plain refusal, never a default approve.
        return False, ""
