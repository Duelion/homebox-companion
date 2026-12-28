"""Homebox log authorization and forward-only credential redaction."""

from __future__ import annotations

import io
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from loguru import logger

from homebox_companion.core import logging as app_logging
from homebox_companion.core.config import Settings
from homebox_companion.core.exceptions import LLMServiceError
from homebox_companion.core.redaction import redact_sensitive, register_secrets
from homebox_companion.homebox.client import HomeboxClient
from server.api import logs
from server.app import create_app

_PATHS = (
    "/api/logs",
    "/api/logs/download",
    "/api/logs/llm-debug",
    "/api/logs/llm-debug/download",
    "/api/logs/mcp",
    "/api/logs/mcp/download",
)


@asynccontextmanager
async def client_for(*, upstream_status=200, api_key=None):
    settings = Settings(_env_file=None, homebox_api_key=api_key)
    app = create_app(settings)
    async with HomeboxClient(
        base_url="http://homebox.test/api/v1",
        transport=httpx.MockTransport(lambda _: httpx.Response(upstream_status, json={"id": "member"})),
        allow_cookies=False,
    ) as homebox:
        app.state.homebox_client = homebox
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://companion.test",
            headers={"Authorization": "Bearer session"},
        ) as client:
            yield client


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("api_key,expected", [(None, 401), ("hb_synthetic-key", 502)])
async def test_log_routes_revalidate_revoked_homebox(path, api_key, expected):
    async with client_for(upstream_status=401, api_key=api_key) as client:
        response = await client.get(path)
    assert response.status_code == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("date", [None, "2026-10-23"])
@pytest.mark.parametrize("api_key", [None, "hb_synthetic-key"])
async def test_historical_logs_remain_unchanged_and_homebox_readable(path, date, api_key, monkeypatch, tmp_path):
    monkeypatch.setattr(logs.app_logging, "LOG_DIR", tmp_path)
    original = b'{"historical": "synthetic-old-key", "api_key": "kept-exactly"}\n'
    paths = [tmp_path / f"{prefix}2026-10-23.log" for prefix in ("homebox_companion_", "llm_debug_", "mcp_")]
    for log_path in paths:
        log_path.write_bytes(original)
    async with client_for(api_key=api_key) as client:
        response = await client.get(path, params={"date": date} if date else {})
    assert response.status_code == 200
    if path.endswith("download"):
        assert response.content == original
    else:
        assert response.json()["logs"].encode() == original
    assert all(log_path.read_bytes() == original for log_path in paths)


@pytest.mark.parametrize("secret", ["q7!x", "synthetic-" + "long-key-value-" * 30])
def test_redacts_full_and_truncated_configured_values(secret):
    register_secrets(secret)
    assert secret not in redact_sensitive(f"error {secret}")
    if len(secret) > 112:
        assert secret[:8] not in redact_sensitive(f"error {secret[:112]}...")


def test_redacts_quoted_credentials_and_preserves_jsonl():
    entry = {"password": 'secret with "quote"', "content": 'api_key="unknown-key" password=other'}
    result = redact_sensitive(json.dumps(entry) + "\n")
    parsed = json.loads(result)
    assert parsed["password"] == "[REDACTED]"
    assert "unknown-key" not in parsed["content"]
    assert "other" not in parsed["content"]
    assert result.endswith("\n")


def test_short_configured_secret_cannot_hide_other_credential_labels():
    register_secrets("key")
    result = redact_sensitive('api_key="unregistered-credential" Authorization: Bearer z9V2mN8-unknown')
    assert "unregistered-credential" not in result
    assert "z9V2mN8-unknown" not in result


def test_overlapping_configured_prefixes_consume_the_entire_matching_fragment():
    first = "p4zM8tV2-" + "first-key-material" * 20
    second = "p4zM8tV2-" + "second-key-material" * 10
    register_secrets(first, second)
    assert redact_sensitive(second) == "[REDACTED]"
    assert redact_sensitive(second[:112]) == "[REDACTED]"


