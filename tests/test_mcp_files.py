"""File target lifetime, privacy and bounded upstream reads."""

import base64
import hashlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import mcp_types as types
import pytest
from starlette.requests import Request

from homebox_companion import HomeboxClient
from homebox_companion.inventory.dispatch import QueryError
from homebox_companion.inventory.receipts import Receipts
from homebox_companion.tooling.files import upload_attachment
from server.mcp.files import IDENT, Transfers


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [301, 302, 307, 308, 200])
async def test_download_never_follows_redirect_or_exceeds_byte_budget(status):
    calls = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"x" * 65536
            yield b"y" * 65536
            pytest.fail("Read beyond the byte limit")

    def upstream(request):
        calls.append(request.url.host)
        return httpx.Response(status, headers={"location": "https://untrusted.example/private-link"}, stream=Stream())

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream), follow_redirects=True) as client:
        api = HomeboxClient(base_url="https://inventory.test/api/v1", client=client)
        with pytest.raises(ValueError) as exc:
            await api.download_attachment("secret", "item", "file", 65536)
        assert "private-link" not in str(exc.value)
    assert calls == ["inventory.test"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ok", "oversized", "expired", "substitution", "wrong_group"])
async def test_staging_never_reserves_a_write_and_state_is_single_use(tmp_path, mode):
    transfers = Transfers()
    gateway = MagicMock()
    gateway.base_url = "https://inventory.test"
    gateway.access = SimpleNamespace(identity_scope="user", group_id="group")
    gateway.get_item = AsyncMock(return_value={"id": "i", "entityType": {"isLocation": False}})
    receipts = Receipts(tmp_path / "journal.db")
    key = uuid4()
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

    async def prepare(state=None):
        return await transfers.prepare(upload_attachment.operation, gateway, args, receipts, key, state)

    try:
        prompt = await prepare()
        assert isinstance(prompt, types.InputRequiredResult) and prompt.meta and prompt.request_state
        target = prompt.meta[IDENT]["uploads"][0]
        state = prompt.request_state
        assert target["path"] == "/files" and target["credentials"] == "include"
        headers = [(k.lower().encode(), v.encode()) for k, v in target["headers"].items()]

        async def receive():
            raw = data
            if mode == "oversized":
                raw += b"!"
            if mode == "substitution":
                raw = raw.replace(b"sample", b"secret")
            return {"type": "http.request", "body": raw, "more_body": False}

        def request():
            return Request({"type": "http", "method": "PUT", "headers": headers}, receive)

        if mode == "expired":
            transfers.discard(state)
        elif mode == "wrong_group":
            gateway.access.group_id = "other"
        bind = AsyncMock(return_value=gateway)
        result = await transfers.serve(request(), bind)
        if mode == "ok":
            assert result.status_code == 204 and await prepare(state) == data
        else:
            assert result.status_code >= 400
        assert (await transfers.serve(request(), bind)).status_code == 404
        with pytest.raises(QueryError):
            await prepare(state)
        assert not transfers.active and receipts.db is not None
        assert receipts.db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0
    finally:
        transfers.close()
        receipts.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [307, 308, 500])
