"""Chat-owned card projections and server-side editing policy."""

from collections.abc import Callable
from typing import Any

from ..homebox.client import HomeboxGateway
from ..homebox.views import compact_description
from ..inventory.commands import Revision, current
from ..inventory.dispatch import Operation, Permission, Query, QueryError
from ..inventory.queries import revision
from .cards import DisplayInfo, get_action_type_from_tool_name

ITEM_FIELDS = {
    "name",
    "description",
    "quantity",
    "notes",
    "location_id",
    "manufacturer",
    "model_number",
    "serial_number",
    "purchase_price",
    "purchase_from",
    "parent_id",
    "location_override_id",
    "clear_location_override",
}
EDITABLE = {
    "create_item": (ITEM_FIELDS - {"location_override_id", "clear_location_override", "parent_id"}) | {"tag_ids"},
    "update_item": ITEM_FIELDS | {"add_tag_ids", "replace_tag_ids"},
    "create_location": {"name", "description", "parent_id"},
    "update_location": {"name", "description", "parent_id"},
    "create_tag": {"name", "description", "color"},
    "update_tag": {"name", "description", "color"},
}


# Custom projections receive validated values and fresh read results, never the
# gateway, session or dispatcher. Permission and baseline checks stay mandatory.
Presenter = Callable[[DisplayInfo, dict[str, Any], dict[str, Any]], None]
PRESENTERS: dict[str, Presenter] = {}


def approval_presenter(*names: str):
    def register(fn: Presenter) -> Presenter:
        for name in names:
            if name in PRESENTERS:
                raise ValueError(f"Duplicate presenter for {name}")
            PRESENTERS[name] = fn
        return fn

    return register


@approval_presenter(*EDITABLE, "delete_item", "delete_location", "delete_tag")
def entity_card(card: DisplayInfo, args: dict[str, Any], row: dict[str, Any]) -> None:
    parent = row.get("parent") or {}
    if not card.location and (parent.get("entityType") or {}).get("isLocation"):
        card.location = parent.get("name")
    if "quantity" in args and "quantity" in row:
        card.current_quantity = row["quantity"]


def editable(name: str, parameters: dict[str, Any]) -> set[str]:
    fields = EDITABLE.get(name, set()) if name in PRESENTERS else set()
    return fields.intersection(parameters) if name.startswith("update_") else fields


def evidence(row: dict[str, Any], *, detail: bool = False) -> dict[str, Any]:
    """Comparable fields actually shown to the model, excluding private text."""
    result = {k: row[k] for k in ("name", "quantity", "purchasePrice", "manufacturer", "modelNumber") if k in row}
    if "description" in row or detail:
        description = row.get("description") or ""
        result["description"] = compact_description(description) if detail else description
    if "tags" in row or detail:
        result["tags"] = sorted(tag["id"] for tag in row.get("tags") or [])
    if detail or any(k in row for k in ("parent", "parent_id")):
        parent = row.get("parent_id") or row.get("parentId") or (row.get("parent") or {}).get("id")
        if not detail and not parent:
            parent = (row.get("location") or {}).get("id")
        result["parent_id"] = parent
    if row.get("location") or detail:
        result["location_id"] = (
            row.get("locationId") or (row.get("location") or {}).get("id") or result.get("parent_id")
        )
    return result


async def present(
    op: Operation, params: Query, gateway: HomeboxGateway, observations: dict[str, dict[str, Any]]
) -> tuple[DisplayInfo, str | None]:
    """Resolve the display name and bind an absolute edit to the observed record."""
    args = params.model_dump(exclude_unset=True, exclude_none=True)
    label = args.get("name")
    asset = location = baseline = None
    row = {}
    if isinstance(params, Revision):
        row = await current(gateway, params)
        label = row.get("name")
        asset = row.get("assetId")
        location = (row.get("location") or {}).get("name")
        if op.name != "update_item" or set(args) - {"item_id", "add_tag_ids"}:
            baseline = revision(row)
            observed = observations.get(row["id"])
            latest = evidence(row, detail=True)
            if (
                observed
                and "description" in observed
                and "description" in args
                and (observed["description"] != (row.get("description") or ""))
            ):
                raise QueryError("Description changed or was shortened. Read get_item and recompute the edit.")
            if observed and (
                observed.get("revision", baseline) != baseline
                or any(latest.get(k) != v for k, v in observed.items() if k != "revision")
            ):
                raise QueryError("Record changed since the last read. Fetch it again and recompute the proposal.")
    elif op.name == "create_item":
        location = (await gateway.get_location(args["location_id"])).get("name")
    elif op.name == "ensure_asset_ids":
        label = "Every item without an asset ID in this collection"
    custom = PRESENTERS.get(op.name)
    summary = op.description
    if op.permission is Permission.DESTRUCTIVE:
        if not label or not row.get("id"):
            raise QueryError("Cannot identify this deletion target.")
        summary += f" Target ID {row['id']}. Check dependent inventory before deleting."
        for field in ("attachments", "children"):
            if row.get(field):
                summary += f" {len(row[field])} linked {field}."
    if not custom and not label:
        label = op.name.replace("_", " ").capitalize()
    card = DisplayInfo(
        action_type=get_action_type_from_tool_name(op.name),
        target_name=label,
        item_name=label if op.name.endswith("_item") else None,
        asset_id=asset,
        location=location,
        destructive=op.permission is Permission.DESTRUCTIVE,
        summary=summary,
        generic=not custom,
        editable_fields=sorted(editable(op.name, args)),
    )
    if custom:
        custom(card, args, row)
    return card, baseline
