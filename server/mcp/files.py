"""Single-worker, single-use file targets for the experimental MCP files extension."""

import asyncio
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import mcp_types as types
from mcp.server.context import ServerRequestContext
from starlette.requests import Request
from starlette.responses import Response

from homebox_companion.homebox.client import HomeboxGateway
from homebox_companion.inventory.commands import AttachmentTarget, entity
from homebox_companion.inventory.dispatch import Operation, QueryError
from homebox_companion.inventory.files import FORMATS, Download, Upload, member, verify
from homebox_companion.inventory.mutations import Mutation, reserve
from homebox_companion.inventory.receipts import Outcome, Receipts, fingerprint

IDENT = "io.modelcontextprotocol/files"
TTL = 300
DIRECTIONS = {"get_attachment": "download", "upload_attachment": "upload"}


def supports(ctx: ServerRequestContext, name: str) -> bool:
    if name not in DIRECTIONS:
        return True
    if ctx.protocol_version != "2026-07-28":
        return False
    caps: Any = (ctx.meta or {}).get("io.modelcontextprotocol/clientCapabilities")
    extensions = caps.get("extensions") if isinstance(caps, dict) else None
    settings = extensions.get(IDENT) if isinstance(extensions, dict) else None
    return isinstance(settings, dict) and settings.get(DIRECTIONS[name]) == {}


def owner(gateway: HomeboxGateway) -> str:
    return fingerprint([gateway.base_url, gateway.access.identity_scope, gateway.access.group_id])


@dataclass
class Transfer:
    owner: str
    params: Upload | AttachmentTarget
    ticket: str
    timer: asyncio.TimerHandle
    key: UUID | None = None
    content: bytes | None = None
    busy: bool = False


class Transfers:
    def __init__(self):
        self.active: dict[str, Transfer] = {}
        self.slots = asyncio.Semaphore(2)
        self.committing: set[str] = set()

    def discard(self, state: str) -> None:
        entry = self.active.pop(state, None)
        if entry:
            entry.timer.cancel()

    def close(self) -> None:
        for state in list(self.active):
            self.discard(state)

    def issue(
        self,
        gateway: HomeboxGateway,
        params: Upload | AttachmentTarget,
        *,
        key: UUID | None = None,
        download: Download | None = None,
        issued: list[str] | None = None,
    ):
        if len(self.active) + len(self.committing) >= 8:
            raise QueryError("Transfer capacity reached. Retry later.")
        state = secrets.token_urlsafe(32)
        ticket = secrets.token_urlsafe(32)
        timer = asyncio.get_running_loop().call_later(TTL, self.discard, state)
        self.active[state] = Transfer(
            owner(gateway), params, ticket, timer, key, download.content if download else None
        )
        if issued is not None:
            issued.append(state)
        headers = {"X-HBC-Transfer": ticket}
        target: dict[str, Any] = {
            "path": "/files",
            "headers": headers,
            "credentials": "include",
            "expiresAt": (datetime.now(UTC) + timedelta(seconds=TTL)).isoformat(),
        }
        if isinstance(params, Upload):
            headers["Content-Type"] = params.file.mimeType
            target["fileId"] = params.file.id
        elif download:
            target.update(
                name="attachment" + FORMATS[download.mime_type], size=download.size, mimeType=download.mime_type
            )
        return state, target

    async def fetch(
        self, op: Operation, gateway: HomeboxGateway, args: dict[str, Any], issued: list[str] | None = None
    ):
        p = AttachmentTarget.model_validate(args)
        if self.slots.locked():
            raise QueryError("Transfers busy.")
        async with self.slots, asyncio.timeout(op.timeout):
            file = Download.model_validate(await op.handler(gateway, p))
            _, target = self.issue(gateway, p, download=file, issued=issued)
            return file.model_dump(), {IDENT: {"downloads": [target]}}

    async def prepare(
        self,
        op: Operation,
        gateway: HomeboxGateway,
        args: dict[str, Any],
        receipts: Receipts,
        key: UUID,
        state: str | None,
        issued: list[str] | None = None,
    ) -> bytes | Outcome | types.InputRequiredResult:
        p = Upload.model_validate(args)
        if state is not None:
            entry = self.active.get(state)
            if not entry or entry.owner != owner(gateway) or entry.key != key or entry.params != p or not entry.content:
                raise QueryError("Invalid, missing or expired transfer. Start a fresh call with the same key.")
            self.discard(state)
            verify(p.file, entry.content)
            return entry.content
        replay = reserve(Mutation(gateway, receipts, str(key)), op, p, "external-writer", lookup_only=True)
        if replay is not None:
            return replay
        await entity(gateway, p.item_id, location=False)
        state, target = self.issue(gateway, p, key=key, issued=issued)
        return types.InputRequiredResult(request_state=state, meta={IDENT: {"uploads": [target]}})

    async def serve(self, request: Request, bind) -> Response:
        tickets = request.headers.getlist("x-hbc-transfer")
        if len(tickets) != 1 or self.slots.locked():
            return Response(status_code=404)
        for handle, entry in self.active.items():
            if secrets.compare_digest(entry.ticket.encode(), tickets[0].encode()):
                state = handle
                break
        else:
            return Response(status_code=404)
        p = entry.params
        if entry.busy or request.method != ("PUT" if isinstance(p, Upload) else "GET"):
            return Response(status_code=404)
        entry.busy = True
        staged = False
        try:
            async with self.slots, asyncio.timeout(60):
                gateway = await bind()
                if entry.owner != owner(gateway):
                    return Response(status_code=403)
                if isinstance(p, Upload):
                    if (
                        entry.content is not None
                        or request.headers.get("content-type") != p.file.mimeType
                        or "content-encoding" in request.headers
                    ):
                        return Response(status_code=400)
                    data = bytearray()
                    async for chunk in request.stream():
                        if len(data) + len(chunk) > p.file.size:
                            return Response(status_code=413)
                        data.extend(chunk)
                    verify(p.file, bytes(data))
                    if state not in self.active:
                        return Response(status_code=410)
                    entry.content = bytes(data)
                    staged = True
                    return Response(status_code=204)
                await member(gateway, p)
                if state not in self.active:
                    return Response(status_code=410)
                return Response(
                    entry.content,
                    media_type="application/octet-stream",
                    headers={
                        "Cache-Control": "no-store",
                        "Content-Disposition": "attachment",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
        except Exception:
            return Response(status_code=400)
        finally:
            if not staged:
                self.discard(state)
