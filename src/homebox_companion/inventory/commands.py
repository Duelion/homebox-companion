"""Inventory commands. Re-read the target inside the collection lock before a full PUT."""

from datetime import date
from typing import Annotated, Any, Literal, Self

from pydantic import AfterValidator, BaseModel, Field, model_validator

from ..core.exceptions import HomeboxAPIError
from ..homebox.asset_id import normalize_asset_id
from ..homebox.client import HomeboxGateway
from ..homebox.models import ItemCreate
from ..homebox.relationships import (
    ItemPlacement,
    check_move,
    item_update_payload,
    preflight_item_placement,
    validate_entity,
)
from ..homebox.totals import inventory_pages, verify_observations
from .dispatch import Query, QueryError
from .explore import FilterID, verify_item_types
from .mutations import Mutation
from .queries import NIL_ID, Identifier, _parent, revision
from .receipts import DependencyEvidence, Outcome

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


class ItemCreation(Details):
    name: Name
    location_id: Identifier
    description: str = Field(default="", max_length=1000)
    tag_ids: Tags = []


class NewItem(ItemCreation):
    quantity: int = Field(default=1, ge=1)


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


class ItemChanges(ItemPlacement, Details, ItemTarget):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=1000)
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


class ItemEdit(ItemChanges):
    quantity: int | None = Field(default=None, ge=1)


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


def calendar_date(value: str) -> str:
    if value and date.fromisoformat(value).isoformat() != value:
        raise ValueError("Use YYYY-MM-DD")
    return value


Day = Annotated[str, Field(description="YYYY-MM-DD, or empty to clear."), AfterValidator(calendar_date)]
Quantity = Annotated[int | float, Field(gt=0, allow_inf_nan=False)]


class CustomField(Query):
    name: Name
    type: Literal["text", "number", "boolean"]
    value: str | int | bool

    @model_validator(mode="after")
    def check_type(self) -> Self:
        if type(self.value) is not {"text": str, "number": int, "boolean": bool}[self.type]:
            raise ValueError("Value must match the declared field type")
        if type(self.value) is int and not -(2**63) <= self.value < 2**63:
            raise ValueError("Custom number out of range")
        return self

    def payload(self) -> Row:
        return {"name": self.name, "type": self.type, self.type + "Value": self.value}


class FieldChange(Query):
    field_id: FilterID
    value: str | int | bool | None = Field(
        description="New typed value. Null resets text to empty, number to zero or boolean to false."
    )


class ExtendedFields(Query):
    entity_type_id: FilterID | None = None
    asset_id: (
        Annotated[str, Field(min_length=1, max_length=128, pattern=r"\S"), AfterValidator(normalize_asset_id)] | None
    ) = None
    purchase_date: Day | None = None
    warranty_expires: Day | None = None
    warranty_details: str | None = None
    lifetime_warranty: bool | None = None
    sold_date: Day | None = None
    sold_price: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    sold_to: str | None = None
    sold_notes: str | None = None
    add_fields: list[CustomField] | None = Field(default=None, min_length=1, max_length=100)

    def intent(self) -> Row:
        # v1 receipts encoded integral quantities as JSON integers.
        data = super().intent()
        quantity = data.get("quantity")
        if isinstance(quantity, float) and quantity.is_integer():
            data["quantity"] = int(quantity)
        return data


class ExtendedNew(ExtendedFields, ItemCreation):
    quantity: Quantity = 1
    insured: bool | None = None


class ExtendedEdit(ExtendedFields, ItemChanges):
    quantity: Quantity | None = None
    update_fields: list[FieldChange] | None = Field(default=None, min_length=1, max_length=100)


class NestedTag(NewTag):
    icon: str = Field(default="", max_length=255)
    parent_id: Identifier | None = None


class HierarchyEdit(TagEdit):
    icon: str | None = Field(default=None, max_length=255)
    parent_id: Identifier | None = None
    clear_parent: bool = False

    @model_validator(mode="after")
    def validate_parent(self) -> Self:
        if self.clear_parent and self.parent_id:
            raise ValueError("Choose parent_id or clear_parent")
        return self


async def check_tag_parent(g: HomeboxGateway, parent_id: str, target: str | None = None) -> None:
    if parent_id == NIL_ID:
        raise QueryError("Use clear_parent to remove a parent tag.")
    index = {row["id"]: row for row in await g.list_tags()}
    visited = {target}
    key: str | None = parent_id
    while key and key != NIL_ID:
        if key in visited or key not in index or len(visited) > 64:
            raise QueryError("Unknown parent, tag cycle or excessive nesting.")
        visited.add(key)
        tag = index[key]
        key = tag.get("parentId") or (tag.get("parent") or {}).get("id")


