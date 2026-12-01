"""Headless run driver: one session, one turn, JSONL events over stdio.

The script/bot frontend (`wizolt run`). Like the ACP server it drives `Agent.run` directly on
the connection loop and never imports the terminal stack; unlike ACP it speaks line-oriented
JSON with no handshake: events out, answers/steering/cancel in. Presentation only -- session,
turn and queue semantics stay the engine's own. See design/HEADLESS.md for the wire contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING, BinaryIO

from wizolt.agent.engine import Agent
from wizolt.agent.hooks import ToolEvent
from wizolt.agent.lifecycle import close_agent_resources, create_session, load_session
from wizolt.base import DISMISSED, WizoltError, run_blocking
from wizolt.config import Config, ConfigFile, RuntimeSettings
from wizolt.image import UserInput
from wizolt.providers.sync import CatalogRuntime
from wizolt.session import SessionSnapshotStore
from wizolt.ui.headless.stdio import commands, event_output

if TYPE_CHECKING:
    from wizolt.base import ToolCall
    from wizolt.session import Session
    from wizolt.tools.base import Tool


class HeadlessRun:
    """One `wizolt run` invocation: assemble the session, run the prompt as one turn, and settle.

    stdin stays open for the whole turn: answers resolve parked questions and approvals, steering
    joins the running turn through the session's own queue, and cancel stops it. A steer aimed at
    a finished turn is acknowledged as not delivered and never starts a new task.
    """

    def __init__(
        self,
        prompt: str,
        *,
        config_path: str | None = None,
        yolo: bool = False,
        resume: str | None = None,
        last: bool = False,
        provider: str | None = None,
        model: str | None = None,
        wire: str | None = None,
        json_mode: bool = True,
        cwd: str = "",
    ):
        self.prompt = prompt
        self.config_path = config_path
        self.yolo = yolo
        self.resume = resume
        self.last = last
        self.provider = provider
        self.model = model
        self.wire = wire
        self.json_mode = json_mode
        self.cwd = cwd or os.getcwd()
        self._session: Session | None = None
        self._emit: Callable[[dict], None] = lambda _event: None
        self._turn: asyncio.Task | None = None
        self._turn_id = uuid.uuid4().hex
        self._questions: dict[str, asyncio.Future] = {}
        self._stdin_closed = False
        self._cancelled = False
        self._settled = False

    # -- wire ---------------------------------------------------------------

    @staticmethod
    def _diagnostic(message: str) -> None:
        print(message, file=sys.stderr)

    # -- lifecycle ----------------------------------------------------------

    async def run(self) -> int:
        if self.json_mode:
            async with event_output(sys.stdout.buffer) as emit:
                self._emit = emit
                return await self._run(sys.stdin.buffer)
        return await self._run(None)

    async def _run(self, stdin: BinaryIO | None) -> int:
        try:
            session = await self._open_session()
        except Exception as error:  # noqa: BLE001 - assembly failures are protocol errors.
            self._diagnostic(f"Error: {error}")
            self._emit({"event": "error", "message": str(error)})
            return 1
        self._session = session
        agent: Agent | None = None
        discovery: asyncio.Task | None = None
        stdin_task: asyncio.Task | None = None
        try:
            self._emit({"event": "session", "session_id": session.uid, "cwd": session.cwd, "resumed": session.resumed})
            agent = Agent(session)
            self._wire(agent)
            discovery = asyncio.create_task(session.mcp.discover_auto()) if session.mcp is not None else None
            stdin_task = asyncio.create_task(self._read_stdin(stdin)) if stdin is not None else None
            if session.resumed and session.subagents is not None:
                for problem in await session.subagents.restore():
                    self._diagnostic(problem)
            elif session.skills is not None:
                await run_blocking(session.skills.reload)
            await agent.start_session()
            stop, result = "cancelled", ""
            if not self._cancelled:
                self._emit({"event": "turn_started", "turn_id": self._turn_id})
                self._turn = asyncio.create_task(self._run_turn(agent, UserInput(self.prompt)))
                try:
                    result = await self._turn
                    stop = "end_turn"
                except asyncio.CancelledError:
                    if not self._cancelled:
                        raise
            self._settled = True
            self._emit({"event": "turn_completed", "turn_id": self._turn_id, "stop_reason": stop, "result": result})
            if not self.json_mode and result:
                print(result)
            return 0
        except Exception as error:  # noqa: BLE001 - startup and turn failures are reported on the wire, not raised at the caller.
            self._settled = True
            self._emit({"event": "turn_failed", "turn_id": self._turn_id, "error": str(error)})
            self._diagnostic(f"Error: {error}")
            return 1
        finally:
            await self._settle(agent, discovery, stdin_task)

    async def _open_session(self) -> Session:
        if self.resume or self.last:
            session = self._resume_session()
        else:
            session = create_session(path=self.config_path, yolo=self.yolo, cwd=self.cwd)
        try:
            # A restored session has already applied its durable switches. CLI flags change
            # only the live config, so checkpoints retain the user's saved provider choices.
            config = session.config
            if self.provider is not None:
                if self.provider not in config.providers:
                    raise WizoltError(f"Unknown provider: {self.provider}")
                config.active_provider = self.provider
            if self.model is not None:
                config.provider.model = self.model
            if self.wire is not None:
                config.provider.api = self.wire
            if self.provider is not None or self.model is not None or self.wire is not None:
                config.provider.reasoning = session.policy.normalized_reasoning(config.provider, config.provider.model)
            if not session.resumed:
                await session.save_snapshot(allow_empty=True)
            return session
        except BaseException:
            session.close()
            raise

    def _resume_session(self) -> Session:
        data = ConfigFile.load(self.config_path)
        data_dir = Config.data_dir_from(data)
        uid = SessionSnapshotStore.resolve_uid("latest", data_dir, self.cwd) if self.last else self.resume
        if not uid or os.path.basename(uid) != uid:
            raise WizoltError("resume requires a session id")
        catalog = CatalogRuntime(data_dir)
        config = Config.from_dict(data, policy=catalog.policy, path=ConfigFile.resolve_path(self.config_path))
        if not os.path.isfile(SessionSnapshotStore.session_path(config.data_dir, self.cwd, uid)):
            raise WizoltError(f"Unknown session for this working directory: {uid}")
        settings = RuntimeSettings.from_dict(data, yolo=self.yolo)
        return load_session(uid, config=config, settings=settings, cwd=self.cwd, catalog=catalog)

    async def _settle(self, agent: Agent | None, discovery: asyncio.Task | None, stdin_task: asyncio.Task | None) -> None:
        if self._turn is not None:
            if not self._turn.done():
                self._turn.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._turn
        for task in (stdin_task, discovery):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        if agent is not None:
            try:
                await close_agent_resources(agent, reason="prompt_input_exit")
            except Exception as error:  # noqa: BLE001 - still release the session lease.
                self._diagnostic(f"Error closing agent: {error}")
        try:
            if self._session is not None:
                self._session.close()
        except Exception as error:  # noqa: BLE001 - a failed close is diagnosed, never allowed to skip transport shutdown.
            self._diagnostic(f"Error closing session: {error}")

    # -- engine seams -------------------------------------------------------

    def _wire(self, agent: Agent) -> None:
        session = agent.session
        session.next_hints_available = False
        hooks = agent.hooks
        hooks.on_tool_event = self._tool_event
        hooks.question_fn = self._question
        hooks.permission_request = self._permission
        agent.output_fn = self._message
        agent.tools.output_fn = lambda _output: None
        agent.tools.input_fn = self._no_input

    async def _run_turn(self, agent: Agent, user_input: UserInput) -> str:
        session = agent.session
        while True:
            result = await agent.run(user_input)
            # Input can arrive after the last model request has claimed the inbox; it still
            # belongs to this turn, exactly as the terminal's typed-ahead path treats it.
            pending = next((item for item in session.pending_user_inputs if not item.next_turn and not item.commands), None)
            if pending is None:
                return result
            session.pending_user_inputs.remove(pending)
            user_input = pending.user_input()

    def _message(self, text: str) -> None:
        # Cleanup after the terminal event (SessionEnd hooks, job kills) reports through here too;
        # the wire contract ends at turn_completed/turn_failed.
        if text and not self._settled:
            self._emit({"event": "message", "turn_id": self._turn_id, "text": text})

    def _tool_event(self, event: ToolEvent) -> None:
        update: dict = {"event": "tool", "turn_id": self._turn_id, "call_id": event.call_id, "name": event.name, "phase": event.phase}
        if event.phase == "pending":
            update["arguments"] = event.arguments
        if event.phase in ("completed", "failed", "refused") and event.output:
            update["output"] = event.output
        self._emit(update)

    async def _no_input(self, _prompt: str = "") -> None:
        return None

    # -- stdin commands -----------------------------------------------------

    async def _read_stdin(self, stream: BinaryIO) -> None:
        try:
            async with contextlib.aclosing(commands(stream)) as incoming:
                async for command in incoming:
                    self._handle_command(command)
        except OSError as error:
            self._diagnostic(f"Error reading stdin: {error}")
        finally:
            self._stdin_closed = True
            self._resolve_questions(None)

    def _handle_command(self, command: dict) -> None:
        kind = command.get("cmd")
        if not isinstance(kind, str):
            self._diagnostic("Ignoring stdin command without a command name")
            return
        if kind == "answer":
            question_id = str(command.get("question_id") or "")
            future = self._questions.pop(question_id, None)
            if future is None:
                self._diagnostic(f"Ignoring answer for unknown question: {question_id}")
            elif not future.done():
                answers = command.get("answers")
                if isinstance(answers, str):
                    answers = [answers]
                future.set_result(answers if isinstance(answers, list) else [])
        elif kind == "steer":
            value = command.get("text")
            text = value.strip() if isinstance(value, str) else ""
            running = self._turn is not None and not self._turn.done() and not self._cancelled
            delivered = bool(running and text and command.get("turn_id") == self._turn_id)
            if delivered and self._session is not None:
                self._session.enqueue_user_input(text)
            self._emit({"event": "steer_ack", "turn_id": str(command.get("turn_id") or ""), "delivered": delivered})
        elif kind == "cancel":
            self.cancel()
        else:
            self._diagnostic(f"Ignoring unknown stdin command: {kind}")

    def _resolve_questions(self, answers: list | None) -> None:
        for future in self._questions.values():
            if not future.done():
                future.set_result(answers)
        self._questions.clear()

    def cancel(self) -> None:
        self._cancelled = True
        self._resolve_questions(None)
        # A second cancellation can interrupt an async cleanup already unwinding (as in ACP).
        if self._turn is not None and not self._turn.done() and not self._turn.cancelling():
            self._turn.cancel()

    # -- parked interactions ------------------------------------------------

    async def _park(self, event: dict) -> list | None:
        if self._stdin_closed:
            return None  # nobody can answer anymore; dismiss rather than park forever
        question_id = uuid.uuid4().hex
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._questions[question_id] = future
        self._emit({"event": "question", "question_id": question_id, **event})
        try:
            return await future
        finally:
            self._questions.pop(question_id, None)

    async def _question(self, specs: list) -> list[str]:
        if not self.json_mode:
            return [DISMISSED] * len(specs)
        answers = await self._park({"kind": "ask", "questions": [{"question": spec.question, "choices": spec.choices or []} for spec in specs]})
        if answers is None:
            return [DISMISSED] * len(specs)
        return [str(answers[index]) if index < len(answers) else "" for index in range(len(specs))]

    async def _permission(self, call: ToolCall, tool: Tool, _remember: bool) -> tuple[bool, str]:
        if not self.json_mode:
            return False, ""
        event: dict = {
            "kind": "permission",
            "tool": call.name,
            "choices": ["allow", "reject"],
            "arguments": call.payload if isinstance(call.payload, dict) else {},
        }
        if view := tool.approval_view():
            event["detail"] = view.text
        answers = await self._park(event)
        # A cancel, a closed stdin or a reject is a plain refusal, never a default approve.
        return bool(answers and answers[0] == "allow"), ""
