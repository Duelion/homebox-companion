"""Dedicated vision logs share chat detail and central redaction policies."""

import importlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from loguru import logger

from homebox_companion.core import llm_logging
from homebox_companion.core import logging as app_logging
from homebox_companion.core.config import Settings
from homebox_companion.core.exceptions import JSONRepairError, LLMServiceError


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "level,opt_in,has_content",
    [
        ("INFO", True, False),
        ("DEBUG", False, False),
        ("TRACE", False, False),
        ("DEBUG", True, True),
        ("TRACE", True, True),
    ],
)
async def test_vision_completion_and_repair_are_logged_without_images(
    monkeypatch, tmp_path, capsys, level, opt_in, has_content
):
    module = importlib.import_module("homebox_companion.ai.json_completion")
    responses = ["broken", '{"items": []}']
    router = SimpleNamespace(
        acompletion=AsyncMock(
            side_effect=[
                SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=value))], usage=None)
                for value in responses
            ]
        )
    )
    monkeypatch.setattr(module, "get_router", lambda: router)
    monkeypatch.setattr(module, "is_rate_limiting_enabled", lambda: False)
    monkeypatch.chdir(tmp_path)
    app_logging.setup_logging(Settings(_env_file=None, log_level=level, log_llm_content=opt_in))
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Identify this"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,IMAGE_SENTINEL"}},
                {"type": "image_url", "image_url": {"url": "https://image.invalid/private"}},
            ],
        }
    ]
    try:
        assert await module.json_completion(messages, expected_keys=["items"], purpose="vision") == {"items": []}
    finally:
        logger.remove()
    folder = tmp_path / "logs"
    general = capsys.readouterr().err + "".join(
        p.read_text(encoding="utf8") for p in folder.glob("homebox_companion*.log")
    )
    assert all(word not in general for word in ("Identify this", "IMAGE_SENTINEL", "broken", "image.invalid"))
    records = [json.loads(line) for line in next(folder.glob("llm_debug*.log")).read_text(encoding="utf8").splitlines()]
    assert all(r["channel"] == "llm" and r["event"] and r["request_id"] for r in records)
    assert [record["interaction"] for record in records] == ["vision_completion", "vision_repair"]
    assert all(("messages" in record["request"]) == has_content for record in records)
    assert all(("content" in record["response"]) == has_content for record in records)
    assert "IMAGE_SENTINEL" not in json.dumps(records)
    assert "image.invalid" not in json.dumps(records)
    assert "IMAGE_SENTINEL" in json.dumps(messages)  # Never mutate the provider request.


@pytest.mark.asyncio
@pytest.mark.parametrize("repair", [False, True])
async def test_vision_failures_log_only_exception_type(monkeypatch, repair):
    module = importlib.import_module("homebox_companion.ai.json_completion")
    failure = RuntimeError("PRIVATE_PROVIDER_CREDENTIAL_SENTINEL")
    responses = [failure]
    if repair:
        responses.insert(
            0, SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="broken"))], usage=None)
        )
    monkeypatch.setattr(module, "get_router", lambda: SimpleNamespace(acompletion=AsyncMock(side_effect=responses)))
    monkeypatch.setattr(module, "is_rate_limiting_enabled", lambda: False)
    records = []
    monkeypatch.setattr(module, "log_interaction", lambda *args, **kwargs: records.append(kwargs))
    with pytest.raises(JSONRepairError if repair else LLMServiceError):
        await module.json_completion([{"role": "user", "content": "test"}], purpose="vision")
    assert records[-1]["error_type"] == "RuntimeError"
    assert records[-1]["interaction"] == ("vision_repair" if repair else "vision_completion")
    assert "PRIVATE_PROVIDER" not in json.dumps(records)


def test_nested_image_data_urls_are_removed_without_mutation():
    entry = {
        "response": {"content": "Image: data:image/png;base64,SECRET_IMAGE== rest"},
        "nested": ["data:image/jpeg;base64,SECOND_PAYLOAD"],
    }
    sanitized = llm_logging._without_images(entry)
    assert "SECRET_IMAGE" not in json.dumps(sanitized)
    assert "SECOND_PAYLOAD" not in json.dumps(sanitized)
    assert sanitized["response"]["content"].endswith(" rest")
    assert "SECRET_IMAGE" in json.dumps(entry)


@pytest.mark.asyncio
async def test_vision_reaches_dedicated_jsonl_sink_with_central_redaction(monkeypatch, tmp_path):
    import io

    from homebox_companion.core import logging as app_logging
    from homebox_companion.core.redaction import register_secrets

    module = importlib.import_module("homebox_companion.ai.json_completion")
    synthetic_secret = "vision-log-synthetic-credential-63819"
    register_secrets(synthetic_secret)
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"items": []}'))], usage=None)
    monkeypatch.setattr(module, "get_router", lambda: SimpleNamespace(acompletion=AsyncMock(return_value=response)))
    monkeypatch.setattr(module, "is_rate_limiting_enabled", lambda: False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(app_logging.sys, "stderr", io.StringIO())
    app_logging.setup_logging(Settings(_env_file=None, log_level="DEBUG", log_llm_content=True))
    try:
        await module.json_completion([{"role": "user", "content": synthetic_secret}], purpose="vision")
    finally:
        logger.remove()
        logger.configure(patcher=None)
    path = next((tmp_path / "logs").glob("llm_debug_*.log"))
    content = path.read_text(encoding="utf-8")
    assert synthetic_secret not in content
    record = json.loads(content)
    assert record["interaction"] == "vision_completion"
    assert "[REDACTED]" in record["request"]["messages"][0]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response_model,hidden_model,expected",
    [
        ("gpt-5.6-luna", "primary", "gpt-5.6-luna"),
        ("", "provider-fallback-model", "provider-fallback-model"),
        (None, None, "primary"),
    ],
)
async def test_vision_logs_provider_model_before_router_alias(monkeypatch, response_model, hidden_model, expected):
    module = importlib.import_module("homebox_companion.ai.json_completion")
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"items": []}'))],
        model=response_model,
        _hidden_params={"model": hidden_model},
    )
    router = SimpleNamespace(acompletion=AsyncMock(return_value=response))
    records = []
    monkeypatch.setattr(module, "log_interaction", lambda *args, **kwargs: records.append(args))
    for interaction in ("vision_completion", "vision_repair"):
        assert await module._logged_completion(router, {"model": "primary", "messages": []}, interaction) is response
    assert [record[3] for record in records] == [expected, expected]


