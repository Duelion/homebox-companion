"""Items API routes."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from loguru import logger

from homebox_companion import (
    HomeboxCompanionError,
    HomeboxGateway,
)
from homebox_companion.ai.images import compress_image_for_upload
from homebox_companion.core import HomeboxAPIError
from homebox_companion.homebox.asset_id import normalize_asset_id
from homebox_companion.homebox.relationships import (
    ItemPlacement,
)
from homebox_companion.inventory.commands import prepare_item_update
from homebox_companion.inventory.dispatch import QueryError
from homebox_companion.inventory.mutations import collection_lock

from ..dependencies import (
    get_gateway,
    get_mutation_gateway,
    get_valid_tag_ids,
    get_verified_gateway,
    require_entity,
    validate_file_size,
)
from ..schemas.items import BatchCreateRequest
from ..services.image_processing import run_image_processing
from ..services.scan import create_scan_items, submit_row

router = APIRouter()


@router.get("/items")
async def list_items(
    gateway: Annotated[HomeboxGateway, Depends(get_gateway)],
    location_id: str | None = Query(None, alias="location_id"),
) -> list[dict]:
    """
    List items, optionally filtered by location.

    Returns a simplified list of items suitable for selection UI.
    """
    logger.debug(f"Fetching items for location_id={location_id}")

    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    expected = None
    for page in range(1, 1001):
        response = await gateway.list_items(location_id=location_id, page=page, page_size=500)
        batch = response["items"]
        if expected is None:
            expected = response.get("total")
        if type(expected) is not int or response.get("total") != expected:
            raise HTTPException(503, "Inventory changed while loading destinations")
        for item in batch:
            if item["id"] in seen:
                raise HTTPException(503, "Inventory changed while loading destinations")
            seen.add(item["id"])
            items.append(item)
        if len(items) == expected:
            break
        if not batch or len(items) > expected:
            raise HTTPException(503, "Incomplete destination list")
    else:
        raise HTTPException(503, "Destination list is too large")

    # Return simplified item data
    result = [
        {
            "id": item["id"],
            "name": item["name"],
            "quantity": item.get("quantity", 1),
            "thumbnailId": item.get("thumbnailId"),
        }
        for item in items
    ]

    logger.debug(f"Found {len(result)} items")
    return result


@router.post("/items")
async def create_items(
    request: BatchCreateRequest,
    http: Request,
    gateway: Annotated[HomeboxGateway, Depends(get_verified_gateway)],
) -> JSONResponse:
    """Create multiple items in Homebox.

    For each item, first creates it with basic fields, then updates it with
    any extended fields since the Homebox API only accepts extended fields
    via update, not create.
    """
    logger.info(f"Creating {len(request.items)} items")

    status = None
    if request.submission_id or request.lookup_only:
        outcome = await submit_row(gateway, request, http.app.state.receipts)
        status = outcome.status
        item = request.items[0]
        created = [{"id": outcome.id, "name": item.name, "quantity": item.quantity}] if outcome.id else []
        errors = [] if status == "completed" and created else [outcome.message or "Check the item in Homebox."]
    else:
        async with collection_lock(gateway):
            created, errors = await create_scan_items(gateway, request, await get_valid_tag_ids(gateway))
    return JSONResponse(
        content={
            **({"status": status} if status else {}),
            "created": created,
            "errors": errors,
            "message": (f"Created {len(created)} items" + (f", {len(errors)} failed" if errors else "")),
        },
        status_code=200 if not errors else 207,  # 207 Multi-Status if partial success
    )


@router.post("/items/{item_id}/attachments")
async def upload_item_attachment(
    request: Request,
    item_id: str,
    file: Annotated[UploadFile, File(description="Image file to upload")],
    gateway: Annotated[HomeboxGateway, Depends(get_verified_gateway)],
) -> dict[str, Any]:
    """Upload an attachment (image) to an existing item."""
    logger.info(f"Uploading attachment to item: {item_id}")

    # Validate file size (raises HTTPException if too large)
    file_bytes = await validate_file_size(file, request.app.state.settings)

    # Log file size for diagnostics - helps identify empty/corrupted uploads
    file_size = len(file_bytes)
    logger.debug(f"Received file of {file_size:,} bytes")
    if file_size == 0:
        logger.warning("Empty file received")
    elif file_size < 1000:
        logger.warning(f"Suspiciously small file ({file_size} bytes)")

    filename = file.filename or "image.jpg"
    mime_type = file.content_type or "image/jpeg"

    max_dimension, jpeg_quality = request.app.state.settings.image_quality_params
    file_bytes, mime_type = await run_image_processing(
        compress_image_for_upload, file_bytes, max_dimension, jpeg_quality
    )

    async with collection_lock(gateway):
        await require_entity(gateway, item_id, location=False)
        result = await gateway.upload_attachment(
            item_id=item_id,
            file_bytes=file_bytes,
            filename=filename,
            mime_type=mime_type,
            attachment_type="photo",
        )
    logger.info(f"Successfully uploaded attachment to item {item_id}")
    return result


@router.get("/items/{item_id}/attachments/{attachment_id}")
async def get_item_attachment(
    item_id: str,
    attachment_id: str,
    gateway: Annotated[HomeboxGateway, Depends(get_gateway)],
) -> Response:
    """Proxy attachment requests to Homebox with proper auth.

    This allows the frontend to load thumbnails without exposing auth tokens
    to the browser. The browser makes requests to this endpoint, and we
    forward them to Homebox with the proper Authorization header.
    """
    logger.debug(f"Proxying attachment request: item={item_id}, attachment={attachment_id}")

    try:
        content, content_type = await gateway.get_attachment(item_id, attachment_id)
        return Response(content=content, media_type=content_type)
    except FileNotFoundError as e:
        # Route-specific: 404 for missing attachments
        raise HTTPException(status_code=404, detail="Attachment not found") from e


@router.put("/items/{item_id}")
async def update_item(
    item_id: str,
    request: dict[str, Any],
    gateway: Annotated[HomeboxGateway, Depends(get_mutation_gateway)],
) -> dict[str, Any]:
    """Update an existing item in Homebox.

    Used to set asset ID after item creation (since asset ID cannot be set during creation).
    Fetches the full item first to merge with update data.
    """
    logger.info(f"Updating item: {item_id}")

    if "assetId" in request:
        try:
            request["assetId"] = normalize_asset_id(request["assetId"])
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Fetch current item to get required fields
    full_item = await require_entity(gateway, item_id, location=False)

    # Homebox replaces the whole item, so send back everything it already has
    try:
        placement = ItemPlacement.model_validate(
            {key: value for key, value in request.items() if key in ItemPlacement.model_fields}
        )
        update_data = await prepare_item_update(gateway, full_item, item_id, placement)
    except (ValueError, QueryError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # Apply requested updates (convert snake_case to camelCase for Homebox API)
    if "assetId" in request:
        update_data["assetId"] = request["assetId"]
    if "name" in request:
        update_data["name"] = request["name"]
    if "description" in request:
        update_data["description"] = request["description"]

    result = await gateway.update_item(item_id, update_data)
    logger.info(f"Successfully updated item {item_id}")
    return result


@router.delete("/items/{item_id}")
async def delete_item(
    item_id: str,
    gateway: Annotated[HomeboxGateway, Depends(get_mutation_gateway)],
) -> dict[str, str]:
    """Delete an item from Homebox.

    Used for cleanup when item creation succeeds but attachment upload fails.
    """
    logger.info(f"Deleting item: {item_id}")

    await require_entity(gateway, item_id, location=False)
    await gateway.delete_item(item_id)
    logger.info(f"Successfully deleted item {item_id}")
    return {"message": "Item deleted"}


@router.post("/items/{item_id}/print-label")
async def print_item_label(
    request: Request,
    item_id: str,
    gateway: Annotated[HomeboxGateway, Depends(get_gateway)],
) -> dict[str, str]:
    """Trigger server-side asset label printing for an item.

    Homebox's asset label endpoint requires the item's asset ID rather than
    its entity UUID. Requires HBOX_LABEL_MAKER_PRINT_COMMAND to be configured
    on the Homebox server.
    """
    if not request.app.state.settings.print_enabled:
        raise HTTPException(
            status_code=403,
            detail="Label printing is not enabled on this server (HBC_PRINT_ENABLED=false).",
        )

    logger.info(f"Printing label for item: {item_id}")

    try:
        item = await gateway.get_item_typed(item_id)
        if not item.asset_id:
            raise HTTPException(
                status_code=409,
                detail="Item does not have an asset ID assigned yet.",
            )

        result = await gateway.print_label(item.asset_id)
        logger.info("Label printed")
        return {"message": result}
    except HomeboxCompanionError, HTTPException:
        raise
    except Exception as e:
        raise HomeboxAPIError(
            message=f"Unexpected error while printing label for item {item_id}",
            user_message=(
                "Failed to print label. Ensure HBOX_LABEL_MAKER_PRINT_COMMAND is configured on the Homebox server."
            ),
            context={"item_id": item_id},
        ) from e
