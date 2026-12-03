"""Read-only session reports shared by the terminal commands and structured frontends (ACP).

Terminal-free: the listing cores live here so `/skills`, `/config` and `/catalog status` render the
same text in the terminal and the editor without duplicating the logic. Mutating actions (skill
trust/reload, catalog sync) stay with the terminal command handlers.
"""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING

from wizolt.config import compaction_provider_config
from wizolt.providers.compat import builtin_tools_issue
from wizolt.providers.sync import CATALOG_URL
from wizolt.ui.tables import markdown_table

if TYPE_CHECKING:
    from wizolt.session import Session


def catalog_status(session: Session) -> str:
    catalog = session.catalog
    if catalog is None:
        return "catalog: bundled (no session catalog yet)"
    state = catalog.sync_state
    rows = [
        ("version", str(catalog.snapshot.version)),
        ("source", "`" + catalog.source + "`"),
        ("updated", catalog.snapshot.updated_at.isoformat()),
        ("schema", str(catalog.snapshot.schema_version)),
        ("scope", catalog.snapshot.maintenance_scope),
    ]
    bundled_version, cached_version = catalog.source_versions()
    rows.append(("bundled", str(bundled_version)))
    rows.append(("cached", str(cached_version) if cached_version is not None else "none"))
    if catalog.note:
        rows.append(("note", catalog.note))
    if state.error:
        rows.append(("sync", "error: " + state.error))
    elif state.checking:
        rows.append(("sync", "checking..."))
    elif state.last_synced_at:
        rows.append(("sync", "last " + time.strftime("%Y-%m-%d %H:%M", time.localtime(state.last_synced_at))))
    rows.append(("remote", CATALOG_URL))
    rows.append(("hint", "run `/catalog sync` to force a remote check"))
    return markdown_table(["", ""], rows)


def skills_listing(session: Session) -> str:
    library = session.skills
    skills = library.all() if library else []
    problems = library.problems if library else ()
    untrusted = sorted(library.untrusted.values(), key=lambda skill: skill.name) if library else []
    if not skills and not problems and not untrusted:
        return (
            "No skills installed. Add `<name>/SKILL.md` under `.wizolt/skills/`, `.agents/skills/` or `.claude/skills/` (project), "
            "or the same folders in your home directory (user)."
        )
    parts = [f"### Skills · {len(skills)}", "", "Point the agent at one with `$name`, and it loads what the request needs."]
    if skills:
        table = markdown_table(
            ["skill", "source", "from", "description"],
            [(f"`{skill.name}`", skill.source, f"`{skill.location}`", skill.description or "(no description)") for skill in skills],
        )
        parts.extend(["", table])
    overrides = [f"- `{skill.name}` hides " + ", ".join(f"`{copy.location}`" for copy in skill.overrides) for skill in skills if skill.overrides]
    if overrides:
        parts.extend(["", "#### Overridden", "", *overrides])
    warnings = [f"- `{skill.name}`: {warning}" for skill in skills for warning in skill.warnings]
    if warnings:
        parts.extend(["", "#### Warnings", "", *warnings])
    if untrusted:
        parts.extend(
            [
                "",
                "#### Untrusted",
                "",
                "These project skills run commands, carry hooks, or pre-approve tools; run `/skills trust` to enable them for this repository.",
                "",
                *(f"- `{skill.name}` (`{skill.location}`)" for skill in untrusted),
            ]
        )
    if problems:
        parts.extend(["", "#### Not loaded", "", *(f"- {problem}" for problem in problems)])
    return "\n".join(parts)