@pytest.mark.asyncio
async def test_diagnostics_cannot_replace_completion_or_provider_failure(monkeypatch, capsys):
    module = importlib.import_module("homebox_companion.ai.json_completion")
    result = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="answer"))])
    provider_error = RuntimeError("provider unavailable")
    router = SimpleNamespace(acompletion=AsyncMock(side_effect=[result, provider_error]))

    def fail(*args, **kwargs):
        raise OSError("PRIVATE_DIAGNOSTIC")

    monkeypatch.setattr(module, "log_interaction", fail)
    kwargs = {"messages": [], "model": "test"}
    assert await module._logged_completion(router, kwargs, "vision_completion") is result
    with pytest.raises(RuntimeError) as failure:
        await module._logged_completion(router, kwargs, "vision_completion")
    assert failure.value is provider_error
    assert "PRIVATE_DIAGNOSTIC" not in capsys.readouterr().err


def test_large_opted_in_content_preserves_summary(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    app_logging.setup_logging(Settings(_env_file=None, log_level="DEBUG", log_llm_content=True))
    try:
        llm_logging.log_interaction([], "PRIVATE" * 15000, 100, "test", interaction="vision_repair")
    finally:
        logger.remove()
    raw = next((tmp_path / "logs").glob("llm_debug_*.log")).read_text(encoding="utf8")
    assert "PRIVATE" not in raw + capsys.readouterr().err
    event = json.loads(raw)
    assert event["content_omitted"] == "size" and event["response"]["content_length"] == 105000


@pytest.mark.asyncio
async def test_chat_and_vision_repairs_respect_content_boundary(tmp_path, monkeypatch, capsys):
    from homebox_companion.ai import chat_completion, llm, vision_completion

    module = importlib.import_module("homebox_companion.ai.json_completion")
    broken_image = '{"image":"data:image/png;base64,' + "A" * 4500 + "PRIVATEIMAGETAIL"
    responses = ["PRIVATE_BAD_CHAT", '{"reply":"PRIVATE_CHAT_REPLY"}', broken_image, '{"items":[]}']
    complete = AsyncMock(
        side_effect=[
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=value))]) for value in responses
        ]
    )
    monkeypatch.setattr(module, "get_router", lambda: SimpleNamespace(acompletion=complete))
    monkeypatch.setattr(module, "is_rate_limiting_enabled", lambda: False)
    monkeypatch.setattr(llm, "_resolve_model_for_capabilities", lambda: "gpt-5-nano")
    monkeypatch.chdir(tmp_path)
    app_logging.setup_logging(Settings(_env_file=None, log_level="TRACE", log_llm_content=True))
    try:
        assert await chat_completion([{"role": "user", "content": "PRIVATE_CHAT_PROMPT"}]) == {
            "reply": "PRIVATE_CHAT_REPLY"
        }
        assert await vision_completion("Detect", "VISION_PROMPT", ["data:image/png;base64,IMAGEINPUT"]) == {"items": []}
    finally:
        logger.remove()
    assert "PRIVATEIMAGETAIL" in complete.await_args_list[-1].kwargs["messages"][-1]["content"]
    folder = tmp_path / "logs"
    logs = capsys.readouterr().err + "".join(p.read_text(encoding="utf8") for p in folder.glob("*.log"))
    assert all(value not in logs for value in ("PRIVATE", "IMAGEINPUT", "A" * 50))
    rows = [json.loads(line) for line in next(folder.glob("llm_debug_*.log")).read_text(encoding="utf8").splitlines()]
    assert [r["interaction"] for r in rows] == ["chat_completion", "chat_repair", "vision_completion", "vision_repair"]
    assert all("messages" not in r["request"] and "content" not in r["response"] for r in rows[:2])
    assert all("VISION_PROMPT" in str(r["request"]) for r in rows[2:])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metadata", [{}, {"usage": {}}, {"usage": {"total_tokens": 7}}, {"usage": SimpleNamespace(prompt_tokens=3)}]
)
async def test_optional_usage_cannot_break_public_completion(monkeypatch, metadata):
    module = importlib.import_module("homebox_companion.ai.json_completion")
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"items":[]}'))], **metadata)
    monkeypatch.setattr(module, "get_router", lambda: SimpleNamespace(acompletion=AsyncMock(return_value=response)))
    monkeypatch.setattr(module, "is_rate_limiting_enabled", lambda: False)
    events = []
    monkeypatch.setattr(app_logging, "emit_event", lambda *args, **kwargs: events.append(args[2]))
    assert await module.json_completion([{"role": "user", "content": "PRIVATE"}]) == {"items": []}
    assert len(events) == 1 and "PRIVATE" not in str(events)
    if metadata.get("usage") == {"total_tokens": 7}:
        assert events[0]["total_tokens"] == 7
