"""Optional browser -> Companion -> Homebox smoke; see tests/README.md."""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from conftest import HomeboxTestAccount, _find_free_port, homebox_at_least

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def local_provider(label=None):
    """Replace only the provider's HTTP boundary, leaving LiteLLM and tools real."""
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((body, self.headers.get("Authorization")))
            if label == "source" and "Check failover" in json.dumps(body):
                self.send_error(503)
                return
            if self.path == "/v1/responses" and label:
                self.respond_stream(label)
                return
            assert self.path == "/v1/chat/completions"
            assert body["stream"] is True
            assert any(tool["function"]["name"] == "list_locations" for tool in body["tools"])
            results = [message for message in body["messages"] if message["role"] == "tool"]
            if label:
                delta = {"content": f"Reply from {label}"}
                finish_reason = "stop"
            elif results:
                result = json.loads(results[-1]["content"])
                assert result["success"] is True
                assert any(location["name"] == "Smoke storage" for location in result["data"]["rows"])
                delta = {"content": "Your inventory includes Smoke storage."}
                finish_reason = "stop"
            else:
                delta = {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_smoke_locations",
                            "type": "function",
                            "function": {"name": "list_locations", "arguments": "{}"},
                        }
                    ]
                }
                finish_reason = "tool_calls"
            chunks = [
                {
                    "id": "chatcmpl-smoke",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "gpt-5.6-luna",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                },
                {
                    "id": "chatcmpl-smoke",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": "gpt-5.6-luna",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason}],
                },
            ]
            content = ("".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n").encode()
            self.send_stream(content)

        def respond_stream(self, label):
            # LiteLLM uses Responses for model-specific options such as verbosity.
            text = f"Reply from {label}"
            message = {
                "id": "msg_mock",
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
            response = {
                "id": "resp_mock",
                "object": "response",
                "created_at": 1,
                "model": "gpt-5.6-luna",
                "status": "completed",
                "output": [message],
                "usage": {"input_tokens": 2, "output_tokens": 2, "total_tokens": 4},
            }
            events = [
                {"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
                {
                    "type": "response.output_text.delta",
                    "item_id": "msg_mock",
                    "output_index": 0,
                    "content_index": 0,
                    "delta": text,
                },
                {"type": "response.completed", "response": response},
            ]
            self.send_stream(
                "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
            )

        def send_stream(self, content):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.fixture
def chat_provider():
    with local_provider() as provider:
        yield provider


def run_browser(
    account,
    homebox_key,
    tmp_path,
    *,
    specs,
    base,
    provider_key="smoke-only-no-provider-call",
    trusted="",
    browser_settings=None,
    tag_id=None,
):
    """Run only the selected specs with isolated Companion settings and no provider secrets in Node."""
    node = shutil.which("node")
    cli = ROOT / "frontend/node_modules/@playwright/test/cli.js"
    build = ROOT / "frontend/build"
    assert node and cli.is_file(), "Install frontend dependencies and Node; see tests/README.md"
    assert (build / "index.html").is_file(), "Build the frontend before running the smoke test"
    port = _find_free_port()
    url = f"http://127.0.0.1:{port}"
    # Keep personal configuration and provider credentials out of the child process.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("HBC_", "OPENAI_", "ANTHROPIC_", "TEST_", "LITELLM_", "AZURE_"))
    }
    browser_env = {**env, "HBC_SMOKE_URL": url, **(browser_settings or {})}
    env.update(
        HBC_HOMEBOX_URL=account.server.base_url,
        HBC_HOMEBOX_API_KEY=homebox_key,
        HBC_LLM_API_KEY=provider_key,
        HBC_LLM_MODEL="gpt-5.6-luna",
        HBC_LLM_API_BASE=base,
        HBC_LLM_TRUSTED_ENDPOINTS=trusted,
        HBC_DISABLE_UPDATE_CHECK="true",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / "src")]),
    )
    # Only dummy providers may write diagnostics into uploaded CI artifacts.
    logs = tmp_path if browser_env.get("HBC_LIVE_AI_CHAT") else ROOT / "frontend/test-results"
    log_path = logs / f"{Path(specs[0]).stem}-server.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), str(port), str(build)],
            cwd=tmp_path,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 40
            with httpx.Client(trust_env=False, timeout=2) as probe:
                while time.monotonic() < deadline:
                    assert process.poll() is None, f"Companion exited; see {log_path}"
                    try:
                        if probe.get(f"{url}/api/version").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    time.sleep(0.2)
                else:
                    pytest.fail(f"Companion did not become ready; see {log_path}")
            if tag_id:
                with httpx.Client(
                    base_url=url, headers={"X-Companion-Request": "1"}, trust_env=False, timeout=15
                ) as companion:
                    preferences = companion.put("/api/settings/field-preferences", json={"default_tag_id": tag_id})
                    preferences.raise_for_status()
                    fields = companion.put(
                        "/api/settings/custom-fields",
                        json=[{"name": "Smoke Material", "ai_instruction": "Identify material"}],
                    )
                    fields.raise_for_status()
            result = subprocess.run(
                [node, str(cli), "test", "--config=tests/fullstack/playwright.config.ts", *specs],
                cwd=ROOT / "frontend",
                env=browser_env,
                timeout=360,
                check=False,
            )
            assert result.returncode == 0, f"Browser smoke failed; see frontend/test-results and {log_path}"
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def test_reviewed_photo_reaches_homebox(
    homebox_test_account: HomeboxTestAccount, homebox_key_factory, chat_provider, tmp_path
):
    """Drive the real UI, then verify persisted data with an independent control credential."""
    account = homebox_test_account
    headers = {"Authorization": f"Bearer {account.control_token}"}
    with httpx.Client(base_url=account.api_url + "/", headers=headers, trust_env=False, timeout=15) as control:
        types = control.get("entity-types")
        types.raise_for_status()
        location_type = next(row["id"] for row in types.json() if row["isLocation"])
        location = control.post("entities", json={"name": "Smoke storage", "entityTypeId": location_type})
        location.raise_for_status()
        location_id = location.json()["id"]
        tag = control.post("tags", json={"name": "Smoke verified", "description": "", "color": "#336699"})
        tag.raise_for_status()
        tag_id = tag.json()["id"]
        run_browser(
            account,
            homebox_key_factory().token,
            tmp_path,
            specs=["chat.spec.ts", "scan.spec.ts"],
            base=chat_provider[0],
            tag_id=tag_id,
        )
        assert len(chat_provider[1]) == 2, "Chat must complete the provider/tool/provider round trip"
        listing = control.get("entities", params={"isLocation": "false", "parentIds": location_id})
        listing.raise_for_status()
        items = listing.json()["items"]
        assert len(items) == 1, "Expected one saved item in the isolated location"
        response = control.get(f"entities/{items[0]['id']}")
        response.raise_for_status()
        item = response.json()
        assert item["name"] == "Smoke desk lamp recovered"
        assert item["quantity"] == 7
        assert item["description"] == "Recovered description — verified"
        assert item["manufacturer"] == "Smoke Manufacturing"
        assert item["modelNumber"] == "Smoke Model"
        assert item["serialNumber"] == "Smoke Serial"
        assert float(item["purchasePrice"]) == 12.34
        assert item["purchaseFrom"] == "Smoke Shop"
        assert item["notes"] == "Recovered notes — 日本語"
        assert item["assetId"] == "032-001"
        assert {row["id"] for row in item["tags"]} == {tag_id}
        assert any(
            field["name"] == "Smoke Material" and field["textValue"] == "Steel — verified" for field in item["fields"]
        )
        assert item["parent"]["id"] == location_id
        assert len(item["attachments"]) == 2, "Both views must survive correction and draft recovery"
        photos = []
        for attachment in item["attachments"]:
            response = control.get(f"entities/{item['id']}/attachments/{attachment['id']}")
            response.raise_for_status()
            assert response.content and response.headers["content-type"].startswith("image/")
            photos.append(response.content)
        assert photos[0] != photos[1], "The second view must not be a duplicate of the primary"


