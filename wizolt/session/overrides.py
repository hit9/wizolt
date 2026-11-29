"""Runtime provider overrides: the durable bookkeeping behind /provider /model /reason /api.

Terminal-free so every frontend (the CLI, the ACP server) records a runtime switch the same way
and a later resume restores it. ``url`` and ``key`` are never recorded: the config file stays the
only home of credentials.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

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
