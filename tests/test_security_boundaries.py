"""Regression contracts for local-resource authorization and LLM credentials."""

from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from pydantic import SecretStr

from homebox_companion.core import config, field_preferences, llm_utils, persistent_settings
from homebox_companion.core.config import Settings
from homebox_companion.core.persistent_settings import (
    CustomFieldDefinition,
    ModelProfile,
    PersistentSettings,
    ProfileStatus,
)
from homebox_companion.homebox.client import HomeboxClient
from server.api import custom_fields, llm_profiles, logs
from server.app import create_app


def test_fresh_install_cannot_dispatch_to_openai_without_credentials(monkeypatch):
    from fastapi import HTTPException

    from homebox_companion.core import llm_router
    from server.dependencies import require_llm_configured

    monkeypatch.setattr(
        config,
        "settings",
        Settings(_env_file=None, llm_api_key="", openai_api_key="", llm_api_base=None, llm_model="gpt-5.6-luna"),
    )
    profile = persistent_settings.bootstrap_from_env().llm_profiles[0]
    monkeypatch.setattr(llm_utils, "get_primary_profile", lambda: profile)
    with pytest.raises(HTTPException, match="LLM API key not configured"):
        require_llm_configured()
    with pytest.raises(ValueError, match="LLM API key not configured"):
        llm_router._build_router_from_profiles()
    profile.api_base = "http://localhost:11434/v1"
    assert require_llm_configured() == llm_profiles.KEYLESS


@asynccontextmanager
async def security_client(*, user_id="member", upstream_status=200, api_key=None):
    settings = Settings(
        _env_file=None,
        homebox_api_key=api_key,
    )
    app = create_app(settings)
    requests = []

    def upstream(request):
        requests.append(request)
        assert request.url.path == "/api/v1/users/self"
        return httpx.Response(upstream_status, json={"id": user_id})

    async with HomeboxClient(
        base_url="http://homebox.test/api/v1", transport=httpx.MockTransport(upstream), allow_cookies=False
    ) as homebox:
        app.state.homebox_client = homebox
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://companion.test",
            headers={"Authorization": "Bearer test-session", "X-Companion-Request": "1"},
        ) as client:
            yield client, app, requests


@pytest.mark.asyncio
async def test_qr_resolution_requires_verified_session(monkeypatch):
    from server.api import qr

    lookup = AsyncMock(side_effect=AssertionError("Unexpected DNS lookup"))
    monkeypatch.setattr(qr, "_addresses", lookup)
    async with security_client(upstream_status=401) as (client, _, _):
        response = await client.post("/api/qr/resolve", json={"url": "https://short.test/x"})
    assert response.status_code == 401
    lookup.assert_not_called()


@pytest.fixture
def profile_store(monkeypatch):
    store = PersistentSettings(
        llm_profiles=[
            ModelProfile(
                name="primary",
                model="gpt-5.6-luna",
                api_key=SecretStr("synthetic-saved-key"),
                api_base="https://provider.test/v1",
                status=ProfileStatus.PRIMARY,
            )
        ]
    )
    save = Mock()
    completion = AsyncMock(return_value=SimpleNamespace(model="gpt-5.6-luna"))
    monkeypatch.setattr(llm_profiles, "load_settings", lambda: store)
    monkeypatch.setattr(llm_profiles, "clear_settings_cache", lambda: None)
    monkeypatch.setattr(persistent_settings, "save_settings", save)
    monkeypatch.setattr(persistent_settings, "load_settings", lambda: store)
    monkeypatch.setattr(persistent_settings, "get_settings", lambda: store)
    monkeypatch.setattr(llm_profiles.litellm, "acompletion", completion)
    return store, save, completion


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/api/llm/profiles",
        "/api/logs",
        "/api/logs/download",
        "/api/logs/llm-debug",
        "/api/logs/llm-debug/download",
        "/api/settings/field-preferences",
        "/api/settings/custom-fields",
    ],
)
async def test_invalid_token_cannot_access_local_resources(path, profile_store):
    async with security_client(upstream_status=401) as (client, app, requests):
        # A prior successful bootstrap must not authorize a revoked token.
        digest = hashlib.sha256(b"test-session").hexdigest()
        app.state.homebox_identities[digest] = ("member", "group")
        response = await client.get(path)
    assert response.status_code == 401
    assert len(requests) == 1
    profile_store[1].assert_not_called()
    profile_store[2].assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", [None, SecretStr("hb_synthetic-configured")])
