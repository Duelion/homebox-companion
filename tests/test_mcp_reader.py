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
    assert len(requests) == 2
    assert all(r.headers["Authorization"] == "Bearer hb_example" for r in requests)
    assert "X-Tenant" not in requests[0].headers
    assert requests[1].headers["X-Tenant"] == "workshop"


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
        # Avoid racing the older Homebox background thumbnail writer when
        # immediately removing files. Exercise real photos in the file host test.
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
            assert len(tools) == (7 if path == READER else 13 + 4 * delete)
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
    app = _writer(tmp_path, homebox_url=homebox_test_account.server.base_url, homebox_api_key=key.token)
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
                    for fmt, mime, category in [("JPEG", "image/jpeg", "photo"), ("PDF", "application/pdf", "manual")]:
                        buf = BytesIO()
                        Image.new("RGB", (80, 60), "green").save(buf, format=fmt)
                        data = buf.getvalue()
                        args = (item, "sample." + fmt.lower(), mime, category, data, uuid4())
                        result = writer.upload(*args)
                        assert result["attachment_id"] and writer.upload(*args) == result
                        assert reader.download(item, result["attachment_id"]) == data
            finally:
                proxy.terminate()
                server.should_exit = True
                thread.join(timeout=8)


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