@pytest.mark.skipif(os.getenv("TEST_LIVE_CHAT") != "1", reason="Set TEST_LIVE_CHAT=1 to opt into live AI browser tests")
def test_live_ai_chat_browser(homebox_version, openai_api_key, homebox_test_account, homebox_key_factory, tmp_path):
    """Use live OpenAI with synthetic data and a disposable Homebox account."""
    from homebox_companion.homebox.relationships import item_update_payload

    if not homebox_at_least(homebox_version, "0.27.0"):
        pytest.skip("Physical location overrides require Homebox 0.27")
    account = homebox_test_account
    headers = {"Authorization": f"Bearer {account.control_token}"}
    with httpx.Client(base_url=account.api_url + "/", headers=headers, trust_env=False, timeout=15) as control:
        types = control.get("entity-types").raise_for_status().json()

        def create(name, parent=None):
            kind = next(row["id"] for row in types if bool(row["isLocation"]) == (parent is None))
            data = {"name": name, "entityTypeId": kind}
            if parent:
                data["parentId"] = parent
            return control.post("entities", json=data).raise_for_status().json()["id"]

        def read_item(item_id):
            return control.get(f"entities/{item_id}").raise_for_status().json()

        shelf = create("Listening Room")
        garage = create("Workshop Annex")
        toolbox = create("Copper Toolbox", shelf)
        driver = create("Cobalt Screwdriver", toolbox)
        # Homebox can initialize new entities with zero units. Seed both counts explicitly.
        for item_id in (toolbox, driver):
            payload = item_update_payload(read_item(item_id))
            payload.update(quantity=1)
            control.put(f"entities/{item_id}", json=payload).raise_for_status()
            assert read_item(item_id)["quantity"] == 1
        tag = (
            control.post("tags", json={"name": "Vinyl Records", "description": "", "color": "#336699"})
            .raise_for_status()
            .json()["id"]
        )
        for name, price, qty in [
            ("Amber Skyline", 0, 5),
            ("Indigo Tide", 0, 1),
            ("Quartz Echo", 14, 2),
            ("Silver Dunes", 32, 1),
        ]:
            row = create(name, shelf)
            payload = item_update_payload(read_item(row))
            payload.update(tagIds=[tag], purchasePrice=price, quantity=qty)
            control.put(f"entities/{row}", json=payload).raise_for_status()

        assert read_item(driver)["parent"]["id"] == toolbox
        run_browser(
            account,
            homebox_key_factory().token,
            tmp_path,
            specs=["live-ai.spec.ts"],
            provider_key=openai_api_key,
            base="https://api.openai.com/v1",
            browser_settings={
                "HBC_LIVE_AI_CHAT": "1",
                "HBC_TEST_ITEM": driver,
                "HBC_TEST_GARAGE": garage,
                "HBC_TEST_ITEM_URL": f"{account.api_url}/entities/{driver}",
                "HBC_TEST_CONTROL": account.control_token,
            },
        )
        saved = read_item(driver)
        assert saved["parent"]["id"] == toolbox
        assert saved["locationId"] == garage
        assert saved["name"] == "Cobalt Screwdriver"


