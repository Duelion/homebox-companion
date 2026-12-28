"""Shared serialized mutations. Human interaction and file staging happen before dispatch."""

import asyncio
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID
from weakref import WeakValueDictionary

from ..homebox.client import HomeboxGateway
from ..homebox.reads import traffic
from ..homebox.relationships import InvalidMove
from .dispatch import Operation, Permission, Query, QueryError
from .receipts import Outcome, Receipts, StoreUnavailable, fingerprint, uncertain

_locks: WeakValueDictionary[tuple[str, str], asyncio.Lock] = WeakValueDictionary()


def collection_lock(gateway: HomeboxGateway) -> asyncio.Lock:
    """All Companion writers run in one event loop. No nested acquisition."""
    group = gateway.access.group_id or ""
    try:
        group = str(UUID(group))
    except ValueError:
        pass  # Non-UUID collection identifiers are opaque.
    key = (gateway.base_url, group)
    return _locks.setdefault(key, asyncio.Lock())


@dataclass
class Mutation:
    gateway: HomeboxGateway
    receipts: Receipts
    key: str
    file: bytes | None = None
    facts: dict[str, Any] = field(default_factory=dict)
    started: bool = False

    def checkpoint(self, **facts: Any) -> None:
        self.facts.update(facts)
        self.receipts.checkpoint(self.key, self.facts)

    def begin(self) -> None:
        if self.receipts.db is None:
            raise StoreUnavailable("Receipt storage unavailable.")
        self.started = True


def receipt_binding(gateway: HomeboxGateway, operation: Operation, params: Query, scope: str) -> str:
    access = gateway.access
    if not access.group_id or not access.identity_scope or not scope:
        raise QueryError("Cannot verify the collection or caller.")
    instance = fingerprint(gateway.base_url)
    return fingerprint(
        [
            instance,
            access.identity_scope,
            access.group_id,
            scope,
            operation.name,
            params.intent(),
        ]
    )


def reserve(
    ctx: Mutation, operation: Operation, params: Query, scope: str, *, lookup_only: bool = False
) -> Outcome | None:
    gateway = ctx.gateway
    access = gateway.access
    binding = receipt_binding(gateway, operation, params, scope)
    instance = fingerprint(gateway.base_url)
    if ctx.file is not None:
        ctx.facts["sha256"] = hashlib.sha256(ctx.file).hexdigest()
    result = ctx.receipts.reserve(
        ctx.key,
        binding,
        instance,
        access.identity_scope,
        access.group_id,
        operation.name,
        lookup_only=lookup_only,
        facts=ctx.facts,
    )
    if (stats := traffic.get()) is not None and (not lookup_only or result is not None):
        stats.replay = result is not None
    return result


async def dispatch_write(
    allowed: Mapping[str, Operation],
    name: str,
    arguments: dict[str, Any],
    gateway: HomeboxGateway,
    receipts: Receipts,
    key: UUID,
    scope: str,
    *,
    file: bytes | None = None,
) -> Outcome:
    operation = allowed.get(name)
    if not operation or operation.name != name or operation.permission is Permission.READ:
        raise QueryError("Unknown command.")
    params = operation.params.model_validate(arguments)
    ctx = Mutation(gateway, receipts, str(key), file)
    replay = reserve(ctx, operation, params, scope)
    if replay is not None:
        return replay
    try:
        try:
            async with asyncio.timeout(operation.timeout):
                async with collection_lock(gateway):
                    result = Outcome.model_validate(await operation.handler(ctx, params))
        except (InvalidMove, QueryError) as exc:
            result = uncertain(ctx.facts) if ctx.started else Outcome(status="rejected", message=str(exc))
        except TimeoutError:
            result = (
                uncertain(ctx.facts)
                if ctx.started
                else Outcome(status="rejected", message="Timed out before the change started.")
            )
        except Exception:
            result = (
                uncertain(ctx.facts)
                if ctx.started
                else Outcome(
                    status="rejected", message="Preflight failed. Verify access, identifiers and current state."
                )
            )
        try:
            receipts.finish(ctx.key, result)
        except StoreUnavailable:
            return uncertain(ctx.facts)
        return result
    except BaseException:
        try:
            receipts.finish(
                ctx.key,
                uncertain(ctx.facts)
                if ctx.started
                else Outcome(status="rejected", message="Cancelled before the change started."),
            )
        except StoreUnavailable:
            pass
        raise
    finally:
        receipts.owners.discard(ctx.key)