def test_sinks_disable_diagnostic_locals_and_redact_exception_chains(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    output = io.StringIO()
    monkeypatch.setattr(app_logging.sys, "stderr", output)
    key = "z8vQ2mR9-synthetic-" + "longvalue" * 30
    register_secrets(key)
    app_logging.setup_logging()
    try:

        def fail():
            private_local = "PRIVATE-LOCAL-SENTINEL"
            try:
                raise ValueError(key[:112])
            except ValueError as cause:
                raise RuntimeError("Authorization: Bearer synthetic-credential") from cause
            return private_local

        try:
            fail()
        except RuntimeError:
            logger.exception("forced failure")
        token = app_logging.request_id_var.set("llm-123")
        try:
            app_logging.emit_event("llm", "test", {"api_key": key})
        finally:
            app_logging.request_id_var.reset(token)
    finally:
        logger.remove()
        logger.configure(patcher=None)
    emitted = output.getvalue() + "".join(
        path.read_text(encoding="utf-8") for path in (tmp_path / "logs").glob("*.log")
    )
    assert "PRIVATE-LOCAL-SENTINEL" not in emitted
    assert key[:8] not in emitted
    assert "synthetic-credential" not in emitted
    assert "forced failure" in emitted
    assert "ValueError" in emitted
    llm_path = next((tmp_path / "logs").glob("llm_debug_*.log"))
    assert json.loads(llm_path.read_text(encoding="utf-8"))["request_id"] == "llm-123"


@pytest.mark.asyncio
async def test_provider_failure_has_safe_domain_error(monkeypatch, tmp_path):
    # Import the module rather than the public completion function.
    import importlib

    module = importlib.import_module("homebox_companion.ai.json_completion")
    secret = "provider-failure-sentinel-" + "secretvalue" * 20
    completion = AsyncMock(side_effect=RuntimeError(secret))
    monkeypatch.setattr(module, "get_router", lambda: SimpleNamespace(acompletion=completion))
    monkeypatch.setattr(module, "is_rate_limiting_enabled", lambda: False)
    with pytest.raises(LLMServiceError) as caught:
        await module.json_completion([{"role": "user", "content": "test"}])
    assert secret not in str(caught.value)
    assert "provider request failed" in str(caught.value)
    assert caught.value.user_message == str(caught.value)

    app = create_app(Settings(_env_file=None), static_directory=str(tmp_path / "absent-static"))

    @app.get("/api/test-provider-failure")
    async def forced_failure():
        await module.json_completion([{"role": "user", "content": "test"}])

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://companion.test") as client:
        response = await client.get("/api/test-provider-failure", headers={"X-Request-ID": "safe-correlation-123"})
    assert response.status_code == 502
    assert response.json()["code"] == "LLM_UNAVAILABLE"
    assert response.headers["X-Request-ID"] == "safe-correlation-123"
    assert "provider request failed" in response.json()["detail"]
    assert secret not in response.text


@pytest.mark.asyncio
async def test_activity_tail_selects_current_log_and_guards_downloads(monkeypatch, tmp_path):
    monkeypatch.setattr(logs.app_logging, "LOG_DIR", tmp_path)
    async with client_for() as client:
        path = "/api/logs/mcp"
        assert (await client.get(path)).json()["filename"] is None
        assert (await client.get(path + "/download")).status_code == 404
        for target in (path, path + "/download"):
            assert (await client.get(target, params={"date": "../private"})).status_code == 400
        assert (await client.get(path, params={"lines": 2001})).status_code == 422
        (tmp_path / "mcp_2026-01-01.log").write_text("old")
        (tmp_path / "mcp_2026-01-02.2026-01-02_12-00-00.log").write_text("rotated")
        (tmp_path / "mcp_2026-01-02.log").write_bytes(b"1\n2\n3\n")
        result = await client.get(path, params={"lines": 2})
        assert result.headers["cache-control"] == "no-store"
        assert result.json() == {
            "logs": "2\n3\n",
            "total_lines": 3,
            "truncated": True,
            "filename": "mcp_2026-01-02.log",
        }
        downloaded = await client.get(path + "/download")
        assert downloaded.content == b"1\n2\n3\n"
        assert downloaded.headers["content-type"] == "application/x-ndjson"
        assert (await client.get(path + "/download", params={"date": "2026-01-01"})).text == "old"


def test_mcp_rotates_at_size_and_expires_old_files_only_in_its_own_sink(tmp_path, monkeypatch):
    import os
    import time

    from server.mcp.activity import record

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app_logging.MCP, "max_bytes", 240)
    app_logging.setup_logging()
    try:
        folder = tmp_path / "logs"
        assert not list(folder.glob("mcp_*.log"))
        old = folder / "mcp_2001-01-01.log"
        old.write_text("expired")
        other = folder / "llm_debug_2001-01-01.log"
        other.write_text("preserved")
        past = time.time() - 8 * 86400
        for path in [old, other]:
            os.utime(path, (past, past))
        record("/mcp/read-only", "transport", "denied")
        record("/mcp/read-only", "transport", "unauthorized")
        assert not old.exists() and other.read_text() == "preserved"
        assert sorted(json.loads(p.read_text())["result"] for p in folder.glob("mcp_*.log")) == [
            "denied",
            "unauthorized",
        ]
    finally:
        logger.remove()


