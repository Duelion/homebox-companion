"""Verify vision validation before dispatch, provider errors and JSON fallback."""

from __future__ import annotations

import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import BaseModel

from homebox_companion.ai.llm import CapabilityNotSupportedError, LLMServiceError, vision_completion

# Use a tiny 1x1 pixel image for testing
TINY_IMAGE_BASE64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
TINY_IMAGE_DATA_URI = f"data:image/png;base64,{TINY_IMAGE_BASE64}"


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "vision,count,message",
    [(False, 1, "does not support vision"), (True, 2, "does not support multiple images")],
)
async def test_unsupported_photos_rejected_before_dispatch(monkeypatch, vision, count, message):
    from homebox_companion.ai import llm
    from homebox_companion.ai.model_capabilities import ModelCapabilities
    from homebox_companion.core import config

    monkeypatch.setattr(config, "settings", config.Settings(_env_file=None, llm_allow_unsafe_models=False))
    monkeypatch.setattr(llm, "_resolve_model_for_capabilities", lambda: "limited-model")
    monkeypatch.setattr(
        llm,
        "get_model_capabilities",
        lambda model: ModelCapabilities(model=model, vision=vision, multi_image=False, structured_output=False),
    )
    dispatch = AsyncMock()
    monkeypatch.setattr(llm, "json_completion", dispatch)
    with pytest.raises(CapabilityNotSupportedError, match=message) as error:
        await vision_completion(
            system_prompt="Identify items", user_prompt="Describe", image_data_uris=[TINY_IMAGE_DATA_URI] * count
        )
    dispatch.assert_not_called()
    assert "limited-model" in str(error.value)
    assert "HBC_LLM_ALLOW_UNSAFE_MODELS=true" in str(error.value)


@pytest.mark.live
@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["gpt-3.5-turbo", "gpt-4"])
async def test_unsafe_text_model_surfaces_provider_failure(openai_api_key, monkeypatch, model):
    from homebox_companion.core import config
    from homebox_companion.core.llm_router import invalidate_router

    monkeypatch.setattr("homebox_companion.core.llm_utils.get_primary_profile", lambda: None)
    monkeypatch.setenv("HBC_LLM_API_KEY", openai_api_key)
    monkeypatch.setenv("HBC_LLM_MODEL", model)
    monkeypatch.setenv("HBC_LLM_ALLOW_UNSAFE_MODELS", "true")
    monkeypatch.setattr(config, "settings", config.Settings())
    invalidate_router()
    try:
        with pytest.raises(LLMServiceError) as error:
            await vision_completion(
                system_prompt="Identify items", user_prompt="Describe", image_data_uris=[TINY_IMAGE_DATA_URI]
            )
        assert not isinstance(error.value, CapabilityNotSupportedError)
    finally:
        invalidate_router()


class VisionDescription(BaseModel):
    description: str


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("unsafe", "request_schema"),
    [(False, False), (False, True), (True, False)],
    ids=["prompt-only", "unsupported-schema-fallback", "unsafe-prompt-only"],
)
async def test_vision_without_schema_parses_prompt_json(unsafe, request_schema, monkeypatch):
    """Exercise prompt-only vision without depending on a retired provider model."""
    from homebox_companion.ai import llm
    from homebox_companion.ai.model_capabilities import ModelCapabilities
    from homebox_companion.core import config

    monkeypatch.setattr(
        config,
        "settings",
        config.Settings(_env_file=None, llm_allow_unsafe_models=unsafe),
    )
    monkeypatch.setattr(llm, "_resolve_model_for_capabilities", lambda: "test-vision-without-schema")

    def capabilities(model):
        assert not unsafe, "Unsafe mode should bypass capability validation"
        return ModelCapabilities(model=model, vision=True, multi_image=True, structured_output=False)

    monkeypatch.setattr(llm, "get_model_capabilities", capabilities)
    completion = AsyncMock(
        return_value=SimpleNamespace(
            model="test-vision-without-schema",
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"description": "A green pixel"}'))],
            usage=None,
        )
    )
    json_module = importlib.import_module("homebox_companion.ai.json_completion")
    monkeypatch.setattr(json_module, "get_router", lambda: SimpleNamespace(acompletion=completion))
    monkeypatch.setattr(json_module, "is_rate_limiting_enabled", lambda: False)

    system_prompt = 'Respond with valid JSON only: {"description": "..."}'
    user_prompt = "Describe this tiny pixel image."
    result = await vision_completion(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        image_data_uris=[TINY_IMAGE_DATA_URI],
        expected_keys=["description"],
        response_model=VisionDescription if request_schema else None,
    )

    assert result == {"description": "A green pixel"}
    completion.assert_awaited_once()
    request = completion.call_args.kwargs
    assert "response_format" not in request
    assert request["messages"] == [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": user_prompt},
                {"type": "image_url", "image_url": {"url": TINY_IMAGE_DATA_URI}},
            ],
        },
    ]


@pytest.mark.unit
def test_capability_queries_are_cached_per_model(monkeypatch):
    from homebox_companion.ai.model_capabilities import get_model_capabilities, litellm

    schemas = Mock(wraps=litellm.supports_response_schema)
    monkeypatch.setattr(litellm, "supports_response_schema", schemas)
    get_model_capabilities.cache_clear()
    try:
        assert get_model_capabilities("gpt-4o").structured_output
        assert get_model_capabilities("gpt-4o").vision
        assert get_model_capabilities("gpt-4o-mini").model == "gpt-4o-mini"
        assert schemas.call_count == 2
    finally:
        get_model_capabilities.cache_clear()
