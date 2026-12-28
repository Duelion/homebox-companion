"""Inventory commands. Re-read the target inside the collection lock before a full PUT."""

from typing import Annotated, Any, Self

from pydantic import Field, model_validator

from ..core.exceptions import HomeboxAPIError
from ..homebox.client import HomeboxGateway
from ..homebox.models import ItemCreate
from ..homebox.relationships import (
    ItemPlacement,
    check_move,
    item_update_payload,
    preflight_item_placement,
    validate_entity,
)
from .dispatch import Query, QueryError
from .mutations import Mutation
from .queries import Identifier, revision
from .receipts import Outcome

Name = Annotated[str, Field(min_length=1, max_length=255, pattern=r"\S")]
Tags = Annotated[list[Identifier], Field(max_length=200)]
Row = dict[str, Any]


class NewLocation(Query):
    name: Name
    description: str = ""
    parent_id: Identifier | None = None


class NewTag(Query):
    name: Name
    description: str = ""
    color: str = ""


class Details(Query):
    notes: str | None = None
    manufacturer: str | None = None
    model_number: str | None = None
    serial_number: str | None = None
    purchase_from: str | None = None
    purchase_price: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class NewItem(Details):
    name: Name
    location_id: Identifier
    quantity: int = Field(default=1, ge=1)
    description: str = Field(default="", max_length=1000)
    tag_ids: Tags = []


class Revision(Query):
    expected_revision: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class ItemTarget(Revision):
    item_id: Identifier


class LocationTarget(Revision):
    location_id: Identifier


class TagTarget(Revision):
    tag_id: Identifier


class AttachmentTarget(ItemTarget):
    attachment_id: Identifier


class ItemEdit(ItemPlacement, Details, ItemTarget):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=1000)
    quantity: int | None = Field(default=None, ge=1)
    insured: bool | None = None
    archived: bool | None = None
    add_tag_ids: Tags | None = Field(default=None, min_length=1)
    replace_tag_ids: Tags | None = Field(default=None, description="Entire replacement tag set. [] removes all tags.")
    location_id: Identifier | None = None
    parent_id: Identifier | None = None
    location_override_id: Identifier | None = None

    @model_validator(mode="after")
    def check_edit(self) -> Self:
        if self.add_tag_ids is not None and self.replace_tag_ids is not None:
            raise ValueError("Choose add_tag_ids or replace_tag_ids")
        changed(self)
        return self


class LocationEdit(LocationTarget):
    name: Name | None = None
    description: str | None = None
    parent_id: Identifier | None = None
    clear_parent: bool = False

    @model_validator(mode="after")
    def check_edit(self) -> Self:
        if self.parent_id and self.clear_parent:
            raise ValueError("Choose parent_id or clear_parent")
        changed(self)
        return self


class TagEdit(TagTarget):
    name: Name | None = None
    description: str | None = None
    color: str | None = None

    @model_validator(mode="after")
    def check_edit(self) -> Self:
        changed(self)
        return self


def changed(params: Query) -> list[str]:
    fields = [
        key
        for key, value in params.model_dump(exclude_none=True, exclude_unset=True).items()
        if key not in {"expected_revision", "item_id", "tag_id"}
        and not (key == "location_id" and isinstance(params, LocationTarget))
        and not (key.startswith("clear_") and not value)
    ]
    if not fields:
        raise ValueError("Supply at least one change")
    return sorted(fields)


async def entity(g: HomeboxGateway, key: str, *, location: bool) -> Row:
    row = await g.get_item(key)
    try:
        validate_entity(row, key, location=location)
    except ValueError as exc:
        raise QueryError(str(exc)) from exc
    return row


async def current(g: HomeboxGateway, params: Revision) -> Row:
    if isinstance(params, ItemTarget):
        row = await entity(g, params.item_id, location=False)
    elif isinstance(params, LocationTarget):
        row = await entity(g, params.location_id, location=True)
    elif isinstance(params, TagTarget):
        row = await g.get_tag(params.tag_id)
        if row.get("id") != params.tag_id:
            raise QueryError("Expected a tag ID.")
    else:
        raise QueryError("Missing target.")
    if params.expected_revision and params.expected_revision != revision(row):
        raise QueryError("Record changed. Refresh it and prepare a new change.")
    return row


async def verify_tags(g: HomeboxGateway, ids: list[str]) -> None:
    if ids and not set(ids).issubset(t["id"] for t in await g.list_tags()):
        raise QueryError("Unknown tag. Refresh list_tags.")


def saved(row: Row, fields: list[str], expected: str | None = None) -> Outcome:
    if not row.get("id") or (expected and row["id"] != expected):
        raise QueryError("Cannot verify the saved ID.")
    result = Outcome(status="completed", id=row["id"], changed_fields=fields)
    if "name" in fields and isinstance(row.get("name"), str):
        result._saved_name = row["name"][:255]
    return result


