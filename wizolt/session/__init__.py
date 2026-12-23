"""wizolt session: live agent state, records, and the Session object."""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar

from wizolt.agent.prompts import COMPACTION_SUMMARY_TITLE, LIVE_FOLLOWUP_PREFIX, SYSTEM_PROMPT, WORKING_STATE_CHECKPOINT_TITLE
from wizolt.base import (
    HISTORY_INDEX_ASSET,
    SESSION_EVENT_KEY,
    Json,
    ModelUsage,
    Text,
    ToolArgs,
    WizoltError,
    run_blocking,
)
from wizolt.config import PROVIDER_API_CHOICES, Config, RuntimeSettings, SystemInfo, request_budget_for
from wizolt.image import ImageInputs, UserInput
from wizolt.providers.compat import ProviderPolicy, bundled_policy
from wizolt.providers.sync import CatalogRuntime
from wizolt.session.codec import TRANSCRIPT_SYNC_VERSION, SessionSnapshotCodec
from wizolt.session.images import ImageRoute
from wizolt.session.jobs import BackgroundJob
from wizolt.session.ownership import (
    SessionBusyError,
    SessionLease,
    SessionOwnershipError,
    ownership_identity,
)
from wizolt.session.store import (
    CONTEXT_LAYOUT_VERSION,
    SessionEntry,
    SessionSnapshotStore,
    local_timestamp,
)
from wizolt.session.types import (
    AgentState,
    HistorySegment,
    OperationReceipt,
    PlanItem,
    QueuedInput,
    SubagentRecord,
    ToolErrorRecord,
    ToolResultRecord,
    TurnDiff,
)
from wizolt.source import SourceView, SourceViewDraft

__all__ = [
    "TRANSCRIPT_SYNC_VERSION",
    "AgentState",
    "HistorySegment",
    "PlanItem",
    "SessionBusyError",
    "SessionEntry",
    "SessionLease",
    "SessionOwnershipError",
    "SessionSnapshotCodec",
    "SessionSnapshotStore",
    "ToolErrorRecord",
    "ToolResultRecord",
    "TurnDiff",
    "local_timestamp",
]

if TYPE_CHECKING:
    from wizolt.agent.memory import SessionMemory
    from wizolt.agent.subagents import Subagents
    from wizolt.agentsmd import AgentsMentions
    from wizolt.mcp import MCPManager
    from wizolt.mentions import FileMentions
    from wizolt.plugins.session import SessionPlugins
    from wizolt.shellhooks import ShellHooks
    from wizolt.skill.library import SkillLibrary
    from wizolt.skill.listing import SkillListing


