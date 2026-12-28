"""In-process chat adapter. Only the approval service submits a claimed command."""

from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from ..homebox.client import HomeboxGateway
from ..inventory.dispatch import Permission, Query, QueryError, dispatch_read
from ..inventory.mutations import dispatch_write, receipt_binding
from ..inventory.receipts import Conflict, Receipts, StoreUnavailable
from ..tooling import REGISTRATIONS
from ..tooling.catalog import Exposure, catalog
from .cards import ToolResult
from .presenters import evidence, present
from .session import ChatSession, PendingApproval

CHAT = catalog(REGISTRATIONS, audience=Exposure.CHAT_ONLY, writes=True, delete=True)


@dataclass(frozen=True)
class Function:
    Params: type[Query]


class ChatTools:
    def __init__(self, gateway: HomeboxGateway, session: ChatSession, receipts: Receipts):
        self.gateway = gateway
        self.session = session
        self.receipts = receipts
        self.identity_scope = gateway.access.identity_scope
        self.group_id = gateway.access.group_id

    def get_tool(self, name: str) -> Function | None:
        return Function(CHAT[name].params) if name in CHAT else None

    def is_destructive(self, name: str) -> bool:
        return CHAT[name].permission is Permission.DESTRUCTIVE

    def requires_approval(self, name: str) -> bool:
        return CHAT[name].permission is not Permission.READ

    def get_tool_schemas(self, *, include_write: bool) -> list[dict[str, Any]]:
        schemas = []
        for op in CHAT.values():
            if op.permission is not Permission.READ and not include_write:
                continue
            schema = op.params.model_json_schema()
            schema["properties"].pop("expected_revision", None)
            schemas.append(
                {"type": "function", "function": {"name": op.name, "description": op.description, "parameters": schema}}
            )
        return schemas

    async def execute(self, name: str, args: dict[str, Any]) -> ToolResult:
        async def bind() -> HomeboxGateway:
            return self.gateway

        try:
            result = await dispatch_read(CHAT, name, args, bind)
        except QueryError as exc:
            return ToolResult(success=False, error=str(exc))
        except ValidationError:
            return ToolResult(success=False, error="Invalid query. Check the function schema.")
        if name == "get_item":
            self.session.observations[result["item"]["id"]] = {"revision": result["revision"]}
        elif name == "get_location":
            self.session.observations[result["id"]] = {"revision": result["revision"]}
        elif name in {"list_items", "list_locations", "list_tags", "get_inventory_statistics"}:
            self._observe(result)
        return ToolResult(success=True, data=result)

    def _observe(self, value: Any) -> None:
        if isinstance(value, list):
            for entry in value:
                self._observe(entry)
        elif isinstance(value, dict):
            if "id" in value and "name" in value:
                prior = self.session.observations.setdefault(value["id"], {})
                if "revision" not in prior:
                    prior.update(evidence(value))
                return
            for key in ("rows", "tags", "union", "shared_by_all_tags", "items", "unpriced_items", "priced_items"):
                self._observe(value.get(key))

    async def preview(self, name: str, args: dict[str, Any], observations: dict[str, dict[str, Any]] | None = None):
        if "expected_revision" in args or not self.requires_approval(name):
            raise QueryError("Invalid proposal.")
        op = CHAT[name]
        self.session.check_create(name, args)
        return await present(
            op,
            op.params.model_validate(args),
            self.gateway,
            self.session.observations if observations is None else observations,
        )

    async def commit(self, approval: PendingApproval, args: dict[str, Any]) -> ToolResult:
        if approval.baseline:
            args = {**args, "expected_revision": approval.baseline}
        try:
            op = CHAT[approval.tool_name]
            binding = receipt_binding(self.gateway, op, op.params.model_validate(args), self.session.session_id)
            self.session.receipt_refs[approval.id] = (str(approval.write_key), binding)
            result = await dispatch_write(
                CHAT, approval.tool_name, args, self.gateway, self.receipts, approval.write_key, self.session.session_id
            )
        except (StoreUnavailable, Conflict) as exc:
            return ToolResult(success=False, error=str(exc), data={"status": "outcome_unknown"})
        data = result.model_dump(mode="json", exclude_none=True)
        if result._saved_name and result.status == "completed":
            data["name"] = result._saved_name
        if result.id and result.status == "completed":
            self.session.observations.pop(result.id, None)
        return ToolResult(
            success=result.status == "completed",
            data=data,
            error=None if result.status == "completed" else result.message,
            metadata={"quantity_change": data["quantity_change"]} if result.quantity_change else None,
        )

    def recover(self, approval_id: str) -> dict[str, Any] | None:
        # The verified conversation holds only an opaque key and scoped digest.
        ref = self.session.receipt_refs.get(approval_id)
        if ref:
            try:
                result = self.receipts.lookup(*ref)
            except StoreUnavailable, Conflict:
                return None
            if result:
                return result.model_dump(mode="json", exclude_none=True)
        return None
