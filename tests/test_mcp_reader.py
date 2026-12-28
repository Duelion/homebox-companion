"""External Streamable HTTP contracts, independently of the legacy REST helper."""

import json
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from homebox_companion import HomeboxClient, ItemCreate
from homebox_companion.core.config import Settings
from homebox_companion.inventory.receipts import Receipts
from server.app import create_app

WRITER = "/mcp/read-write"
WRITE_AUTH = {"Authorization": "Bearer writer-secret"}
READER = "/mcp/read-only"
VERSION = "2026-07-28"
BEARER = {"Authorization": "Bearer reader-secret"}
NAMES = [
    "list_items",
    "get_item",
    "list_locations",
    "get_location",
    "list_tags",
    "get_inventory_statistics",
    "list_attachments",
    "get_tag",
    "list_entity_types",
    "list_custom_fields",
    "list_custom_field_values",
    "get_inventory_tree",
    "get_items",
    "get_delete_dependencies",
    "list_maintenance_entries",
    "list_templates",
    "get_template",
]


def _app(**kwargs):
    config: dict[str, Any] = dict(
        chat_enabled=False,
        demo_mode=False,
        homebox_api_key="hb_example",
        homebox_url="http://homebox.test",
        mcp_read_only_enabled=True,
        mcp_read_write_enabled=False,
        mcp_read_only_token="reader-secret",
        llm_api_key="",
    )
    config.update(kwargs)
    return create_app(Settings(_env_file=None, **config))


def _rpc(client, method, params=None, *, headers=None, path=READER, capabilities=None):
    params = params or {}
    request_headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": VERSION,
        "MCP-Method": method,
        **(BEARER if headers is None else headers),
    }
    if "name" in params:
        request_headers["MCP-Name"] = params["name"]
    return client.post(
        path,
        headers=request_headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {
                **params,
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": VERSION,
                    "io.modelcontextprotocol/clientCapabilities": capabilities or {},
                },
            },
        },
    )


def _call(client, name, /, **arguments):
    response = _rpc(client, "tools/call", {"name": name, "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


def test_discovery_and_direct_call_policy():
    app = _app()
    for _ in range(2):
        with TestClient(app, base_url="http://localhost") as client:
            assert not hasattr(app.state, "session_store")
            discover = _rpc(client, "server/discover").json()["result"]
            assert discover["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "Homebox Companion Read Only"
            result = _rpc(client, "tools/list").json()["result"]
            assert [tool["name"] for tool in result["tools"]] == NAMES
            assert result["ttlMs"] == 0 and result["cacheScope"] == "private"
            for tool in result["tools"]:
                assert tool["annotations"]["readOnlyHint"]
                assert tool["inputSchema"]["additionalProperties"] is False
                assert tool["outputSchema"]["type"] == "object"
                assert "approval" not in json.dumps(tool)
            for name in ["update_item", "delete_tag", "get_attachment", "upload_attachment", "search_items"]:
                denied = _rpc(client, "tools/call", {"name": name})
                assert denied.json()["error"]["code"] == -32602
            bad = _rpc(
                client, "tools/call", {"name": "get_item", "arguments": {"item_id": "../users", "token": "unsafe"}}
            )
            assert bad.json()["result"]["isError"] and "unsafe" not in bad.text
            for path in ["/mcp", "/mcp/", "/mcp/read-only/", "/mcp/read-write", "/mcp/read-only/unknown"]:
                assert client.post(path, follow_redirects=False).status_code == 404
                assert client.get(path, follow_redirects=False).status_code == 404


@pytest.mark.parametrize("settings", [{"homebox_api_key": None}, {"demo_mode": True}, {"mcp_read_only_enabled": False}])
def test_disabled_endpoint_never_reaches_spa(tmp_path, settings):
    (tmp_path / "index.html").write_text("private user interface")
    app = create_app(_app(**settings).state.settings, static_directory=str(tmp_path))
    with TestClient(app, base_url="http://localhost") as client:
        for method in ("GET", "POST", "OPTIONS"):
            r = client.request(method, READER, headers=BEARER)
            assert r.status_code == 404 and "private" not in r.text


def test_mcp_access_and_browser_boundary():
    with TestClient(_app(), base_url="http://localhost") as client:
        for auth in ["", "Basic reader-secret", "Bearer wrong", "Bearer reader-secret extra"]:
            denied = _rpc(client, "tools/list", headers={"Authorization": auth})
            assert denied.status_code == 401 and denied.headers["www-authenticate"] == "Bearer"
        assert client.post(READER, headers={"Origin": "https://external.test"}).status_code == 403
        assert (
            client.options(
                READER, headers={"Origin": "https://external.test", "Access-Control-Request-Method": "POST"}
            ).status_code
            == 403
        )
        assert client.post(READER, headers={"Host": "external.test"}).status_code == 421
        for key in ["X-Tenant", "X-Group-Id"]:
            assert client.post(READER, headers={**BEARER, key: "other"}).status_code == 400
        assert client.post(READER + "?token=x", headers=BEARER).status_code == 400
        assert client.post(READER, headers=BEARER, json={"x": "a" * 70000}).status_code == 413
    with TestClient(_app(mcp_read_only_token=""), base_url="http://127.0.0.1:8000") as client:
        assert _rpc(client, "tools/list", headers={}).status_code == 200


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_private_reader(homebox_test_account, homebox_key_factory, single_item_single_image_path):
    key = homebox_key_factory()
    app = _app(homebox_url=homebox_test_account.server.base_url, homebox_api_key=key.token)
    async with HomeboxClient(base_url=homebox_test_account.api_url) as upstream:
        location = await upstream.create_location(key.token, name="Workshop")
        item = await upstream.create_item(key.token, ItemCreate(name="Hammer", quantity=2, parent_id=location["id"]))
        await upstream.upload_attachment(
            key.token, item["id"], single_item_single_image_path.read_bytes(), "hammer.jpg", "image/jpeg", "photo"
        )
    with TestClient(app, base_url="http://localhost") as client:
        assert _call(client, "list_items", query="Hammer")["rows"][0]["id"] == item["id"]
        assert _call(client, "get_item", item_id=item["id"])["item"]["name"] == "Hammer"
        assert _call(client, "list_locations", name="Workshop")["rows"][0]["id"] == location["id"]
        assert _call(client, "get_location", location_id=location["id"])["name"] == "Workshop"
        assert _call(client, "list_tags")["total"] >= 0
        assert _call(client, "get_inventory_statistics", location_id=location["id"])["unit_count"] == 2
        assert _call(client, "list_attachments", item_id=item["id"])["rows"][0]["type"] == "photo"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_sdk_client_queries_and_progress(mode):
    import httpx2
    from mcp.client import Client
    from mcp.client.streamable_http import streamable_http_client

    app = _app()
    requests = []

    def upstream(request):
        requests.append(request)
        if request.url.path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "account", "defaultGroupId": "workshop", "groupIds": ["workshop"]})
        if request.url.path.endswith("/entities/fields"):
            return httpx.Response(200, json=["Voltage", "Material", "Voltage"])
        return httpx.Response(
            200,
            json={
                "total": 1,
                "items": [
                    {
                        "id": "drill",
                        "name": "Drill",
                        "quantity": 2,
                        "serialNumber": "private-serial",
                        "notes": "private-notes",
                    }
                ],
            },
        )

    updates = []

    async def report(progress: float, total: float | None, message: str | None) -> None:
        updates.append(progress)

    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as homebox,
        httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), headers=BEARER) as http,
    ):
        app.state.profiles[READER].client = HomeboxClient(base_url="http://upstream/api/v1", client=homebox)
        transport = streamable_http_client("http://localhost/mcp/read-only", http_client=http)
        async with Client(transport, mode=mode, read_timeout_seconds=6) as client:
            listing = await client.list_tools()
            assert [t.name for t in listing.tools] == NAMES
            result = await client.call_tool(
                "get_inventory_statistics",
                {"field": "serialNumber", "operation": "completeness", "list_limit": 1},
                progress_callback=report,
            )
            assert not result.is_error, result
            assert result.structured_content["present"] == 1
            assert "private-" not in result.model_dump_json()
            assert updates == [0, 1]
            result = await client.call_tool("list_custom_fields", {"page_size": 1})
            assert not result.is_error and result.structured_content["rows"] == [{"name": "Material"}]
            result = await client.call_tool(
                "list_custom_fields", {"page_size": 1, "continuation": result.structured_content["continuation"]}
            )
            assert not result.is_error and result.structured_content["rows"] == [{"name": "Voltage"}]
    assert len(requests) == 6
    assert all(r.headers["Authorization"] == "Bearer hb_example" for r in requests)
    assert all("X-Tenant" not in r.headers for r in requests[::2])
    assert all(r.headers["X-Tenant"] == "workshop" for r in requests[1::2])