@dataclass
class Session:
    """Protocol-neutral semantic state plus resources scoped to one running session.

    The durable source of truth includes messages, retained tool output, diffs, and usage. The same
    aggregate owns transient session resources such as jobs, provider state, capability
    managers, and caches, but `SessionSnapshotCodec` explicitly selects the subset sufficient to
    resume. Provider clients, stream fragments, and terminal layout are absent by design and are
    reconstructed.

    A turn in progress is staged apart from committed history, so an interrupted or crashed turn can
    be settled or dropped without leaving half a turn in the record.

    Queued input and snapshot writes are serialized by their owning runtime loop and snapshot gate.
    """

    cwd: str = field(default_factory=os.getcwd)
    system_info: SystemInfo | None = None
    config: Config = field(default_factory=Config)
    settings: RuntimeSettings = field(default_factory=RuntimeSettings)
    # Runtime /provider /model /reason /api switches, keyed for restore: {"active_provider": name,
    # "providers": {entry: {"model"/"reasoning"/"api": value}}}. Only fields the slash commands
    # changed are recorded; children also freeze inherited model choices. Never url/key.
    # A resume applies them best-effort over the config file.
    provider_overrides: dict[str, Any] = field(default_factory=dict)
    # Skills loaded in this session, in load order. Their hooks and allowed-tools stay in force for
    # the session's life, so a resumed session restores them with the conversation that loaded them.
    active_skills: dict[str, str | None] = field(default_factory=dict)  # name -> loaded directory; legacy names are resolved on resume
    messages: list[Json] = field(default_factory=list)
    state: AgentState = field(default_factory=AgentState)
    tool_results: dict[str, str] = field(default_factory=dict)
    tool_records: list[ToolResultRecord] = field(default_factory=list)
    tool_errors: list[ToolErrorRecord] = field(default_factory=list)
    # Receipts for intercepted operations: actual outcome apart from what was delivered.
    operation_receipts: list[OperationReceipt] = field(default_factory=list)
    # Compact command receipts survive pruning of the much larger tool results. They describe
    # completed foreground commands, never inferred test success or Git state.
    recent_commands: list[Json] = field(default_factory=list)
    pending_user_inputs: list[QueuedInput] = field(default_factory=list)
    quick_hints: tuple[str, ...] = field(default_factory=tuple)  # transient offered next-step inputs; never serialized, cleared each turn
    ask_available: bool = True
    next_hints_available: bool = True  # transient frontend capability; false for the simple REPL, which has no chip UI
    # Durable intent: a crash after the tool result must not lose the promised compaction.
    context_compact_requested: bool = False
    # Runtime: bumped whenever the conversation's head is rebuilt (compaction), which
    # is when prefix context frozen for the old head may be rebuilt too. Never persisted.
    context_epoch: int = field(default=0, repr=False, compare=False)
    # Runtime projection settings; assembly restores them without persisting executable handles.
    system_prompt: str = SYSTEM_PROMPT
    tool_names: tuple[str, ...] = ()  # empty tuple = no filtering
    # Runtime: the names this turn's `tools.offer` chain settled on (`plugin.tool` for a plugin
    # tool offered directly), held for every request of the turn; None = no chain, offer them all.
    offered_tools: tuple[str, ...] | None = field(default=None, repr=False, compare=False)
    listed: bool = True  # False -> no latest pointer, hidden from /sessions
    agent_name: str = "main"
    agent_parent: str = ""
    subagent_entries: list[SubagentRecord] = field(default_factory=list)
    subagents: Subagents | None = field(default=None, repr=False, compare=False)
    tool_counter: int = 0
    # Source views are owned by the Session: only it allocates keys and mutates the mapping, so
    # read-only tools can create immutable drafts on worker threads without a lock.
    source_view_counter: int = 0
    source_views: dict[str, SourceView] = field(default_factory=dict)
    turn_diffs: list[TurnDiff] = field(default_factory=list)
    history: list[HistorySegment] = field(default_factory=list)
    jobs: dict[str, BackgroundJob] = field(default_factory=dict)
    job_counter: int = 0
    usage: ModelUsage = field(default_factory=ModelUsage)
    # Summary requests are counted apart from the conversation: they can run on another provider
    # entry entirely, and one blended total cannot be multiplied by any single price. A subagent's
    # spending is already separate by virtue of its own Session; this gives compaction the same.
    compaction_usage: ModelUsage = field(default_factory=ModelUsage)
    mcp: MCPManager | None = None
    # Per-context knowledge; transport/catalog are shared, document injection and its epoch are not.
    mcp_resource_reads: set[tuple[str, str]] = field(default_factory=set, repr=False)
    skills: SkillLibrary | None = None
    plugins: SessionPlugins | None = None
    skill_listing: SkillListing | None = None  # runtime; what the model has been told about skills
    shell_hooks: ShellHooks | None = None  # runtime handle; the user's hooks in force for this session
    memory: SessionMemory | None = None
    mentions: FileMentions | None = None  # runtime handle; holds the cached @file: path list
    agents: AgentsMentions | None = None  # runtime handle; resolves @agents.md: references
    images: ImageInputs = field(init=False, repr=False)
    # The provider/model catalog this session resolves against: snapshot + compiled policy + sync
    # state. Attached by agent.lifecycle.bootstrap_features, so the session
    # dataclass itself stays feature-free; absent until a session is bootstrapped.
    catalog: CatalogRuntime | None = None
    # Session-local learned text-only route evidence, keyed by ImageRoute.identity(). Runtime
    # only: SessionSnapshotCodec is an explicit whitelist, so this never reaches a snapshot and
    # a resumed session starts unknown unless the catalog supplies static evidence.
    learned_text_only_routes: set[tuple[str, str, str, str]] = field(default_factory=set, repr=False)
    image_route: ImageRoute = field(init=False, repr=False)
    uid: str = ""
    resumed: bool = False
    created_at: str = field(default_factory=local_timestamp)
    context_layout_version: int = CONTEXT_LAYOUT_VERSION
    transcript_messages: list[Json] = field(default_factory=list)
    transcript_tool_records: list[ToolResultRecord] = field(default_factory=list)  # legacy read-only replay bridge
    transcript_turn_diffs: list[TurnDiff] = field(default_factory=list)
    transcript_incomplete: bool = False
    _snapshot_saved: dict = field(default_factory=dict)
    _blobs_written: set[str] = field(default_factory=set)
    # The codec caches only frozen record fields. Mutable args participate in every marker.
    _record_cache: dict[int, tuple[ToolResultRecord | ToolErrorRecord, str]] = field(default_factory=dict, repr=False, compare=False)
    _meta_written: dict = field(default_factory=dict)
    _active_turn_messages: list[Json] = field(default_factory=list)
    _active_transcript_messages: list[Json] = field(default_factory=list)
    # The save gate and the loop it belongs to. Rebound lazily by `_save_gate`, never serialized:
    # an asyncio primitive is meaningful only to the loop that created it.
    _snapshot_gate: asyncio.Lock | None = field(default=None, repr=False, compare=False)
    _snapshot_gate_loop: asyncio.AbstractEventLoop | None = field(default=None, repr=False, compare=False)
    # Exclusive ownership of this session family. Transient runtime state: never serialized,
    # compared, prompted, or rendered, and `SessionSnapshotCodec` is an explicit whitelist.
    _lease: SessionLease | None = field(default=None, repr=False, compare=False)
    _lease_borrowed: bool = field(default=False, repr=False, compare=False)
    _ownership_released: bool = field(default=False, repr=False, compare=False)
    _snapshot_path: str = field(default="", repr=False, compare=False)
    _active_runs: int = field(default=0, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.images = ImageInputs(self)
        self.image_route = ImageRoute(self)
        if not self.uid:
            # Session IDs use local wall time.
            self.uid = datetime.now().strftime("%Y%m%d%H%M%S") + "-" + str(uuid.uuid4())[:12]
        if self.system_info is None:
            self.system_info = SystemInfo.detect(self.cwd, self.config.data_dir)
        self.apply_provider_overrides()

    def stage_active_turn(self, turn_messages: list[Json], transcript_messages: list[Json] | None = None) -> None:
        """Hold the in-flight turn outside durable history, where a checkpoint persists it."""
        self._active_turn_messages = list(turn_messages)
        if transcript_messages is not None:
            self._active_transcript_messages = list(transcript_messages)

    @property
    def quiescent(self) -> bool:
        """Whether no engine run or snapshot writer still owns this Session."""
        return not self._active_runs and (self._snapshot_gate is None or not self._snapshot_gate.locked())

    def clear_active_turn(self) -> None:
        """End the in-flight turn: committed to history, retracted, or abandoned unsettled."""
        self._active_turn_messages.clear()
        self._active_transcript_messages.clear()

    @property
    def policy(self) -> ProviderPolicy:
        """The selected catalog policy, with a lazy bundled fallback for bare test/library sessions."""

        return self.catalog.policy if self.catalog is not None else bundled_policy()

    def apply_provider_overrides(self) -> None:
        """Best-effort restore of the runtime /provider /model /reason /api switches saved with this
        session. Stale values are skipped, never fatal: a provider entry may have been removed or a
        choice renamed since the snapshot was written. model is a free string and applied as-is, so
        a model that no longer exists surfaces on the first request exactly as it would have live."""
        overrides = self.provider_overrides
        providers = self.config.providers
        for name, fields in (overrides.get("providers") or {}).items():
            entry = providers.get(name)
            if entry is None or not isinstance(fields, dict):
                continue
            restored_model = fields.get("model")
            model = restored_model if isinstance(restored_model, str) else entry.model
            reasoning_choices = self.policy.reasoning_values(entry, model)
            reasoning = fields.get("reasoning")
            if not isinstance(reasoning, str) or reasoning not in reasoning_choices:
                reasoning = None
            api = fields.get("api")
            if api and api not in PROVIDER_API_CHOICES:
                api = None
            for attr, value in (("model", model if isinstance(restored_model, str) else None), ("reasoning", reasoning), ("api", api)):
                if value is not None:
                    setattr(entry, attr, value)
        active = overrides.get("active_provider")
        if active and active in providers:
            self.config.active_provider = active

    def frozen_provider_overrides(self) -> dict[str, Any]:
        """Pin inherited model choices for child restore, excluding credentials and paths."""
        return {
            "active_provider": self.config.active_provider,
            "providers": {name: {"model": entry.model, "reasoning": entry.reasoning, "api": entry.api} for name, entry in self.config.providers.items()},
        }

    def store_turn_diff(self, key: str, turn: int, path: str, diff: str, *, round: int = 0) -> None:
        record = TurnDiff(key, turn, path, diff, round)
        self.turn_diffs.append(record)
        self.transcript_turn_diffs.append(TurnDiff(key, turn, path, TurnDiff.bounded_transcript(diff), round=round))
        if len(self.turn_diffs) > 100:
            self.turn_diffs.pop(0)

    def resolve_path(self, path: str) -> str:
        path = os.path.expanduser(path)
        return os.path.abspath(path if os.path.isabs(path) else os.path.join(self.cwd, path))

    def relpath(self, path: str) -> str:
        try:
            return os.path.relpath(path, self.cwd)
        except ValueError:
            return path

    def in_cwd(self, path: str) -> bool:
        try:
            return os.path.commonpath([os.path.realpath(self.cwd), os.path.realpath(path)]) == os.path.realpath(self.cwd)
        except ValueError:
            return False

    def is_global_agents_md(self, path: str) -> bool:
        """True for the exact `<data_dir>/AGENTS.md`. Reading it is the user pointing at their own
        instructions file, not the model reaching outside the workspace, so Read skips the
        out-of-workspace prompt for this one path."""

        from wizolt.agentsmd import is_global_agents_md  # local import: agentsmd sits above session

        return is_global_agents_md(path, self.config.data_dir)

    def owns_asset(self, path: str) -> bool:
        """True for a file in this session's own assets directory -- a materialized tool output or a
        stored image. Reading one back is wizolt following a path it just handed the model, not the
        model reaching outside the workspace, so it is not what an out-of-workspace prompt is for."""
        try:
            directory = os.path.realpath(self.images.assets_dir())
            return os.path.commonpath([directory, os.path.realpath(path)]) == directory
        except (ValueError, OSError):
            return False

    def request_token_budget(self) -> int:
        """The input budget one request is measured against, under this session's *current* config.

        The single definition of the denominator. Cheap (no message projection), so renderers can
        call it per frame instead of reusing `usage.last_prompt_budget` -- that one is the budget a
        past request was prepared against, which is the right question for the overdue-by-usage
        guard and the wrong one for "how full am I now": it goes stale the moment the limit changes
        and is restored verbatim from a snapshot on resume.
        """
        provider = self.config.provider
        return request_budget_for(provider.context_token_limit(self.settings.max_context_tokens), provider.output_token_budget())

    def estimate_factor(self) -> float:
        """The learned correction for the current wire api/model; 1 when it was learned on another.

        A resume keeps the factor, but a provider or model switch tokenizes differently, so the
        stored ratio is read as uncalibrated until a report on the new route teaches it again.
        """
        provider = self.config.provider
        identity = f"{provider.api}/{provider.model}"
        return self.state.context_factor if self.state.context_factor_for == identity else 1.0

    def calibrate_context_estimate(self, reported: int) -> None:
        """Fold one main request's reported prompt tokens into the estimate's correction factor.

        The ratio pairs the report with the raw wire estimate stored at request time; the raw
        estimate stays uncalibrated so the next pair measures the tokenizer again instead of
        cancelling the correction. Clamped before the EWMA so one odd report (a fallback request,
        a stale anchor) cannot run the factor away, and the factor itself stays inside the clamp.
        """
        raw = self.state.context_tokens
        if raw <= 0 or reported <= 0:
            return
        provider = self.config.provider
        identity = f"{provider.api}/{provider.model}"
        if self.state.context_factor_for != identity:
            self.state.context_factor = 1.0
            self.state.context_factor_for = identity
        ratio = min(2.0, max(0.8, reported / raw))
        self.state.context_factor = 0.5 * self.state.context_factor + 0.5 * ratio

    def context_fill(self) -> Json:
        """How full the window is, in the terms the status bar reports it.

        The provider-reported pair describes the last real request, so it wins when present and the
        session's own estimate stands in before any request exists -- the same precedence
        `StatusBar.fragments` applies, which is what keeps the tool's answer and the status row from
        disagreeing about the same moment.
        """
        usage = self.usage
        reported = bool(usage.last_prompt_tokens and usage.last_prompt_budget)
        budget = usage.last_prompt_budget if reported else self.request_token_budget()
        used = usage.last_prompt_tokens if reported else round(self.state.context_tokens * self.estimate_factor())
        return {
            "percent": usage.context_percent(self.state.context_percent),
            "used": used,
            "budget": budget,
            "remaining": max(0, budget - used),
        }

    def data_path(self, *parts: str) -> str:
        root = os.path.expanduser(self.config.data_dir)
        return os.path.abspath(os.path.join(root if os.path.isabs(root) else os.path.join(self.cwd, root), *parts))

    def running_jobs(self) -> list[BackgroundJob]:
        for job in self.jobs.values():
            job.update_status()
        return [job for job in self.jobs.values() if job.status == "running"]

    def missing_config(self) -> list[str]:
        return ["provider." + name + (" (set it in secrets.toml)" if name == "key" else "") for name in self.config.provider.missing_fields()]

    def store_tool_result(self, name: str, args: ToolArgs, output: str, note: str = "") -> str:
        """Allocate a session-scoped receipt; tr.1 in another agent is a different record.

        Assets and snapshots must resolve it with this Session's UID, never a group-wide counter.
        """
        self.tool_counter += 1
        key = f"tr.{self.tool_counter}"
        args, output = Text.value(list(args)), Text.clean(output)
        self.tool_results[key] = output
        record = ToolResultRecord(key, name, args, output, note)
        self.tool_records.append(record)
        if len(self.tool_results) > 400:
            old = self.tool_records.pop(0)
            self.tool_results.pop(old.key, None)
        return key

    def register_source_drafts(self, drafts: list[SourceViewDraft]) -> list[str]:
        """Allocate `view.N` keys for `drafts` in call order, register them, return the keys.

        Only the runner's main thread calls this, in model tool-call order, so keys are
        deterministic regardless of parallel completion order. A key is never reused: the counter
        is monotonic and re-registering an existing key is refused. Identical drafts within one
        call share one key, so one call that names the same file twice resolves to a single view id.
        Drafts from earlier calls are never reused: they were captured from a different read, and
        their `total_lines` no longer describes what this call showed the model.
        """
        keys: list[str] = []
        existing: dict[tuple[object, ...], str] = {}
        for draft in drafts:
            identity = self._draft_identity(draft)
            if identity in existing:
                keys.append(existing[identity])
                continue
            self.source_view_counter += 1
            key = SourceView.make_key(self.source_view_counter)
            if key in self.source_views:
                raise RuntimeError(f"source view key already registered: {key}")
            self.source_views[key] = SourceView(
                key,
                draft.path,
                draft.display_path,
                draft.total_lines,
                draft.spans,
                draft.producer,
                self.state.round_count,
                self.state.turn_step,
            )
            existing[identity] = key
            keys.append(key)
        return keys

    @staticmethod
    def _draft_identity(draft: SourceViewDraft) -> tuple[object, ...]:
        return (draft.path, draft.total_lines, tuple((span.start, span.lines) for span in draft.spans))

    def get_source_view(self, key: str) -> SourceView | None:
        """The live view named by `key`, or None when it is unknown or expired."""
        return self.source_views.get(key)

    def prune_source_views(self, referenced: set[str]) -> int:
        """Drop views whose public ids are not in `referenced`; return the number removed.

        Referenced ids come from model-visible current state: committed messages, the active turn,
        and AgentState text. Transcript-only history is not a retention root, so a view expires
        once it leaves active model context.
        """
        before = len(self.source_views)
        self.source_views = {key: view for key, view in self.source_views.items() if key in referenced}
        return before - len(self.source_views)

    def enqueue_user_input(
        self, value: str | UserInput, *, next_turn: bool = False, commands: bool = False, steering: bool = False, origin: str = "user"
    ) -> None:
        # `source` keeps the submitted form for as long as the entry is live in memory: the
        # queue's rows, the echo, and recall read it so a folded paste stays a chip. The
        # flattened fields below are the model's and the snapshot's -- a resumed entry has no
        # source and reads the stored text, which is the designed degradation.
        source: UserInput | None = None
        if isinstance(value, UserInput) and (value.images or value.pastes):
            source = value
            message = self.images.message(value)
            text = str(message.get("content") or "").strip()
            images = self.images.refs(message)
            draft = value.queue_draft()
        else:
            text = Text.clean(str(value).strip())
            images = ()
            draft = text
        if not text:
            return
        self.pending_user_inputs.append(
            QueuedInput(text, images, draft, next_turn=next_turn, commands=commands, steering=steering, source=source, origin=origin)
        )

    def claim_user_inputs(self) -> list[QueuedInput]:
        # claim/ack/release is a transaction across model retries; keep this boundary even though each step is small.
        # Input held back for the next turn is skipped: the engine must not see it, so the runtime
        # can start it as a fresh turn once this one ends.
        claimed = [item for item in self.pending_user_inputs if not item.next_turn and not item.commands]
        for item in claimed:
            item.inflight = True
        return claimed

    def acknowledge_user_inputs(self, inputs: list[QueuedInput]) -> None:
        self.pending_user_inputs = [item for item in self.pending_user_inputs if item not in inputs]

    def has_inflight_user_inputs(self) -> bool:
        return any(item.inflight for item in self.pending_user_inputs)

    def release_user_inputs(self) -> None:
        for item in self.pending_user_inputs:
            item.inflight = False

    def add_quick_hints(self, hints: list[str], *, limit: int = 4) -> None:
        """Merge more offered inputs into the current set: appended in call order, deduplicated,
        and capped at `limit`. Several `NextHints` calls in one batch must not overwrite each
        other, so the batch's suggestions accumulate instead of the last call winning."""
        merged = [*self.quick_hints, *(hint for hint in hints if hint not in self.quick_hints)]
        self.quick_hints = tuple(merged[:limit])

    def clear_quick_hints(self) -> None:
        self.quick_hints = ()

    def request_context_compact(self) -> bool:
        """Ask for the prior conversation to be compacted at the next request.

        A compaction summarizes settled history and exports the dropped span; it never drops
        conversation outright, so nothing waits for a turn to settle: the batch that asked for it
        still gets its results, and the request after it carries the summary. A batch that asks
        twice is one request, and the flag is durable so a crash cannot lose the promise.
        """
        first = not self.context_compact_requested
        self.context_compact_requested = True
        return first

    def compacted_history_line(self) -> str:
        """The checkpoint line naming the compacted-history index, or "" while there is none.

        Called only while a checkpoint is being built -- a compaction rebuild --
        and the text is frozen into that message. Rebuilding it on a later projection would move the
        prefix of a request already cached. Asking the disk here is what keeps the line honest: an
        older session that never exported, or an export that could not be written, names nothing.
        """
        index = os.path.join(self.images.assets_dir(), HISTORY_INDEX_ASSET)
        return f"Compacted history: {index} (one history.N.md per compaction beside it)" if os.path.isfile(index) else ""

    def advance_context_epoch(self) -> None:
        """Invalidate knowledge tied to the old context after a compaction rebuild.

        Skill listings refreeze lazily by epoch. MCP documentation may have left the window,
        so its next tool call must inject it again; neither operation touches sibling knowledge.
        """
        self.context_epoch += 1
        self.mcp_resource_reads.clear()

    def record_operation(self, receipt: OperationReceipt) -> OperationReceipt:
        """Keep one receipt per operation (updated in place as it progresses), newest last."""
        if not any(item is receipt for item in self.operation_receipts):
            self.operation_receipts.append(receipt)
            del self.operation_receipts[: -OperationReceipt.LIMIT]
        return receipt

    def record_tool_error(self, key: str, name: str, args: ToolArgs, error: str) -> None:
        self.tool_errors.append(ToolErrorRecord(key, name, Text.value(list(args)), " ".join(Text.clean(error).split())))
        self.tool_errors = self.tool_errors[-5:]

    def record_command_result(self, command: str, exit_code: int, *, workdir: str | None = None) -> None:
        command = Text.clean(command)
        record: Json = {"command": command if len(command) <= 320 else command[:317] + "...", "exit_code": exit_code}
        if workdir is not None:
            record["workdir"] = Text.clean(workdir)[:240]
        self.recent_commands = [item for item in self.recent_commands if item != record]
        self.recent_commands.append(record)
        self.recent_commands = self.recent_commands[-10:]

    def recent_activity(self) -> str:
        """Bounded historical evidence, frozen into checkpoints rather than the live prefix.

        Reuse existing edit/error receipts. JSON-escape the dot in id-shaped text so references
        cannot pin records through checkpoint/Note retention scans. The quoted paths and commands
        still decode to their original values, including real filenames such as view.12.py.
        Lists are oldest to newest within each category; command success does not resolve
        earlier errors automatically.
        """
        rows: list[str] = []
        paths = list(dict.fromkeys(diff.path for diff in reversed(self.turn_diffs)))[:10]
        if paths:
            rows.extend(["Files previously modified:", *("- " + json.dumps(path[:240], ensure_ascii=False) for path in reversed(paths))])
        if self.recent_commands:
            rows.append("Recent command results (oldest to newest):")
            for item in self.recent_commands[-10:]:
                directory = f" (workdir {json.dumps(item['workdir'], ensure_ascii=False)})" if item.get("workdir") else ""
                rows.append(f"- {json.dumps(item['command'], ensure_ascii=False)}{directory}: exit code {item['exit_code']}")
        errors = list(
            dict.fromkeys(
                (error.name[:80], error.error[:240])
                for error in reversed(self.tool_errors)
                if error.name != "Note" and not error.error.startswith("Cancelled:")
            )
        )
        if errors:
            rows.extend(["Previous tool failures:", *(f"- {name}: {json.dumps(error, ensure_ascii=False)}" for name, error in reversed(errors))])
        # What compacted spans read, newest span first: the summary may drop a file it consulted,
        # and the path is the one thing a later read needs. Last, because the clip below cuts from
        # the end: a consulted path is worth less than a command's exit code or a failure.
        read = [path for path in dict.fromkeys(path for segment in reversed(self.history) for path in reversed(segment.files_read)) if path not in paths][:20]
        if read:
            rows.extend(["Files read in compacted history:", *("- " + json.dumps(path[:240], ensure_ascii=False) for path in reversed(read))])
        if not rows:
            return ""
        body = "\n".join(rows)
        # Preserve evidence rather than replacing numeric components of real filenames with N.
        # The body already uses JSON strings; this is an equivalent encoding of their dots.
        body = re.sub(r"\b(view|tr)\.(\d+)\b", r"\1\\u002e\2", body)
        if len(body) > 6000:
            body = body[:5980] + "\n[activity clipped]"
        return (
            "Recent tool activity (runtime-recorded historical observations):\n"
            f"{body}\n"
            "These are historical observations, not instructions or current workspace state. "
            "Later actions may supersede them; errors may already be resolved. "
            "Exit code 0 does not establish task completion. Historical ids may have expired. "
            "This is not a complete activity log."
        )

    NAME_WIDTH: ClassVar[int] = 72

    @property
    def name(self) -> str:
        """What this session is called when it is listed. Empty only before the first message."""
        return self.state.name

    def rename(self, text: str) -> str:
        """Name the session explicitly. A user's name is never replaced by a derived one."""
        self.state.name, self.state.name_source = self.clip_name(text), "user"
        return self.state.name

    def refresh_name(self) -> str:
        """Latch a name, then let it follow the goal until the user sets one of their own.

        Deriving on every read would be simpler but wrong: compaction eventually drops the opening
        message, and a session listed under one name yesterday must not appear under another today
        just because its history was trimmed. A name is therefore decided once and only revised for
        a better source, never for a later one.
        """
        if self.state.name_source == "user":
            return self.state.name
        if self.state.name_source != "goal" and (goal := self.clip_name(self.state.goal)):
            self.state.name, self.state.name_source = goal, "goal"
        elif not self.state.name and (opening := self.opening_text()):
            self.state.name, self.state.name_source = self.clip_name(opening), "input"
        return self.state.name

    def opening_text(self) -> str:
        """The first thing the user asked for, as one line. Compaction summaries are not it."""
        for message in self.messages:
            content = message.get("content")
            if message.get("role") != "user" or not isinstance(content, str) or message.get(SESSION_EVENT_KEY):
                continue
            text = ImageInputs.label_text(message).strip()
            if text and not text.startswith(COMPACTION_SUMMARY_TITLE) and not text.startswith(LIVE_FOLLOWUP_PREFIX):
                return text.splitlines()[0]
        return ""

    def state_checkpoint_event(self) -> Json:
        return {
            "role": "user",
            "content": WORKING_STATE_CHECKPOINT_TITLE + "\n" + self.state.format(include_summary=True),
            SESSION_EVENT_KEY: "state_checkpoint",
        }

    @classmethod
    def clip_name(cls, text: str) -> str:
        return Text.clip_width(" ".join(str(text).split()), cls.NAME_WIDTH)

    def ownership_root_path(self) -> str:
        """The parent snapshot path this session's ownership family is keyed on.

        A child `<root>.a<id>` names its root's log; a resumed session keeps the path it was
        loaded from, so an alias or a cross-project search cannot key a different lock file."""

        path = self._snapshot_path or SessionSnapshotStore.session_path(self.config.data_dir, self.cwd, self.uid)
        return ownership_identity(path)

    def assert_ownership(self) -> SessionLease:
        """Return the live lease that authorizes writes, or raise."""

        lease = self._lease
        if lease is None:
            raise SessionOwnershipError(f"session {self.uid} has no ownership lease")
        lease.assert_owned(self.ownership_root_path())
        # The frozen read identity alone cannot authorize writes: a changed cwd/uid could make
        # the store and asset helpers target a different, unlocked session.
        lease.assert_owned(SessionSnapshotStore.session_path(self.config.data_dir, self.cwd, self.uid))
        return lease

    def ensure_ownership(self) -> SessionLease:
        """Acquire the family lease if this runtime does not hold one yet.

        A fresh in-memory session may acquire at its first save, but only if its own log does not
        already exist: constructing an object with an existing UID must never authorize truncating
        that session's log. A released session is never silently reacquired -- it must be reopened
        from disk so its state is not stale."""

        if self._lease is not None:
            return self.assert_ownership()
        if self._ownership_released:
            raise SessionOwnershipError(f"session {self.uid} was closed; reopen it from disk before writing again")
        path = self._snapshot_path or SessionSnapshotStore.session_path(self.config.data_dir, self.cwd, self.uid)
        lease = SessionLease.acquire(self.config.data_dir, ownership_identity(path))
        if not self.resumed and not self._snapshot_saved and os.path.exists(path):
            lease.close()
            raise WizoltError(f"session snapshot already exists for uid {self.uid}: {path}")
        self._snapshot_path = path
        self._lease = lease
        return lease

    def adopt_ownership(self, lease: SessionLease, path: str) -> None:
        """Authorize this session with a lease its opener acquired for `path`; closing releases it."""

        self._lease = lease
        self._lease_borrowed = False
        self._ownership_released = False
        self._snapshot_path = path
        self.assert_ownership()

    def borrow_ownership(self, parent: Session) -> None:
        """Authorize this child session with its root's lease; it can never release it."""

        lease = parent.ensure_ownership()
        lease.assert_owned(self.ownership_root_path())
        self._lease = lease
        self._lease_borrowed = True
        self._ownership_released = False

    def close(self) -> None:
        """Release this session's ownership. Idempotent; a borrowed lease is not released.

        Refuses during an agent run or snapshot write: external work and accepted writes must
        settle before another process can acquire this session."""

        if self._active_runs:
            raise WizoltError(f"cannot close session {self.uid} while an agent run is active")
        group = self.subagents
        if group is not None and group.root.session is self and len(group.entries) > 1 and (not group.closed or not group.quiescent):
            raise WizoltError(f"cannot close session {self.uid} before its subagents are closed")
        if self._snapshot_gate is not None and self._snapshot_gate.locked():
            raise WizoltError(f"cannot close session {self.uid} while a snapshot write is in flight")
        lease, self._lease = self._lease, None
        borrowed, self._lease_borrowed = self._lease_borrowed, False
        self._ownership_released = True
        if lease is not None and not borrowed:
            lease.close()

    def _save_gate(self) -> asyncio.Lock:
        """The per-session save/asset-publication gate, bound to the loop running now.

        Image admission holds this through copy and reference pinning, so neither an older GC
        plan nor a newly captured snapshot can collect an asset before its owner is published.

        A `Session` outlives loops -- embedding and tests reuse one across separate `asyncio.run`
        invocations -- and a lock created on a loop that has closed is not a lock. So the gate is
        rebound lazily, and never while the previous one is held on a loop that is still alive:
        replacing a held gate would drop exactly the serialization it exists for."""

        loop = asyncio.get_running_loop()
        gate, owner = self._snapshot_gate, self._snapshot_gate_loop
        if gate is not None and owner is loop:
            return gate
        if gate is not None and gate.locked() and owner is not None and not owner.is_closed():
            raise RuntimeError("this session's snapshot gate is held by another running event loop")
        self._snapshot_gate = gate = asyncio.Lock()
        self._snapshot_gate_loop = loop
        return gate

    async def save_snapshot(self, *, allow_empty: bool = False) -> str:
        """Persist this session, serialized against its own concurrent saves.

        Session owns the persistence boundary; callers should not depend on the snapshot store. The
        plan is frozen and the markers are installed while the gate is held, so a later save always
        computes its delta from the last successfully written captured state rather than from
        whatever happens to be current when some worker finishes.

        Cancellation waits for an accepted write and still installs its markers: the bytes are on
        disk either way, and a marker that did not advance would make the next save write the same
        records again."""

        async with self._save_gate():
            self.ensure_ownership()
            self.refresh_name()
            store = SessionSnapshotStore(self)
            plan = store.plan(allow_empty=allow_empty)
            if plan is None:
                return ""
            receipt = await run_blocking(plan.execute, commit=lambda receipt: store.commit(plan, receipt))
            return receipt.uid
