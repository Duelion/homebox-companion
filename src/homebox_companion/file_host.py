"""Companion File Host 1.0. Reference client for the pinned out-of-band draft."""

import base64
import hashlib
import json
from typing import Any
from uuid import UUID, uuid4

import httpx

FILES = "io.modelcontextprotocol/files"
VERSION = "2026-07-28"


class FileHost:
    """Use a dedicated client with a trusted profile base_url and its own Authorization header."""

    def __init__(self, client: httpx.Client):
        self.client = client

    def rpc(self, method: str, **params: Any) -> dict[str, Any]:
        headers = {
            "MCP-Protocol-Version": VERSION,
            "MCP-Method": method,
            "Accept": "application/json, text/event-stream",
        }
        if "name" in params:
            headers["MCP-Name"] = params["name"]
        params["_meta"] = {
            "io.modelcontextprotocol/protocolVersion": VERSION,
            "io.modelcontextprotocol/clientCapabilities": {"extensions": {FILES: {"upload": {}, "download": {}}}},
        }
        response = self.client.post(
            str(self.client.base_url).rstrip("/"),
            headers=headers,
            follow_redirects=False,
            json={"jsonrpc": "2.0", "method": method, "id": str(uuid4()), "params": params},
        )
        response.raise_for_status()
        reply = (
            response.json()
            if response.headers["content-type"].startswith("application/json")
            else next(
                json.loads(line[5:])
                for line in response.iter_lines()
                if line.startswith("data:") and '"result"' in line
            )
        )
        if "result" not in reply or (
            reply["result"].get("isError")
            and not (
                params.get("name") == "upload_attachment"
                and isinstance(reply["result"].get("structuredContent"), dict)
                and reply["result"]["structuredContent"].get("status")
            )
        ):
            raise ValueError("MCP call failed. Check access and inspect the inventory before another change.")
        return reply["result"]

    def _transfer(self, target: dict[str, Any], body: bytes | None = None) -> bytes:
        headers = target["headers"]
        if (
            target.get("path") != "/files"
            or target.get("credentials") != "include"
            or "url" in target
            or target.get("method", "PUT") != "PUT"
            or "form" in target
            or set(headers) != {"X-HBC-Transfer"} | ({"Content-Type"} if body is not None else set())
        ):
            raise ValueError("Unexpected transfer target.")
        with self.client.stream(
            "GET" if body is None else "PUT", "files", content=body, headers=headers, follow_redirects=False
        ) as response:
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes(65536):
                if len(data) + len(chunk) > 8 * 1024 * 1024:
                    raise ValueError("File too large.")
                data.extend(chunk)
            return bytes(data)

    def upload(self, item_id: str, name: str, mime: str, category: str, content: bytes, key: UUID) -> dict[str, Any]:
        file_id = str(uuid4())
        digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
        arguments = {
            "item_id": item_id,
            "attachment_type": category,
            "idempotency_key": str(key),
            "file": {
                "id": file_id,
                "name": name,
                "mimeType": mime,
                "size": len(content),
                "digest": {"algorithm": "sha-256", "value": digest},
            },
        }
        reply = self.rpc("tools/call", name="upload_attachment", arguments=arguments)
        if reply.get("resultType") == "input_required":
            (target,) = reply["_meta"][FILES]["uploads"]
            if target["fileId"] != file_id:
                raise ValueError("Unrecognized file.")
            self._transfer(target, content)
            reply = self.rpc(
                "tools/call", name="upload_attachment", arguments=arguments, requestState=reply["requestState"]
            )
        return reply["structuredContent"]

    def download(self, item_id: str, attachment_id: str) -> bytes:
        reply = self.rpc(
            "tools/call", name="get_attachment", arguments={"item_id": item_id, "attachment_id": attachment_id}
        )
        (target,) = reply["_meta"][FILES]["downloads"]
        data = self._transfer(target)
        if len(data) != target["size"]:
            raise ValueError("Truncated attachment.")
        return data
