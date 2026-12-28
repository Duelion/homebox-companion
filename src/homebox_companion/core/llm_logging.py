"""Shared detail policy for dedicated LLM interaction JSONL records."""

from __future__ import annotations

import re
from typing import Any

from . import logging


def _without_images(value: Any) -> Any:
    """Keep text context while excluding image URLs and base64 payloads."""
    if isinstance(value, list):
        return [_without_images(item) for item in value]
    if isinstance(value, dict):
        if value.get("type") in {"image_url", "image", "input_image"}:
            return {"type": value["type"], "omitted": True}
        return {key: _without_images(item) for key, item in value.items()}
    if isinstance(value, str):
        return re.sub(r"data:image/[^;\s]+;base64,[A-Za-z0-9+/=_-]+", "[image payload omitted]", value)
    return value


def _usage(usage: Any) -> dict[str, int]:
    counts = {}
    for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
        count = usage.get(name) if isinstance(usage, dict) else getattr(usage, name, None)
        if type(count) is int:
            counts[name] = count
    return counts


def log_chat(
    *,
    message_count: int,
    tool_count: int,
    content_length: int,
    tool_call_count: int,
    latency_ms: int,
    model: str,
    usage: Any = None,
    error_type: str | None = None,
) -> None:
    """No prompt, response, schema or arguments cross this boundary."""
    logging.emit_event(
        "llm",
        "chat",
        {
            "interaction": "chat",
            "model": model,
            "latency_ms": latency_ms,
            "request": {"message_count": message_count, "tool_count": tool_count},
            "response": {"content_length": content_length, "tool_call_count": tool_call_count},
            **_usage(usage),
            **({"error_type": error_type} if error_type else {}),
        },
        warning=bool(error_type),
    )


def log_interaction(
    messages: list[dict[str, Any]],
    response_content: str,
    latency_ms: int,
    model: str,
    *,
    interaction: str,
    error_type: str | None = None,
    usage: Any = None,
) -> None:
    """Vision content requires a separate opt-in, even at TRACE."""
    entry: dict[str, Any] = {
        "interaction": interaction,
        "model": model,
        "latency_ms": latency_ms,
        "request": {"message_count": len(messages)},
        "response": {"content_length": len(response_content)},
        **_usage(usage),
    }
    if error_type:
        entry["error_type"] = error_type
    if logging.vision_content_enabled and interaction in {"vision_completion", "vision_repair"}:
        # A repair prompt splices the ends of malformed JSON. Its tail can contain
        # image bytes without a data URL prefix. Keep only the original request.
        clean = _without_images(messages[:-2] if interaction == "vision_repair" else messages)
        if len(str(clean)) + len(response_content) <= 12000:
            entry["request"]["messages"] = clean
            entry["response"]["content"] = _without_images(response_content)
        else:
            entry["content_omitted"] = "size"
    logging.emit_event("llm", interaction, entry, warning=bool(error_type))
