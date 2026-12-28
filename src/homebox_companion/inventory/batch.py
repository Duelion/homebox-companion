"""MCP-only explicit detail reads. Never expose raw Homebox objects or attachment links."""

from typing import Literal, NotRequired, Self, TypedDict

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator, with_config

from ..core.exceptions import HomeboxAPIError, HomeboxConnectionError, HomeboxTimeoutError
from ..homebox.client import HomeboxGateway
from ..homebox.reads import PARALLEL
from ..homebox.relationships import validate_entity
from ..homebox.views import resolve_item_relationship_views
from . import queries as q
from .analytics import present
from .dispatch import RESULT_BYTES, Query, QueryError, encoded_size
from .explore import FieldDetail
from .parallel import gather_reads

DetailField = Literal[
    "name",
    "description",
    "quantity",
    "assetId",
    "archived",
    "insured",
    "manufacturer",
    "modelNumber",
    "serialNumber",
    "notes",
    "purchasePrice",
    "purchaseFrom",
    "purchaseDate",
    "warrantyExpires",
    "warrantyDetails",
    "lifetimeWarranty",
    "soldDate",
    "soldPrice",
    "soldTo",
    "soldNotes",
    "createdAt",
    "updatedAt",
    "parent",
    "location",
    "locationId",
    "entityTypeId",
    "tags",
    "fields",
    "syncChildEntityLocations",
]


class Batch(Query):
    item_ids: list[q.Identifier] = Field(
        min_length=1, max_length=50, description="Explicit IDs. Duplicates use the first occurrence."
    )
    select: list[DetailField] = Field(
        default=["name", "quantity", "assetId"],
        max_length=29,
        description="Values to return. Pass [] for only id, revision and requested presence flags.",
    )
    presence: list[
        Literal["notes", "manufacturer", "modelNumber", "serialNumber", "purchaseDate", "warrantyExpires", "soldDate"]
    ] = Field(default_factory=list, max_length=7)
    include_path: bool = False
    continuation: q.Cursor | None = None

    @model_validator(mode="after")
    def unique(self) -> Self:
        self.item_ids = list(dict.fromkeys(self.item_ids))
        self.select = list(dict.fromkeys(self.select))
        self.presence = list(dict.fromkeys(self.presence))
        if set(self.presence).intersection(self.select):
            raise ValueError("Choose presence or value for each property.")
        return self


@with_config(ConfigDict(strict=True, allow_inf_nan=False, extra="forbid"))
class ProjectedItem(TypedDict, total=False):
    name: str
    description: str | None
    quantity: int | float
    assetId: str | None
    archived: bool
    insured: bool
    manufacturer: str | None
    modelNumber: str | None
    serialNumber: str | None
    notes: str | None
    purchasePrice: int | float | None
    purchaseFrom: str | None
    purchaseDate: str | None
    warrantyExpires: str | None
    warrantyDetails: str | None
    lifetimeWarranty: bool
    soldDate: str | None
    soldPrice: int | float | None
    soldTo: str | None
    soldNotes: str | None
    createdAt: str | None
    updatedAt: str | None
    parent: dict[str, str] | None
    location: dict[str, str] | None
    locationId: str | None
    entityTypeId: str
    tags: list[dict[str, str]]
    fields: list[FieldDetail]
    syncChildEntityLocations: bool


class BatchSuccess(TypedDict):
    id: str
    status: Literal["ok"]
    revision: str
    item: ProjectedItem
    presence: dict[str, bool]
    unavailable_fields: list[DetailField]
    path: NotRequired[list[dict[str, str]]]


class BatchFailure(TypedDict):
    id: str
    status: Literal["unavailable", "upstream_timeout", "too_large"]


BatchRow = BatchSuccess | BatchFailure
_project = TypeAdapter(ProjectedItem)
_row = TypeAdapter(BatchRow)


class BatchPage(BaseModel):
    total: int
    count: int
    rows: list[BatchRow]
    complete: bool
    continuation: q.Cursor | None