@pytest.mark.parametrize(
    ("method", "path", "body", "status"),
    [
        ("GET", "/api/llm/profiles", None, 200),
        ("POST", "/api/llm/profiles", {"name": "new", "model": "gpt-5.6-luna"}, 201),
        ("GET", "/api/logs", None, 200),
        ("GET", "/api/logs/download", None, 200),
        ("GET", "/api/logs/llm-debug", None, 200),
        ("GET", "/api/logs/llm-debug/download", None, 200),
        ("POST", "/api/llm/profiles/primary/test", {}, 200),
        ("POST", "/api/llm/profiles/primary/activate", None, 200),
        ("PUT", "/api/llm/profiles/primary", {"model": "gpt-5-nano"}, 200),
        ("DELETE", "/api/llm/profiles/primary", None, 204),
        ("PUT", "/api/settings/field-preferences", {}, 200),
        ("DELETE", "/api/settings/field-preferences", None, 200),
        ("PUT", "/api/settings/custom-fields", [], 200),
        ("DELETE", "/api/settings/custom-fields/example", None, 200),
    ],
)
async def test_authenticated_user_can_manage_shared_resources(
    method, path, body, status, api_key, profile_store, monkeypatch, tmp_path
):
    store, _, _ = profile_store
    store.custom_fields = [CustomFieldDefinition(name="example", ai_instruction="Example field")]
    monkeypatch.setattr(custom_fields, "get_settings", lambda: store)
    monkeypatch.setattr(field_preferences, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(field_preferences, "PREFERENCES_FILE", tmp_path / "field_preferences.json")
    monkeypatch.setattr(logs.app_logging, "LOG_DIR", tmp_path)
    (tmp_path / "homebox_companion_2026-09-20.log").write_bytes(b"Test log\n")
    (tmp_path / "llm_debug_2026-09-20.log").write_bytes(b"Test LLM log\n")
    async with security_client(api_key=api_key) as (client, _, requests):
        response = await client.request(method, path, json=body)
    assert response.status_code == status, response.text
    assert len(requests) == 1
    if path.startswith("/api/logs"):
        expected = b"Test LLM log\n" if "/llm-debug" in path else b"Test log\n"
        prefix = "llm_debug" if "/llm-debug" in path else "homebox_companion"
        filename = f"{prefix}_2026-09-20.log"
        if path.endswith("/download"):
            assert response.content == expected
            assert filename in response.headers["content-disposition"]
        else:
            assert response.json() == {
                "logs": expected.decode(),
                "filename": filename,
                "total_lines": 1,
                "truncated": False,
            }
        assert (tmp_path / filename).read_bytes() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", [None, SecretStr("hb_synthetic-configured")])
async def test_authenticated_user_can_list_profiles_without_exposing_secrets(profile_store, api_key):
    async with security_client(api_key=api_key) as (client, _, requests):
        response = await client.get("/api/llm/profiles")
    assert response.status_code == 200
    assert "synthetic-saved-key" not in response.text
    expected = "Bearer hb_synthetic-configured" if api_key else "Bearer test-session"
    assert requests[0].headers["Authorization"] == expected


@pytest.mark.asyncio
async def test_configured_key_must_still_be_valid_for_settings_routes(profile_store):
    async with security_client(api_key=SecretStr("hb_synthetic"), upstream_status=401) as (client, _, _):
        response = await client.get("/api/llm/profiles")
    assert response.status_code == 502
    assert response.json()["code"] == "HOMEBOX_API_KEY_REJECTED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"api_base": "https://different.test/v1"},
        {"api_base": "https://provider.test/another-path"},
        {"model": "anthropic/claude-sonnet-4-20250514"},
    ],
)
@pytest.mark.parametrize("test_connection", [False, True])
async def test_destination_changes_block_saved_key(overrides, test_connection, profile_store):
    store, save, completion = profile_store
    async with security_client() as (client, _, _):
        method = "POST" if test_connection else "PUT"
        path = "/api/llm/profiles/primary" + ("/test" if test_connection else "")
        response = await client.request(method, path, json=overrides)
    assert response.status_code == 400
    save.assert_not_called()
    completion.assert_not_called()


@pytest.mark.asyncio
async def test_same_provider_model_change_can_use_saved_key(profile_store):
    async with security_client() as (client, _, _):
        response = await client.post("/api/llm/profiles/primary/test", json={"model": "gpt-5-nano"})
    assert response.status_code == 200
    assert profile_store[2].call_args.kwargs["api_key"] == "synthetic-saved-key"