async def test_uncertain_upload_never_reposts_and_can_be_reconciled(tmp_path, monkeypatch, status):
    import json
    import sys

    from homebox_companion.inventory.mutations import dispatch_write
    from homebox_companion.inventory.receipts import main

    calls = []

    def upstream(req):
        calls.append(req.url.host)
        return httpx.Response(status, headers={"Location": "https://other.test/files"})

    g = MagicMock()
    g.base_url = "https://inventory.test"
    g.access = SimpleNamespace(identity_scope="user", group_id="group")
    g.get_item = AsyncMock(
        return_value={
            "id": "i",
            "entityType": {"isLocation": False},
            "attachments": [{"id": "old", "name": "sample.pdf"}],
        }
    )
    key = uuid4()
    receipts = Receipts(tmp_path / "test.db")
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

    async def run():
        return await dispatch_write(
            {"upload_attachment": upload_attachment.operation},
            "upload_attachment",
            args,
            g,
            receipts,
            key,
            "external-writer",
            file=data,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream), follow_redirects=True) as client:
        api = HomeboxClient(base_url=g.base_url, client=client)
        g.upload_attachment = lambda *args: api.upload_attachment("secret", *args)
        assert (await run()).status == "outcome_unknown"
        assert (await run()).status == "outcome_unknown"
        assert receipts.db is not None
        facts = json.loads(receipts.db.execute("SELECT facts FROM receipts").fetchone()[0])
        assert facts["before_attachments"] == ["old"] and facts["before_count"] == 1 and not facts["before_truncated"]
        receipts.close()
        argv = ["receipts", "--db", str(receipts.path), "--key", str(key), "--verified", "--resolve", "completed"]
        for extra in ([], ["--attachment-id", "old"]):
            monkeypatch.setattr(sys, "argv", argv + extra)
            with pytest.raises(SystemExit):
                main()
        monkeypatch.setattr(sys, "argv", argv + ["--attachment-id", "new"])
        main()
        replay = await run()
        assert replay.status == "completed" and replay.attachment_id == "new"
        assert calls == ["inventory.test"]
        receipts.close()


@pytest.mark.parametrize("status", ["outcome_unknown", "in_progress", "rejected"])
def test_reference_host_preserves_structured_upload_outcomes(status):
    from homebox_companion.file_host import FileHost

    outcome = {"status": status, "id": "i", "retry_after_seconds": 2}
    transport = httpx.MockTransport(
        lambda _: httpx.Response(200, json={"result": {"isError": True, "structuredContent": outcome}})
    )
    with httpx.Client(base_url="https://inventory.test", transport=transport) as client:
        assert FileHost(client).upload("i", "sample.pdf", "application/pdf", "manual", b"sample", uuid4()) == outcome


def test_matching_digest_does_not_make_truncated_jpeg_valid():
    from io import BytesIO

    from PIL import Image

    from homebox_companion.inventory.files import FileInput, verify

    buf = BytesIO()
    Image.new("RGB", (256, 256)).save(buf, format="JPEG")
    data = buf.getvalue()[:-100]
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
    params = FileInput.model_validate(
        {
            "id": "x",
            "name": "photo.jpg",
            "mimeType": "image/jpeg",
            "size": len(data),
            "digest": {"algorithm": "sha-256", "value": digest},
        }
    )
    with pytest.raises(QueryError):
        verify(params, data)


@pytest.mark.asyncio
async def test_download_detects_jpeg_despite_incorrect_stored_type_and_absent_size():
    from io import BytesIO

    from PIL import Image

    from homebox_companion.inventory import files, queries
    from homebox_companion.inventory.commands import AttachmentTarget

    buf = BytesIO()
    Image.new("RGB", (8, 8), "green").save(buf, format="JPEG")
    g = MagicMock()
    g.base_url = "http://test"
    g.access.group_id = "group"
    g.access.identity_scope = "owner"
    g.get_item = AsyncMock(
        return_value={
            "id": "i",
            "entityType": {"isLocation": False},
            "attachments": [{"id": "photo", "type": "photo", "mimeType": "text/plain; charset=utf-8"}],
        }
    )
    g.download_attachment = AsyncMock(return_value=buf.getvalue())
    listed = await queries.attachments(g, queries.Attachments(item_id="i"), extended=True)
    assert listed.rows[0]["mime_type"] == "text/plain; charset=utf-8" and listed.rows[0]["size"] is None
    g.download_attachment.assert_not_called()
    result = await files.download(g, AttachmentTarget(item_id="i", attachment_id="photo"))
    assert result.model_dump() == {"attachment_id": "photo", "mime_type": "image/jpeg", "size": len(buf.getvalue())}
    assert result.content == buf.getvalue()