def config_report(session: Session, *, show_header_values: bool = False) -> str:
    provider = session.config.provider
    resolved = session.policy.resolve(provider)
    compaction_effective = compaction_provider_config(session.config)
    headers = [f"{name}: {value}" if show_header_values else name for name, value in sorted(provider.headers.items())]
    configured_builtin_tools = ", ".join(str(entry.get("type") or "?") for entry in provider.builtin_tools) or "(off)"
    builtin_issue = builtin_tools_issue(resolved, provider.builtin_tools)
    if not provider.builtin_tools:
        resolved_builtin_tools = "(off)"
    elif builtin_issue is None:
        resolved_builtin_tools = "active: " + configured_builtin_tools
    elif builtin_issue.reason == "wire":
        resolved_builtin_tools = f"inactive on {resolved.api}: {configured_builtin_tools}"
    else:
        resolved_builtin_tools = "invalid: " + ", ".join(builtin_issue.configured)
    return "\n".join(
        [
            f"provider.active: {session.config.active_provider}",
            f"provider.available: {', '.join(sorted(session.config.providers))}",
            f"provider.url: {provider.url or '(empty)'}",
            f"provider.key: {'(set)' if provider.key else '(empty)'}",
            f"provider.model: {provider.model or '(empty)'}",
            f"provider.api: {provider.api}",
            f"provider.stream: {'on' if provider.stream else 'off'}",
            f"provider.resolved_api: {resolved.api}",
            f"provider.prompt_cache_key: {provider.prompt_cache_key}",
            f"provider.available_models: {', '.join(provider.available_models) or '(empty)'}",
            f"provider.reasoning: {provider.reasoning}",
            f"provider.resolved_reasoning_effort: {resolved.reasoning_effort or '(off)'}",
            f"provider.supported_reasoning: {', '.join(session.policy.reasoning_choices(provider))}",
            f"provider.resolved_chat_reasoning: {resolved.chat_reasoning}",
            f"provider.chat_reasoning: {provider.chat_reasoning}",
            f"provider.reasoning_history: {provider.reasoning_history}",
            f"provider.resolved_reasoning_history: {resolved.reasoning_history}",
            f"provider.temperature: {provider.temperature if provider.temperature is not None else '(off)'}",
            f"provider.max_tokens: {provider.max_tokens or '(server default)'}",
            f"provider.max_context_tokens: {provider.max_context_tokens or f'(inherit) {session.settings.max_context_tokens}'}",
            f"provider.strict_tools: {provider.strict_tools} (active {resolved.strict_tools_active})",
            f"provider.extra_body: {json.dumps(provider.extra_body, ensure_ascii=False, sort_keys=True) if provider.extra_body else '(off)'}",
            f"provider.headers: {', '.join(headers) or '(none)'}",
            f"provider.omit_body: {', '.join(provider.omit_body) or '(none)'}",
            f"provider.builtin_tools: {configured_builtin_tools}",
            f"provider.resolved_builtin_tools: {resolved_builtin_tools}",
            f"provider.timeout: {provider.timeout}",
            f"provider.response_timeout: {provider.response_timeout or '(off)'}",
            f"paths.data_dir: {session.data_path()}",
            f"runtime.shell_timeout: {session.settings.shell_timeout}",
            f"runtime.bash_output_tokens: {session.settings.bash_output_tokens}",
            f"runtime.max_agent_steps: {session.settings.max_steps}",
            f"runtime.max_context_tokens: {session.settings.max_context_tokens}",
            f"runtime.max_parallel_tools: {session.settings.max_parallel_tools}",
            f"runtime.max_subagents: {session.subagents.limit if session.subagents else session.settings.max_subagents}",
            f"runtime.session_retention_days: {session.settings.session_retention_days}",
            f"runtime.yolo: {'on' if session.settings.yolo else 'off'}",
            f"runtime.language: {session.settings.language}",
            f"runtime.attribution: {'on' if session.settings.attribution else 'off'}",
            f"runtime.reactions: {'on' if session.settings.reactions else 'off'}",
            f"runtime.agents_md: {'on' if session.settings.agents_md else 'off'}",
            f"compaction.provider: {session.config.compaction_provider or session.config.active_provider}",
            f"compaction.model: {compaction_effective.model}",
            f"compaction.reasoning: {compaction_effective.reasoning}",
            f"compaction.api: {compaction_effective.api}",
            f"compaction.threshold: {session.config.compaction_threshold}",
        ]
    )