@pytest.mark.asyncio
async def test_identity_and_group_reverified_before_every_query():
    requests = []
    users = iter(
        [
            {"id": "owner", "groupId": "one", "groupIds": ["one"]},
            {"id": "owner", "defaultGroup": {"id": "two"}, "groupIds": ["two"]},
            {"id": "owner"},
            {"id": "owner", "groupId": "three", "groupIds": ["three"]},
        ]
    )

    def upstream(request):
        requests.append(request)
        if request.url.path.endswith("/users/self"):
            return httpx.Response(200, json=next(users))
        if request.headers.get("X-Tenant") == "three":
            return httpx.Response(500, json={"message": "private-inventory-marker"})
        return httpx.Response(200, json=[{"id": "a", "name": "Tools"}, {"id": "b", "name": "Parts"}])

    app = _app()
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as homebox:
        with TestClient(app, base_url="http://localhost") as client:
            app.state.profiles[READER].client = HomeboxClient(base_url="http://homebox.test/api/v1", client=homebox)
            first = _call(client, "list_tags", page_size=1)
            stale = _rpc(
                client,
                "tools/call",
                {"name": "list_tags", "arguments": {"page_size": 1, "continuation": first["continuation"]}},
            ).json()["result"]
            assert stale["isError"]
            for _ in range(2):
                failed = _rpc(client, "tools/call", {"name": "list_tags"})
                assert failed.json()["result"]["isError"]
                assert "private-inventory-marker" not in failed.text
    assert [r.headers.get("X-Tenant") for r in requests] == [None, "one", None, None, None, "three"]


@pytest.mark.live
@pytest.mark.asyncio
async def test_uvicorn_shutdown_drains_subscription():
    """Keep a real connection open until Companion initiates shutdown."""
    import asyncio
    import socket

    import uvicorn

    from server.app import CompanionServer

    app = _app()
    server = CompanionServer(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=4))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}{READER}"
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if task.done():
                        await task
                        pytest.fail("Server failed to start")
                    await asyncio.sleep(0.02)
            method = "subscriptions/listen"
            headers = {
                **BEARER,
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": VERSION,
                "MCP-Method": method,
            }
            body = {
                "jsonrpc": "2.0",
                "id": 42,
                "method": method,
                "params": {
                    "notifications": {},
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": VERSION,
                        "io.modelcontextprotocol/clientCapabilities": {},
                    },
                },
            }
            async with (
                httpx.AsyncClient(trust_env=False, timeout=6) as http,
                http.stream("POST", url, headers=headers, json=body) as stream,
            ):
                assert stream.status_code == 200
                frames = (json.loads(line[5:]) async for line in stream.aiter_lines() if line.startswith("data:"))
                assert (await anext(frames))["method"] == "notifications/subscriptions/acknowledged"
                server.should_exit = True
                result = await anext(frames)
                assert result["id"] == 42 and "result" in result
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 8)


def _writer(tmp_path, **kwargs):
    app = _app(mcp_read_write_enabled=True, mcp_read_write_token="writer-secret", **kwargs)
    app.state.receipts = Receipts(tmp_path / "receipts.sqlite3")
    return app


def _write(client, tool, /, **args):
    args["idempotency_key"] = str(uuid4())
    call = {"name": tool, "arguments": args}
    result = _rpc(client, "tools/call", call, path=WRITER, headers=WRITE_AUTH).json()["result"]
    assert not result.get("isError"), (tool, result)
    replay = _rpc(client, "tools/call", call, path=WRITER, headers=WRITE_AUTH).json()["result"]
    assert result == replay
    return result["structuredContent"]


@pytest.mark.live
def test_live_mcp_writer(tmp_path, homebox_test_account, homebox_key_factory):
    from io import BytesIO

    from PIL import Image

    from homebox_companion.chat.approvals import ApprovalService
    from homebox_companion.chat.session import ChatSession, PendingApproval
    from homebox_companion.chat.tools import ChatTools

    async def chat_rename(tag_id):
        profile = app.state.profiles[WRITER]
        gateway = await profile.bind()
        session = ChatSession()
        chat = ChatTools(gateway, session, profile.receipts)
        dashboard = await chat.execute("get_statistics", {})
        assert dashboard.success and "totalWithWarranty" in dashboard.data and "totalUsers" in dashboard.data, (
            await gateway.get_statistics()
        )
        args = {"tag_id": tag_id, "name": "Chisels updated"}
        info, baseline = await chat.preview("update_tag", args)
        session.add_pending_approval(
            PendingApproval(
                id="rename",
                tool_name="update_tag",
                parameters=args,
                display_info=info,
                baseline=baseline,
                identity_scope=gateway.access.identity_scope,
                group_id=gateway.access.group_id,
            )
        )
        result, _ = await ApprovalService(session, chat).execute("rename")
        assert result.success

    key = homebox_key_factory()
    app = _writer(
        tmp_path,
        homebox_url=homebox_test_account.server.base_url,
        homebox_api_key=key.token,
        mcp_read_write_allow_delete=True,
    )
    auth = {"Authorization": "Bearer " + key.token}
    with (
        TestClient(app, base_url="http://localhost") as client,
        httpx.Client(
            base_url=homebox_test_account.api_url + "/", headers=auth, timeout=15, trust_env=False
        ) as upstream,
    ):
        loc = _write(client, "create_location", name="Shelf")["id"]
        _write(client, "update_location", location_id=loc, name="Updated shelf")
        tag = _write(client, "create_tag", name="Equipment")["id"]
        root = upstream.get("tags/" + tag).json()
        assert all(k in root for k in ("name", "color", "icon", "description", "parentId")), root
        _write(client, "update_tag", tag_id=tag, name="Root")
        nested = upstream.post(
            "tags",
            json={"name": "Chisels", "icon": "hammer", "parentId": tag, "color": "#111111", "description": "set"},
        ).json()
        assert client.portal
        client.portal.call(chat_rename, nested["id"])
        chat_saved = upstream.get("tags/" + nested["id"]).json()
        assert chat_saved["name"] == "Chisels updated"
        for field in ("icon", "parentId", "color", "description"):
            assert chat_saved.get(field) == nested.get(field)
        _write(client, "update_tag", tag_id=nested["id"], name="Workshop tools")
        fresh = upstream.get("tags/" + nested["id"]).json()
        assert fresh.get("parentId") == tag and fresh["icon"] == "hammer", fresh
        assert fresh["description"] == "set" and fresh["color"] == "#111111"
        _write(client, "update_tag", tag_id=nested["id"], description="")
        assert not upstream.get("tags/" + nested["id"]).json().get("description")
        item = _write(client, "create_item", name="Tool", location_id=loc, manufacturer="ACME")["id"]
        for name, args in [
            ("create_item", {"name": "wrong", "location_id": item}),
            ("update_item", {"item_id": loc, "name": "wrong"}),
            ("update_location", {"location_id": item, "name": "wrong"}),
            ("delete_item", {"item_id": loc}),
            ("delete_location", {"location_id": item}),
        ]:
            args["idempotency_key"] = str(uuid4())
            rejected = _rpc(client, "tools/call", {"name": name, "arguments": args}, path=WRITER, headers=WRITE_AUTH)
            assert rejected.json()["result"]["structuredContent"]["status"] == "rejected"
        update = _write(client, "update_item", item_id=item, quantity=2, add_tag_ids=[tag])
        assert update["quantity_change"]["unit_delta"] == 1
        assert tag in update["tag_ids"]
        assert _call(client, "get_item", item_id=item)["item"]["manufacturer"] == "ACME"
        # The file host test also covers photos.
        document = BytesIO()
        Image.new("RGB", (20, 20), "green").save(document, format="PDF")
        uploaded = upstream.post(
            f"entities/{item}/attachments",
            data={"type": "manual", "name": "document.pdf"},
            files={"file": ("document.pdf", document.getvalue(), "application/pdf")},
        ).json()
        _write(client, "delete_attachment", item_id=item, attachment_id=uploaded["attachments"][0]["id"])
        assert _call(client, "list_attachments", item_id=item)["total"] == 0
        _write(client, "delete_item", item_id=item)
        _write(client, "delete_tag", tag_id=nested["id"])
        _write(client, "delete_tag", tag_id=tag)
        _write(client, "delete_location", location_id=loc)


