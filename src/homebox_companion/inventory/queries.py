"""Inventory read models and projections shared by adapters."""

import hashlib
import json
import math
from collections.abc import Iterable
from typing import Annotated, Any, Self

from pydantic import BaseModel, Field, TypeAdapter, model_validator

from ..core import settings
from ..homebox.client import HomeboxGateway
from ..homebox.views import CompactItemView, ItemView
from .dispatch import RESULT_BYTES, Query, QueryError, encoded_size

# IDs become path components in the Homebox client.
Identifier = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,128}$")]
Row = dict[str, Any]


class Cursor(Query):
    page: int = Field(ge=1, le=1_000_000)
    offset: int = Field(ge=0, lt=100)
    scope: str = Field(pattern="^[0-9a-f]{64}$")


class Paged(Query):
    page: int = Field(default=1, ge=1, le=1_000_000)
    page_size: int = Field(default=25, ge=1, le=100)
    continuation: Cursor | None = Field(
        default=None, description="Pass the previous continuation with unchanged filters and page_size. Omit page."
    )

    @model_validator(mode="after")
    def one_position(self) -> Self:
        if self.continuation and "page" in self.model_fields_set:
            raise ValueError("Choose page or continuation")
        return self

    def position(self, gateway: HomeboxGateway, *, verify_page: bool = False) -> Cursor:
        filters = self.model_dump(exclude={"page", "continuation"})
        binding = [
            type(self).__name__,
            gateway.base_url,
            gateway.access.identity_scope,
            gateway.access.group_id,
            filters,
        ]
        scope = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
        if self.continuation:
            if self.continuation.offset >= self.page_size:
                raise QueryError("Invalid continuation offset.")
            if verify_page and self.continuation.offset:
                # The page digest also binds the original query. Check it after fetching the page.
                return self.continuation.model_copy(update={"scope": scope})
            if self.continuation.scope != scope:
                raise QueryError("Continuation does not match this collection and query. Restart on page one.")
            return self.continuation
        return Cursor(page=self.page, offset=0, scope=scope)


class Page(BaseModel):
    filters: Row
    page: int
    page_size: int
    total: int
    count: int
    rows: list[Row]
    truncated: bool
    continuation: Cursor | None


def page_result(params: Paged, position: Cursor, rows: list[Row], total: int) -> Page:
    """Fit a prefix and resume inside the original upstream page when necessary."""
    start = (position.page - 1) * params.page_size
    if len(rows) != min(params.page_size, max(0, total - start)) or (position.offset and position.offset >= len(rows)):
        raise QueryError("Inventory page changed or is incomplete. Restart on page one.")
    result = Page(
        filters=params.model_dump(exclude={"page", "continuation", "page_size"}),
        page=position.page,
        page_size=params.page_size,
        total=total,
        count=0,
        rows=[],
        truncated=False,
        continuation=None,
    )
    # Reserve space for the cursor and counters, then measure each projected row only once.
    remaining = RESULT_BYTES - encoded_size(result.model_dump()) - 1536
    for row in rows[position.offset :]:
        size = encoded_size(row) + 4
        if remaining < size:
            if not result.rows:
                raise QueryError("One record exceeds the response limit. Narrow the query.")
            break
        result.rows.append(row)
        remaining -= size
    result.count = len(result.rows)
    offset = position.offset + result.count
    if start + offset < total:
        result.truncated = True
        more = offset < len(rows)
        result.continuation = Cursor(
            page=position.page if more else position.page + 1, offset=offset if more else 0, scope=position.scope
        )
    return result


def local_page(params: Paged, position: Cursor, rows: list[Row]) -> Page:
    start = (position.page - 1) * params.page_size
    return page_result(params, position, rows[start : start + params.page_size], len(rows))


class Items(Paged):
    query: str | None = Field(default=None, min_length=1, max_length=256)
    location_id: Identifier | None = Field(
        default=None, description="Direct location or physical override, not a subtree"
    )
    tag_ids: list[Identifier] | None = Field(default=None, min_length=1, max_length=50)
    include_archived: bool = False


class Item(Query):
    item_id: Identifier | None = None
    asset_id: Identifier | None = None

    @model_validator(mode="after")
    def exactly_one(self) -> Self:
        if (self.item_id is None) == (self.asset_id is None):
            raise ValueError("Supply exactly one item_id or asset_id")
        return self


