"""`/status`: one snapshot of the selected agent, shown in tabs inside one frame.

`StatusSnapshot.collect` reads everything at once, so a report never mixes two moments or two
agents. Rendering only lays that snapshot out. Interactively, `StatusView` shows one tab at a time,
Overview first. Printed reports reflow on resize and show just the overview unless full detail is requested.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, ClassVar, NamedTuple

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.layout.dimension import to_dimension
from prompt_toolkit.utils import get_cwidth

from wizolt.base import LogBlock, ModelUsage, Text, TextFragments, TextRows, TurnBox
from wizolt.config import compaction_provider_config
from wizolt.formats import clip
from wizolt.sdk import Panel
from wizolt.ui.cli.modals import picker_height
from wizolt.ui.cli.update import UpdateChecker
from wizolt.ui.render import Theme, UiPrinter, WidthDependent
from wizolt.ui.tui import TUI_MODAL_PENDING, TabbedViewState, TuiApp

if TYPE_CHECKING:
    from wizolt.ui.cli import CommandLoop

DOCS_URL = "https://wizolt.readthedocs.io"
TABS = ("Overview", "Context", "Usage")
# A plan step's marker and theme role; `doing` takes the accent the running agent wears.
STEP_MARKS = {"done": ("✓", "success"), "doing": ("●", "accent"), "blocked": ("✕", "error"), "todo": ("○", "muted")}
KEYS = "h/l tabs · j/k scroll · Esc close"
# The statusbar's context pressure thresholds (`ui.bars.pressure`).
WARNING_PERCENT, ERROR_PERCENT = 70, 90
# Values wear existing theme roles: counts the color numbers have in tool arguments, cache and
# context what the statusbar uses for them, agent states what `/agents` uses.
NUMBER_ROLE = "syntax_number"
STATE_ROLES = {"running": "accent", "waiting for input": "warning", "failed": "error"}  # other states stay muted
UNAVAILABLE = {"none yet", "n/a"}
FRAME_WIDTH = 84
OVERVIEW_METER = 24


class Row(NamedTuple):
    label: str
    value: str


@dataclass(frozen=True)
class Section:
    title: str  # "" when the tab's own name says it
    rows: tuple[Row, ...]
    numeric: bool = False  # right-align the values

    def entries(self) -> Group:
        if not self.numeric:
            return self.title, [Entry(row.label, text(row.value)) for row in self.rows]
        return self.title, [Entry(row.label, [figure(row.value, "status_cache" if "cache" in row.label else NUMBER_ROLE)], True) for row in self.rows]


@dataclass(frozen=True)
class ContextReading:
    """How full the window is, and what the next request is estimated to hold.

    `used`/`budget` are the provider's report of the last request when there is one (`reported`),
    else the session's estimate -- the statusbar's reading. `parts` estimate the next request
    locally, scaled by the learned reported-to-estimate factor; they approximate `used` but are
    not forced to equal it."""

    used: int
    budget: int
    percent: int
    reported: bool
    window: int
    threshold: int
    parts: tuple[tuple[str, int], ...]

    @property
    def level(self) -> str:
        """The statusbar's context color, until the reading nears or passes the threshold."""
        return "error" if self.percent >= ERROR_PERCENT else "warning" if self.percent >= WARNING_PERCENT else "status_context"

    def reading(self) -> TextFragments:
        used = ("" if self.reported else "~") + Text.abbreviate_count(self.used)
        level = Theme.fg(self.level, "bold")
        return [(level, used), words(" / "), figure(Text.abbreviate_count(self.budget)), words(" · "), (level, f"{self.percent}%")]


class Route(NamedTuple):
    """Where requests go, kept in parts so each can wear the statusbar's color for it."""

    provider: str
    model: str
    api: str
    effort: str


class GroupCounts(NamedTuple):
    total: int
    running: int
    waiting: int