def apply_custom_fields(payload: Row, p: ExtendedEdit) -> None:
    fields = payload["fields"]
    by_id = {f.get("id"): f for f in fields}
    if len(by_id) != len(fields) or None in by_id:
        raise QueryError("Cannot preserve custom fields without distinct IDs.")
    for change in p.update_fields or []:
        field = by_id.pop(change.field_id, None)
        if not field:
            raise QueryError("Unknown or repeated field ID. Refresh get_item.")
        kind = field["type"]
        value = change.value if change.value is not None else {"text": "", "number": 0, "boolean": False}[kind]
        field.update(CustomField(name=field["name"], type=kind, value=value).payload())
    fields.extend(f.payload() for f in p.add_fields or [])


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


async def create(ctx: Mutation, params: NewLocation | NewTag | NewItem | ExtendedNew) -> Outcome:
    g = ctx.gateway
    if isinstance(params, (NewItem, ExtendedNew)):
        await entity(g, params.location_id, location=True)
        await verify_tags(g, params.tag_ids)
        payload = ItemCreate(
            name=params.name,
            quantity=params.quantity,
            description=params.description,
            parent_id=params.location_id,
            tag_ids=params.tag_ids,
        )
        options = {}
        if isinstance(params, ExtendedNew) and params.entity_type_id:
            await verify_item_types(g, [params.entity_type_id])
            options["entity_type_id"] = params.entity_type_id
        ctx.begin()
        row = await g.create_item(payload, **options)
        ctx.checkpoint(id=row["id"])
        extras = params.model_dump(
            exclude=set(NewItem.model_fields) - set(Details.model_fields) | {"entity_type_id"}, exclude_none=True
        )
        if extras:
            try:
                model = ExtendedEdit if isinstance(params, ExtendedNew) else ItemEdit
                _, updated = await _write_item(ctx, model(item_id=row["id"], **extras))
                if updated.get("id") != row["id"]:
                    raise QueryError("Cannot verify the saved ID.")
                row = updated
            except HomeboxAPIError as exc:
                if exc.context.get("status_code") not in {400, 403, 404, 422}:
                    raise
                return Outcome(
                    status="created_incomplete",
                    id=row["id"],
                    message="Item created. Inspect it and update the existing ID to finish. Do not recreate.",
                )
        outcome = saved(row, changed(params))
        _summarize_item(
            outcome, row, price=params.purchase_price is not None, tags="tag_ids" in params.model_fields_set
        )
        return outcome
    elif isinstance(params, NewLocation):
        if params.parent_id:
            await entity(g, params.parent_id, location=True)
        ctx.begin()
        row = await g.create_location(**params.model_dump())
    else:
        if isinstance(params, NestedTag) and params.parent_id:
            await check_tag_parent(g, params.parent_id)
        ctx.begin()
        row = await g.create_tag(**params.model_dump())
    ctx.checkpoint(id=row["id"])
    return saved(row, changed(params))


async def prepare_item_update(g: HomeboxGateway, row: Row, item_id: str, p: ItemPlacement) -> Row:
    """Validate destinations once and preserve the full Homebox record for PUT."""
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
    await preflight_item_placement(row, item_id=item_id, get_entity=read, get_version=g.get_version, **placement)
    return item_update_payload(row, **placement)


async def _write_item(ctx: Mutation, p: ItemEdit | ExtendedEdit) -> tuple[Row, Row]:
    g = ctx.gateway
    row = await current(g, p)
    payload = await prepare_item_update(g, row, p.item_id, p)
    if isinstance(p, ExtendedEdit):
        if p.entity_type_id:
            await verify_item_types(g, [p.entity_type_id])
        if p.add_fields or p.update_fields:
            apply_custom_fields(payload, p)
    mapping = {
        "entity_type_id": "entityTypeId",
        "asset_id": "assetId",
        "purchase_date": "purchaseDate",
        "warranty_expires": "warrantyExpires",
        "warranty_details": "warrantyDetails",
        "lifetime_warranty": "lifetimeWarranty",
        "sold_date": "soldDate",
        "sold_price": "soldPrice",
        "sold_to": "soldTo",
        "sold_notes": "soldNotes",
        "model_number": "modelNumber",
        "purchase_price": "purchasePrice",
        "purchase_from": "purchaseFrom",
        "serial_number": "serialNumber",
    }
    for k, v in p.model_dump(exclude_none=True, exclude_unset=True).items():
        if k not in ItemPlacement.model_fields and k not in {
            "item_id",
            "expected_revision",
            "add_tag_ids",
            "replace_tag_ids",
            "add_fields",
            "update_fields",
        }:
            payload[mapping.get(k, k)] = v
    if p.add_tag_ids is not None or p.replace_tag_ids is not None:
        ids = p.add_tag_ids or p.replace_tag_ids or []
        await verify_tags(g, ids)
        payload["tagIds"] = list(dict.fromkeys((payload["tagIds"] if p.add_tag_ids else []) + ids))
    ctx.checkpoint(id=p.item_id)
    ctx.begin()
    return row, await g.update_item(p.item_id, payload)


