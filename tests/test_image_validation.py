"""Untrusted image uploads are decoded before any AI call."""

import base64
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from PIL import Image

from homebox_companion.ai.images import encode_image_bytes_to_data_uri, validate_image_bytes
from homebox_companion.core.config import Settings
from server.api.tools import vision
from server.dependencies import get_vision_context, require_llm_configured


def photo(fmt="JPEG"):
    output = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(output, format=fmt)
    return output.getvalue()


@pytest.mark.parametrize(
    "fmt,mime", [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp"), ("GIF", "image/gif")]
)
def test_actual_decoded_format_is_authoritative(fmt, mime):
    contents = photo(fmt)
    assert validate_image_bytes(contents) == mime
    assert encode_image_bytes_to_data_uri(contents, "text/plain", optimize=False).startswith(f"data:{mime};")


@pytest.fixture
def mpo_photo():
    output = io.BytesIO()
    Image.new("RGB", (64, 32), "red").save(
        output,
        format="MPO",
        save_all=True,
        append_images=[Image.new("RGB", (16, 8), "blue")],
    )
    return output.getvalue()


def test_mpo_primary_image_is_encoded_as_standard_jpeg_for_vision(mpo_photo):
    """JPEGs with auxiliary images must use the primary photo for vision (#200)."""
    contents = mpo_photo
    with Image.open(io.BytesIO(contents)) as source:
        assert source.format == "MPO"
        assert getattr(source, "n_frames", 1) == 2

    data_uri = encode_image_bytes_to_data_uri(contents)

    header, payload = data_uri.split(",", 1)
    assert header == "data:image/jpeg;base64"
    with Image.open(io.BytesIO(base64.b64decode(payload, validate=True))) as encoded:
        encoded.load()
        assert encoded.format == "JPEG"
        assert getattr(encoded, "n_frames", 1) == 1
        assert encoded.size == (64, 32)
        assert encoded.convert("RGB").getpixel((0, 0)) == pytest.approx((255, 0, 0), abs=5)


def test_mpo_conversion_failure_cannot_fall_back_to_original_bytes(mpo_photo, monkeypatch):
    def fail_save(*args, **kwargs):
        raise OSError("JPEG encoding failed")

    monkeypatch.setattr(Image.Image, "save", fail_save)
    with pytest.raises(ValueError, match="Invalid or unsupported image"):
        encode_image_bytes_to_data_uri(mpo_photo)


@pytest.mark.parametrize(
    "contents",
    [b"", b"not an image", b"\x89PNG\r\n\x1a\ncorrupt", photo()[:40], photo("BMP"), b"\x00\x00\x00\x18ftypheicjunk"],
)
def test_invalid_bytes_cannot_fall_back_to_provider(contents):
    with pytest.raises(ValueError, match="Invalid or unsupported image"):
        encode_image_bytes_to_data_uri(contents)


def test_decompression_warning_is_rejected(monkeypatch):
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 50)
    with pytest.raises(ValueError, match="Invalid or unsupported image"):
        validate_image_bytes(photo())


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "endpoint,additional",
    [("detect", False), ("detect", True), ("analyze", False), ("correct", False), ("correct", True)],
)
@pytest.mark.parametrize(
    "contents,expected",
    [(b"text disguised as image", 400), (b"", 400), (b"\xff\xd8\xffcorrupt", 400), (b"x" * (1024 * 1024 + 1), 413)],
    ids=["text", "empty", "corrupt", "oversize"],
)
async def test_vision_routes_reject_invalid_before_ai(endpoint, additional, contents, expected, monkeypatch):
    app = FastAPI()
    app.state.settings = Settings(max_upload_size_mb=1)
    app.include_router(vision.router)
    app.dependency_overrides[get_vision_context] = lambda: SimpleNamespace(tags=[])
    app.dependency_overrides[require_llm_configured] = lambda: "sentinel-key"
    providers = []
    for name in ("detect_items_from_bytes", "analyze_item_details_from_images", "llm_correct_item"):
        mock = AsyncMock(side_effect=AssertionError("AI must not be called"))
        monkeypatch.setattr(vision, name, mock)
        providers.append(mock)
    field = "images" if endpoint == "analyze" else "image"
    files = [(field, ("photo.jpg", photo() if additional else contents, "image/jpeg"))]
    if additional:
        files.append(("additional_images", ("extra.jpg", contents, "image/jpeg")))
    data = {"item_name": "Item", "current_item": '{"name":"Item"}', "correction_instructions": "Fix name"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        response = await client.post(f"/{endpoint}", files=files, data=data)
    assert response.status_code == expected
    assert "sentinel" not in response.text
    if expected == 400 and contents:
        assert "Invalid or unsupported image" in response.json()["detail"]
    for mock in providers:
        mock.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP", "GIF"])
async def test_valid_upload_ignores_spoofed_mime_and_reaches_detection(fmt, monkeypatch):
    app = FastAPI()
    app.state.settings = Settings()
    app.include_router(vision.router)
    app.dependency_overrides[get_vision_context] = lambda: SimpleNamespace(
        tags=[], field_preferences=None, output_language=None, custom_fields=[], default_tag_id=None
    )
    app.dependency_overrides[require_llm_configured] = lambda: "sentinel-key"
    provider = AsyncMock(return_value=[])
    monkeypatch.setattr(vision, "detect_items_from_bytes", provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/detect", files={"image": ("wrong.txt", photo(fmt), "text/plain")})
    assert response.status_code == 200, response.text
    assert provider.await_args is not None
    assert provider.await_args.kwargs["mime_type"] == validate_image_bytes(photo(fmt))


@pytest.mark.asyncio
async def test_multipart_correction_retains_order_at_completion(monkeypatch):
    from homebox_companion.tools.vision import corrector

    app = FastAPI()
    app.state.settings = Settings()
    app.include_router(vision.router)
    app.dependency_overrides[get_vision_context] = lambda: SimpleNamespace(
        tags=[], field_preferences=None, custom_fields=None, output_language=None
    )
    app.dependency_overrides[require_llm_configured] = lambda: "dummy"
    completion = AsyncMock(return_value={"items": []})
    monkeypatch.setattr(corrector, "vision_completion", completion)
    files = []
    for i, color in enumerate(["blue", "red", "green"]):
        buffer = io.BytesIO()
        Image.new("RGB", (12, 12), color).save(buffer, format="PNG")
        files.append(("image" if not i else "additional_images", ("photo.png", buffer.getvalue(), "image/png")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        response = await client.post(
            "/correct", files=files, data={"current_item": '{"name":"lamp"}', "correction_instructions": "read label"}
        )
        assert response.status_code == 200
    assert completion.await_args
    uris = completion.await_args.kwargs["image_data_uris"]
    pixels = []
    for uri in uris:
        with Image.open(io.BytesIO(base64.b64decode(uri.split(",")[1]))) as frame:
            pixels.append(frame.convert("RGB").tobytes()[:3])
    assert [max(range(3), key=lambda i: rgb[i]) for rgb in pixels] == [2, 0, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("quantity", [None, 1, 6, 0])
async def test_analysis_passes_inventory_quantity_to_vision(monkeypatch, quantity):
    from homebox_companion.tools.vision import analyzer

    app = FastAPI()
    app.state.settings = Settings()
    app.include_router(vision.router)
    app.dependency_overrides[get_vision_context] = lambda: SimpleNamespace(
        tags=[], custom_fields=[], default_tag_id=None, output_language=None, field_preferences={}
    )
    app.dependency_overrides[require_llm_configured] = lambda: "test"
    completion = AsyncMock(return_value={"name": "Bolts", "description": "Sealed bag", "quantity": 1})
    monkeypatch.setattr(analyzer, "vision_completion", completion)
    data = {"item_name": "Bolts"}
    if quantity is not None:
        data["quantity"] = str(quantity)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        response = await client.post("/analyze", files={"images": ("bolts.jpg", photo(), "image/jpeg")}, data=data)
    if quantity == 0:
        assert response.status_code == 422
        completion.assert_not_called()
        return
    assert response.status_code == 200
    assert completion.await_args is not None
    prompt = completion.await_args.kwargs["system_prompt"]
    if quantity is None:
        assert "Recorded inventory quantity:" not in prompt
    else:
        assert f"Recorded inventory quantity: {quantity}." in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["detect", "analyze", "correct"])
async def test_invalid_vision_fields_do_not_escape_asgi(monkeypatch, route, capsys):
    from homebox_companion.tools.vision import analyzer, corrector, detector
    from server.app import create_app

    app = create_app(Settings(_env_file=None, homebox_api_key=None))
    app.dependency_overrides[get_vision_context] = lambda: SimpleNamespace(
        tags=[], field_preferences=None, custom_fields=[], output_language=None, default_tag_id=None
    )
    app.dependency_overrides[require_llm_configured] = lambda: "dummy"
    bad = {"name": "Item", "description": "test", "quantity": 1, "serialNumber": ["PRIVATE_SERIAL_123"]}
    completion = AsyncMock(return_value=bad if route == "analyze" else {"items": [bad]})
    monkeypatch.setattr(
        {"detect": detector, "analyze": analyzer, "correct": corrector}[route], "vision_completion", completion
    )
    files = {"images" if route == "analyze" else "image": ("photo.jpg", photo(), "image/jpeg")}
    form = {"item_name": "Test", "current_item": '{"name":"Item"}', "correction_instructions": "check it"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, raise_app_exceptions=True),
        base_url="http://test",
        headers={"Authorization": "Bearer synthetic"},
    ) as client:
        response = await client.post("/api/tools/vision/" + route, data=form, files=files)
    assert response.status_code == 502 and response.json()["code"] == "LLM_UNAVAILABLE", response.text
    completion.assert_awaited_once()
    assert "PRIVATE_SERIAL" not in response.text + capsys.readouterr().err
