"""Presentation views for LLM-facing responses.

This module provides read-only view models with computed URL fields
for presenting Homebox data to LLM assistants. Views are separate from
core domain models to keep serialization logic centralized.

Design Notes:
    - Views use `from_dict()` classmethods instead of `model_validate()` because
      they perform custom transformations (truncation, URL injection, field filtering)
      that go beyond simple field mapping.
    - Views use `serialization_alias` (not `alias`) because they are output-only.
      Core domain models in models.py use `alias` for bidirectional parsing.

Usage:
    location_data = await client.get_location(token, loc_id)
    view = LocationView.from_dict(location_data)
    return view.model_dump()  # Includes computed 'url' field
"""

from __future__ import annotations

from collections.abc import Container
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field

from ..core.config import settings

__all__ = [
    "LocationView",
    "CompactTagView",
    "CompactItemView",
    "ParentItemView",
    "ItemView",
    "resolve_item_relationship_views",
    "add_tree_urls",
]


class LocationView(BaseModel):
    """Read-only view for locations with computed URL."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    description: str = ""
    item_count: float = Field(default=0, serialization_alias="itemCount")
    children: list[LocationView] = Field(default_factory=list)

    @computed_field
    @property
    def url(self) -> str:
        """Generate URL for this location."""
        return f"{settings.effective_link_base_url}/location/{self.id}"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LocationView:
        """Create a LocationView from an API response dictionary.

        Uses custom parsing instead of model_validate() to:
        - Recursively convert children to LocationView instances
        - Ensure computed URL field is available on serialization
        """
        # Recursively parse children
        children_data = data.get("children", [])
        children = [cls.from_dict(child) for child in children_data] if children_data else []

        # Validate required fields - log warnings but don't fail
        location_id = data.get("id") or ""
        location_name = data.get("name") or ""
        if not location_id:
            from loguru import logger

            logger.warning("LocationView.from_dict received data without id")

        return cls(
            id=location_id,
            name=location_name,
            description=data.get("description") or "",
            item_count=data.get("itemCount", 0),
            children=children,
        )


class CompactTagView(BaseModel):
    """Minimal tag view for compact item responses.

    Only includes id and name to reduce token usage while still
    allowing the LLM to work with tags without fetching full item details.
    """

    id: str
    name: str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CompactTagView:
        """Create a CompactTagView from an API response dictionary."""
        return cls(
            id=data.get("id") or "",
            name=data.get("name") or "",
        )


def compact_description(description: str) -> str:
    """The visible portion of an item description in list results."""
    return description[:50] + ("..." if len(description) > 50 else "")


class CompactItemView(BaseModel):
    """Minimal item view for list responses (reduces token usage).

    Includes only essential fields with description truncated to 50 chars.
    Nested location also gets a URL for markdown link generation.
    Tags are included as compact views (id + name only).
    """

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    description: str = ""  # Truncated to 50 chars
    quantity: int | float = 1
    asset_id: str | None = Field(default=None, serialization_alias="assetId")
    location: LocationView | None = None
    parent: ParentItemView | None = None
    tags: list[CompactTagView] = Field(default_factory=list)

    @computed_field
    @property
    def url(self) -> str:
        """Generate URL for this item."""
        return f"{settings.effective_link_base_url}/item/{self.id}"

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        *,
        location_ids: Container[str] | None = None,
    ) -> CompactItemView:
        """Create a CompactItemView from an API response dictionary.

        Uses custom parsing instead of model_validate() to:
        - Truncate description to 50 chars for token efficiency
        - Build nested LocationView for URL generation
        - Build compact tag views (id + name only)
        - Filter out unnecessary fields from the compact representation

        ``location_ids`` classifies untyped summary parents; see
        :func:`resolve_item_relationship_views`.
        """
        location_view, parent_view = resolve_item_relationship_views(data, location_ids=location_ids)
        if location_view is not None:
            location_view = LocationView(id=location_view.id, name=location_view.name)

        # Build compact tag views
        tags_data = data.get("tags", [])
        tags = [CompactTagView.from_dict(tag) for tag in tags_data if tag.get("id")]

        truncated_desc = compact_description(data.get("description") or "")

        # Validate required fields - log warnings but don't fail
        item_id = data.get("id") or ""
        if not item_id:
            from loguru import logger

            logger.warning("CompactItemView.from_dict received data without id")

        return cls(
            id=item_id,
            name=data.get("name") or "",
            description=truncated_desc,
            quantity=data.get("quantity", 1),
            asset_id=data.get("assetId"),
            location=location_view,
            parent=parent_view,
            tags=tags,
        )


class ParentItemView(BaseModel):
    """Minimal view for representing a parent item relationship.

    Only includes id and name to keep token usage low while still
    allowing the LLM to understand item hierarchies.
    """

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str

    @computed_field
    @property
    def url(self) -> str:
        """Generate URL for this parent item."""
        return f"{settings.effective_link_base_url}/item/{self.id}"

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ParentItemView:
        """Create a ParentItemView from an API response dictionary."""
        return cls(
            id=data.get("id") or "",
            name=data.get("name") or "",
        )


def resolve_item_relationship_views(
    data: dict[str, Any],
    *,
    location_ids: Container[str] | None = None,
    untyped_parent_is_item: bool = False,
) -> tuple[LocationView | None, ParentItemView | None]:
    """Resolve an item's physical location and immediate containing item.

    Homebox 0.27 detail responses include a resolved ``location`` whenever one
    exists and omit the key otherwise; a resolved location wins. Without one
    (0.26 details, or 0.27 items with no location ancestor), ``parent`` is
    classified by its entity type metadata.

    List and search summaries carry neither ``location`` nor the parent's entity
    type in any supported version. Pass the IDs of all known locations as
    ``location_ids`` to classify those parents; without it they are left
    unclassified rather than guessing whether they are items or locations.

    Detail responses always load the parent's entity type, so an untyped parent
    there has none at all, which Homebox treats as an item. Detail callers pass
    ``untyped_parent_is_item=True`` so such a parent is still reported.
    """
    location_view: LocationView | None = None
    parent_view: ParentItemView | None = None

    location_data = data.get("location")
    if isinstance(location_data, dict) and location_data.get("id"):
        location_view = LocationView.from_dict(location_data)

    parent_data = data.get("parent")
    if isinstance(parent_data, dict) and parent_data.get("id"):
        entity_type = parent_data.get("entityType")
        if isinstance(entity_type, dict) and isinstance(entity_type.get("isLocation"), bool):
            is_known_location = entity_type["isLocation"]
            is_known_item = not is_known_location
        elif location_ids is not None:
            is_known_location = parent_data["id"] in location_ids
            is_known_item = not is_known_location
        else:
            is_known_location = False
            is_known_item = untyped_parent_is_item

        if is_known_location:
            if location_view is None:
                location_view = LocationView.from_dict(parent_data)
        elif is_known_item:
            parent_view = ParentItemView.from_dict(parent_data)

    return location_view, parent_view


class ItemFieldView(BaseModel):
    """Bounded projection of an upstream custom field, preserving typed values."""

    model_config = ConfigDict(strict=True)

    name: str
    type: str
    textValue: str | None = None
    numberValue: int | float | None = None
    booleanValue: bool | None = None


class ItemView(BaseModel):
    """Full item view for detailed responses with computed URL.

    Use this when returning full item details (non-compact mode).
    """

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    description: str = ""
    quantity: int | float = 1
    asset_id: str | None = Field(default=None, serialization_alias="assetId")
    location: LocationView | None = None
    parent: ParentItemView | None = None
    tags: list[dict[str, Any]] = Field(default_factory=list)
    fields: list[ItemFieldView] = Field(default_factory=list)
    manufacturer: str | None = None
    model_number: str | None = Field(default=None, serialization_alias="modelNumber")
    serial_number: str | None = Field(default=None, serialization_alias="serialNumber")
    purchase_price: float | None = Field(default=None, serialization_alias="purchasePrice")
    purchase_from: str | None = Field(default=None, serialization_alias="purchaseFrom")
    notes: str | None = None
    insured: bool = False

    @computed_field
    @property
    def url(self) -> str:
        """Generate URL for this item."""
        return f"{settings.effective_link_base_url}/item/{self.id}"

    @classmethod
    def from_dict(
        cls,
        data: dict[str, Any],
        *,
        location_ids: Container[str] | None = None,
        untyped_parent_is_item: bool = False,
    ) -> ItemView:
        """Create an ItemView from an API response dictionary.

        Uses custom parsing instead of model_validate() to:
        - Build nested LocationView for URL generation
        - Build nested ParentItemView for parent item relationships
        - Ensure all optional fields have safe defaults

        ``location_ids`` classifies untyped summary parents and
        ``untyped_parent_is_item`` untyped detail parents; see
        :func:`resolve_item_relationship_views`.
        """
        location_view, parent_view = resolve_item_relationship_views(
            data, location_ids=location_ids, untyped_parent_is_item=untyped_parent_is_item
        )

        # Validate required fields - log warnings but don't fail
        item_id = data.get("id") or ""
        if not item_id:
            from loguru import logger

            logger.warning("ItemView.from_dict received data without id")

        return cls(
            id=item_id,
            name=data.get("name") or "",
            description=data.get("description") or "",
            quantity=data.get("quantity", 1),
            asset_id=data.get("assetId"),
            location=location_view,
            parent=parent_view,
            tags=data.get("tags", []),
            fields=[ItemFieldView.model_validate(field) for field in data.get("fields") or []],
            manufacturer=data.get("manufacturer"),
            model_number=data.get("modelNumber"),
            serial_number=data.get("serialNumber"),
            purchase_price=data.get("purchasePrice"),
            purchase_from=data.get("purchaseFrom"),
            notes=data.get("notes"),
            insured=data.get("insured", False),
        )


def add_tree_urls(node: dict[str, Any]) -> dict[str, Any]:
    """Recursively add URLs to tree nodes (locations and items).

    Used by get_location_tree to ensure all nodes have URLs for markdown links.
    Mutates the node in place and returns it.

    Args:
        node: Tree node with 'type' (location/item) and optional 'children' fields.

    Returns:
        Same node with 'url' field added.
    """
    base_url = settings.effective_link_base_url

    # Determine type from entityType or fall back to legacy 'type' field
    entity_type = node.get("entityType", {})
    is_location = entity_type.get("isLocation", False) if entity_type else node.get("type") == "location"

    if is_location:
        node["url"] = f"{base_url}/location/{node.get('id')}"
    else:  # item
        node["url"] = f"{base_url}/item/{node.get('id')}"

    # Recursively process children
    for child in node.get("children", []):
        add_tree_urls(child)

    return node
