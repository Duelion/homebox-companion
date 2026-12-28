"""Behavior contracts for the external inventory reader and structural preflight."""

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from homebox_companion.chat.tools import CHAT
from homebox_companion.core.exceptions import HomeboxAPIError, HomeboxAuthError
from homebox_companion.inventory import batch as batches
from homebox_companion.inventory import commands as commands
from homebox_companion.inventory import queries as q
from homebox_companion.inventory.dispatch import QueryError, dispatch_read
from homebox_companion.tooling import REGISTRATIONS
from homebox_companion.tooling.catalog import Exposure, read_catalog

MCP = read_catalog(REGISTRATIONS, audience=Exposure.MCP_ONLY)
STAMP = "2026-03-15T00:30:00.123456789-03:00"


def gateway(rows):
    g = MagicMock()
    g.base_url = "http://test"
    g.access.group_id = "a"
    g.access.identity_scope = "owner"

    async def listing(*, page, page_size, **kwargs):
        return {"items": rows[(page - 1) * page_size : page * page_size], "total": len(rows)}

    g.list_items = AsyncMock(side_effect=listing)
    g.list_locations = AsyncMock(return_value=[])
    g.get_item = AsyncMock()
    g.get_item_path = AsyncMock(return_value=[])
    return g


async def run(g, name="get_inventory_statistics", **args):
    return await dispatch_read(MCP, name, args, AsyncMock(return_value=g))


@pytest.mark.asyncio
async def test_delete_dependencies_follow_structural_children_even_when_archived_and_overridden():
    async def list_items(*, include_archived, page, page_size, location_id=None):
        assert include_archived
        rows = (
            [
                {"id": "box", "parent": {"id": "A"}},
                {"id": "child", "parent": {"id": "box"}, "archived": True, "locationId": "B"},
            ]
            if not location_id
            else []
        )
        return {"items": rows, "total": len(rows)}

    gateway = AsyncMock()
    gateway.list_items.side_effect = list_items
    facts = await commands.dependencies(gateway, {"id": "box", "children": []}, commands.ItemTarget(item_id="box"))
    assert facts["check_dependents"]
    assert facts["children"] == ["child"]


@pytest.mark.asyncio
async def test_485_tied_projected_rows_have_no_detail_location_or_path_reads():
    rows = [
        {"id": str(i), "name": "Drill", "createdAt": STAMP, "updatedAt": STAMP, "insured": False} for i in range(485)
    ]
    g = gateway(rows)
    args = {"select": ["createdAt", "updatedAt", "insured"], "order_by": "createdAt", "page_size": 100}
    found = []
    while True:
        result = await run(g, "list_items", **args)
        found.extend(result["rows"])
        if not result["continuation"]:
            break
        args["continuation"] = result["continuation"]
    assert found == [{"id": str(i), "createdAt": STAMP, "updatedAt": STAMP, "insured": False} for i in range(485)]
    assert g.list_items.await_count == 5
    g.list_locations.assert_not_called()
    g.get_item.assert_not_called()
    g.get_item_path.assert_not_called()
    with pytest.raises(ValidationError):
        await run(g, "list_items", select=["notes"])
    default = await run(g, "list_items")
    assert "createdAt" not in default["rows"][0] and "select" not in default["filters"]


@pytest.mark.asyncio
async def test_tied_order_byte_split_binds_identity_and_projection(monkeypatch):
    rows = [{"id": str(i), "name": "☀" * 120, "createdAt": STAMP} for i in range(9)]
    g = gateway(rows)
    monkeypatch.setattr(q, "RESULT_BYTES", 7200)
    args = {"select": ["name", "createdAt"], "order_by": "createdAt"}
    page = await run(g, "list_items", **args)
    cursor = page["continuation"]
    assert cursor["offset"] > 0
    with pytest.raises(QueryError):
        await run(g, "list_items", order_by="createdAt", select=["createdAt"], continuation=cursor)
    rows.reverse()
    with pytest.raises(QueryError, match="changed"):
        await run(g, "list_items", **args, continuation=cursor)
    rows.reverse()
    ids = []
    while True:
        ids.extend(r["id"] for r in page["rows"])
        if not page["continuation"]:
            break
        page = await run(g, "list_items", **args, continuation=page["continuation"])
    assert ids == [str(i) for i in range(9)]


