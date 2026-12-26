"""LLM Profiles API routes.

CRUD operations for LLM model profiles with connection testing.
API keys are never sent to the frontend - only `has_api_key: bool` is exposed.
"""

import json
from collections.abc import Callable
from typing import Any

import litellm
from fastapi import APIRouter, Depends, HTTPException, Request
from litellm.exceptions import APIConnectionError, AuthenticationError, NotFoundError
from loguru import logger
from pydantic import BaseModel, SecretStr, ValidationError

from homebox_companion.core.inference import OptionError, capabilities, inference_options, parse_options
from homebox_companion.core.llm_utils import profile_options, workers_ai_gemma_options
from homebox_companion.core.persistent_settings import (
    UNVERIFIED_ORIGIN,
    ModelProfile,
    PersistentSettings,
    ProfileStatus,
    clear_settings_cache,
    load_settings,
    mutate_settings,
)
from homebox_companion.core.profile_credentials import (
    KEYLESS,
    QueryInApiBase,
    credentials,
    destination,
    environment,
    literal,
    primary_credentials,
    same_destination,
)

from ..dependencies import require_auth


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Repeated key")
    return result


async def validate_body(request: Request) -> None:
    raw = await request.body()
    if not raw:
        return
    try:
        data = json.loads(raw, object_pairs_hook=_unique)
        if isinstance(data, dict):
            # Advanced JSON contains formatting whitespace. Its typed allowlist is
            # enforced after parsing, including for every nested value.
            for field, value in data.items():
                if field != "advanced_json" and isinstance(value, str):
                    literal(value)
    except ValueError:
        raise HTTPException(400, "Use unique keys and literal profile values") from None


router = APIRouter(dependencies=[Depends(require_auth), Depends(validate_body)])


# ============================================================================
# Response Models (safe for frontend - no secrets)
# ============================================================================


class ProfileResponse(BaseModel):
    """Profile data safe for frontend display."""

    name: str
    model: str
    invalid_options: bool = False
    invalid_destination: bool = False
    key_review_required: bool = False
    fallback_unavailable: bool = False
    has_api_key: bool
    reasoning_effort: str | None
    advanced: dict[str, Any]
    key_cleared: bool
    destination: str
    api_base: str | None
    status: str
    disable_workers_ai_gemma_thinking: bool


class ProfileListResponse(BaseModel):
    """List of profiles for frontend."""

    profiles: list[ProfileResponse]


class ProfileCreateRequest(BaseModel, extra="forbid"):
    """Request to create a new profile."""

    name: str
    model: str
    reasoning_effort: str | None = None
    advanced_json: str | None = None
    reuse_from: str | None = None
    inherit_key: bool = False
    api_key: str | None = None
    api_base: str | None = None
    status: ProfileStatus = ProfileStatus.OFF
    disable_workers_ai_gemma_thinking: bool = False


class ProfileUpdateRequest(BaseModel, extra="forbid"):
    """Request to update an existing profile.

    For api_key:
    - None/missing = keep existing key unchanged
    - "sk-xxx" = set new key
    """

    new_name: str | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    advanced_json: str | None = None
    reuse_from: str | None = None
    inherit_key: bool = False
    api_key: str | None = None
    api_base: str | None = None
    status: ProfileStatus | None = None
    disable_workers_ai_gemma_thinking: bool | None = None


class TestConnectionRequest(BaseModel, extra="forbid"):
    """Request to test a profile connection."""

    disable_workers_ai_gemma_thinking: bool | None = None
    # Optional override for testing before saving
    status: ProfileStatus | None = None
    model: str | None = None
    reasoning_effort: str | None = None
    advanced_json: str | None = None
    reuse_from: str | None = None
    inherit_key: bool = False
    api_key: str | None = None
    api_base: str | None = None


class TestConnectionResponse(BaseModel):
    """Response from connection test."""

    success: bool
    message: str
    model_info: dict | None = None


# ============================================================================
# Helper Functions
# ============================================================================


