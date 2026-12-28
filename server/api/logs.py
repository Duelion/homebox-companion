"""Authenticated previews and whole-file downloads of installation diagnostics."""

import hashlib
import os
import re
import stat
from collections.abc import Iterator
from datetime import date as Date
from pathlib import Path
from typing import Annotated, BinaryIO, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from homebox_companion.core import logging as app_logging
from homebox_companion.core.logging import APPLICATION, LLM, MCP, Channel

from ..dependencies import require_auth

router = APIRouter(dependencies=[Depends(require_auth)])
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_PREVIEW_BYTES = 512 * 1024
_CHUNK = 64 * 1024


class LogsResponse(BaseModel):
    logs: str
    filename: str | None
    total_lines: int | None
    truncated: bool
    file_id: str | None = None


class Preview(BaseModel):
    lines: int | None = Field(default=None, ge=1, le=2000)
    date: str | None = None
    view: Literal["tail", "full"] = "full"


def _select(channel: Channel, date: str | None) -> Path | None:
    if date is not None:
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date):
                raise ValueError
            Date.fromisoformat(date)
        except ValueError as exc:
            raise HTTPException(400, "Invalid date. Expected YYYY-MM-DD.") from exc
    folder = app_logging.LOG_DIR
    if folder.is_symlink():
        return None
    paths = folder.glob(f"{channel.prefix}_{date or '*'}.log")
    return max((p for p in paths if channel.matches(p)), default=None)


def _open(path: Path) -> BinaryIO:
    try:
        stream = path.open("rb")
        try:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, path.lstat()):
                raise FileNotFoundError
            return stream
        except Exception:
            stream.close()
            raise
    except FileNotFoundError as exc:
        raise HTTPException(404, "Log file no longer available. Refresh and try again.") from exc
    except OSError as exc:
        raise HTTPException(500, "Unable to open the log file.") from exc


def _identity(stream: BinaryIO) -> str:
    # Stable across appends. Never accept a path or an archive name from the client.
    info = os.fstat(stream.fileno())
    identity = f"{info.st_dev}:{info.st_ino}:{getattr(info, 'st_birthtime_ns', 0)}"
    return hashlib.sha256(identity.encode()).hexdigest()[:24]


def _chunks(stream: BinaryIO, size: int) -> Iterator[bytes]:
    while size > 0 and (chunk := stream.read(min(size, _CHUNK))):
        size -= len(chunk)
        yield chunk


def _preview(channel: Channel, response: Response, query: Preview) -> LogsResponse:
    response.headers.update(_HEADERS)
    path = _select(channel, query.date)
    if not path:
        return LogsResponse(logs="", filename=None, total_lines=0, truncated=False)
    limit = query.lines or (300 if channel is MCP else 200)
    try:
        with _open(path) as stream:
            size = stream.seek(0, os.SEEK_END)
            offset = max(0, size - _PREVIEW_BYTES)
            stream.seek(max(0, offset - 1))
            data = stream.read(size - stream.tell())
            if offset:
                # Drop a partial first line before decoding, including any split UTF-8.
                data = data.partition(b"\n")[2]
            lines = data.splitlines(keepends=True)
            total: int | None = len(lines)
            extra = {}
            if query.view == "tail":
                extra["file_id"] = _identity(stream)
                if offset:
                    total = None
            elif offset:
                # Existing clients expect an exact count. Scan in bounded blocks off the event loop.
                stream.seek(size - 1)
                partial = stream.read(1) != b"\n"
                stream.seek(0)
                total = sum(block.count(b"\n") for block in _chunks(stream, size)) + int(partial)
            return LogsResponse(
                logs=b"".join(lines[-limit:]).decode("utf8", errors="replace"),
                filename=path.name,
                total_lines=total,
                truncated=bool(offset) or len(lines) > limit,
                **extra,
            )
    except OSError as exc:
        raise HTTPException(500, "Unable to read the log file.") from exc


def _download(channel: Channel, date: str | None, file_id: str | None) -> StreamingResponse:
    path = _select(channel, date)
    if not path:
        raise HTTPException(404, "No log file available.")
    stream = _open(path)
    try:
        if file_id is not None and file_id != _identity(stream):
            raise HTTPException(409, "The log rotated. Refresh the preview before downloading.")
        size = os.fstat(stream.fileno()).st_size

        def body() -> Iterator[bytes]:
            with stream:
                yield from _chunks(stream, size)

        return StreamingResponse(
            body(),
            media_type="application/x-ndjson" if channel.structured else "text/plain",
            headers={
                **_HEADERS,
                "Content-Disposition": f'attachment; filename="{path.name}"',
                "Content-Length": str(size),
            },
        )
    except Exception:
        stream.close()
        raise


@router.get("/logs", response_model_exclude_unset=True)
def get_logs(response: Response, query: Annotated[Preview, Query()]) -> LogsResponse:
    return _preview(APPLICATION, response, query)


@router.get("/logs/download")
def download_logs(date: str | None = None, file_id: str | None = None) -> StreamingResponse:
    return _download(APPLICATION, date, file_id)


@router.get("/logs/llm-debug", response_model_exclude_unset=True)
def get_llm_debug_logs(response: Response, query: Annotated[Preview, Query()]) -> LogsResponse:
    return _preview(LLM, response, query)


@router.get("/logs/llm-debug/download")
def download_llm_debug_logs(date: str | None = None, file_id: str | None = None) -> StreamingResponse:
    return _download(LLM, date, file_id)


@router.get("/logs/mcp", response_model_exclude_unset=True)
def get_mcp_activity(response: Response, query: Annotated[Preview, Query()]) -> LogsResponse:
    return _preview(MCP, response, query)


@router.get("/logs/mcp/download")
def download_mcp_activity(date: str | None = None, file_id: str | None = None) -> StreamingResponse:
    return _download(MCP, date, file_id)