@pytest.mark.parametrize("prefix,path", [("homebox_companion", ""), ("llm_debug", "/llm-debug"), ("mcp", "/mcp")])
@pytest.mark.asyncio
async def test_bounded_tail_and_download_identity(prefix, path, tmp_path, monkeypatch):
    monkeypatch.setattr(app_logging, "LOG_DIR", tmp_path)
    file = tmp_path / f"{prefix}_2026-01-02.log"
    file.write_bytes(("ñ" * 300_000 + "\nlast 😀\n").encode())
    (tmp_path / f"{prefix}_2026-01-03.2026-01-03_13-00-00_000001.log").write_bytes(b"archive")
    url = "/api/logs" + path
    async with client_for() as client:
        response = await client.get(url, params={"view": "tail"})
        assert response.headers["cache-control"] == "no-store"
        tail = response.json()
        assert tail["logs"] == "last 😀\n" and tail["total_lines"] is None and tail["truncated"]
        assert (await client.get(url)).json()["total_lines"] == 2
        params = {"file_id": tail["file_id"], "date": "2026-01-02"}
        with file.open("ab") as output:
            output.write(b"more\n")
        download = await client.get(url + "/download", params=params)
        assert download.content == file.read_bytes()
        assert download.headers["x-content-type-options"] == "nosniff"
        file.rename(tmp_path / "previous")
        file.write_bytes(b"replacement")
        assert (await client.get(url + "/download", params=params)).status_code == 409
        assert (await client.get(url, params={"date": "2026-02-31"})).status_code == 400


def test_failed_structured_sink_does_not_dump_record(tmp_path, monkeypatch, capsys):
    from homebox_companion.core.llm_logging import log_interaction

    monkeypatch.chdir(tmp_path)
    (tmp_path / "logs").write_text("directory unavailable")
    app_logging.setup_logging(Settings(_env_file=None, log_level="TRACE", log_llm_content=True))
    try:
        log_interaction([], "PRIVATE_RESPONSE", 25, "model", interaction="vision_completion")
        app_logging.emit_event("mcp", "test", {"sensitive": "PRIVATE_ARGUMENT", "bad": object()})
        logger.info("ordinary event")
    finally:
        logger.remove()
    err = capsys.readouterr().err
    assert "unavailable" in err
    assert "PRIVATE_" not in err and "Record was:" not in err


def test_retention_on_startup_only_removes_owned_names(tmp_path, monkeypatch):
    import os
    import time

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "logs"
    folder.mkdir()
    files = [
        "llm_debug_2001-01-01.log",
        "llm_debug_2001-01-01.2001-01-01_13-00-00_000001.log",
        "mcp_2001-01-01.log",
        "homebox_companion_2001-01-01.log",
        "llm_debug_other.log",
        "llm_debug_2001-01-01.backup.log",
    ]
    past = time.time() - 4 * 86400
    for name in files:
        (folder / name).touch()
        os.utime(folder / name, (past, past))
    app_logging.setup_logging()
    logger.remove()
    assert sorted(p.name for p in folder.iterdir()) == sorted(files[2:])