def _effective_selector(profile: ModelProfile) -> str | None:
    # Advanced takes precedence. Drop only an obsolete selector when changing
    # models, keeping the override and any still-valid selector for later edits.
    effort = profile.reasoning_effort
    if effort and "reasoning_effort" in profile.advanced:
        if effort not in capabilities(profile.model, profile.api_base)["levels"]:
            return None
    return effort


def _profile_to_response(profile: ModelProfile, settings: PersistentSettings | None = None) -> ProfileResponse:
    """Convert internal profile to safe frontend response."""
    # Files can be edited outside the API. Only validated inference settings
    # may cross the profile-list boundary, even for inactive profiles.
    try:
        profile_options(profile)
        selector = _effective_selector(profile)
        invalid = False
    except ValueError, TypeError:
        invalid = True
    try:
        root = destination(profile.model, profile.api_base)
    except ValueError:
        # A legacy URL may contain sensitive query parameters.
        root = ""
    unavailable = False
    if settings and profile.status == ProfileStatus.FALLBACK:
        try:
            unavailable = not _resolve(settings, profile)
        except ValueError:
            unavailable = True
    return ProfileResponse(
        fallback_unavailable=unavailable,
        invalid_destination=not root,
        key_review_required=profile.key_origin == UNVERIFIED_ORIGIN,
        invalid_options=invalid,
        name=profile.name,
        model=profile.model,
        has_api_key=profile.api_key is not None,
        reasoning_effort=None if invalid else selector,
        advanced={} if invalid else profile.advanced,
        destination=root,
        key_cleared=profile.key_cleared,
        api_base=profile.api_base if root else None,
        status=profile.status.value,
        disable_workers_ai_gemma_thinking=profile.disable_workers_ai_gemma_thinking,
    )


def _find_profile(settings: PersistentSettings, name: str) -> tuple[int, ModelProfile]:
    """Find profile by name, raise 404 if not found."""
    for i, p in enumerate(settings.llm_profiles):
        if p.name == name:
            return i, p
    raise HTTPException(status_code=404, detail=f"Profile '{name}' not found")


def _inherited(settings: PersistentSettings, profile: ModelProfile) -> tuple[str | None, str]:
    if profile.api_key or profile.key_cleared:
        return None, ""
    if profile.status == ProfileStatus.FALLBACK:
        primary = next((p for p in settings.llm_profiles if p.status == ProfileStatus.PRIMARY), None)
        if primary:
            return primary_credentials(primary)
    return environment()


def _resolve(settings: PersistentSettings, profile: ModelProfile) -> str:
    profile_options(profile)
    return credentials(profile, *_inherited(settings, profile))[0]


def _confirm(key: str, origin: str, target: str, confirmed: str | None) -> None:
    if key and key != KEYLESS and not same_destination(origin, target) and confirmed != origin:
        raise HTTPException(409, f"Confirm reuse of the API key for the changed endpoint from {origin}")


def _normalize_legacy(profile: ModelProfile, previous: str | None = None) -> None:
    profile.reasoning_effort = _effective_selector(profile)
    if (
        (previous is not None and previous != destination(profile.model, profile.api_base))
        or not workers_ai_gemma_options(profile.model, profile.api_base, True)
        or "chat_template_kwargs" in profile.advanced
    ):
        profile.disable_workers_ai_gemma_thinking = False


