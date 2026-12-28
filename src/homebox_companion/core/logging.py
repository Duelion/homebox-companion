"""Application diagnostics and private, single-line activity records."""

from __future__ import annotations

import json
import re
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from loguru import logger

from .config import Settings, settings
from .redaction import redact_sensitive, redact_value, register_secrets

if TYPE_CHECKING:
    import loguru

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")
LOG_DIR = Path("logs").absolute()
MAX_EVENT_BYTES = 64 * 1024
_level = 20
vision_content_enabled = False


def get_log_level_value() -> int:
    return _level


def _unavailable() -> None:
    # Never pass the failed record or the sink exception to another logger.
    with suppress(Exception):
        print("Companion log output unavailable", file=sys.stderr)


@contextmanager
def diagnostic_guard() -> Generator[None]:
    """A failed diagnostic must never replace an operation's result or exception."""
    try:
        yield
    except Exception:
        _unavailable()


@dataclass
class Channel:
    name: str
    prefix: str
    max_bytes: int
    days: int
    structured: bool = True

    def matches(self, path: Path, *, archives: bool = False) -> bool:
        suffix = r"(?:\.\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d_\d{6}(?:\.\d+)?)?" if archives else ""
        match = re.fullmatch(rf"{self.prefix}_(\d{{4}}-\d\d-\d\d){suffix}\.log", path.name, re.ASCII)
        if not match or path.is_symlink() or not path.is_file():
            return False
        try:
            date.fromisoformat(match[1])
        except ValueError:
            return False
        return True

    def prune(self, folder: Path) -> None:
        cutoff = time.time() - self.days * 86400
        for path in folder.glob(f"{self.prefix}_*.log"):
            # A download can temporarily lock one file on Windows.
            try:
                if self.matches(path, archives=True) and path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except OSError:
                _unavailable()


APPLICATION = Channel("application", "homebox_companion", 50_000_000, 7, False)
LLM = Channel("llm", "llm_debug", 10_000_000, 3)
MCP = Channel("mcp", "mcp", 10_000_000, 7)


def _ensure_directory(folder: Path) -> None:
    if folder.is_symlink():
        raise OSError("Log directory must not be a symlink")
    if not folder.is_dir():
        folder.mkdir(exist_ok=True, mode=0o700)


class _FileSink:
    """Loguru serializes each sink. Open only when an event arrives, including after a failed write."""

    def __init__(self, channel: Channel):
        self.channel = channel
        self.folder = LOG_DIR
        self.day = datetime.now().date()

    def accepts(self, record: loguru.Record) -> bool:
        return record["extra"].get("channel", "application") == self.channel.name

    def write(self, message: loguru.Message) -> None:
        with diagnostic_guard():
            now = message.record["time"]
            day = now.date()
            path = self.folder / f"{self.channel.prefix}_{day}.log"
            _ensure_directory(self.folder)
            if path.is_symlink():
                raise OSError
            data = message.encode("utf-8")
            size = path.stat().st_size if path.exists() else 0
            rotate = size > 0 and size + len(data) > self.channel.max_bytes
            if rotate:
                archive = path.with_suffix(f".{now:%Y-%m-%d_%H-%M-%S_%f}.log")
                if archive.exists() or archive.is_symlink():
                    raise OSError
                try:
                    path.rename(archive)
                except PermissionError:
                    # Windows can prevent a rename during a download. Append this
                    # event to the active file and retry rotation on the next write.
                    rotate = False
            if rotate or day != self.day:
                self.day = day
                self.channel.prune(self.folder)
            with path.open("ab") as output:
                output.write(data)


def emit_event(channel: Literal["llm", "mcp"], event: str, fields: dict, *, warning: bool = False) -> None:
    """Keep serialization and output failures outside the operation's result."""
    with diagnostic_guard():
        level = "WARNING" if warning else "INFO"
        envelope = {
            "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "request_id": redact_sensitive(request_id_var.get()),
            "channel": channel,
            "level": level,
            "event": event,
        }
        line = json.dumps(
            {**redact_value(fields), **envelope}, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        if len(line.encode("utf-8")) > MAX_EVENT_BYTES:
            line = json.dumps({**envelope, "omitted": "event too large"})
        logger.bind(channel=channel).log(level, line)


def _patcher(record: dict) -> None:
    extra = record["extra"]
    if "channel" in extra:
        return  # emit_event has already redacted the structured fields.
    extra["request_id"] = redact_sensitive(str(extra.get("request_id", "-")))
    record["message"] = redact_sensitive(record["message"])
    if record["exception"]:
        # Keep the type chain, never exception values, source lines or locals.
        exc = record["exception"].value
        seen = set()
        while exc is not None and id(exc) not in seen:
            seen.add(id(exc))
            record["message"] += f" ({type(exc).__name__})"
            exc = exc.__cause__ or exc.__context__
        record["exception"] = None


def setup_logging(config: Settings = settings, static_directory: Path | None = None) -> None:
    """Configure one process-wide logging policy from the running app."""
    global LOG_DIR, _level, vision_content_enabled
    logger.remove()
    LOG_DIR = Path.cwd().resolve() / "logs"
    if static_directory and LOG_DIR.is_relative_to(static_directory):
        LOG_DIR = static_directory.parent / f"{static_directory.name}-logs"
    register_secrets(
        config.llm_api_key,
        config.openai_api_key,
        config.homebox_api_key,
        config.mcp_read_only_token,
        config.mcp_read_write_token,
    )
    try:
        _level = logger.level(config.log_level.upper()).no
    except ValueError:
        _level = 20
    vision_content_enabled = config.vision_log_content_enabled
    logger.configure(patcher=_patcher)  # ty: ignore
    try:
        _ensure_directory(LOG_DIR)
    except OSError:
        _unavailable()

    logger.add(
        sys.stderr,
        format=(
            "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | "
            "<cyan>{extra[request_id]:>12}</cyan> | "
            "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - "
            "<level>{message}</level>"
        ),
        level=_level,
        filter=lambda record: "channel" not in record["extra"],
        colorize=True,
        diagnose=False,
        backtrace=False,
    )
    for channel in (APPLICATION, LLM, MCP):
        if not LOG_DIR.is_symlink():
            channel.prune(LOG_DIR)
        sink = _FileSink(channel)
        logger.add(
            sink.write,
            filter=sink.accepts,
            format="{message}"
            if channel.structured
            else (
                "{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {extra[request_id]:>12} | "
                "{name}:{function}:{line} - {message}"
            ),
            level=0 if channel is LLM else _level,
            catch=not channel.structured,
            diagnose=False,
            backtrace=False,
        )
