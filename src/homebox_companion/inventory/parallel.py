"""Helpers for bounded read waves. Drain outstanding tasks before releasing admission."""

import asyncio
from collections.abc import Coroutine, Iterable
from typing import Any


async def gather_reads[T](calls: Iterable[Coroutine[Any, Any, T]]) -> list[T]:
    tasks = [asyncio.create_task(c) for c in calls]
    try:
        return await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