def _draft(
    settings: PersistentSettings,
    profile: ModelProfile,
    request: ProfileUpdateRequest | TestConnectionRequest,
    *,
    creating: bool = False,
) -> str:
    role_changed = request.status is not None and request.status != profile.status
    if request.status is not None:
        profile.status = request.status
    try:
        old = destination(profile.model, profile.api_base)
    except ValueError:
        if request.api_key is None:
            raise
        old = ""
    if profile.api_key and not profile.key_origin:
        profile.key_origin = old
    if request.model is not None:
        profile.model = request.model
    if request.api_base is not None:
        profile.api_base = request.api_base or None
    if request.reasoning_effort is not None:
        profile.reasoning_effort = request.reasoning_effort or None
    if request.advanced_json is not None:
        profile.advanced = parse_options(request.advanced_json)
    if request.disable_workers_ai_gemma_thinking is not None:
        profile.disable_workers_ai_gemma_thinking = request.disable_workers_ai_gemma_thinking
    _normalize_legacy(profile, None if creating else old)
    target = destination(profile.model, profile.api_base)
    if request.inherit_key:
        if request.api_key is not None:
            raise ValueError("Conflicting key options")
        profile.key_cleared = False
        profile.key_origin = None
        profile.api_key = None
    if request.api_key is not None:
        profile.api_key = SecretStr(request.api_key) if request.api_key else None
        profile.key_cleared = not request.api_key
        profile.key_origin = target if profile.api_key else None
    key = _resolve(settings, profile)
    if request.api_key is None:
        if creating or request.inherit_key or (role_changed and not profile.api_key):
            old = _inherited(settings, profile)[1]
        _confirm(key, old, target, request.reuse_from)
    return key


def _mutate_profiles(mutate: Callable[[PersistentSettings], None]) -> PersistentSettings:
    """Preserve the public validation error while committing one transaction."""
    try:

        def checked(settings: PersistentSettings) -> None:
            # Create and Edit validate new profile objects with explicit consent.
            # Existing objects can also change binding indirectly on promotion,
            # deletion or replacement of the primary. Never reuse editor consent
            # for a second destination.
            inherited = {}
            blocked = {}
            for p in settings.llm_profiles:
                if p.status != ProfileStatus.OFF:
                    try:
                        _resolve(settings, p)
                    except ValueError:
                        blocked[id(p)] = p.status
                if not p.api_key and not p.key_cleared:
                    try:
                        old_key, old_origin = _inherited(settings, p)
                    except ValueError:
                        old_key, old_origin = None, None
                    inherited[id(p)] = (p.status, old_origin if old_key and old_key != KEYLESS else None)
            mutate(settings)
            for p in settings.llm_profiles:
                # Saving a repair must not require repairing a second profile
                # in the same request. Edited profiles are copies. Never exempt
                # new objects or promotions, and keep dispatch checks intact.
                if p.status == ProfileStatus.OFF:
                    continue
                try:
                    key = _resolve(settings, p)
                except ValueError:
                    if blocked.get(id(p)) == p.status:
                        continue
                    raise
                if id(p) in inherited and key != KEYLESS:
                    origin = _inherited(settings, p)[1]
                    if inherited[id(p)] != (p.status, origin) and not same_destination(
                        origin, destination(p.model, p.api_base)
                    ):
                        raise HTTPException(
                            409,
                            f"Changing roles would reuse a key at another endpoint for {p.name}. "
                            "Edit that profile to confirm promotion or disable its inheritance first.",
                        )

        return mutate_settings(checked)
    except ValidationError:
        raise HTTPException(
            status_code=400, detail="Profiles must have exactly one primary and at most one fallback"
        ) from None
    except (OptionError, QueryInApiBase) as exc:
        raise HTTPException(400, str(exc)) from None
    except ValueError:
        raise HTTPException(400, "Check the destination and enter a new key or explicitly clear the API key") from None


# ============================================================================
# Endpoints
# ============================================================================


class DraftModel(BaseModel, extra="forbid"):
    disable_workers_ai_gemma_thinking: bool = False
    model: str
    api_base: str | None = None
    advanced_json: str = "{}"
    reasoning_effort: str | None = None


@router.post("/llm/capabilities")
def model_capabilities(draft: DraftModel) -> dict[str, Any]:
    try:
        result = capabilities(draft.model, draft.api_base)
        try:
            advanced = parse_options(draft.advanced_json)
            legacy = workers_ai_gemma_options(draft.model, draft.api_base, draft.disable_workers_ai_gemma_thinking)
            options = {**legacy.get("extra_body", {}), **advanced}
            result["preview"] = inference_options(draft.model, draft.api_base, draft.reasoning_effort, options)
            result["sources"] = {key: ("Advanced" if key in advanced else "Legacy profile") for key in options}
            if draft.reasoning_effort and "reasoning_effort" not in advanced:
                result["sources"]["reasoning_effort"] = "Selector"
            result["override"] = "reasoning_effort" in advanced
        except OptionError as exc:
            result["error"] = str(exc)
        return result
    except QueryInApiBase as exc:
        raise HTTPException(400, str(exc)) from None
    except ValueError:
        raise HTTPException(400, "Invalid model or API root") from None