class ItemDetail(BaseModel):
    item: ItemView
    path: list[dict[str, str]]
    revision: str


class Locations(Paged):
    name: str | None = Field(default=None, min_length=1, max_length=256)
    parent_id: Identifier | None = None
    recursive: bool = False
    include_archived: bool = False


class Location(Query):
    location_id: Identifier


class LocationDetail(BaseModel):
    url: str
    revision: str
    id: str
    name: str
    description: str
    path: list[dict[str, str]]


class Tags(Paged):
    name: str | None = Field(default=None, min_length=1, max_length=256)


class Attachments(Paged):
    item_id: Identifier


def _ref(row: Row, kind: str | None = None) -> dict[str, str]:
    ref = {"id": row["id"], "name": row.get("name") or ""}
    if not isinstance(ref["id"], str) or not isinstance(ref["name"], str):
        raise ValueError("Invalid inventory reference")
    if kind:
        path = "items?tags=" if kind == "tag" else f"{kind}/"
        ref["url"] = f"{settings.effective_link_base_url}/{path}{row['id']}"
    return ref


NIL_ID = "00000000-0000-0000-0000-000000000000"


def _parent(row: Row) -> str | None:
    parent = row.get("parentId") or (row.get("parent") or {}).get("id")
    return None if parent == NIL_ID else parent


def _path(row: Row, index: dict[str, Row]) -> list[dict[str, str]]:
    path = []
    seen = set()
    while row:
        if row["id"] in seen or len(path) >= 64:
            raise QueryError("Inventory hierarchy contains a cycle or exceeds 64 levels.")
        seen.add(row["id"])
        path.append(_ref(row))
        parent = _parent(row)
        if parent is None:
            break
        if parent not in index:
            path.append({"id": parent, "name": ""})
            break
        row = index[parent]
    return path[::-1]


def _hierarchy(rows: Iterable[Row], params: Locations | Tags, position: Cursor) -> Page:
    index = {row["id"]: row for row in rows}
    matches = []
    for row in index.values():
        if params.name and params.name.strip().casefold() != row["name"].strip().casefold():
            continue
        path = _path(row, index)
        if isinstance(params, Locations):
            if row.get("archived") and not params.include_archived:
                continue
            if params.parent_id:
                ancestors = path[:-1] if params.recursive else path[-2:-1]
                if not any(x["id"] == params.parent_id for x in ancestors):
                    continue
        matches.append(
            {
                **_ref(row, "location" if isinstance(params, Locations) else "tag"),
                "parent_id": _parent(row),
                "path": path,
            }
        )
    return local_page(params, position, matches)


async def locations(gateway: HomeboxGateway, params: Locations) -> Page:
    position = params.position(gateway)
    return _hierarchy(await gateway.list_locations(include_archived=True), params, position)


async def tags(gateway: HomeboxGateway, params: Tags) -> Page:
    position = params.position(gateway)
    return _hierarchy(await gateway.list_tags(), params, position)


def revision(row: Row) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()


async def location(gateway: HomeboxGateway, params: Location) -> LocationDetail:
    row = await gateway.get_item(params.location_id)
    if row.get("id") != params.location_id or (row.get("entityType") or {}).get("isLocation") is not True:
        raise QueryError("Expected a location ID. Resolve it with list_locations.")
    path = await gateway.get_item_path(params.location_id)
    return LocationDetail(
        **_ref(row, "location"),
        revision=revision(row),
        description=row.get("description") or "",
        path=[_ref(p) for p in path],
    )


async def items(gateway: HomeboxGateway, params: Items) -> Page:
    position = params.position(gateway)
    response = await gateway.list_items(
        query=params.query,
        location_id=params.location_id,
        tag_ids=params.tag_ids,
        include_archived=params.include_archived,
        page=position.page,
        page_size=params.page_size,
    )
    return await item_page(gateway, params, position, response, direct=True)


