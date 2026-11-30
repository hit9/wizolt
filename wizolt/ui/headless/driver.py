"""Headless run driver: one session, one turn, JSONL events over stdio.

The script/bot frontend (`wizolt run`). Like the ACP server it drives `Agent.run` directly on
the connection loop and never imports the terminal stack; unlike ACP it speaks line-oriented
JSON with no handshake: events out, answers/steering/cancel in. Presentation only -- session,
turn and queue semantics stay the engine's own. See design/HEADLESS.md for the wire contract.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import sys
import uuid
from typing import TYPE_CHECKING

from wizolt.agent.engine import Agent
from wizolt.agent.hooks import ToolEvent
from wizolt.agent.lifecycle import close_agent_resources, create_session, load_session
from wizolt.base import DISMISSED, ConfigError, WizoltError, run_blocking
from wizolt.config import Config, ConfigFile, RuntimeSettings
from wizolt.image import UserInput
from wizolt.providers.sync import CatalogRuntime
from wizolt.session import SessionBusyError

if TYPE_CHECKING:
    from wizolt.base import ToolCall
    from wizolt.session import Session
    from wizolt.tools.base import Tool


class _WriteProtocol(asyncio.Protocol):
    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport


class HeadlessRun:
    """One `wizolt run` invocation: assemble the session, run the prompt as one turn, and settle.

    stdin stays open for the whole turn: answers resolve parked questions and approvals, steering
    joins the running turn through the session's own queue, and cancel stops it. A steer aimed at
    a finished turn is acknowledged as not delivered and never starts a new task.
    """

    def __init__(self, prompt: str, *, config_path: str | None = None, yolo: bool = False, resume: str = "", json_mode: bool = True, cwd: str = ""):
        self.prompt = prompt
        self.config_path = config_path
        self.yolo = yolo
        self.resume = resume
        self.json_mode = json_mode
        self.cwd = cwd or os.getcwd()
        self._session: Session | None = None
        self._agent: Agent | None = None
        self._write: asyncio.WriteTransport | None = None
        self._turn: asyncio.Task | None = None
        self._turn_id = uuid.uuid4().hex
        self._questions: dict[str, asyncio.Future] = {}
        self._final_text = ""
        self._stdin_closed = False
        self._cancelled = False
        self._settled = False

    # -- wire ---------------------------------------------------------------

    def _emit(self, event: dict) -> None:
        if self.json_mode and self._write is not None:
            self._write.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))

    @staticmethod
    def _diagnostic(message: str) -> None:
        print(message, file=sys.stderr)

    # -- lifecycle ----------------------------------------------------------

    async def run(self) -> int:
        loop = asyncio.get_running_loop()
        reader: asyncio.StreamReader | None = None
        read_pipe = None
        if self.json_mode:
            self._write, _ = await loop.connect_write_pipe(_WriteProtocol, sys.stdout.buffer)
            reader = asyncio.StreamReader()
            read_pipe, _ = await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
        try:
            session = self._open_session()
        except (ConfigError, WizoltError, SessionBusyError, OSError) as error:
            self._diagnostic(f"Error: {error}")
            self._emit({"event": "error", "message": str(error)})
            if read_pipe is not None:
                read_pipe.close()
            if self._write is not None:
                self._write.close()
            return 1
        self._session = session
        # The session id goes out before any model or discovery work, so a caller can resume by
        # it even if this run later fails.
        self._emit({"event": "session", "session_id": session.uid, "cwd": session.cwd, "resumed": bool(self.resume)})
        agent: Agent | None = None
        discovery: asyncio.Task | None = None
        stdin_task: asyncio.Task | None = None
        try:
            try:
                agent = Agent(session)
                self._agent = agent
                self._wire(agent)
                discovery = asyncio.create_task(self._discover(session)) if session.mcp is not None else None
                stdin_task = asyncio.create_task(self._read_stdin(reader)) if reader is not None else None
                for sig in (signal.SIGTERM, signal.SIGINT):
                    with contextlib.suppress(NotImplementedError, ValueError):
                        loop.add_signal_handler(sig, self._cancel)
                if not session.resumed and session.skills is not None:
                    await run_blocking(session.skills.reload)
                await agent.start_session()
                if self._cancelled:
                    # A signal or cancel command landed during startup; honor it before any model work.
                    self._settled = True
                    self._emit({"event": "turn_completed", "turn_id": self._turn_id, "stop_reason": "cancelled", "result": ""})
                    return 0
                self._emit({"event": "turn_started", "turn_id": self._turn_id})
                self._turn = asyncio.create_task(self._run_turn(UserInput(self.prompt)))
                stop = await self._turn
            except asyncio.CancelledError:
                if self._turn is None or not self._turn.cancelled():
                    raise  # the run task itself was cancelled; _settle still settles the turn
                stop = "cancelled"
            self._settled = True
            self._emit({"event": "turn_completed", "turn_id": self._turn_id, "stop_reason": stop, "result": self._final_text})
            if not self.json_mode and self._final_text:
                print(self._final_text)
            return 0
        except Exception as error:  # noqa: BLE001 - startup and turn failures are reported on the wire, not raised at the caller.
            self._settled = True
            self._emit({"event": "turn_failed", "turn_id": self._turn_id, "error": str(error)})
            self._diagnostic(f"Error: {error}")
            return 1
        finally:
            await self._settle(agent, discovery, stdin_task, read_pipe)

    def _open_session(self) -> Session:
        if not self.resume:
            session = create_session(path=self.config_path, yolo=self.yolo, cwd=self.cwd)
            session.ensure_ownership()
            return session
        uid = self.resume
        if os.path.basename(uid) != uid:
            raise WizoltError("resume requires a session id")
        data = ConfigFile.load(self.config_path)
        catalog = CatalogRuntime(Config.data_dir_from(data))
        config = Config.from_dict(data, policy=catalog.policy, path=ConfigFile.resolve_path(self.config_path))
        settings = RuntimeSettings.from_dict(data, yolo=self.yolo)
        return load_session(uid, config=config, settings=settings, cwd=self.cwd, catalog=catalog)

    async def _discover(self, session: Session) -> None:
        if session.mcp is not None:
            await session.mcp.discover_auto()

    async def _settle(self, agent: Agent | None, discovery: asyncio.Task | None, stdin_task: asyncio.Task | None, read_pipe) -> None:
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
            with contextlib.suppress(Exception):
                await close_agent_resources(agent, reason="prompt_input_exit")
        try:
            if self._session is not None:
                self._session.close()
        except Exception as error:  # noqa: BLE001 - a failed close is diagnosed, never allowed to skip transport shutdown.
            self._diagnostic(f"Error closing session: {error}")
        if read_pipe is not None:
            read_pipe.close()
        if self._write is not None:
            self._write.close()

    # -- engine seams -------------------------------------------------------

    def _wire(self, agent: Agent) -> None:
        session = agent.session
        session.next_hints_available = False
        hooks = agent.hooks
        hooks.on_tool_event = self._tool_event
        hooks.question_fn = self._question
        hooks.permission_request = self._permission
        agent.output_fn = self._message
        agent.final_output_fn = self._final
        agent.tools.output_fn = lambda _output: None
        agent.tools.input_fn = self._no_input

    async def _run_turn(self, user_input: UserInput) -> str:
        assert self._agent is not None and self._session is not None
        while True:
            await self._agent.run(user_input)
            # Input can arrive after the last model request has claimed the inbox; it still
            # belongs to this turn, exactly as the terminal's typed-ahead path treats it.
            pending = next((item for item in self._session.pending_user_inputs if not item.next_turn and not item.commands), None)
            if pending is None:
                return "end_turn"
            self._session.pending_user_inputs.remove(pending)
            user_input = pending.user_input()

    def _message(self, text: str) -> None:
        # Cleanup after the terminal event (SessionEnd hooks, job kills) reports through here too;
        # the wire contract ends at turn_completed/turn_failed.
        if text and not self._settled:
            self._emit({"event": "message", "turn_id": self._turn_id, "text": text})

    def _final(self, text: str) -> None:
        self._final_text = text
        self._message(text)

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

    async def _read_stdin(self, reader: asyncio.StreamReader) -> None:
        while True:
            eof = False
            try:
                line = await reader.readuntil(b"\n")
            except asyncio.IncompleteReadError as error:
                line = error.partial
                eof = True
            except asyncio.LimitOverrunError as error:
                # Drain exactly one oversized line, as the ACP transport does; the channel lives on.
                while True:
                    await reader.readexactly(error.consumed)
                    try:
                        await reader.readuntil(b"\n")
                        break
                    except asyncio.LimitOverrunError as overrun:
                        error = overrun
                    except asyncio.IncompleteReadError:
                        eof = True
                        break
                self._diagnostic("Ignoring oversized stdin line")
                if eof:
                    break
                continue
            if line.strip():
                try:
                    command = json.loads(line)
                except ValueError:
                    self._diagnostic("Ignoring malformed stdin line (expected JSON)")
                else:
                    if isinstance(command, dict):
                        self._handle_command(command)
            if eof:
                break
        # The caller closed stdin: parked interactions dismiss, the turn itself runs on.
        self._stdin_closed = True
        self._resolve_questions(None)

    def _handle_command(self, command: dict) -> None:
        kind = command.get("cmd")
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
            text = str(command.get("text") or "").strip()
            running = self._turn is not None and not self._turn.done()
            delivered = bool(running and text and command.get("turn_id") == self._turn_id)
            if delivered and self._session is not None:
                self._session.enqueue_user_input(text)
            self._emit({"event": "steer_ack", "turn_id": str(command.get("turn_id") or ""), "delivered": delivered})
        elif kind == "cancel":
            self._cancel()
        else:
            self._diagnostic(f"Ignoring unknown stdin command: {kind}")

    def _resolve_questions(self, answers: list | None) -> None:
        for future in self._questions.values():
            if not future.done():
                future.set_result(answers)
        self._questions.clear()

    def _cancel(self) -> None:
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
