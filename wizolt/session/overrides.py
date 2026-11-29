"""Runtime provider overrides: the durable bookkeeping behind /provider /model /reason /api.

Terminal-free so every frontend (the CLI, the ACP server) records a runtime switch the same way
and a later resume restores it. ``url`` and ``key`` are never recorded: the config file stays the
only home of credentials.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from wizolt.base import ConfigError
from wizolt.config import RuntimeSettings

if TYPE_CHECKING:
    from wizolt.session import Session


def record_provider_override(session: Session, field: str, value: str) -> None:
    """Remember a runtime /provider /model /reason /api switch so a later resume can restore it.

    model/reasoning/api are keyed by the provider entry they applied to (the active one at the time
    of the change); active_provider is global."""
    if field == "active_provider":
        session.provider_overrides["active_provider"] = value
        return
    session.provider_overrides.setdefault("providers", {}).setdefault(session.config.active_provider, {})[field] = value


def realign_reasoning(session: Session) -> str:
    """Move the stored effort onto the session model's scale, and say so when it moves.

    It happens where the scale changes underneath a stored choice — switching entry or model —
    never per request, so a request never silently sends an effort other than the one on screen."""
    provider = session.config.provider
    aligned = session.policy.normalized_reasoning(provider, provider.model)
    if aligned == provider.reasoning:
        return ""
    previous, provider.reasoning = provider.reasoning, aligned
    record_provider_override(session, "reasoning", aligned)
    return f"Reasoning {previous} is not offered by {provider.model}, using {aligned}"


SetHandler = tuple[str, str, Callable[[str], int | float | None] | None]

# Runtime /set keys: (target, attribute, coerce). Shared by the CLI and ACP so both apply a key the
# same way; the terminal keeps its own completion labels derived from these.
SET_HANDLERS: dict[str, SetHandler] = {
    "provider.temperature": ("provider", "temperature", lambda v: None if v == "off" else float(v)),
    "provider.max_tokens": ("provider", "max_tokens", lambda v: max(0, int(v))),
    "provider.max_context_tokens": ("provider", "max_context_tokens", lambda v: max(0, int(v))),
    "provider.timeout": ("provider", "timeout", lambda v: max(1, int(v))),
    "provider.response_timeout": ("provider", "response_timeout", lambda v: max(0, int(v))),
    "provider.stream": ("provider", "stream", lambda v: v == "on"),
    "runtime.max_agent_steps": ("settings", "max_steps", lambda v: max(1, int(v))),
    "runtime.max_context_tokens": ("settings", "max_context_tokens", lambda v: max(1, int(v))),
    "runtime.max_parallel_tools": ("settings", "max_parallel_tools", lambda v: max(1, int(v))),
    "runtime.max_subagents": ("settings", "max_subagents", lambda v: RuntimeSettings.clean_max_subagents(int(v))),
    "runtime.shell_timeout": ("settings", "shell_timeout", lambda v: max(1, int(v))),
    "runtime.bash_wait_timeout": ("settings", "bash_wait_timeout", lambda v: max(0, int(v))),
    "runtime.bash_output_tokens": ("settings", "bash_output_tokens", lambda v: RuntimeSettings.clean_bash_output_tokens(int(v))),
    "runtime.attribution": ("settings", "attribution", lambda v: v == "on"),
    "runtime.reactions": ("settings", "reactions", lambda v: v == "on"),
}
SET_CHOICES: dict[str, tuple[str, ...]] = {
    "provider.stream": ("on", "off"),
    "runtime.attribution": ("on", "off"),
    "runtime.reactions": ("on", "off"),
}


def apply_set_value(session: Session, args: str) -> str:
    """Apply one runtime /set KEY VALUE; the session-scoped switch the CLI and ACP share."""
    key, _, value = args.partition(" ")
    if not key or not value:
        return "Usage: /set KEY VALUE"
    handler = SET_HANDLERS.get(key)
    if handler is None:
        return "Unknown config key: " + key
    target_name, attr, coerce = handler
    choices = SET_CHOICES.get(key)
    if choices is not None and value not in choices:
        return "Invalid value for " + key
    obj = session.config.provider if target_name == "provider" else session.settings
    if key == "runtime.max_subagents" and session.agent_parent:
        return "Set runtime.max_subagents in the main agent; the limit applies to the whole group"
    try:
        if coerce is not None:
            value = coerce(value)
        setattr(obj, attr, value)
    except (ConfigError, ValueError):
        return "Invalid value for " + key
    return "Set " + key