@pytest.mark.parametrize("browser", ["chromium", "webkit"])
def test_advanced_profile_validation(homebox_test_account, homebox_key_factory, tmp_path, browser):
    """Exercise the real profile validator with an isolated profile and no provider calls."""
    with local_provider() as (source, requests):
        run_browser(
            homebox_test_account,
            homebox_key_factory().token,
            tmp_path,
            specs=["advanced.spec.ts"],
            base=source,
            browser_settings={"HBC_TEST_BROWSER": browser},
        )
        assert not requests


def test_chat_profile_routing(homebox_test_account, homebox_key_factory, tmp_path):
    """Inspect the real provider wire requests without exposing any personal credentials."""
    with (
        local_provider("source") as (source, original),
        local_provider("trusted") as (trusted, approved),
        local_provider("untrusted") as (blocked, denied),
    ):
        run_browser(
            homebox_test_account,
            homebox_key_factory().token,
            tmp_path,
            specs=["routing.spec.ts"],
            base=source,
            trusted=f"{source},{trusted}",
            browser_settings={"HBC_TEST_SOURCE": source, "HBC_TEST_TRUSTED": trusted, "HBC_TEST_BLOCKED": blocked},
        )
        assert not denied
        assert len(original) >= 4  # LiteLLM may retry the failing primary.
        assert len(approved) == 2
        default, configured = [body for body, _ in original[:2]]
        assert "reasoning_effort" not in default and "reasoning" not in default
        assert configured["reasoning"]["effort"] == "low"
        assert configured["text"]["verbosity"] == "medium"
        dummy = "Bearer smoke-only-no-provider-call"
        assert [auth for _, auth in original[:2]] == [dummy, dummy]
        assert all(auth == "Bearer hbc-no-api-key" for _, auth in original[2:])
        assert "Check failover" in json.dumps(original[-1][0])
        assert [auth for _, auth in approved] == [dummy, "Bearer fallback-only"]
        fallback = approved[-1][0]
        assert fallback["model"] == "gpt-5-nano"
        assert all(key not in fallback for key in ("reasoning_effort", "reasoning", "verbosity", "text"))


if __name__ == "__main__":
    import uvicorn

    from homebox_companion.tools.vision import corrector, detector
    from server.app import create_app

    detected_views: list[str] = []

    def lamp(name: str):
        return {"items": [{"name": name, "quantity": 1, "description": "A desk lamp", "smokeMaterial": "Wood"}]}

    async def detect(**kwargs):
        views = kwargs["image_data_uris"]
        assert len(views) == 2 and views[0] != views[1], "Detection requires both distinct views"
        detected_views[:] = views
        return lamp("Detected lamp")

    async def correct(**kwargs):
        assert detected_views and kwargs["image_data_uris"] == detected_views, "Correction lost or reordered views"
        return lamp("Corrected lamp")

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(detector, "vision_completion", detect)
        monkeypatch.setattr(corrector, "vision_completion", correct)
        uvicorn.run(
            create_app(static_directory=sys.argv[2]), host="127.0.0.1", port=int(sys.argv[1]), log_level="warning"
        )
