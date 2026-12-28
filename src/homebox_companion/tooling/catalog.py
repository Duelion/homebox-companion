"""Build immutable adapter views. Discovery and invocation use the same view."""

from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from inspect import getdoc, iscoroutinefunction, isfunction, signature
from types import MappingProxyType
from typing import Any, get_type_hints

from pydantic import BaseModel

from ..homebox.client import HomeboxGateway
from ..inventory.dispatch import Operation, Permission, Query
from ..inventory.mutations import Mutation


class Exposure(StrEnum):
    BOTH = "both"
    CHAT_ONLY = "chat"
    MCP_ONLY = "mcp"


@dataclass(frozen=True)
class Registration:
    operation: Operation
    exposure: Exposure


def inventory_tool(*, permission: Permission, exposure: Exposure, timeout: int = 60):
    def register(handler: Callable[[Any, Any], Awaitable[BaseModel]]) -> Registration:
        if not isfunction(handler) or not iscoroutinefunction(handler):
            raise ValueError("Expected an async inventory handler")
        name = handler.__name__
        hints = get_type_hints(handler)
        gateway, args = signature(handler).parameters
        params, result = hints[args], hints["return"]
        description = getdoc(handler)
        if (
            not isinstance(permission, Permission)
            or not isinstance(exposure, Exposure)
            or not description
            or timeout <= 0
            or hints[gateway] is not (HomeboxGateway if permission is Permission.READ else Mutation)
            or not issubclass(params, Query)
            or not issubclass(result, BaseModel)
        ):
            raise ValueError(f"Invalid inventory tool contract for {name}")
        return Registration(Operation(name, description, permission, params, result, handler, timeout), exposure)

    return register


DELETES = frozenset({"delete_item", "delete_location", "delete_tag", "delete_attachment"})


def catalog(
    registrations: Iterable[Registration], *, audience: Exposure, writes: bool = False, delete: bool = False
) -> Mapping[str, Operation]:
    if audience not in (Exposure.MCP_ONLY, Exposure.CHAT_ONLY):
        raise ValueError("Select an adapter")
    seen: set[str] = set()
    allowed = {}
    for registration in registrations:
        op = registration.operation
        if op.name in seen:
            raise ValueError(f"Duplicate inventory tool {op.name}")
        seen.add(op.name)
        if registration.exposure not in (Exposure.BOTH, audience):
            continue
        if op.permission is Permission.READ or (
            writes
            and (
                op.permission is Permission.WRITE or (delete and (audience is Exposure.CHAT_ONLY or op.name in DELETES))
            )
        ):
            allowed[op.name] = op
    return MappingProxyType(allowed)


def read_catalog(registrations: Iterable[Registration], *, audience: Exposure) -> Mapping[str, Operation]:
    return catalog(registrations, audience=audience)
