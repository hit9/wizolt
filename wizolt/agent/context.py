"""wizolt context: model message projection, deduplication, and compaction."""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import Callable, Hashable
from typing import TYPE_CHECKING, ClassVar, TypeVar

from wizolt.agent import compaction, history
from wizolt.agent.hooks import UiHooks
from wizolt.agent.prompts import (
    COMPACTION_SUMMARY_TITLE,
    CURRENT_TURN_CONTEXT_TRIMMED,
    PREVIOUS_CONTEXT_TRIMMED,
    git_attribution_directive,
    language_directive,
    reactions_directive,
)
from wizolt.base import (
    ANTHROPIC_CONTENT_KEY,
    MAX_AGENTS_MD_TOKENS,
    MAX_TOOL_OUTPUT_TOKENS,
    PROVIDER_ECHO_KEYS,
    RESPONSES_OUTPUT_KEY,
    SESSION_EVENT_KEY,
    TOOL_OUTPUT_ASSET_SUFFIX,
    Json,
    ModelError,
    Text,
    ToolCall,
    run_blocking,
)
from wizolt.image import IMAGE_REFS_KEY, IMAGE_TEXT_ONLY_KEY, TOOL_IMAGE_OBSERVATION_KEY, ImageInputs
from wizolt.session import HistorySegment, Session, local_timestamp
from wizolt.skill.listing import SkillListing
from wizolt.source import TextBlock
from wizolt.tools import Tool

if TYPE_CHECKING:
    from wizolt.model import ModelClient

_IdentityT = TypeVar("_IdentityT", bound=Hashable)


def setting_directives(session: Session) -> list[tuple[str, str]]:
    """The fixed blocks settings append to the system text, in sent order, each with the setting
    that controls it. Stable text that depends only on the value, so the cacheable system prefix
    is unchanged; host-owned, so a plugin replacing the system text never drops one."""
    settings = session.settings
    directives = (
        ("runtime.language", language_directive(settings.language)),
        ("runtime.attribution", git_attribution_directive(settings.attribution)),
        # Only the main agent talks to the user; a subagent's messages come from its parent.
        ("runtime.reactions", reactions_directive(settings.reactions and not session.agent_parent)),
    )
    return [(setting, text) for setting, text in directives if text]