def _summarize_item(outcome: Outcome, result: Row, *, price: bool, tags: bool) -> None:
    """Report only fields present in the final Homebox response, never echo the request."""
    verified = []
    if price and "purchasePrice" in result:
        outcome.purchase_price = result["purchasePrice"]
        verified.append("purchase_price")
    if tags and "tags" in result:
        values = result["tags"] or []
        outcome.tag_count = len(values)
        outcome.tags_truncated = len(values) > 200
        outcome.tag_ids = [t["id"] for t in values[:200]]
        verified.append("tag_ids")
    if price or tags:
        outcome.verified_fields = verified


async def edit_item(ctx: Mutation, p: ItemEdit | ExtendedEdit) -> Outcome:
    row, result = await _write_item(ctx, p)
    outcome = saved(result, changed(p), p.item_id)
    _summarize_item(
        outcome,
        result,
        price=p.purchase_price is not None,
        tags=p.add_tag_ids is not None or p.replace_tag_ids is not None,
    )
    if p.quantity is not None:
        before, after = row["quantity"], result["quantity"]
        outcome.quantity_change = {"before": before, "saved": after, "unit_delta": after - before}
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
    if isinstance(p, HierarchyEdit):
        if p.icon is not None:
            payload["icon"] = p.icon
        if p.clear_parent:
            parent_id = None
        elif p.parent_id:
            await check_tag_parent(ctx.gateway, p.parent_id, p.tag_id)
            parent_id = p.parent_id
    ctx.checkpoint(id=p.tag_id)
    ctx.begin()
    result = await ctx.gateway.update_tag(p.tag_id, **payload, parent_id=parent_id)
    return saved(result, changed(p), p.tag_id)


def attachment(row: Row, key: str) -> Row:
    for entry in row.get("attachments") or []:
        if entry.get("id") == key:
            return entry
    raise QueryError("Attachment not found on this item.")


class AttachmentEdit(AttachmentTarget):
    title: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[^/\\\x00-\x1f]+$")
    attachment_type: Literal["photo", "manual", "receipt", "attachment"] | None = None
    primary: bool | None = None


async def edit_attachment(ctx: Mutation, p: AttachmentEdit) -> Outcome:
    changes = p.model_dump(include={"title", "attachment_type", "primary"}, exclude_none=True)
    if not changes:
        raise QueryError("Provide a metadata change.")
    row = await current(ctx.gateway, p)
    old = attachment(row, p.attachment_id)
    mime = old.get("mimeType") or old.get("mime") or ""
    if mime == "link/url" or old["type"] not in {"manual", "photo", "receipt", "attachment"}:
        raise QueryError("Only stored file metadata can be edited.")
    kind = p.attachment_type or old["type"]
    title = p.title if p.title is not None else old["title"]
    if not title.strip() or title in (".", "..") or "/" in title or "\\" in title:
        raise QueryError("Supply a safe file title.")
    if kind == "photo" and old["type"] != "photo" and mime not in {"image/jpeg", "image/png"}:
        raise QueryError("Only JPEG and PNG files can become photos.")
    if p.primary and kind != "photo":
        raise QueryError("Only a photo can be primary.")
    primary = bool(old["primary"] if p.primary is None else p.primary) and kind == "photo"
    payload = {"type": kind, "title": title, "primary": primary}
    ctx.checkpoint(
        id=p.item_id,
        attachment_id=p.attachment_id,
        prior_primary_ids=[a["id"] for a in row["attachments"] if a.get("primary")][:100],
    )
    ctx.begin()
    await ctx.gateway.update_attachment(p.item_id, p.attachment_id, payload)
    fresh = await entity(ctx.gateway, p.item_id, location=False)
    updated = attachment(fresh, p.attachment_id)
    if any(updated.get(key) != value for key, value in payload.items()) or (
        primary
        and any(a["id"] != p.attachment_id and a.get("primary") and a["type"] == "photo" for a in fresh["attachments"])
    ):
        raise QueryError("Could not confirm attachment changes.")
    return Outcome(status="completed", id=p.item_id, attachment_id=p.attachment_id, changed_fields=sorted(changes))