@pytest.mark.asyncio
async def test_explicit_key_is_used_for_new_destination(profile_store):
    async with security_client() as (client, _, _):
        response = await client.post(
            "/api/llm/profiles/primary/test",
            json={
                "api_base": "https://different.test/v1",
                "api_key": "synthetic-new-key",
            },
        )
    assert response.status_code == 200
    assert profile_store[2].call_args.kwargs["api_key"] == "synthetic-new-key"


def test_primary_rejects_environment_key_for_different_destination(monkeypatch):
    monkeypatch.setattr(
        config,
        "settings",
        Settings(
            _env_file=None,
            llm_model="gpt-5.6-luna",
            llm_api_key="synthetic-env-key",
            llm_api_base="https://provider.test/v1",
        ),
    )
    monkeypatch.setattr(
        llm_utils,
        "get_primary_profile",
        lambda: ModelProfile(
            name="new",
            model="gpt-5.6-luna",
            api_base="https://different.test/v1",
        ),
    )
    with pytest.raises(ValueError):
        llm_utils.resolve_llm_credentials()


def test_fallback_rejects_primary_key_for_different_destination(monkeypatch):
    from homebox_companion.core import llm_router

    monkeypatch.setattr(
        llm_utils,
        "resolve_llm_credentials",
        lambda: llm_utils.LLMCredentials(
            model="gpt-5.6-luna",
            api_key="synthetic-primary-key",
            api_base="https://provider.test/v1",
        ),
    )
    monkeypatch.setattr(
        llm_router,
        "get_fallback_profile",
        lambda: ModelProfile(
            name="fallback",
            model="gpt-5-nano",
            api_base="https://different.test/v1",
        ),
    )
    router = Mock()
    monkeypatch.setattr(llm_router, "Router", router)
    llm_router._build_router_from_profiles()
    params = router.call_args.kwargs
    assert params["fallbacks"] == []
    assert [m["model_name"] for m in params["model_list"]] == ["primary"]
    assert params["model_list"][0]["litellm_params"]["api_base"] == "https://provider.test/v1"


@pytest.mark.asyncio
async def test_blocked_fallback_is_flagged_until_repaired(profile_store):
    profile_store[0].llm_profiles.append(
        ModelProfile(
            name="backup", model="gpt-5-nano", api_base="https://different.test/v1", status=ProfileStatus.FALLBACK
        )
    )
    async with security_client() as (client, _, _):
        listed = (await client.get("/api/llm/profiles")).json()["profiles"]
        assert not listed[0]["fallback_unavailable"] and listed[1]["fallback_unavailable"]
        saved = await client.put("/api/llm/profiles/backup", json={"api_key": "synthetic-backup-key"})
        assert saved.status_code == 200 and not saved.json()["fallback_unavailable"]


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["api_key", "model", "api_base"])
@pytest.mark.parametrize("operation", ["create", "update", "test"])
async def test_profile_requests_reject_environment_references(field, operation, profile_store):
    body = {field: "os.environ/HBC_SYNTHETIC_KEY"}
    if operation == "create":
        body = {"name": "new", "model": "gpt-5.6-luna", **body}
    path = "/api/llm/profiles" + ("" if operation == "create" else "/primary")
    if operation == "test":
        path += "/test"
    async with security_client() as (client, _, _):
        response = await client.request("PUT" if operation == "update" else "POST", path, json=body)
    assert response.status_code == 400
    profile_store[1].assert_not_called()
    profile_store[2].assert_not_called()


@pytest.mark.asyncio
async def test_keyless_profile_can_change_endpoint_and_test_without_key(profile_store):
    profile_store[0].llm_profiles[0].api_key = None
    profile_store[0].llm_profiles[0].key_cleared = True
    async with security_client() as (client, _, _):
        update = await client.put("/api/llm/profiles/primary", json={"api_base": "http://localhost:11434/v1"})
        response = await client.post("/api/llm/profiles/primary/test", json={})
    assert update.status_code == 200
    assert response.status_code == 200
    assert profile_store[2].call_args.kwargs["api_key"] == "hbc-no-api-key"
    assert profile_store[2].call_args.kwargs["api_base"] == "http://localhost:11434/v1"


