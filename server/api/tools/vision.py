"""Vision tool API routes."""

from __future__ import annotations

import asyncio
import json
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from loguru import logger

from homebox_companion import (
    analyze_item_details_from_images,
    detect_items_from_bytes,
    encode_compressed_image_to_base64,
    encode_image_bytes_to_data_uri,
)
from homebox_companion import (
    correct_item as llm_correct_item,
)
from homebox_companion.ai.images import INVALID_IMAGE_MESSAGE, validate_image_bytes
from homebox_companion.tools.vision.models import get_custom_fields_dict

from ...dependencies import (
    VisionContext,
    get_vision_context,
    require_llm_configured,
    validate_file_size,
)
from ...schemas.vision import (
    AdvancedItemDetails,
    CompressedImage,
    CorrectedItemResponse,
    CorrectionResponse,
    DetectedItemResponse,
    DetectionResponse,
    DuplicateMatchResponse,
)
from ...services.duplicate_checker import DuplicateChecker
from ...services.image_processing import run_image_processing

router = APIRouter()


async def _validated_image(file: UploadFile, request: Request) -> tuple[bytes, str]:
    contents = await validate_file_size(file, request.app.state.settings)
    try:
        mime = await run_image_processing(validate_image_bytes, contents)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=INVALID_IMAGE_MESSAGE) from exc
    return contents, mime


def filter_default_tag(tag_ids: list[str] | None, default_tag_id: str | None) -> list[str]:
    """Filter out the default tag from AI-suggested tags.

    The frontend auto-adds the default tag, so we remove it from AI suggestions
    to avoid the AI duplicating what the frontend will add anyway.

    Args:
        tag_ids: List of tag IDs suggested by the AI.
        default_tag_id: The default tag ID to filter out.

    Returns:
        Filtered list of tag IDs.
    """
    if not tag_ids:
        return []
    if not default_tag_id:
        return tag_ids
    return [tid for tid in tag_ids if tid != default_tag_id]