async def delete(ctx: Mutation, p: ItemTarget | LocationTarget | TagTarget) -> Outcome:
    row = await current(ctx.gateway, p)
    key = row["id"]
    if isinstance(p, AttachmentTarget):
        attachment(row, p.attachment_id)
        ctx.checkpoint(id=key, attachment_id=p.attachment_id)
        ctx.begin()
        await ctx.gateway.delete_attachment(key, p.attachment_id)
        return Outcome(status="completed", id=key, attachment_id=p.attachment_id)
    evidence = await checked_dependencies(ctx.gateway, row, p)
    summary = DependencyEvidence.from_facts(evidence)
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
            dependencies=summary,
            reason="dependent_effects_unverified",
            message="Target removed. Verify dependent effects before resolving. Do not repeat.",
        )
    return Outcome(status="completed", id=key, dependencies=summary)


class DependencyQuery(Query):
    target_type: Literal["item", "location", "tag"]
    target_id: Identifier


class DependencyPreview(BaseModel):
    target_type: Literal["item", "location", "tag"]
    target_id: str
    revision: str
    dependencies: DependencyEvidence


async def preview(g: HomeboxGateway, p: DependencyQuery) -> DependencyPreview:
    target: Revision
    if p.target_type == "item":
        target = ItemTarget(item_id=p.target_id)
    elif p.target_type == "location":
        target = LocationTarget(location_id=p.target_id)
    else:
        target = TagTarget(tag_id=p.target_id)
    row = await current(g, target)
    evidence = await checked_dependencies(g, row, target)
    return DependencyPreview(
        target_type=p.target_type,
        target_id=p.target_id,
        revision=revision(row),
        dependencies=DependencyEvidence.from_facts(evidence),
    )


async def checked_dependencies(g: HomeboxGateway, row: Row, p: Revision) -> Row:
    try:
        facts = await dependencies(g, row, p)
    except KeyError, TypeError, ValueError:
        raise QueryError("Dependency scan incomplete or inconsistent. Refresh the inventory and try again.") from None
    # Other Homebox writers do not participate in the Companion lock.
    if revision(await current(g, p)) != revision(row):
        raise QueryError("Record changed during dependency checks. Refresh it before deleting.")
    return facts


async def dependencies(g: HomeboxGateway, row: Row, p: Revision) -> Row:
    """Bound evidence per relationship. Never certify unverified dependent effects."""
    facts: Row = {"check_dependents": False}
    key = row["id"]

    def record(name: str, ids: set[str]) -> None:
        facts[name] = sorted(ids)[:100]
        facts[name + "_count"] = len(ids)
        facts[name + "_truncated"] = len(ids) > len(facts[name])
        if ids:
            facts["check_dependents"] = True

    if isinstance(p, TagTarget):
        tags = await g.list_tags()
        record("child_tags", {t["id"] for t in tags if _parent(t) == key})
        assignments = set()
        async for page in inventory_pages(g, filters={"tags": [key]}):
            assignments.update(item["id"] for item in page)
        record("assignments", assignments)
        return facts

    record("attachments", {x["id"] for x in row.get("attachments") or []})
    children = {x["id"] for x in row.get("children") or []}
    # parentIds suppresses structural children with overrides elsewhere. Read the
    # complete structural inventory, including archived items, for either target.
    location = isinstance(p, LocationTarget)
    effective: dict[str, Row] = {}
    if location:
        children.update(x["id"] for x in await g.list_locations(include_archived=True) if _parent(x) == key)
        async for page in inventory_pages(g, filters={"parentIds": [key]}):
            effective.update((x["id"], x) for x in page)

    found = False
    overrides: set[str] = set()
    async for page in inventory_pages(g):
        for item in page:
            item_id = item["id"]
            if item_id == key:
                verify_observations(row, item)
                found = True
            parent = _parent(item)
            if parent == key:
                children.add(item_id)
            if not location:
                continue
            match = effective.pop(item_id, None)
            if match is not None:
                verify_observations(match, item)
                if _parent(match) != parent:
                    raise ValueError("Conflicting parent")
            if parent == key:
                continue
            if match is None:
                if item.get("locationId") == key:
                    raise ValueError("Missing effective match")
                continue
            # Only effective matches outside the structural children need
            # disambiguation. Most list rows omit the explicit override.
            physical = item.get("locationId") or match.get("locationId")
            if not physical:
                detail = await g.get_item(item_id)
                verify_observations(item, detail)
                if detail["id"] != item_id or _parent(detail) != parent:
                    raise ValueError("Conflicting dependent item")
                physical = detail.get("locationId")
            if physical != key:
                raise ValueError("Unverified location membership")
            overrides.add(item_id)

    if location:
        if effective:
            raise ValueError("Missing dependent item")
        record("overrides", overrides)
    else:
        if not found:
            raise QueryError("Target missing from inventory during dependency check.")
        record("maintenance", {entry["id"] for entry in await g.list_maintenance() if entry["itemID"] == key})
        if row.get("locationId"):
            facts.update(location_override=row["locationId"], check_dependents=True)
    record("children", children)
    return facts