@pytest.mark.asyncio
async def test_root_search_and_chat_isolation():
    g = gateway([])
    g.list_locations.return_value = [
        {"id": "r", "name": "Root"},
        {"id": "c", "parentId": "r", "name": "Child"},
        {"id": "old", "archived": True, "name": "Old"},
    ]
    r = await run(g, "list_locations", root_only=True)
    assert [x["id"] for x in r["rows"]] == ["r"]
    g.list_locations.assert_awaited_once_with(filter_children=True, include_archived=False)
    assert (await run(g, "list_locations", root_only=True, include_archived=True))["count"] == 2
    for conflict in [{"parent_id": "r"}, {"recursive": True}]:
        with pytest.raises(ValidationError):
            await run(g, "list_locations", root_only=True, **conflict)
    for name, arg in [
        ("list_locations", {"root_only": True}),
        ("list_items", {"select": ["name"]}),
        ("get_inventory_statistics", {"metrics": ["notes"]}),
    ]:
        with pytest.raises(ValidationError):
            CHAT[name].params.model_validate(arg)
    assert "get_items" not in CHAT


@pytest.mark.asyncio
async def test_combined_presence_is_private_once_per_item_across_overlapping_tags():
    tags = [{"name": "Root", "id": "p"}, {"name": "Sub", "id": "s", "parentId": "p"}]
    rows = [
        {
            "id": str(i),
            "name": "private-name",
            "quantity": 0.5,
            "tags": [tags[i % 2]],
            "assetId": " " if i % 2 else "asset",
            "createdAt": STAMP,
            "updatedAt": STAMP,
            "imageId": None,
        }
        for i in range(485)
    ]
    g = gateway(rows)
    g.list_tags = AsyncMock(return_value=tags)

    async def fetch(key):
        return {
            "id": key,
            "entityType": {"isLocation": False},
            "updatedAt": STAMP,
            "serialNumber": "private-serial",
            "notes": "private-note",
            "manufacturer": "  ",
            "purchaseDate": "0001-12-31",
            "soldDate": "",
            "warrantyExpires": None,
        }

    g.get_item.side_effect = fetch
    r = await run(
        g,
        metrics=[
            "notes",
            "assetId",
            "manufacturer",
            "tags",
            "hasPrimaryPhoto",
            "purchaseDate",
            "warrantyExpires",
            "serialNumber",
        ],
        tag_names=["Root", "Sub"],
        list_limit=0,
    )
    assert r["unique_total"] == 485 and r["unique_units"] == 242.5
    assert r["shared_by_all_tags"]["record_count"] == 242
    assert "private-" not in json.dumps(r) and "items" not in json.dumps(r)
    flags = r["union"]["metrics"]
    assert flags["assetId"] == {"present": 243, "missing": 242}
    for k in ["manufacturer", "purchaseDate", "warrantyExpires", "hasPrimaryPhoto"]:
        assert flags[k]["missing"] == 485
    assert flags["notes"]["present"] == 485
    assert g.get_item.await_count == 485 and g.list_items.await_count == 1


@pytest.mark.asyncio
async def test_santiago_calendar_inclusive_dst_and_missing_dates():
    times = [
        "2026-09-06T03:59:59Z",
        "2026-09-06T04:00:00Z",
        "2026-09-07T02:59:59Z",
        "2026-09-07T03:00:00Z",
        None,
        "0001-01-01T00:00:00Z",
    ]
    g = gateway([{"id": str(i), "quantity": 1, "createdAt": ts, "updatedAt": ts} for i, ts in enumerate(times)])
    r = await run(g, timezone="America/Santiago", group_by="createdAt", interval="day")
    assert r["buckets"] == {"2026-09-05": 1, "2026-09-06": 2, "2026-09-07": 1}
    assert r["missing_dates"] == {"createdAt": 2} and r["record_count"] == 6
    day = await run(
        g,
        timezone="America/Santiago",
        created_from="2026-09-06",
        updated_to="2026-09-06",
        group_by="updatedAt",
        interval="month",
    )
    assert day["record_count"] == 2 and day["buckets"] == {"2026-09": 2}
    assert (await run(g, group_by="createdAt", interval="year"))["buckets"] == {"2026": 4}
    g.get_item.assert_not_awaited()


@pytest.mark.parametrize(
    "options",
    [
        {"metrics": ["notes"], "list_limit": 1},
        {"metrics": ["notes", "notes"]},
        {"group_by": "createdAt", "timezone": "Unknown/Zone"},
        {"created_from": "2026-01-01", "created_to": "2025-01-01"},
        {"created_from": "2020-01-01", "created_to": "2026-01-01", "group_by": "createdAt"},
        {"metrics": ["serialNumber"], "operation": "sum"},
        {"created_to": "2025-02-29"},
    ],
)
def test_incompatible_analytics_rejected(options):
    with pytest.raises(ValidationError):
        MCP["get_inventory_statistics"].params.model_validate(options)


