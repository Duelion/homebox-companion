"""Browser batch validation and two-step Homebox creation."""

from typing import Any

from fastapi import HTTPException
from loguru import logger

from homebox_companion import DetectedItem, HomeboxAuthError, HomeboxGateway
from homebox_companion.homebox import ItemCreate
from homebox_companion.homebox.relationships import item_update_payload, location_override_for_parent
from homebox_companion.inventory.dispatch import Operation, Permission, Query
from homebox_companion.inventory.mutations import Mutation, dispatch_write, reserve
from homebox_companion.inventory.receipts import Conflict, Outcome, Receipts, StoreUnavailable
from homebox_companion.tools.vision.models import HomeboxItemField

from ..dependencies import get_valid_tag_ids, require_entity
from ..schemas.items import BatchCreateRequest, ItemInput

TAG_UNAVAILABLE = "Could not verify tags. Retry when Homebox is available."
TAG_MISSING = "One or more tags no longer exist. Review the selected tags."


async def create_scan_items(
    gateway: HomeboxGateway, request: BatchCreateRequest, valid_tag_ids: set[str] | None, ctx: Mutation | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    created: list[dict[str, Any]] = []
    errors: list[str] = []

    parents: dict[str, dict[str, Any]] = {}
    locations: set[str] = set()
    # Validate the entire batch before its first POST.
    for entry in request.items:
        selected = entry.location_id or request.location_id
        if selected and selected not in locations:
            await require_entity(gateway, selected, location=True)
            locations.add(selected)
        if entry.parent_id and entry.parent_id not in parents:
            parents[entry.parent_id] = await require_entity(gateway, entry.parent_id, location=False)

    for index, item_input in enumerate(request.items):
        # Explicit container takes precedence over item/request location.
        parent_id = item_input.parent_id or item_input.location_id or request.location_id
        selected_location_id = item_input.location_id or request.location_id

        if item_input.tag_ids:
            if valid_tag_ids is None:
                errors.append(TAG_UNAVAILABLE)
                continue
            if not valid_tag_ids.issuperset(item_input.tag_ids):
                errors.append(TAG_MISSING)
                continue

        item_id = None
        try:
            detected_item = DetectedItem.model_validate(item_input.model_dump())
            # Step 1: Create item with basic fields
            item_create = ItemCreate(
                name=detected_item.name,
                quantity=detected_item.quantity,
                description=detected_item.description or "",
                parent_id=parent_id,
                tag_ids=item_input.tag_ids or None,
            )
            if item_input.parent_id and selected_location_id and selected_location_id != item_input.parent_id:
                location_override = location_override_for_parent(parents[item_input.parent_id], selected_location_id)
                if location_override:
                    item_create.location_id = location_override
            if ctx:
                ctx.begin()
            result = await gateway.create_item(item_create)
            item_id = result.get("id")
            if not item_id:
                raise ValueError("Homebox did not confirm the created item ID")
            # Preserve the POST result even if reading or updating the item fails.
            created.append(result)
            if ctx:
                ctx.checkpoint(id=item_id)

            extended = detected_item.get_extended_fields_payload() or {}
            if extended or item_input.custom_fields:
                full_item = await require_entity(gateway, item_id, location=False)
                update_data = {**item_update_payload(full_item, parent_id=parent_id), **extended}
                if item_input.custom_fields:
                    update_data["fields"] = [
                        HomeboxItemField(name=name, textValue=value).model_dump(by_alias=True)
                        for name, value in item_input.custom_fields.items()
                        if value
                    ]
                updated = await gateway.update_item(item_id, update_data)
                if updated.get("id") != item_id:
                    raise ValueError("Homebox did not confirm the updated item ID")
                created[-1] = updated
        except HomeboxAuthError:
            # Auth failure means all subsequent items will also fail - abort early
            logger.error("Authentication failed during item creation")
            errors.append(f"Authentication failed for '{item_input.name}'")
            # Add remaining items as not attempted
            remaining = len(request.items) - index - 1
            if remaining > 0:
                errors.append(f"{remaining} more item(s) not attempted due to auth failure")
            break
        except Exception as e:
            if item_id:
                logger.warning("Could not confirm extended fields ({})", type(e).__name__)
                errors.append(f"Created '{item_input.name}'. Check its details in Homebox.")
            elif ctx and ctx.started:
                raise
            else:
                logger.warning("Could not create item ({})", type(e).__name__)
                errors.append(f"Could not create '{item_input.name}'. Check the item and your access.")

    logger.info(f"Item creation complete: {len(created)} created, {len(errors)} failed")

    # After all items created, ensure asset IDs are assigned
    if created:
        try:
            assigned = await gateway.ensure_asset_ids()
            if assigned > 0:
                logger.info(f"Assigned asset IDs to {assigned} item(s)")
        except Exception as e:
            # Non-fatal - log but don't fail the request
            logger.warning(f"Failed to ensure asset IDs: {type(e).__name__}")

    return created, errors


class ScanRow(Query):
    item: ItemInput
    location_id: str | None


async def _create_row(ctx: Mutation, row: ScanRow) -> Outcome:
    request = BatchCreateRequest(items=[row.item], location_id=row.location_id)
    created, errors = await create_scan_items(
        ctx.gateway, request, await get_valid_tag_ids(ctx.gateway) if row.item.tag_ids else set(), ctx
    )
    if not created:
        return Outcome(
            status="rejected",
            message=errors[0]
            if errors and errors[0] in (TAG_UNAVAILABLE, TAG_MISSING)
            else "Item creation was rejected. Check the item and your access.",
        )
    key = created[0].get("id")
    if not key or key != ctx.facts.get("id"):
        raise ValueError("Unverified created ID")
    return Outcome(status="created_incomplete" if errors else "completed", id=key)


# This browser-only operation shares locking and receipt recovery with tools.
_CREATE = Operation("scan_create", "Create one confirmed scan item", Permission.WRITE, ScanRow, Outcome, _create_row)


async def submit_row(gateway: HomeboxGateway, request: BatchCreateRequest, receipts: Receipts) -> Outcome:
    key = request.submission_id
    if key is None or len(request.items) != 1:
        raise HTTPException(422, "A scan submission key requires exactly one item.")
    row = ScanRow(item=request.items[0], location_id=request.location_id)
    try:
        if request.lookup_only:
            ctx = Mutation(gateway, receipts, str(key))
            return reserve(ctx, _CREATE, row, "scan", lookup_only=True) or Outcome(status="outcome_unknown")
        return await dispatch_write({_CREATE.name: _CREATE}, _CREATE.name, row.intent(), gateway, receipts, key, "scan")
    except Conflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except StoreUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
