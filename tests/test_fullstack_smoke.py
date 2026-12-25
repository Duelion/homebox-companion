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
from pathlib import Path

import httpx
import pytest
from conftest import HomeboxTestAccount, _find_free_port

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def chat_provider():
    """Replace only the provider's HTTP boundary, leaving LiteLLM and tools real."""
    requests = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            assert self.path == "/v1/chat/completions"
            assert body["stream"] is True
            assert any(tool["function"]["name"] == "list_locations" for tool in body["tools"])
            results = [message for message in body["messages"] if message["role"] == "tool"]
            if results:
                result = json.loads(results[-1]["content"])
                assert result["success"] is True
                assert any(location["name"] == "Smoke storage" for location in result["data"])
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


def test_reviewed_photo_reaches_homebox(
    homebox_test_account: HomeboxTestAccount, homebox_key_factory, chat_provider, tmp_path
):
    """Drive the real UI, then verify persisted data with an independent control credential."""
    node = shutil.which("node")
    cli = ROOT / "frontend/node_modules/@playwright/test/cli.js"
    build = ROOT / "frontend/build"
    assert node and cli.is_file(), "Install frontend dependencies and Node; see tests/README.md"
    assert (build / "index.html").is_file(), "Build the frontend before running the smoke test"
    account = homebox_test_account
    key = homebox_key_factory()
    port = _find_free_port()
    url = f"http://127.0.0.1:{port}"
    # Keep personal configuration and provider credentials out of the child process.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HBC_", "OPENAI_", "ANTHROPIC_"))}
    env.update(
        HBC_HOMEBOX_URL=account.server.base_url,
        HBC_HOMEBOX_API_KEY=key.token,
        HBC_LLM_API_KEY="smoke-only-no-provider-call",
        HBC_LLM_MODEL="gpt-5.6-luna",
        HBC_LLM_API_BASE=chat_provider[0],
        HBC_DISABLE_UPDATE_CHECK="true",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        PYTHONPATH=os.pathsep.join([str(ROOT), str(ROOT / "src")]),
    )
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
        log_path = ROOT / "frontend/test-results/fullstack-server.log"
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
                browser_env = {**os.environ, "HBC_SMOKE_URL": url}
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
                    [node, str(cli), "test", "--config=tests/fullstack/playwright.config.ts"],
                    cwd=ROOT / "frontend",
                    env=browser_env,
                    timeout=120,
                    check=False,
                )
                assert result.returncode == 0, f"Browser smoke failed; see frontend/test-results and {log_path}"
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
                    field["name"] == "Smoke Material" and field["textValue"] == "Steel — verified"
                    for field in item["fields"]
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
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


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