@pytest.mark.asyncio
async def test_inexact_scans_rejected_and_placement_detail_reused():
    row = {"id": "i", "quantity": 1, "parent": {"id": "box"}, "updatedAt": STAMP}
    g = gateway([row, row])
    with pytest.raises(QueryError):
        await run(g, metrics=["hasPrimaryPhoto"])
    g = gateway([row])
    g.get_item.return_value = {"id": "i", "entityType": {"isLocation": False}, "updatedAt": "different", "notes": "x"}
    with pytest.raises(QueryError):
        await run(g, metrics=["notes"])
    g = gateway([{"id": "box", "parent": {"id": "A"}, "quantity": 1}, row])
    g.list_locations.return_value = [{"id": k, "name": k} for k in ("A", "B")]
    g.get_location_tree = AsyncMock(
        return_value=[
            {"id": "A", "type": "location", "children": [{"id": "box", "type": "item"}]},
            {"id": "B", "type": "location", "children": [{"id": "i", "type": "item"}]},
        ]
    )
    g.get_item.return_value = {**row, "entityType": {"isLocation": False}, "notes": "private", "locationId": "B"}

    async def detail(key):
        return g.get_item.return_value if key == "i" else {"id": key, "entityType": {"isLocation": False}, "notes": ""}

    g.get_item.side_effect = detail
    r = await run(g, metrics=["location", "notes"])
    assert r["metrics"]["notes"]["present"] == 1 and r["metrics"]["location"]["present"] == 2
    assert g.get_item.await_count == 2


@pytest.mark.asyncio
async def test_batch_isolated_order_byte_budget_missing_and_permissions(monkeypatch):
    g = gateway([])

    async def get(key):
        if key == "gone":
            raise HomeboxAPIError("secret", context={"status_code": 404})
        if key == "denied":
            raise HomeboxAuthError("revoked")
        return {
            "id": key,
            "entityType": {"isLocation": key == "location"},
            "name": "ü" * (2000 if key == "big" else 100),
            "notes": "private",
            "manufacturer": None,
        }

    g.get_item.side_effect = get
    monkeypatch.setattr(batches, "RESULT_BYTES", 4700)
    args = {
        "item_ids": ["a", "a", "b", "gone", "big", "location"],
        "select": ["name", "manufacturer", "modelNumber"],
        "presence": ["notes"],
    }
    first = await run(g, "get_items", **args)
    assert first["continuation"] and not first["complete"] and first["count"] > 0
    g.get_item_path.assert_not_called()
    assert g.get_item.await_count == 2
    assert "private" not in json.dumps(first)
    item = first["rows"][0]
    assert item["item"]["manufacturer"] is None and item["unavailable_fields"] == ["modelNumber"]
    assert item["presence"] == {"notes": True}
    for changed in [{"include_path": True}, {"presence": []}, {"select": ["name"]}, {"item_ids": ["a", "b"]}]:
        with pytest.raises(QueryError):
            await run(g, "get_items", **(args | changed), continuation=first["continuation"])
    rows = first["rows"]
    while first["continuation"]:
        first = await run(g, "get_items", **args, continuation=first["continuation"])
        rows.extend(first["rows"])
    assert [(r["id"], r["status"]) for r in rows] == [
        ("a", "ok"),
        ("b", "ok"),
        ("gone", "unavailable"),
        ("big", "too_large"),
        ("location", "unavailable"),
    ]
    with pytest.raises(HomeboxAuthError):
        await run(g, "get_items", item_ids=["denied"])
    with pytest.raises(ValidationError):
        await run(g, "get_items", item_ids=["a"] * 51)
    with pytest.raises(ValidationError):
        await run(g, "get_items", item_ids=["a"], select=["notes"], presence=["notes"])
    with_path = await run(g, "get_items", item_ids=["a"], select=[], include_path=True)
    assert with_path["complete"] and with_path["rows"][0]["path"] == []


@pytest.mark.asyncio
async def test_revoked_batch_drains_outstanding_reads():
    g = gateway([])
    started = asyncio.Event()
    drained = asyncio.Event()

    async def read(key):
        if key == "blocked":
            await started.wait()
            raise HomeboxAuthError("revoked")
        try:
            started.set()
            await asyncio.Event().wait()
        finally:
            drained.set()

    g.get_item.side_effect = read
    with pytest.raises(HomeboxAuthError):
        await run(g, "get_items", item_ids=["blocked", "active"])
    assert drained.is_set()


