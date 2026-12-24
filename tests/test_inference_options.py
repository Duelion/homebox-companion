import json
from typing import Any

import httpx
import litellm
import pytest

from homebox_companion.core.inference import OptionError, capabilities, inference_options, parse_options
from homebox_companion.core.llm_utils import profile_options
from homebox_companion.core.persistent_settings import ModelProfile


@pytest.mark.parametrize(
    "raw",
    [
        '{"seed":2,"seed":3}',
        "[]",
        '{"api_key":true}',
        '{"temperature":false}',
        '{"max_tokens":2}',
        '{"tools":[]}',
        '{"reasoning_effort":"extreme"}',
        '{"chat_template_kwargs":{"enable_thinking":false,"api_key":"dummy"}}',
        '{"messages":[]}',
        '{"extra_body":{"seed":1}}',
    ],
)
def test_invalid_options(raw):
    with pytest.raises(OptionError):
        inference_options("openai/custom-local", "http://localhost/v1", None, parse_options(raw))


@pytest.mark.asyncio
async def test_actual_openai_compatible_requests(monkeypatch):
    sent = []

    def receive(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "stub",
                "created": 1,
                "object": "chat.completion",
                "model": "stub",
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as http:
        monkeypatch.setattr(litellm, "aclient_session", http)
        options = {"chat_template_kwargs": {"enable_thinking": False}}
        gemma = ModelProfile(
            name="gemma",
            model="openai/@cf/google/gemma-4-26b-a4b-it",
            api_base="https://api.cloudflare.com/client/v4/accounts/" + "a" * 32 + "/ai/v1",
            advanced=options,
        )
        deployments: list[dict[str, Any]] = []
        for alias, profile in [
            ("primary", gemma),
            ("fallback", ModelProfile(name="nano", model="gpt-5-nano", reasoning_effort="minimal")),
        ]:
            params = dict(
                model=profile.model, api_base=profile.api_base, api_key="dummy-isolated", **profile_options(profile)
            )
            deployments.append(dict(model_name=alias, litellm_params=params))
        router = litellm.Router(model_list=deployments, num_retries=0)
        messages: list[Any] = [{"role": "user", "content": "dummy"}]
        for alias in ["primary", "fallback"]:
            await router.acompletion(model=alias, messages=messages)
        await litellm.acompletion(messages=messages, **deployments[0]["litellm_params"])
        assert sent[0]["chat_template_kwargs"] == sent[2]["chat_template_kwargs"] == options["chat_template_kwargs"]
        assert "chat_template_kwargs" not in sent[1]
        assert sent[1]["reasoning_effort"] == "minimal"


def test_local_reasoning_metadata():
    assert "none" in capabilities("gpt-5.6-luna", None)["levels"]
    nano = capabilities("gpt-5-nano", None)
    assert "minimal" in nano["levels"] and "none" not in nano["levels"]
    assert "temperature" not in nano["parameters"]
    assert capabilities("openai/unknown-local", "http://localhost:8001/v1")["levels"] == []


def test_overrides_are_scoped_and_sampling_rules_apply():
    assert inference_options("gpt-5-nano", None, "low", {"reasoning_effort": "high"}) == {"reasoning_effort": "high"}
    with pytest.raises(OptionError):
        inference_options("gpt-5.6-luna", None, "high", {"temperature": 1})
    assert inference_options("gpt-5.6-luna", None, None, {}) == {}


@pytest.mark.parametrize("model", ["azure/gpt-5-nano", "azure/gpt-5-mini"])
def test_model_alias_matches_router(model):
    params = {"model": model, "api_key": "isolated", "api_base": "https://dummy.invalid", "api_version": "2025-01-01"}
    router = litellm.Router(model_list=[{"model_name": "primary", "litellm_params": params}])
    caps = capabilities(model, None)
    group = router.registry().group("primary")
    assert group and group.supported_reasoning_efforts
    assert caps["levels"] == list(group.supported_reasoning_efforts)
    assert "minimal" in caps["levels"]
    with pytest.raises(OptionError):
        inference_options(model, None, None, {"reasoning_effort": "none"})
    assert capabilities("gpt-4o", None)["effort_known"]
    assert not capabilities("openai/custom", None)["effort_known"]


def test_stored_options_are_validated_before_display():
    from server.api.llm_profiles import _profile_to_response

    unsafe = ModelProfile(name="file", model="openai/custom", advanced={"headers": {"Authorization": "dummy-private"}})
    displayed = _profile_to_response(unsafe)
    assert displayed.invalid_options and "dummy-private" not in displayed.model_dump_json()
    unsafe.model = "gpt-5-nano"
    unsafe.reasoning_effort = "dummy-private"
    unsafe.advanced = {"reasoning_effort": "minimal"}
    assert "dummy-private" not in _profile_to_response(unsafe).model_dump_json()


@pytest.mark.asyncio
async def test_app_chat_repair_draft_and_real_router_failover(monkeypatch):
    from importlib import import_module

    from pydantic import SecretStr

    from homebox_companion.chat import llm_client
    from homebox_companion.core import llm_router, llm_utils, persistent_settings
    from server.api import llm_profiles

    vision = import_module("homebox_companion.ai.json_completion")
    primary = ModelProfile(name="nano", model="gpt-5-nano", api_key=SecretStr("isolated"), reasoning_effort="minimal")
    gemma = ModelProfile(
        name="gemma",
        model="openai/@cf/google/gemma-4-26b-a4b-it",
        api_base="https://api.cloudflare.com/client/v4/accounts/" + "a" * 32 + "/ai/v1",
        api_key=SecretStr("other"),
        disable_workers_ai_gemma_thinking=True,
    )
    monkeypatch.setattr(llm_utils, "get_primary_profile", lambda: primary)
    monkeypatch.setattr(llm_router, "get_fallback_profile", lambda: gemma)
    monkeypatch.setattr(llm_profiles, "load_settings", persistent_settings.PersistentSettings)
    sent = []
    fail = False

    def receive(request):
        data = json.loads(request.content)
        sent.append(data)
        if fail and data["model"] == "gpt-5-nano":
            return httpx.Response(
                400, json={"error": {"message": "synthetic failure", "type": "invalid_request_error"}}
            )
        content = "malformed" if len(sent) == 2 else '{"items":[]}'
        return httpx.Response(
            200,
            json={
                "id": "stub",
                "created": 1,
                "object": "chat.completion",
                "model": data["model"],
                "choices": [
                    {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(receive)) as http:
        monkeypatch.setattr(litellm, "aclient_session", http)
        router = llm_router._build_router_from_profiles()
        monkeypatch.setattr(vision, "get_router", lambda: router)
        monkeypatch.setattr(llm_client, "get_router", lambda: router)
        messages = [{"role": "user", "content": "dummy"}]
        await llm_client.LLMClient().complete(messages)
        photo = {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}}
        fmt = {"type": "json_object"}
        assert await vision.json_completion(
            [{"role": "user", "content": [photo]}], response_format=fmt, expected_keys=["items"]
        ) == {"items": []}
        assert "response_format" not in sent[0]
        for body in sent[1:3]:
            assert body["response_format"] == fmt
            assert photo["image_url"]["url"] in json.dumps(body["messages"])
        assert len(sent) == 3 and all(body["reasoning_effort"] == "minimal" for body in sent)
        response = await llm_profiles.test_draft(
            llm_profiles.TestConnectionRequest(
                model=gemma.model, api_base=gemma.api_base, api_key="dummy", disable_workers_ai_gemma_thinking=True
            )
        )
        assert response.success and sent[-1]["chat_template_kwargs"] == {"enable_thinking": False}
        fail = True
        await llm_client.LLMClient().complete(messages)
        assert len(sent) >= 6 and sent[-1]["chat_template_kwargs"] == {"enable_thinking": False}
        assert "reasoning_effort" not in sent[-1]
