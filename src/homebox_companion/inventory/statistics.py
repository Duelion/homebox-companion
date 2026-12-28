"""Exact aggregates over one authorized Homebox collection."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, cast
from weakref import WeakValueDictionary

from pydantic import Field, model_validator

from ..core.exceptions import HomeboxAPIError
from ..homebox.client import HomeboxGateway
from .dispatch import Query, QueryError

# Concurrent chat and MCP scans share slots, never cached inventory or credentials.
_detail_slots: WeakValueDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakValueDictionary()


async def _read_detail(client: HomeboxGateway, key: str) -> dict[str, Any]:
    loop = asyncio.get_running_loop()
    slots = _detail_slots.setdefault(loop, asyncio.Semaphore(10))
    async with slots:
        try:
            return await client.get_item(key)
        except HomeboxAPIError as exc:
            if exc.context.get("status_code") != 429:
                raise
            await asyncio.sleep(1)
            return await client.get_item(key)


@dataclass
class PhysicalScope:
    name: str
    sublocations: int
    inventory: dict[str, dict[str, Any]]
    selected: set[str]
    placements: dict[str, str | None]


async def physical_scope(client: HomeboxGateway, location_id: str, recursive: bool) -> PhysicalScope:
    from ..homebox.totals import location_totals

    class Bound:
        async def get_item(self, key: str) -> dict[str, Any]:
            return await _read_detail(client, key)

        def __getattr__(self, name: str) -> Any:
            return getattr(client, name)

    placements: dict[str, str | None] = {}
    inventory: dict[str, dict[str, Any]] = {}
    stack = await location_totals(cast(HomeboxGateway, Bound()), placement_map=placements, inventory=inventory)
    while stack:
        row = stack.pop()
        if row["id"] == location_id:
            selected = {location_id}
            children = list(row["children"]) if recursive else []
            while children:
                child = children.pop()
                selected.add(child["id"])
                children.extend(child["children"])
            return PhysicalScope(
                row["name"],
                len(selected) - 1,
                inventory,
                {key for key, target in placements.items() if target in selected},
                placements,
            )
        stack.extend(row["children"])
    raise ValueError("Unknown location")


class StatisticsParams(Query):
    tag_name: str | None = None
    tag_names: list[str] | None = Field(default=None, min_length=1, max_length=50)
    location_id: str | None = None
    recursive: bool = True
    archive: Literal["active", "archived", "all"] = "active"
    field: Literal["purchasePrice", "quantity", "manufacturer", "modelNumber", "serialNumber"] = "purchasePrice"
    operation: Literal["count", "sum", "average", "completeness"] = "completeness"
    price_basis: Literal["per_unit", "per_record"] = Field(
        default="per_unit",
        description="Use per_unit for spending and per_record for whole batch prices.",
    )
    batch_item_ids: list[str] = Field(
        default_factory=list,
        max_length=100,
        description="IDs of records priced per batch in a per-unit sum or average. All others stay per unit.",
    )
    unpriced_limit: int | None = Field(default=None, ge=0)
    include_priced_items: bool = False
    list_limit: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def validate_scope(self):
        if self.batch_item_ids and (
            self.price_basis != "per_unit" or self.field != "purchasePrice" or self.operation not in {"sum", "average"}
        ):
            raise ValueError("Batch exceptions require a per-unit purchase price sum or average")
        if self.location_id is not None and not self.location_id.strip():
            raise ValueError("Provide a location ID or omit the filter")
        if self.tag_name is not None and self.tag_names is not None:
            raise ValueError("Choose tag_name or tag_names")
        if self.operation in {"sum", "average"} and self.field not in {"purchasePrice", "quantity"}:
            raise ValueError("Only numeric fields support arithmetic")
        if self.field != "purchasePrice" and (self.include_priced_items or self.unpriced_limit is not None):
            raise ValueError("Price lists require purchasePrice")
        return self


class InventoryStatistics:
    async def execute(
        self, client: HomeboxGateway, params: StatisticsParams, *, filters: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        from ..core.config import settings

        names = params.tag_names or ([params.tag_name] if params.tag_name is not None else [])
        tags = await client.list_tags() if names else []
        selected = []
        for name in dict.fromkeys(n.strip().casefold() for n in names):
            matches = [t for t in tags if t["name"].strip().casefold() == name]
            if len(matches) != 1:
                raise QueryError("Expected a unique tag. Ask which tag to use.")
            selected.append(matches[0])
        try:
            scope = await physical_scope(client, params.location_id, params.recursive) if params.location_id else None
            # Cache only the requested fields for this authenticated tool call.
            cache: dict[str, dict[str, Any]] = {}
            observed: dict[str, dict[str, Any]] = {}
            results = []
            common_ids: set[str] | None = None
            for tag in selected or [None]:
                rows = await self._read(client, params, tag, scope, cache, observed, filters)
                if len(selected) > 1:
                    if common_ids is None:
                        common_ids = {row["id"] for row in rows}
                    else:
                        common_ids.intersection_update(row["id"] for row in rows)
                data = self._summary(rows, params, scope)
                if tag:
                    data.update(tag=tag["name"], tag_url=f"{settings.effective_link_base_url}/items?tags={tag['id']}")
                results.append(data)
            if params.tag_names is None:
                return results[0]
            union = self._summary(list(cache.values()), params, scope)
            shared = {}
            if common_ids is not None:
                common = [row for key, row in cache.items() if key in common_ids]
                sample = [
                    {k: row[k] for k in ("id", "name", "url", "quantity") if k in row}
                    for row in common[: min(params.list_limit or 20, 50)]
                ]
                shared = {
                    "shared_by_all_tags": {
                        "record_count": len(common),
                        "unit_count": self._unit_count(common),
                        "items": sample,
                        "truncated": len(common) > len(sample),
                    }
                }
            return {
                "tags": results,
                "union": union,
                **shared,
                "unique_total": union["record_count"],
                "unique_units": union["unit_count"],
                "unique_priced_units": union.get("priced_units"),
                "unique_unpriced_units": union.get("unpriced_units"),
                **{"unique_" + k: union[k] for k in ("with_purchase_price", "without_purchase_price") if k in union},
            }
        except ValueError, KeyError, TypeError, ArithmeticError:
            raise QueryError("Inventory data incomplete or changed. Exact totals unavailable.") from None

    async def _read(
        self,
        client: HomeboxGateway,
        params: StatisticsParams,
        tag: dict[str, Any] | None,
        scope: PhysicalScope | None,
        cache: dict[str, dict[str, Any]],
        observed: dict[str, dict[str, Any]],
        filters: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        from ..core.config import settings

        seen: set[str] = set()
        rows = []
        expected = None
        field = params.field

        def observe(row: dict[str, Any], *, summary: bool = False) -> None:
            prior = observed.setdefault(row["id"], {})
            if len(observed) > 100000:
                raise ValueError("Inventory too large")
            values = {k: row[k] for k in ("name", field, "quantity", "locationId", "updatedAt") if k in row}
            if "tags" in row:
                values["tags"] = frozenset(tag["id"] for tag in row["tags"] or [])
            elif "tagIds" in row:
                values["tags"] = frozenset(row["tagIds"] or [])
            if "parent" in row:
                values["parent"] = (row["parent"] or {}).get("id")
            if summary or "archived" in row:
                values["archived"] = bool(row.get("archived"))
            if any(k in prior and v != prior[k] for k, v in values.items()):
                raise ValueError("Conflicting inventory reads")
            prior.update(values)

        snapshot = list(scope.inventory.values()) if scope is not None and tag is None and not filters else None
        for page in range(1, 2001):
            options: dict[str, Any] = {"tag_ids": [tag["id"]] if tag else None, "page": page, "page_size": 50}
            if filters:
                options["filters"] = filters
            if params.archive != "active":
                options["include_archived"] = True
            response: dict[str, Any] = (
                await client.list_items(**options)
                if snapshot is None
                else {"items": snapshot[(page - 1) * 50 : page * 50], "total": len(snapshot)}
            )
            if expected is None:
                expected = response["total"]
            if response["total"] != expected or expected > 100000:
                raise ValueError
            batch = []
            for item in response["items"]:
                key = item["id"]
                if key in seen:
                    raise ValueError
                seen.add(key)
                if scope is not None and snapshot is None:
                    observe(scope.inventory[key], summary=True)
                    item = {**scope.inventory[key], **item}
                observe(item, summary=True)
                if scope is not None and key not in scope.selected:
                    continue
                if params.archive != "all" and bool(item.get("archived")) != (params.archive == "archived"):
                    continue
                batch.append(item)
            required = {"name", field}
            if field == "purchasePrice" and params.price_basis == "per_unit" and params.operation in {"sum", "average"}:
                required.add("quantity")
            missing = [r["id"] for r in batch if r["id"] not in cache and not required.issubset(r)]
            details = {}
            for start in range(0, len(missing), 10):
                ids = missing[start : start + 10]
                tasks = [asyncio.create_task(_read_detail(client, k)) for k in ids]
                try:
                    answers = await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                for key, answer in zip(ids, answers, strict=True):
                    if answer["id"] != key:
                        raise ValueError
                    observe(answer)
                    details[key] = answer
            for item in batch:
                key = item["id"]
                if key not in cache:
                    row = {**item, **details.get(key, {})}
                    cache[key] = {
                        "id": key,
                        "name": row["name"],
                        "url": f"{settings.effective_link_base_url}/item/{key}",
                        field: row[field],
                        **({"quantity": row["quantity"]} if "quantity" in row else {}),
                    }
                rows.append(cache[key])
            if len(seen) == expected:
                return rows
            if len(seen) > expected or not response["items"]:
                break
        raise ValueError

    @staticmethod
    def _units(row: dict[str, Any]) -> Decimal:
        units = Decimal(str(row["quantity"]))
        if not units.is_finite() or units < 0:
            raise ValueError("Invalid quantity")
        return units

    @classmethod
    def _unit_count(cls, rows: list[dict[str, Any]]) -> float | None:
        # A partial sum would make incomplete summaries look authoritative.
        if any(r.get("quantity") is None for r in rows):
            return None
        return float(sum((cls._units(r) for r in rows), Decimal(0)))

    @classmethod
    def _summary(
        cls, rows: list[dict[str, Any]], params: StatisticsParams, scope: PhysicalScope | None = None
    ) -> dict[str, Any]:
        field = params.field
        ordered = sorted(rows, key=lambda row: (row["name"].casefold(), row["id"]))
        present = [r for r in ordered if r[field] is not None and str(r[field]).strip()]
        data: dict[str, Any] = {
            "field": field,
            "total": len(rows),
            "record_count": len(rows),
            "unit_count": cls._unit_count(rows),
            "archive": params.archive,
            "operation": params.operation,
        }
        if scope is not None:
            data.update(
                location_id=params.location_id,
                location_name=scope.name,
                recursive=params.recursive,
                sublocations_included=scope.sublocations,
            )
        if field in {"purchasePrice", "quantity"}:
            values = [Decimal(str(r[field])) for r in present]
            if any(not v.is_finite() for v in values):
                raise ValueError
            if field == "purchasePrice":
                missing = [r for r in ordered if r[field] is None or Decimal(str(r[field])) == 0]
                present = [r for r in present if Decimal(str(r[field])) != 0]
                # Bound the combined tag/union response as well as each list.
                cap = 100 // (len(params.tag_names) + 1) if params.tag_names else 100
                requested = params.unpriced_limit
                if requested is None:
                    requested = 50 if params.operation == "completeness" and not params.tag_names else 0
                shown = missing[: min(cap, requested)]
                data.update(
                    priced_units=cls._unit_count(present),
                    unpriced_units=cls._unit_count(missing),
                    with_purchase_price=len(present),
                    without_purchase_price=len(missing),
                    positive=sum(v > 0 for v in values),
                    negative=sum(v < 0 for v in values),
                    zero=sum(v == 0 for v in values),
                    unpriced_items=shown,
                    unpriced_items_returned=len(shown),
                    unpriced_items_truncated=len(shown) < len(missing),
                    note=(
                        "Homebox may report missing prices as zero. Zero and null count as unpriced. "
                        "Exclude confirmed gifts from the number still needing a price."
                    ),
                )
                if len(shown) < len(missing):
                    data["note"] += (
                        " For a follow-up asking which items are unpriced, call get_inventory_statistics again"
                        " with the same filters and a positive unpriced_limit. list_items cannot filter by price."
                    )
                values = [value for value in values if value != 0]
                if params.include_priced_items:
                    data["priced_items"] = present[: min(cap, params.list_limit or 50)]
                    data["priced_items_truncated"] = len(data["priced_items"]) < len(present)
            if params.operation in {"sum", "average"}:
                weighted = field == "purchasePrice" and params.price_basis == "per_unit"
                exceptions = set(params.batch_item_ids)
                weights = [cls._units(r) if weighted else Decimal(1) for r in present]
                denominator = sum(weights, Decimal(0))
                if weighted and (exceptions or any(weight > 1 for weight in weights)):
                    data["batch_items_applied"] = [r["id"] for r in present if r["id"] in exceptions]
                    data["pricing_check"] = (
                        "This calculation does not inspect notes. For a specific multi-unit purchase first check "
                        "get_item. If a known whole-pack record from this conversation is in scope but missing "
                        "from batch_items_applied, recalculate with its ID in batch_item_ids before answering."
                    )
                total = sum(
                    (
                        v if w and r["id"] in exceptions else v * w
                        for r, v, w in zip(present, values, weights, strict=True)
                    ),
                    Decimal(0),
                )
                average = float(total / denominator) if denominator else None
                data.update(
                    denominator=float(denominator),
                    quantity_weighted=weighted,
                    value=float(total) if params.operation == "sum" else average,
                )
                if field == "purchasePrice":
                    data["denominator_basis"] = "priced_units" if weighted else "with_purchase_price"
                    data.update(
                        price_basis=params.price_basis,
                        total_spend=float(total),
                        current_purchase_cost=float(total),
                        average_price=average,
                        cost_scope="Current stock cost. Historical spending and market value are unknown.",
                    )
        data.update(present=len(present), missing=len(rows) - len(present))
        if params.list_limit and not params.include_priced_items:
            limit = 100 // (len(params.tag_names) + 1) if params.tag_names else 100
            data["items"] = ordered[: min(limit, params.list_limit)]
            data["items_truncated"] = len(data["items"]) < len(ordered)
            if field == "serialNumber":
                data["items"] = [{k: v for k, v in row.items() if k != field} for row in data["items"]]
        return data