@pytest.mark.asyncio
async def test_combined_scan_budget_preserves_interactive_access_and_drains_cancellation():
    from homebox_companion.homebox.reads import PARALLEL, limited_read

    active = 0
    full = asyncio.Event()

    async def hold():
        nonlocal active
        active += 1
        if active == PARALLEL:
            full.set()
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1

    tasks = [asyncio.create_task(limited_read(hold)) for _ in range(PARALLEL * 2)]
    try:
        await asyncio.wait_for(full.wait(), 1)
        assert active == PARALLEL
        assert await asyncio.wait_for(limited_read(AsyncMock(return_value="lookup"), scan=False), 1) == "lookup"
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    assert active == 0


@pytest.mark.asyncio
async def test_coordinated_upstream_retry_after_and_safe_diagnostics():
    import httpx

    from homebox_companion.homebox.client import HomeboxClient
    from homebox_companion.homebox.reads import Traffic, retry_seconds, traffic

    assert retry_seconds("invalid") == 1 and retry_seconds("1000000") == 86400

    def upstream(request):
        return httpx.Response(429, headers={"Retry-After": "65"}, content=b"private")

    stats = Traffic(read=True, scan=True)
    token = traffic.set(stats)
    try:
        async with HomeboxClient(base_url="http://test/api/v1", transport=httpx.MockTransport(upstream)) as client:
            for _ in range(2):
                with pytest.raises(HomeboxAPIError) as exc:
                    await client.get_item("test", "private-id")
                assert 64 <= exc.value.context["retry_after_seconds"] <= 65
            assert stats.requests == {"entity": 1}
            assert stats.throttled == stats.cooldown_denials == 1 and stats.retries == 0
            assert "private" not in str(stats)
    finally:
        traffic.reset(token)


@pytest.mark.asyncio
async def test_single_tag_budget_counts_only_visible_buckets():
    from datetime import date, timedelta

    rows = [
        {
            "id": str(i),
            "tags": [{"id": "t"}],
            "quantity": 1,
            "createdAt": f"{date(2024, 1, 1) + timedelta(days=i)}T00:00:00Z",
        }
        for i in range(512)
    ]
    g = gateway(rows)
    g.list_tags = AsyncMock(return_value=[{"name": "Tools", "id": "t"}])
    r = await run(g, tag_name="Tools", group_by="createdAt")
    assert len(r["buckets"]) == 512 and sum(r["buckets"].values()) == r["record_count"]
    rows.append({**rows[0], "id": "extra", "createdAt": "2026-01-01T00:00:00Z"})
    with pytest.raises(QueryError, match="buckets"):
        await run(g, tag_name="Tools", group_by="createdAt")


@pytest.mark.asyncio
async def test_analytics_and_batches_reject_malformed_private_data_and_classify_parent():
    g = gateway([{"id": "bad", "quantity": 1, "insured": {"notes": "private"}}])
    with pytest.raises(QueryError):
        await run(g, "list_items", select=["insured"])

    async def get(key):
        return {
            "id": key,
            "entityType": {"isLocation": False},
            "parent": {"id": "r", "name": "Room", "entityType": {"isLocation": True}},
            "notes": {"text": "private"} if key == "bad" else "ok",
        }

    g.get_item.side_effect = get
    with pytest.raises(QueryError):
        await run(g, metrics=["notes"])
    r = await run(g, "get_items", item_ids=["bad", "good"], select=["parent", "location"], presence=["notes"])
    assert not r["complete"] and "private" not in json.dumps(r)
    assert r["rows"][0] == {"id": "bad", "status": "unavailable"}
    assert r["rows"][1]["item"] == {"location": {"id": "r", "name": "Room"}, "parent": None}


@pytest.mark.asyncio
async def test_archive_selection_unlocated_items_real_dates_and_zero_prices():
    rows = [
        {"id": "a", "quantity": 0.25, "archived": False, "soldDate": "0001-01-01", "purchasePrice": 0},
        {"id": "b", "quantity": 2, "archived": True, "soldDate": "2025-06-15", "purchasePrice": 5},
    ]
    g = gateway(rows)
    g.get_location_tree = AsyncMock(return_value=[])
    for archive, count, units, present in [("active", 1, 0.25, 0), ("archived", 1, 2, 1), ("all", 2, 2.25, 1)]:
        r = await run(g, metrics=["purchasePrice", "location", "soldDate"], archive=archive)
        assert (r["record_count"], r["unit_count"]) == (count, units)
        assert r["metrics"]["location"]["missing"] == count
        assert r["metrics"]["purchasePrice"]["present"] == r["metrics"]["soldDate"]["present"] == present
    g.get_item.assert_not_called()


