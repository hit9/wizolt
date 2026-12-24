"""wizolt engine: the agent turn loop that composes context, model, and tools."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import re
import time
import uuid

from wizolt.agent.context import ContextManager
from wizolt.agent.hooks import UiHooks
from wizolt.agent.prompts import (
    FAILED_TOOL_CALL_RESULT,
    FAILED_TURN_MARKER,
    INTERRUPT_MARKER,
    LIVE_FOLLOWUP_PREFIX,
)
from wizolt.agent.results import RESULT_EVENT, receive_results, settled_result
from wizolt.agent.runner import ToolRunner
from wizolt.agent.vision import VisionObserver
from wizolt.agentsmd import AgentsReferenceError
from wizolt.base import (
    IMAGE_ROUTE_TEXT_ONLY_STATIC,
    IMAGE_ROUTE_UNKNOWN,
    PAUSED_TURN_KEY,
    SEARCH_SOURCES_KEY,
    SESSION_EVENT_KEY,
    ImageRouteNotice,
    Json,
    MalformedToolCallError,
    ModelError,
    ModelRequestRetry,
    Text,
    ToolCall,
    WizoltError,
    oneline,
    run_blocking,
)
from wizolt.image import IMAGE_REFS_KEY, ImageInputs, UserInput
from wizolt.model import ModelClient, PreparedRequest, resilience
from wizolt.session import QueuedInput, Session, SessionSnapshotCodec
from wizolt.session.types import OperationReceipt
from wizolt.shellhooks import SESSION_END, SESSION_START, STOP, STOP_FAILURE, SUBAGENT_START, SUBAGENT_STOP, USER_PROMPT_SUBMIT, HookOutcome, PromptBlocked
from wizolt.skill.listing import SkillListing
from wizolt.tools import (
    Tool,
)

_TEXTUAL_INVOKE_RE = re.compile(
    r"<invoke\s+name\s*=\s*(?P<quote>[\"'])(?P<name>[A-Za-z0-9_.:-]{1,128})(?P=quote)\s*>"
    r"(?:(?!<invoke\b).)*</invoke>\s*\Z",
    re.IGNORECASE | re.DOTALL,
)
_FENCE_RE = re.compile(r" {0,3}(?P<marker>`{3,}|~{3,})(?P<rest>.*)$")
_BLOCKQUOTE_RE = re.compile(r" {0,3}>")
MAX_TEXTUAL_TOOL_CORRECTIONS = 5


class Agent:
    """Run one user turn to a final answer, composing context, model, and tools.

    A turn is a transaction: messages accumulate in a local list, checkpoint into the session's
    active-turn buffer, and reach durable history only on commit, on settle after an interrupt, or
    on an error flush. Nothing else may append to that history mid-turn.

    The loop alternates model requests and tool batches until the model answers without calling a
    tool, `max_steps` runs out, or the user cancels. A turn is one task, so cancelling it reaches
    every layer it is awaiting; the turn settles what it has and re-raises.

    Queued input is claimed per request and acknowledged only once that request succeeds, so a retry
    never swallows a follow-up.
    """

    MAX_STOP_REDIRECTS = 5  # Stop-hook redirects one turn accepts before it ends anyway

    def __init__(self, session: Session, input_fn=input, output_fn=print, final_output_fn=None):
        self.session = session
        self.model = ModelClient(session)
        self.context = ContextManager(session, self.model)
        if session.plugins is not None:
            from wizolt.agent.plugin_services import PluginServices

            session.plugins.read_context = lambda: self.context.breakdown(self.session.system_prompt)
            session.plugins.host_service = PluginServices(session).call
        self.vision_observe = VisionObserver(self.model).observe
        self.tools = ToolRunner(session, self.context, input_fn=input_fn, output_fn=output_fn)
        self.output_fn = output_fn
        # How a turn's final answer is published, when it should look different from interim
        # text (e.g. markdown rendering). None publishes through output_fn like interim text.
        self.final_output_fn = final_output_fn
        # The turn in flight and the loop that owns it, installed at turn entry and cleared
        # together when it ends. cancel() reads them; nothing else does.
        self._active_task: asyncio.Task | None = None
        self._active_loop: asyncio.AbstractEventLoop | None = None
        # Image-bearing semantic messages introduced into the active turn since its last accepted
        # main-model request (opening attachment, claimed queued attachment, ViewImage
        # observation). Cleared when a request is accepted; used to decide 400 eligibility and to
        # observe exactly the current occurrences, never older accepted history.
        self._current_image_messages: list[Json] = []
        # The presentation seam: this agent's own reports, plus the model's, the context's and the
        # tools'. One instance, shared by use_hooks below, so the CLI wires it once and every layer
        # reads the same object (see wizolt.agent.hooks). A field left None keeps that layer's headless
        # default.
        self.use_hooks(UiHooks())
        # Sources the provider's own search reported during the last turn, in the order they appeared.
        # The UI renders them under the answer; the turn's stored messages are left untouched.
        self.turn_sources: list[Json] = []
        self.step_limit_reached = False
        # How many times Stop hooks sent the model back this turn (see stop_redirected).
        self._stop_redirects = 0
        self._session_started = False
        self._session_ended = False
        self._session_hook_context: tuple[str, ...] = ()

        if session.subagents is None:
            from wizolt.agent.subagents import Subagents

            session.subagents = Subagents(self)

    @property
    def turn_active(self) -> bool:
        """True through the active turn's final snapshot and cleanup."""
        return self._active_task is not None

    def use_hooks(self, hooks: UiHooks) -> None:
        """Install the presentation seam on this agent and every layer it owns.

        The one place the sharing is spelled out: assigning `agent.hooks` alone would leave the
        model, context, and tools reporting into the previous object, which is exactly the bug a
        child frontend rebind would hit.
        """
        self.hooks = hooks
        self.model.hooks = hooks
        self.context.hooks = hooks
        self.tools.hooks = hooks

    def cancel(self) -> None:
        """Request cancellation of the turn in flight. Safe from a TUI callback on any thread.

        A request, not an act: the turn is one task, and cancelling it is what reaches the model
        request and the tool batch -- each layer then performs and awaits its
        own cleanup. Nothing here calls a stop method on ModelClient or ToolRunner from the calling
        thread, and nothing calls Task.cancel() from a foreign one; the cancellation is scheduled on
        the loop that owns the task.

        The task and its loop are installed at turn entry and cleared together when it ends, so a
        request that arrives after the turn finished is ignored and can never reach the next one.
        Child engines are independent: stopping this agent does not implicitly stop its children.
        Group shutdown explicitly stops and joins every child before closing shared services."""

        task, loop = self._active_task, self._active_loop
        if task is None or loop is None or task.done():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            task.cancel()
            return
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(task.cancel)

    @staticmethod
    def raise_if_cancelled() -> None:
        """Turn a cancellation already requested on this turn into one, at a batch boundary."""
        current = asyncio.current_task()
        if current is not None and current.cancelling():
            raise asyncio.CancelledError

    async def run(self, user_input: str | UserInput) -> str:
        if self._active_task is not None:
            raise WizoltError("This agent already has a turn in progress; enqueue additional input instead")
        # Ownership before external activity: an embedded caller that never went through the CLI
        # acquires here, so no model request, tool, or snapshot write can run unowned.
        self.session.ensure_ownership()
        self.session._active_runs += 1
        self._active_task = asyncio.current_task()
        self._active_loop = asyncio.get_running_loop()
        self.step_limit_reached = False
        self.session.state.last_turn_status = "running"
        self.session.state.last_turn_error = ""
        self.session.state.turn_elapsed = 0.0
        self.session.state.turn_started_at = time.monotonic()
        answer = ""
        try:
            if self.session.subagents is not None:
                self.session.subagents.changed(self.session.subagents.entry(self.session.uid))
            await self.start_session()
            if self.session.plugins is not None:
                await self.session.plugins.start_turn()
            if self.session.memory:
                self.session.memory.idle(active=True)
            answer = await self._run_turn(user_input)
            self.session.state.last_turn_status = "completed"
            return answer
        except asyncio.CancelledError:
            self.session.state.last_turn_status = "interrupted"
            raise
        except ModelError as error:
            self.session.state.last_turn_status = "failed"
            self.session.state.last_turn_error = str(error)
            await self.fire_hooks(STOP_FAILURE, {"error": "unknown", "error_details": str(error), "last_assistant_message": str(error)})
            raise
        except Exception as error:
            self.session.state.last_turn_status = "failed"
            self.session.state.last_turn_error = str(error)
            raise
        finally:
            if self.session.memory:
                self.session.memory.idle()
            self.session.state.turn_elapsed = self.session.state.elapsed
            self.session.state.turn_started_at = 0.0
            group = self.session.subagents
            child = group is not None and group.root is not self
            if child:
                self.session.state.turn_result = settled_result(self.session, answer)
            try:
                await self.session.save_snapshot()
                if child and group is not None:
                    group.entry(self.session.uid).result = self.session.state.turn_result
            finally:
                try:
                    # Completion observers still belong to this turn. Keep its guard and
                    # cancellation target until they finish; another turn must not overlap them.
                    if self.session.plugins is not None:
                        await self.session.plugins.finish_turn()
                finally:
                    self.session._active_runs -= 1
                    # Cleared together: a late cancel() cannot reach another turn.
                    self._active_task = None
                    self._active_loop = None

    async def start_session(self) -> None:
        """Run startup hooks once, retaining their context until an input is admitted.

        The frontend calls this even for an idle session; run() covers direct embeddings. Hook
        context enters the next turn's tail, never the stable system prefix or replay transcript.
        """
        if self._session_started and not self._session_ended:
            return
        self.session.ensure_ownership()
        self._session_ended = False
        self._session_started = True
        if self.session.memory:
            self.session.memory.start()
        if self.session.plugins is not None:
            await self.session.plugins.load()
            await self.session.plugins.emit("session.started", reason="resume" if self.session.resumed else "startup")
        start = await self.fire_hooks(SESSION_START, {"source": "resume" if self.session.resumed else "startup", "model": self.session.config.provider.model})
        self._session_hook_context = start.context

    async def end_session(self, reason: str = "other") -> None:
        """Notify once while output and session resources are still available."""
        if not self._session_started or self._session_ended:
            return
        self._session_ended = True
        if self.session.memory:
            await self.session.memory.close()
        try:
            await self.fire_hooks(SESSION_END, {"reason": reason})
        finally:
            if self.session.plugins is not None:
                await self.session.plugins.emit("session.finished", reason=reason)

    async def _run_turn(self, user_input: str | UserInput) -> str:
        # Embedding and headless callers hand Agent a draft that may carry recognized-but-unstored
        # images; the TUI already admitted its own submissions, so this is an idempotent re-check.
        # Stored before the opening message exists, so a checkpoint can never capture a reference
        # to an asset the write did not finish.
        origin = user_input.origin if isinstance(user_input, UserInput) else "user" if self.session.listed else "child"
        if isinstance(user_input, UserInput) and user_input.images:
            user_input = await self.session.images.admit(user_input)
        self.turn_sources = []
        tool_batches = 0
        self._stop_redirects = 0
        malformed_tool_names: list[str] = []
        self._current_image_messages = []
        user_message = self._initial_user_message(user_input)
        # The interceptor and hooks see the model's own projection: pastes open into their full
        # text, so a rewritten prompt keeps the body instead of the folded chip a rewrite would
        # otherwise freeze into history. Queued follow-ups already pass this same text.
        user_text = str(user_message.get("content") or "")
        # Before anything is committed: a prompt a plugin or UserPromptSubmit hook refuses never
        # becomes a turn. The model gets the effective input; user history keeps the original.
        model_message, admitted_text = await self.intercept_prompt(user_message, user_text, origin)
        if ImageInputs.input_refs(model_message):
            # The opening attachment is a current image occurrence for the first request of the turn.
            self._current_image_messages.append(model_message)
        expansions = await self.admit_input(admitted_text)
        memory = self.session.memory
        recalled = await memory.recall(admitted_text, []) if memory and origin == "user" else []
        turn_messages = [*recalled, model_message, *expansions, *await self.skill_announcement()]
        transcript_start = len(self.session.transcript_messages)

        def learn(request: PreparedRequest) -> None:
            if memory and origin == "user" and (route := getattr(self.model, "sent_provider", None)):
                # The last assistant message is output, so append it to the
                # request that produced it. A terminal tools batch has no such tail.
                final = self.session.messages[-1]
                # A provider could execute a native call before we can reject it.
                can_fork = final.get("role") == "assistant" and not final.get("tool_calls") and not self.model.has_provider_tools(route)
                prefix = [*request.messages, final] if can_fork else []
                # Resume history includes refused follow-ups and original (pre-rewrite) text.
                # Only a user message that also reached the model can go to another provider.
                admitted = {ImageInputs.label_text(m) for m in turn_messages if m.get("role") == "user" and not m.get(SESSION_EVENT_KEY)}
                transcript = self.session.transcript_messages
                positions = [
                    i for i in range(transcript_start, len(transcript)) if transcript[i].get("role") != "user" or transcript[i].get("content") in admitted
                ]
                memory.completed(positions, prefix, request.tools, route)

        self.session.clear_quick_hints()  # an admitted turn invalidates the previous turn's offers
        self.session.state.round_count += 1
        self.session.state.turn_step = 0
        start = await self.fire_hooks(SUBAGENT_START, {}) if not self.session.listed else HookOutcome()
        for event, context in ((SESSION_START, self._session_hook_context), (SUBAGENT_START, start.context)):
            if context:
                message = {"role": "user", "content": f"{event} hook context:\n" + "\n".join(context), SESSION_EVENT_KEY: "hook_context"}
                if event != SUBAGENT_START or message not in self.session.messages:
                    turn_messages.append(message)
        transcript_messages: list[Json] = [self.transcript_message(user_message)]
        await self.checkpoint_turn(turn_messages, transcript_messages)
        self._session_hook_context = ()
        try:
            # Inside the turn's settlement: the opening message is already checkpointed, so a
            # failing or interrupted offer chain must end the turn like any other failure.
            await self.offer_tools()
            for step in range(self.session.settings.max_steps):
                self.session.state.turn_step = step + 1
                self.session.clear_quick_hints()  # a later step supersedes hints from a non-terminal batch; only the terminal batch keeps its hints
                accepted, assistant, tool_calls, content = await self.request_step(turn_messages, transcript_messages)
                assistant, tool_calls, content = await self.correct_textual_tool_calls(
                    assistant,
                    tool_calls,
                    content,
                    base_messages=accepted.messages,
                    tools=accepted.tools,
                    names=malformed_tool_names,
                    turn_messages=turn_messages,
                    transcript_messages=transcript_messages,
                )
                if assistant.get(PAUSED_TURN_KEY) and not tool_calls:
                    # The provider paused a long server-side tool run rather than ending the turn.
                    # Resuming means sending this message back unchanged and asking again, so it
                    # joins the turn like any other step: bounded by max_steps, checkpointed, and
                    # never mistaken for the answer even though it carries no tool call of ours.
                    assistant_message = self.assistant_turn_message(assistant, [], content)
                    turn_messages.append(assistant_message)
                    transcript_messages.append(self.transcript_message(assistant_message))
                    if content.strip():
                        self.output_fn(content.strip())
                    await self.checkpoint_turn(turn_messages, transcript_messages)
                    continue
                if not tool_calls:
                    if not content.strip():
                        raise ModelError("empty final response")
                    answer = content.strip()
                    if await self.stop_redirected(turn_messages, transcript_messages, self.assistant_turn_message(assistant, [], answer)):
                        continue
                    # Publish the final answer through the same output channel as interim text, so
                    # every agent (the parent's and a worker's) reports its final answer the same
                    # way; callers that used to print the return value themselves no longer do.
                    (self.final_output_fn or self.output_fn)(answer)
                    self.finish_turn(turn_messages, transcript_messages, self.assistant_turn_message(assistant, [], answer))
                    learn(accepted)
                    return answer
                if self.terminal_next_hints(tool_calls):
                    answer = await self.finish_with_next_hints(
                        turn_messages,
                        assistant,
                        tool_calls,
                        content,
                        tool_batches,
                        transcript_messages=transcript_messages,
                    )
                    if answer is not None:
                        learn(accepted)
                        return answer
                    # The batch produced neither text nor hints (every call failed). Its error
                    # results are already in the turn history; continue so the model reads them
                    # and corrects, instead of ending on a blank turn. The failed batch still
                    # counts as a tool batch, so the next ordinary batch is numbered ·2 instead
                    # of presenting as the first.
                    tool_batches += 1
                    await self.checkpoint_turn(turn_messages, transcript_messages)
                    continue
                assistant = self.assistant_turn_message(assistant, tool_calls, content)
                turn_messages.append(assistant)
                transcript_messages.append(self.transcript_message(assistant))
                if content.strip():
                    self.output_fn(content.strip())
                tool_batches += 1
                await self.await_output_barrier()
                tool_messages = await self.tools.run(tool_calls, batch_suffix=f"·{tool_batches}" if tool_batches > 1 else "")
                if self.hooks.on_tool_batch is not None:
                    self.hooks.on_tool_batch(not content.strip())
                turn_messages.extend(tool_messages)
                # ViewImage observations produced by this batch are current image occurrences for
                # the next main-model request; their refs feed the 400-eligibility check and the
                # fallback observation, never older accepted history.
                self._current_image_messages.extend(message for message in tool_messages if ImageInputs.input_refs(message))
                transcript_messages.extend(SessionSnapshotCodec.transcript_messages(tool_messages))
                self.raise_if_cancelled()
                await self.checkpoint_turn(turn_messages, transcript_messages)
            self.step_limit_reached = True
            stopped = f"Stopped after max_agent_steps={self.session.settings.max_steps}"
            (self.final_output_fn or self.output_fn)(stopped)
            self.finish_turn(turn_messages, transcript_messages, {"role": "assistant", "content": stopped})
            return stopped
        except (asyncio.CancelledError, KeyboardInterrupt):
            # Everything awaited above has already performed its own cleanup and quiesced by the
            # time this runs, so the turn is the only thing left to settle: release the claim, write
            # one settled or retracted turn, save it, and let the cancellation reach the runtime.
            self.session.release_user_inputs()
            self.settle_interrupted_turn(turn_messages, transcript_messages)
            await self.session.save_snapshot()
            raise
        except Exception as error:
            if isinstance(error, ModelError):
                self.session.images.settle_failed_messages(turn_messages)
            self.session.release_user_inputs()
            # A turn that died from an error still has to leave a legal, marked history: tool
            # calls that never got results are settled so the next request is not rejected for a
            # dangling call, and a marker records where the turn ended. Settling only keeps the
            # history valid; the failure still propagates unchanged.
            self.settle_unanswered_tool_calls(turn_messages, transcript_messages, FAILED_TOOL_CALL_RESULT)
            # The error is bounded before it is written down. Unlike INTERRUPT_MARKER this marker
            # interpolates a value nobody controls -- a provider can answer with a whole HTTP body --
            # and it lands in permanent history, so it would ride every later request and the
            # compaction payload with it. What the marker is for is where the turn stopped, and a
            # line of that fits.
            turn_messages.append({"role": "user", "content": FAILED_TURN_MARKER.format(error=oneline(str(error), 300))})
            # The turn is settled as far as it got; a reset it asked for still takes effect, so the
            # snapshot written below is the post-reset state and a resume cannot restore the
            # conversation the model already decided to drop.
            self.finish_turn(turn_messages, transcript_messages)
            await self.session.save_snapshot()
            raise

    def _initial_user_message(self, user_input: str | UserInput) -> Json:
        """Build the turn's opening user message, preserving image refs for direct projection."""

        return self.session.images.message(user_input)

    async def request_step(self, turn_messages: list[Json], transcript_messages: list[Json]) -> tuple[PreparedRequest, Json, list[ToolCall], str]:
        """Send one step's request, recovering an image rejection, and return the accepted request
        with its response.

        Acceptance commits the request's queued follow-ups to the turn. A ModelError that escapes
        commits them too, since they were part of the rejected request."""
        failed: PreparedRequest | None = None
        try:
            while True:
                try:
                    self.raise_if_cancelled()
                    request = await self.prepare_request(turn_messages)
                    failed = request
                    try:
                        assistant, tool_calls, content = await self.model.request(request.messages, request.tools)
                        accepted = request
                    except ModelError as error:
                        fallback = await self._image_fallback_request(error, request)
                        if fallback is None:
                            raise
                        accepted, replacements = fallback
                        failed = accepted
                        assistant, tool_calls, content = await self._send_image_fallback(accepted, replacements, turn_messages)
                    self.record_sources(assistant)
                    self.raise_if_cancelled()
                    # A recovered 400 adopted a converted (text-only) turn: sync the live turn
                    # now that the request is accepted, so the paid observation is what gets
                    # committed. The fallback itself never mutates the caller's turn.
                    if accepted.turn_messages is not request.turn_messages:
                        turn_messages[:] = accepted.turn_messages
                    # The request reached the provider, so its follow-ups belong to history from
                    # here on, and any correction sent next lands after them — history keeps the
                    # order the provider saw, because a sent message can never be taken back.
                    self.accept_pending_inputs(turn_messages, transcript_messages, accepted.pending, accepted.turn_messages)
                    return accepted, assistant, tool_calls, content
                except ModelRequestRetry:
                    continue
        except ModelError:
            # A queued follow-up was part of the rejected request too. Commit the exact sent turn
            # before the error path settles its images, rather than releasing it to repeat the
            # same rejected image on every later request.
            if failed is not None and failed.pending:
                self.accept_pending_inputs(turn_messages, transcript_messages, failed.pending, failed.turn_messages)
            raise

    async def _send_image_fallback(
        self, accepted: PreparedRequest, replacements: list[tuple[Json, Json]], turn_messages: list[Json]
    ) -> tuple[Json, list[ToolCall], str]:
        """Send the converted request a recovered image rejection built, retrying it unchanged."""
        while True:
            try:
                self.raise_if_cancelled()
                return await self.model.request(accepted.messages, accepted.tools, reason="image_fallback")
            except ModelRequestRetry:
                # The paid observation is already in `accepted`; resend that
                # exact request instead of rebuilding it and observing again.
                continue
            except (asyncio.CancelledError, KeyboardInterrupt):
                # Preserve successful observations that replace messages already
                # in the live turn (notably ViewImage), while staged queued input
                # remains outside it and is released by the normal interrupt path.
                for before, after in replacements:
                    for index, message in enumerate(turn_messages):
                        if message is before:
                            turn_messages[index] = after
                            break
                raise
            except ModelError:
                # A final failure commits the exact converted request; the error
                # path acknowledges any staged input and keeps paid text.
                turn_messages[:] = accepted.turn_messages
                raise

    async def correct_textual_tool_calls(
        self,
        assistant: Json,
        tool_calls: list[ToolCall],
        content: str,
        *,
        base_messages: list[Json],
        tools: list[Json],
        names: list[str],
        turn_messages: list[Json],
        transcript_messages: list[Json],
    ) -> tuple[Json, list[ToolCall], str]:
        """Retry terminal textual tool markup with a protocol correction sent as a real message.

        Each correction joins the turn before it is sent and the retry keeps the same tool list:
        what reached the provider must reach history, and the tool block is part of the cached
        prefix, so neither may be reshaped for a single request."""
        corrections: list[Json] = []
        while not tool_calls and (textual_tool := self.textual_tool_call(content, tools)):
            self.start_textual_tool_correction(names, textual_tool)
            correction: Json = {"role": "user", "content": self.tool_call_correction(textual_tool), SESSION_EVENT_KEY: "tool_call_correction"}
            corrections.append(correction)
            turn_messages.append(correction)
            await self.checkpoint_turn(turn_messages, transcript_messages)
            correction_messages = [*base_messages, *corrections]
            # The corrections joined the payload after request_step measured the base, so refresh
            # the raw anchor to what is actually sent; otherwise the report pairs against a stale
            # estimate and teaches the calibration factor a biased ratio.
            self.context.update_percent(correction_messages, tools)
            while True:
                try:
                    assistant, tool_calls, content = await self.model.request(correction_messages, tools, reason="tool_correction")
                    self.record_sources(assistant)
                    break
                except ModelRequestRetry:
                    continue
            self.raise_if_cancelled()
        return assistant, tool_calls, content

    async def await_output_barrier(self) -> None:
        """Wait for everything published so far to reach the terminal, before this batch writes.

        A promoted response and the output of the batch that follows it are two producers of the
        same scrollback; without this the batch's first line can land above the answer it follows."""

        if self.hooks.output_barrier is not None:
            await self.hooks.output_barrier()

    def record_sources(self, assistant: Json) -> None:
        """Accumulate provider-side search sources across every request the turn makes.

        A search can happen in any step, not only the one that answers, so collecting per request
        is what lets the footer describe the whole turn. Duplicates are resolved by URL at render
        time, which also covers a request that was retried or corrected."""
        for source in assistant.get(SEARCH_SOURCES_KEY) or []:
            if isinstance(source, dict):
                self.turn_sources.append(source)

    async def checkpoint_turn(self, turn_messages: list[Json], transcript_messages: list[Json]) -> None:
        self.session.stage_active_turn(turn_messages, transcript_messages)
        await self.session.save_snapshot()

    def finish_turn(self, turn_messages: list[Json], transcript_messages: list[Json], assistant: Json | None = None) -> None:
        """Commit the turn to durable history: the one commit an answer, an interrupt and an error share."""
        if assistant is not None:
            self.session.messages.extend([*turn_messages, assistant])
            self.session.transcript_messages.extend([*transcript_messages, self.transcript_message(assistant)])
        else:
            self.session.messages.extend(turn_messages)
            self.session.transcript_messages.extend(transcript_messages)
        self.session.clear_active_turn()
        self.session.state.turn_messages = 0

    def terminal_next_hints(self, tool_calls: list[ToolCall]) -> bool:
        """True when a batch is nothing but NextHints calls — a terminal batch that ends the turn."""
        return bool(tool_calls) and all(call.name == "NextHints" for call in tool_calls)

    async def finish_with_next_hints(
        self,
        turn_messages: list[Json],
        assistant: Json,
        tool_calls: list[ToolCall],
        content: str,
        tool_batches: int,
        *,
        transcript_messages: list[Json] | None = None,
    ) -> str | None:
        """Run an all-NextHints batch, finishing the turn when it actually produced output.

        Returns the turn's answer (possibly "") when the turn ends: the answer text, or — with
        no text — the NextHints tool result that stored suggestions. Returns None when neither
        happened, i.e. every call failed: the error results stay in the turn history and the
        caller must continue to the next step so the model can correct instead of ending on a
        blank turn.

        The tool-bearing assistant message keeps only the calls; with answer text, the answer
        becomes its own final message so it appears exactly once in history. Without answer
        text the tool result ends the history and the turn returns an empty string."""
        answer = content.strip()
        transcript_messages = transcript_messages if transcript_messages is not None else SessionSnapshotCodec.transcript_messages(turn_messages)
        tool_message = dict(assistant or {})
        tool_message["content"] = None
        tool_message.pop("tool_calls", None)
        assistant_message = self.assistant_turn_message(tool_message, tool_calls, "")
        turn_messages.append(assistant_message)
        transcript_messages.append(self.transcript_message(assistant_message))
        batches = tool_batches + 1
        await self.await_output_barrier()
        result_messages = await self.tools.run(tool_calls, batch_suffix=f"\u00b7{batches}" if batches > 1 else "")
        if self.hooks.on_tool_batch is not None:
            self.hooks.on_tool_batch(not answer)
        turn_messages.extend(result_messages)
        transcript_messages.extend(SessionSnapshotCodec.transcript_messages(result_messages))
        self.raise_if_cancelled()
        if not answer and not self.session.quick_hints:
            # The batch produced neither text nor suggestions (every call failed). Ending here
            # would be a blank turn the user sees as nothing happening; keep the error results
            # in history and let the next step read them and correct.
            return None
        if await self.stop_redirected(turn_messages, transcript_messages, {"role": "assistant", "content": answer} if answer else None):
            return None  # a Stop hook sent the model back: the turn goes on
        if answer:
            # Text exists: the answer becomes its own final message and is published exactly
            # once, unchanged from the plain final-answer path.
            (self.final_output_fn or self.output_fn)(answer)
            self.finish_turn(turn_messages, transcript_messages, {"role": "assistant", "content": answer})
        else:
            # Tool-only terminal batch: the NextHints tool result ends the history. All three
            # adapters replay a turn whose last message is that tool result once the next
            # user message is appended, so no empty closing assistant message is stored, and
            # nothing is published (an empty answer must not reach the visible output).
            self.finish_turn(turn_messages, transcript_messages)
        return answer

    def settle_interrupted_turn(self, turn_messages: list[Json], transcript_messages: list[Json]) -> None:
        """Settle a turn the user interrupted with Ctrl-C.

        Two cases, mirroring what the CLI shows. *Retract*: the agent had not said or done
        anything yet, so the turn is discarded and it is as if the message was never sent —
        nothing reaches the model context or the persisted session, though the input history
        still recalls it for Ctrl-P. *Interrupt*: the agent already spoke or called a tool, so
        the partial turn stands (what the CLI showed happened) and an interrupt marker is
        appended, keeping the context valid and telling the model the turn ended early."""
        if not any(message.get("role") != "user" for message in transcript_messages):
            # Retracting typed input must not retract independently delivered child results.
            self.session.messages.extend(message for message in turn_messages if message.get(SESSION_EVENT_KEY) == RESULT_EVENT)
            self.session.clear_active_turn()
            self.session.state.turn_messages = 0
            return

        self.settle_unanswered_tool_calls(turn_messages, transcript_messages, "Cancelled: the user interrupted before this tool call finished.")
        turn_messages.append({"role": "user", "content": INTERRUPT_MARKER})
        self.finish_turn(turn_messages, transcript_messages)

    def settle_unanswered_tool_calls(
        self,
        turn_messages: list[Json],
        transcript_messages: list[Json],
        text: str,
    ) -> None:
        """Give every tool call of the turn that never got a result a synthetic failed one.

        A turn that ends early — interrupted or dead from an error — may leave an assistant
        message whose tool_calls have no matching tool results, and providers reject a messages
        list with dangling calls: one such turn would fail every later request on this session.
        `text` is the result content for each unanswered call."""
        answered = {message.get("tool_call_id") for message in turn_messages if message.get("role") == "tool"}
        for message in turn_messages:
            if message.get("role") != "assistant":
                continue
            for call in message.get("tool_calls") or []:
                call_id = call.get("id")
                if call_id and call_id not in answered:
                    turn_messages.append({"role": "tool", "tool_call_id": call_id, "content": text})
                    transcript_messages.append({"role": "tool", "tool_call_id": call_id, "result_key": "", "status": "failed"})
                    answered.add(call_id)

    @staticmethod
    def transcript_message(message: Json) -> Json:
        projected = SessionSnapshotCodec.transcript_message(message)
        if projected is None:
            raise ValueError("internal messages cannot be added to the visible transcript")
        return projected

    async def offer_tools(self) -> None:
        """``tools.offer``, once per turn: the set every request of this turn offers.

        Held in ``session.offered_tools`` for the turn, so the steps, a fallback or correction
        resend and an inline compaction request all send the same tools and keep the provider
        cache. Without a matching registration nothing is copied and every tool is offered."""
        plugins = self.session.plugins
        previous, self.session.offered_tools = self.session.offered_tools, None
        if plugins is None or not plugins.interception.would_match("tools.offer"):
            return
        from wizolt.plugins.rules import adapter_rules
        from wizolt.sdk.operations import ToolOffer, Value
        from wizolt.tools.plugin import PluginTool

        builtin = tuple(schema["function"]["name"] for schema in Tool.builtin_schemas(self.session))
        value = ToolOffer(builtin, PluginTool.offerable(plugins))

        async def accept(offer: Value) -> Value:
            return offer

        transition, result_check = adapter_rules(value, plugins.interception_order.ordered)
        trace: dict = {}
        result = await plugins.interception.run("tools.offer", value, accept, transition=transition, result_check=result_check, trace=trace)
        assert isinstance(result, ToolOffer)
        self.session.offered_tools = result.tools
        if result.tools == previous:
            return  # The same set as the last turn: nothing to report, and receipts are capped.
        changes = {"removed": [name for name in builtin if name not in result.tools], "added": [name for name in result.tools if name not in builtin]}
        self.session.record_operation(
            OperationReceipt(
                uuid.uuid4().hex,
                "tools.offer",
                "turn",
                OperationReceipt.clip(list(builtin)),
                OperationReceipt.clip(changes),
                origin=trace.get("origin", "core"),
                core="completed",
                shaped=tuple(trace.get("shaped", ())),
                delivered=True,
            )
        )

    async def prepare_request(self, turn_messages: list[Json]) -> PreparedRequest:
        if self.session.subagents is not None:
            receive_results(self.session, turn_messages, self.session.subagents.results_for(self.session.uid))
        pending = self.session.claim_user_inputs()
        # Without a queued follow-up this must be the real active-turn list: current-turn compaction
        # rewrites it in place, and a throwaway copy would make the next step compact the same prefix
        # again. Pending input stays transactional in a copy until the provider accepts it.
        request_turn = turn_messages
        current: list[Json] = list(self._current_image_messages)
        if pending:
            request_turn = [*turn_messages]
            for item in pending:
                admission = item.admission if item.admission is not None else await self.admit_followup(item)
                if "refused" in admission:
                    # Withheld from the model, not from the turn: the request still goes out, and
                    # the input is acknowledged with the rest so it is never retried.
                    if not admission.get("reported"):
                        self.output_fn(f"Follow-up withheld{admission['refused']}")
                        admission["reported"] = True
                    continue
                pending_message = admission["message"]
                if self.session.memory and item.origin != "child":
                    if "recall" not in admission:
                        admission["recall"] = await self.session.memory.recall(str(pending_message["content"]).removeprefix(LIVE_FOLLOWUP_PREFIX), request_turn)
                    request_turn.extend(admission["recall"])
                request_turn.append(pending_message)
                request_turn.extend(admission["mentions"])
                if ImageInputs.input_refs(pending_message):
                    # A claimed queued attachment is a current image occurrence.
                    current.append(pending_message)
        # On a text-only route with [vision], observe the current image occurrences before the
        # main request: no doomed raw image is ever sent, and the observation is durable text.
        # Older accepted image history is never redescribed.
        current_raw = [message for message in current if ImageInputs.input_refs(message)]
        if self.session.image_route.delivery() == "vision" and current_raw:
            # Observe first (the observation is paid), and only then emit the one gray routing
            # notice, so a failed vision call never shows a fake described-by success. The reason
            # names the route truthfully: static catalog evidence says text-only; a learned route
            # only ever rejected an image-carrying request with an eligible 400.
            request_turn = await self.session.images.observe_current(request_turn, current, self.vision_observe)
            reason = "main model is text-only" if self.session.image_route.state() == IMAGE_ROUTE_TEXT_ONLY_STATIC else "main model rejected image input (400)"
            names = tuple(image.name for message in current_raw for image in ImageInputs.input_refs(message))
            self._emit_image_route_notice(ImageRouteNotice(reason, described_by=self._vision_entry_label(), images=names))
            if not pending:
                # No accept_pending_inputs will commit the copy later, so keep the live list in
                # sync: a failure after the paid observation must settle the converted message,
                # not the raw one whose observation text would be lost.
                turn_messages[:] = request_turn
        self.session.state.turn_messages = len(request_turn)
        tools = Tool.resolved_schemas(self.session)
        messages = await self.context.prepare_messages(self.model, self.session.system_prompt, request_turn, tools)
        # After compaction, so a recomposed projection passes the same budget check.
        messages = await self.context.compose(self.session.plugins, self.session.system_prompt, messages, tools)
        if self.session.plugins is not None and self.session.plugins.entries:
            # Token estimation belongs at request boundaries, never in the 5 Hz UI sampler.
            self.session.plugins.context_parts = tuple(self.context.breakdown(self.session.system_prompt))
        return PreparedRequest(messages, tools, pending, request_turn, tuple(current_raw))

    async def _image_fallback_request(
        self,
        error: ModelError,
        request: PreparedRequest,
    ) -> tuple[PreparedRequest, list[tuple[Json, Json]]] | None:
        """Prepare one text-only retry for an eligible image 400; otherwise return ``None``.

        The returned replacement pairs identify only semantic image messages converted by the
        paid vision observation. The turn owner uses them to preserve already-live observations
        on cancellation without adopting staged queued input.
        """

        if not self._eligible_image_fallback(error, request):
            return None
        self.session.image_route.learn_text_only()
        current = list(request.current_image_messages)
        names = tuple(image.name for message in current for image in ImageInputs.input_refs(message))
        if not self.session.config.vision_provider:
            self._emit_image_route_notice(ImageRouteNotice("main model rejected image input (400); no vision provider configured", images=names))
            return None
        converted = await self.session.images.observe_current(request.turn_messages, current, self.vision_observe)
        replacements = [(before, after) for before, after in zip(request.turn_messages, converted, strict=True) if before is not after]
        self._emit_image_route_notice(ImageRouteNotice("main model rejected image input (400)", described_by=self._vision_entry_label(), images=names))
        tools = Tool.resolved_schemas(self.session)
        messages = await self.context.prepare_messages(self.model, self.session.system_prompt, converted, tools)
        messages = await self.context.compose(self.session.plugins, self.session.system_prompt, messages, tools)
        retry = PreparedRequest(messages, tools, request.pending, converted)
        self.session.state.turn_messages = len(converted)
        return retry, replacements

    def _eligible_image_fallback(self, error: ModelError, request: PreparedRequest) -> bool:
        """Whether a failed main request may learn text-only and fall back through [vision].

        All conditions must hold: the exhausted request failed with HTTP status exactly 400; it
        projected at least one current image occurrence as a raw image block; the active route
        was unknown when it was sent; and the request has not already consumed its one vision
        fallback (the retry fails the first two gates, so no explicit budget flag is needed).
        """

        if resilience.error_status(error) != 400:
            return False
        if not request.current_image_messages:
            return False
        return self.session.image_route.state() == IMAGE_ROUTE_UNKNOWN

    def _emit_image_route_notice(self, notice: ImageRouteNotice) -> None:
        """Publish one gray, non-model routing notice; never enters model context."""

        if self.hooks.on_image_route_notice is not None:
            self.hooks.on_image_route_notice(notice)

    def _vision_entry_label(self) -> str:
        """The `[vision]` entry label shown in routing notices, matching ViewImage's rendering."""

        entry = self.session.config.vision_provider
        provider = self.session.config.providers[entry]
        return f"{entry}/{provider.model or '(empty)'}"

    async def mention_messages(self, text: str) -> list[Json]:
        """Session-event context blocks attached after one user message, initial or queued.

        Awaited for MCP alone: a mentioned server that is not connected yet is discovered here, and
        that discovery now runs on the runtime loop like every other MCP operation. The skill and
        file resolvers are local lookups and stay synchronous."""
        from wizolt.plugins.mentions import resolve_mentions as plugin_mentions

        blocks: list[Json] = []
        for event, resolver in (
            ("mcp_mentions", self.session.mcp.resolve_mentions if self.session.mcp is not None else None),
            ("skill_mentions", self.skill_mentions if self.session.skills is not None else None),
            ("agents_mentions", self.session.agents.resolve_mentions if self.session.agents is not None else None),
            ("file_mentions", self.session.mentions.resolve_mentions if self.session.mentions is not None else None),
            ("plugin_mentions", plugin_mentions if self.session.plugins is not None else None),
        ):
            if resolver is None:
                continue
            try:
                content = resolver(text)
                if inspect.isawaitable(content):
                    content = await content
            except AgentsReferenceError as error:
                # A file edited between admission and here can invalidate a reference. The error
                # is explicit rather than silent; the TUI normally refuses it before sending.
                content = f"--- AGENTS.MD REFERENCES ---\n{error}"
            if content:
                # Expansions are not new requests. Marking them keeps compaction's latest-user
                # boundary on the raw message that caused them, including queued follow-ups.
                blocks.append({"role": "user", "content": content, SESSION_EVENT_KEY: event})
        return blocks

    async def admit_followup(self, item: QueuedInput) -> Json:
        """Admit a claimed follow-up once and record its receipt on the queue entry.

        A user's follow-up is origin ``followup``; a parent model's message to this subagent keeps
        origin ``child`` and never becomes a command. Plugins see the text without the host's
        follow-up prefix.
        """
        origin = "child" if item.origin == "child" else "followup"
        try:
            message, text = await self.intercept_prompt(item.message(), item.text, origin)
        except PromptBlocked as blocked:
            item.admission = {"refused": f": {blocked}"}
            return item.admission
        try:
            mentions = await self.admit_input(text)
        except PromptBlocked as blocked:
            item.admission = {"refused": f" by a UserPromptSubmit hook: {blocked}"}
            return item.admission
        item.admission = {"message": {**message, "content": LIVE_FOLLOWUP_PREFIX + str(message.get("content") or "")}, "mentions": mentions}
        return item.admission

    async def intercept_prompt(self, message: Json, text: str, origin: str) -> tuple[Json, str]:
        """``prompt.submit``: the effective model message and the text admission continues with.

        Runs once per submitted item, before the UserPromptSubmit hook and expansion. A plugin
        may rewrite text and omit attachments, never add them; a refusal raises PromptBlocked.
        No matching registration means the message passes through untouched.
        """
        plugins = self.session.plugins
        if plugins is None or not plugins.interception.would_match("prompt.submit", origin=origin):
            return message, text
        # Imported once a registration matches: an agent without interceptors never pays for them.
        from wizolt.plugins.rules import adapter_rules
        from wizolt.sdk import operations

        refs = [ref for ref in message.get(IMAGE_REFS_KEY) or [] if isinstance(ref, dict)]
        value = operations.Prompt(text, text, tuple(str(ref.get("name") or "") for ref in refs), origin)

        async def accept(effective: operations.Value) -> operations.Value:
            return effective

        receipt = self.session.record_operation(OperationReceipt(uuid.uuid4().hex, "prompt.submit", origin, OperationReceipt.clip(text)))
        transition, result_check = adapter_rules(value, plugins.interception_order.ordered)
        trace: dict = {}
        try:
            result = await plugins.interception.run("prompt.submit", value, accept, transition=transition, result_check=result_check, trace=trace)
        finally:
            receipt.origin, receipt.shaped, receipt.delivered = trace.get("origin", "core"), tuple(trace.get("shaped", ())), True
        if isinstance(result, operations.Refusal):
            receipt.core = "not_run"
            raise PromptBlocked(f"refused by plugin {receipt.origin.partition('/')[0]}: {result.reason}")
        assert isinstance(result, operations.Prompt)
        receipt.core, receipt.effective = "completed", OperationReceipt.clip(result.text)
        if result.text == text and result.attachments == value.attachments:
            return message, text
        kept = [ref for ref in refs if str(ref.get("name") or "") in result.attachments]
        effective = {key: item for key, item in message.items() if key != IMAGE_REFS_KEY} | {"content": result.text}
        if kept:
            effective[IMAGE_REFS_KEY] = kept
        return effective, result.text

    async def admit_input(self, text: str) -> list[Json]:
        """The session-event messages one user input brings: what UserPromptSubmit hooks add, then
        its skill command and mention expansions. Raises PromptBlocked when a hook refuses it."""
        outcome = await self.fire_hooks(USER_PROMPT_SUBMIT, {"prompt": text})
        if outcome.blocked:
            raise PromptBlocked(outcome.reason or "blocked by a UserPromptSubmit hook")
        context = [{"role": "user", "content": "--- HOOK CONTEXT ---\n" + "\n".join(outcome.context), SESSION_EVENT_KEY: "hook_context"}]
        return [*(context if outcome.context else []), *await self.mention_messages(text)]

    async def stop_redirected(self, turn_messages: list[Json], transcript_messages: list[Json], answer: Json | None) -> bool:
        """Ask the Stop hooks whether the turn may end here. When one blocks, the model goes back
        to work with its reason, as in Claude Code: the answer so far stays as interim text, and
        `stop_hook_active` tells the hook it already did this. A hook that never lets go is
        stopped after MAX_STOP_REDIRECTS, rather than spending the turn's whole step budget."""
        if self._stop_redirects >= self.MAX_STOP_REDIRECTS:
            return False
        event = STOP if self.session.listed else SUBAGENT_STOP
        stop = await self.fire_hooks(event, {"stop_hook_active": self._stop_redirects > 0, "last_assistant_message": str((answer or {}).get("content") or "")})
        if not stop.blocked and not stop.context:
            return False
        self._stop_redirects += 1
        if answer is not None:
            turn_messages.append(answer)
            transcript_messages.append(self.transcript_message(answer))
            self.output_fn(str(answer.get("content") or ""))
        if self._stop_redirects == self.MAX_STOP_REDIRECTS:
            self.output_fn(f"{event} hooks sent the agent back {self.MAX_STOP_REDIRECTS} times; the turn ends at its next answer.")
        feedback = "\n".join(([stop.reason] if stop.blocked else []) + list(stop.context))
        turn_messages.append({"role": "user", "content": f"{event} hook: {feedback}", SESSION_EVENT_KEY: "stop_hook"})
        await self.checkpoint_turn(turn_messages, transcript_messages)
        return True

    async def fire_hooks(self, event: str, fields: Json) -> HookOutcome:
        """Run a turn event's shell hooks, showing the user any that broke."""
        if self.session.shell_hooks is None:
            return HookOutcome()
        if event in (SUBAGENT_START, SUBAGENT_STOP):
            group = self.session.subagents
            fields = {"session_id": group.root.session.uid if group else self.session.uid, "agent_id": self.session.uid, "agent_type": "subagent", **fields}
        outcome = await self.session.shell_hooks.fire(event, self.session, fields)
        for failure in outcome.failures:
            self.output_fn(f"Hook failed: {failure}")
        return outcome

    async def skill_announcement(self) -> list[Json]:
        """Rescan the skill folders at turn start and tell the model, once, about skills that
        appeared since it was last told (see wizolt.skill.listing). The rescan is file work, so it
        runs off the loop: a slow or network-mounted home directory must not stall the prompt."""
        library = self.session.skills
        if library is None:
            return []
        await run_blocking(library.reload)
        text = SkillListing.of(self.session, library).announcement(library)
        return [{"role": "user", "content": text, SESSION_EVENT_KEY: "new_skills"}] if text else []

    def skill_mentions(self, text: str) -> str:
        """The SKILL MENTIONS block for one user message, and the record that opens what it names: a
        disable-model-invocation skill is loadable from the moment its user names it.

        A mention that arrives before anything froze the listing creates an unfrozen one (epoch
        -1): the turn's rescan and the first request still freeze it (see skill_announcement),
        rather than freezing an empty index in the mention's place."""
        library = self.session.skills
        if library is None:
            return ""
        listing = self.session.skill_listing
        if listing is None:
            listing = self.session.skill_listing = SkillListing()
        return listing.resolve_mentions(library, text)

    @classmethod
    def textual_tool_call(cls, content: str, tools: list[Json]) -> str | None:
        """Recognize a terminal textual invoke without interpreting any of its arguments."""

        match = _TEXTUAL_INVOKE_RE.search(content)
        if match is None or cls.inside_markdown_literal(content, match.start()):
            return None
        known = {str(function.get("name") or "") for schema in tools if isinstance(schema, dict) and isinstance((function := schema.get("function")), dict)}
        name = match.group("name")
        return name if name in known else None

    @staticmethod
    def inside_markdown_literal(content: str, offset: int) -> bool:
        line_start = content.rfind("\n", 0, offset) + 1
        prefix = content[line_start:offset]
        leading_whitespace = prefix[: len(prefix) - len(prefix.lstrip(" \t"))]
        if len(leading_whitespace.expandtabs(4)) >= 4 or _BLOCKQUOTE_RE.match(prefix):
            return True

        fence: tuple[str, int] | None = None
        for line in content[:offset].splitlines():
            match = _FENCE_RE.match(line)
            if match is None:
                continue
            marker = match.group("marker")
            rest = match.group("rest")
            if fence is None:
                if marker[0] == "`" and "`" in rest:
                    continue
                fence = marker[0], len(marker)
            elif marker[0] == fence[0] and len(marker) >= fence[1] and not rest.strip():
                fence = None
        return fence is not None

    def start_textual_tool_correction(self, names: list[str], name: str) -> None:
        if len(names) >= MAX_TEXTUAL_TOOL_CORRECTIONS:
            raise self.malformed_tool_call_error([*names, name])
        names.append(name)
        on_stream = self.hooks.on_stream
        if on_stream is not None:
            on_stream(f"correcting malformed tool call {len(names)}/{MAX_TEXTUAL_TOOL_CORRECTIONS} · {name}", "")

    @staticmethod
    def tool_call_correction(name: str) -> str:
        return "\n".join(
            [
                "[Runtime protocol correction]",
                f"The previous generation printed a textual <invoke> for {name}. Nothing was executed.",
                "Continue the same task using the native tool interface. Do not output tool markup.",
            ]
        )

    @staticmethod
    def malformed_tool_call_error(names: list[str]) -> MalformedToolCallError:
        count = len(names)
        if len(set(names)) == 1:
            return MalformedToolCallError(f"Model emitted {names[0]} as text {count} times; none of the textual calls were executed.")
        sequence = ", then ".join(names)
        return MalformedToolCallError(f"Model emitted tool calls as text {count} times ({sequence}); none of the textual calls were executed.")

    def accept_pending_inputs(
        self,
        turn_messages: list[Json],
        transcript_messages: list[Json],
        pending: list[QueuedInput],
        prepared_turn_messages: list[Json],
    ) -> None:
        # A request reached the provider: whatever current image occurrences it carried are no
        # longer current, whether or not queued input was part of it.
        self._current_image_messages = []
        if not pending:
            return
        texts = [item.text for item in pending]
        # Committed with the marker the provider was sent, not the bare text: dropping it here would
        # rewrite a message already in the prefix and leave the model's acknowledgement unexplained.
        messages = [item.message(LIVE_FOLLOWUP_PREFIX) for item in pending]
        turn_messages[:] = prepared_turn_messages
        transcript_messages.extend(SessionSnapshotCodec.transcript_messages(messages))
        self.session.acknowledge_user_inputs(pending)
        if self.hooks.on_queue_flush:
            self.hooks.on_queue_flush(texts)

    @staticmethod
    def assistant_turn_message(assistant: Json, tool_calls: list[ToolCall], content: str) -> Json:
        message = dict(assistant or {})
        message["role"] = "assistant"
        message["content"] = message.get("content") if message.get("content") is not None else (content.strip() or None)
        if not tool_calls:
            message.pop("tool_calls", None)
        elif not message.get("tool_calls"):
            message["tool_calls"] = [
                {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": json.dumps({"args": call.args}, ensure_ascii=False)}}
                for call in tool_calls
            ]
        return Text.value(message)
