"""Structured external MCP activity. Only server-defined labels and bounded metrics belong here."""

import time
from collections import Counter
from typing import Any
from uuid import UUID

from loguru import logger

from homebox_companion.core.logging import diagnostic_guard, emit_event, get_log_level_value
from homebox_companion.homebox.reads import Traffic
from homebox_companion.inventory.dispatch import Operation, Permission
from homebox_companion.inventory.receipts import receipt_reference


def record(endpoint: str, action: str, result: str, *, warning: bool = False, **metrics: Any) -> None:
    event = {
        "endpoint": endpoint,
        "action": action,
        "result": result,
        **metrics,
    }
    emit_event("mcp", action, event, warning=warning)


class ToolActivity:
    """Request-local telemetry for a known tool. Never retain raw arguments or responses."""

    def __init__(self, endpoint: str, op: Operation, args: dict[str, Any], scan: bool):
        self.start = time.monotonic()
        self.endpoint = endpoint
        self.action = "delete" if op.permission is Permission.DESTRUCTIVE else op.permission.value
        self.stats = Traffic(read=op.permission is Permission.READ, scan=scan)
        self.metrics: dict[str, Any] = {"tool": op.name, "scan": scan}
        level = get_log_level_value()
        if level <= logger.level("DEBUG").no:
            # Do not trust arbitrary keys, even on invalid requests.
            self.metrics["arguments"] = sorted(op.params.model_fields.keys() & args.keys())
            self.metrics["continuation"] = bool(args.get("continuation"))
            for key in ("page", "page_size"):
                value = args.get(key)
                if type(value) is int and 0 < value <= 1_000_000:
                    self.metrics[key] = value
            if isinstance(args.get("item_ids"), list):
                self.metrics["item_count"] = len(args["item_ids"])
        if level <= logger.level("TRACE").no:
            self.stats.timings = Counter()

    def bound(self, group: str | None) -> None:
        if group:
            self.metrics["group"] = group
        if self.stats.timings is not None:
            self.metrics["bind_ms"] = round((time.monotonic() - self.start) * 1000)

    def write(self, key: UUID) -> None:
        self.metrics["receipt_ref"] = receipt_reference(str(key))

    @diagnostic_guard()
    def finish(self, result: str) -> None:
        stats = self.stats
        if stats.replay is not None:
            self.metrics["replay"] = stats.replay
        if stats.timings is not None:
            self.metrics["upstream_headers_ms"] = dict(stats.timings)
        record(
            self.endpoint,
            self.action,
            result,
            duration_ms=round((time.monotonic() - self.start) * 1000),
            upstream_calls=stats.requests.total(),
            routes=dict(stats.requests),
            received_bytes=stats.received,
            upstream_429=stats.throttled,
            retries=stats.retries,
            cooldown_denials=stats.cooldown_denials,
            wait_ms=round(1000 * stats.wait),
            **self.metrics,
        )