@pytest.mark.asyncio
async def test_transient_throttle_retries_once_and_wait_counts_against_deadline():
    from homebox_companion.homebox.reads import Traffic, limited_read, traffic

    error = HomeboxAPIError("throttled", context={"status_code": 429, "retry_after_seconds": 1})
    upstream = AsyncMock(side_effect=[error, "ok", error, "late"])
    stats = Traffic(read=True, scan=True)
    token = traffic.set(stats)
    try:
        assert await limited_read(upstream) == "ok"
        assert stats.retries == 1 and stats.wait >= 1
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.1):
                await limited_read(upstream)
        assert upstream.await_count == 3 and stats.retries == 1
        assert stats.wait >= 1.09
    finally:
        traffic.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["summary", "attachment", "unversioned"])
async def test_delete_revalidates_during_and_after_dependency_scan(change):
    original = {"id": "box", "name": "Before", "updatedAt": STAMP, "entityType": {"isLocation": False}}
    altered = {**original, "attachments": [{"id": "added"}]}
    rows = [{"id": str(i)} for i in range(1000)] + [dict(original)]
    if change == "summary":
        rows[-1].update(name="After", updatedAt="2026-10-15T00:00:00Z")
    g = gateway(rows)
    g.list_maintenance = AsyncMock(return_value=[])
    g.get_item.side_effect = [original, original if change == "summary" else altered]
    g.delete_item = AsyncMock()
    ctx = MagicMock(gateway=g)
    target = commands.ItemTarget(
        item_id="box", expected_revision=None if change == "unversioned" else q.revision(original)
    )
    with pytest.raises(QueryError):
        await commands.delete(ctx, target)
    assert g.list_items.await_count == 2
    ctx.begin.assert_not_called()
    g.delete_item.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_records_bounded_maintenance_evidence_before_sending_delete():
    item = {"id": "box", "entityType": {"isLocation": False}}
    g = gateway([item])
    g.get_item.return_value = item
    g.list_maintenance = AsyncMock(
        return_value=[{"id": str(i), "itemID": "box", "name": "private"} for i in range(101)]
        + [{"id": "other", "itemID": "another"}]
    )
    ctx = MagicMock(gateway=g)

    async def remove(key):
        assert key == "box"
        facts = ctx.checkpoint.call_args.kwargs
        assert facts["maintenance_count"] == 101 and facts["maintenance_truncated"]
        assert facts["check_dependents"] and len(facts["maintenance"]) == 100
        assert "private" not in json.dumps(facts) and "other" not in facts["maintenance"]

    g.delete_item = AsyncMock(side_effect=remove)
    result = await commands.delete(ctx, commands.ItemTarget(item_id="box"))
    assert result.status == "outcome_unknown"
    g.delete_item.assert_awaited_once_with("box")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changed",
    [
        {"updatedAt": "2026-10-15T00:00:00Z"},
        {"quantity": 100},
        {"archived": True},
        {"tags": []},
        {"name": "Different"},
    ],
)
async def test_conflicting_detail_never_contributes_to_exact_aggregate(changed):
    room = "00000000-0000-4000-8000-000000000001"
    item = {
        "id": "i",
        "quantity": 1,
        "name": "Tool",
        "updatedAt": STAMP,
        "archived": False,
        "tags": [{"id": "s"}],
        "parent": None,
    }
    g = gateway([item])
    g.list_locations.return_value = [{"id": room, "name": "Room"}]
    g.get_location_tree = AsyncMock(
        return_value=[{"id": room, "type": "location", "children": [{"id": "i", "type": "item"}]}]
    )
    g.get_item.return_value = {
        **item,
        "locationId": room,
        "entityType": {"isLocation": False},
        "notes": "private",
        **changed,
    }
    for args in [
        {"location_id": room, "group_by": "updatedAt"},
        {"metrics": ["tags", "notes"]},
        {"metrics": ["location"]},
    ]:
        with pytest.raises(QueryError):
            await run(g, **args)


@pytest.mark.asyncio
async def test_parentless_placement_must_be_confirmed_by_matching_detail():
    g = gateway([{"id": "i", "name": "x", "quantity": 1}])
    g.list_locations.return_value = [{"id": "A", "name": "Room"}]
    g.get_location_tree = AsyncMock(
        return_value=[{"id": "A", "type": "location", "children": [{"id": "i", "type": "item"}]}]
    )
    g.get_item.return_value = {"id": "i", "entityType": {"isLocation": False}, "locationId": "B"}
    with pytest.raises(QueryError):
        await run(g, metrics=["location"])
    g.get_item.return_value["locationId"] = "A"
    assert (await run(g, metrics=["location"]))["metrics"]["location"]["present"] == 1


