"""Configuration API routes."""

from fastapi import APIRouter, Request
from pydantic import BaseModel

router = APIRouter()


class ConfigResponse(BaseModel):
    """Safe configuration information for the frontend."""

    is_demo_mode: bool
    # Explicit demo mode from HBC_DEMO_MODE env var only (not URL detection).
    # Used for security-sensitive features like disabling chat.
    demo_mode_explicit: bool
    homebox_url: str
    llm_model: str
    update_check_enabled: bool
    image_quality: str
    log_level: str
    log_llm_content: bool
    capture_max_images: int
    capture_max_file_size_mb: int
    print_enabled: bool
    auth_mode: str
    ai_request_timeout_seconds: int


@router.get("/config", response_model=ConfigResponse)
async def get_config(request: Request) -> ConfigResponse:
    """Return safe configuration information.

    This endpoint exposes non-sensitive configuration
    for display in the Settings page.
    """
    app_settings = request.app.state.settings
    return ConfigResponse(
        is_demo_mode=app_settings.is_demo_mode,
        demo_mode_explicit=app_settings.demo_mode,
        homebox_url=app_settings.effective_link_base_url,
        llm_model=app_settings.effective_llm_model,
        update_check_enabled=not app_settings.disable_update_check,
        image_quality=app_settings.image_quality.value,
        log_level=app_settings.log_level,
        log_llm_content=app_settings.vision_log_content_enabled,
        capture_max_images=app_settings.capture_max_images,
        capture_max_file_size_mb=app_settings.capture_max_file_size_mb,
        print_enabled=app_settings.print_enabled,
        auth_mode=app_settings.auth_mode,
        ai_request_timeout_seconds=app_settings.ai_request_timeout_seconds,
    )
