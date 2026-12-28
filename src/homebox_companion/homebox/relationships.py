"""Build Homebox item request bodies that preserve existing data.

Homebox replaces the entire item on PUT. Omitting scalars, dates, custom
fields or the physical location override clears their stored values.
"""

import re
from collections.abc import Awaitable, Callable
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def item_relationship_payload(
    current: dict[str, Any],
    *,
    parent_id: str | None = None,
    location_id: str | None = None,
    clear_parent: bool = False,
    location_override_id: str | None = None,
    clear_location_override: bool = False,
) -> dict[str, Any]:
    """Preserve an existing explicit location only while its parent is unchanged.

    ``location_id`` moves the item directly into a location. Homebox uses
    ``locationId`` for a nested item's explicit override and ``location.id``
    for its resolved location.
    """
    current_parent = current.get("parent") or {}
    existing_parent_id = current_parent.get("id")

    if clear_parent:
        selected_parent_id = None
    elif parent_id is not None:
        selected_parent_id = parent_id
    elif location_id is not None:
        selected_parent_id = location_id
    else:
        selected_parent_id = existing_parent_id

    payload: dict[str, Any] = {"parentId": selected_parent_id}
    if selected_parent_id == existing_parent_id and not clear_parent:
        explicit_location_id = current.get("locationId")
        if explicit_location_id is not None:
            payload["locationId"] = explicit_location_id
    if location_override_id is not None:
        payload["locationId"] = location_override_id
    elif clear_location_override:
        payload.pop("locationId", None)
    return payload


# Writable EntityUpdate scalars that GET /v1/entities/{id} returns under the same name.
_ROUND_TRIP_FIELDS = (
    "name",
    "description",
    "quantity",
    "assetId",
    "insured",
    "archived",
    "syncChildEntityLocations",
    "serialNumber",
    "modelNumber",
    "manufacturer",
    "lifetimeWarranty",
    "warrantyExpires",
    "warrantyDetails",
    "purchaseDate",
    "purchaseFrom",
    "purchasePrice",
    "soldDate",
    "soldTo",
    "soldPrice",
    "soldNotes",
    "notes",
)
_FIELD_KEYS = ("id", "type", "name", "textValue", "numberValue", "booleanValue")


def item_update_payload(
    current: dict[str, Any],
    *,
    parent_id: str | None = None,
    location_id: str | None = None,
    clear_parent: bool = False,
    location_override_id: str | None = None,
    clear_location_override: bool = False,
) -> dict[str, Any]:
    """Return a PUT body that keeps every writable field of ``current``.

    ``current`` must be a detail response (GET /v1/entities/{id}). Callers
    overlay their changes on the result; relationship changes go through the
    keyword arguments, with the same semantics as :func:`item_relationship_payload`.
    """
    # Homebox clears child overrides on *every* synchronized PUT. Detail
    # responses omit item children, so even an empty children array is unsafe.
    if current.get("syncChildEntityLocations"):
        raise InvalidMove("Child location synchronization is enabled. Review and edit this record in Homebox.")
    payload: dict[str, Any] = {key: current[key] for key in _ROUND_TRIP_FIELDS if key in current}
    if current.get("id"):
        payload["id"] = current["id"]
    payload["tagIds"] = [tag["id"] for tag in current.get("tags") or [] if tag.get("id")]
    payload["fields"] = [
        {key: field[key] for key in _FIELD_KEYS if key in field} for field in current.get("fields") or []
    ]
    payload.update(
        item_relationship_payload(
            current,
            parent_id=parent_id,
            location_id=location_id,
            clear_parent=clear_parent,
            location_override_id=location_override_id,
            clear_location_override=clear_location_override,
        )
    )
    return payload


def location_override_for_parent(parent: dict[str, Any], selected_location_id: str) -> str | None:
    """Return the ``locationId`` that keeps a new child of ``parent`` in the selected location.

    Homebox resolves a child's location by walking its parent chain to the first
    location, ignoring overrides along the way. A parent item that has its own
    override therefore does not pass that location on, so its children need one
    too. Parents without an override pass on their location, and pinning one
    would stop the child following its container when it moves.
    """
    entity_type = parent.get("entityType")
    if not isinstance(entity_type, dict) or entity_type.get("isLocation") is not False:
        return None
    if not parent.get("locationId"):
        return None
    return selected_location_id


def validate_placement_changes(
    *,
    parent_id: str | None = None,
    location_id: str | None = None,
    clear_parent: bool = False,
    location_override_id: str | None = None,
    clear_location_override: bool = False,
) -> None:
    """Validate parent changes and physical overrides before any mutation."""
    if sum((parent_id is not None, location_id is not None, clear_parent)) > 1:
        raise ValueError("Pass only one of parent_id, location_id or clear_parent")
    if location_override_id is not None and clear_location_override:
        raise ValueError("location_override_id conflicts with clear_location_override")
    if (location_override_id is not None or clear_location_override) and (location_id is not None or clear_parent):
        raise ValueError("Physical location override controls conflict with location_id and clear_parent")