@pytest.mark.asyncio
async def test_statistics_accept_advertised_defaults():
    schema = MCP["get_inventory_statistics"].params.model_json_schema()["properties"]
    defaults = {k: v["default"] for k, v in schema.items() if "default" in v}
    g = gateway([{"id": "a", "name": "test", "quantity": 1, "createdAt": STAMP, "purchasePrice": 7}])
    for args in [{"operation": "count"}, {"group_by": "createdAt"}, {"metrics": ["purchasePrice"]}]:
        assert await run(g, **(defaults | args)) == await run(g, **args)
    for args in [{"operation": "count", "interval": "year"}, {"metrics": ["name"], "field": "serialNumber"}]:
        with pytest.raises(ValidationError):
            await run(g, **args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malformed",
    [
        {"purchasePrice": {"notes": "secret"}},
        {"entityType": {"id": {"serialNumber": "secret"}}},
        {"purchasePrice": float("inf")},
        {"purchasePrice": True},
    ],
)
async def test_invalid_summary_values_never_pass_through_projection(malformed):
    g = gateway([{"id": "i", "name": "Tool", **malformed}])
    for args in [{}, {"select": ["purchasePrice", "entityTypeId"]}]:
        with pytest.raises(QueryError) as exc:
            await run(g, "list_items", **args)
        assert "secret" not in str(exc.value)


@pytest.mark.asyncio
async def test_batch_isolates_bad_fields_and_preserves_typed_user_values():
    g = gateway([])
    fields = [{"id": "a", "name": "Example", "type": "boolean", "booleanValue": False, "extra": "secret"}]
    changes = {
        "bad_qty": {"quantity": "20"},
        "bad_flag": {"insured": "no"},
        "bad_parent": {"parent": "wrong"},
        "bad_price": {"purchasePrice": float("nan")},
        "override": {"locationId": "r"},
    }

    async def get(key):
        return {
            "id": key,
            "entityType": {"isLocation": False},
            "quantity": 1.25,
            "insured": False,
            "purchasePrice": 0,
            "fields": fields,
            **changes.get(key, {}),
        }

    g.get_item.side_effect = get
    r = await run(
        g,
        "get_items",
        item_ids=["direct", *changes],
        select=["quantity", "insured", "parent", "locationId", "purchasePrice", "fields"],
    )
    assert not r["complete"] and "secret" not in json.dumps(r)
    assert [row["status"] for row in r["rows"]] == ["ok", *(["unavailable"] * 4), "ok"]
    direct = r["rows"][0]
    assert not direct["unavailable_fields"] and direct["item"]["locationId"] is None
    assert direct["item"]["fields"][0]["booleanValue"] is False
    assert r["rows"][-1]["item"]["locationId"] == "r"


@pytest.mark.asyncio
async def test_large_batches_bound_total_reads_across_byte_splits():
    from homebox_companion.inventory.dispatch import RESULT_BYTES, encoded_size

    g = gateway([])
    keys = [str(i) for i in range(50)]

    async def get(key):
        return {"id": key, "entityType": {"isLocation": False}, "notes": "x" * 52000}

    g.get_item.side_effect = get
    cursor = None
    found = []
    while True:
        page = await run(g, "get_items", item_ids=keys, select=["notes"], include_path=True, continuation=cursor)
        assert page["count"] == 1 and encoded_size(page) < RESULT_BYTES
        found.extend(row["id"] for row in page["rows"])
        cursor = page["continuation"]
        if not cursor:
            break
    assert found == keys
    assert g.get_item.await_count == g.get_item_path.await_count <= len(keys) + 1


@pytest.mark.asyncio
async def test_paginated_read_only_retries_throttled_page(retry_waits):
    import httpx

    from homebox_companion.homebox.client import HomeboxClient
    from homebox_companion.homebox.reads import Traffic, traffic

    pages = []

    def upstream(request):
        page = int(request.url.params["page"])
        pages.append(page)
        if page == 2 and len(pages) == 2:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"items": [{"id": str(page)}], "total": 2})

    stats = Traffic(read=True, scan=False)
    token = traffic.set(stats)
    try:
        async with HomeboxClient(base_url="http://test/api/v1", transport=httpx.MockTransport(upstream)) as api:
            assert await api.list_locations("token") == [{"id": "1"}, {"id": "2"}]
        assert len(retry_waits) == 1 and 1 <= retry_waits[0] <= 1.1
        assert pages == [1, 2, 2] and stats.requests == {"locations": 3}
        assert stats.throttled == stats.retries == 1 and stats.cooldown_denials == 0
    finally:
        traffic.reset(token)