@router.get("/llm/profiles", response_model=ProfileListResponse)
async def list_profiles() -> ProfileListResponse:
    """List all LLM profiles (API keys masked)."""
    clear_settings_cache()
    settings = load_settings()

    profiles = [_profile_to_response(p, settings) for p in settings.llm_profiles]
    return ProfileListResponse(profiles=profiles)


@router.post("/llm/profiles", response_model=ProfileResponse, status_code=201)
async def create_profile(request: ProfileCreateRequest) -> ProfileResponse:
    """Create a new LLM profile."""

    def mutate(settings: PersistentSettings) -> None:
        if request.inherit_key and request.api_key is not None:
            raise ValueError("Conflicting key options")
        # Check for duplicate name
        for p in settings.llm_profiles:
            if p.name == request.name:
                raise HTTPException(status_code=409, detail=f"Profile '{request.name}' already exists")

        # If this is the first profile, make it active
        status = request.status
        if not settings.llm_profiles:
            status = ProfileStatus.PRIMARY
            logger.info("First profile created, setting as primary")

        new_profile = ModelProfile(
            name=request.name,
            model=request.model,
            api_key=SecretStr(request.api_key) if request.api_key else None,
            key_cleared=request.api_key == "",
            api_base=request.api_base,
            status=status,
            reasoning_effort=request.reasoning_effort or None,
            advanced=parse_options(request.advanced_json or "{}"),
            disable_workers_ai_gemma_thinking=request.disable_workers_ai_gemma_thinking,
        )

        if new_profile.api_key:
            new_profile.key_origin = destination(new_profile.model, new_profile.api_base)
        _normalize_legacy(new_profile)
        key = _resolve(settings, new_profile)
        if request.api_key is None:
            _confirm(
                key,
                _inherited(settings, new_profile)[1],
                destination(new_profile.model, new_profile.api_base),
                request.reuse_from,
            )

        if status in (ProfileStatus.PRIMARY, ProfileStatus.FALLBACK):
            for profile in settings.llm_profiles:
                if profile.status == status:
                    profile.status = ProfileStatus.OFF

        settings.llm_profiles.append(new_profile)

    settings = _mutate_profiles(mutate)
    logger.info("LLM profile mutation saved: create_profile")
    return _profile_to_response(_find_profile(settings, request.name)[1], settings)


@router.put("/llm/profiles/{name}", response_model=ProfileResponse)
async def update_profile(name: str, request: ProfileUpdateRequest) -> ProfileResponse:
    """Update an existing LLM profile."""

    def mutate(settings: PersistentSettings) -> None:
        index, saved = _find_profile(settings, name)
        profile = saved.model_copy(deep=True)

        # Handle renaming
        if request.new_name is not None and request.new_name != name:
            # Check for duplicate name
            for p in settings.llm_profiles:
                if p.name == request.new_name:
                    raise HTTPException(status_code=409, detail=f"Profile '{request.new_name}' already exists")
            profile.name = request.new_name
            logger.info(f"Renamed LLM profile: {name} -> {request.new_name}")

        _draft(settings, profile, request)
        settings.llm_profiles[index] = profile
        if request.status in (ProfileStatus.PRIMARY, ProfileStatus.FALLBACK):
            for other in settings.llm_profiles:
                if other is not profile and other.status == request.status:
                    other.status = ProfileStatus.OFF

    settings = _mutate_profiles(mutate)
    logger.info("LLM profile mutation saved: update_profile")
    return _profile_to_response(
        _find_profile(settings, request.new_name if request.new_name is not None else name)[1], settings
    )