class InvalidMove(ValueError):
    """Rejected relationship change, distinct from malformed upstream responses."""


async def check_move(
    entity_id: str, parent_id: str, get_entity: Callable[[str], Awaitable[dict[str, Any]]]
) -> dict[str, Any]:
    """Reject a cycle before issuing a full replacement PUT."""
    seen = {entity_id}
    key = parent_id
    for _ in range(100):
        if key in seen:
            raise InvalidMove("Cannot move under self or a descendant")
        seen.add(key)
        row = await get_entity(key)
        if key == parent_id:
            parent = row
        key = (row.get("parent") or {}).get("id")
        if not key:
            return parent
    raise InvalidMove("Parent chain exceeds the move validation limit")


async def preflight_item_placement(
    current: dict[str, Any],
    *,
    item_id: str,
    get_entity: Callable[[str], Awaitable[dict[str, Any]]],
    get_version: Callable[[], Awaitable[str | None]],
    parent_id: str | None = None,
    location_id: str | None = None,
    clear_parent: bool = False,
    location_override_id: str | None = None,
    clear_location_override: bool = False,
) -> None:
    """Share target and version validation between tool and direct updates."""
    validate_placement_changes(
        parent_id=parent_id,
        location_id=location_id,
        clear_parent=clear_parent,
        location_override_id=location_override_id,
        clear_location_override=clear_location_override,
    )
    explicit = location_override_id is not None or clear_location_override
    if explicit:
        try:
            version = await get_version()
            match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$", version or "")
            supported = bool(match and tuple(map(int, match.groups())) >= (0, 27, 1))
        except Exception:
            supported = False
        if not supported:
            raise ValueError("Physical location override controls require a recognized Homebox version 0.27.1 or newer")
    effective_parent = parent_id or (current.get("parent") or {}).get("id")
    if parent_id == item_id:
        raise ValueError("An item cannot be its own parent")
    target = parent_id or location_id
    checked = None
    if target and target != (current.get("parent") or {}).get("id"):
        checked = await check_move(item_id, target, get_entity)
    if explicit:
        if not effective_parent:
            raise ValueError("Physical location overrides require a parent item")
        parent = checked or await get_entity(effective_parent)
        if (parent.get("entityType") or {}).get("isLocation") is not False:
            raise ValueError("parent_id must identify an item")
    target_location = location_override_id or location_id
    if target_location and explicit:
        location = await get_entity(target_location)
        if (location.get("entityType") or {}).get("isLocation") is not True:
            raise ValueError("Location target must identify a location")


class ItemPlacement(BaseModel):
    """Placement fields shared by partial browser edits and chat."""

    model_config = ConfigDict(extra="forbid")
    location_id: str | None = Field(
        default=None,
        description=(
            "Move the item directly into this location, taking it out of any parent item, even when it is "
            "already in that location. Omit unless the item should move. "
            "Cannot be combined with parent_id or clear_parent."
        ),
    )
    parent_id: str | None = Field(
        default=None,
        description=(
            "Parent item to nest under. A new parent uses the parent-chain location unless "
            "location_override_id is also supplied; the current parent preserves the existing override. "
            "Cannot be combined with location_id or clear_parent."
        ),
    )
    clear_parent: bool = Field(
        default=False,
        description=(
            "Remove the parent and any physical-location override, leaving a top-level item with no location. "
            "Cannot be combined with parent_id or location_id."
        ),
    )

    location_override_id: str | None = Field(
        default=None,
        description=(
            "Physical location override; keeps the parent item. May combine with parent_id to set both. "
            "Conflicts with location_id, clear_parent and clear_location_override."
        ),
    )
    clear_location_override: bool = Field(
        default=False,
        strict=True,
        description=(
            "Use parent-chain location; clear only the physical location override. May combine with parent_id. "
            "Conflicts with location_id, clear_parent and location_override_id."
        ),
    )

    @field_validator("location_id", "parent_id", "location_override_id", mode="before")
    @classmethod
    def _blank_means_unchanged(cls, value: object) -> object:
        # A cleared editor in the approval UI submits "" rather than omitting the field.
        return (value.strip() or None) if isinstance(value, str) else value

    @model_validator(mode="after")
    def _one_placement_change(self) -> Self:
        validate_placement_changes(
            parent_id=self.parent_id,
            location_id=self.location_id,
            clear_parent=self.clear_parent,
            location_override_id=self.location_override_id,
            clear_location_override=self.clear_location_override,
        )
        return self


def validate_entity(row: dict, key: str, *, location: bool) -> None:
    kind = row.get("entityType")
    if row.get("id") != key or not isinstance(kind, dict) or kind.get("isLocation") is not location:
        raise ValueError("Entity type mismatch. Resolve the correct item or location ID.")