@pytest.mark.asyncio
async def test_throttled_download_prevents_next_page_of_concurrent_read():
    import httpx

    from homebox_companion.homebox.client import HomeboxClient
    from homebox_companion.homebox.reads import Traffic, traffic

    started = asyncio.Event()
    resume = asyncio.Event()

    async def upstream(request):
        if "attachments" in request.url.path:
            return httpx.Response(429, headers={"Retry-After": "45"})
        started.set()
        await resume.wait()
        return httpx.Response(200, json={"items": [{"id": "r"}], "total": 2})

    stats = Traffic(read=True, scan=True)
    token = traffic.set(stats)
    try:
        async with HomeboxClient(base_url="http://test/api/v1", transport=httpx.MockTransport(upstream)) as api:
            task = asyncio.create_task(api.list_locations("token"))
            try:
                await asyncio.wait_for(started.wait(), 2)
                with pytest.raises(HomeboxAPIError) as exc:
                    await api.download_attachment("token", "item", "file", 1024)
                assert exc.value.context == {"status_code": 429, "retry_after_seconds": 45}
            finally:
                resume.set()
                with pytest.raises(HomeboxAPIError) as exc:
                    await task
            assert exc.value.context["status_code"] == 429
        assert stats.requests == {"locations": 1, "attachment": 1}
        assert stats.throttled == stats.cooldown_denials == 1 and stats.retries == 0
    finally:
        traffic.reset(token)


@pytest.mark.asyncio
async def test_streamed_bytes_counted_after_read_including_rejected_content():
    import httpx

    from homebox_companion.homebox.client import HomeboxClient
    from homebox_companion.homebox.reads import Traffic, traffic

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'["example"]'

    def upstream(request):
        return httpx.Response(200, stream=Stream())

    stats = Traffic(read=True, scan=True)
    token = traffic.set(stats)
    try:
        async with HomeboxClient(base_url="http://test/api/v1", transport=httpx.MockTransport(upstream)) as api:
            assert await api.list_field_names("token") == ["example"]
            assert await api.download_attachment("token", "item", "file", 1024) == b'["example"]'
            with pytest.raises(ValueError, match="large"):
                await api.download_attachment("token", "item", "file", 4)
        assert stats.received == 3 * len(b'["example"]') and stats.requests == {"fields": 1, "attachment": 2}
    finally:
        traffic.reset(token)


ROOM = "00000000-0000-4000-8000-000000000001"
BOX = "00000000-0000-4000-8000-000000000002"


@pytest.mark.asyncio
async def test_structural_filter_pages_and_counts_share_scope_and_keep_price_compatibility():
    rows = [
        {
            "id": str(i),
            "name": "Drill",
            "parent": {"id": BOX if i else ROOM},
            "quantity": 1.5,
            "purchasePrice": 0,
            "archived": i == 3,
            "locationId": ROOM,
            "tags": [{"id": "t"}],
        }
        for i in range(4)
    ]
    g = gateway(rows)
    g.list_tags = AsyncMock(return_value=[{"id": "t", "name": "Tools", "parentId": "a"}, {"id": "a", "name": "All"}])
    filters = {"structural_parent_id": BOX}
    first = await run(g, "list_items", include_archived=True, select=["name"], page_size=2, **filters)
    assert first["total"] == 3 and [r["id"] for r in first["rows"]] == ["1", "2"]
    resume = {"include_archived": True, "select": ["name"], "page_size": 2, "continuation": first["continuation"]}
    assert (await run(g, "list_items", **resume, **filters))["rows"] == [{"id": "3", "name": "Drill"}]
    with pytest.raises(QueryError):
        await run(g, "list_items", **resume, structural_parent_id=ROOM)
    for archive, count in [("active", 2), ("archived", 1), ("all", 3)]:
        legacy = await run(g, **filters, archive=archive, operation="count")
        assert legacy["record_count"] == legacy["without_purchase_price"] == count
        assert legacy["unpriced_items_truncated"] and not legacy["unpriced_items"]
        compact = await run(g, **filters, archive=archive, compact=True, operation="count")
        assert compact["record_count"] == count and compact["unit_count"] == 1.5 * count
        assert not {"note", "unpriced_items", "without_purchase_price", "unpriced_items_truncated"} & compact.keys()
        grouped = await run(g, **filters, archive=archive, compact=True, tag_names=["All", "Tools"])
        assert grouped["union"]["record_count"] == grouped["shared_by_all_tags"]["record_count"] == count
        assert [t["unit_count"] for t in grouped["tags"]] == [count * 1.5] * 2
        assert (await run(g, **filters, archive=archive, metrics=["purchasePrice"]))["metrics"]["purchasePrice"][
            "missing"
        ] == count
    g.get_item.assert_not_called()
    for invalid in [
        {"operation": "sum"},
        {"list_limit": 1},
        {"metrics": ["purchasePrice"]},
        {"parent_ids": [ROOM]},
        {"root_only": True},
    ]:
        with pytest.raises(ValidationError):
            await run(g, **filters, compact=True, **invalid)


