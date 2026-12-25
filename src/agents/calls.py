"""One place for model calls: rate-limit waits, prompt shrinking and valid JSON.

Agents pass their own ``create_llm`` so each stage stays independently testable.
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
import re
from typing import Awaitable, Callable, TypeVar

import structlog
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from src.agents.capacity import effort as thinking
from src.agents.contracts import json_object

logger = structlog.get_logger()
Model = TypeVar("Model", bound=BaseModel)
# A prompt may be a function of a shrink level (0 = full) for small request limits.
Prompt = str | Callable[[int], str]

MAX_WAIT = 75
MAX_WAITS = 6
SHRINK_LEVELS = 3

notifier: ContextVar[Callable[[dict], Awaitable[None]] | None] = ContextVar(
    "research_notifier", default=None
)


class ResearchError(RuntimeError):
    """A failure whose message is safe and useful to show to the researcher."""


async def notify(event: dict) -> None:
    send = notifier.get()
    if send:
        await send(event)


def retry_delay(exc: Exception) -> float | None:
    """Seconds the provider asked us to wait, from its header or its message."""
    headers = getattr(getattr(exc, "response", None), "headers", None) or {}
    try:
        return float(headers.get("retry-after"))
    except (TypeError, ValueError):
        pass
    match = re.search(
        r"(?:try again|retry) in\s+(?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]+)s)?", str(exc), re.I
    )
    if not match or not any(match.groups()):
        return None
    hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _status(exc: Exception) -> int | None:
    value = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    return value if isinstance(value, int) else None


def _duration(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return f"{minutes} minutes" if minutes < 90 else f"{round(minutes / 60)} hours"


def message_text(content) -> str:
    if isinstance(content, list):
        return " ".join(c.get("text", "") if isinstance(c, dict) else str(c) for c in content)
    return str(content)


def truncated(response) -> bool:
    metadata = getattr(response, "response_metadata", None) or {}
    return (
        metadata.get("finish_reason") in ("length", "MAX_TOKENS")
        or metadata.get("stop_reason") == "max_tokens"
    )


async def ask(
    create, state: dict, system: str, prompt: Prompt, *, temperature=0.1, max_tokens=0, effort=""
):
    """Invoke the selected model, surviving per-minute limits and small request caps."""
    llm = create(
        provider=state.get("provider"),
        model=state.get("model"),
        api_key=state.get("api_key"),
        auth_type=state.get("auth_type", "api_key"),
        base_url=state.get("base_url"),
        temperature=temperature,
        max_tokens=max_tokens or None,
        effort=effort or thinking(state),
    )
    level = waits = 0
    while True:
        text = prompt(level) if callable(prompt) else prompt
        try:
            return await llm.ainvoke([SystemMessage(content=system), HumanMessage(content=text)])
        except ResearchError:
            raise
        except Exception as exc:
            status, detail = _status(exc), str(exc).lower()
            logger.warning("model_call_failed", error_type=type(exc).__name__, status=status)
            if status in (401, 403):
                raise ResearchError(
                    "The model provider rejected this connection. Check the key and its model permissions in Connections."
                ) from None
            if status == 404:
                raise ResearchError(
                    "The provider does not offer this model to your account. Choose another model."
                ) from None
            if status == 413 or "request too large" in detail or "context_length" in detail:
                if callable(prompt) and level + 1 < SHRINK_LEVELS:
                    level += 1
                    continue
                raise ResearchError(
                    "This research step is larger than the model accepts in one request. Use fewer sources or a model with a higher limit."
                ) from None
            if status == 429 or "rate limit" in detail or "rate_limit" in detail:
                delay = retry_delay(exc) or 20
                if delay > MAX_WAIT or waits >= MAX_WAITS:
                    raise ResearchError(
                        f"The model provider's usage limit is reached. Try again in about {_duration(delay)}, or choose another model."
                    ) from None
                waits += 1
                await notify(
                    {
                        "type": "waiting",
                        "seconds": round(delay),
                        "reason": "Waiting for the model provider's per-minute limit to reset.",
                    }
                )
                await asyncio.sleep(delay + 1)
                continue
            raise


def fault(exc: ValueError) -> str:
    """What was wrong with a reply, in words the model can act on."""
    if not isinstance(exc, ValidationError):
        return "it was not one valid JSON object"
    return "; ".join(
        f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors()[:3]
    )


async def ask_json(
    create, state: dict, system: str, prompt: Prompt, schema: type[Model], **options
) -> Model:
    """Ask for JSON and validate it, giving the model one chance to correct itself."""
    problem = ""
    for attempt in range(2):

        def build(level: int) -> str:
            text = prompt(level) if callable(prompt) else prompt
            return text + problem

        response = await ask(create, state, system, build, **options)
        try:
            return schema.model_validate(json_object(response.content))
        except ValueError as exc:
            if attempt:
                raise
            logger.warning("model_json_invalid", stage=schema.__name__)
            reason = "it was cut off; be briefer" if truncated(response) else fault(exc)
            problem = f"\n\nYour previous reply could not be used ({reason}). Return one complete JSON object only."
    raise AssertionError("unreachable")
