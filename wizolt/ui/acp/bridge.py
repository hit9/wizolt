"""One agent's presentation seam, translated to ACP.

UiHooks reports become `session/update` notifications; the structured approval seam becomes a
`session/request_permission` round-trip. Presentation only -- this never touches session state
or the turn. Tool logs render as structured events. Assistant messages stream when available;
the engine publishes the settled text after each step.
"""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING

from wizolt.agent.hooks import ToolEvent
from wizolt.agent.prompts import LIVE_FOLLOWUP_PREFIX, split_reaction
from wizolt.base import DISMISSED, ImageRouteNotice, ToolCall, ToolError
from wizolt.image import ImageInputs, UserInput
from wizolt.session import SessionSnapshotCodec
from wizolt.session.types import PlanItem
from wizolt.tools import TOOL_REGISTRY, AskSpec, tool_payload, tooloutput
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
    def __init__(self, connection: Connection, session_id: str, agent: Agent, *, elicitation: bool = False, notices: bool = False, compaction: bool = False):
        self._connection = connection
        self._session_id = session_id
        self._agent = agent
        self._session = agent.session
        self._notices = notices
        self._compaction = compaction
        self._compaction_id: str | None = None
        # Tools the user chose "always allow" for; an ACP-scoped memory, never the terminal's.
        self._always_allowed: set[str] = set()
        # Tool calls announced but not yet settled, so a cancelled turn can close every card it
        # left open instead of stranding a spinner in the editor.
        self._open: dict[str, None] = {}
        self._streamed: list[str] = []
        self._stream_ended = False
        hooks = agent.hooks
        hooks.on_stream = self._stream
        hooks.on_tool_event = self._tool_event
        hooks.permission_request = self._permission
        hooks.on_image_route_notice = self._image_notice
        hooks.on_compaction = self._compaction_event
        self._elicitation = elicitation
        hooks.question_fn = self._question
        agent.output_fn = self._publish_message
        agent.final_output_fn = self._publish_message
        agent.tools.output_fn = self._sink
        agent.tools.input_fn = self._input

    async def run_turn(self, user_input: UserInput) -> None:
        try:
            await self._agent.run(user_input)
        finally:
            self._streamed.clear()
            for call_id in self._open:
                self._update(call_id, "failed")
            self._open.clear()
            self._emit_usage()

    def _publish_message(self, text: str) -> None:
        # The engine publishes each settled message, including text before a tool batch.
        # Only this message's stream can have already delivered its text to the editor.
        streamed = "".join(self._streamed).lstrip()
        self._streamed.clear()
        if streamed.rstrip() != text:
            self.message(text.removeprefix(streamed))

    def message(self, text: str) -> None:
        """Publish text as an agent message chunk."""
        if text:
            self._chunk("agent_message_chunk", text)

    def _sink(self, _output: object) -> None:
        """The textual log has no reader here; the structured events carry the turn."""

    async def _input(self, _prompt: str = "") -> None:
        # No tool can read from the protocol stream as interactive line input.
        return None

    async def _question(self, specs: list[AskSpec]) -> list[str]:
        """Ask the editor's elicitation form; a decline or cancel is a dismissal, like the CLI."""
        if not self._elicitation:
            raise ToolError("No interactive forms. Ask in your reply and wait for the next message.")
        properties: dict = {}
        for index, spec in enumerate(specs):
            field: dict = {"type": "string", "title": spec.question}
            if spec.choices:
                field["enum"] = spec.choices
            properties[f"q{index}"] = field
        response = await self._connection.request(
            "elicitation/create",
            {
                "message": "wizolt needs your input",
                "mode": "form",
                "sessionId": self._session_id,
                "requestedSchema": {"type": "object", "properties": properties, "required": list(properties)},
            },
        )
        if response.get("action") != "accept":
            return [DISMISSED] * len(specs)
        content = response.get("content") or {}
        return [str(content.get(f"q{index}", "")) for index in range(len(specs))]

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
        if not kind:
            self._stream_ended = True
        if not delta:
            return
        if kind == "output":
            if self._stream_ended:
                # A retried wire request starts a fresh preview of the same message.
                self._streamed.clear()
                self._stream_ended = False
            self._streamed.append(delta)
            self._chunk("agent_message_chunk", delta)
        elif kind == "reasoning":
            self._chunk("agent_thought_chunk", delta)

    def _emit_plan(self) -> None:
        """The Note plan as an ACP checklist; the basic `plan` update needs no client capability."""
        status = {"todo": "pending", "doing": "in_progress", "done": "completed", "blocked": "pending"}
        entries = []
        for raw in self._session.state.plan:
            item = PlanItem.parse(raw)
            if item is not None:
                entries.append({"content": item.text, "status": status.get(item.status, "pending"), "priority": "medium"})
        self._notify({"sessionUpdate": "plan", "entries": entries})

    def _emit_usage(self) -> None:
        fill = self._session.context_fill()
        self._notify({"sessionUpdate": "usage_update", "used": fill["used"], "size": fill["budget"]})

    def _tool_event(self, event: ToolEvent) -> None:
        if event.phase == "pending":
            self._open[event.call_id] = None
            tool_class = TOOL_REGISTRY.get(event.name)
            try:
                args = tool_class.payload_args(event.arguments) if tool_class is not None else []
            except Exception:  # noqa: BLE001 - a malformed payload still gets a card, with a generic title.
                args = []
            call = ToolCall(event.call_id, event.name, args, payload=event.arguments)
            self._announce_call(call)
        elif event.phase == "in_progress":
            self._update(event.call_id, "in_progress")
        else:
            self._open.pop(event.call_id, None)
            status = "completed" if event.phase == "completed" else "failed"
            content = [{"type": "content", "content": {"type": "text", "text": event.output}}] if event.output else None
            self._update(event.call_id, status, content)
            if event.name == "Note" and event.phase == "completed":
                self._emit_plan()

    def _announce_call(self, call: ToolCall) -> None:
        self._notify({"sessionUpdate": "tool_call", "status": "pending", **self._call_details(call)})

    def _call_details(self, call: ToolCall) -> dict:
        return {
            "toolCallId": call.id,
            "title": tooloutput.short_call(self._session, call),
            "kind": _KINDS.get(call.name, "other"),
            "locations": [{"path": self._session.resolve_path(path)} for path in call.paths()],
            "rawInput": call.payload if isinstance(call.payload, dict) else {},
        }

    def replay_history(self) -> None:
        """Stream the durable transcript back as session/update -- the structured counterpart of
        cli/resume.py's terminal replay, without importing the terminal stack. Call/result pairing
        follows the stored tool results; internal and tool-role messages are not user-visible."""
        transcript = self._session.transcript_messages or self._session.messages
        tool_results = {
            str(message.get("tool_call_id") or ""): message for message in transcript if message.get("role") == "tool" and message.get("tool_call_id")
        }
        for message in transcript:
            if SessionSnapshotCodec.is_internal_message(message) or message.get("role") == "tool":
                continue
            role = str(message.get("role") or "")
            content = ImageInputs.label_text(message).strip()
            if role == "user":
                if content and not ImageInputs.is_tool_observation(message):
                    self._chunk("user_message_chunk", content.removeprefix(LIVE_FOLLOWUP_PREFIX.strip()).lstrip())
            elif role == "assistant":
                text = split_reaction(content)[1].strip()
                if text:
                    self._chunk("agent_message_chunk", text)
                for raw in message.get("tool_calls") or []:
                    call = self._transcript_tool_call(raw)
                    if call is None:
                        continue
                    self._announce_call(call)
                    result = tool_results.get(call.id)
                    if result is None:
                        # Every settled call has a stored result; a missing one never settled.
                        self._update(call.id, "failed")
                        continue
                    status = "completed" if str(result.get("status") or "ok") == "ok" else "failed"
                    # The durable transcript strips tool bodies; the retained text lives in the
                    # session under its result key. Older logs may still carry inline content.
                    output = self._session.tool_results.get(str(result.get("result_key") or ""), "") or str(result.get("content") or "")
                    content_block = [{"type": "content", "content": {"type": "text", "text": output}}] if output else None
                    self._update(call.id, status, content_block)

    @staticmethod
    def _transcript_tool_call(raw: object) -> ToolCall | None:
        if not isinstance(raw, dict):
            return None
        raw_function = raw.get("function")
        function = raw_function if isinstance(raw_function, dict) else {}
        name = str(function.get("name") or "")
        if not name:
            return None
        arguments = function.get("arguments")
        try:
            payload = json.loads(arguments, strict=False) if isinstance(arguments, str) else (arguments or {})
        except json.JSONDecodeError:
            payload = {}
        try:
            args = tool_payload(name, payload)
        except ToolError:
            args = [payload] if payload else []
        return ToolCall(id=str(raw.get("id") or ""), name=name, args=args, payload=payload if isinstance(payload, dict) else {})

    def emit_info(self, *, title: str) -> None:
        self._notify({"sessionUpdate": "session_info_update", "title": title})

    def _image_notice(self, notice: ImageRouteNotice) -> None:
        text = notice.reason + (f" (described by {notice.described_by})" if notice.described_by else "")
        if self._notices:
            self._notify({"sessionUpdate": "notice", "severity": "info", "title": "Image routing", "description": text})
        else:
            self._chunk("agent_message_chunk", text)

    def _compaction_event(self, active: bool, error: str) -> None:
        if not self._compaction:
            return
        if active:
            self._compaction_id = uuid.uuid4().hex
            self._notify({"sessionUpdate": "compaction_update", "compactionId": self._compaction_id, "status": "in_progress"})
        elif self._compaction_id is not None:
            update = {"sessionUpdate": "compaction_update", "compactionId": self._compaction_id, "status": "failed" if error else "completed"}
            if error:
                update["error"] = error
            self._notify(update)
            self._compaction_id = None

    async def _permission(self, call: ToolCall, tool: Tool, remember: bool) -> tuple[bool, str]:
        if remember and call.name in self._always_allowed:
            return True, ""
        options = [{"optionId": "allow", "name": "Allow", "kind": "allow_once"}]
        if remember:
            options.append({"optionId": "allow_always", "name": "Always allow", "kind": "allow_always"})
        options.append({"optionId": "reject", "name": "Reject", "kind": "reject_once"})
        # Interceptors may have rewritten the arguments since the pending announcement.
        card = self._call_details(call)
        if view := tool.approval_view():
            card["content"] = [{"type": "content", "content": {"type": "text", "text": view.text}}]
        result = await self._connection.request("session/request_permission", {"sessionId": self._session_id, "toolCall": card, "options": options})
        outcome = (result or {}).get("outcome", {})
        if outcome.get("outcome") == "selected":
            option = outcome.get("optionId")
            if option == "allow_always":
                # A client may repeat its remembered choice even when the option was not offered.
                if remember:
                    self._always_allowed.add(call.name)
                return True, ""
            if option == "allow":
                return True, ""
        # A reject or a cancelled prompt is a plain refusal, never a default approve.
        return False, ""