async def create(ctx: Mutation, params: NewLocation | NewTag | NewItem) -> Outcome:
    g = ctx.gateway
    if isinstance(params, NewItem):
        await entity(g, params.location_id, location=True)
        await verify_tags(g, params.tag_ids)
        payload = ItemCreate(
            name=params.name,
            quantity=params.quantity,
            description=params.description,
            parent_id=params.location_id,
            tag_ids=params.tag_ids,
        )
        ctx.begin()
        row = await g.create_item(payload)
        ctx.checkpoint(id=row["id"])
        extras = params.model_dump(include=set(Details.model_fields), exclude_none=True)
        if extras:
            try:
                await edit_item(ctx, ItemEdit(item_id=row["id"], **extras))
            except HomeboxAPIError as exc:
                if exc.context.get("status_code") not in {400, 403, 404, 422}:
                    raise
                return Outcome(
                    status="created_incomplete",
                    id=row["id"],
                    message="Item created. Inspect it and update the existing ID to finish. Do not recreate.",
                )
    elif isinstance(params, NewLocation):
        if params.parent_id:
            await entity(g, params.parent_id, location=True)
        ctx.begin()
        row = await g.create_location(**params.model_dump())
    else:
        ctx.begin()
        row = await g.create_tag(**params.model_dump())
    ctx.checkpoint(id=row["id"])
    return saved(row, changed(params))


async def edit_item(ctx: Mutation, p: ItemEdit) -> Outcome:
    g = ctx.gateway
    row = await current(g, p)
    placement = p.model_dump(include=set(ItemPlacement.model_fields))
    cache = {}

    async def read(key: str) -> Row:
        if key not in cache:
            cache[key] = await g.get_item(key)
        return cache[key]

    for target, location in [(p.location_id, True), (p.parent_id, False), (p.location_override_id, True)]:
        if target:
            parent = await read(target)
            if parent.get("id") != target or (parent.get("entityType") or {}).get("isLocation") is not location:
                raise QueryError("Destination type mismatch. Check the parent and location IDs.")
    await preflight_item_placement(row, item_id=p.item_id, get_entity=read, get_version=g.get_version, **placement)
    payload = item_update_payload(row, **placement)
    mapping = {
        "model_number": "modelNumber",
        "purchase_price": "purchasePrice",
        "purchase_from": "purchaseFrom",
        "serial_number": "serialNumber",
    }
    for k, v in p.model_dump(exclude_none=True, exclude_unset=True).items():
        if k not in placement and k not in {"item_id", "expected_revision", "add_tag_ids", "replace_tag_ids"}:
            payload[mapping.get(k, k)] = v
    if p.add_tag_ids is not None or p.replace_tag_ids is not None:
        ids = p.add_tag_ids or p.replace_tag_ids or []
        await verify_tags(g, ids)
        payload["tagIds"] = list(dict.fromkeys((payload["tagIds"] if p.add_tag_ids else []) + ids))
    ctx.checkpoint(id=p.item_id)
    ctx.begin()
    result = await g.update_item(p.item_id, payload)
    outcome = saved(result, changed(p), p.item_id)
    if p.purchase_price is not None:
        outcome.purchase_price = result.get("purchasePrice")
    if p.quantity is not None:
        before, after = row["quantity"], result["quantity"]
        outcome.quantity_change = {"before": before, "saved": after, "unit_delta": after - before}
    if p.add_tag_ids is not None or p.replace_tag_ids is not None:
        tags = result.get("tags") or []
        outcome.tag_count = len(tags)
        outcome.tags_truncated = len(tags) > 200
        outcome.tag_ids = [t["id"] for t in tags[:200]]
    return outcome


async def edit_location(ctx: Mutation, p: LocationEdit) -> Outcome:
    row = await current(ctx.gateway, p)
    if p.parent_id:
        parent = await check_move(p.location_id, p.parent_id, ctx.gateway.get_item)
        if parent.get("id") != p.parent_id or (parent.get("entityType") or {}).get("isLocation") is not True:
            raise QueryError("Expected a parent location.")
    payload = item_update_payload(row, parent_id=p.parent_id, clear_parent=p.clear_parent)
    payload.update(p.model_dump(include={"name", "description"}, exclude_none=True))
    ctx.checkpoint(id=p.location_id)
    ctx.begin()
    return saved(await ctx.gateway.update_item(p.location_id, payload), changed(p), p.location_id)


