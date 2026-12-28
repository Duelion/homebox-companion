"""Typed inventory contracts. Callers supply a verified, collection-bound gateway."""

import asyncio
import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from ..homebox.client import HomeboxGateway


class Permission(StrEnum):
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    def intent(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude_unset=True)


class QueryError(Exception):
    """A deliberately public inventory error. Never include upstream data."""


@dataclass(frozen=True)
class Operation:
    name: str
    description: str
    permission: Permission
    params: type[Query]
    result: type[BaseModel]
    handler: Callable[[Any, Any], Awaitable[BaseModel]]
    timeout: int = 60
    scan: bool = False


# Allow room for both the structured object and a JSON-escaped text copy.
RESULT_BYTES = 192 * 1024


def encoded_size(data: dict[str, Any]) -> int:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    # SDK wire JSON escapes non-ASCII characters in both copies, including
    # surrogate pairs. The second copy also escapes the inner JSON syntax.
    return len(json.dumps(data, ensure_ascii=True)) + len(json.dumps(raw, ensure_ascii=True))


async def dispatch_read(
    allowed: Mapping[str, Operation],
    name: str,
    arguments: dict[str, Any],
    bind: Callable[[], Awaitable[HomeboxGateway]],
) -> dict[str, Any]:
    """Resolve only explicitly permitted queries, before touching the upstream."""
    operation = allowed.get(name)
    if operation is None or operation.permission is not Permission.READ or operation.name != name:
        raise QueryError("Unknown query.")
    params = operation.params.model_validate(arguments)
    async with asyncio.timeout(operation.timeout):
        gateway = await bind()
        try:
            result = operation.result.model_validate(await operation.handler(gateway, params))
        except ValidationError:
            raise QueryError("Invalid or incomplete inventory response.") from None
        data = result.model_dump(mode="json", by_alias=True)
        if encoded_size(data) + 1024 > RESULT_BYTES:
            raise QueryError("Result exceeds the size limit. Narrow the filters or request fewer evidence rows.")
        return data