class ContextManager:
    """Project session state into one request's messages and compact it to fit the budget.

    Request projection is derived at the send boundary and never stored: replay transforms must not
    write back into history. Compaction is the deliberate persisted exception. When the projected
    request exceeds its budget, older messages are captured in retained history and replaced by one
    summary checkpoint. Layer order exists for prompt-cache stability — version-stable system and
    tools, then session-stable environment/capability context, then the append-only conversation and
    active turn. Mutable working state is written as tool history or compaction checkpoints; inserting
    a rebuilt block into the conversation prefix would invalidate later cache reuse.

    Request-local transforms belong here rather than in stored messages: repeated MCP schemas and
    skill loads collapse to a pointer at the first copy, re-promoted when compaction removes it.

    The budget is the context limit less the provider's output reserve and a safety margin, measured
    against the payload that actually crosses the wire. Over the compaction line -- the budget, or a
    lowered [compaction].threshold fraction of it -- compacts prior history first, and the current
    turn only if still over budget.
    """

    # How many evicted spans stay exported. Every compaction adds one and nothing removed them, so a
    # long session carried every span it ever evicted -- each holding a bounded excerpt -- in memory
    # and in the segment list rewritten into later snapshot deltas. The newest spans are the ones
    # `history.N.md` files still exist for; the oldest describe work that is long done. Same bound as
    # tool records, smaller because a segment is a whole conversation span rather than one tool result.
    MAX_HISTORY_SEGMENTS: ClassVar[int] = 50
    MCP_DESCRIBE_BLOCK: ClassVar[re.Pattern] = re.compile(r"<MCPDescribe server=(\".*?\") tool=(\".*?\")>.*?</MCPDescribe>", re.DOTALL)
    SKILL_BLOCK: ClassVar[re.Pattern] = re.compile(r"<Skill name=(\".*?\")[^\n]*>.*?</Skill>", re.DOTALL)
    TOOL_RECORD_KEY: ClassVar[re.Pattern] = re.compile(r"\btr\.\d+\b")
    SEGMENT_KEY: ClassVar[re.Pattern] = re.compile(r"seg\.(\d+)")
    SOURCE_VIEW_KEY: ClassVar[re.Pattern] = re.compile(r"\bview\.\d+\b")

    def __init__(self, session: Session, model: ModelClient | None = None):
        self.session = session
        self.model = model
        # (plain header, composed prefix) of the last composed turn request; see sent_header.
        self.composed_header: tuple[list[Json], list[Json]] | None = None
        # Automatic compaction runs inside request projection, below the UI layer. The on_compaction
        # field of this manager's hooks lets orchestration expose that real phase without making
        # context depend on a renderer. False is emitted in a finally block, including model
        # failures that fall back to trimming.
        self.hooks = UiHooks()
        self.background_history = compaction.BackgroundHistory()
        # Message count per scope ("history"/"turn") at the last automatic compaction decision. See
        # _auto_compaction_allowed: this is what stops a compaction loop.
        self._auto_compacted_at: dict[str, int] = {}

    def model_header(self, base_system: str) -> list[Json]:
        """Everything ahead of the conversation: system, environment, instructions, skills, MCP tools.

        Factored out because it is exactly the span a provider caches, and the compaction request
        reuses it verbatim so its summary rides the same prefix the turn just paid for."""
        return self.render_header(self.header_parts(base_system))

    def header_parts(self, base_system: str) -> list[tuple[str, str]]:
        """(name, text) for each present part, in request order: the producers, not a parse of
        rendered text. ``system`` excludes the host-owned directives."""
        parts = [("system", base_system.strip()), ("environment", "--- Environment ---\n" + (self.environment() or "(empty)"))]
        for name, context in (("instructions", self.instructions_context()), ("skills", self.skills_context()), ("mcp", self.mcp_tools_context())):
            if context:
                parts.append((name, context))
        return parts

    EDITABLE_PARTS: ClassVar[frozenset[str]] = frozenset({"system", "instructions"})
    CONVERSATION_VIEW: ClassVar[tuple[int, int]] = (40, 2000)  # Messages shown, characters each.

    def conversation_view(self, conversation: list[Json]) -> str:
        """A bounded, read-only view for composing plugins. It is a view: nothing here is sent."""
        limit, width = self.CONVERSATION_VIEW
        rows = [f"({len(conversation) - limit} earlier messages are not shown in this view)"] if len(conversation) > limit else []
        for message in conversation[-limit:]:
            text = ImageInputs.label_text(message)
            rows.append(f"{message.get('role')}: {text if len(text) <= width else text[:width] + '…'}")
        return "\n".join(rows)

    async def compose(self, plugins: object, base_system: str, messages: list[Json], tools: list[Json] | None) -> list[Json]:
        """``context.compose`` over one prepared turn request. Durable messages never change.

        Editable: the system instructions (the language, attribution and reactions directives
        stay host-owned) and the project/user instructions. Environment, skills, MCP and the
        conversation are read-only. Plugins add their own ``plugin:<name>:<id>`` blocks, which
        the host places after the header, before the conversation, in interception order.
        """
        interception = getattr(plugins, "interception", None)
        if interception is None or not interception.would_match("context.compose", purpose="turn"):
            self.composed_header = None  # This request sends the plain header.
            return messages
        from wizolt.plugins.rules import adapter_rules
        from wizolt.sdk import operations
        from wizolt.sdk.operations import Block, Blocks

        parts = self.header_parts(base_system)
        conversation = messages[len(parts) :]
        value = Blocks(
            (*(Block(name, text, name in self.EDITABLE_PARTS) for name, text in parts), Block("conversation", self.conversation_view(conversation))), "turn"
        )

        async def accept(composed: operations.Value) -> operations.Value:
            return composed

        transition, result_check = adapter_rules(value, plugins.interception_order.ordered)  # type: ignore[attr-defined]
        result = await interception.run("context.compose", value, accept, transition=transition, result_check=result_check)  # type: ignore[attr-defined]
        assert isinstance(result, Blocks)
        texts = {block.id: block.text for block in result.blocks}
        header = self.render_header([(name, texts[name]) for name, _ in parts])
        added = [{"role": "user", "content": block.text} for block in result.blocks if block.id.startswith("plugin:") and block.text]
        composed = Text.value([*header, *added, *conversation])
        tokens = self.request_tokens(composed, tools)
        # Request diagnostics: which blocks changed and what the prefix now costs. A changed
        # prefix genuinely costs provider cache reuse; this is where a user can see why.
        from wizolt.session.types import OperationReceipt

        original = dict(parts)
        changes = {
            "changed": [name for name, _ in parts if texts[name] != original[name]],
            "added": [block.id for block in result.blocks if block.id.startswith("plugin:")],
            "tokens": tokens,
        }
        self.session.record_operation(
            OperationReceipt(
                uuid.uuid4().hex,
                "context.compose",
                "turn",
                OperationReceipt.clip({"tokens": self.request_tokens(messages, tools)}),
                OperationReceipt.clip(changes),
                core="completed",
                delivered=True,
            )
        )
        if self.calibrated(tokens) >= self.request_token_budget():
            raise ModelError("Plugin context composition does not fit the context budget")
        self.update_percent(composed, tools, tokens=tokens)  # The status bar shows what is sent.
        # What this request sent ahead of the conversation, keyed by the plain header it replaced:
        # an inline compaction request re-sends exactly these bytes, so it still hits the cache.
        self.composed_header = (Text.value(messages[: len(parts)]), composed[: len(composed) - len(conversation)])
        return composed

    def sent_header(self, header: list[Json]) -> list[Json]:
        """The prefix the last turn request sent for this plain header: composed when a plugin
        composed it, else the header itself. A changed header means a different request."""
        if self.composed_header is not None and self.composed_header[0] == header:
            return self.composed_header[1]
        return header

    def render_header(self, parts: list[tuple[str, str]]) -> list[Json]:
        content = parts[0][1]
        for _, directive in setting_directives(self.session):
            content += "\n\n" + directive
        return [{"role": "system", "content": content}, *({"role": "user", "content": text} for _, text in parts[1:])]

    def model_messages(self, base_system: str, turn_messages: list[Json] | None = None) -> list[Json]:
        messages = self.model_header(base_system)
        conversation = [*self.session.messages, *(turn_messages or [])]
        messages.extend(self.dedup_skill_loads(self.dedup_mcp_describes(conversation)))
        return Text.value(messages)

    def dedup_mcp_describes(self, messages: list[Json]) -> list[Json]:
        """Point repeats at the first full description, promoting the next after compaction."""
        return self._dedup_tool_blocks(
            messages,
            self.MCP_DESCRIBE_BLOCK,
            lambda match: (str(json.loads(match.group(1))), str(json.loads(match.group(2)))),
            lambda identity, key: f"(repeat describe of {identity[0]}.{identity[1]}; schema shown earlier at {key}, unchanged)",
        )

    def dedup_skill_loads(self, messages: list[Json]) -> list[Json]:
        return self._dedup_tool_blocks(
            messages,
            self.SKILL_BLOCK,
            # The whole block is the identity: other args, or fresh `!`command`` output, is a new load.
            lambda match: (str(json.loads(match.group(1))), match.group(0)),
            lambda identity, key: f"(repeat load of skill {identity[0]}; instructions shown earlier at {key}, unchanged)",
        )

    @staticmethod
    def _dedup_tool_blocks(
        messages: list[Json],
        block: re.Pattern,
        identity_from: Callable[[re.Match[str]], _IdentityT],
        marker_for: Callable[[_IdentityT, str], str],
    ) -> list[Json]:
        seen: dict[_IdentityT, str] = {}
        result: list[Json] = []
        for message in messages:
            content = message.get("content")
            if message.get("role") != "tool" or not isinstance(content, str):
                result.append(message)
                continue
            match = block.search(content)
            if match is None:
                result.append(message)
                continue
            try:
                identity = identity_from(match)
            except (json.JSONDecodeError, ValueError):
                result.append(message)
                continue
            first_key = seen.get(identity)
            if first_key is None:
                key = ContextManager.TOOL_RECORD_KEY.search(content)
                seen[identity] = key.group(0) if key else "above"
                result.append(message)
                continue
            marker = marker_for(identity, first_key)
            result.append({**message, "content": block.sub(lambda _, marker=marker: marker, content)})
        return result

    def mcp_tools_context(self) -> str:
        return self.session.mcp.render_tools_index() if self.session.mcp else ""

    def skills_context(self) -> str:
        return SkillListing.of(self.session, self.session.skills).index if self.session.skills else ""

    def request_token_budget(self) -> int:
        return self.session.request_token_budget()

    def auto_compaction_limit(self) -> int:
        """The estimate an automatic history pass runs at. The budget is the default line -- it
        already sits under the model's context window by the output reserve and the safety margin
        -- and a lowered `[compaction].threshold` moves it earlier for rate limits that count the
        full prompt. The budget stays the hard line: the current turn compacts only when the
        request would not fit, whatever the threshold."""
        return int(self.request_token_budget() * self.session.config.compaction_threshold)

    def request_tokens(self, messages: list[Json], tools: list[Json] | None = None) -> int:
        if self.model is not None:
            return self.model.estimated_request_tokens(messages, tools)
        return self.estimated_tokens(messages) + (self.estimated_tokens(tools) if tools else 0)

    def calibrated(self, tokens: int) -> int:
        """A raw wire estimate read through the session's reported-to-estimated factor."""
        return round(tokens * self.session.estimate_factor())

    def update_percent(self, messages: list[Json], tools: list[Json] | None = None, *, tokens: int | None = None) -> int:
        # context_tokens stays the raw estimate: it is the anchor the next reported pair calibrates
        # against. Only the displayed percent wears the factor.
        self.session.state.context_tokens = self.request_tokens(messages, tools) if tokens is None else tokens
        self.session.state.context_percent = min(100, self.calibrated(self.session.state.context_tokens) * 100 // self.request_token_budget())
        return self.session.state.context_percent

    def update_current_tokens(self, base_system: str) -> int:
        messages = self.model_messages(base_system, self.session._active_turn_messages)
        tools = Tool.resolved_schemas(self.session)
        tokens = self.request_tokens(messages, tools)
        self.session.state.context_tokens = tokens
        self.session.state.context_percent = min(100, self.calibrated(tokens) * 100 // self.request_token_budget())
        # The context changed outside a request -- `/compact`, a resume -- so the parts plugins read
        # (`Context.window.parts`) change with it here, not only at the next request; otherwise a
        # meter shows the evicted conversation beside the new total until the user sends again.
        plugins = self.session.plugins
        if plugins is not None and plugins.entries:
            plugins.context_parts = tuple(self.breakdown(base_system))
        return tokens

    def breakdown(self, base_system: str) -> list[tuple[str, int]]:
        """The next request's parts in request order, each the local estimate read through the
        session's reported-to-estimated factor.

        The parts are disjoint, so they add up to their own total -- an approximation of what the
        provider will count, not the raw wire estimate (which adds framing) nor a provider count."""

        def text(content: str) -> int:
            return self.estimated_tokens([{"role": "user", "content": content}]) if content else 0

        conversation = [*self.session.messages, *self.session._active_turn_messages]
        # The compaction checkpoint -- kept summaries, working state, activity -- is what `/compact`
        # leaves behind and cannot shrink again, so it is its own part rather than conversation
        # that looks as if compacting barely freed anything.
        checkpoints = [message for message in conversation if self.is_compaction_summary(message)]
        conversation = [message for message in conversation if not self.is_compaction_summary(message)]
        # Named for what a user configures: the instruction files are "AGENTS.md", and what connected
        # MCP servers add to the prefix (their tools and resources index) is "mcp servers". Listed
        # in the context layout's order: the tool block leads the cached prefix with the system
        # prompt, then the header in header_parts order, then the conversation split by what it
        # actually carries.
        parts = [
            ("system tools", self.estimated_tokens(Tool.resolved_schemas(self.session))),
            ("system prompt", self.estimated_tokens(self.model_header(base_system)[:2])),
            ("AGENTS.md", text(self.instructions_context())),
            ("skills", text(self.skills_context())),
            ("mcp servers", text(self.mcp_tools_context())),
            ("summary", self.estimated_tokens(checkpoints) if checkpoints else 0),
            *self.conversation_parts(self.dedup_skill_loads(self.dedup_mcp_describes(conversation))),
        ]
        factor = self.session.estimate_factor()
        return [(name, round(tokens * factor)) for name, tokens in parts]

    def conversation_parts(self, conversation: list[Json]) -> list[tuple[str, int]]:
        """The conversation split by what each message carries, in first-appearance order: user
        text, assistant text, tool calls, readable reasoning and tool results, then images once
        for the whole conversation. The groups are disjoint and use the same text estimator as
        `estimated_tokens`, so together they estimate what one `messages` part used to."""
        groups: dict[str, list[Json]] = {}
        for message in conversation:
            role = str(message.get("role") or "")
            if role == "assistant":
                # Provider echoes are transport state: only their readable reasoning is estimated,
                # as its own group, so the assistant text never carries it twice.
                rest = {
                    key: value
                    for key, value in message.items()
                    if key not in ("tool_calls", *PROVIDER_ECHO_KEYS, IMAGE_REFS_KEY, IMAGE_TEXT_ONLY_KEY, TOOL_IMAGE_OBSERVATION_KEY, SESSION_EVENT_KEY)
                }
                if any(value for key, value in rest.items() if key != "role"):
                    groups.setdefault("assistant", []).append(rest)
                if calls := message.get("tool_calls"):
                    groups.setdefault("tool calls", []).append({"tool_calls": calls})
                if readable := self._readable_provider_context(message):
                    groups.setdefault("reasoning", []).append({"content": readable})
            elif role == "tool":
                groups.setdefault("tool out", []).append(message)
            else:
                groups.setdefault("user", []).append(message)
        parts = [(name, self._payload_text_tokens(messages)) for name, messages in groups.items()]
        if images := self.session.images.estimated_tokens(conversation):
            parts.append(("images", images))
        return parts

    async def prepare_messages(
        self, model: ModelClient, base_system: str, turn_messages: list[Json] | None = None, tools: list[Json] | None = None
    ) -> list[Json]:
        messages = self.model_messages(base_system, turn_messages)
        compactor = compaction.Compactor(self, model)
        budget = self.request_token_budget()
        raw = self.request_tokens(messages, tools)
        # A compaction the model asked for by hand runs whatever the estimate says: it answers
        # knowledge that this conversation's bulk is spent, not a threshold. The flag is spent
        # here, so one request cannot repeat a pass, and a refused or empty pass does not linger.
        manual = self.session.context_compact_requested
        self.session.context_compact_requested = False
        limit = self.auto_compaction_limit()
        overdue = self._overdue_by_usage()
        start = limit * 0.8 <= self.calibrated(raw) < limit and not overdue and not manual
        if self.background_history.prepare(compactor, turn_messages, start=start, manual=manual):
            messages = self.model_messages(base_system, turn_messages)
            raw = self.request_tokens(messages, tools)
            overdue = False
        if self.calibrated(raw) < limit and not overdue and not manual:
            self.update_percent(messages, tools, tokens=raw)
            return messages
        await self.background_history.cancel()
        attempted = compacted_any = False
        if manual or self._auto_compaction_allowed("history", self.session.messages):
            attempted = True
            recent = None
            compacted, keep = compactor.parts()
            if not compacted:
                recent = compactor.COMPACT_MINIMUM_RECENT
                compacted, keep = compactor.parts(recent)
            if await compactor.run(compacted, keep, PREVIOUS_CONTEXT_TRIMMED, tool_messages=turn_messages, recent=recent):
                compacted_any = True
                messages = self.model_messages(base_system, turn_messages)
                raw = self.request_tokens(messages, tools)
            self._auto_compacted_at["history"] = len(self.session.messages)
        if turn_messages is not None and self.calibrated(raw) >= budget and self._auto_compaction_allowed("turn", turn_messages):
            attempted = True
            recent = None
            compacted, keep = compactor.turn_parts(turn_messages)
            if not compacted:
                recent = compactor.COMPACT_MINIMUM_RECENT
                compacted, keep = compactor.turn_parts(turn_messages, recent)
            if await compactor.run(compacted, keep, CURRENT_TURN_CONTEXT_TRIMMED, turn_messages=turn_messages, recent=recent):
                compacted_any = True
                messages = self.model_messages(base_system, turn_messages)
                raw = self.request_tokens(messages, tools)
            self._auto_compacted_at["turn"] = len(turn_messages)
        # Only a real dead end is worth a word: a pass ran, freed nothing, and the request is still
        # over budget. Reporting per pass would fire on every ordinary turn, where the history pass
        # does the work and the short current turn has nothing to give. `attempted` keeps it to one
        # report -- once both scopes are marked, later requests skip the passes and stay quiet.
        if attempted:
            # Every pass awaited a summary request, so the request built before the last one may
            # predate a header change (an MCP server connecting, a skills scan finishing). Rebuild
            # once at the end: callers such as compose split the header from the conversation by
            # the header's current parts, so a stale projection drops its first message.
            messages = self.model_messages(base_system, turn_messages)
            raw = self.request_tokens(messages, tools)
        if attempted and not compacted_any and self.calibrated(raw) >= budget:
            self._report_incompressible()
        self.update_percent(messages, tools, tokens=raw)
        return messages

    def _auto_compaction_allowed(self, scope: str, messages: list[Json]) -> bool:
        """Whether an automatic pass over `scope` may run, given it already ran at some message count.

        Compaction shrinks history but cannot always get under budget -- a single huge tool result
        is not splittable at all -- so "still over budget" is not by itself a reason to compact
        again. Deciding twice on the same messages is the runaway compaction this has regressed into
        before. Any change in the count (growth, or the shrink compaction itself caused) buys exactly
        one more attempt, which also keeps a fresh, shorter turn from inheriting the previous turn's
        mark. The count is what an attempt is spent on, so a failed attempt is spent too and the
        report below cannot repeat on every request.
        """
        return self._auto_compacted_at.get(scope) != len(messages)

    def _report_incompressible(self) -> None:
        """Say that the request is going out over budget. Nothing here can fix it: what is left is
        the latest exchange, which compaction may never drop -- so say so instead of silently
        sending a request the provider is likely to reject."""
        if self.hooks.on_compaction is not None:
            self.hooks.on_compaction(False, "context is over budget and nothing is left to compact: the latest exchange alone exceeds it")

    def _overdue_by_usage(self) -> bool:
        """The last completed request filled ~99% of its budget, so the next one compacts even if the
        estimate still fits. The estimate is the primary trigger; this is the last line of defense
        when it is off, at the cost of possibly compacting a smaller follow-up."""
        usage = self.session.usage
        return usage.last_prompt_budget > 0 and usage.last_prompt_tokens * 100 >= usage.last_prompt_budget * 99

    def environment(self) -> str:
        info = self.session.system_info
        assert info is not None
        rows = [
            f"- cwd: {info.cwd}",
            f"- session_started_at: {self.session.created_at}",
            # Tell the model which executables it may drive through Bash.
            "- detected_commands (available via Bash): " + (", ".join(info.commands) or "(none)"),
            f"- os: {info.os}",
            f"- arch: {info.arch}",
            f"- shell_timeout: {self.session.settings.shell_timeout}s",
        ]
        if not self.session.ask_available:
            rows.append("- No interactive forms. If clarification is necessary, ask in your reply and wait for the next message.")
        if info.agents_md_global_path:
            loaded = "yes" if self.session.settings.agents_md and info.agents_md_global_display else "no"
            rows.append(
                f"- wizolt_global_agents_md: {info.agents_md_global_path} "
                f"(cross-session user rules; write here when asked to save a global Wizolt rule; "
                f"auto-injected in this session: {loaded}; @agents.md: can cite current file text)"
            )
        if (entry := self.session.config.vision_provider) and (not self.session.tool_names or "ViewImage" in self.session.tool_names):
            provider = self.session.config.providers[entry]
            rows.append(f"- vision: {entry}/{provider.model or '(empty)'} (available as image fallback)")
        return "\n".join(rows)

    def instructions_context(self) -> str:
        """The user's instruction files as one fixed prefix message of their own: the user's file
        first, then the project's, each under a header naming its level and the file it came from
        (`user · ~/.wizolt/AGENTS.md`, `project · ../AGENTS.md`), so a clipped block and a Read
        point at the same file.

        One shared cap: each source is reserved an equal share, then unused room goes to the other.
        A source that still does not fit is clipped head/tail with a marker naming its path. The
        message stays fixed for the session -- a new session picks up edits."""

        if not self.session.settings.agents_md:
            return ""
        info = self.session.system_info
        assert info is not None
        # Each block names its own level and file, so "which one said this" is readable instead of
        # inferred from the path shape: `user` is the data dir's cross-session file, `project` the
        # files SystemInfo.detect found from the repository root down to the session's cwd, root
        # first so the nearest reads last (paths relative to cwd, as /status and Read name them).
        global_label = f"user · {info.agents_md_global_display}" if info.agents_md_global_display else ""
        blocks = [(global_label, info.agents_md_global), *((f"project · {file.display}", file.content) for file in info.agents_md_project)]
        blocks = [(label, content) for label, content in blocks if label and content]
        rows: list[str] = []

        def tokens(value: str) -> int:
            return (len(value.encode("utf-8")) + 3) // 4

        totals = [tokens(content) for _, content in blocks]
        budgets = [min(total, MAX_AGENTS_MD_TOKENS // len(blocks)) for total in totals] if blocks else []
        for index, total in enumerate(totals):
            budgets[index] += min(MAX_AGENTS_MD_TOKENS - sum(budgets), total - budgets[index])
        for (label, content), budget in zip(blocks, budgets, strict=True):
            total = tokens(content)
            if total > budget:

                def marker_of(omitted: int, label: str = label) -> str:
                    return f"... ({label} truncated to fit the prefix; approximately {omitted} tokens omitted) ..."

                limit = budget * 4 - len(marker_of(total).encode("utf-8")) - 2  # newlines around the marker
                if limit <= 0:
                    content = marker_of(total).encode("utf-8")[: budget * 4].decode("utf-8", errors="ignore")
                else:
                    head_limit = max(1, limit * 2 // 5)
                    encoded = content.encode("utf-8")
                    head = encoded[:head_limit].decode("utf-8", errors="ignore")
                    tail = encoded[-max(1, limit - head_limit) :].decode("utf-8", errors="ignore")
                    omitted = max(0, total - tokens(head) - tokens(tail))
                    content = "\n".join(part for part in (head.rstrip(), marker_of(omitted), tail.lstrip()) if part)
            rows.append(f"--- AGENTS.md ({label}) ---\n{content.strip()}")
        return "\n\n".join(rows)

    def messages_text(self, messages: list[Json]) -> str:
        return "\n\n".join(f"{message.get('role', 'message')}:\n{ImageInputs.label_text(message)}" for message in messages) or "(empty)"

    def history_title(self, messages: list[Json]) -> str:
        """Deterministic fallback name: the first plain user message of the span. Used when the
        compactor named nothing — a summarizer failure trimming the span without a model reply, or
        a reply with no usable title."""
        for message in messages:
            if (
                message.get("role") == "user"
                and not message.get(SESSION_EVENT_KEY)
                and not str(message.get("content") or "").startswith(COMPACTION_SUMMARY_TITLE)
                and not ImageInputs.is_tool_observation(message)
            ):
                return Tool.compact(str(message.get("content") or ""), 80)
        return Tool.compact(self.messages_text(messages[:1]), 80) or "compacted context"

    def next_segment_key(self) -> str:
        """The next `seg.N`, counting from the highest key ever issued rather than the list length.

        Dropping the oldest segments shortens the list, so a length-derived key would hand a number
        the model has already seen to different content — and `history.7.md` would then hold a
        different span than the one that key ever named."""
        numbers = [int(match.group(1)) for segment in self.session.history if (match := self.SEGMENT_KEY.fullmatch(segment.key))]
        return f"seg.{max(numbers, default=len(self.session.history)) + 1}"

    def store_history_segment(self, compacted: list[Json], *, scope: str, trigger: str, fallback: bool, model: str = "") -> HistorySegment:
        key = self.next_segment_key()
        text = self.bound_output(self.messages_text(compacted))
        segment = HistorySegment(
            key=key,
            title=self.history_title(compacted),
            text=text,
            created_at=local_timestamp(),
            scope=scope,
            trigger=trigger,
            fallback=fallback,
            messages=len(compacted),
            model=model,
            files_read=self.files_read(compacted),
        )
        self.session.history.append(segment)
        del self.session.history[: -self.MAX_HISTORY_SEGMENTS]  # newest kept; a shorter list is left alone
        return segment

    # Paths one segment records; a span that read more keeps the ones it read last.
    MAX_FILES_READ: ClassVar[int] = 20

    @classmethod
    def files_read(cls, messages: list[Json]) -> list[str]:
        """The paths the span's Read calls named and no Edit in it changed, first read first.

        Edited paths are left out: the checkpoint lists modified files on its own, and a file the
        span changed is not one it merely consulted."""
        read: list[str] = []
        edited: set[str] = set()
        for message in messages:
            for raw in message.get("tool_calls") or [] if message.get("role") == "assistant" else []:
                function = raw.get("function") if isinstance(raw, dict) else None
                if not isinstance(function, dict) or function.get("name") not in ("Read", "Edit"):
                    continue
                arguments = function.get("arguments")
                try:
                    payload = json.loads(arguments, strict=False) if isinstance(arguments, str) else arguments
                except json.JSONDecodeError:
                    continue
                if not isinstance(payload, dict):
                    continue
                paths = ToolCall("", function["name"], [payload], payload=payload).paths()
                if function["name"] == "Edit":
                    edited.update(paths)
                else:
                    read.extend(path for path in paths if path not in read)
        return [path for path in read if path not in edited][-cls.MAX_FILES_READ :]

    def _summary_block(self) -> list[Json]:
        """One durable checkpoint containing everything needed after the compacted prefix.

        This is the rebuild half of compaction, and it does not read the cache: it replaces the
        head of the conversation, so the next request misses on everything past the header
        whatever this block says. Two consequences, both load-bearing (design/DESIGN.md, "Compaction
        reads the cache; the rebuild does not"):

        Adding to this block is close to free -- the write it joins is a miss either way, and
        every later turn reads it back warm. Changing it afterwards is not free at all: a
        checkpoint that has to be corrected rewrites the head and starts another cache epoch, the
        whole body at full price for one line. So nothing mutable belongs here. The working state
        below is a snapshot that says it is one; the live values reach the model through `Note`
        calls, which append instead of rewriting."""
        rows = [
            COMPACTION_SUMMARY_TITLE,
            "Summary:",
            self.session.state.summary or "(empty)",
            "",
            # Says it is a snapshot, because it is: it freezes here and every later Note call
            # makes it older. Rewriting it to stay current is the one thing this block may not do.
            "Working state (at this compaction; a later Note call supersedes it):",
            self.session.state.format(),
        ]
        if activity := self.session.recent_activity():
            rows.extend(("", activity))
        # Every earlier compaction's line leaves context with the checkpoint this one replaces, so the
        # index is named again whenever it exists -- even when this compaction exported nothing.
        # Built here, at the rebuild, and never again (see `Session.compacted_history_line`).
        if line := self.session.compacted_history_line():
            rows.extend(("", line))
        return [{"role": "user", "content": "\n".join(rows), SESSION_EVENT_KEY: "compaction_checkpoint"}]

    def apply_compaction(
        self,
        data: Json | None,
        keep: list[Json],
        tool_messages: list[Json] | None = None,
        *,
        turn_messages: list[Json] | None = None,
        fallback_note: str = "",
        compacted: list[Json] | None = None,
        trigger: str = "auto",
        model: str = "",
        title: str = "",
    ) -> None:
        self.session.state.compaction_count += 1
        self.session.advance_context_epoch()
        # What this compaction was: the turn scope is the only caller that rewrites `turn_messages`,
        # and no summary data means the model call failed and `keep` is all that survives. Recorded
        # on the segment so `/compact log` can say which evictions were lossier than the rest.
        segment = (
            self.store_history_segment(
                compacted,
                scope="turn" if turn_messages is not None else "history",
                trigger=trigger,
                fallback=data is None,
                model=model,
            )
            if compacted
            else None
        )
        if segment is not None:
            # The compactor's own name for the span replaces the deterministic one, which was only
            # ever the first user message of the window and says little once a span starts
            # mid-work. The compactor computes the name (flattened and bounded) and passes it in;
            # empty falls back to the deterministic name.
            segment.title = title or segment.title
        state = self.session.state
        if data is not None:
            # Labelled with the span it covers, so the checkpoint maps each kept summary to the
            # `history.N.md` that holds the span word for word.
            state.apply_summary(data, label=f"{segment.key}: {segment.title}" if segment is not None else "")
        if fallback_note:
            # A trim the summarizer never saw is its own entry, so no kept summary is rewritten.
            state.summaries = [*state.summaries, fallback_note]
        if segment is not None:
            # This span's own summary, as written -- not every kept summary again, which the
            # checkpoint already carries.
            text = str(data.get("summary") or "").strip() if data is not None else ""
            segment.summary = "\n".join(filter(None, (text, fallback_note)))
        # Exported after the summary request returned and before the checkpoint is built: nothing
        # here can touch the cached prefix of that request, and the checkpoint below names the
        # index only once it exists on disk.
        if segment is not None and compacted:
            history.HistoryArchive(self.session.images.assets_dir()).export(segment, compacted, self.session.history)
        summary_block = self._summary_block()
        if turn_messages is None:
            self.session.messages = summary_block + keep
            prune_context = (self.session.messages if data is not None else [*keep]) + (tool_messages or [])
        else:
            index = self.latest_user_index(keep)
            insert = len(keep) if index is None else index + 1
            turn_messages[:] = keep[:insert] + summary_block + keep[insert:]
            prune_context = [*self.session.messages, *turn_messages]
        self.prune_tool_records(prune_context)
        self.prune_source_views(prune_context)
        # The recorded usage described the pre-compaction payload and no longer reflects what the
        # next request will carry (and a manual /compact ran a compaction request whose own usage
        # just overwrote the last-* fields). Clear them so the overdue guard and the status bar fall
        # back to the local estimate until the next ordinary request reports real usage again.
        # Cumulative totals stay: the compaction request was still billed.
        usage = self.session.usage
        usage.last_prompt_tokens = 0
        usage.last_prompt_budget = 0
        usage.last_cached_prompt_tokens = 0

    def prune_tool_records(self, keep_messages: list[Json]) -> None:
        records = self.session.tool_records
        keep = set(self.TOOL_RECORD_KEY.findall(self.messages_text(keep_messages)))
        self.session.tool_records = [record for record in records if record.key in keep][-400:]
        self.session.tool_results = {record.key: record.output for record in self.session.tool_records}

    def prune_source_views(self, keep_messages: list[Json]) -> int:
        """Drop source views whose ids are no longer named in active model context.

        Retention roots are committed model messages, the active turn, and AgentState text; the
        scan reads message content and assistant tool-call arguments (where Edit names its view),
        plus the live goal/plan/known/check. Transcript-only history is not a root: a view expires
        once it leaves active model context, and Edit then returns `source missing`.
        """
        rows = [ImageInputs.label_text(message) for message in keep_messages]
        for message in keep_messages:
            for raw in message.get("tool_calls") or []:
                function = raw.get("function") if isinstance(raw, dict) else None
                if not isinstance(function, dict):
                    continue
                args = function.get("arguments")
                if isinstance(args, str):
                    rows.append(args)
                elif args is not None:
                    rows.append(json.dumps(args, ensure_ascii=False))
        rows.append(self.session.state.format(include_summary=True))
        referenced = set(self.SOURCE_VIEW_KEY.findall("\n".join(rows)))
        return self.session.prune_source_views(referenced)

    def latest_user_index(self, messages: list[Json]) -> int | None:
        for index in range(len(messages) - 1, -1, -1):
            if (
                messages[index].get("role") == "user"
                and not messages[index].get(SESSION_EVENT_KEY)
                and not self.is_compaction_summary(messages[index])
                and not ImageInputs.is_tool_observation(messages[index])
            ):
                return index
        return None

    def is_compaction_summary(self, message: Json) -> bool:
        return message.get("role") == "user" and str(message.get("content") or "").startswith(COMPACTION_SUMMARY_TITLE)

    def requires_artifact(self, text: str, budget: int | None = None) -> bool:
        """True when bounding `text` would omit a middle, so a retained key deserves an artifact."""

        return self.estimated_text_tokens(text) > (budget or MAX_TOOL_OUTPUT_TOKENS)

    def bound_output(self, text: str, *, path: str = "", budget: int | None = None) -> str:
        """The model-facing form of a long tool result: a head, a tail, and the omission marker
        between them, which names `path` when the full text was written there. `budget` is the
        inline token share, a tool's own when it has one; by default the shared cap."""
        budget = budget or MAX_TOOL_OUTPUT_TOKENS
        estimated = self.estimated_text_tokens(text)
        if estimated <= budget:
            return text
        limit = budget * 4
        head_limit = max(1, limit * 2 // 5)
        tail_limit = max(1, limit - head_limit)
        head = self.head_excerpt(text, head_limit)
        tail = self.tail_excerpt(text, tail_limit)
        omitted_tokens = max(0, estimated - self.estimated_text_tokens(head) - self.estimated_text_tokens(tail))
        return TextBlock(head, tail, estimated, omitted_tokens, budget, path).render()

    async def materialize_output(self, key: str, text: str) -> str:
        """Write the full tool output next to the truncated marker as a navigable artifact.

        Derived cache only: session.tool_results and the jsonl stay the source of truth. The write
        runs on the executor; failures are swallowed so a read-only or full disk cannot break
        truncation itself, and an empty return leaves the marker without a `file=` attribute.
        """

        return await run_blocking(lambda: self._materialize_output_sync(key, text))

    def _materialize_output_sync(self, key: str, text: str) -> str:
        try:
            directory = self.session.images.assets_dir()
            path = os.path.join(directory, key + TOOL_OUTPUT_ASSET_SUFFIX)
            os.makedirs(directory, exist_ok=True)
            with open(path, "w", encoding="utf-8") as file:
                file.write(text)
            return path
        except OSError:
            return ""

    # Snapping an excerpt to a line boundary may only cost this fraction of the budget. A payload
    # whose lines are longer than the budget -- one-line JSON is the common case, and exactly what
    # an MCP server returns -- would otherwise snap away nearly everything it was asked to keep.
    EXCERPT_SNAP_FLOOR = 0.5

    @classmethod
    def head_excerpt(cls, text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        window = text[:limit]
        snapped = window.rsplit("\n", 1)[0]
        return snapped if len(snapped) >= limit * cls.EXCERPT_SNAP_FLOOR else window

    @classmethod
    def tail_excerpt(cls, text: str, limit: int) -> str:
        if len(text) <= limit:
            return text
        window = text[-limit:]
        snapped = window.split("\n", 1)[-1]
        return snapped if len(snapped) >= limit * cls.EXCERPT_SNAP_FLOOR else window

    def estimated_tokens(self, messages: list[Json]) -> int:
        return self._payload_text_tokens(messages) + self.session.images.estimated_tokens(messages)

    @staticmethod
    def _readable_provider_context(message: Json) -> list[str]:
        # Normalized assistant fields already contain visible text and tool calls, so provider
        # echoes would double-count them. Preserve only additional readable reasoning; ciphertext
        # and signatures are transport state whose byte length is not a prompt-token estimate.
        readable: list[str] = []
        responses = message.get(RESPONSES_OUTPUT_KEY)
        if isinstance(responses, list):
            for item in responses:
                if not isinstance(item, dict) or item.get("type") != "reasoning":
                    continue
                readable.extend(str(item[key]) for key in ("content", "summary") if item.get(key))
        anthropic = message.get(ANTHROPIC_CONTENT_KEY)
        if isinstance(anthropic, list):
            for block in anthropic:
                if isinstance(block, dict) and block.get("type") in ("thinking", "redacted_thinking") and block.get("thinking"):
                    readable.append(str(block["thinking"]))
        return readable

    def _payload_text_tokens(self, messages: list[Json]) -> int:
        """The text share of `estimated_tokens`: the readable payload, without image estimates."""
        payload: list[Json] = []
        for message in messages:
            estimated = {
                key: value
                for key, value in message.items()
                if key not in (*PROVIDER_ECHO_KEYS, IMAGE_REFS_KEY, IMAGE_TEXT_ONLY_KEY, TOOL_IMAGE_OBSERVATION_KEY, SESSION_EVENT_KEY)
            }
            if readable := self._readable_provider_context(message):
                estimated["_provider_context"] = readable
            payload.append(estimated)
        chars = len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        return (chars + 3) // 4

    @staticmethod
    def estimated_text_tokens(text: str) -> int:
        return (len(text) + 3) // 4