def location_gateway(rows, effective):
    g = gateway(rows)
    target = {"id": ROOM, "name": "Room", "entityType": {"isLocation": True}}
    g.get_item.return_value = target
    g.delete_location = AsyncMock()

    async def listing(*, page, page_size, include_archived, filters=None):
        assert include_archived
        if filters:
            assert filters == {"parentIds": [ROOM]}
        source = effective if filters else rows
        # Model a server that caps pages below the requested size.
        size = min(page_size, 100)
        return {"items": source[(page - 1) * size : page * size], "total": len(source)}

    g.list_items.side_effect = listing
    return g


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [99, 100, 101, 485])
async def test_empty_location_deletes_with_complete_evidence_and_no_unrelated_detail_reads(count):
    g = location_gateway([{"id": str(i), "parent": {"id": BOX}} for i in range(count)], [])
    ctx = MagicMock(gateway=g)
    result = await commands.delete(ctx, commands.LocationTarget(location_id=ROOM))
    assert result.dependencies is not None
    assert result.status == "completed" and not result.dependencies.check_dependents
    assert all(r.count == 0 and not r.truncated for r in result.dependencies.relationships.values())
    assert g.list_items.await_count == (count + 99) // 100 + 1
    assert [call.args[0] for call in g.get_item.await_args_list] == [ROOM, ROOM]
    g.delete_location.assert_awaited_once_with(ROOM)


@pytest.mark.asyncio
async def test_late_override_archived_child_stored_elsewhere_and_bounded_preview():
    direct = [{"id": str(i), "parent": {"id": ROOM}} for i in range(101)]
    remote = {"id": "remote", "parent": {"id": ROOM}, "locationId": BOX, "archived": True}
    override = {"id": "override", "parent": {"id": BOX}, "archived": True}
    g = location_gateway([*direct, remote, override], [*direct, override])
    target = g.get_item.return_value
    g.get_item.side_effect = lambda key: target if key == ROOM else {**override, "locationId": ROOM}
    g.list_locations.return_value = [{"id": "shelf", "parentId": ROOM}]
    preview = await run(g, "get_delete_dependencies", target_type="location", target_id=ROOM)
    assert [call.args[0] for call in g.get_item.await_args_list] == [ROOM, "override", ROOM]
    g.delete_location.assert_not_called()
    edges = preview["dependencies"]["relationships"]
    assert edges["children"]["count"] == 103 and edges["children"]["truncated"] and len(edges["children"]["ids"]) == 100
    assert edges["overrides"] == {"count": 1, "truncated": False, "ids": ["override"]}
    ctx = MagicMock(gateway=g)
    outcome = await commands.delete(
        ctx, commands.LocationTarget(location_id=ROOM, expected_revision=preview["revision"])
    )
    assert outcome.dependencies is not None
    assert outcome.dependencies.model_dump() == preview["dependencies"]
    assert outcome.status == "outcome_unknown" and "Do not repeat" in outcome.message


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["interrupted", "duplicate", "conflict", "missing", "changed", "unverified"])
async def test_location_scan_failure_never_sends_delete(failure):
    row = {"id": "other", "parent": {"id": BOX}}
    g = location_gateway([row], [])
    if failure == "interrupted":
        g.list_items.side_effect = [{"items": [], "total": 0}, {"items": [row], "total": 2}, {"items": [], "total": 2}]
    elif failure == "duplicate":
        g = location_gateway([row, row], [])
    elif failure == "conflict":
        g = location_gateway([row], [{**row, "parent": {"id": ROOM}}])
    elif failure == "missing":
        g = location_gateway([], [row])
    elif failure == "unverified":
        g = location_gateway([row], [row])
        g.get_item.side_effect = [g.get_item.return_value, row]
    else:
        g.get_item.side_effect = [g.get_item.return_value, {**g.get_item.return_value, "name": "Renamed"}]
    ctx = MagicMock(gateway=g)
    with pytest.raises(QueryError):
        await commands.delete(ctx, commands.LocationTarget(location_id=ROOM))
    ctx.begin.assert_not_called()
    g.delete_location.assert_not_awaited()