@pytest.mark.asyncio
async def test_even_trace_with_vision_opt_in_keeps_chat_metadata_only(tmp_path, monkeypatch, capsys):
    from chat_helpers import chat_tools

    from homebox_companion.chat.orchestrator import ChatOrchestrator, LLMClient
    from homebox_companion.chat.session import ChatSession

    async def stream():
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="PRIVATE_REPLY"))])
        yield SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15))

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(LLMClient, "get_resolved_model", lambda: "synthetic")
    session = ChatSession()
    orchestrator = ChatOrchestrator(session=session, executor=chat_tools())
    app_logging.setup_logging(Settings(_env_file=None, log_level="TRACE", log_llm_content=True))
    try:
        response = orchestrator._handle_stream(
            stream(),
            [{"function": {"description": "PRIVATE_SCHEMA"}}],
            [{"role": "user", "content": "PRIVATE_REQUEST"}],
        )
        assert [event async for event in response]
        assert session.messages[-1].content == "PRIVATE_REPLY"
    finally:
        logger.remove()
    folder = tmp_path / "logs"
    assert "PRIVATE_" not in capsys.readouterr().err + "".join(
        path.read_text(encoding="utf8") for path in folder.glob("*.log")
    )
    event = json.loads(next(folder.glob("llm_debug_*.log")).read_text(encoding="utf8"))
    assert event["interaction"] == "chat" and event["total_tokens"] == 15
    assert event["request"] == {"message_count": 1, "tool_count": 1}
    assert event["response"]["content_length"] == len("PRIVATE_REPLY")


def test_all_sinks_roll_at_server_midnight_and_by_byte_size(tmp_path, monkeypatch):
    from datetime import datetime

    monkeypatch.chdir(tmp_path)
    channels = (app_logging.APPLICATION, app_logging.MCP, app_logging.LLM)
    for channel in channels:
        monkeypatch.setattr(channel, "max_bytes", 1)
    app_logging.setup_logging()
    try:
        for day in (1, 2, 2):
            local = datetime(2026, 12, day, 12).astimezone()
            fixed = logger.patch(lambda record, moment=local: record.update(time=moment))
            fixed.info("message")
            for name in ("mcp", "llm"):
                fixed.bind(channel=name).info('{"event":"sample"}')
    finally:
        logger.remove()
    folder = tmp_path / "logs"
    for channel in channels:
        assert (folder / f"{channel.prefix}_2026-12-01.log").exists()
        assert (folder / f"{channel.prefix}_2026-12-02.log").exists()
        assert len(list(folder.glob(f"{channel.prefix}_2026-12-02.*.log"))) == 1


@pytest.mark.asyncio
async def test_static_root_cannot_serve_active_or_legacy_logs(monkeypatch, tmp_path):
    static = tmp_path / "public"
    folder = static / "logs"
    folder.mkdir(parents=True)
    (folder / "mcp_2026-01-01.log").write_text("PRIVATE_HISTORY")
    monkeypatch.chdir(static)
    app = create_app(Settings(_env_file=None), static_directory=str(static))
    app_logging.setup_logging(app.state.settings, app.state.static_directory)
    try:
        logger.info("test")
        assert not app_logging.LOG_DIR.is_relative_to(static)
        assert list(app_logging.LOG_DIR.glob("homebox_companion*.log"))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://companion.test"
        ) as client:
            response = await client.get("/logs/mcp_2026-01-01.log")
            assert response.status_code == 404 and "PRIVATE_HISTORY" not in response.text
    finally:
        logger.remove()


@pytest.mark.asyncio
async def test_symlink_never_selected_or_pruned(tmp_path, monkeypatch):
    monkeypatch.setattr(app_logging, "LOG_DIR", tmp_path)
    original = tmp_path / "private.txt"
    original.write_text("PRIVATE")
    link = tmp_path / "llm_debug_2026-01-01.log"
    try:
        link.symlink_to(original)
    except OSError:
        pytest.skip("System does not allow symbolic links")
    async with client_for() as client:
        assert (await client.get("/api/logs/llm-debug")).json()["filename"] is None
        assert (await client.get("/api/logs/llm-debug/download")).status_code == 404
    monkeypatch.setattr(app_logging.LLM, "days", -1)
    app_logging.LLM.prune(tmp_path)
    assert link.is_symlink() and original.read_text() == "PRIVATE"