@router.delete("/llm/profiles/{name}", status_code=204)
async def delete_profile(name: str) -> None:
    """Delete an LLM profile."""

    def mutate(settings: PersistentSettings) -> None:
        idx, profile = _find_profile(settings, name)
        was_active = profile.status == ProfileStatus.PRIMARY

        # Remove the profile by index
        del settings.llm_profiles[idx]

        # If deleted the active profile, activate the first remaining one
        if was_active and settings.llm_profiles:
            settings.llm_profiles[0].status = ProfileStatus.PRIMARY
            logger.info(f"Activated '{settings.llm_profiles[0].name}' after deleting primary profile")

    _mutate_profiles(mutate)
    logger.info("LLM profile mutation saved: delete_profile")


@router.post("/llm/profiles/{name}/activate", response_model=ProfileResponse)
async def activate_profile(name: str) -> ProfileResponse:
    """Set a profile as the active one."""

    def mutate(settings: PersistentSettings) -> None:
        _, profile = _find_profile(settings, name)

        # Deactivate current primary
        for p in settings.llm_profiles:
            if p.status == ProfileStatus.PRIMARY:
                p.status = ProfileStatus.OFF

        # Activate the target profile (already in the list, mutated in-place)
        profile.status = ProfileStatus.PRIMARY

    settings = _mutate_profiles(mutate)
    logger.info("LLM profile mutation saved: activate_profile")
    return _profile_to_response(_find_profile(settings, name)[1], settings)


@router.post("/llm/test-draft")
async def test_draft(request: TestConnectionRequest) -> TestConnectionResponse:
    if not request.model:
        raise HTTPException(400, "Enter a model")
    return await test_profile_connection(None, request)


@router.post("/llm/profiles/{name}/test", response_model=TestConnectionResponse)
async def test_profile_connection(
    name: str | None, request: TestConnectionRequest | None = None
) -> TestConnectionResponse:
    """Test connection to an LLM profile.

    Optionally override settings for testing before saving.
    """

    clear_settings_cache()
    settings = load_settings()

    profile = (
        ModelProfile(name="Draft", model=request.model)
        if name is None and request and request.model
        else _find_profile(settings, name or "")[1]
    )

    # Use overrides if provided, otherwise use saved values
    profile = profile.model_copy(deep=True)
    try:
        api_key = _draft(settings, profile, request or TestConnectionRequest(), creating=name is None)
    except (OptionError, QueryInApiBase) as exc:
        raise HTTPException(400, str(exc)) from None
    except ValueError:
        raise HTTPException(400, "Check the destination and enter a new key or explicitly clear the API key") from None
    if not api_key:
        raise HTTPException(400, "LLM API key not configured")
    model = profile.model
    api_base = profile.api_base
    try:
        # Simple completion test
        response = await litellm.acompletion(
            model=model,
            messages=[{"role": "user", "content": "Say 'connection successful' in exactly two words."}],
            api_key=api_key,
            api_base=api_base,
            max_tokens=10,
            timeout=15,
            **profile_options(profile),
        )

        model_info = {
            "model": response.model,
            "provider": getattr(response, "_hidden_params", {}).get("custom_llm_provider", "unknown"),
        }

        return TestConnectionResponse(
            success=True,
            message="Connection successful",
            model_info=model_info,
        )

    except AuthenticationError:
        logger.warning(f"Authentication failed testing profile {name}")
        return TestConnectionResponse(
            success=False,
            message="Authentication failed. Check your API key.",
        )

    except NotFoundError:
        logger.warning(f"Model not found testing profile {name}")
        return TestConnectionResponse(
            success=False,
            message=f"Model '{model}' not found. Check the model name.",
        )

    except APIConnectionError:
        logger.warning(f"Connection error testing profile {name}")
        return TestConnectionResponse(
            success=False,
            message=f"Could not connect to API. Check api_base URL: {api_base or 'default'}",
        )

    except Exception as e:
        logger.error(f"Error testing profile {name}: {type(e).__name__}")
        return TestConnectionResponse(
            success=False,
            message="Connection test failed. Check the provider configuration.",
        )