async def item_page(
    gateway: HomeboxGateway,
    params: Items,
    position: Cursor,
    response: Row,
    *,
    direct: bool = False,
    placements: dict[str, str | None] | None = None,
    select: list[str] | None = None,
) -> Page:
    rows = response["items"]
    ids = [row.get("id") for row in rows]
    if not all(ids) or len(set(ids)) != len(ids):
        raise QueryError("Missing or duplicate inventory IDs. Restart on page one.")
    anchor = None
    if not direct:
        # An upstream page can be fetched again after a byte split. Refuse changed order,
        # even for tied sort keys. Separate pages remain rolling reads.
        anchor = hashlib.sha256(
            json.dumps([position.scope, position.page, response["total"], ids]).encode()
        ).hexdigest()
        if position.offset and params.continuation and params.continuation.scope != anchor:
            raise QueryError("Inventory page or filters changed. Restart on page one.")
    relationships = not select or bool({"parent", "location"}.intersection(select))
    index = (
        {loc["id"]: loc for loc in await gateway.list_locations(include_archived=True)}
        if rows and relationships
        else {}
    )
    summaries = []
    for row in rows:
        view = CompactItemView.from_dict(row, location_ids=index)
        summary = view.model_dump(mode="json", by_alias=True)
        summary["tags"] = [_ref(t, "tag") for t in summary["tags"]]
        target = row.get("locationId") or (params.location_id if direct else None)
        if placements is not None:
            target = placements[row["id"]]
            if select and "physicalLocationId" in select:
                summary["physicalLocationId"] = target
        if not direct:
            price = row.get("purchasePrice")
            kind = row.get("entityType")
            if kind is not None and not isinstance(kind, dict):
                raise QueryError("Invalid inventory type.")
            type_id = kind.get("id") if kind else None
            if type_id is not None and not isinstance(type_id, str):
                raise QueryError("Invalid inventory type.")
            if price is not None and (type(price) not in (int, float) or not math.isfinite(price)):
                raise QueryError("Invalid inventory price.")
            summary.update(
                archived=bool(row.get("archived")),
                purchasePrice=price,
                entityTypeId=type_id,
                hasPrimaryPhoto=bool(row.get("imageId")),
            )
        if target in index and not summary["location"]:
            summary["location"] = _ref(index[target], "location")
        if select:
            for k in ("createdAt", "updatedAt", "insured", "soldDate"):
                if k in select:
                    value = row.get(k)
                    if value is not None and not isinstance(value, bool if k == "insured" else str):
                        raise QueryError("Invalid inventory summary field.")
                    summary[k] = value
            summary = {"id": row["id"], **{k: summary[k] for k in select}}
        summaries.append(summary)
    result = page_result(params, position, summaries, response["total"])
    if anchor and result.continuation and result.continuation.offset:
        result.continuation.scope = anchor
    return result


async def _item(gateway: HomeboxGateway, item_id: str) -> Row:
    row = await gateway.get_item(item_id)
    if row.get("id") != item_id or (row.get("entityType") or {}).get("isLocation"):
        raise QueryError("Expected an item ID. Resolve it with list_items.")
    return row


async def item_data(gateway: HomeboxGateway, params: Item) -> tuple[ItemDetail, Row]:
    item_id = params.item_id
    if item_id is None:
        match = await gateway.get_item_by_asset_id(params.asset_id)
        item_id = TypeAdapter(Identifier).validate_python(match["id"])
    row = await _item(gateway, item_id)
    path = await gateway.get_item_path(item_id)
    data = {**row, "tags": [_ref(t, "tag") for t in row.get("tags") or []]}
    return ItemDetail(
        item=ItemView.from_dict(data, untyped_parent_is_item=True),
        path=[_ref(p) for p in path],
        revision=revision(row),
    ), row


async def item(gateway: HomeboxGateway, params: Item) -> ItemDetail:
    return (await item_data(gateway, params))[0]


async def attachments(gateway: HomeboxGateway, params: Attachments, *, extended: bool = False) -> Page:
    position = params.position(gateway)
    item = await _item(gateway, params.item_id)
    rows = []
    for attachment in item.get("attachments") or []:
        mime = attachment.get("mimeType") or attachment.get("mime")
        name = attachment.get("title") or attachment.get("name") or attachment.get("filename")
        if mime == "link/url" or (name and ("/" in name or "\\" in name)):
            name = None
        rows.append(
            {
                "id": attachment["id"],
                "name": name,
                "type": attachment.get("type"),
                "mime_type": mime,
                "size": attachment.get("size"),
                **({"primary": attachment.get("primary", False)} if extended else {}),
            }
        )
    return local_page(params, position, rows)