async def _one(g: HomeboxGateway, p: Batch, key: str) -> BatchRow:
    try:
        raw = await g.get_item(key)
        validate_entity(raw, key, location=False)
        data: q.Row = {}
        missing: list[DetailField] = []
        flags = {}
        if "parent" in p.select or "location" in p.select:
            for field in ("parent", "location"):
                related = raw.get(field)
                if related is not None and (not isinstance(related, dict) or not isinstance(related.get("id"), str)):
                    raise ValueError("Invalid relationship")
            location, parent = resolve_item_relationship_views(raw, untyped_parent_is_item=True)
            for field, ref in (("parent", parent), ("location", location)):
                if field in p.select:
                    data[field] = {"id": ref.id, "name": ref.name} if ref else None
        for k in (*p.select, *p.presence):
            if k in ("parent", "location"):
                continue
            if k == "entityTypeId":
                if not isinstance(raw["entityType"].get("id"), str):
                    missing.append(k)
                else:
                    data[k] = raw["entityType"]["id"]
            elif k == "locationId" and k not in raw:
                # Homebox omits locationId for items without an explicit override.
                data[k] = None
            elif k not in raw:
                missing.append(k)
            elif k in p.presence:
                flags[k] = present(k, raw[k])
            elif k in ("tags", "fields") and raw[k] is not None and not isinstance(raw[k], list):
                raise ValueError("Invalid collection")
            elif k == "tags":
                data[k] = [q._ref(t, "tag") for t in raw[k] or []]
            elif k == "fields":
                data[k] = raw[k] or []
            else:
                data[k] = raw[k]
        result: BatchSuccess = {
            "id": key,
            "status": "ok",
            "revision": q.revision(raw),
            "item": _project.validate_python(data),
            "presence": flags,
            "unavailable_fields": missing,
        }
        if p.include_path:
            result["path"] = [q._ref(r) for r in await g.get_item_path(key)]
        return result
    except HomeboxAPIError as exc:
        if exc.context.get("status_code") in (401, 403, 429):
            raise
        return {"id": key, "status": "unavailable"}
    except HomeboxTimeoutError:
        return {"id": key, "status": "upstream_timeout"}
    except HomeboxConnectionError, ValueError, KeyError, TypeError, AttributeError:
        return {"id": key, "status": "unavailable"}


async def batch(g: HomeboxGateway, p: Batch) -> BatchPage:
    binding = q.revision(
        {
            "url": g.base_url,
            "owner": g.access.identity_scope,
            "group": g.access.group_id,
            "query": p.model_dump(exclude={"continuation"}),
        }
    )
    pos = p.continuation or q.Cursor(page=1, offset=0, scope=binding)
    if pos.scope != binding or pos.page != 1 or pos.offset >= len(p.item_ids):
        raise QueryError("Continuation does not match this item batch. Repeat the original arguments.")
    rows: list[BatchRow] = []
    budget = RESULT_BYTES - 2048
    remaining = budget
    # Sample two rows initially and one on resume. Size subsequent waves to
    # the remaining budget so large rows don't cause repeated full waves.
    width = 1 if pos.offset else 2
    largest = 1
    while (i := pos.offset + len(rows)) < len(p.item_ids) and width:
        wave = await gather_reads(_one(g, p, k) for k in p.item_ids[i : i + width])
        for row in wave:
            size = encoded_size(_row.dump_python(row, mode="json")) + 4
            if size > budget:
                row = BatchFailure(id=row["id"], status="too_large")
                size = encoded_size(dict(row)) + 4
            if size > remaining:
                remaining = 0
                break
            rows.append(row)
            remaining -= size
            largest = max(largest, size)
        width = min(PARALLEL, remaining // largest)
    offset = pos.offset + len(rows)
    cursor = q.Cursor(page=1, offset=offset, scope=binding) if offset < len(p.item_ids) else None
    return BatchPage(
        total=len(p.item_ids),
        count=len(rows),
        rows=rows,
        continuation=cursor,
        complete=cursor is None and all(r["status"] == "ok" and not r["unavailable_fields"] for r in rows),
    )