@dataclass(frozen=True)
class StatusSnapshot:
    session_name: str
    session_id: str
    agent: str
    state: str
    route: Route
    goal: str
    context: ContextReading
    totals: ModelUsage  # a copy, so the report never sees a later request
    group: GroupCounts | None  # None for an agent working alone
    usage: tuple[Section, ...]
    activity: Section
    configuration: Section
    plugins: tuple[Panel, ...] = ()
    # The agent's own note, as it last wrote it: (status, text) steps, facts it keeps, its check.
    plan: tuple[tuple[str, str], ...] = ()
    known: tuple[str, ...] = ()
    check: str = ""

    @classmethod
    def collect(cls, loop: CommandLoop) -> StatusSnapshot:
        session = loop.session
        fill = session.context_fill()
        provider = session.config.provider
        context = ContextReading(
            used=fill["used"],
            budget=fill["budget"],
            percent=fill["percent"],
            reported=bool(session.usage.last_prompt_tokens and session.usage.last_prompt_budget),
            window=provider.context_token_limit(session.settings.max_context_tokens),
            threshold=loop.agent.context.auto_compaction_limit(),
            parts=tuple(loop.agent.context.breakdown(session.system_prompt)),
        )
        usage = [Section("All requests", usage_rows(session.usage), numeric=True)]
        if session.memory and session.memory.usage.calls:
            usage.append(Section("Memory extraction", usage_rows(session.memory.usage), numeric=True))
        if session.compaction_usage.calls:
            # Summaries may run on another entry, priced apart; name the model they ran on. Their
            # cache rows are the only evidence that a summary rode the conversation's cached prefix.
            model = compaction_provider_config(session.config).model or "(no model)"
            usage.append(Section(f"Compaction · {model}", usage_rows(session.compaction_usage), numeric=True))
        counts = session.subagents.counts if session.subagents is not None else None
        return cls(
            session_name=session.name,
            session_id=session.uid,
            agent=session.agent_name,
            state=str(loop.presentation.status_bar.values()["agent.state"]),
            route=Route(session.config.active_provider, provider.model or "(empty)", session.policy.resolve(provider).api, provider.reasoning),
            goal=session.state.goal,
            context=context,
            totals=replace(session.usage),
            group=GroupCounts(counts.total, counts.running, counts.waiting) if counts and counts.total > 1 else None,
            usage=tuple(usage),
            activity=Section("Activity", activity_rows(loop), numeric=True),
            configuration=Section("", configuration_rows(loop)),
            plugins=tuple(session.plugins.panels("status")) if session.plugins is not None else (),
            plan=tuple((item.status, item.text) for item in session.state.plan_items(session.state.plan)),
            known=tuple(session.state.known),
            check=session.state.check,
        )


def usage_rows(usage: ModelUsage) -> tuple[Row, ...]:
    """Cumulative counts. Ratios are unavailable, not zero, before a request reports them."""
    if not usage.calls:
        return (Row("requests", "none yet"),)

    def ratio(part: int, whole: int) -> str:
        # Whole percents, like the statusbar's and the Overview's readings.
        return f"{part * 100 / whole:.0f}%" if whole else "n/a"

    rows = [
        Row("requests", str(usage.calls)),
        Row("input", Text.abbreviate_count(usage.prompt_tokens)),
        Row("output", Text.abbreviate_count(usage.completion_tokens)),
        Row("cache read", ratio(usage.cached_prompt_tokens, usage.prompt_tokens)),
        Row("last cache read", ratio(usage.last_cached_prompt_tokens, usage.last_prompt_tokens)),
    ]
    if usage.cache_write_prompt_tokens:
        rows.append(Row("cache write", Text.abbreviate_count(usage.cache_write_prompt_tokens)))
    return tuple(rows)


def activity_rows(loop: CommandLoop) -> tuple[Row, ...]:
    session = loop.session
    mcp = session.mcp
    jobs = len(session.running_jobs())
    counts = [
        ("messages", len(session.messages)),
        ("this turn", session.state.turn_messages),
        ("tool results", len(session.tool_results)),
        ("jobs", f"{jobs} running of {len(session.jobs)}" if session.jobs else 0),
        ("mcp servers", sum(mcp.connected(config.name) for config in mcp.parse_configs()) if mcp else 0),
        ("skills", len(session.skills.skills) if session.skills else 0),
        ("hooks", len(session.shell_hooks.active(session)) if session.shell_hooks else 0),
        ("known facts", len(session.state.known)),
        ("compactions", session.state.compaction_count),
    ]
    # Messages always show; the rest only once there is something to count.
    rows = [Row(label, str(value)) for label, value in counts if value or label == "messages"]
    if memory := session.memory:
        status = "extracting" if memory.running else "ready" if memory.ready else "indexing"
        rows.append(Row("memory", memory.error or status))
        rows.append(Row("pending turns", str(len(session.state.memory_pending))))
        if memory.last:
            rows.append(Row("last extraction", memory.last))
        if memory.store.invalid:
            rows.append(Row("invalid memories", str(memory.store.invalid)))
    # Group rows count every agent sharing this session's group.
    group = session.subagents
    if group is not None:
        counts = group.counts
        if counts.total > 1:
            rows += [Row("group agents", str(counts.total)), Row("group running", str(counts.running)), Row("group waiting", str(counts.waiting))]
        rows.append(Row("group subagents", f"{group.active}/{group.limit} running" if group.limit else "off"))
    return tuple(rows)


