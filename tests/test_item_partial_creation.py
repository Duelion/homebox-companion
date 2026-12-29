"""Keep known Homebox creations visible when later operations fail."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from homebox_companion import HomeboxAuthError, HomeboxClient
from homebox_companion.core.config import Settings
from server.api import items as items_api
from server.app import create_app
from server.dependencies import get_mutation_gateway, get_verified_gateway

pytestmark = pytest.mark.unit


@pytest.fixture
def gateway(monkeypatch):
    # Gateway methods are dynamic delegates to this client's API surface.
    gateway = AsyncMock(spec=HomeboxClient)
    item = {"id": "created-id", "name": "Lamp", "parent": {"id": "location"}, "tags": [], "quantity": 1}
    gateway.create_item.return_value = item
    item["entityType"] = {"isLocation": False}
    gateway.get_item.side_effect = lambda key: (
        item if key == item["id"] else {"id": key, "entityType": {"isLocation": key != "container"}}
    )
    gateway.update_item.return_value = item
    gateway.ensure_asset_ids.return_value = 0
    gateway.access = SimpleNamespace(group_id="test")
    gateway.base_url = "test"
    monkeypatch.setattr(items_api, "get_valid_tag_ids", AsyncMock(return_value=set()))
    return gateway


async def submit(gateway, items):
    app = create_app(Settings(disable_update_check=True))
    app.dependency_overrides[get_verified_gateway] = lambda: gateway
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        return await client.post("/api/items", json={"items": items, "location_id": "location"})


@pytest.mark.asyncio
@pytest.mark.parametrize("extended", [False, True])
async def test_explicit_container_wins_over_location_with_or_without_enrichment(gateway, extended):
    item = {"name": "Lamp", "parent_id": "container", "location_id": "item-location"}
    if extended:
        item["manufacturer"] = "Example"
    response = await submit(gateway, [item])
    assert response.status_code == 200
    assert gateway.create_item.call_args.args[0].parent_id == "container"
    if extended:
        assert gateway.update_item.call_args.args[1]["parentId"] == "container"
    else:
        gateway.update_item.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["get_item", "update_item"])
async def test_post_create_auth_failure_returns_created_id_and_stops_batch(gateway, stage):
    if stage == "get_item":
        gateway.get_item.side_effect = [
            {"id": "location", "entityType": {"isLocation": True}},
            HomeboxAuthError("Expired"),
        ]
    else:
        gateway.update_item.side_effect = HomeboxAuthError("Expired")
    response = await submit(
        gateway,
        [
            {"name": "Lamp", "purchase_price": 0},
            {"name": "Unattempted chair"},
            {"name": "Unattempted table"},
        ],
    )

    assert response.status_code == 207
    assert [item["id"] for item in response.json()["created"]] == ["created-id"]
    assert response.json()["errors"] == [
        "Authentication failed for 'Lamp'",
        "2 more item(s) not attempted due to auth failure",
    ]
    gateway.create_item.assert_awaited_once()
    gateway.delete_item.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [RuntimeError("Unavailable"), TimeoutError()])
async def test_failed_enrichment_preserves_the_item(gateway, failure):
    gateway.update_item.side_effect = failure
    response = await submit(gateway, [{"name": "Lamp", "manufacturer": "Example"}])
    assert response.status_code == 207
    assert response.json()["created"][0]["id"] == "created-id"
    assert "Check its details" in response.json()["errors"][0]
    gateway.delete_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_auth_failure_before_creation_does_not_claim_an_item_exists(gateway):
    gateway.create_item.side_effect = HomeboxAuthError("Expired")

    response = await submit(gateway, [{"name": "Lamp", "purchase_price": 0}])

    assert response.status_code == 207
    assert response.json()["created"] == []
    gateway.delete_item.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid",
    [
        {"quantity": 0},
        {"quantity": 1.5},
        {"quantity": ""},
        {"name": "   "},
        {"name": "x" * 256},
        {"purchase_price": -1},
    ],
)
async def test_invalid_batch_rejected_before_any_creation(gateway, invalid):
    response = await submit(gateway, [{"name": "Valid first"}, {"name": "Invalid second", **invalid}])
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][:3] == ["body", "items", 1]
    gateway.create_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_trimmed_name_and_zero_price_are_accepted(gateway):
    response = await submit(gateway, [{"name": "  Lamp  ", "quantity": 1, "purchase_price": 0}])
    assert response.status_code == 200
    assert gateway.create_item.call_args.args[0].name == "Lamp"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "url", "payload"),
    [
        ("DELETE", "items/location", None),
        ("PUT", "items/location", {"name": "wrong"}),
        ("PUT", "items/container", {"location_id": "container"}),
        ("PUT", "items/container", {"parent_id": "location"}),
        ("PUT", "locations/container", {"name": "wrong"}),
        ("PUT", "locations/location", {"name": "wrong", "parent_id": "container"}),
        ("POST", "locations", {"name": "wrong", "parent_id": "container"}),
        (
            "POST",
            "items",
            {"items": [{"name": "A"}, {"name": "B", "parent_id": "location"}], "location_id": "location"},
        ),
        ("POST", "items", {"items": [{"name": "A", "location_id": "container"}]}),
        ("POST", "items/location/attachments", None),
    ],
)
async def test_browser_mutations_reject_swapped_entity_types(gateway, method, url, payload):
    from io import BytesIO

    from PIL import Image

    app = create_app(Settings(disable_update_check=True))
    app.dependency_overrides[get_mutation_gateway] = lambda: gateway
    app.dependency_overrides[get_verified_gateway] = lambda: gateway
    files = None
    if url.endswith("attachments"):
        image = BytesIO()
        Image.new("RGB", (8, 8)).save(image, format="JPEG")
        files = {"file": ("img.jpg", image.getvalue(), "image/jpeg")}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        result = await client.request(
            method, "/api/" + url, json=payload, files=files, headers={"Authorization": "Bearer test"}
        )
    assert result.status_code == 422
    assert "type mismatch" in result.text
    for name in (
        "update_item",
        "create_item",
        "update_location",
        "create_location",
        "delete_item",
        "upload_attachment",
    ):
        getattr(gateway, name).assert_not_awaited()


@pytest.mark.asyncio
async def test_attachment_preparation_precedes_collection_lock(gateway, monkeypatch):
    from homebox_companion.inventory.mutations import collection_lock

    lock = collection_lock(gateway)

    async def compress(*args):
        assert not lock.locked()
        return b"photo", "image/jpeg"

    async def upload(**kwargs):
        assert lock.locked()
        return {"id": "photo"}

    monkeypatch.setattr(items_api, "run_image_processing", compress)
    gateway.upload_attachment.side_effect = upload
    app = create_app(Settings(disable_update_check=True))
    app.dependency_overrides[get_verified_gateway] = lambda: gateway
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        result = await client.post(
            "/api/items/created-id/attachments",
            headers={"Authorization": "Bearer test"},
            files={"file": ("image.jpg", b"photo", "image/jpeg")},
        )
    assert result.status_code == 200
    gateway.upload_attachment.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["completed", "outcome_unknown", "created_incomplete"])
async def test_scan_receipt_replay_is_bound_to_collection_and_row(gateway, status):
    from uuid import uuid4

    gateway.access.identity_scope = "alice"
    gateway.list_tags.return_value = []
    if status == "outcome_unknown":
        gateway.create_item.side_effect = TimeoutError()
    if status == "created_incomplete":
        gateway.update_item.side_effect = TimeoutError()
    app = create_app(Settings(disable_update_check=True))
    app.dependency_overrides[get_verified_gateway] = lambda: gateway
    payload = {
        "submission_id": str(uuid4()),
        "items": [{"name": "Lamp", "manufacturer": "Acme"}],
        "location_id": "location",
    }
    receipts = app.state.receipts
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test", headers={"Authorization": "Bearer test"}
        ) as client:
            missing = await client.post("/api/items", json={**payload, "lookup_only": True})
            assert missing.json()["status"] == "outcome_unknown"
            gateway.create_item.assert_not_awaited()
            first = await client.post("/api/items", json=payload)
            assert first.json()["status"] == status
            if status != "outcome_unknown":
                assert first.json()["created"][0]["id"] == "created-id"
            receipts.close()
            receipts.recover()
            for lookup in (True, False):
                again = await client.post("/api/items", json={**payload, "lookup_only": lookup})
                assert again.json() == first.json()
            changed = await client.post("/api/items", json={**payload, "items": [{"name": "Chair"}]})
            assert changed.status_code == 409
            gateway.access.group_id = "other"
            assert (await client.post("/api/items", json=payload)).status_code == 409
            gateway.create_item.assert_awaited_once()
            gateway.delete_item.assert_not_awaited()
            if status != "outcome_unknown":
                gateway.update_item.assert_awaited_once()
    finally:
        receipts.close()


def test_second_worker_cannot_recover_active_receipts(tmp_path):
    from homebox_companion.inventory.receipts import Receipts

    owner = Receipts(tmp_path / "receipts.db")
    other = Receipts(owner.path)
    try:
        owner.recover()
        owner.reserve("key", "binding", "instance", "user", "group", "scan_create")
        owner.checkpoint("key", {"id": "item"})
        with pytest.raises(RuntimeError, match="one worker"):
            other.recover()
        active = owner.lookup("key", "binding")
        assert active and active.status == "in_progress"
        owner.close()
        other.recover()
        recovered = other.lookup("key", "binding")
        assert recovered and recovered.status == "outcome_unknown" and recovered.id == "item"
    finally:
        owner.close()
        other.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outage", [True, False])
async def test_tag_validation_rejects_only_tagged_rows_before_creation(gateway, outage):
    from uuid import uuid4

    gateway.access.identity_scope = "alice"
    gateway.list_tags.return_value = []
    if outage:
        gateway.list_tags.side_effect = TimeoutError()
    app = create_app(Settings(disable_update_check=True))
    app.dependency_overrides[get_verified_gateway] = lambda: gateway
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
            payload = {
                "submission_id": str(uuid4()),
                "location_id": "location",
                "items": [{"name": "Lamp", "tag_ids": ["missing"]}],
            }
            response = await client.post("/api/items", json=payload)
            assert response.json()["status"] == "rejected"
            assert ("verify tags" if outage else "no longer exist") in response.json()["errors"][0]
            gateway.create_item.assert_not_awaited()
            response = await client.post(
                "/api/items", json={**payload, "submission_id": str(uuid4()), "items": [{"name": "Radio"}]}
            )
            assert response.json()["status"] == "completed"
            gateway.create_item.assert_awaited_once()
    finally:
        app.state.receipts.close()
