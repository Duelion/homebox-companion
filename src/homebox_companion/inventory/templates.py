"""Project Homebox templates and resolve a single item through normal creation."""

from pydantic import BaseModel, Field

from ..homebox.client import HomeboxGateway
from .commands import CustomField, ExtendedNew, Name, Quantity, Revision, Tags, create
from .dispatch import Query, QueryError
from .mutations import Mutation
from .queries import Identifier, Page, Paged, Row, local_page, revision
from .receipts import Outcome


class TemplateID(Query):
    template_id: Identifier


class Template(BaseModel):
    id: str
    name: str
    description: str
    defaults: Row
    fields: list[Row]
    revision: str


class FromTemplate(TemplateID, Revision):
    name: Name | None = None
    location_id: Identifier | None = None
    quantity: Quantity | None = None
    tag_ids: Tags | None = Field(default=None, description="Replace template tags. Empty clears them.")
    fields: list[CustomField] | None = Field(
        default=None,
        max_length=100,
        description="Full list of fields to copy instead of defaults. Required for numeric or boolean defaults.",
    )


async def templates(g: HomeboxGateway, p: Paged) -> Page:
    pos = p.position(g)
    rows = [{key: r[key] for key in ("id", "name", "description")} for r in await g.list_templates()]
    return local_page(p, pos, rows)


async def template(g: HomeboxGateway, p: TemplateID) -> Template:
    row = await g.get_template(p.template_id)
    if row.get("id") != p.template_id:
        raise QueryError("Expected a template ID.")
    defaults = {
        "name": row["defaultName"],
        "description": row["defaultDescription"],
        "quantity": row["defaultQuantity"],
        "location_id": (row.get("defaultLocation") or {}).get("id"),
        "tag_ids": [tag["id"] for tag in row.get("defaultTags") or []],
        "insured": row["defaultInsured"],
        "manufacturer": row["defaultManufacturer"],
        "model_number": row["defaultModelNumber"],
        "lifetime_warranty": row["defaultLifetimeWarranty"],
        "warranty_details": row["defaultWarrantyDetails"],
    }
    fields = [
        {k: f.get(k) for k in ("name", "type", "textValue", "numberValue", "booleanValue")}
        for f in row.get("fields") or []
    ]
    return Template(
        id=p.template_id,
        name=row["name"],
        description=row["description"],
        defaults=defaults,
        fields=fields,
        revision=revision(row),
    )


async def instantiate(ctx: Mutation, p: FromTemplate) -> Outcome:
    source = await template(ctx.gateway, p)
    if p.expected_revision and p.expected_revision != source.revision:
        raise QueryError("Template changed. Refresh get_template.")
    data = source.defaults.copy()
    data.update(p.model_dump(include={"name", "location_id", "quantity", "tag_ids"}, exclude_none=True))
    if not data["name"] or not data["location_id"] or not data["quantity"]:
        raise QueryError("Supply a name, location_id and positive quantity where the template has no default.")
    fields = p.fields
    if fields is None:
        if any(f["type"] != "text" for f in source.fields):
            raise QueryError("Homebox can lose typed template defaults. Supply the complete fields list explicitly.")
        fields = [CustomField(name=f["name"], type="text", value=f["textValue"]) for f in source.fields]
    return await create(ctx, ExtendedNew(**data, add_fields=fields or None))