def configuration_rows(loop: CommandLoop) -> tuple[Row, ...]:
    session = loop.session
    rows = [Row("workspace", session.cwd)]
    if session.subagents is not None and (parent := session.subagents.entry(session.uid).parent):
        rows.append(Row("parent", parent))
    rows.append(Row("permissions", "yolo: no confirmations" if session.settings.yolo else "confirm risky actions"))
    rows.append(Row("limits", f"{session.settings.max_steps} steps · {session.settings.max_parallel_tools} parallel tools"))
    info = session.system_info
    global_path = info.agents_md_global_path if info is not None else ""
    global_exists = bool(global_path and os.path.isfile(global_path))
    if session.settings.agents_md:
        sources = []
        if info is not None:
            sources.extend(file.display for file in info.agents_md_project)
            if info.agents_md_global_display:
                sources.append("global active" if global_exists else "global active (file removed)")
            else:
                sources.append("global next session" if global_exists else "global missing")
        rows.append(Row("agents.md", f"on ({'; '.join(sources)})"))
    else:
        rows.append(Row("agents.md", f"off (global {'present' if global_exists else 'missing'})"))
    update = UpdateChecker(session.data_path(), loop.presentation.update).status_line().removeprefix("update: ")
    if update not in {"current", "unknown"}:
        rows.append(Row("update", update))
    # The command reference lives in the documentation, so every report ends with where to read it.
    rows.append(Row("docs", DOCS_URL))
    return tuple(rows)