@router.post("/detect", response_model=DetectionResponse)
async def detect_items(
    request: Request,
    image: Annotated[UploadFile, File(description="Primary image file to analyze")],
    ctx: Annotated[VisionContext, Depends(get_vision_context)],
    api_key: Annotated[str, Depends(require_llm_configured)],
    single_item: Annotated[bool, Form()] = False,
    extra_instructions: Annotated[str | None, Form()] = None,
    extract_extended_fields: Annotated[bool, Form()] = True,
    additional_images: Annotated[
        list[UploadFile] | None, File(description="Additional images for the same item")
    ] = None,
) -> DetectionResponse:
    """Analyze an uploaded image and detect items using LLM vision.

    Args:
        image: The primary image file to analyze.
        ctx: Vision context with auth token, tags, and preferences.
        api_key: LLM API key (validated by dependency).
        single_item: If True, treat everything as a single item.
        extra_instructions: Optional user hint about what's in the image.
        extract_extended_fields: If True, also extract extended fields.
        additional_images: Optional additional images for the same item(s).
    """
    additional_count = len(additional_images) if additional_images else 0
    logger.info(f"Detecting items from image: {image.filename} (+ {additional_count} additional)")
    logger.info(f"Single item mode: {single_item}, Extra instructions: {extra_instructions}")
    logger.info(f"Extract extended fields: {extract_extended_fields}")

    # Read and validate primary image
    image_bytes, content_type = await _validated_image(image, request)
    logger.debug(f"Primary image size: {len(image_bytes)} bytes")

    # Read additional images if provided (with size validation)
    additional_image_data: list[tuple[bytes, str]] = []
    if additional_images:
        for add_img in additional_images:
            add_bytes, add_mime = await _validated_image(add_img, request)
            additional_image_data.append((add_bytes, add_mime))
            logger.debug(f"Additional image: {add_img.filename}, size: {len(add_bytes)} bytes")

    logger.debug(f"Loaded {len(ctx.tags)} tags for context")

    # Get image quality settings
    max_dimension, jpeg_quality = request.app.state.settings.image_quality_params

    # Run AI detection and image compression in parallel
    async def compress_all_images() -> list[CompressedImage]:
        """Compress all images (primary + additional) for Homebox upload in parallel."""
        all_images_to_compress = [(image_bytes, content_type)] + additional_image_data

        async def compress_one(img_bytes: bytes, _mime: str) -> CompressedImage:
            """Compress a single image with concurrency limiting."""
            base64_data, mime = await run_image_processing(
                encode_compressed_image_to_base64, img_bytes, max_dimension, jpeg_quality
            )
            return CompressedImage(data=base64_data, mime_type=mime)

        # Compress all images in parallel
        return await asyncio.gather(*[compress_one(img_bytes, mime) for img_bytes, mime in all_images_to_compress])

    # Detect items
    logger.info("Starting LLM vision detection and image compression...")

    # Run detection and compression in parallel
    detection_task = detect_items_from_bytes(
        image_bytes=image_bytes,
        mime_type=content_type,
        tags=ctx.tags,
        single_item=single_item,
        extra_instructions=extra_instructions,
        extract_extended_fields=extract_extended_fields,
        additional_images=additional_image_data,
        field_preferences=ctx.field_preferences,
        output_language=ctx.output_language,
        custom_fields=ctx.custom_fields,
    )
    compression_task = compress_all_images()

    detected, compressed_images = await asyncio.gather(detection_task, compression_task)

    logger.info(f"Detected {len(detected)} items, compressed {len(compressed_images)} images")

    # Build response items first
    response_items = [
        DetectedItemResponse(
            name=item.name,
            quantity=item.quantity,
            description=item.description,
            tag_ids=filter_default_tag(item.tag_ids, ctx.default_tag_id),
            manufacturer=item.manufacturer,
            model_number=item.model_number,
            serial_number=item.serial_number,
            purchase_price=item.purchase_price,
            purchase_from=item.purchase_from,
            notes=item.notes,
            custom_fields=get_custom_fields_dict(item, ctx.custom_fields),
        )
        for item in detected
    ]

    # ==========================================================================
    # DUPLICATE DETECTION: Check items with serial numbers for existing matches
    # ==========================================================================
    items_with_serials = [item for item in response_items if item.serial_number]
    if items_with_serials:
        logger.info(f"Checking {len(items_with_serials)} item(s) with serial numbers for duplicates")
        checker = DuplicateChecker(ctx.gateway)

        async def check_one(item: DetectedItemResponse) -> None:
            """Check a single item for duplicates and attach match if found."""
            try:
                assert item.serial_number is not None
                match = await checker.check_serial_number(item.serial_number)
                if match:
                    item.duplicate_match = DuplicateMatchResponse(
                        item_id=match.item_id,
                        item_name=match.item_name,
                        serial_number=match.serial_number,
                        location_name=match.location_name,
                    )
                    logger.info(
                        f"Duplicate found for '{item.name}': matches '{match.item_name}' "
                        f"(serial: {match.serial_number})"
                    )
            except Exception as e:
                logger.warning(f"Duplicate check failed for serial '{item.serial_number}': {e}")

        await asyncio.gather(*[check_one(item) for item in items_with_serials])

    return DetectionResponse(
        items=response_items,
        compressed_images=compressed_images,
    )


@router.post("/analyze", response_model=AdvancedItemDetails)
async def analyze_item_advanced(
    request: Request,
    images: Annotated[list[UploadFile], File(description="Images to analyze")],
    item_name: Annotated[str, Form()],
    ctx: Annotated[VisionContext, Depends(get_vision_context)],
    api_key: Annotated[str, Depends(require_llm_configured)],
    item_description: Annotated[str | None, Form()] = None,
    quantity: Annotated[int | None, Form(ge=1)] = None,
) -> AdvancedItemDetails:
    """Analyze multiple images to extract detailed item information."""
    logger.info(f"Advanced analysis for item: {item_name}")
    logger.debug(f"Description: {item_description}")
    logger.debug(f"Number of images: {len(images) if images else 0}")

    if not images:
        logger.warning("No images provided for analysis")
        raise HTTPException(status_code=400, detail="At least one image is required")

    # Validate and convert images to data URIs
    validated_images = [await _validated_image(image, request) for image in images]
    image_data_uris = [
        encode_image_bytes_to_data_uri(img_bytes, mime_type) for img_bytes, mime_type in validated_images
    ]

    # Analyze images
    logger.info(f"Analyzing {len(image_data_uris)} images with LLM...")
    details = await analyze_item_details_from_images(
        image_data_uris=image_data_uris,
        item_name=item_name,
        item_description=item_description,
        quantity=quantity,
        tags=ctx.tags,
        field_preferences=ctx.field_preferences,
        output_language=ctx.output_language,
        custom_fields=ctx.custom_fields,
    )
    logger.info("Analysis complete")

    # Filter out default tag from AI suggestions (frontend will auto-add it)
    return AdvancedItemDetails(
        name=details.name,
        description=details.description,
        serial_number=details.serial_number,
        model_number=details.model_number,
        manufacturer=details.manufacturer,
        purchase_price=details.purchase_price,
        notes=details.notes,
        tag_ids=filter_default_tag(details.tag_ids, ctx.default_tag_id),
        custom_fields=get_custom_fields_dict(details, ctx.custom_fields),
    )