@pytest.mark.asyncio
@pytest.mark.parametrize("status,level", [(404, "INFO"), (200, "DEBUG")])
async def test_chat_asset_lookup_excludes_paths(status, level, tmp_path, monkeypatch, capsys):
    from pydantic import SecretStr

    from homebox_companion.chat.session import ChatSession
    from homebox_companion.chat.tools import ChatTools
    from homebox_companion.core.exceptions import HomeboxAPIError
    from homebox_companion.homebox.auth import HomeboxAccess, HomeboxAuthKind
    from homebox_companion.homebox.client import HomeboxGateway
    from homebox_companion.inventory.receipts import Receipts

    def upstream(request):
        if "/assets/" in request.url.path:
            assert "PRIVATE_LOOKUP_123" in request.url.path
            return httpx.Response(status, json={"items": [{"id": "item"}]})
        if request.url.path.endswith("/path"):
            return httpx.Response(200, json=[])
        return httpx.Response(
            200, json={"id": "item", "name": "Example", "quantity": 1, "entityType": {"isLocation": False}}
        )

    monkeypatch.chdir(tmp_path)
    app_logging.setup_logging(Settings(_env_file=None, log_level=level))
    try:
        async with HomeboxClient(base_url="http://homebox.test/api/v1", transport=httpx.MockTransport(upstream)) as api:
            gateway = HomeboxGateway(api, HomeboxAccess(SecretStr("token"), HomeboxAuthKind.LEGACY, "test", "group"))
            tools = ChatTools(gateway, ChatSession(), Receipts(tmp_path / "receipt.db"))
            call = tools.execute("get_item", {"asset_id": "PRIVATE_LOOKUP_123"})
            if status == 404:
                with pytest.raises(HomeboxAPIError):
                    await call
            else:
                assert (await call).success
    finally:
        logger.remove()
    for output in (
        capsys.readouterr().err,
        next((tmp_path / "logs").glob("homebox_companion_*.log")).read_text(encoding="utf8"),
    ):
        assert "PRIVATE_LOOKUP_123" not in output
        assert "Get item by asset ID" in output and str(status) in output


@pytest.mark.asyncio
async def test_download_lock_defers_rotation_without_losing_an_event(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app_logging.MCP, "max_bytes", 1)
    app_logging.setup_logging()
    try:
        app_logging.emit_event("mcp", "first", {})
        active = next((tmp_path / "logs").glob("mcp_*.log"))
        snapshot = active.read_bytes()
        response = logs.download_mcp_activity()
        # Simulate a Windows sharing violation on every platform.
        with monkeypatch.context() as locked:

            def reject_rename(self, target):
                raise PermissionError("open download")

            locked.setattr(Path, "rename", reject_rename)
            app_logging.emit_event("mcp", "during", {})
        assert [chunk async for chunk in response.body_iterator] == [snapshot]
        app_logging.emit_event("mcp", "after", {})
        assert json.loads(active.read_bytes())["event"] == "after"
        archive = next((tmp_path / "logs").glob("mcp_*.*.log"))
        assert [json.loads(row)["event"] for row in archive.read_bytes().splitlines()] == ["first", "during"]
    finally:
        logger.remove()


def test_cleanup_skips_locked_file_and_writer_recovers_missing_folder(tmp_path, monkeypatch):
    import os
    from pathlib import Path

    monkeypatch.chdir(tmp_path)
    folder = tmp_path / "logs"
    folder.mkdir()
    for day in (1, 2, 3):
        path = folder / f"mcp_2001-01-0{day}.log"
        path.touch()
        os.utime(path, (1, 1))
    real_unlink = Path.unlink
    blocked = []

    def lock_first(path, **kwargs):
        if not blocked:
            blocked.append(path)
            raise PermissionError
        real_unlink(path, **kwargs)

    with monkeypatch.context() as locked:
        locked.setattr(Path, "unlink", lock_first)
        app_logging.MCP.prune(folder)
    assert list(folder.iterdir()) == blocked and len(blocked) == 1
    app_logging.setup_logging()
    try:
        folder.rmdir()
        app_logging.emit_event("mcp", "recovered", {})
        assert json.loads(next(folder.glob("mcp_*.log")).read_bytes())["event"] == "recovered"
    finally:
        logger.remove()