@pytest.mark.parametrize("reader", [False, True])
@pytest.mark.parametrize("writer", [False, True])
@pytest.mark.parametrize("delete", [False, True])
def test_profiles(tmp_path, reader, writer, delete):
    app = _app(
        mcp_read_only_enabled=reader,
        mcp_read_write_enabled=writer,
        mcp_read_write_token="writer-secret",
        mcp_read_write_allow_delete=delete,
    )
    app.state.receipts = Receipts(tmp_path / "receipts.db")
    with TestClient(app, base_url="http://localhost") as client:
        for path, enabled, auth, other in [(READER, reader, BEARER, WRITE_AUTH), (WRITER, writer, WRITE_AUTH, BEARER)]:
            assert _rpc(client, "tools/list", path=path, headers=other).status_code == (401 if enabled else 404)
            result = _rpc(client, "tools/list", path=path, headers=auth)
            if not enabled:
                assert result.status_code == 404
                continue
            tools = result.json()["result"]["tools"]
            assert len(tools) == (17 if path == READER else 27 + 5 * delete)
            deletion = next((t for t in tools if t["name"] == "delete_maintenance_entry"), None)
            if path == WRITER and delete:
                assert deletion and deletion["annotations"]["destructiveHint"]
                assert "idempotency_key" in deletion["inputSchema"]["required"]
            else:
                assert deletion is None
                hidden_call = _rpc(client, "tools/call", {"name": "delete_maintenance_entry"}, path=path, headers=auth)
                assert hidden_call.json()["error"]["code"] == -32602
            assert "approval" not in json.dumps(tools)
            for direction in ["upload", "download"]:
                caps = {"extensions": {"io.modelcontextprotocol/files": {direction: {}}}}
                visible = _rpc(client, "tools/list", path=path, headers=auth, capabilities=caps).json()["result"][
                    "tools"
                ]
                names = {t["name"] for t in visible}
                assert ("upload_attachment" in names) == (direction == "upload" and path == WRITER)
                assert ("get_attachment" in names) == (direction == "download")
                hidden = "get_attachment" if direction == "upload" else "upload_attachment"
                assert (
                    "error"
                    in _rpc(client, "tools/call", {"name": hidden}, path=path, headers=auth, capabilities=caps).json()
                )
            if path == WRITER:
                assert _rpc(
                    client, "tools/call", {"name": "create_tag", "arguments": {"name": "x"}}, path=path, headers=auth
                ).json()["result"]["isError"]


@pytest.mark.live
def test_live_files_via_caddy(tmp_path, homebox_test_account, homebox_key_factory):
    import os
    import socket
    import subprocess
    import threading
    import time
    from io import BytesIO

    import uvicorn
    from PIL import Image

    from homebox_companion.file_host import FILES, FileHost
    from server.app import CompanionServer

    caddy = os.environ.get("HBC_TEST_CADDY")
    if not caddy:
        pytest.skip("Set HBC_TEST_CADDY to the Caddy executable for the file interop gate")
    key = homebox_key_factory()
    app = _writer(
        tmp_path,
        homebox_url=homebox_test_account.server.base_url,
        homebox_api_key=key.token,
        mcp_read_write_allow_delete=True,
    )
    server = CompanionServer(uvicorn.Config(app, log_level="warning", access_log=False, timeout_graceful_shutdown=3))
    with socket.socket() as sock, socket.socket() as port:
        sock.bind(("127.0.0.1", 0))
        port.bind(("127.0.0.1", 0))
        address = "http://127.0.0.1:" + str(port.getsockname()[1])
        port.close()
        config = tmp_path / "Caddyfile"
        config.write_text(
            """{
            admin off
            auto_https off
        }
        ADDRESS {
            bind 127.0.0.1
            @allowed path /mcp/read-only /mcp/read-write /mcp/read-only/files /mcp/read-write/files
            handle @allowed {
                reverse_proxy 127.0.0.1:PORT {
                    header_up Host localhost
                    flush_interval -1
                }
            }
            respond 404
        }
        """.replace("ADDRESS", address).replace("PORT", str(sock.getsockname()[1]))
        )
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        with subprocess.Popen(
            [caddy, "run", "--config", str(config)],
            cwd=tmp_path,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as proxy:
            thread.start()
            try:
                with (
                    httpx.Client(base_url=address + WRITER, headers=WRITE_AUTH, timeout=20, trust_env=False) as rw,
                    httpx.Client(base_url=address + READER, headers=BEARER, timeout=20, trust_env=False) as ro,
                ):
                    for _ in range(100):
                        try:
                            if server.started and rw.get(address + "/api/config").status_code == 404:
                                break
                        except httpx.ConnectError:
                            pass
                        time.sleep(0.1)
                    writer = FileHost(rw)
                    reader = FileHost(ro)
                    assert FILES in writer.rpc("server/discover")["capabilities"]["extensions"]

                    def make(tool, **args):
                        return writer.rpc("tools/call", name=tool, arguments={**args, "idempotency_key": str(uuid4())})[
                            "structuredContent"
                        ]["id"]

                    loc = make("create_location", name="Files")
                    item = make("create_item", name="Folder", location_id=loc)

                    def attachments():
                        rows = reader.rpc("tools/call", name="list_attachments", arguments={"item_id": item})[
                            "structuredContent"
                        ]["rows"]
                        return {r["id"]: r for r in rows}

                    files = {}
                    for color, fmt, mime, category in [
                        ("green", "JPEG", "image/jpeg", "photo"),
                        ("blue", "JPEG", "image/jpeg", "photo"),
                        ("white", "PDF", "application/pdf", "manual"),
                    ]:
                        buf = BytesIO()
                        Image.new("RGB", (80, 60), color).save(buf, format=fmt)
                        data = buf.getvalue()
                        args = (item, color + "." + fmt.lower(), mime, category, data, uuid4())
                        result = writer.upload(*args)
                        assert result["attachment_id"] and writer.upload(*args) == result
                        files[result["attachment_id"]] = data
                    first, second, manual = files
                    assert set(attachments()) == set(files)
                    for attachment_id, original in files.items():
                        downloaded = reader.download(item, attachment_id)
                        assert downloaded == original
                        if attachment_id != manual:
                            with Image.open(BytesIO(downloaded)) as rendered:
                                assert rendered.size == (80, 60)
                                assert rendered.getpixel((40, 30)) == Image.open(BytesIO(original)).getpixel((40, 30))
                    make("update_attachment", item_id=item, attachment_id=first, title="Renamed.jpg", primary=True)
                    assert attachments()[first]["primary"]
                    make("update_attachment", item_id=item, attachment_id=second, primary=True)
                    renamed = attachments()
                    assert renamed[first]["name"] == "Renamed.jpg"
                    assert [k for k, r in renamed.items() if r["primary"]] == [second]
                    make("delete_attachment", item_id=item, attachment_id=first)
                    assert set(attachments()) == {second, manual}
                    assert reader.download(item, second) == files[second]
                    for attachment_id in (second, manual):
                        make("delete_attachment", item_id=item, attachment_id=attachment_id)
                    assert not attachments()
                    make("delete_item", item_id=item)
                    make("delete_location", location_id=loc)
            finally:
                proxy.terminate()
                server.should_exit = True
                thread.join(timeout=8)


@pytest.mark.asyncio
async def test_uncertain_mcp_write_returns_caller_key_on_first_response_and_replay(tmp_path):
    app = _writer(tmp_path)
    key = str(uuid4())
    changes = []

    def upstream(req):
        if req.url.path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "alice", "groupId": "g", "groupIds": ["g"]})
        assert req.method == "POST" and req.url.path.endswith("/tags")
        changes.append(req.method)
        raise httpx.ReadTimeout("private upstream message")

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as transport:
        with TestClient(app, base_url="http://localhost") as client:
            app.state.profiles[WRITER].client = HomeboxClient(base_url="http://homebox.test/api/v1", client=transport)
            args = {"name": "create_tag", "arguments": {"idempotency_key": key, "name": "Tools"}}
            for _ in range(2):
                result = _rpc(client, "tools/call", args, path=WRITER, headers=WRITE_AUTH).json()["result"]
                assert result["isError"] and "private upstream message" not in json.dumps(result)
                data = result["structuredContent"]
                assert data["status"] == "outcome_unknown" and data["receipt_id"] == key
                assert data["reason"] == "mutation_unconfirmed"
            assert changes == ["POST"]


