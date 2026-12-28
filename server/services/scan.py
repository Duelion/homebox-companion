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


async def create_scan_items(
    gateway: HomeboxGateway, request: BatchCreateRequest, valid_tag_ids: set[str], ctx: Mutation | None = None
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

        # Validate tag_ids against Homebox to filter out invalid/stale IDs
        validated_tag_ids: list[str] | None = None
        if item_input.tag_ids:
            validated_tag_ids = [tid for tid in item_input.tag_ids if tid in valid_tag_ids]
            filtered_count = len(item_input.tag_ids) - len(validated_tag_ids)
            if filtered_count > 0:
                logger.warning(f"Filtered out {filtered_count} invalid tag ID(s)")

        try:
            detected_item = DetectedItem.model_validate(item_input.model_dump())
            # Step 1: Create item with basic fields
            item_create = ItemCreate(
                name=detected_item.name,
                quantity=detected_item.quantity,
                description=detected_item.description or "",
                parent_id=parent_id,
                tag_ids=validated_tag_ids,
            )
            if item_input.parent_id and selected_location_id and selected_location_id != item_input.parent_id:
                location_override = location_override_for_parent(parents[item_input.parent_id], selected_location_id)
                if location_override:
                    item_create.location_id = location_override
            if ctx:
                ctx.begin()
            result = await gateway.create_item(item_create)
            item_id = result.get("id")
            if ctx and item_id:
                ctx.checkpoint(id=item_id)
            logger.info("Created item")

            # Step 2: If there are extended fields or custom fields, update the item
            has_custom = bool(item_input.custom_fields)
            if item_id and (detected_item.has_extended_fields() or has_custom):
                extended_payload = detected_item.get_extended_fields_payload() or {}
                if extended_payload or has_custom:
                    try:
                        # Get the full item to merge with extended fields
                        full_item = await require_entity(gateway, item_id, location=False)
                        # Merge extended fields into the full item data
                        update_data = {**item_update_payload(full_item, parent_id=parent_id), **extended_payload}
                        # Include custom fields as typed Homebox ItemField objects
                        if item_input.custom_fields:
                            update_data["fields"] = [
                                HomeboxItemField(name=name, textValue=value).model_dump(by_alias=True)
                                for name, value in item_input.custom_fields.items()
                                if value  # skip empty/null values
                            ]
                        result = await gateway.update_item(item_id, update_data)
                        logger.info("  Updated item with extended fields")
                    except HomeboxAuthError, HTTPException:
                        # The initial POST succeeded. Return its identity even though
                        # enrichment failed so callers cannot mistake it for an item
                        # that is safe to create again.
                        created.append(result)
                        raise
                    except Exception as update_err:
                        # Non-auth update failures - clean up the partially created item
                        logger.warning(
                            "Extended fields update failed ({}), cleaning up partial item", type(update_err).__name__
                        )
                        try:
                            await gateway.delete_item(item_id)
                            logger.info("Cleaned up partial item")
                        except Exception as delete_err:
                            logger.error("Failed to clean up partial item ({})", type(delete_err).__name__)
                            # Deletion was not confirmed; treat the known ID as an
                            # incomplete creation rather than inviting another POST.
                            created.append(result)
                        raise update_err

            created.append(result)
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
            if ctx and ctx.started and not created:
                raise
            # Log full error details and include error type in response
            logger.exception("Item creation failed")
            error_type = type(e).__name__
            error_msg = str(e) if str(e) else "Unknown error"
            # Truncate long error messages for the response
            if len(error_msg) > 200:
                error_msg = error_msg[:200] + "..."
            errors.append(f"Failed to create '{item_input.name}': [{error_type}] {error_msg}")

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
    created, errors = await create_scan_items(ctx.gateway, request, await get_valid_tag_ids(ctx.gateway), ctx)
    if not created:
        return Outcome(status="rejected", message="Item creation was rejected. Check the item and your access.")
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
