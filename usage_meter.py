"""Per-task, thread-local-context token usage collection for provider calls."""

from __future__ import annotations

from contextvars import ContextVar, Token
from typing import Any
from uuid import uuid4

_current_events: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "ai_command_center_usage_events", default=None
)


def begin_usage_context() -> Token:
    """Start an isolated usage collection scope for one task execution."""
    return _current_events.set([])


def reset_usage_context(token: Token) -> None:
    """Restore the previous scope so usage cannot leak between tasks."""
    _current_events.reset(token)


def record_provider_usage(
    *, provider: str, model: str, agent: str = "agent",
    usage: Any, request_id: str | None = None
) -> None:
    """Record only provider-reported token counts; never estimate missing usage."""
    events = _current_events.get()
    if events is None or not isinstance(usage, dict):
        return

    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion = usage.get("completion_tokens", usage.get("output_tokens"))
    if (
        isinstance(prompt, bool) or not isinstance(prompt, int) or prompt < 0
        or isinstance(completion, bool) or not isinstance(completion, int) or completion < 0
    ):
        return

    total = usage.get("total_tokens")
    if (
        isinstance(total, bool) or not isinstance(total, int)
        or total < prompt + completion
    ):
        total = prompt + completion

    provider_name = str(provider or "").strip().lower()[:40]
    model_name = str(model or "").strip()[:120]
    agent_name = str(agent or "agent").strip().lower()[:80]
    if not provider_name or not model_name or not agent_name:
        return

    events.append({
        "event_id": str(uuid4()),
        "provider": provider_name,
        "model": model_name,
        "agent": agent_name,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "request_id": str(request_id or "")[:160] or None,
    })


def get_usage_events() -> list[dict[str, Any]]:
    """Return a detached snapshot of usage collected in the current scope."""
    events = _current_events.get()
    return [dict(event) for event in events] if events is not None else []