# Maximum length for correction instructions to prevent abuse
MAX_CORRECTION_INSTRUCTIONS_LENGTH = 2000


@router.post("/correct", response_model=CorrectionResponse)
async def correct_item(
    request: Request,
    image: Annotated[UploadFile, File(description="Original image of the item")],
    current_item: Annotated[str, Form(description="JSON string of current item")],
    correction_instructions: Annotated[str, Form(description="User's correction feedback")],
    ctx: Annotated[VisionContext, Depends(get_vision_context)],
    api_key: Annotated[str, Depends(require_llm_configured)],
    additional_images: Annotated[list[UploadFile] | None, File(description="Other views of this item")] = None,
) -> CorrectionResponse:
    """Correct an item based on user feedback.

    This endpoint allows users to provide feedback about a detected item,
    and the AI will re-analyze with the feedback.
    """
    logger.info("Item correction request received")

    # Validate correction instructions
    if not correction_instructions or not correction_instructions.strip():
        raise HTTPException(status_code=400, detail="Correction instructions are required")

    if len(correction_instructions) > MAX_CORRECTION_INSTRUCTIONS_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Correction instructions too long. Maximum {MAX_CORRECTION_INSTRUCTIONS_LENGTH} characters allowed."
            ),
        )

    # Sanitize - strip and truncate for safety
    correction_instructions = correction_instructions.strip()[:MAX_CORRECTION_INSTRUCTIONS_LENGTH]
    preview = correction_instructions[:100]
    logger.debug(f"Correction instructions ({len(correction_instructions)} chars): {preview}...")

    # Parse current item from JSON string
    try:
        current_item_dict = json.loads(current_item)
    except json.JSONDecodeError as e:
        logger.exception("Invalid JSON for current_item")
        raise HTTPException(status_code=400, detail="Invalid current_item JSON") from e

    logger.debug(f"Current item: {current_item_dict}")

    # Read and validate image size
    image_bytes, content_type = await _validated_image(image, request)
    image_data_uri = encode_image_bytes_to_data_uri(image_bytes, content_type)

    logger.debug(f"Loaded {len(ctx.tags)} tags for context")

    if 1 + len(additional_images or []) > request.app.state.settings.capture_max_images:
        raise HTTPException(400, "Too many photos")
    views = []
    for photo in additional_images or []:
        content, mime = await _validated_image(photo, request)
        views.append(encode_image_bytes_to_data_uri(content, mime))
    # Call the correction function
    logger.info("Starting LLM item correction...")
    corrected_items = await llm_correct_item(
        additional_image_uris=views,
        image_data_uri=image_data_uri,
        current_item=current_item_dict,
        correction_instructions=correction_instructions,
        tags=ctx.tags,
        field_preferences=ctx.field_preferences,
        output_language=ctx.output_language,
        custom_fields=ctx.custom_fields,
    )
    logger.info(f"Correction resulted in {len(corrected_items)} item(s)")

    # Filter out default tag from AI suggestions (frontend will auto-add it)
    return CorrectionResponse(
        items=[
            CorrectedItemResponse(
                name=item.name,
                quantity=item.quantity,
                description=item.description,
                tag_ids=filter_default_tag(item.tag_ids, ctx.default_tag_id),
                manufacturer=item.manufacturer,
                model_number=item.model_number,
                serial_number=item.serial_number,
                purchase_price=item.purchase_price,
                purchase_from=item.purchase_from,
                notes=item.notes,
                custom_fields=get_custom_fields_dict(item, ctx.custom_fields),
            )
            for item in corrected_items
        ],
        message=f"Corrected to {len(corrected_items)} item(s)",
    )