class StatusTabs:
    """Each tab's rows for a snapshot, at the width inside the frame."""

    def __init__(self, snapshot: StatusSnapshot) -> None:
        self.snapshot = snapshot
        # One label column for every tab, so the value column never jumps between tabs or between
        # the sections of a printed report; the widest label anywhere sets it.
        sections = [row.label for section in (*snapshot.usage, snapshot.activity, snapshot.configuration) for row in section.rows]
        parts = [name for name, tokens in snapshot.context.parts if tokens]
        fixed = ["session", "session ID", "agent", "model", "goal", "context", "usage", "agents", "used", "total", "over by", "compacts at", "window"]
        fixed += ["progress", "plan", "known", "check"]
        self.column = label_column([*sections, *parts, *fixed])

    def rows(self, tab: str, width: int) -> TextRows:
        tabs = {"Overview": self.overview, "Context": self.context, "Usage": self.usage}
        return tabs[tab](width)

    def progress(self, width: int) -> TextRows:
        """The note the agent keeps for itself: what it is after, how far along, what it knows."""
        snapshot = self.snapshot
        if not (snapshot.goal or snapshot.plan or snapshot.known or snapshot.check):
            return []
        entries = [Entry("goal", text(snapshot.goal) if snapshot.goal else [words("none yet")])]
        steps: list[Entry] = []
        if snapshot.plan:
            counts = {status: sum(step == status for step, _ in snapshot.plan) for status in STEP_MARKS}
            summary = [figure(str(counts["done"])), words(f" of {len(snapshot.plan)} done")]
            for status in ("doing", "blocked"):
                if counts[status]:
                    summary += [words(" · "), figure(str(counts[status]), STEP_MARKS[status][1]), words(f" {status}")]
            # Like Overview's meter: it takes what the counts leave, and gives way when narrow.
            cells = min(OVERVIEW_METER, len(snapshot.plan) * 4, width - self.column - 2 - width_of(summary))
            if cells >= 6:
                filled = round(counts["done"] * cells / len(snapshot.plan))
                summary = [(Theme.fg("success"), "█" * filled), (Theme.fg("subtle"), "░" * (cells - filled)), ("", "  "), *summary]
            entries.append(Entry("progress", summary))
            for index, (status, step) in enumerate(snapshot.plan):
                mark, role = STEP_MARKS.get(status, STEP_MARKS["todo"])
                # Finished steps recede; the live and blocked ones keep full weight.
                steps.append(
                    Entry("plan" if index == 0 else "", [(Theme.fg("muted" if status == "done" else "text"), step)], marker=((Theme.fg(role), mark + " "),))
                )
        known = [Entry("known" if index == 0 else "", text(fact), marker=(words("• "),)) for index, fact in enumerate(snapshot.known)]
        check = [Entry("check", text(snapshot.check))] if snapshot.check else []
        # The goal and its tally, the steps, what is known, then the check: a blank row parts each.
        return table([("", group) for group in (entries, steps, known, check) if group], width, self.column)

    def overview(self, width: int) -> TextRows:
        """What most visits want: who, on what, how full, how much so far."""
        snapshot, context, route = self.snapshot, self.snapshot.context, self.snapshot.route
        entries = [
            Entry("session", text(snapshot.session_name or "(unnamed)")),
            Entry("session ID", text(snapshot.session_id)),
            Entry(
                "agent",
                [(Theme.fg("status_agent", "bold"), snapshot.agent), words(" · "), (Theme.fg(STATE_ROLES.get(snapshot.state, "muted")), snapshot.state)],
            ),
            # The statusbar's colors for the same parts, so the two read alike.
            Entry(
                "model",
                [
                    (Theme.fg("status_provider"), route.provider),
                    words(" / "),
                    (Theme.fg("status_model", "bold"), route.model),
                    words(" · "),
                    (Theme.fg("text"), route.api),
                    words(" · effort "),
                    (Theme.fg("status_reason"), route.effort),
                ],
            ),
        ]
        reading = context.reading()
        # The meter draws the reading beside it, not the estimated parts the Context tab breaks
        # down: the two can differ. It takes what the reading leaves, and gives way when narrow.
        cells = min(OVERVIEW_METER, width - self.column - 1 - width_of(reading))
        filled = round(min(100, context.percent) * cells / 100)
        meter = [(Theme.fg(context.level), "█" * filled), (Theme.fg("subtle"), "░" * (cells - filled))]
        # Who and on what, then how much: a blank row parts the two.
        measures = [Entry("context", [*meter, ("", " "), *reading] if cells >= 6 else reading), Entry("usage", self.traffic())]
        if (group := snapshot.group) is not None:
            agents = [figure(str(group.total)), words(" · "), figure(str(group.running), "accent"), words(" running · ")]
            agents += [figure(str(group.waiting), "warning" if group.waiting else NUMBER_ROLE), words(" waiting")]
            measures.append(Entry("agents", agents))
        return table([("", entries), ("", measures)], width, self.column)

    def traffic(self) -> TextFragments:
        """The usage totals in one line: counts, then the share served from cache."""
        totals = self.snapshot.totals
        if not totals.calls:
            return [words("no requests yet")]
        line = [figure(str(totals.calls)), words(" request" + ("s" if totals.calls > 1 else "") + " · ")]
        line += [figure(Text.abbreviate_count(totals.prompt_tokens)), words(" in · "), figure(Text.abbreviate_count(totals.completion_tokens)), words(" out")]
        if totals.prompt_tokens:
            line += [words(" · "), figure(f"{totals.cached_prompt_tokens * 100 / totals.prompt_tokens:.0f}%", "status_cache"), words(" cached")]
        return line

    def context(self, width: int) -> TextRows:
        """The reading over a stacked bar of the estimated parts, measured against the compaction
        threshold; a row per part, then the limits behind both."""
        context, muted = self.snapshot.context, Theme.fg("muted")
        # Unsupported parts are left out rather than listed as a measured zero.
        parts = [(name, tokens) for name, tokens in context.parts if tokens]
        estimated = sum(tokens for _, tokens in parts)
        threshold = max(1, context.threshold)
        source = "last request, reported" if context.reported else "estimated"
        reading = [*context.reading(), (muted, f"  {source}")]
        counts = [Text.abbreviate_count(tokens) for _, tokens in parts]
        count_width = max(map(len, counts), default=0)
        over = estimated > context.threshold
        bar_width = max(1, width - self.column)
        # A part too small for a cell is not in the bar; its square stays quiet to say so.
        bar, colors = self.bar(bar_width)
        estimate = [
            Entry(
                name,
                [
                    (colors.get(name, Theme.fg("subtle")), "■ "),
                    figure(f"{count:>{count_width}}"),
                    (muted, f"  {tokens * 100 / threshold:>3.0f}%" if tokens * 100 >= threshold else "   <1%"),
                ],
            )
            for (name, tokens), count in zip(parts, counts, strict=True)
        ]
        estimate.append(Entry("total", [figure("~" + Text.abbreviate_count(estimated))]))
        if over:
            estimate.append(Entry("over by", [(Theme.fg("error", "bold"), Text.abbreviate_count(estimated - context.threshold))]))
        # The threshold turns as the reading does: it is what that warning is about.
        limits = [
            Entry("compacts at", [figure(Text.abbreviate_count(context.threshold), context.level if context.percent >= WARNING_PERCENT else NUMBER_ROLE)]),
            Entry("window", [figure(Text.abbreviate_count(context.window))]),
        ]
        used = [Entry("used", reading), Entry("", bar)]
        return table([("", used), ("Next request · estimated", estimate), ("Limits", limits)], width, self.column)

    def usage(self, width: int) -> TextRows:
        return table([section.entries() for section in (*self.snapshot.usage, self.snapshot.activity)], width, self.column)

    def session(self, width: int) -> TextRows:
        from wizolt.ui.cli.plugins import PluginView

        # Where this session lives, how it behaves, then where to read more: a blank row parts each.
        _, entries = self.snapshot.configuration.entries()
        where = [entry for entry in entries if entry.label in {"workspace", "parent"}]
        about = [entry for entry in entries if entry.label in {"update", "docs"}]
        behavior = [entry for entry in entries if entry not in where and entry not in about]
        rows = table([("", group) for group in (where, behavior, about) if group], width, self.column)
        if self.snapshot.plugins:
            rows += [[], [(Theme.fg("accent"), "Plugins")]]
            for panel in self.snapshot.plugins:
                rows.extend(PluginView.render([Panel((row,))], width, 1) for row in panel.rows)
        return rows

    def segments(self, width: int) -> list[tuple[str, int]]:
        """The parts drawn at `width`, with their cells. Each takes the cells its cumulative share
        rounds to, so a part too small for a cell gets none instead of distorting the others."""
        threshold = max(1, self.snapshot.context.threshold)
        segments: list[tuple[str, int]] = []
        start = total = 0
        for name, tokens in self.snapshot.context.parts:
            total += tokens
            end = min(width, round(total * width / threshold))
            if end > start:
                segments.append((name, end - start))
                start = end
        return segments

    def bar(self, width: int) -> tuple[TextFragments, dict[str, str]]:
        """Build the bar and its legend colors from the same rounded segments."""
        segments = self.segments(width)
        colors = {name: "fg:" + color for (name, _), color in zip(segments, Theme.series(len(segments)), strict=True)}
        fragments = [(colors[name], "█" * cells) for name, cells in segments]
        free = width - sum(cells for _, cells in segments)
        if free:
            fragments.append((Theme.fg("subtle"), "░" * free))
        return fragments, colors


