"""The one presentation seam between the engine layers and whoever renders them.

Agent, ContextManager, ModelClient, and ToolRunner never render: they report, and the CLI
answers. Every field here is that answer, optional because a headless embedding (a library
call, a piped run) has none of it. `None` is not "no-op": several fields switch the owning
layer to a different fallback, which is documented on each one.

One instance is shared by an agent's model, context, and tools. Each child frontend wires
its own instance, so background interactions stay with their agent. Fields are grouped by
the layer that reads them.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from wizolt.base import ApprovalView, ImageRouteNotice, ToolCall

if TYPE_CHECKING:
    from wizolt.session import Session
    from wizolt.tools.base import Tool

# The Ask tool's question set, as (label, ...) specs, and the answers it gets back.
QuestionFn = Callable[[list[Any]], Awaitable[list[str]]]

# Background history compaction phases: "running" while the speculative request is in flight,
# "ready" when it produced a candidate the next request can apply, "finished" when it ends or is
# dropped without one, "applied" when a request takes the candidate.
HistorySummaryPhase = Literal["running", "ready", "finished", "applied"]

# One tool call's lifecycle, as facts a structured presenter (an editor over ACP, a test) can
# render without parsing log lines. Every dispatched call reports "pending" exactly once and
# exactly one terminal phase ("completed", "failed", "refused"); "in_progress" fires only when
# core execution actually begins, so a refused call never claims to have run. `output` on a
# terminal event is the bounded text the model receives, not the full retained result.
ToolPhase = Literal["pending", "in_progress", "completed", "failed", "refused"]


@dataclass(frozen=True)
class ToolEvent:
    call_id: str
    name: str
    arguments: dict
    phase: ToolPhase
    output: str = ""
    elapsed: float | None = None


@dataclass
class UiHooks:
    """Live presentation callbacks; every field defaults to the layer's own behavior."""

    # -- Agent: what the turn reports about itself, once per turn or per batch.
    # One gray block per image-routing decision: a reason root line plus an optional described-by
    # child. Presentation only, never model context. None shows nothing.
    on_image_route_notice: Callable[[ImageRouteNotice], None] | None = None
    # Fired once after each tool batch's output is out, with whether the batch carried text.
    # A fact, not a decision: whether that boundary is worth drawing anything is the view's to
    # judge. Never model context. None shows nothing.
    on_tool_batch: Callable[[bool], None] | None = None
    # Awaited between a promoted response and the tool batch under it, so the answer is already
    # permanent scrollback when the batch writes. None means there is no queue to be ahead of.
    output_barrier: Callable[[], Awaitable[None]] | None = None
    # Called with the queued messages when they are flushed into the turn, so the UI can move
    # them out of the live queue region. None leaves them where they are.
    on_queue_flush: Callable[[list[str]], None] | None = None

    # -- ModelClient: what a request reports while it runs.
    # Streamed (kind, delta) chunks. None disables streaming entirely -- not a silent sink.
    on_stream: Callable[[str, str], None] | None = None
    # A tool the provider ran for itself, as (label, detail). None logs nothing.
    on_builtin_call: Callable[[str, str], None] | None = None
    # True while a retry backoff wait is in flight, so the divider can say so.
    on_retry_wait: Callable[[bool], None] | None = None

    # -- ContextManager: what a projection reports.
    # (active, error) around an automatic compaction. None shows nothing.
    on_compaction: Callable[[bool, str], None] | None = None

    on_history_summary: Callable[[HistorySummaryPhase], None] | None = None

    # -- ToolRunner and the tools it runs: the call-time seams.
    # Structured tool-call lifecycle (see ToolEvent). None reports nothing; the textual log
    # through output_fn is unaffected either way.
    on_tool_event: Callable[[ToolEvent], None] | None = field(default=None, kw_only=True)
    # Structured approval: when set, confirm() asks this instead of drawing the typed/form
    # prompt. The third argument permits remembering the answer for future calls.
    # Called after shell-hook permissions are settled. Returns confirm()'s own contract,
    # (confirmed, refusal reason); a cancelled prompt is (False, ""). None keeps the interactive
    # prompt. The embedding owns unblocking its wait when the turn is cancelled.
    permission_request: Callable[[ToolCall, Tool, bool], Awaitable[tuple[bool, str]]] | None = field(default=None, kw_only=True)
    # A live one-line preview of a running command: start(budget) then output(stream, text).
    # None degrades to no preview.
    live_start: Callable[..., None] | None = None
    live_output: Callable[[str, str], None] | None = None
    # Ask's question set. None falls back to the runner's input_fn, which is what a headless
    # embedding wants; a presenter that can show a selector sets it.
    question_fn: QuestionFn | None = None
    # A read-only viewer for the text behind a confirmation (a subagent task, a ToolScript
    # body) for the confirm-time `v`/`view` key (see cli.modals.approval_text_viewer). None
    # degrades `v` to printing the whole text; the viewer's close signal is the return value.
    text_viewer: Callable[[ApprovalView], Awaitable[object] | object] | None = None
    # Configure detached settings for this call; never mutate the calling agent's model.
    approval_config: Callable[[Session], Awaitable[None]] | None = None
    # The next approval prompt's actions as a selectable row (see TuiApp.set_approval_form).
    # None, or a False return, means the answer has to be typed -- headless runs, piped stdin.
    approval_form: Callable[[list[tuple[str, str]]], bool] | None = None
    # A ToolScript body is the one stretch where nothing streams and no single tool line is
    # pending, so the divider would sit on "working" for the whole batch. The running source
    # rides along so Ctrl-O can offer the script while it runs. None degrades to no phase label.
    script_status: Callable[[bool, str], None] | None = None
    # Resolves a pending approval/Ask prompt with "cancelled", so an agent parked on the user can
    # be unblocked when the turn is cancelled. None (headless, piped stdin) leaves the injected
    # input function to own its own unblocking.
    cancel_input: Callable[[], None] | None = None
