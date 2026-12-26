"""Data models for Homebox API entities.

Pydantic-first architecture: These models handle parsing, validation, and
serialization automatically. Use `model_validate()` to parse API responses
and `model_dump(by_alias=True)` to generate API payloads.

Field aliases map Python snake_case to API camelCase automatically via
alias_generator, with explicit overrides where needed.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "EntityType",
    "Group",
    "Location",
    "Tag",
    "Item",
    "ItemCreate",
    "ItemUpdate",
    "Attachment",
    "has_extended_fields",
]


def has_extended_fields(
    manufacturer: str | None,
    model_number: str | None,
    serial_number: str | None,
    purchase_price: float | None,
    purchase_from: str | None,
    notes: str | None,
) -> bool:
    """Check if any extended item fields are set.

    Extended fields are those that cannot be set during item creation
    and require a subsequent update API call.

    This is a shared utility used by ItemUpdate and DetectedItem.
    """
    return any(
        [
            manufacturer,
            model_number,
            serial_number,
            purchase_price is not None,
            purchase_from,
            notes,
        ]
    )


# =============================================================================
# Core Domain Models (API Contract - Strict)
# =============================================================================


class EntityType(BaseModel):
    """An entity type in Homebox (e.g. 'Item', 'Location').

    Entity types are per-group and their UUIDs vary per Homebox instance.
    Use the client's entity type resolution to get IDs by name.
    """

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    is_location: bool = Field(default=False, alias="isLocation")


class Group(BaseModel):
    """A Homebox group (collection).

    Groups are the multi-tenancy unit in Homebox. Every item, location,
    and tag belongs to exactly one group. A user can be a member of
    multiple groups and switch between them using the X-Tenant header.
    """

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    currency: str = "USD"
    created_at: str | None = Field(default=None, alias="createdAt")
    updated_at: str | None = Field(default=None, alias="updatedAt")


class Location(BaseModel):
    """A location in the Homebox inventory system."""

    model_config = ConfigDict(populate_by_name=True)

    id: str = ""
    name: str = ""
    description: str = ""
    item_count: float = Field(default=0, alias="itemCount")
    children: list[Location] = Field(default_factory=list)


class Tag(BaseModel):
    """A tag in the Homebox inventory system."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    name: str
    description: str = ""
    color: str = ""


class Item(BaseModel):
    """An item in the Homebox inventory system."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    asset_id: str | None = Field(default=None, alias="assetId")
    name: Annotated[str, Field(min_length=1, max_length=255)]
    quantity: int = Field(default=1, ge=0)
    description: Annotated[str, Field(max_length=1000)] = ""
    parent_id: str | None = Field(default=None, alias="parentId")
    # Homebox 0.27 explicit location override for an item nested in another item.
    # None means inherited; this is never the resolved physical location.
    location_id: str | None = Field(default=None, alias="locationId")
    tag_ids: list[str] = Field(default_factory=list, alias="tagIds")
    # Extended fields
    manufacturer: str | None = None
    model_number: str | None = Field(default=None, alias="modelNumber")
    serial_number: str | None = Field(default=None, alias="serialNumber")
    purchase_price: float | None = Field(default=None, alias="purchasePrice")
    purchase_from: str | None = Field(default=None, alias="purchaseFrom")
    notes: str | None = Field(default=None)
    insured: bool = False


# =============================================================================
# Input Models (For Create/Update Operations)
# =============================================================================


class ItemCreate(BaseModel):
    """Data for creating a new item in Homebox.

    Use `model_dump(by_alias=True, exclude_unset=True)` to generate the API payload.
    Note: ``entityTypeId`` is injected by the client during creation, not set here.
    """

    model_config = ConfigDict(populate_by_name=True)

    name: Annotated[str, Field(min_length=1, max_length=255)]
    quantity: int = Field(default=1, ge=1)
    description: Annotated[str, Field(max_length=1000)] = ""
    parent_id: str | None = Field(default=None, alias="parentId")
    # Homebox 0.27 location override; only set when parent_id is an item whose
    # children would not otherwise inherit the selected location. 0.26 ignores it.
    location_id: str | None = Field(default=None, alias="locationId")
    tag_ids: list[str] | None = Field(default=None, alias="tagIds")


class ItemUpdate(BaseModel):
    """Data for updating an existing item in Homebox.

    Only set fields that should be updated. Use `model_dump(by_alias=True, exclude_unset=True)`
    to generate a partial update payload.
    """

    model_config = ConfigDict(populate_by_name=True)

    name: Annotated[str, Field(max_length=255)] | None = None
    quantity: int | None = Field(default=None, ge=1)
    description: Annotated[str, Field(max_length=1000)] | None = None
    parent_id: str | None = Field(default=None, alias="parentId")
    # Homebox 0.27 explicit location override for an item nested in another item.
    # Omitting it on a full PUT clears an existing override.
    location_id: str | None = Field(default=None, alias="locationId")
    tag_ids: list[str] | None = Field(default=None, alias="tagIds")
    manufacturer: Annotated[str, Field(max_length=255)] | None = None
    model_number: Annotated[str, Field(max_length=255)] | None = Field(default=None, alias="modelNumber")
    serial_number: Annotated[str, Field(max_length=255)] | None = Field(default=None, alias="serialNumber")
    purchase_price: float | None = Field(default=None, alias="purchasePrice")
    purchase_from: Annotated[str, Field(max_length=255)] | None = Field(default=None, alias="purchaseFrom")
    notes: Annotated[str, Field(max_length=1000)] | None = Field(default=None)
    insured: bool | None = Field(default=None)

    def has_extended_fields(self) -> bool:
        """Check if any extended fields are set."""
        return has_extended_fields(
            self.manufacturer,
            self.model_number,
            self.serial_number,
            self.purchase_price,
            self.purchase_from,
            self.notes,
        )


class Attachment(BaseModel):
    """An attachment (image) for an item in Homebox."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    type: str
    document_id: str | None = Field(default=None, alias="documentId")
