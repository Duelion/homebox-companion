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
