"""Item-related request/response schemas."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints


class ItemInput(BaseModel):
    """Item data for creation with all Homebox fields.

    Both location_id and parent_id map to Homebox's parentId. A selected
    parent item takes precedence. Children inherit the parent chain's location
    but do not inherit a parent's physical override. In that case Companion
    sends the selected location as the new item's locationId.
    """

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
    quantity: int = Field(default=1, strict=True, gt=0)
    description: str | None = None
    location_id: str | None = None  # Location to place the item in
    tag_ids: list[str] | None = None
    parent_id: str | None = None  # Parent item to nest under; takes precedence (both map to parentId)
    # Advanced fields
    serial_number: str | None = None
    model_number: str | None = None
    manufacturer: str | None = None
    purchase_price: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    purchase_from: str | None = None
    notes: str | None = None
    insured: bool = False
    # Custom fields: map of display name → text value
    custom_fields: dict[str, str] | None = None


class BatchCreateRequest(BaseModel):
    """Batch item creation request."""

    submission_id: UUID | None = None
    lookup_only: bool = False
    items: list[ItemInput]
    location_id: str | None = None