@pytest.mark.asyncio
async def test_approved_reuse_needs_confirmation_and_is_rechecked(profile_store, monkeypatch):
    target = "https://approved.test/v1"
    monkeypatch.setattr(config.settings, "llm_trusted_endpoints", target)
    async with security_client() as (client, _, _):
        path = "/api/llm/profiles/primary/test"
        draft = {"api_base": target}
        assert (await client.post(path, json=draft)).status_code == 409
        draft["reuse_from"] = llm_profiles.destination("gpt-5.6-luna", "https://provider.test/v1")
        assert (await client.post(path, json=draft)).status_code == 200
        assert profile_store[2].call_args.kwargs["api_key"] == "synthetic-saved-key"
        assert profile_store[0].llm_profiles[0].api_base == "https://provider.test/v1"
        monkeypatch.setattr(config.settings, "llm_trusted_endpoints", "")
        assert (await client.post(path, json=draft)).status_code == 400
        assert profile_store[2].await_count == 1


@pytest.mark.asyncio
async def test_implicit_provider_cannot_override_cleared_credentials(profile_store, monkeypatch):
    from homebox_companion.core import llm_router

    monkeypatch.setenv("GROQ_API_KEY", "dummy-ambient")
    body = {"model": "gpt-5-nano", "api_base": "https://api.groq.com/openai/v1", "api_key": ""}
    async with security_client() as (client, _, _):
        for path in ("/api/llm/test-draft", "/api/llm/profiles/primary/test"):
            assert (await client.post(path, json=body)).status_code == 400
    profile_store[2].assert_not_called()
    profile = ModelProfile(name="unsafe", model=body["model"], api_base=body["api_base"], key_cleared=True)
    with pytest.raises(ValueError):
        llm_router._profile_to_params(profile)
    with pytest.raises(ValueError):
        llm_profiles.credentials(profile)


@pytest.mark.asyncio
async def test_new_profile_reuse_matches_draft_and_can_resume_inheritance(profile_store, monkeypatch):
    base = "https://provider.test/v1"
    target = "https://approved.test/v1"
    model = "gpt-5-nano"
    origin = llm_profiles.destination(model, base)
    monkeypatch.setattr(llm_profiles, "environment", lambda: ("dummy", origin))
    monkeypatch.setattr(config.settings, "llm_trusted_endpoints", target)
    async with security_client() as (client, _, _):
        path = "/api/llm/test-draft"
        draft = {"model": model, "api_base": base}
        assert (await client.post(path, json=draft)).status_code == 200
        draft["api_base"] = target
        assert (await client.post(path, json=draft)).status_code == 409
        assert (await client.post("/api/llm/profiles", json=dict(draft, name="new"))).status_code == 409
        draft["reuse_from"] = origin
        assert (await client.post(path, json=draft)).status_code == 200
        assert (await client.post("/api/llm/profiles", json=dict(draft, name="new"))).status_code == 201
        assert (await client.put("/api/llm/profiles/primary", json={"inherit_key": True})).status_code == 200

        saved = profile_store[0].llm_profiles[0]
        assert saved.api_key is None and not saved.key_cleared
        assert (await client.post("/api/llm/profiles/primary/test", json={})).status_code == 200
        assert profile_store[2].call_args.kwargs["api_key"] == "dummy"
        conflict = dict(draft, inherit_key=True, api_key="explicit")
        assert (await client.post(path, json=conflict)).status_code == 400
        assert (await client.post("/api/llm/profiles", json=dict(conflict, name="another"))).status_code == 400
        assert (
            llm_profiles.credentials(ModelProfile(name="fallback", model=model), llm_profiles.KEYLESS, origin)[0]
            == llm_profiles.KEYLESS
        )


@pytest.mark.asyncio
async def test_role_change_confirms_new_inherited_origin(profile_store, monkeypatch):
    base = "https://alternate.test/v1"
    monkeypatch.setattr(config.settings, "llm_trusted_endpoints", base)
    candidate = ModelProfile(name="inactive", model="gpt-5-nano", api_base=base)
    profile_store[0].llm_profiles.append(candidate)
    path = "/api/llm/profiles/inactive"
    draft = {"status": "fallback"}
    async with security_client() as (client, _, _):
        assert (await client.post(path + "/test", json=draft)).status_code == 409
        assert (await client.put(path, json=draft)).status_code == 409
        profile_store[1].assert_not_called()
        profile_store[2].assert_not_called()

        draft["reuse_from"] = llm_profiles.destination("gpt-5-nano", "https://provider.test/v1")
        assert (await client.put(path, json=draft)).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["activate", "delete", "replace"])