async def edit_tag(ctx: Mutation, p: TagEdit) -> Outcome:
    row = await current(ctx.gateway, p)
    fields = ("name", "description", "color", "icon")
    if not all(k in row for k in fields) or not ({"parentId", "parent"} & row.keys()):
        raise QueryError("Incomplete tag detail. Cannot safely preserve existing fields.")
    parent = row.get("parent")
    parent_id = row.get("parentId")
    if parent is not None:
        if not isinstance(parent, dict) or not parent.get("id") or ("parentId" in row and parent_id != parent["id"]):
            raise QueryError("Cannot verify tag parent. Refresh the tag detail.")
        parent_id = parent["id"]
    if parent_id is not None and (not isinstance(parent_id, str) or not parent_id.strip()):
        raise QueryError("Invalid tag parent ID.")
    payload = {k: row[k] or "" for k in fields}
    payload.update(p.model_dump(include={"name", "description", "color"}, exclude_none=True))
    ctx.checkpoint(id=p.tag_id)
    ctx.begin()
    result = await ctx.gateway.update_tag(p.tag_id, **payload, parent_id=parent_id)
    return saved(result, changed(p), p.tag_id)


def attachment(row: Row, key: str) -> Row:
    for entry in row.get("attachments") or []:
        if entry.get("id") == key:
            return entry
    raise QueryError("Attachment not found on this item.")


async def delete(ctx: Mutation, p: ItemTarget | LocationTarget | TagTarget) -> Outcome:
    row = await current(ctx.gateway, p)
    key = row["id"]
    if isinstance(p, AttachmentTarget):
        attachment(row, p.attachment_id)
        ctx.checkpoint(id=key, attachment_id=p.attachment_id)
        ctx.begin()
        await ctx.gateway.delete_attachment(key, p.attachment_id)
        return Outcome(status="completed", id=key, attachment_id=p.attachment_id)
    evidence = await dependencies(ctx.gateway, row, p)
    ctx.checkpoint(id=key, **evidence)
    ctx.begin()
    if isinstance(p, ItemTarget):
        await ctx.gateway.delete_item(key)
    elif isinstance(p, LocationTarget):
        await ctx.gateway.delete_location(key)
    else:
        await ctx.gateway.delete_tag(key)
    if evidence["check_dependents"]:
        return Outcome(
            status="outcome_unknown",
            id=key,
            message="Target removed. Verify dependent effects before resolving. Do not repeat.",
        )
    return Outcome(status="completed", id=key)


async def dependencies(g: HomeboxGateway, row: Row, p: Revision) -> Row:
    """Bound evidence per relationship. Never certify unverified dependent effects."""
    facts: Row = {"check_dependents": False}
    key = row["id"]

    def record(name: str, ids: set[str], total: int | None = None) -> None:
        count = max(len(ids), total or 0)
        facts[name] = sorted(ids)[:100]
        facts[name + "_count"] = count
        facts[name + "_truncated"] = facts.get(name + "_truncated", False) or count > len(facts[name])
        if count:
            facts["check_dependents"] = True

    if isinstance(p, TagTarget):
        tags = await g.list_tags()
        record("child_tags", {t["id"] for t in tags if (t.get("parentId") or (t.get("parent") or {}).get("id")) == key})
        page = await g.list_items(tag_ids=[key], include_archived=True, page=1, page_size=100)
        record("assignments", {x["id"] for x in page["items"]}, page["total"])
    else:
        record("attachments", {a["id"] for a in row.get("attachments") or []})
        page = await g.list_items(location_id=key, include_archived=True, page=1, page_size=100)
        children = {x["id"] for x in row.get("children") or []}
        if isinstance(p, LocationTarget):
            locations = await g.list_locations(include_archived=True)
            children.update(
                x["id"] for x in locations if (x.get("parentId") or (x.get("parent") or {}).get("id")) == key
            )
            # A physical-location filter can include nested overrides. Only the
            # structural parent establishes a child relationship.
            page_all = await g.list_items(include_archived=True, page=1, page_size=100)
            candidates = {r["id"]: r for r in page_all["items"][:100]}
            matches = {r["id"]: r for r in page["items"][:100]}
            candidates.update(matches)
            overrides = set()
            for item_id, summary in candidates.items():
                if item_id in children:
                    continue
                parent = summary.get("parentId") or (summary.get("parent") or {}).get("id")
                physical = summary.get("locationId") or (summary.get("location") or {}).get("id")
                if parent != key and (not parent or not physical or item_id in matches or physical == key):
                    detail = await g.get_item(item_id)
                    if detail.get("id") != item_id:
                        raise QueryError("Cannot verify a dependent item.")
                    parent = detail.get("parentId") or (detail.get("parent") or {}).get("id")
                    physical = detail.get("locationId")
                if parent == key:
                    children.add(item_id)
                elif physical == key:
                    overrides.add(item_id)
                elif item_id in matches:
                    facts.update(unverified_membership=True, check_dependents=True)
            record("overrides", overrides)
            if any(x["total"] > min(100, len(x["items"])) for x in (page, page_all)):
                facts.update(overrides_truncated=True, children_truncated=True, check_dependents=True)
        else:
            children.update(x["id"] for x in page["items"])
        if isinstance(p, ItemTarget) and row.get("locationId"):
            facts.update(location_override=row["locationId"], check_dependents=True)
        record("children", children, page["total"] if isinstance(p, ItemTarget) else None)
    return facts