class Entry(NamedTuple):
    label: str
    value: TextFragments
    numeric: bool = False
    # A list item's marker ("• ", "✓ "): it leads the first row, and the value's wrapped rows
    # hang past it, so an item that wraps still reads as one item.
    marker: tuple[tuple[str, str], ...] = ()


Group = tuple[str, Sequence[Entry]]  # a heading ("" for none) and its entries


def text(value: str) -> TextFragments:
    return [(Theme.fg("text"), value)]


def figure(value: str, role: str = NUMBER_ROLE) -> tuple[str, str]:
    """A measured value in its theme role; an unavailable one stays quiet."""
    return Theme.fg("muted" if value in UNAVAILABLE else role), value


def words(value: str) -> tuple[str, str]:
    return Theme.fg("muted"), value


def label_column(labels: Sequence[str]) -> int:
    """Where a tab's values start: past its longest label, and two spaces."""
    return max(map(get_cwidth, labels), default=0) + 2


def table(groups: Sequence[Group], width: int, column: int = 0) -> TextRows:
    """A tab's entries in one label column and one value column; numbers right-aligned to the
    widest of them, long values wrapped under their own column. A heading opens each named group.
    `column` fixes where values start for every tab alike; 0 sizes it to this table's labels."""
    entries = [entry for _, group in groups for entry in group]
    column = column or label_column([entry.label for entry in entries])
    number = max((width_of(entry.value) for entry in entries if entry.numeric), default=0)
    rows: TextRows = []
    for heading, group in groups:
        if rows:
            rows.append([])
        if heading:
            rows.append([(Theme.fg("text", "bold"), heading)])
        for entry in group:
            value = [("", " " * (number - width_of(entry.value))), *entry.value] if entry.numeric else entry.value
            label = [(Theme.fg("muted"), entry.label.ljust(column)), *entry.marker]
            rows += Text.wrap_styled(label, [("", " " * (column + width_of(list(entry.marker))))], value, width)
    return rows