async def test_indirect_role_changes_do_not_silently_rebind_keys(profile_store, monkeypatch, action):
    base = "https://provider.test/v1"
    env = "https://alternate.test/v1"
    monkeypatch.setattr(
        config,
        "settings",
        Settings(
            _env_file=None,
            llm_model="gpt-5-nano",
            llm_api_base=env,
            llm_api_key="dummy-env",
            llm_trusted_endpoints=base,
        ),
    )
    store, save, completion = profile_store
    store.llm_profiles.append(
        ModelProfile(name="backup", model="gpt-5-nano", api_base=base, status=ProfileStatus.FALLBACK)
    )
    monkeypatch.setattr(persistent_settings, "load_settings", lambda: store.model_copy(deep=True))
    path = "/api/llm/profiles/"
    async with security_client() as (client, _, _):
        if action == "activate":
            response = await client.post(path + "backup/activate")
        elif action == "delete":
            response = await client.delete(path + "primary")
        else:
            response = await client.put(path + "primary", json={"api_base": env, "api_key": "fresh"})
        assert response.status_code == 409
        save.assert_not_called()
        completion.assert_not_called()
        confirmed = await client.put(
            path + "backup", json={"status": "primary", "reuse_from": llm_profiles.destination("gpt-5-nano", env)}
        )
        assert confirmed.status_code == 200
        save.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["", "fresh-test"])
async def test_invalid_legacy_root_repair_requires_key_decision(profile_store, replacement):
    store, save, _ = profile_store
    store.llm_profiles.append(
        ModelProfile(
            name="old", model="gpt-5-nano", api_key=SecretStr("old-test"), api_base="https://proxy.test/?sensitive=1"
        )
    )
    path = "/api/llm/profiles"
    async with security_client() as (client, _, _):
        listing = await client.get(path)
        assert listing.status_code == 200 and "sensitive" not in listing.text
        good, old = listing.json()["profiles"]
        assert not good["invalid_destination"] and old["invalid_destination"]
        draft = {"api_base": "https://proxy.test/v1"}
        assert (await client.put(path + "/old", json=draft)).status_code == 400
        save.assert_not_called()
        repaired = await client.put(path + "/old", json={**draft, "api_key": replacement})
        assert repaired.status_code == 200 and not repaired.json()["invalid_destination"]
        assert repaired.json()["key_cleared"] is (not replacement)


@pytest.mark.asyncio
async def test_advanced_effort_survives_switch_to_model_without_old_selector(profile_store):
    profile_store[0].llm_profiles[0].reasoning_effort = "none"
    draft = {"model": "gpt-5-nano", "advanced_json": '{"reasoning_effort":"minimal"}'}
    path = "/api/llm/profiles"
    async with security_client() as (client, _, _):
        preview = await client.post("/api/llm/capabilities", json={**draft, "reasoning_effort": "none"})
        assert preview.json()["preview"]["reasoning_effort"] == "minimal"
        saved = await client.put(path + "/primary", json=draft)
        assert saved.status_code == 200
        listed = (await client.get(path)).json()["profiles"][0]
        assert listed == saved.json() and not listed["invalid_options"]
        assert listed["reasoning_effort"] is None and listed["advanced"] == {"reasoning_effort": "minimal"}
        edited = await client.put(path + "/primary", json={"new_name": "updated"})
        assert edited.json()["advanced"] == listed["advanced"]


