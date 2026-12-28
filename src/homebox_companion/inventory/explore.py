"""Bounded inventory discovery and shared Homebox search predicates."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, model_validator

from ..homebox.client import HomeboxGateway
from ..homebox.totals import inventory_rows, location_totals, verify_observations
from ..homebox.views import ItemFieldView, ItemView, ItemViewBase
from . import queries as q
from .analytics import Analysis
from .dispatch import Query, QueryError
from .statistics import physical_scope

# Malformed filter IDs are silently discarded by Homebox, broadening results.
FilterID = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
IDs = Annotated[list[FilterID], Field(min_length=1, max_length=50)]


class TextMatch(Query):
    name: str = Field(min_length=1, max_length=255, pattern="^[^=]+$")
    value: str = Field(max_length=500)


class Filters(Query):
    query: str | None = Field(default=None, min_length=1, max_length=256)
    tag_ids: IDs | None = None
    tag_match: Literal["any", "all", "none"] = Field(
        default="any", description="Match tag IDs including descendants, or exclude them with none."
    )
    has_photo: bool | None = Field(default=None, description="Match the presence of a primary photo.")
    entity_type_ids: IDs | None = None
    parent_ids: IDs | None = Field(
        default=None,
        description="Direct match. An explicit location override takes precedence over the parent.",
    )
    structural_parent_id: FilterID | None = Field(
        default=None,
        exclude_if=lambda v: v is None,
        description="Immediate parent item or location, even for children stored elsewhere. No recursion.",
    )
    root_only: bool = False
    fields: list[TextMatch] | None = Field(
        default=None, min_length=1, max_length=10, description="Match any exact text field name/value pair."
    )
    location_id: FilterID | None = Field(
        default=None, description="Physical location, including items nested in containers."
    )
    recursive: bool = Field(default=True, description="Include sublocations when filtering by location_id.")

    @model_validator(mode="after")
    def valid_filters(self) -> Self:
        if self.tag_match != "any" and not self.tag_ids:
            raise ValueError("tag_match requires tag_ids")
        if self.parent_ids and self.structural_parent_id:
            raise ValueError("Choose parent_ids or structural_parent_id")
        if self.root_only and (self.parent_ids or self.structural_parent_id or self.location_id):
            raise ValueError("Roots have no parent or location")
        return self

    async def predicates(self, gateway: HomeboxGateway) -> q.Row:
        result: q.Row = {}
        if self.entity_type_ids:
            await verify_item_types(gateway, self.entity_type_ids)
            result["entityTypeIds"] = self.entity_type_ids
        if self.tag_ids:
            if not set(self.tag_ids).issubset(t["id"] for t in await gateway.list_tags()):
                raise QueryError("Unknown tag ID. Check list_tags.")
            result["tags"] = self.tag_ids
            if self.tag_match != "any":
                result["matchAllTags" if self.tag_match == "all" else "negateTags"] = "true"
        if self.has_photo is not None:
            result["onlyWithPhoto" if self.has_photo else "onlyWithoutPhoto"] = "true"
        if self.parent_ids:
            result["parentIds"] = self.parent_ids
        if self.root_only:
            result["filterChildren"] = "true"
        if self.fields:
            result["fields"] = [f"{f.name}={f.value}" for f in self.fields]
        if self.query:
            result["q"] = self.query
        return result


async def verify_item_types(gateway: HomeboxGateway, ids: list[str]) -> None:
    types = await gateway.list_entity_types()
    if not set(ids).issubset(t["id"] for t in types if t.get("isLocation") is False):
        raise QueryError("Expected item entity types. Check list_entity_types.")


SummaryField = Literal[
    "id",
    "name",
    "description",
    "assetId",
    "quantity",
    "parent",
    "location",
    "physicalLocationId",
    "tags",
    "url",
    "archived",
    "purchasePrice",
    "entityTypeId",
    "hasPrimaryPhoto",
    "createdAt",
    "updatedAt",
    "insured",
    "soldDate",
]


class Search(Filters, q.Items):
    select: list[SummaryField] | None = Field(
        default=None,
        min_length=1,
        max_length=18,
        exclude_if=lambda v: v is None,
        description="These fields plus id. physicalLocationId resolves placement with an inventory scan.",
    )
    order_by: Literal[
        "name", "assetId", "createdAt", "updatedAt", "quantity", "insured", "archived", "purchasePrice", "location"
    ] = "name"
    direction: Literal["asc", "desc"] = "asc"


class LocationSearch(q.Locations):
    root_only: bool = False

    @model_validator(mode="after")
    def roots(self) -> Self:
        if self.root_only and (self.parent_id or self.recursive):
            raise ValueError("Choose roots or descendants")
        return self


async def locations(g: HomeboxGateway, p: LocationSearch) -> q.Page:
    if not p.root_only:
        # Preserve the existing cursor and filter contract for ordinary requests.
        return await q.locations(g, q.Locations.model_validate(p.model_dump(exclude={"root_only"}, exclude_unset=True)))
    pos = p.position(g)
    rows = await g.list_locations(filter_children=True, include_archived=p.include_archived)
    return q._hierarchy((r for r in rows if q._parent(r) is None), p, pos)


class Totals(Filters, Analysis):
    @model_validator(mode="after")
    def tag_selection(self) -> Self:
        if self.tag_ids and (self.tag_names or self.tag_name is not None):
            raise ValueError("Choose tag IDs or names")
        return self


async def search(g: HomeboxGateway, p: Search) -> q.Page:
    pos = p.position(g, verify_page=True)
    filters = await p.predicates(g)
    filters.update(orderBy=p.order_by, orderDirection=p.direction)
    resolve = bool(p.location_id or (p.select and "physicalLocationId" in p.select))
    scope = await physical_scope(g, p.location_id, p.recursive) if resolve else None
    # A projection alone can keep the upstream sort and page. Only local
    # predicates need the complete sorted result to compute the page total.
    local = bool(p.location_id or p.structural_parent_id)
    if local:
        rows = await inventory_rows(g, filters=filters, include_archived=p.include_archived)
        total = len(rows)
    else:
        page = await g.list_items(
            filters=filters, include_archived=p.include_archived, page=pos.page, page_size=p.page_size
        )
        rows, total = page["items"], page["total"]
    if scope:
        for row in rows:
            original = scope.inventory.get(row["id"])
            if not original or original.get("updatedAt") != row.get("updatedAt"):
                raise QueryError("Inventory changed during search. Retry the query.")
            try:
                verify_observations(original, row)
            except ValueError:
                raise QueryError("Inventory changed during search. Retry the query.") from None
    if local:
        matches = [
            row
            for row in rows
            if (not p.structural_parent_id or q._parent(row) == p.structural_parent_id)
            and (not scope or row["id"] in scope.selected)
        ]
        start = (pos.page - 1) * p.page_size
        rows, total = matches[start : start + p.page_size], len(matches)
    return await q.item_page(
        g,
        p,
        pos,
        {"items": rows, "total": total},
        placements=scope.placements if scope else None,
        select=list(p.select) if p.select else None,
    )


class FieldDetail(ItemFieldView):
    id: str


class ExtendedView(ItemViewBase):
    fields: list[FieldDetail] = Field(default_factory=list)
    entityTypeId: str | None = None
    locationId: str | None = None
    archived: bool = False
    syncChildEntityLocations: bool = False
    lifetimeWarranty: bool = False
    warrantyDetails: str = ""
    warrantyExpires: str | None = None
    purchaseDate: str | None = None
    soldDate: str | None = None
    soldPrice: float | None = None
    soldTo: str = ""
    soldNotes: str = ""
    createdAt: str | None = None
    updatedAt: str | None = None


class Detail(BaseModel):
    item: ExtendedView
    revision: str
    path: list[dict[str, str]]


async def detail(g: HomeboxGateway, p: q.Item) -> Detail:
    base, row = await q.item_data(g, p)
    data = base.item.model_dump(exclude_computed_fields=True)
    data.update(
        {key: row[key] for key in ExtendedView.model_fields.keys() - ItemView.model_fields.keys() if key in row}
    )
    data.update(fields=row.get("fields") or [], entityTypeId=(row.get("entityType") or {}).get("id"))
    return Detail(item=ExtendedView.model_validate(data), path=base.path, revision=base.revision)


class Tag(Query):
    tag_id: q.Identifier


class TagDetail(BaseModel):
    id: str
    name: str
    description: str
    color: str
    icon: str
    parent_id: str | None
    revision: str
    path: list[dict[str, str]]


async def tag(g: HomeboxGateway, p: Tag) -> TagDetail:
    row = await g.get_tag(p.tag_id)
    if row.get("id") != p.tag_id:
        raise QueryError("Expected a tag ID.")
    index = {t["id"]: t for t in await g.list_tags()}
    return TagDetail(
        id=p.tag_id,
        name=row["name"],
        description=row.get("description") or "",
        color=row.get("color") or "",
        icon=row.get("icon") or "",
        parent_id=q._parent(row),
        path=q._path(row, index),
        revision=q.revision(row),
    )


class Values(q.Paged):
    field: str = Field(min_length=1, max_length=255)


async def tree(g: HomeboxGateway, p: q.Paged) -> q.Page:
    pos = p.position(g)
    placements: dict[str, str | None] = {}
    items: dict[str, q.Row] = {}
    locations = await location_totals(g, placement_map=placements, inventory=items)
    rows: list[q.Row] = []
    stack = [(loc, None) for loc in locations]
    while stack:
        loc, parent = stack.pop()
        rows.append({"id": loc["id"], "name": loc["name"], "type": "location", "parent_id": parent})
        stack.extend((child, loc["id"]) for child in loc["children"])
    for key, row in items.items():
        rows.append(
            {
                "id": key,
                "name": row["name"],
                "type": "item",
                "parent_id": q._parent(row),
                "physical_location_id": placements[key],
                "archived": bool(row.get("archived")),
            }
        )
    return q.local_page(p, pos, sorted(rows, key=lambda r: (r["type"], r["name"], r["id"])))