def inner_width(width: int) -> int:
    """The columns rows get inside a frame `width` wide: its borders and their padding take six."""
    return max(1, width - 6)


def frame(body: TextRows, width: int, *, footer: str = "", padded: bool = True) -> TextRows:
    """`body` inside the report's border, `width` columns in all; `footer` sits in the bottom edge.

    A blank row inside each edge (`padded`) and two spaces beside each border keep the rows off
    the frame; a pane too short for the padding rows goes without them rather than lose rows."""
    # A structure line, not an accent: quiet like the keys in its own edge, so color stays on the
    # tabs and the values.
    border = Theme.fg("muted")
    inside = inner_width(width)
    rows: TextRows = [[(border, "╭" + "─" * (width - 2) + "╮")]]
    for row in [[], *body, []] if padded else body:
        row = clip(row, inside)
        rows.append([(border, "│  "), *row, ("", " " * max(0, inside - width_of(row))), (border, "  │")])
    keys = f" {Text.clip_width(footer, width - 6)} " if footer else ""
    rows.append([(border, "╰" + "─" * max(0, width - 3 - get_cwidth(keys))), (Theme.fg("muted"), keys), (border, "─╯")])
    return rows


def frame_width(width: int) -> int:
    """The frame's columns for `width` available ones: its borders and padding take six, so it
    keeps one cell inside however narrow the pane, and never outgrows what it is given."""
    return max(7, min(width, FRAME_WIDTH))


@dataclass(frozen=True)
class StatusReport(WidthDependent):
    """A transcript summary, or every tab in one frame when full detail is requested."""

    snapshot: StatusSnapshot
    full: bool = False

    MARGIN: ClassVar[str] = LogBlock.margin(TurnBox.CONTENT_LEVEL)

    def text(self, width: int = 80) -> str:
        return "".join(fragment[1] for fragment in self.fragments(width))

    @classmethod
    def of(cls, loop: CommandLoop, *, full: bool = False) -> StatusReport:
        # Rebuild the estimate after resume; context_fill prefers the last actual request. This
        # write belongs to opening a report, not to collecting one: the live view recollects from
        # the render path, which must not rewrite the calibration anchor mid-request.
        if not loop.agent.turn_active:
            loop.agent.context.update_current_tokens(loop.session.system_prompt)
        return cls(StatusSnapshot.collect(loop), full)

    def fragments(self, width: int) -> StyleAndTextTuples:
        outer = frame_width(width - len(self.MARGIN))
        tabs = StatusTabs(self.snapshot)
        if not self.full:
            return [fragment for row in tabs.overview(max(1, width - len(self.MARGIN))) if row for fragment in (("", self.MARGIN), *row, ("", "\n"))]
        inside = inner_width(outer)
        body = tabs.overview(inside)
        for title, section in (("Progress", tabs.progress), ("Context", tabs.context), ("Usage", tabs.usage), ("Session", tabs.session)):
            if rows := section(inside):
                body += [[], [(Theme.fg("accent", "bold"), title)], *rows]
        return [fragment for row in frame(body, outer) for fragment in (("", self.MARGIN), *row, ("", "\n"))]