@pytest.mark.asyncio
async def test_repair_invalid_primary_and_fallback_in_stages(profile_store):
    store, _, completion = profile_store
    store.llm_profiles[0].api_base = "https://old.test/?invalid=1"
    store.llm_profiles.append(
        ModelProfile(
            name="backup", model="gpt-5-nano", api_base="https://old.test/?invalid=2", status=ProfileStatus.FALLBACK
        )
    )
    path = "/api/llm/profiles/"
    async with security_client() as (client, _, _):
        repair = {"api_base": "https://new.test/v1", "api_key": "replacement"}
        assert (await client.put(path + "primary", json=repair)).status_code == 200
        assert (await client.post(path + "backup/test", json={})).status_code == 400
        completion.assert_not_called()
        assert (await client.put(path + "backup", json=repair)).status_code == 200
        assert all(not p["invalid_destination"] for p in (await client.get(path[:-1])).json()["profiles"])


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["fresh-key", ""])
async def test_independent_profile_ignores_unused_invalid_environment(profile_store, monkeypatch, replacement):
    store, _, completion = profile_store
    monkeypatch.setattr(config.settings, "llm_api_base", "https://legacy.test/?version=1")
    monkeypatch.setattr(llm_utils, "get_primary_profile", lambda: store.llm_profiles[0])
    path = "/api/llm/profiles/primary"
    async with security_client() as (client, _, _):
        assert (await client.put(path, json={"api_key": replacement})).status_code == 200
        assert (await client.post(path + "/test", json={})).status_code == 200
        resolved = llm_utils.resolve_llm_credentials()
        assert resolved.api_key == completion.call_args.kwargs["api_key"] == (replacement or llm_profiles.KEYLESS)
        assert (await client.put(path, json={"inherit_key": True})).status_code == 400


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["key", "options"])
@pytest.mark.parametrize("first,second", [("primary", "backup"), ("backup", "primary")])
async def test_repair_two_blocked_profiles_without_enabling_the_other(profile_store, problem, first, second):
    store, _, completion = profile_store
    store.llm_profiles.append(ModelProfile(name="backup", model="gpt-5-nano", status=ProfileStatus.FALLBACK))
    for profile in store.llm_profiles:
        profile.model = "gpt-5-nano"
        profile.api_key = SecretStr("invalid " if problem == "key" else "saved")
        if problem == "options":
            profile.reasoning_effort = "none"
    path = "/api/llm/profiles/"
    repair = {"api_key": "replacement", "reasoning_effort": ""}
    async with security_client() as (client, _, _):
        assert (await client.put(path + first, json=repair)).status_code == 200
        assert (await client.post(path + second + "/test", json={})).status_code == 400
        completion.assert_not_called()
        assert (await client.put(path + second, json=repair)).status_code == 200
        assert (await client.post(path + second + "/test", json={})).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_first", [False, True])
async def test_openai_default_and_explicit_root_reuse_the_same_key(profile_store, monkeypatch, explicit_first):
    for variable in ("OPENAI_BASE_URL", "OPENAI_API_BASE"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr(llm_profiles.litellm, "api_base", None)
    root = "https://api.openai.com:443/v1/"
    primary = profile_store[0].llm_profiles[0]
    primary.api_base = root if explicit_first else None
    draft = {"api_base": "" if explicit_first else root}
    async with security_client() as (client, _, _):
        path = "/api/llm/profiles/primary"
        assert (await client.post(path + "/test", json=draft)).status_code == 200
        assert profile_store[2].call_args.kwargs["api_key"] == "synthetic-saved-key"
        assert (await client.put(path, json=draft)).status_code == 200
        assert (await client.put(path, json={"api_base": root + "other"})).status_code == 400


@pytest.mark.parametrize("override", [None, "OPENAI_BASE_URL", "OPENAI_API_BASE", "global"])
def test_openai_inheritance_respects_litellm_overrides(monkeypatch, override):
    for variable in ("OPENAI_BASE_URL", "OPENAI_API_BASE"):
        monkeypatch.delenv(variable, raising=False)
    proxy = "https://proxy.test/v1"
    monkeypatch.setattr(llm_profiles.litellm, "api_base", proxy if override == "global" else None)
    if override and override != "global":
        monkeypatch.setenv(override, proxy)
    model = "gpt-5-nano"
    profile = ModelProfile(name="explicit", model=model, api_base="https://api.openai.com/v1")
    origin = llm_profiles.destination(model, None)
    if override:
        with pytest.raises(ValueError, match="new API key"):
            llm_profiles.credentials(profile, "dummy", origin)
    else:
        assert llm_profiles.credentials(profile, "dummy", origin)[0] == "dummy"


@pytest.mark.asyncio
async def test_query_string_reports_actionable_error_without_echoing_input(profile_store):
    draft = {"model": "gpt-5-nano", "api_base": "https://proxy.test/v1?route=private-example"}
    async with security_client() as (client, _, _):
        for method, path in [("POST", "capabilities"), ("POST", "test-draft"), ("PUT", "profiles/primary")]:
            response = await client.request(method, "/api/llm/" + path, json=draft)
            assert response.status_code == 400
            assert "query" in response.json()["detail"] and "private-example" not in response.text
    profile_store[1].assert_not_called()
    profile_store[2].assert_not_called()
