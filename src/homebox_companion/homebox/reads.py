"""Request-local accounting and event-loop-local admission for safe inventory reads."""

import asyncio
import math
import random
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from weakref import WeakKeyDictionary, WeakValueDictionary

import httpx

from ..core.exceptions import HomeboxAPIError

PARALLEL = 10
_scan_slots: WeakValueDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakValueDictionary()
_cooldown: WeakKeyDictionary[asyncio.AbstractEventLoop, float] = WeakKeyDictionary()


@dataclass
class Traffic:
    read: bool
    scan: bool
    requests: Counter[str] = field(default_factory=Counter)
    received: int = 0
    retries: int = 0
    wait: float = 0
    throttled: int = 0
    cooldown_denials: int = 0
    replay: bool | None = None
    timings: Counter[str] | None = None


traffic = ContextVar[Traffic | None]("inventory_traffic", default=None)


async def count_request(request: httpx.Request) -> None:
    if (stats := traffic.get()) is not None:
        # Classify routes without retaining query strings, IDs or credentials.
        path = request.url.path.partition("/api/v1/")[2]
        if path == "entities":
            route = "locations" if request.url.params.get("isLocation") else "entities"
        elif path in {"entities/fields", "entities/fields/values"}:
            route = "fields"
        elif "/attachments/" in path:
            route = "attachment"
        elif path.startswith("entities/"):
            route = "path" if path.endswith("/path") else "tree" if path == "entities/tree" else "entity"
        else:
            route = "identity" if path == "users/self" else "other"
        stats.requests[route] += 1
        if stats.timings is not None:
            request.extensions["hbc_timing"] = (route, time.monotonic())


async def time_response(response: httpx.Response) -> None:
    """Accumulate time to response headers by route, without retaining paths."""
    stats = traffic.get()
    if stats is not None and stats.timings is not None and (start := response.request.extensions.get("hbc_timing")):
        route, since = start
        stats.timings[route] += round((time.monotonic() - since) * 1000)


def retry_seconds(raw: str | None) -> int:
    if raw:
        try:
            seconds = (
                int(raw)
                if raw.isascii() and raw.isdecimal()
                else math.ceil(parsedate_to_datetime(raw).timestamp() - time.time())
            )
            return max(1, min(seconds, 86400))
        except TypeError, ValueError, OverflowError, OSError:
            pass
    return 1


async def read_request[T](call: Callable[[], Awaitable[T]]) -> T:
    """Apply the MCP read policy to one GET, including any streamed body."""
    stats = traffic.get()
    if stats and stats.read:
        return await limited_read(call, scan=stats.scan)
    return await call()


async def limited_read[T](call: Callable[[], Awaitable[T]], *, scan: bool = True) -> T:
    """Reserve scan capacity only during I/O. Ordinary lookups have independent capacity."""
    loop = asyncio.get_running_loop()
    stats = traffic.get()
    slots = _scan_slots.setdefault(loop, asyncio.Semaphore(PARALLEL))
    for attempt in range(2):
        while True:
            wait = _cooldown.get(loop, 0) - loop.time()
            if wait > 5:
                if stats:
                    stats.cooldown_denials += 1
                raise HomeboxAPIError(
                    "Read throttled", context={"status_code": 429, "retry_after_seconds": math.ceil(wait)}
                )
            start = loop.time()
            try:
                if wait > 0:
                    await asyncio.sleep(wait + random.uniform(0, 0.1))
                if scan:
                    await slots.acquire()
            finally:
                if stats:
                    stats.wait += loop.time() - start
            if _cooldown.get(loop, 0) <= loop.time():
                break
            if scan:
                slots.release()
        try:
            if stats and attempt:
                stats.retries += 1
            return await call()
        except HomeboxAPIError as exc:
            if exc.context.get("status_code") != 429:
                raise
            delay = exc.context.get("retry_after_seconds", 1)
            _cooldown[loop] = max(_cooldown.get(loop, 0), loop.time() + delay)
            if attempt or delay > 5:
                raise
        finally:
            if scan:
                slots.release()
    raise AssertionError("unreachable")