class StatusView:
    """The interactive report fits the active tab and scrolls it within the available height.

    The report stays live while it is open: each repaint compares a cheap fingerprint of the
    session data behind it, and a changed one recollects the snapshot -- a pure read, so the
    render path never writes session state. An unchanged fingerprint costs only the comparison.
    The printed summary and `/status full` stay frozen records; only the open view refreshes."""

    def __init__(self, loop: CommandLoop, snapshot: StatusSnapshot) -> None:
        self.loop = loop
        self.tabs = StatusTabs(snapshot)
        self.state = TabbedViewState(TABS)
        self.details = False
        # The caller collected the snapshot before the modal opened; changes in that window must
        # not be swallowed, so the first repaint recollects.
        self._fingerprint: tuple[object, ...] | None = None

    def _data_fingerprint(self) -> tuple[object, ...]:
        """The live data the report shows, as fields cheap enough to read on every repaint:
        request counts and the last prompt (usage and context), the context epoch, the agent's
        turn status, group counts, activity counts, MCP connections, the update check, background
        job statuses, and the agent's Note."""
        session = self.loop.session
        # A job's status is a poll cache: without polling here a finished job never changes the
        # fingerprint, and the Activity row would sit at "running" until some other field moved.
        for job in session.jobs.values():
            job.update_status()
        counts = session.subagents.counts if session.subagents is not None else None
        mcp = session.mcp
        update = self.loop.presentation.update
        return (
            session.name,
            session.usage.calls,
            session.usage.last_prompt_tokens,
            session.compaction_usage.calls,
            len(session.state.memory_pending),
            (session.memory.ready, session.memory.running, session.memory.last, session.memory.error, session.memory.usage.calls) if session.memory else None,
            session.context_epoch,
            session.state.context_tokens,
            session.state.last_turn_status,
            (counts.total, counts.running, counts.waiting) if counts is not None else None,
            tuple(job.status for job in session.jobs.values()),
            len(session.messages),
            session.state.turn_messages,
            len(session.tool_results),
            len(session.skills.skills) if session.skills else 0,
            len(session.shell_hooks.active(session)) if session.shell_hooks else 0,
            sum(mcp.connected(config.name) for config in mcp.parse_configs()) if mcp else 0,
            (update.latest, update.checking, update.error),
            session.state.goal,
            tuple((step.status, step.text) for step in session.state.plan_items(session.state.plan)),
            tuple(session.state.known),
            session.state.check,
        )

    def size(self) -> tuple[int, int]:
        """Columns and rows for this frame, from the live app when there is one."""
        width, height = shutil.get_terminal_size((80, 24)).columns, picker_height()
        tui = self.loop.presentation.tui
        if tui is not None and tui.app is not None:
            size = tui.app.output.get_size()
            width, height = size.columns, TuiApp.modal_rows(size.rows)
            if tui.modal_window is not None:
                height = min(height, to_dimension(tui.modal_window.height).max)
        return width, height

    def fragments(self) -> StyleAndTextTuples:
        fingerprint = self._data_fingerprint()
        if fingerprint != self._fingerprint:
            tabs = StatusTabs(StatusSnapshot.collect(self.loop))
            # Commit only after a successful collect: a failed one must not advance the fingerprint.
            self.tabs, self._fingerprint = tabs, fingerprint
        width, height = self.size()
        outer = frame_width(width - 2)
        inside = inner_width(outer)
        tab = TABS[self.state.tab]
        rows = self.tabs.rows(tab, inside)
        footer = KEYS
        if tab == "Overview":
            footer = ("d collapse · " if self.details else "d details · ") + KEYS
            if self.details:
                rows += [[], *self.tabs.session(inside)]
                if progress := self.tabs.progress(inside):
                    rows += [[], [(Theme.fg("accent"), "Progress")], *progress]
        room = max(1, height - 4)  # Borders, tabs and one gap above the content.
        self.state.scroll = min(self.state.scroll, max(0, len(rows) - room))
        visible = rows[self.state.scroll : self.state.scroll + room]
        body = [UiPrinter.tab_segments(TABS, self.state.tab), [], *visible]
        return [fragment for row in frame(body, outer, footer=footer, padded=False) for fragment in (("", "  "), *row, ("", "\n"))]

    def handle_key(self, key: str, data: str = "") -> Any:
        if key in {"escape", "q", "c-c", "enter"}:
            return None
        if key in {"h", "left", "s-tab", "l", "right", "tab"}:
            self.state.switch(-1 if key in {"h", "left", "s-tab"} else 1)
        elif (data or key) == "d" and self.state.tab == 0:
            self.details = not self.details
            self.state.scroll = 0
        elif key in {"j", "down", "k", "up"}:
            self.state.scroll_by(1 if key in {"j", "down"} else -1)
        elif (number := data or key).isdigit() and 1 <= int(number) <= len(TABS):
            self.state.tab, self.state.scroll = int(number) - 1, 0
        return TUI_MODAL_PENDING


def width_of(row: TextFragments) -> int:
    return sum(get_cwidth(text) for _, text in row)
