"""wizolt tool runner: batched edit planning, confirmation, and tool execution."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import inspect
import json
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any, Literal, TypeVar

from wizolt.agent.context import ContextManager
from wizolt.agent.hooks import ToolEvent, ToolPhase, UiHooks
from wizolt.agent.results import result_receipts
from wizolt.agent.vision import VisionObserver
from wizolt.base import (
    MAX_TOOL_OUTPUT_TOKENS,
    SUBAGENT_RECEIPTS_KEY,
    ApprovalView,
    Json,
    LogBlock,
    LogEdge,
    LogLine,
    LogRole,
    ToolCall,
    ToolError,
    builtin_tool_label,
    oneline,
)
from wizolt.model import ModelClient
from wizolt.sdk import PluginError
from wizolt.sdk.settings import freeze
from wizolt.session import Session, TurnDiff
from wizolt.session.types import OperationReceipt
from wizolt.shellhooks import PERMISSION_REQUEST, POST_TOOL_USE, POST_TOOL_USE_FAILURE, PRE_TOOL_USE, HookOutcome
from wizolt.source import SourceBlock, TextBlock, ToolOutput
from wizolt.tools import (
    TOOL_REGISTRY,
    AskTool,
    BashTool,
    EditTool,
    JobTool,
    MCPTool,
    NextHintsTool,
    PluginTool,
    SkillTool,
    SubagentTool,
    Tool,
    ToolScript,
    ViewImageTool,
    toolblocks,
    tooloutput,
)
from wizolt.tools.editplan import EditBatchPlan
from wizolt.tools.toolblocks import ToolDisplay
from wizolt.tools.toolscript import ScriptCancelled

_ResultT = TypeVar("_ResultT")


@dataclass(frozen=True)
class NestedRequest:
    """One ToolScript nested invocation, as data.

    The gateway deliberately takes structured calls rather than a coroutine or a callback: nothing
    a tool hands over gets to decide what runs on the runtime loop, and the runner keeps ownership
    of validation, approval, segmentation, and cancellation. `batch` is the shape the script asked
    for -- one call, or a `call_many` whose segmentation and ordering the runner applies."""

    calls: tuple[ToolCall, ...]
    batch: bool


class _NestedGateway:
    """The loop-side owner of a running ToolScript's nested calls.

    The script is synchronous Python on one dedicated worker, so its `call()` has to reach the
    runner across a thread boundary and wait for an answer. It does that by handing over call data
    and blocking its own thread on a plain future -- never by submitting a coroutine, which would
    put a tool in charge of what the loop runs.

    Admission and shutdown share one lock, so a request cannot pass the gate and then find the
    runner gone: whoever loses the race completes the worker's future with cancellation instead of
    leaving it blocked forever."""

    def __init__(self, runner: ToolRunner, loop: asyncio.AbstractEventLoop):
        self._runner = runner
        self._loop = loop
        self._lock = threading.Lock()
        self._open = True
        self._futures: set[concurrent.futures.Future] = set()
        self._active: set[asyncio.Task] = set()

    def submit(self, request: NestedRequest) -> list[tuple[str, str]]:
        """Called on the script worker: hand the calls over and block this thread on the answer."""

        future: concurrent.futures.Future = concurrent.futures.Future()
        with self._lock:
            self._futures.add(future)
        try:
            self._loop.call_soon_threadsafe(self._accept, request, future)
        except RuntimeError:
            # The loop is already gone; nothing will ever answer, so answer here.
            self._settle(future, ScriptCancelled())
        return future.result()

    def _accept(self, request: NestedRequest, future: concurrent.futures.Future) -> None:
        """On the loop: admit the request, or refuse it because shutdown got here first."""

        with self._lock:
            if not self._open:
                self._settle_locked(future, ScriptCancelled())
                return
            task = self._loop.create_task(self._serve(request, future))
            self._active.add(task)
        task.add_done_callback(self._active.discard)

    async def _serve(self, request: NestedRequest, future: concurrent.futures.Future) -> None:
        try:
            outcomes = await self._runner.run_nested(request)
        except asyncio.CancelledError:
            self._settle(future, ScriptCancelled())
            raise
        except BaseException as error:  # noqa: BLE001 - the worker must learn every ending, not hang.
            self._settle(future, error)
        else:
            self._settle(future, None, outcomes)

    def _settle(self, future: concurrent.futures.Future, error: BaseException | None, result=None) -> None:
        with self._lock:
            self._settle_locked(future, error, result)

    def _settle_locked(self, future: concurrent.futures.Future, error: BaseException | None, result=None) -> None:
        self._futures.discard(future)
        if future.done():
            return
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)

    async def close(self) -> None:
        """Close admission, quiesce active nested work, and unblock every waiting worker.

        Awaited before `run` returns, so no gateway task and no blocked worker future can
        outlive the ToolScript call that owns them."""

        with self._lock:
            self._open = False
            active = list(self._active)
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        with self._lock:
            waiting = list(self._futures)
        for future in waiting:
            self._settle(future, ScriptCancelled())


class ToolRunner:
    """Execute one batch of tool calls, returning exactly one result per call the model emitted.

    That count is what replay depends on: refused, failed, skipped, malformed, and interrupted calls
    each still produce a matching tool message, because a history with an unanswered call is invalid
    on every provider.

    A batch is segmented rather than flat. Independent read-only calls run concurrently; mutating and
    interactive ones stay ordered, and edits in one segment are planned together so their line
    origins resolve against the file the earlier edits will have left behind.

    Concurrency covers only `call()`. Every side effect — display, session bookkeeping, the returned
    messages — is applied on this thread in the model's original order. A declined confirmation
    short-circuits the rest of the batch, and observations follow all results so it stays replayable.
    """

    def __init__(self, session: Session, context: ContextManager, input_fn=input, output_fn=print):
        self.session = session
        self.context = context
        self.input_fn = input_fn
        self.output_fn = output_fn
        # The presentation seam: every optional callback the loop injects, in one typed object
        # (see wizolt.agent.hooks). A field left None keeps this runner's headless default.
        self.hooks = UiHooks()
        # How many enclosing tool calls are running the calls being logged right now. Nested calls
        # (a ToolScript's call()) are printed one level deeper per enclosing call, so the log shows
        # who made them; see nested().
        self.nesting = 0
        # The client behind explicit ViewImage vision requests, owned
        # here so cancel() reaches the in-flight request. Created lazily -- most sessions never
        # bridge an image tool call -- and shared across calls, since tool calls never overlap a
        # main-model request. See vision_client().
        self._vision_client: ModelClient | None = None
        # Loop-bound state for one run() invocation. Never reused across invocations: a
        # semaphore belongs to the loop that created it, and this runner outlives any single loop.
        self._capacity: asyncio.Semaphore | None = None
        self._gateway: _NestedGateway | None = None
        self.active_calls: tuple[ToolCall, ...] = ()
        self._result_receipts: dict[str, dict[str, str]] = {}

    @contextlib.contextmanager
    def nested(self):
        """Run a block with everything it logs indented one level deeper.

        Held by a tool that runs other tool calls (ToolScript), so its nested calls are printed as
        children of the call that made them. Restored on the way out even if the script raised, so
        one failure cannot leave the rest of the session permanently indented."""
        self.nesting += 1
        try:
            yield
        finally:
            self.nesting -= 1

    def emit(self, block: str | LogBlock) -> None:
        """Print a log block at the current nesting depth. Wrapping a block in another LogBlock is
        exactly one indent level to LogBlock.walk, so depth costs nothing but the wrapper. Plain
        strings (a tool display that renders itself, e.g. Note) carry no tree to indent.

        A block with no line in it prints no line either: a call that returned nothing, under a
        call line the runner already drew, is not a blank row in the transcript. One that redraws
        itself is still printed, drawing nothing: a record format switched later can give it rows."""
        if isinstance(block, LogBlock):
            if not block.items and block.redraw is None:
                return
            for _ in range(self.nesting):
                block = LogBlock([self.rooted(block)], gutter=True)
        self.output_fn(block)

    def tool_event(self, call: ToolCall, phase: ToolPhase, output: str = "", elapsed: float | None = None) -> None:
        """Report one structured lifecycle fact when a presenter asked for them. The textual log
        is independent: an embedding may want events with no log, or the log with no events."""
        if self.hooks.on_tool_event is not None:
            arguments = dict(call.payload) if isinstance(call.payload, dict) else {}
            self.hooks.on_tool_event(ToolEvent(call.id, call.name, arguments, phase, output, elapsed))

    @classmethod
    def rooted(cls, block: LogBlock) -> LogBlock:
        """Give a nested block's root lines the tree's continuation edge.

        Indent alone leaves a nested call looking like an ordinary one that happens to sit further
        right. The edge here and the rail the gutter draws under it are the same column, so the
        script, each call it made -- including everything that call logged below itself -- and the
        result it returned read as one unbroken bracket. Lines that already carry an edge are a
        block's own children and keep it. A block that redraws itself still does, rooted."""
        redraw = block.redraw
        return LogBlock(
            [
                cls.rooted(item) if isinstance(item, LogBlock) else replace(item, edge=LogEdge.CONTINUE) if item.edge is LogEdge.NONE else item
                for item in block.items
            ],
            redraw=(lambda: cls.rooted(LogBlock(redraw())).items) if redraw is not None else None,
        )

    def vision_client(self) -> ModelClient:
        """The client behind tool-side vision requests, owned here so cancel() can abort one.

        The ViewImage observation would otherwise run on a throwaway client nobody can
        reach, leaving Ctrl-C dead until the provider timeout. Created lazily because most
        sessions never bridge an image tool call."""
        if self._vision_client is None:
            self._vision_client = ModelClient(self.session)
        return self._vision_client

    def request_tool_stop(self, tool: Tool) -> None:
        """Ask one tool to stop, and note it. Never a claim that anything stopped -- the runner
        still waits for the invocation to finish before it reports cancellation."""

        with contextlib.suppress(Exception):
            tool.request_stop()
        if isinstance(tool, AskTool) and self.hooks.cancel_input is not None:
            # A worker parked on the user answers nothing on its own: resolve the prompt as
            # cancelled so it returns, which `Ask` reads as a dismissal.
            with contextlib.suppress(Exception):
                self.hooks.cancel_input()

    @contextlib.asynccontextmanager
    async def _bounded(self):
        """Hold one unit of the invocation's tool-execution capacity.

        Acquired before a worker is submitted and released only after that worker has finished,
        cancellation included: capacity a cancelled call is still quiescing is not capacity."""

        capacity = self._capacity
        if capacity is None:
            yield
            return
        async with capacity:
            yield

    async def _run_in_executor(self, invoke: Callable[[], _ResultT], tool: Tool | None = None, *, executor=None) -> _ResultT:
        """Run one synchronous tool body on a worker, and never abandon it.

        Cancelling the task that is waiting does not cancel the work: the worker keeps running,
        with whatever files, subprocesses, and session state it is holding. So cancellation here
        means ask the tool to stop, keep waiting, and only then report cancellation upward. A
        failure raised by a worker that was already being cancelled is a cleanup detail and must
        not replace the cancellation the turn is unwinding on."""

        loop = asyncio.get_running_loop()
        async with contextlib.AsyncExitStack() as stack:
            await stack.enter_async_context(self._bounded())
            future = loop.run_in_executor(executor, invoke)
            cancel_error: asyncio.CancelledError | None = None
            while not future.done():
                try:
                    # `wait` rather than awaiting the future: it never raises the worker's own
                    # outcome, so that outcome is still there to be read off the future below. A
                    # shield would leave it to be collected by the loop's exception handler, which
                    # is exactly the kind of unobserved ending this runner is not allowed to have.
                    await asyncio.wait({future})
                except asyncio.CancelledError as error:
                    cancel_error = cancel_error or error
                    if tool is not None:
                        self.request_tool_stop(tool)
            try:
                result = future.result()
            except BaseException as worker_error:
                if cancel_error is None:
                    raise
                self.report_cleanup_error(worker_error)
                raise cancel_error from None
            if cancel_error is not None:
                raise cancel_error
            return result

    def report_cleanup_error(self, error: BaseException) -> None:
        """A worker that failed while it was being cancelled. Recorded, never raised over the
        cancellation: the turn is ending either way, and the tool's own result boundary is gone."""

        if isinstance(error, (asyncio.CancelledError, KeyboardInterrupt, ScriptCancelled)):
            return
        self.session.record_tool_error("-", "cancel", [], f"ToolError while cancelling: {error}")

    async def call_tool(self, tool: Tool, planned_edit: EditBatchPlan.PlannedEdit | None = None) -> str | ToolOutput:
        """Run one tool's own work under the execution policy for its kind.

        The policy lives here rather than on each Tool: what may overlap, what must not be
        abandoned, and what must stay on the loop are properties of the batch this runner is
        executing, not of the tool's business logic."""

        if isinstance(tool, ViewImageTool):
            # The runner owns the vision client, so cancelling the turn reaches an in-flight
            # observation instead of leaving it to wait out the provider timeout.
            tool.vision_observe = VisionObserver(self.vision_client()).observe
            return await tool.call()
        if isinstance(tool, ToolScript):
            tool.runner = self
            return await self._run_script(tool)
        if isinstance(tool, SkillTool):
            # Skill loading and command expansion are native asynchronous operations.
            # A fork submits work to the agent group and waits for its report.
            return await tool.call()
        if isinstance(tool, BashTool):
            return await tool.call()
        if isinstance(tool, JobTool):
            # Waiting is native asyncio. The process handle itself remains Popen-backed so a
            # background job can outlive the turn and the loop that started it.
            return await tool.call()
        if isinstance(tool, AskTool):
            return await self.await_user(tool.call())
        if isinstance(tool, SubagentTool):
            # Agent-group operations use native asyncio tasks and never enter the thread pool.
            return await tool.call()
        if isinstance(tool, MCPTool):
            # Native: the manager's operations are coroutines on this loop, so a cancelled turn
            # reaches the FastMCP client itself and its teardown is awaited before this returns.
            return await tool.call()
        if tool.MUTATES or tool.PRODUCES_MODEL_OBSERVATION or isinstance(tool, NextHintsTool):
            # Session mutation stays serialized on the loop. Edit's material transaction is the
            # exception inside this branch: PlannedEdit applies it through run_blocking, then
            # publishes its receipt here before cancellation is observed.
            self._raise_if_cancelled()
            try:
                if planned_edit and isinstance(tool, EditTool):
                    return await planned_edit.apply(tool)
                if inspect.iscoroutinefunction(tool.call):
                    return await tool.call()
                return tool.call()
            finally:
                self._raise_if_cancelled()
        if inspect.iscoroutinefunction(tool.call):
            # Any other native-async tool (Skill running a skill's `!`commands``) owns its awaits.
            return await tool.call()
        # Everything else -- reads, searches -- is bounded synchronous work.
        return await self._run_in_executor(tool.call, tool)

    @contextlib.asynccontextmanager
    async def execution(self, call: ToolCall, tool: Tool):
        """Observe the admitted body, shared by serial, parallel and nested execution.

        Approval and argument rejection happen before entry. A script is one execution and
        its children are separate executions with parent IDs; no model-round approximation.
        Cancellation settles facts before observers run, so live counts cannot remain stuck.
        """
        plugins = self.session.plugins
        if plugins is None:
            yield
            return
        item = plugins.activity.start(call.id, call.name)
        token = plugins.activity.parent.set(item.id)
        outcome = "completed"
        try:
            await plugins.emit("tool.started", tool=item)
            yield
            if isinstance(tool, BashTool) and tool.exit_code not in (None, 0):
                outcome = "failed"
        except (asyncio.CancelledError, ScriptCancelled):
            outcome = "cancelled"
            raise
        except BaseException:
            outcome = "failed"
            raise
        finally:
            settled = plugins.activity.finish(item, outcome)
            plugins.activity.parent.reset(token)
            await plugins.emit("tool.finished", tool=settled)

    @staticmethod
    def _raise_if_cancelled() -> None:
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise asyncio.CancelledError

    async def run(self, calls: list[ToolCall], batch_suffix: str = "") -> list[Json]:
        loop = asyncio.get_running_loop()
        # Per invocation, never per runner: these are loop-bound, and this runner outlives loops.
        self._capacity = asyncio.Semaphore(max(1, self.session.settings.max_parallel_tools))
        self._gateway = _NestedGateway(self, loop)
        # A plugin tool the turn offers directly runs as the gateway call it stands for.
        calls = [PluginTool.resident_call(self.session, call) for call in calls]
        self.active_calls = tuple(calls)
        self._result_receipts.clear()
        try:
            return await self._run_batch(calls, batch_suffix)
        finally:
            self.active_calls = ()
            self._result_receipts.clear()
            gateway, self._gateway = self._gateway, None
            self._capacity = None
            if gateway is not None:
                await gateway.close()

    async def _run_batch(self, calls: list[ToolCall], batch_suffix: str = "") -> list[Json]:
        messages: list[Json] = []
        observations: list[Json] = []
        # Shared, mutated across segments: `first` controls which display carries batch_suffix;
        # `refused` short-circuits the rest of the batch once a confirmation is declined.
        state = {"first": True, "refused": False}
        for call in calls:
            self.tool_event(call, "pending")
        echoed = self.session.config.provider.builtin_function_names()
        index = 0
        while index < len(calls):
            if state["refused"]:
                messages.append(self.skip_message(calls[index]))
                index += 1
                continue
            if calls[index].name in echoed:
                messages.append(self.builtin_echo_message(calls[index]))
                index += 1
                continue
            end = self.parallel_segment_end(calls, index)
            if end - index >= 2 and self.session.settings.max_parallel_tools > 1:
                messages.extend(await self.run_parallel(calls[index:end], batch_suffix, state))
                index = end
                continue
            end = index + 1 if self.edit_barrier(calls[index]) else self.edit_segment_end(calls, index)
            messages.extend(await self.run_serial(calls[index:end], batch_suffix, state, observations))
            index = end
        return [*messages, *observations]

    async def run_nested(self, request: NestedRequest) -> list[tuple[str, str]]:
        """The loop-side half of ToolScript's gateway: run one nested request the runner's own way.

        A `call_many` gets the baseline segmentation, concurrency cap, and original-order
        publication; a single `call` takes the ordinary path, confirmation included. Every call was
        validated by the script boundary before any of them reached here."""

        calls = list(request.calls)
        for call in calls:
            self.tool_event(call, "pending")
        if not request.batch:
            status, message, _ = await self._run_nested_one(calls[0])
            return [(status, message)]
        outcomes: list[tuple[str, str]] = []
        index = 0
        while index < len(calls):
            end = index
            while end < len(calls) and self.parallel_safe(calls[end]):
                end += 1
            segment = calls[index:end]
            if len(segment) > 1:
                raw = await self._execute_readonly_segment(segment)
                for call, outcome in zip(segment, raw):
                    outcomes.append(("ok" if outcome[0] == "ok" else "failed", await self.finalize_outcome(call, outcome)))
                index = end
                continue
            # A lone parallel-safe call has nothing to overlap with, and anything else must run on
            # its own anyway: both take the ordinary single-call path, confirmation included.
            status, message, _ = await self._run_nested_one(calls[index])
            outcomes.append((status, message))
            index += 1
        return outcomes

    async def _run_nested_one(self, call: ToolCall) -> tuple[str, str, Json | None]:
        """One nested call, through the same tool interception as a top-level call."""
        if self.intercepted(call):
            return await self.run_intercepted(call)
        return await self._run_single(call)

    async def _run_single(self, call: ToolCall, batch_suffix: str = "", detached: dict | None = None) -> tuple[str, str, Json | None]:
        """One call on its own. An Edit goes through a single-element plan so it behaves exactly like a
        top-level single Edit -- source-view planning, stale checks, write-time verification."""

        if call.name == "Edit":
            plan = await EditBatchPlan(self.session).build([call])
            return await self.run_one(
                call, batch_suffix=batch_suffix, planned_edit=plan.planned.get(call.id), plan_error=plan.errors.get(call.id, ""), detached=detached
            )
        return await self.run_one(call, batch_suffix=batch_suffix, detached=detached)

    def offered(self, call: ToolCall) -> bool:
        """Whether this turn's `tools.offer` settled on the call's tool. A gateway call to a plugin
        tool offered directly counts as that tool, even when `Plugin` itself was removed."""
        offered = self.session.offered_tools
        if offered is None or call.name in offered:
            return True
        payload = call.payload if call.name == PluginTool.NAME and isinstance(call.payload, dict) else {}
        return payload.get("action") == "call" and f"{payload.get('name')}.{payload.get('tool')}" in offered

    def intercepted(self, call: ToolCall) -> bool:
        """Whether a ``tool.call`` interceptor matches. Matching calls leave batch segmentation and
        run singly, so plans and approval are built from the final, rewritten call."""
        plugins = self.session.plugins
        return plugins is not None and plugins.interception.would_match("tool.call", tool=call.name)

    async def run_intercepted(self, call: ToolCall, batch_suffix: str = "") -> tuple[str, str, Json | None]:
        """The ``tool.call`` adapter, shared by ordinary and ToolScript nested calls.

        Identity is fixed; only arguments may change, and the rewritten call takes the ordinary
        path from validation through PreToolUse, approval, execution observers and post-tool
        hooks. The receipt is checkpointed when core execution starts and when it completes,
        before wrappers resume. Hook feedback is host-owned and re-appended after wrappers.
        """
        from wizolt.sdk import operations  # Only a matching registration needs operation values.
        from wizolt.sdk.operations import thaw

        plugins = self.session.plugins
        assert plugins is not None
        arguments = freeze(dict(call.payload) if isinstance(call.payload, dict) else {})
        original = operations.ToolCall(call.id, call.name, arguments)
        receipt = self.session.record_operation(OperationReceipt(uuid.uuid4().hex, "tool.call", call.id, OperationReceipt.clip(thaw(arguments))))
        core_outcome: dict = {}

        async def core(value: operations.Value) -> operations.Value:
            assert isinstance(value, operations.ToolCall)
            final = call if value.arguments == arguments else ModelClient.tool_call(call.id, call.name, thaw(value.arguments))
            receipt.effective = OperationReceipt.clip(thaw(value.arguments))
            receipt.core = "started"
            await self.session.save_snapshot()
            detached: dict = {}
            try:
                status, message, observation = await self._run_single(final, batch_suffix, detached)
            except BaseException:
                receipt.core = "interrupted" if detached.get("executed") else "not_run"
                raise
            receipt.core = ("completed" if status == "ok" else "failed") if detached.get("executed") else "not_run"
            receipt.actual = key.group(1) if (key := re.match(r"tool (tr\.\d+)\b", message)) else ""
            core_outcome.update(status=status, message=message, observation=observation, feedback="".join(detached.get("feedback", [])))
            await self.session.save_snapshot()  # The actual outcome is durable before wrappers resume.
            return operations.ToolResult(message, "ok" if status == "ok" else "failed")

        trace: dict = {}
        try:
            result = await plugins.interception.run("tool.call", original, core, trace=trace)
        except PluginError as error:
            receipt.wrapper_failure = OperationReceipt.clip(str(error))
            self.emit(LogBlock.hierarchy(None, [LogLine("plugin", oneline(str(error), 220), LogRole.ERROR, LogEdge.END)]))
            if not core_outcome:
                return "failed", self.reject(call, f"ToolError: {error}", d=ToolDisplay(batch_suffix=batch_suffix)), None
            # The tool ran: its actual outcome stands, and the failed wrapper is named beside it.
            delivered = f"{core_outcome['message']}\nplugin interceptor failed after the tool ran: {error}{core_outcome['feedback']}"
            return "failed", delivered, core_outcome["observation"]
        finally:
            receipt.origin = trace.get("origin", "core")
            receipt.shaped = tuple(trace.get("shaped", ()))
            receipt.delivered = True  # Interrupts settle the call too; only a crash skips this.
            await self.session.save_snapshot()
        owner = receipt.origin.partition("/")[0]
        if isinstance(result, operations.Refusal):
            return "failed", self.reject(call, f"Refused by plugin {owner}: {result.reason}", d=ToolDisplay(batch_suffix=batch_suffix)), None
        assert isinstance(result, operations.ToolResult)
        status = "ok" if result.status == "ok" else "failed"
        if not core_outcome:
            # Produced by a plugin: recorded as such, never as if the tool had run.
            display = f"{tooloutput.short_call(self.session, call)} [plugin {owner}]"
            self.emit(LogBlock([LogLine(display, oneline(result.content, 120), LogRole.TOOL if status == "ok" else LogRole.ERROR, LogEdge.BRANCH)]))
            self.tool_event(call, "completed" if status == "ok" else "failed", result.content)
            return status, self.tool_message(call, "", result.content, status=status, display=display), None
        if result.content != core_outcome["message"]:
            # Subagent proof of delivery describes the output the tool produced; a rewritten
            # result may not carry those child results to the model, so claim nothing.
            self._result_receipts.pop(call.id, None)
        if core_outcome["status"] == "refused":
            status = "refused"  # The user's refusal still stops the rest of the batch.
        return status, result.content + core_outcome["feedback"], core_outcome["observation"]

    async def _run_script(self, tool: ToolScript) -> str | ToolOutput:
        """Run a ToolScript on a worker of its own, with its nested calls served from this loop.

        The dedicated worker is the point: the script blocks synchronously while its nested calls
        run, so it must not sit in the same bounded capacity those calls need to execute. On
        cancellation the token is set, the gateway stops admitting and unblocks whatever the script
        is waiting on, and only then is the worker awaited -- a script is never abandoned."""

        loop = asyncio.get_running_loop()
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="toolscript")
        try:
            budget_holder: list[Any] = []
            tool.on_budget = budget_holder.append
            # Nested requests cross a thread before returning to the loop. Carry only the
            # execution context, so their parent ID survives without global mutable state.
            future = loop.run_in_executor(executor, contextvars.copy_context().run, tool.call)
            cancel_error: asyncio.CancelledError | None = None
            while not future.done():
                try:
                    # `wait`, not the future itself: the script's own outcome stays on the future
                    # for the read below instead of escaping into the loop's exception handler.
                    await asyncio.wait({future})
                except asyncio.CancelledError as error:
                    cancel_error = cancel_error or error
                    for budget in budget_holder:
                        budget.cancel()
                    gateway = self._gateway
                    if gateway is not None:
                        await gateway.close()
            try:
                result = future.result()
            except BaseException as worker_error:
                if cancel_error is None:
                    raise
                self.report_cleanup_error(worker_error)
                result = ""
            if cancel_error is not None:
                raise cancel_error
            return result
        finally:
            tool.on_budget = None
            executor.shutdown(wait=True)

    def nested_calls(self, calls: list[ToolCall], *, batch: bool) -> list[tuple[str, str]]:
        """Called on the ToolScript worker: hand nested calls to the loop and wait for their results."""

        gateway = self._gateway
        if gateway is None:
            raise ToolError("ToolScript nested calls require a running tool runner")
        return gateway.submit(NestedRequest(tuple(calls), batch))

    def builtin_echo_message(self, call: ToolCall) -> Json:
        """Answer a provider's own builtin function by returning its arguments unchanged.

        The provider runs the tool; the call it emits is a handshake, and the documented client
        side of it is to send the arguments straight back. The result therefore skips confirmation,
        the registry, and the usual `tool ... output:` framing — anything added here would reach the
        provider as part of its own protocol. It is logged like a tool call so the transcript still
        shows that the work happened.
        """
        # An unrecognized name is parsed as a single raw payload, which is exactly what to echo.
        payload = call.args[0] if len(call.args) == 1 else call.args
        content = json.dumps(payload, ensure_ascii=False)
        label = builtin_tool_label(call.name)
        self.emit(LogBlock([LogLine(label, oneline(content, 120), LogRole.TOOL, LogEdge.BRANCH)]))
        self.tool_event(call, "completed", content)
        return {"role": "tool", "tool_call_id": call.id, "name": call.name, "content": content}

    def skip_message(self, call: ToolCall) -> Json:
        content = self.tool_message(call, "", "Skipped: previous tool call was refused", status="failed")
        self.tool_event(call, "failed", "Skipped: previous tool call was refused")
        return {"role": "tool", "tool_call_id": call.id, "content": content}

    async def run_serial(self, segment: list[ToolCall], batch_suffix: str, state: dict[str, bool], observations: list[Json]) -> list[Json]:
        messages: list[Json] = []
        planned = [call for call in segment if call.name == "Edit" and not self.intercepted(call)]
        plan = await EditBatchPlan(self.session).build(planned) if planned else EditBatchPlan(self.session)
        for call in segment:
            suffix = batch_suffix if state["first"] else ""
            state["first"] = False
            if self.intercepted(call):
                status, content, observation = await self.run_intercepted(call, batch_suffix=suffix)
            else:
                status, content, observation = await self.run_one(
                    call, batch_suffix=suffix, planned_edit=plan.planned.get(call.id), plan_error=plan.errors.get(call.id, "")
                )
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
            if receipts := self._result_receipts.pop(call.id, None):
                messages[-1][SUBAGENT_RECEIPTS_KEY] = receipts
            if observation is not None:
                observations.append(observation)
            if status == "refused":
                state["refused"] = True
        return messages

    async def run_parallel(self, segment: list[ToolCall], batch_suffix: str, state: dict[str, bool]) -> list[Json]:
        # Run the pure tool.call() work concurrently, but apply all side effects (display, session
        # bookkeeping, tool messages) on the loop in request order, so output and the results handed
        # back to the model match the order the model issued the calls.
        outcomes = await self._execute_readonly_segment(segment)
        messages: list[Json] = []
        for call, outcome in zip(segment, outcomes):
            suffix = batch_suffix if state["first"] else ""
            state["first"] = False
            content = await self.finalize_outcome(call, outcome, batch_suffix=suffix)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
        return messages

    async def _execute_readonly_segment(self, segment: list[ToolCall]) -> list[tuple[str, str | ToolOutput, str | None, float, object | None]]:
        """Run one run of independent read-only calls concurrently, bounded by the invocation's
        capacity, and hand their outcomes back in the model's original order.

        Each call is its own child task so cancellation reaches each of them; the whole set is then
        awaited before cancellation propagates, because a read that is still running is still
        holding a file handle and a worker. An ordinary tool failure is converted at that call's own
        result boundary and never cancels a healthy sibling."""

        children = [asyncio.ensure_future(self.execute_readonly(call)) for call in segment]
        try:
            results = await asyncio.gather(*children)
        except asyncio.CancelledError:
            for child in children:
                child.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            raise
        except BaseException:
            for child in children:
                child.cancel()
            await asyncio.gather(*children, return_exceptions=True)
            raise
        return list(results)

    def parallel_segment_end(self, calls: list[ToolCall], start: int) -> int:
        end = start
        while end < len(calls) and self.parallel_safe(calls[end]):
            end += 1
        return end

    def parallel_safe(self, call: ToolCall) -> bool:
        # A call may run concurrently only if it neither mutates state nor blocks on interactive
        # input: read-only, auto-approved, non-interactive tools (Read/ViewImage, read-only MCP).
        # Edit is coordinated serially by EditBatchPlan; Bash streams live output and mutates; Ask
        # blocks on the user. An intercepted call runs singly through its chain.
        tool_class = TOOL_REGISTRY.get(call.name)
        if self.intercepted(call):
            return False
        if (
            # An unavailable call takes the single-call path, which is where it is refused.
            (self.session.tool_names and call.name not in self.session.tool_names)
            or not self.offered(call)
            or tool_class is None
            or call.name in ("Subagent", "Edit", "NextHints")
            or tool_class in (BashTool, JobTool, AskTool, ToolScript)
            or tool_class.PRODUCES_MODEL_OBSERVATION
            or (self.session.shell_hooks is not None and self.session.shell_hooks.watches_tool(self.session, call.name))
        ):
            return False
        if tool_class is PluginTool:
            # Only the host-state answers (list/describe) may overlap: a plugin `call`, read-only or
            # not, stays serial until the worker's concurrency contract is documented.
            try:
                return PluginTool(self.session, call.args).payload().get("action") in ("list", "describe")
            except Exception:  # noqa: BLE001 - malformed args are never parallel-safe.
                return False
        try:
            return not tool_class(self.session, call.args).needs_confirmation()
        except Exception:  # noqa: BLE001 - malformed third-party tool implementations are never parallel-safe.
            return False

    async def execute_readonly(self, call: ToolCall) -> tuple[str, str | ToolOutput, str | None, float, object | None]:
        # Pure execution for one parallel call: returns (kind, output, display, elapsed, recovery)
        # and performs no display or session writes (those happen in finalize_outcome on the loop).
        # Mirrors run_one's branches, minus confirmation (parallel_safe guarantees none is needed).
        # Recovery is the structured source output a ToolError carries, if any.
        started = time.monotonic()
        tool_class = TOOL_REGISTRY.get(call.name)
        if tool_class is None:
            return "reject", f"ToolError: unknown tool {call.name}", None, 0.0, None
        tool = tool_class(self.session, call.args)
        display = None
        try:
            display = tooloutput.short_call(self.session, call, tool.short_args())
            if call.error:
                raise ToolError(call.error)
            # Native async calls are cancelled at their resource; other read-only tools remain
            # bounded blocking work whose executor future is awaited through cancellation.
            self.tool_event(call, "in_progress")
            async with self.execution(call, tool):
                output = await (tool.call() if inspect.iscoroutinefunction(tool.call) else self._run_in_executor(tool.call))
        except ToolError as error:
            return "reject", f"ToolError: {error}", display, time.monotonic() - started, error.recovery
        except Exception as error:  # noqa: BLE001 - tool failures are serialized back to the model.
            return "error", f"ToolError: {error}", display, time.monotonic() - started, None
        return "ok", output, display, time.monotonic() - started, None

    async def finalize_outcome(self, call: ToolCall, outcome: tuple[str, str | ToolOutput, str | None, float, object | None], batch_suffix: str = "") -> str:
        kind, output, display, elapsed, recovery = outcome
        d = ToolDisplay(batch_suffix=batch_suffix, display=display)
        if kind == "ok":
            return await self.finish(call, output, elapsed=elapsed, d=d)
        if kind == "reject":
            return self.reject(call, str(output), d=d, recovery=recovery)
        # An unexpected exception carries no structured recovery; only ToolError does, and that is
        # the "reject" branch above.
        return await self.finish(call, output, failed=True, elapsed=elapsed, d=d)

    def edit_segment_end(self, calls: list[ToolCall], start: int) -> int:
        end = start
        while end < len(calls) and not self.edit_barrier(calls[end]):
            end += 1
        return end

    def edit_barrier(self, call: ToolCall) -> bool:
        if self.intercepted(call):
            return True  # Its plan is built after rewriting, never from the original arguments.
        tool_class = TOOL_REGISTRY.get(call.name)
        return call.name != "Edit" and (tool_class is None or tool_class.MUTATES or tool_class.PRODUCES_MODEL_OBSERVATION)

    async def run_one(
        self,
        call: ToolCall,
        batch_suffix: str = "",
        planned_edit: EditBatchPlan.PlannedEdit | None = None,
        plan_error: str | tuple[str, object | None] = "",
        detached: dict | None = None,
    ) -> tuple[str, str, Json | None]:
        """Run one tool call, returning (status, tool message, optional observation).

        With ``detached`` (an intercepted call's core), hook feedback goes to
        ``detached["feedback"]`` instead of the message, and ``detached["executed"]`` records
        whether core execution began.

        Every exit produces a message — unknown tool, malformed arguments, refusal, exception — because
        the batch owes the model one result per emitted call. The status is what the caller acts on:
        "refused" short-circuits the remaining calls, "failed" does not.

        Ordering carries meaning. The display line is built before confirmation so a declined call still
        shows what was asked, and Bash's live preview starts only after approval so nothing streams out
        of a call the user has not agreed to run.
        """
        tool_class = TOOL_REGISTRY.get(call.name)
        if tool_class is None:
            return "failed", self.reject(call, f"ToolError: unknown tool {call.name}", d=ToolDisplay(batch_suffix=batch_suffix)), None
        if self.session.tool_names and call.name not in self.session.tool_names:
            return "failed", self.reject(call, f"ToolError: {call.name} is not available in this session", d=ToolDisplay(batch_suffix=batch_suffix)), None
        if not self.offered(call):
            return "failed", self.reject(call, f"ToolError: {call.name} is not offered in this turn", d=ToolDisplay(batch_suffix=batch_suffix)), None
        if call.error:
            return "failed", self.reject(call, f"ToolError: {call.error}", d=ToolDisplay(batch_suffix=batch_suffix)), None
        tool = tool_class(self.session, call.args)
        if isinstance(tool, (BashTool, JobTool)):
            tool.live_output = self.hooks.live_output
        feedback: list[str] | None = None if detached is None else detached.setdefault("feedback", [])
        started = time.monotonic()
        d = ToolDisplay(batch_suffix=batch_suffix)
        if isinstance(tool, AskTool):
            tool.question_fn = self.hooks.question_fn
        pre = HookOutcome()
        executing = False
        try:
            d.display = tooloutput.short_call(self.session, call, tool.short_args())
            if plan_error:
                # A batch plan failure carries (message, recovery); attach the recovery so the
                # rendered failure still hands the model a fresh view.
                message, recovery = plan_error if isinstance(plan_error, tuple) else (plan_error, None)
                raise ToolError(message, recovery=recovery)
            pre = await self.tool_hooks(PRE_TOOL_USE, call)
            if pre.blocked:
                raise ToolError(f"blocked by PreToolUse hook: {pre.reason}")
            # A hook's "ask" wins over everything; its "allow", and an active skill's allowed-tools,
            # grant what yolo would, for this one call.
            needs_confirmation = tool.needs_confirmation() or pre.permission == "ask"
            pre_approved = pre.permission != "ask" and (
                self.session.settings.yolo
                or pre.permission == "allow"
                or (self.session.skills is not None and self.session.skills.approves(self.session.active_skills, call))
            )
            if needs_confirmation and pre_approved and not tool.always_confirms():
                d.auto = True
                approval = toolblocks.approval_display(self.session, call, tool, "auto", batch_suffix=batch_suffix, planned_edit=planned_edit)
                # The "auto …" header duplicates the result line; only surface it when it carries a
                # preview the result line won't repeat (e.g. an Edit diff). The auto-approval itself
                # is recorded by the [auto] tag on the result line below.
                if approval.has_children:
                    self.emit(approval)
                    d.nested_display = True
            elif needs_confirmation:
                d.nested_display = True
                confirmed, reason = await self.confirm(call, tool, batch_suffix=batch_suffix, planned_edit=planned_edit, force_prompt=pre.permission == "ask")
                if not confirmed:
                    output = "Cancelled: user refused tool call" + ((": " + reason) if reason else "")
                    message = await self.finish(call, output, failed=True, elapsed=time.monotonic() - started, d=d)
                    return "refused", self.with_hook_feedback(message, pre, PRE_TOOL_USE, into=feedback), None
                d.approved = True
            if isinstance(tool, BashTool) and self.hooks.live_start is not None:
                if not d.nested_display:
                    self.emit(toolblocks.running_line(self.session, call, d, batch_suffix))
                    d.nested_display = True
                self.hooks.live_start()
            elif isinstance(tool, JobTool) and tool.blocks_agent() and self.hooks.live_start is not None:
                # A blocking Job wait streams the job's log into the same live preview as Bash, so
                # it draws the root line up front and hands the preview the wait budget for the
                # countdown, exactly like Bash's pre-block.
                if not d.nested_display:
                    self.emit(toolblocks.running_line(self.session, call, d, batch_suffix))
                    d.nested_display = True
                self.hooks.live_start(tool.wait_budget(tool.payload()))
            elif tool.blocks_agent() and not d.nested_display:
                # A blocking call with no live preview wired up (e.g. headless, or a Job wait
                # outside the runner) still prints its call line now -- as a leaf the finish block
                # will hang children under -- so the user sees the agent is waiting instead of a
                # blank screen until the result lands. Skipped when something already drew a root
                # (an approval block, an auto preview); a second copy of the same line is noise,
                # not reassurance.
                self.emit(toolblocks.running_line(self.session, call, d, batch_suffix))
                d.nested_display = True
            executing = True
            self.tool_event(call, "in_progress")
            if detached is not None:
                detached["executed"] = True
            async with self.execution(call, tool):
                output = await self.call_tool(tool, planned_edit)
            if isinstance(tool, ViewImageTool) and tool.vision_entry_label:
                d.vision_entry = tool.vision_entry_label
            observation = tool.model_observation()
        except ToolError as error:
            status, observation = "failed", None
            output = f"ToolError: {error}"
            message = self.reject(call, output, d=d, recovery=error.recovery)
        except Exception as error:  # noqa: BLE001 - tool failures are serialized back to the model.
            status, observation = "failed", None
            output = f"ToolError: {error}"
            message = await self.finish(call, output, failed=True, elapsed=time.monotonic() - started, d=d)
        else:
            status = "ok"
            message = await self.finish(call, output, elapsed=time.monotonic() - started, turn_diff=tool.turn_diff(), d=d)
            if isinstance(tool, BashTool) and tool.exit_code is not None:
                self.session.record_command_result(tool.command(), tool.exit_code, workdir=tool.execution_workdir)
        message = self.with_hook_feedback(message, pre, PRE_TOOL_USE, into=feedback)
        if executing:
            failed = status == "failed" or (isinstance(tool, BashTool) and tool.exit_code not in (None, 0))
            event = POST_TOOL_USE_FAILURE if failed else POST_TOOL_USE
            text = ToolOutput.of(output).retained_text
            fields = {"error": text, "is_interrupt": False} if failed else {"tool_response": text}
            post = await self.tool_hooks(event, call, fields)
            message = self.with_hook_feedback(message, post, event, into=feedback)
        return status, message, observation

    async def tool_hooks(self, event: str, call: ToolCall, fields: Json | None = None) -> HookOutcome:
        """Run one tool event's shell hooks. A hook that broke is the user's to fix: it is shown
        here and never reaches the model, which could not act on it."""
        hooks = self.session.shell_hooks
        if hooks is None:
            return HookOutcome()
        outcome = await hooks.fire(event, self.session, {"tool_input": call.hook_input(), "tool_use_id": call.id, **(fields or {})}, tool_name=call.name)
        for failure in outcome.failures:
            self.emit(LogBlock.hierarchy(None, [LogLine("hook", oneline(failure, 220), LogRole.ERROR, LogEdge.END)]))
        return outcome

    def with_hook_feedback(self, message: str, outcome: HookOutcome, event: str = POST_TOOL_USE, into: list[str] | None = None) -> str:
        """Keep hook context with its matching result, including failed and refused calls.

        With ``into``, the feedback is collected separately: an intercepted call re-appends it
        after its wrappers, so host-owned hook records cannot be removed by a plugin."""
        lines = ([outcome.reason] if outcome.blocked else []) + list(outcome.context)
        if not lines:
            return message
        self.emit(LogBlock.hierarchy(None, [LogLine("hook", oneline(line, 220), LogRole.META, LogEdge.END) for line in lines]))
        suffix = f"\n{event} hook feedback:\n" + "\n".join(lines)
        if into is not None:
            into.append(suffix)
            return message
        return message + suffix

    def reject(
        self,
        call: ToolCall,
        output: str,
        *,
        d: ToolDisplay | None = None,
        recovery: object | None = None,
    ) -> str:
        """A refused or failed call. `recovery` is structured source output carried by a ToolError
        (e.g. a fresh view from a stale Edit): its views are registered and rendered here, on the
        main thread, without parsing error strings."""
        d = d or ToolDisplay()
        recovery_output = isinstance(recovery, ToolOutput) and recovery.has_source
        text = output + "\n" + self._render_source_output(call, recovery) if recovery_output else output
        self.session.record_tool_error("-", call.name, call.args, text)
        self.emit(
            LogBlock.hierarchy(None, [LogLine("error", oneline(output.removeprefix("ToolError:").strip(), 220), LogRole.ERROR, LogEdge.END)])
            if d.nested_display
            else toolblocks.reject_display(self.session, call, output, d=d)
        )
        self.tool_event(call, "failed", text)
        return self.tool_message(call, "", text, status="rejected", display=d.display, bound=not recovery_output)

    async def finish(
        self,
        call: ToolCall,
        output: str | ToolOutput,
        *,
        failed: bool = False,
        elapsed: float | None = None,
        store: bool = True,
        turn_diff: TurnDiff | None = None,
        d: ToolDisplay | None = None,
    ) -> str:
        d = d or ToolDisplay()
        tool_class = TOOL_REGISTRY.get(call.name)
        tool_output = ToolOutput.of(output)
        retain = not failed and store and (tool_class is None or tool_class.STORES_RESULT)
        key = ""
        bound = True
        artifact_path = ""
        if tool_output.has_source:
            # Source-bearing output is projected, keyed, and rendered here on the main thread:
            # view ids follow model call order, and the retained plain text is stored under tr.N.
            # Its artifact write is awaited inside `_source_output` before the marker is rendered.
            model_text, key = await self._source_output(call, tool_output, retain=retain)
            bound = False
        else:
            model_text = tool_output.retained_text
            key = self.session.store_tool_result(call.name, call.args, model_text) if retain else ""
            if key and self.context.requires_artifact(model_text, self.output_budget(call)):
                # The bounded marker may name a file, so the write must finish before the marker
                # is rendered; the worker write lands first, and an empty path on failure leaves the
                # marker without a file= attribute rather than naming one still in flight.
                artifact_path = await self.context.materialize_output(key, model_text)
        if not failed and self.session.skills is not None and (discovery := self.session.skills.discovery) is not None:
            for path in call.paths():
                discovery.observe(self.session.resolve_path(path))
        if failed:
            self.session.record_tool_error(key or "-", call.name, call.args, model_text)
        elif key and turn_diff and turn_diff.path and turn_diff.diff:
            self.session.store_turn_diff(key, self.session.state.turn_step, turn_diff.path, turn_diff.diff, round=self.session.state.round_count)
        if not (tool_class is not None and tool_class.SILENT) or failed:
            # The presenter's status word: a refused call never ran, and the builtin rendering says
            # so with the same "user refused" marker finish_display clips into its tag.
            status = "refused" if failed and "user refused" in model_text else "failed" if failed else "ok"
            builtin = toolblocks.finish_display(self.session, call, key, model_text, failed=failed, elapsed=elapsed, d=d)
            self.emit(await self.presented_display(builtin, call, key, model_text, status=status, elapsed=elapsed, d=d))
        if (
            call.name == "Subagent"
            and not failed
            and self.context.bound_output(model_text, path=artifact_path, budget=self.output_budget(call)).rstrip() == model_text.rstrip()
        ):
            # Keep proof of delivery with the matching message, never with rendered text or
            # the Session yet: cancellation can still discard this whole tool batch.
            self._result_receipts[call.id] = result_receipts(model_text)
        body = self.context.bound_output(model_text, path=artifact_path, budget=self.output_budget(call)) if bound else model_text
        phase: ToolPhase = ("refused" if "user refused" in model_text else "failed") if failed else "completed"
        self.tool_event(call, phase, body, elapsed)
        return self.tool_message(call, key, body, status="failed" if failed else "ok", display=d.display, bound=False)

    async def presented_display(
        self,
        builtin: str | LogBlock,
        call: ToolCall,
        key: str,
        output: str,
        *,
        status: str,
        elapsed: float | None,
        d: ToolDisplay,
    ) -> str | LogBlock:
        """The block a settled call prints: ``builtin`` with the tool sites' panels in place.

        Approval displays and pre-execution cards are never presented: a presenter sees a call
        only once it settles, and the citation the host appends stays host-owned. A plain-text
        block (a successful Note prints the note itself) has no rows to replace.
        """
        plugins = self.session.plugins
        if plugins is None or isinstance(builtin, str) or not (plugins.presenters.registered("tool.call") or plugins.presenters.registered("tool.result")):
            return builtin
        from wizolt.sdk import presentation

        arguments = freeze(dict(call.payload) if isinstance(call.payload, dict) else {})
        card = await plugins.presenters.render("tool.call", presentation.ToolCard(call.id, call.name, arguments, status))
        summary = await plugins.presenters.render("tool.result", presentation.ToolSummary(call.id, call.name, arguments, status, output, elapsed, key))
        # An empty panel keeps that site's builtin rows, like an unmatched or failed one.
        card = card if card and card.rows else None
        summary = summary if summary and summary.rows else None
        if card is None and summary is None:
            return builtin
        return toolblocks.presented_display(builtin, card, summary, key=key, status=status, d=d)

    async def _source_output(self, call: ToolCall, tool_output: ToolOutput, *, retain: bool) -> tuple[str, str]:
        """Project source blocks, store the retained plain text, register views, and render.

        Returns (model_text, tr.N key or ""). The note inside a bounded block names the file
        holding the omitted middle, so the model can Read or grep it; without a written file there
        is nothing to name. The artifact write is awaited here, before the marker naming its path
        is rendered.
        """
        projected = tool_output.project(max_tokens=MAX_TOOL_OUTPUT_TOKENS, estimate=self.context.estimated_text_tokens)
        retained = tool_output.retained_text
        key = ""
        if retain:
            key = self.session.store_tool_result(call.name, call.args, retained)
            bounded = [index for index, part in enumerate(projected.parts) if isinstance(part, TextBlock) or (isinstance(part, SourceBlock) and part.bounded)]
            if bounded:
                path = await self.context.materialize_output(key, retained)
                parts = list(projected.parts)
                for index in bounded:
                    part = parts[index]
                    if isinstance(part, (SourceBlock, TextBlock)):
                        parts[index] = replace(part, note_file=path)
                projected = ToolOutput(projected.retained_text, tuple(parts))
        keys = self.session.register_source_drafts(list(projected.drafts))
        return projected.render(keys), key

    def _render_source_output(self, call: ToolCall, recovery: object | None) -> str:
        """Register a ToolError's recovery drafts and render them with their fresh view ids.

        Projected like any other source output: a failure message skips the generic bounding, so
        this is the only thing keeping a recovery view inside the budget. Only the lines that
        survive projection are registered, so a clipped one still cannot authorize what it hid.
        """
        if not isinstance(recovery, ToolOutput) or not recovery.has_source:
            return ""
        projected = recovery.project(max_tokens=MAX_TOOL_OUTPUT_TOKENS, estimate=self.context.estimated_text_tokens)
        keys = self.session.register_source_drafts(list(projected.drafts))
        rendered = projected.render(keys)
        if call.name != "Edit" or not keys:
            return rendered
        sources = ",".join(keys)
        return (
            f'<edit-recovery source="{sources}">Use this fresh editable view to retry Edit directly when its lines= ranges cover every target; '
            "do not Read the same lines again.</edit-recovery>\n" + rendered
        )

    def tool_message(
        self,
        call: ToolCall,
        key: str,
        output: str,
        *,
        status: Literal["ok", "failed", "rejected"] = "ok",
        display: str | None = None,
        bound: bool = True,
        artifact_path: str = "",
    ) -> str:
        head = "tool " + ((key + " ") if key else ("- " if status != "ok" else "")) + (display or tooloutput.short_call(self.session, call))
        rows = [head]
        if status != "ok":
            rows.append(f"status: {status}")
        body = self.context.bound_output(output, path=artifact_path, budget=self.output_budget(call)).rstrip() if bound else output.rstrip()
        rows.extend(["output:", body])
        return "\n".join(rows).strip()

    def output_budget(self, call: ToolCall) -> int | None:
        """Inline tokens for this call's result: Bash below the shared cap follows
        `runtime.bash_output_tokens`; None leaves the shared cap.

        Fixed when the result enters history and never revisited, so no earlier request changes.
        """
        budget = self.session.settings.bash_output_tokens
        return budget if call.name == "Bash" and budget < MAX_TOOL_OUTPUT_TOKENS else None

    async def confirm(
        self, call: ToolCall, tool: Tool, batch_suffix: str = "", planned_edit: EditBatchPlan.PlannedEdit | None = None, *, force_prompt: bool = False
    ) -> tuple[bool, str]:
        permission = await self.tool_hooks(PERMISSION_REQUEST, call)
        if permission.blocked:
            return False, permission.reason
        if permission.permission == "allow" and not force_prompt and not tool.always_confirms():
            return True, ""
        if self.hooks.permission_request is not None:
            remember = not (force_prompt or tool.always_confirms() or permission.failures)
            return await self.await_user(self.hooks.permission_request(call, tool, remember))
        # Decided before the brief is drawn: the brief needs the actions either way -- live in the
        # form, or spelled out in the typed legend when there is no form to show them.
        actions = toolblocks.approval_actions(tool)
        form = actions if self.declare_approval_form(actions) else []
        # Printed once, outside the loop. The `c` and `v` actions come back here to ask again, and
        # a second copy of the brief in the transcript is noise: the first one is still on screen,
        # and what those actions changed (or showed) they report themselves.
        self.emit(
            toolblocks.approval_display(self.session, call, tool, "confirm", batch_suffix=batch_suffix, planned_edit=planned_edit, form=form, actions=actions)
        )
        while True:
            self.declare_approval_form(actions)  # the TUI drops the form when a prompt resolves
            reply = await self.request_input(LogBlock.prefix(2, LogEdge.CONTINUE) + toolblocks.approval_prompt(form))
            if reply is None:
                # The TUI cancelled the prompt (Ctrl-C, Ctrl-D on an empty line, app shutdown).
                # A cancel is a plain refusal: never the default approve, and never a reason —
                # the model would read placeholder text as something the user actually typed.
                return False, ""
            answer = reply.strip()
            lower = answer.lower()
            if lower in {"c", "config"} and (settings := tool.approval_config()) is not None:
                if self.hooks.approval_config is not None:
                    await self.await_user(self.hooks.approval_config(settings))
                else:
                    self.emit("Model configuration requires the interactive CLI; use /agents after creation.")
                continue
            if lower in {"v", "view"} and (view := tool.approval_view()) is not None:
                # Read the view now: Config may have changed the model since the initial brief.
                await self.view_text(view)
                continue  # re-ask; viewing changed nothing, so there is nothing to redraw
            if lower in {"", "y", "yes"}:
                return True, ""
            return False, "" if lower in {"n", "no"} else answer

    async def request_input(self, prompt: str) -> str | None:
        """Await one line of user input for an approval.

        The injected `input_fn` is awaitable under the CLI, which puts the prompt on the runtime
        loop. Other injectors must return immediately or provide an awaitable; blocking readers
        need an adapter owned by their frontend. Background children never inherit stdin."""

        async def read():
            reply = self.input_fn(prompt)
            return await reply if inspect.isawaitable(reply) else reply

        return await self.await_user(read())

    async def await_user(self, reply: Awaitable[_ResultT]) -> _ResultT:
        """One per-agent wait state for approval prompts and question selectors."""
        group = self.session.subagents
        self.session.state.awaiting_input = True
        if group is not None:
            group.changed(group.entry(self.session.uid))
        try:
            return await reply
        finally:
            self.session.state.awaiting_input = False
            if group is not None:
                group.changed(group.entry(self.session.uid))

    def declare_approval_form(self, actions: list[tuple[str, str]]) -> bool:
        """Offer the actions to the TUI as a selectable row; report whether it took them. False
        (headless, piped stdin) sends the brief back to printing the typed legend."""
        return self.hooks.approval_form is not None and self.hooks.approval_form(actions)

    async def view_text(self, view: ApprovalView) -> None:
        """The `v` action of a confirmation prompt: open a read-only viewer with the full,
        untruncated text behind the call. Without an injected viewer (headless, or a runner outside
        CommandLoop) this prints the whole thing; the confirmation prompt re-asks either way."""
        if self.hooks.text_viewer is not None:
            result = self.hooks.text_viewer(view)
            if inspect.isawaitable(result):
                await result
        else:
            self.emit(toolblocks.full_text_block(view))