@pytest.mark.asyncio
async def test_writer_replay_reauthorizes_and_survives_token_rotation(tmp_path):
    owner = {"id": "alice", "groupId": "group", "groupIds": ["group", "another"]}
    changes = []
    request = {"name": "create_tag", "arguments": {"idempotency_key": str(uuid4()), "name": "Tools"}}

    def upstream(req):
        if req.url.path.endswith("/users/self"):
            return httpx.Response(200, json=owner) if owner else httpx.Response(401)
        assert req.method == "POST" and req.url.path.endswith("/tags")
        changes.append(req.headers["Authorization"])
        return httpx.Response(201, json={"id": "secret-tag-id", "name": "Tools"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as transport:
        for i in range(2):
            token = "rotated" if i else "original"
            app = _app(
                mcp_read_only_enabled=False,
                mcp_read_write_enabled=True,
                mcp_read_write_token=token,
                homebox_api_key="hb_" + token,
            )
            app.state.receipts = Receipts(tmp_path / "receipts.db")
            with TestClient(app, base_url="http://localhost") as client:
                profile = app.state.profiles[WRITER]
                profile.client = HomeboxClient(base_url="http://homebox.test/api/v1", client=transport)

                def call(params, secret=token):
                    return _rpc(
                        client, "tools/call", params, path=WRITER, headers={"Authorization": "Bearer " + secret}
                    )

                assert "secret-tag-id" in call(request).text
                assert not hasattr(app.state, "session_store")
                if i:
                    assert call(request, "original").status_code == 401
                    assert "idempotency_conflict" in call({**request, "name": "create_location"}).text
                    owner["groupIds"] = []
                    assert "secret-tag-id" not in call(request).text
                    owner["groupIds"] = ["group", "another"]
                    for change in [{"id": "bob"}, {"id": "alice", "groupId": "another"}]:
                        owner.update(change)
                        denied = call(request)
                        assert "idempotency_conflict" in denied.text and "secret-tag-id" not in denied.text
                    owner.clear()
                    assert "secret-tag-id" not in call(request).text
    assert changes == ["Bearer hb_original"]


@pytest.mark.asyncio
async def test_cancelled_transfer_response_releases_sdk_ticket(tmp_path):
    from server.mcp.files import IDENT

    app = _writer(tmp_path)
    seen = []

    async def interrupted(scope, receive, send):
        async def fail_body(message):
            if message["type"] == "http.response.body" and message.get("body"):
                seen.append(len(app.state.profiles[WRITER].transfers.active))
                raise OSError("client disconnected")
            await send(message)

        await app(scope, receive, fail_body)

    def upstream(req):
        if req.url.path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "alice", "groupId": "group", "groupIds": ["group", "another"]})
        return httpx.Response(200, json={"id": "i", "entityType": {"isLocation": False}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as transport:
        with TestClient(interrupted, base_url="http://localhost", raise_server_exceptions=False) as client:
            profile = app.state.profiles[WRITER]
            profile.client = HomeboxClient(base_url="http://homebox.test/api/v1", client=transport)
            arguments = {
                "item_id": "i",
                "attachment_type": "manual",
                "idempotency_key": str(uuid4()),
                "file": {
                    "id": "sample",
                    "name": "sample.pdf",
                    "mimeType": "application/pdf",
                    "size": 12,
                    "digest": {"algorithm": "sha-256", "value": "A" * 43},
                },
            }
            _rpc(
                client,
                "tools/call",
                {"name": "upload_attachment", "arguments": arguments},
                path=WRITER,
                headers=WRITE_AUTH,
                capabilities={"extensions": {IDENT: {"upload": {}}}},
            )
            assert seen == [1]
            assert not profile.transfers.active
            assert not profile.receipts.owners
    import sqlite3

    with sqlite3.connect(app.state.receipts.path) as db:
        assert db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0


@pytest.mark.parametrize("chat", ["true", "false"])
def test_disabled_adapters_are_not_imported(chat):
    import os
    import subprocess
    import sys

    env = {
        **os.environ,
        "HBC_CHAT_ENABLED": chat,
        "HBC_MCP_READ_ONLY_ENABLED": "false",
        "HBC_MCP_READ_WRITE_ENABLED": "false",
    }
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
from server.app import app
assert "server.mcp.routes" not in sys.modules
assert "server.mcp.server" not in sys.modules
assert ("server.api.chat" in sys.modules) == app.state.settings.chat_enabled
if not app.state.settings.chat_enabled:
    assert "homebox_companion.chat" not in sys.modules
""",
        ],
        env=env,
        check=True,
    )


@pytest.mark.asyncio
async def test_sdk_unicode_pages_fit_wire_budget_and_continue():
    from homebox_companion.inventory.dispatch import RESULT_BYTES

    app = _app()

    def upstream(req):
        if req.url.path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "user", "groupId": "group", "groupIds": ["group"]})
        return httpx.Response(200, json=[{"id": str(i), "name": chr(233) * 125} for i in range(100)])

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as transport:
        with TestClient(app, base_url="http://localhost") as client:
            app.state.profiles[READER].client = HomeboxClient(base_url="http://inventory.test/api/v1", client=transport)
            args: dict[str, Any] = {"page_size": 100}
            seen = []
            for _ in range(10):
                response = _rpc(client, "tools/call", {"name": "list_tags", "arguments": args})
                assert len(response.content) <= RESULT_BYTES
                data = response.json()["result"]["structuredContent"]
                seen.extend(row["id"] for row in data["rows"])
                if not data["continuation"]:
                    break
                args["continuation"] = data["continuation"]
            assert args.get("continuation") and seen == [str(i) for i in range(100)]


@pytest.mark.asyncio
async def test_waiting_upload_retains_capacity_until_cancellation(tmp_path, monkeypatch):
    import asyncio
    import base64
    import hashlib
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock

    from homebox_companion.inventory.dispatch import QueryError
    from homebox_companion.inventory.files import Upload
    from homebox_companion.inventory.mutations import collection_lock
    from server.mcp.files import IDENT

    app = _writer(tmp_path)
    async with app.router.lifespan_context(app):
        profile = app.state.profiles[WRITER]
        g = MagicMock()
        g.base_url = "https://homebox.test"
        g.access = SimpleNamespace(identity_scope="x", group_id="y")
        monkeypatch.setattr(profile, "bind", AsyncMock(return_value=g))
        ctx = MagicMock(
            protocol_version=VERSION,
            meta={"io.modelcontextprotocol/clientCapabilities": {"extensions": {IDENT: {"upload": {}}}}},
        )
        data = b"%PDF-1.4 sample %%EOF"
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
        args = {
            "item_id": "i",
            "attachment_type": "manual",
            "file": {
                "id": "sample",
                "name": "sample.pdf",
                "mimeType": "application/pdf",
                "size": len(data),
                "digest": {"algorithm": "sha-256", "value": digest},
            },
        }
        p = Upload.model_validate(args)
        key = uuid4()
        transfers = profile.transfers
        for _ in range(7):
            transfers.issue(g, p, key=uuid4())
        state, _ = transfers.issue(g, p, key=key)
        transfers.active[state].content = data
        call = MagicMock(arguments={**args, "idempotency_key": str(key)}, request_state=state)
        call.name = "upload_attachment"
        async with collection_lock(g):
            task = asyncio.create_task(profile.call_tool(ctx, call))
            await asyncio.sleep(0)
            try:
                assert state in transfers.committing and state not in transfers.active
                with pytest.raises(QueryError, match="capacity"):
                    transfers.issue(g, p, key=uuid4())
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        assert not transfers.committing
        transfers.issue(g, p, key=uuid4())


def test_app_startup_does_not_recover_unrelated_default_journal(tmp_path, monkeypatch):
    from homebox_companion.core import persistent_settings

    monkeypatch.setattr(persistent_settings, "DATA_DIR", tmp_path)
    operator = Receipts(tmp_path / "inventory-receipts.sqlite3")
    try:
        key = str(uuid4())
        operator.reserve(key, "binding", "instance", "user", "group", "update_item")
        app = _app()
        assert app.state.receipts.path != operator.path
        with TestClient(app, base_url="http://localhost"):
            status = operator.lookup(key, "binding")
            assert status and status.status == "in_progress"
    finally:
        operator.close()


@pytest.mark.live
def test_live_mcp_expansion(tmp_path, homebox_test_account, homebox_key_factory, single_item_single_image_path):
    key = homebox_key_factory()
    app = _writer(
        tmp_path,
        homebox_url=homebox_test_account.server.base_url,
        homebox_api_key=key.token,
        mcp_read_write_allow_delete=True,
    )
    with (
        TestClient(app, base_url="http://localhost") as client,
        httpx.Client(
            base_url=homebox_test_account.api_url + "/",
            headers={"Authorization": "Bearer " + key.token},
            trust_env=False,
            timeout=15,
        ) as upstream,
    ):
        loc = _write(client, "create_location", name="Store")["id"]
        root = _write(client, "create_tag", name="Root")["id"]
        tag = _write(client, "create_tag", name="Metal", parent_id=root, icon="hammer")["id"]
        info = _call(client, "get_tag", tag_id=tag)
        assert info["parent_id"] == root and info["icon"] == "hammer"
        _write(client, "update_tag", tag_id=tag, expected_revision=info["revision"], clear_parent=True, icon="box")
        moved = _call(client, "get_tag", tag_id=tag)
        assert moved["icon"] == "box" and moved["parent_id"] is None
        assert [step["id"] for step in moved["path"]] == [tag]
        types = _call(client, "list_entity_types")["rows"]
        kind = next(t["id"] for t in types if not t["isLocation"])
        fields = [
            {"name": "Material", "type": "text", "value": "Steel"},
            {"name": "Width", "type": "number", "value": 0},
            {"name": "Metric", "type": "boolean", "value": False},
        ]
        item = _write(
            client,
            "create_item",
            name="Wire",
            quantity=1.5,
            location_id=loc,
            tag_ids=[tag, root],
            entity_type_id=kind,
            purchase_date="2025-02-01",
            purchase_price=5.5,
            warranty_expires="2027-01-02",
            add_fields=fields,
        )["id"]
        detail = _call(client, "get_item", item_id=item)
        before = detail["item"]
        assert before["purchaseDate"] == "2025-02-01" and before["quantity"] == 1.5 and before["entityTypeId"] == kind
        ids = {f["name"]: f["id"] for f in before["fields"]}
        _write(
            client,
            "update_item",
            item_id=item,
            expected_revision=detail["revision"],
            sold_price=8,
            quantity=2.5,
            update_fields=[{"field_id": ids["Width"], "value": 22}],
        )
        fresh = _call(client, "get_item", item_id=item)["item"]
        assert fresh["soldPrice"] == 8 and fresh["warrantyExpires"] == "2027-01-02"
        by_name = {f["name"]: f for f in fresh["fields"]}
        assert by_name["Metric"]["booleanValue"] is False and by_name["Width"]["numberValue"] == 22
        assert by_name["Material"]["textValue"] == "Steel"
        assert {"name": "Material"} in _call(client, "list_custom_fields")["rows"]
        assert {"value": "Steel"} in _call(client, "list_custom_field_values", field="Material")["rows"]
        filters = dict(
            location_id=loc,
            tag_ids=[tag, root],
            tag_match="all",
            has_photo=False,
            entity_type_ids=[kind],
            fields=[{"name": "Material", "value": "Steel"}],
        )
        assert _call(client, "list_items", **filters)["total"] == 1
        other_tag = _write(client, "create_tag", name="Other")["id"]
        for tool in ("list_items", "get_inventory_statistics"):
            assert _call(client, tool, tag_ids=[tag, other_tag], tag_match="all")["total"] == 0
            assert _call(client, tool, tag_ids=[tag, other_tag], tag_match="any")["total"] == 1
            assert _call(client, tool, has_photo=True)["total"] == 0
        assert _call(client, "get_inventory_statistics", **filters, operation="sum")["total_spend"] == 13.75
        assert _call(client, "list_items", tag_match="none", tag_ids=[root])["total"] == 0
        assert any(
            r["id"] == item and r["physical_location_id"] == loc for r in _call(client, "get_inventory_tree")["rows"]
        )
        entry = _write(
            client, "create_maintenance_entry", item_id=item, name="Check", scheduled_date="2025-03-01", cost="12.50"
        )["id"]
        ledger = _call(client, "list_maintenance_entries", item_id=item, status="overdue")
        assert ledger["total_cost"] == "12.5" and ledger["rows"][0]["entry_id"] == entry
        _write(
            client,
            "update_maintenance_entry",
            item_id=item,
            entry_id=entry,
            completed_date="2025-03-02",
            expected_revision=ledger["rows"][0]["revision"],
        )
        assert _call(client, "list_maintenance_entries", status="completed")["rows"][0]["cost"] == "12.5"
        _write(client, "delete_maintenance_entry", item_id=item, entry_id=entry)
        assert _call(client, "list_maintenance_entries")["total"] == 0
        template_id = (
            upstream.post(
                "templates",
                json={
                    "name": "Wire spool",
                    "defaultName": "Spool",
                    "defaultLocationId": loc,
                    "defaultQuantity": 3,
                    "defaultManufacturer": "Mill",
                    "defaultTagIds": [tag],
                    "fields": [{"name": "Grade", "type": "text", "textValue": "A"}],
                },
            )
            .raise_for_status()
            .json()["id"]
        )
        assert template_id in [r["id"] for r in _call(client, "list_templates")["rows"]]
        template = _call(client, "get_template", template_id=template_id)
        created = _write(
            client, "create_from_template", template_id=template_id, expected_revision=template["revision"]
        )["id"]
        copy = _call(client, "get_item", item_id=created)["item"]
        assert (
            copy["name"] == "Spool"
            and copy["manufacturer"] == "Mill"
            and copy["quantity"] == 3
            and copy["tags"][0]["id"] == tag
        )
        assert copy["fields"][0]["textValue"] == "A"
        url = f"entities/{item}/attachments"
        upstream.post(
            url,
            files={"file": ("wire.jpg", single_item_single_image_path.read_bytes(), "image/jpeg")},
            data={"type": "photo", "name": "wire.jpg"},
        ).raise_for_status()
        photo = _call(client, "list_attachments", item_id=item)["rows"][0]
        _write(client, "update_attachment", item_id=item, attachment_id=photo["id"], title="Reel.jpg", primary=True)
        updated = _call(client, "list_attachments", item_id=item)["rows"][0]
        assert updated["primary"] and updated["name"] == "Reel.jpg"


@pytest.mark.live
def test_live_mcp_blocks_sync_side_effect(tmp_path, homebox_test_account, homebox_key_factory):
    from homebox_companion.homebox.relationships import item_update_payload

    key = homebox_key_factory()
    app = _writer(tmp_path, homebox_url=homebox_test_account.server.base_url, homebox_api_key=key.token)
    with (
        TestClient(app, base_url="http://localhost") as client,
        httpx.Client(
            base_url=homebox_test_account.api_url + "/",
            headers={"Authorization": "Bearer " + key.token},
            trust_env=False,
            timeout=15,
        ) as upstream,
    ):
        first = _write(client, "create_location", name="Workshop")["id"]
        second = _write(client, "create_location", name="Store")["id"]
        parent = _write(client, "create_item", location_id=first, name="Box")["id"]
        path = f"entities/{parent}"
        payload = item_update_payload(upstream.get(path).raise_for_status().json())
        upstream.put(path, json={**payload, "syncChildEntityLocations": True}).raise_for_status()
        child = _write(client, "create_item", location_id=first, name="Drill")["id"]
        _write(client, "update_item", item_id=child, parent_id=parent, location_override_id=second)
        args = {"item_id": parent, "name": "Unsafe edit", "idempotency_key": str(uuid4())}
        result = _rpc(
            client, "tools/call", {"name": "update_item", "arguments": args}, headers=WRITE_AUTH, path=WRITER
        ).json()["result"]
        assert result["isError"] and result["structuredContent"]["status"] == "rejected"
        assert upstream.get(path).raise_for_status().json()["name"] == "Box"
        assert upstream.get(f"entities/{child}").raise_for_status().json()["locationId"] == second


@pytest.mark.live
def test_live_projected_batched_and_aggregate_reads(tmp_path, homebox_test_account, homebox_key_factory):
    """Exercise the pinned upstream representations, including a parent with an overridden child."""
    key = homebox_key_factory()
    app = _writer(
        tmp_path,
        homebox_url=homebox_test_account.server.base_url,
        homebox_api_key=key.token,
        mcp_read_write_allow_delete=True,
    )
    with TestClient(app, base_url="http://localhost") as client:
        a = _write(client, "create_location", name="Workshop")["id"]
        b = _write(client, "create_location", name="Store")["id"]
        shelf = _write(client, "create_location", name="Shelf", parent_id=a)["id"]
        roots = _call(client, "list_locations", root_only=True)
        top_ids = {row["id"] for row in roots["rows"]}
        assert {a, b} <= top_ids and shelf not in top_ids
        box = _write(client, "create_item", name="Box", location_id=a)["id"]
        tag = _write(client, "create_tag", name="Power")["id"]
        child_tag = _write(client, "create_tag", name="Tools", parent_id=tag)["id"]
        created = _write(
            client,
            "create_item",
            name="Drill",
            purchase_price=12.5,
            location_id=a,
            tag_ids=[child_tag],
            manufacturer="Acme",
            notes="private-note",
            serial_number="private-number",
            quantity=1.5,
            insured=True,
        )
        device = created["id"]
        assert created["purchase_price"] == 12.5 and created["tag_ids"] == [child_tag]
        assert created["verified_fields"] == ["purchase_price", "tag_ids"]
        _write(client, "update_item", item_id=device, parent_id=box, location_override_id=b)
        overrides = _call(client, "get_items", item_ids=[box, device], select=["locationId"])
        assert overrides["complete"] and [r["item"]["locationId"] for r in overrides["rows"]] == [None, b]
        detail = _call(client, "get_item", item_id=device)
        fields = ["createdAt", "updatedAt", "insured"]
        for args in ({"query": "Drill"}, {"location_id": b}):
            selected = _call(client, "list_items", select=fields, **args)
            assert selected["rows"] == [{"id": device, **{k: detail["item"][k] for k in fields}}]
        batch = _call(
            client, "get_items", item_ids=[device, box, device, a], select=["name"], presence=["notes", "serialNumber"]
        )
        assert [r["id"] for r in batch["rows"]] == [device, box, a]
        assert batch["rows"][0]["revision"] == detail["revision"]
        assert batch["rows"][0]["presence"] == {"notes": True, "serialNumber": True}
        assert batch["rows"][2]["status"] == "unavailable" and not batch["complete"]
        assert "private-" not in json.dumps(batch)
        stats = _call(
            client,
            "get_inventory_statistics",
            tag_names=["Power", "Tools"],
            metrics=[
                "location",
                "manufacturer",
                "modelNumber",
                "serialNumber",
                "notes",
                "purchaseDate",
                "warrantyExpires",
                "soldDate",
            ],
            group_by="createdAt",
            interval="month",
        )
        assert stats["union"]["record_count"] == stats["shared_by_all_tags"]["record_count"] == 1
        assert stats["union"]["metrics"]["location"]["present"] == 1
        assert stats["union"]["metrics"]["purchaseDate"]["missing"] == 1
        assert stats["union"]["metrics"]["manufacturer"]["present"] == 1
        assert "private-" not in json.dumps(stats)
        assert stats["union"]["buckets"] == {detail["item"]["createdAt"][:7]: 1}
        assert (
            _call(client, "get_inventory_statistics", location_id=b, metrics=["location", "notes"])["record_count"] == 1
        )
        _write(client, "update_tag", tag_id=child_tag, name="Renamed")
        stale = {
            "item_id": device,
            "quantity": 5,
            "expected_revision": detail["revision"],
            "idempotency_key": str(uuid4()),
        }
        rejected = _rpc(
            client, "tools/call", {"name": "update_item", "arguments": stale}, headers=WRITE_AUTH, path=WRITER
        ).json()["result"]
        assert rejected["structuredContent"]["status"] == "rejected"
        refreshed = _call(client, "get_item", item_id=device)
        assert refreshed["revision"] != detail["revision"] and refreshed["item"]["quantity"] == 1.5

        for archived, overridden in [(False, True), (True, True), (True, False), (False, False)]:
            if archived and overridden:
                _write(client, "update_item", item_id=device, archived=True)
            elif archived:
                _write(client, "update_item", item_id=device, clear_location_override=True)
            elif not overridden:
                _write(client, "update_item", item_id=device, archived=False)
            for where, matches in [
                ({"structural_parent_id": box}, True),
                ({"parent_ids": [box]}, not overridden),
                ({"parent_ids": [b]}, overridden),
                ({"location_id": b}, overridden),
            ]:
                found = _call(client, "list_items", include_archived=archived, select=["physicalLocationId"], **where)
                assert found["rows"] == (
                    [{"id": device, "physicalLocationId": b if overridden else a}] if matches else []
                )
                totals = _call(
                    client,
                    "get_inventory_statistics",
                    archive="archived" if archived else "active",
                    compact=True,
                    **where,
                )
                assert totals["record_count"] == int(matches) and totals["unit_count"] == (1.5 if matches else 0)
            if archived:
                assert not _call(client, "list_items", structural_parent_id=box)["rows"]
        _write(client, "update_item", item_id=device, location_override_id=b)
        for kind, target, edge in [
            ("item", box, "children"),
            ("location", b, "overrides"),
            ("tag", child_tag, "assignments"),
        ]:
            preview = _call(client, "get_delete_dependencies", target_type=kind, target_id=target)
            assert preview["dependencies"]["relationships"][edge] == {"ids": [device], "count": 1, "truncated": False}
        # The physical filter on the box cannot see this structural child.
        args = {"item_id": box, "idempotency_key": str(uuid4())}

        def delete():
            result = _rpc(
                client, "tools/call", {"name": "delete_item", "arguments": args}, headers=WRITE_AUTH, path=WRITER
            )
            return result.json()["result"]["structuredContent"]

        first = delete()
        assert first["status"] == "outcome_unknown" and first == delete()
        assert first["reason"] == "dependent_effects_unverified" and first["receipt_id"] == args["idempotency_key"]
        assert first["dependencies"]["relationships"]["children"]["ids"] == [device]
        survivor = _call(client, "get_item", item_id=device)["item"]
        assert survivor["id"] == device and survivor["parent"] is None and survivor["locationId"] == b
        tree = _call(client, "get_inventory_tree")
        edge = next(r for r in tree["rows"] if r["id"] == device)
        assert edge["parent_id"] is None and edge["physical_location_id"] == b
        assert _call(client, "list_items", location_id=b, select=["id"])["rows"] == [{"id": device}]
        after = _call(client, "get_inventory_statistics", location_id=b, metrics=["location", "notes"])
        assert after["record_count"] == after["metrics"]["location"]["present"] == 1


def test_transport_quota_expires_at_oldest_request_and_isolates_profiles(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from server.api import auth

    now = 1000.0
    monkeypatch.setattr(auth, "time", SimpleNamespace(monotonic=lambda: now))
    with TestClient(_writer(tmp_path), base_url="http://localhost") as client:
        for i in range(120):
            r = _rpc(client, "tools/list", headers={"X-Forwarded-For": f"192.0.2.{i}"})
            assert r.status_code == 401
        now += 59.3
        r = _rpc(client, "tools/list")
        assert r.status_code == 429 and r.headers["retry-after"] == "1"
        assert r.json()["retry_after_seconds"] == 1 and r.json()["source"] == "homebox_companion"
        assert _rpc(client, "tools/list", headers=WRITE_AUTH, path=WRITER).status_code == 200
        now = 1060.0
        assert _rpc(client, "tools/list").status_code == 200


def test_asgi_client_trust_is_limited_to_configured_proxy():
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

    for peer, expected in [("192.0.2.10", 401), ("192.0.2.11", 429)]:
        wrapped: Any = ProxyHeadersMiddleware(_app(), trusted_hosts="192.0.2.10")
        with TestClient(wrapped, base_url="http://localhost", client=(peer, 1234)) as client:
            for i in range(121):
                response = _rpc(client, "tools/list", headers={"X-Forwarded-For": f"198.51.100.{i}"})
            assert response.status_code == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["429", "timeout", "schema"])
async def test_mcp_upstream_error_contract(failure):
    def upstream(request):
        if request.url.path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "user", "defaultGroupId": "g", "groupIds": ["g"]})
        if failure == "429":
            return httpx.Response(429, headers={"Retry-After": "31"}, text="secret-upstream")
        if failure == "timeout":
            raise httpx.ReadTimeout("secret-upstream")
        return httpx.Response(200, json={"items": [{"id": "a", "name": {"broken": True}, "quantity": 1}], "total": 1})

    app = _app()
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as homebox:
        with TestClient(app, base_url="http://localhost") as client:
            app.state.profiles[READER].client = HomeboxClient(base_url="http://homebox.test/api/v1", client=homebox)
            r = _rpc(client, "tools/call", {"name": "list_items", "arguments": {"select": ["name"]}})
            assert "secret-upstream" not in r.text
            error = json.loads(r.json()["result"]["content"][0]["text"])
            assert (
                error["code"]
                == {"429": "upstream_rate_limited", "timeout": "upstream_timeout", "schema": "query_failed"}[failure]
            )
            if failure == "429":
                assert error["source"] == "homebox" and error["retry_after_seconds"] == 31


def test_get_items_obeys_scan_admission_and_ordinary_lookup_is_independent():
    app = _app()
    with TestClient(app, base_url="http://localhost") as client:
        slots = app.state.profiles[READER].scans
        assert client.portal is not None
        for _ in range(2):
            client.portal.call(slots.acquire)
        for name, arguments in [
            ("get_items", {}),
            ("get_inventory_statistics", {}),
            ("get_inventory_tree", {}),
            ("get_delete_dependencies", {}),
            ("list_items", {"structural_parent_id": str(uuid4())}),
            ("list_items", {"select": ["physicalLocationId"]}),
        ]:
            result = _rpc(client, "tools/call", {"name": name, "arguments": arguments}).json()["result"]
            err = json.loads(result["content"][0]["text"])
            assert err["code"] == "busy" and err["retry_after_seconds"] > 0
        err = _rpc(client, "tools/call", {"name": "get_item", "arguments": {}}).json()["result"]
        assert json.loads(err["content"][0]["text"])["code"] == "invalid_arguments"


@pytest.mark.asyncio
async def test_mcp_detail_results_never_include_unselected_private_values():
    calls = []

    def upstream(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "user", "defaultGroupId": "g", "groupIds": ["g"]})
        if request.url.path.endswith("/entities"):
            return httpx.Response(200, json={"items": [{"id": "x", "name": "name", "quantity": 1}], "total": 1})
        return httpx.Response(
            200,
            json={
                "id": "x",
                "name": "name",
                "entityType": {"isLocation": False},
                "notes": "PRIVATE-NOTE",
                "serialNumber": "PRIVATE-ID",
            },
        )

    app = _app()
    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as homebox:
        with TestClient(app, base_url="http://localhost") as client:
            app.state.profiles[READER].client = HomeboxClient(base_url="http://homebox.test/api/v1", client=homebox)
            for name, args in [
                ("get_items", {"item_ids": ["x", "x"], "select": [], "presence": ["notes", "serialNumber"]}),
                ("get_inventory_statistics", {"metrics": ["notes", "serialNumber"]}),
            ]:
                resp = _rpc(client, "tools/call", {"name": name, "arguments": args})
                assert resp.status_code == 200 and "PRIVATE-" not in resp.text
                result = resp.json()["result"]
                assert not result.get("isError")
                assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
            assert calls.count("/api/v1/entities/x") == 2 and calls.count("/api/v1/users/self") == 2


def test_partial_batch_preserves_siblings_and_reports_row_outcomes():
    from loguru import logger

    def upstream(request):
        path = request.url.path
        if path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "u", "defaultGroupId": "g", "groupIds": ["g"]})
        if path.endswith(("/lost", "/path-lost/path")):
            raise httpx.RemoteProtocolError("sensitive disconnect")
        if path.endswith("/slow"):
            raise httpx.ReadTimeout("sensitive timeout")
        if path.endswith("/path"):
            return httpx.Response(200, json=[])
        key = path.split("/")[-1]
        return httpx.Response(200, json={"id": key, "name": "sensitive name", "entityType": {"isLocation": False}})

    app = _app()
    with TestClient(app, base_url="http://localhost") as client:
        assert client.portal is not None
        api = HomeboxClient(base_url="http://homebox.test/api/v1", transport=httpx.MockTransport(upstream))
        app.state.profiles[READER].client = api
        logs = []
        sink = logger.add(logs.append, format="{message}", filter=lambda r: r["extra"].get("channel") == "mcp")
        try:
            page = _call(
                client, "get_items", item_ids=["lost", "ok", "slow", "path-lost"], select=[], include_path=True
            )
            assert not page["complete"] and "sensitive" not in json.dumps(page)
            assert [r["status"] for r in page["rows"]] == ["unavailable", "ok", "upstream_timeout", "unavailable"]
            assert page["rows"][1]["path"] == []
            event = next(row for row in map(json.loads, logs) if row.get("tool") == "get_items")
            assert event["result"] == "partial"
            assert event["batch_rows"] == {"unavailable": 2, "upstream_timeout": 1, "ok": 1}
            assert "sensitive" not in json.dumps(event)
            schema = next(t for t in _rpc(client, "tools/list").json()["result"]["tools"] if t["name"] == "get_items")[
                "outputSchema"
            ]
            assert "unavailable_fields" in json.dumps(schema) and "upstream_timeout" in json.dumps(schema)
        finally:
            logger.remove(sink)
            client.portal.call(api.aclose)


@pytest.mark.asyncio
async def test_profile_scans_share_actual_io_capacity_and_release_after_cancellation(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock

    import mcp_types as types

    from homebox_companion.homebox.reads import PARALLEL
    from server.mcp.server import Profile

    full = asyncio.Event()
    release = asyncio.Event()
    active = peak = 0

    async def upstream(request):
        nonlocal active, peak
        path = request.url.path
        if path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "u", "defaultGroupId": "g", "groupIds": ["g"]})
        if path.endswith("/path"):
            return httpx.Response(200, json=[])
        key = path.split("/")[-1]
        if key.startswith("scan") and key not in ("scan0", "scan1"):
            active += 1
            peak = max(peak, active)
            try:
                if active == PARALLEL:
                    full.set()
                await release.wait()
            finally:
                active -= 1
        return httpx.Response(200, json={"id": key, "name": "test", "entityType": {"isLocation": False}})

    app = _writer(tmp_path)
    async with HomeboxClient(base_url="http://test/api/v1", transport=httpx.MockTransport(upstream)) as api:
        app.state.homebox_client = api
        reader, writer = Profile(app, READER, None), Profile(app, WRITER, None)
        ctx = AsyncMock()

        async def call(profile, name, **args):
            return await profile.call_tool(ctx, types.CallToolRequestParams(name=name, arguments=args))

        async def scan(profile):
            return await call(profile, "get_items", item_ids=[f"scan{i}" for i in range(20)], select=[])

        tasks = [asyncio.create_task(scan(p)) for p in (reader, writer, reader)]
        try:
            async with asyncio.timeout(5):
                await full.wait()
                assert (await scan(reader)).is_error
                lookup = await call(reader, "get_item", item_id="interactive")
                assert lookup.structured_content["item"]["id"] == "interactive"
                assert active == peak == PARALLEL
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            release.set()
            reader.close()
            writer.close()
        assert active == 0
        assert not reader.scans.locked() and not writer.scans.locked()


@pytest.mark.parametrize("level,failed_sink", [("INFO", False), ("DEBUG", False), ("TRACE", False), ("TRACE", True)])
def test_dedicated_activity_log_is_bounded_and_private_on_replay(tmp_path, monkeypatch, level, failed_sink, capsys):
    from loguru import logger

    from homebox_companion.core import logging as app_logging
    from homebox_companion.inventory.receipts import receipt_reference

    monkeypatch.chdir(tmp_path)
    app = _writer(tmp_path, log_level=level)
    if failed_sink:
        (tmp_path / "logs").write_text("unavailable")
    key = str(uuid4())
    changes = []

    def upstream(req):
        if req.url.path.endswith("/users/self"):
            return httpx.Response(200, json={"id": "owner", "groupId": "group", "groupIds": ["group"]})
        if req.method == "POST":
            changes.append(req.method)
            return httpx.Response(201, json={"id": "tag", "name": "private-tag"})
        return httpx.Response(
            200, json={"items": [{"id": "private-id", "name": "private-item", "quantity": 1}], "total": 1}
        )

    try:
        with TestClient(app, base_url="http://localhost") as client:
            shared = HomeboxClient(base_url="http://homebox.test/api/v1", transport=httpx.MockTransport(upstream))
            for profile in app.state.profiles.values():
                profile.client = shared
            try:
                _call(client, "list_items", select=["name"], query="private-query", page_size=10)
                _rpc(client, "tools/call", {"name": "list_items", "arguments": {"private-argument": "private-value"}})
                _rpc(client, "tools/call", {"name": "private-unknown"})
                args = {"name": "create_tag", "arguments": {"name": "private-tag", "idempotency_key": key}}
                for _ in range(2):
                    assert (
                        not _rpc(client, "tools/call", args, path=WRITER, headers=WRITE_AUTH)
                        .json()["result"]
                        .get("isError")
                    )
                assert _rpc(client, "tools/list", headers={"Authorization": "Bearer private-token"}).status_code == 401
                assert (
                    client.get(READER + "/files", headers={**BEARER, "X-HBC-Transfer": "private-transfer"}).status_code
                    == 404
                )
                app_logging.emit_event("llm", "test", {"content": "private-llm"})
            finally:
                assert client.portal is not None
                client.portal.call(shared.aclose)
    finally:
        logger.remove()
    stderr = capsys.readouterr().err
    assert all(
        value not in stderr
        for value in ("private-", key, "receipt_ref", "Record was:", "reader-secret", "writer-secret")
    )
    assert changes == ["POST"]
    if failed_sink:
        assert "unavailable" in stderr
        return
    files = tmp_path / "logs"
    content = next(files.glob("mcp_*.log")).read_text(encoding="utf8")
    assert not any(secret in content for secret in ("private-", key, "reader-secret", "writer-secret", "hb_example"))
    assert "receipt_ref" not in next(files.glob("homebox_companion_*.log")).read_text(encoding="utf8")
    assert "receipt_ref" not in next(files.glob("llm_debug_*.log")).read_text(encoding="utf8")
    events = [json.loads(line) for line in content.splitlines()]
    assert [e["result"] for e in events] == [
        "ok",
        "invalid_arguments",
        "unknown_tool",
        "completed",
        "completed",
        "unauthorized",
        "transfer_failed",
    ]
    read = events[0]
    assert read["endpoint"] == READER and read["action"] == "read" and read["response_bytes"] > 0
    assert read["upstream_calls"] == 2 and read["routes"] == {"identity": 1, "entities": 1}
    assert read["request_id"] and read["duration_ms"] >= 0
    assert ("arguments" in read) == (level != "INFO")
    if level != "INFO":
        assert read["arguments"] == ["page_size", "query", "select"] and read["page_size"] == 10
    assert ("upstream_headers_ms" in read) == (level == "TRACE")
    if level == "TRACE":
        assert read["bind_ms"] >= 0 and set(read["upstream_headers_ms"]) == {"identity", "entities"}
    assert changes == ["POST"]
    writes = [e for e in events if e["action"] == "write"]
    assert [e["replay"] for e in writes] == [False, True]
    assert all(e["receipt_ref"] == receipt_reference(key) and e["endpoint"] == WRITER for e in writes)
    assert events[-1]["action"] == "download" and events[-1]["http_status"] == 404
