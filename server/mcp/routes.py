"""Reserve the MCP namespace ahead of browser CORS, routing and static files."""

from __future__ import annotations

import hmac
import time
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from loguru import logger
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..api.auth import RateLimiter
from .activity import record

READER = "/mcp/read-only"
WRITER = "/mcp/read-write"


@asynccontextmanager
async def mcp_lifespan(app: FastAPI):
    settings = app.state.settings
    app.state.profiles = {}
    if not (settings.mcp_read_only_enabled or settings.mcp_read_write_enabled):
        yield
        return
    if settings.demo_mode or settings.homebox_api_key is None:
        logger.warning("MCP unavailable. Check HBC_HOMEBOX_API_KEY and demo mode.")
        yield
        return
    from .server import Profile

    if (
        settings.mcp_read_only_enabled
        and settings.mcp_read_write_enabled
        and settings.mcp_read_only_token
        and settings.mcp_read_only_token == settings.mcp_read_write_token
    ):
        logger.warning("Both MCP profiles share a bearer token. Readers can also authorize writes.")
    async with AsyncExitStack() as stack:
        for path, enabled, token in (
            (READER, settings.mcp_read_only_enabled, settings.mcp_read_only_token),
            (WRITER, settings.mcp_read_write_enabled, settings.mcp_read_write_token),
        ):
            if not enabled:
                continue
            if token is None:
                logger.warning("MCP {} has no bearer token. Anyone reaching it has full access to this profile.", path)
                if path == WRITER and settings.mcp_read_write_allow_delete:
                    logger.warning("Tokenless MCP writer allows permanent deletion.")
            profile = Profile(app, path, token)
            await stack.enter_async_context(profile.server.session_manager.run())
            stack.callback(profile.close)
            app.state.profiles[path] = profile
        try:
            yield
        finally:
            app.state.profiles = {}


class MCPRoutes:
    """Dispatch exact MCP paths directly to the SDK without browser middleware."""

    def __init__(self, app: ASGIApp):
        self.app = app
        self.limiters = {READER: RateLimiter(), WRITER: RateLimiter()}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] == "http" and (path == "/api/mcp" or path.startswith("/api/mcp/")):
            await Response(status_code=404)(scope, receive, send)
            return
        if scope["type"] != "http" or not (path == "/mcp" or path.startswith("/mcp/")):
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        transfer = path.endswith("/files")
        path = path.removesuffix("/files")
        profile = getattr(request.app.state, "profiles", {}).get(path)
        if profile is None:
            await Response(status_code=404)(scope, receive, send)
            return

        denied = await profile.guard.validate_request(request)
        if denied is not None:
            record(path, "transport", "denied", http_status=denied.status_code, warning=True)
            await denied(scope, receive, send)
            return
        try:
            self.limiters[path].check(request, limit=120)
        except HTTPException as exc:
            delay = int((exc.headers or {})["Retry-After"])
            record(path, "transport", "rate_limited", http_status=429, retry_after_seconds=delay, warning=True)
            await JSONResponse(
                {
                    "code": "rate_limited",
                    "source": "homebox_companion",
                    "retryable": True,
                    "retry_after_seconds": delay,
                    "message": exc.detail,
                },
                status_code=exc.status_code,
                headers=exc.headers,
            )(scope, receive, send)
            return
        token = profile.token
        if token is not None:
            headers = request.headers.getlist("authorization")
            scheme, _, secret = headers[0].partition(" ") if len(headers) == 1 else ("", "", "")
            if scheme.lower() != "bearer" or not hmac.compare_digest(
                secret.encode(), token.get_secret_value().encode()
            ):
                record(path, "transport", "unauthorized", http_status=401, warning=True)
                await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
                return
        if "x-group-id" in request.headers or "x-tenant" in request.headers or scope.get("query_string"):
            record(path, "transport", "invalid_request", http_status=400)
            await Response(status_code=400)(scope, receive, send)
            return
        if transfer:
            started = time.monotonic()
            action = {"GET": "download", "PUT": "upload"}.get(request.method, "transport")
            status = 0
            try:
                response = await profile.transfers.serve(request, profile.bind)
                await response(scope, receive, send)
                status = response.status_code
            finally:
                record(
                    path,
                    action,
                    "ok" if 200 <= status < 300 else "transfer_failed",
                    http_status=status or None,
                    duration_ms=round(1000 * (time.monotonic() - started)),
                )
            return
        # SDK callbacks receive the Starlette request for this ASGI scope.
        # Tickets only survive a successful delivery of the issuing response.
        issued: list[str] = []
        request.state.issued_transfers = issued
        delivered = disconnected = False
        status = 0

        async def watch() -> Message:
            nonlocal disconnected
            event = await receive()
            if event["type"] == "http.disconnect" and not delivered:
                disconnected = True
            return event

        async def respond(event: Message) -> None:
            nonlocal delivered, status
            if event["type"] == "http.response.start":
                status = event["status"]
            await send(event)
            if event["type"] == "http.response.body" and not event.get("more_body"):
                delivered = 200 <= status < 300 and not disconnected

        try:
            await profile.http(scope, watch, respond)
        finally:
            if not delivered:
                for state in issued:
                    profile.transfers.discard(state)
