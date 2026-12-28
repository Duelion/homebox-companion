"""Bounded MCP analytics. Each eligible record contributes to the union exactly once."""

from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, model_validator

from ..homebox.client import HomeboxGateway
from ..homebox.reads import PARALLEL
from ..homebox.relationships import validate_entity
from ..homebox.totals import inventory_pages, verify_observations
from . import queries as q
from .dispatch import QueryError
from .parallel import gather_reads
from .statistics import InventoryStatistics, PhysicalScope, StatisticsParams, _read_detail, physical_scope

if TYPE_CHECKING:
    from .explore import Totals

Metric = Literal[
    "name",
    "assetId",
    "description",
    "tags",
    "location",
    "hasPrimaryPhoto",
    "manufacturer",
    "modelNumber",
    "serialNumber",
    "notes",
    "purchasePrice",
    "purchaseDate",
    "warrantyExpires",
    "soldDate",
    "createdAt",
    "updatedAt",
]
DETAIL = frozenset({"notes", "manufacturer", "modelNumber", "serialNumber", "purchaseDate", "warrantyExpires"})
DATE_FIELDS = frozenset({"purchaseDate", "soldDate", "warrantyExpires"})
BUCKET_LIMIT = 512


def calendar_day(value: str | None, zone: ZoneInfo) -> str | None:
    if not value or value.startswith("0001-"):
        return None
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        raise ValueError("Expected a timestamp with UTC offset")
    return instant.astimezone(zone).date().isoformat()


def present(key: str, value: object) -> bool:
    if key in DATE_FIELDS:
        return bool(value) and date.fromisoformat(str(value)).year > 1
    if key == "purchasePrice":
        if value is None:
            return False
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError("Invalid price")
        return bool(number)
    if value is None:
        return False
    if key == "tags" and isinstance(value, list):
        return bool(value)
    if not isinstance(value, str):
        raise ValueError("Invalid presence field")
    return bool(value.strip())


class Analysis(StatisticsParams):
    compact: bool = Field(default=False, description="Count records and units only, omitting pricing and examples.")
    metrics: list[Metric] | None = Field(
        default=None,
        min_length=1,
        max_length=16,
        description="Combined completeness counts. Only flags are retained for detail fields. No examples.",
    )
    created_from: str | None = None
    created_to: str | None = None
    updated_from: str | None = None
    updated_to: str | None = None
    group_by: Literal["createdAt", "updatedAt"] | None = None
    interval: Literal["day", "month", "year"] = "day"
    timezone: str = Field(
        default="UTC",
        min_length=1,
        max_length=100,
        description="IANA zone for inclusive YYYY-MM-DD bounds and calendar groups.",
    )

    def bounds(self) -> dict[str, tuple[str | None, str | None]]:
        return {"createdAt": (self.created_from, self.created_to), "updatedAt": (self.updated_from, self.updated_to)}

    def analytical(self) -> bool:
        return bool(
            self.compact
            or self.metrics
            or self.group_by
            or any(x is not None for pair in self.bounds().values() for x in pair)
        )

    @model_validator(mode="after")
    def validate_analysis(self) -> Self:
        if self.compact and (
            self.metrics
            or ("operation" in self.model_fields_set and self.operation != "count")
            or self.price_basis != "per_unit"
            or self.unpriced_limit is not None
        ):
            raise ValueError("compact requires a count without metrics or price options")
        if self.interval != "day" and not self.group_by:
            raise ValueError("interval requires group_by")
        if not self.analytical():
            if self.timezone != "UTC":
                raise ValueError("timezone requires dates or metrics")
            return self
        if self.metrics and len(set(self.metrics)) != len(self.metrics):
            raise ValueError("Duplicate metrics")
        if self.metrics and self.operation != "completeness":
            raise ValueError("Use completeness with metrics")
        if self.operation in ("sum", "average") or self.list_limit or self.include_priced_items or self.unpriced_limit:
            raise ValueError("Date and metric scans support count and completeness without examples")
        if self.field != "purchasePrice":
            raise ValueError("Choose metrics instead of field for combined or date scans")
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError, ValueError:
            raise ValueError("Unknown IANA time zone") from None
        for key, (lo, hi) in self.bounds().items():
            for value in (lo, hi):
                if value is not None and (date.fromisoformat(value).isoformat() != value or value.startswith("0001-")):
                    raise ValueError("Use YYYY-MM-DD")
            if lo and hi:
                if lo > hi:
                    raise ValueError("Reversed bounds")
                if self.group_by == key:
                    first, last = date.fromisoformat(lo), date.fromisoformat(hi)
                    span = {
                        "day": (last - first).days,
                        "year": last.year - first.year,
                        "month": (last.year - first.year) * 12 + last.month - first.month,
                    }[self.interval]
                    if span >= BUCKET_LIMIT:
                        raise ValueError("Too many calendar groups")
        return self


@dataclass
class Counts:
    records: int = 0
    units: Decimal = Decimal(0)
    coverage: Counter[str] = field(default_factory=Counter)
    buckets: Counter[str] = field(default_factory=Counter)
    missing_dates: Counter[str] = field(default_factory=Counter)

    def result(self, p: Analysis) -> q.Row:
        result: q.Row = {
            "record_count": self.records,
            "unit_count": float(self.units),
            "operation": "completeness" if p.metrics else "count",
            "archive": p.archive,
        }
        if p.metrics:
            result["metrics"] = {
                k: {"present": self.coverage[k], "missing": self.records - self.coverage[k]} for k in p.metrics
            }
        if p.group_by:
            result.update(group_by=p.group_by, interval=p.interval, buckets=dict(sorted(self.buckets.items())))
        if p.group_by or any(lo or hi for lo, hi in p.bounds().values()):
            result.update(timezone=p.timezone, missing_dates=dict(self.missing_dates))
        return result


async def _pages(
    g: HomeboxGateway, p: Analysis, scope: PhysicalScope | None, filters: q.Row
) -> AsyncIterator[list[q.Row]]:
    if scope and not filters:
        yield list(scope.inventory.values())
        return
    async for page in inventory_pages(g, filters=filters, include_archived=p.archive != "active"):
        yield page


async def _tags(g: HomeboxGateway, p: Analysis) -> tuple[dict[str, Counts], dict[str, set[str]]]:
    names = p.tag_names or ([p.tag_name] if p.tag_name is not None else [])
    if not names:
        return {}, {}
    index = {t["id"]: t for t in await g.list_tags()}
    selected = {}
    for name in names:
        matches = [t for t in index.values() if t["name"].strip().casefold() == name.strip().casefold()]
        if len(matches) != 1:
            raise QueryError("Expected a unique tag. Ask which tag to use.")
        selected[matches[0]["id"]] = matches[0]["name"]
    ancestors = {}
    for key, row in index.items():
        path = q._path(row, index)
        if path[0]["id"] not in index:
            raise ValueError("Missing tag parent")
        ancestors[key] = {selected[t["id"]] for t in path if t["id"] in selected}
    return {name: Counts() for name in selected.values()}, ancestors


async def analyze(g: HomeboxGateway, p: Totals, filters: q.Row) -> q.Row:
    """Use the same conflict policy as exact totals. Never return partial aggregates."""
    try:
        return await _scan(g, p, filters)
    except ValueError, KeyError, TypeError, ArithmeticError:
        raise QueryError("Inventory data incomplete or changed. Exact totals unavailable.") from None


async def _scan(g: HomeboxGateway, p: Totals, filters: q.Row) -> q.Row:
    tags, ancestors = await _tags(g, p)
    zone = ZoneInfo(p.timezone)
    required = set(p.metrics or [])
    details = required & DETAIL
    # Placement reads are checked against their summaries by location_totals.
    # Retain only the requested flags until the matching row is processed.
    cached: dict[str, set[str]] = {}

    def remember(key: str, row: q.Row) -> None:
        validate_entity(row, key, location=False)
        cached[key] = {k for k in details if present(k, row[k])}

    scope = None
    if p.location_id or "location" in required:
        scope = await physical_scope(g, p.location_id, p.recursive, observe_detail=remember)
    union, common = Counts(), Counts()
    bounds = {k: b for k, b in p.bounds().items() if any(b)}
    reported_dates = set(bounds) | ({p.group_by} if p.group_by else set())
    date_keys = reported_dates | ({"createdAt", "updatedAt"} & required)
    summary_fields = required - details - {"hasPrimaryPhoto", "location"} - date_keys
    bucket_count = 0

    async def fetch(summary: q.Row) -> None:
        key = summary["id"]
        detail = await _read_detail(g, key)
        verify_observations(summary, detail)
        if detail.get("updatedAt") != summary.get("updatedAt"):
            raise ValueError("Detail changed")
        remember(key, detail)

    async for page in _pages(g, p, scope, filters):
        pending = []
        for row in page:
            key = row["id"]
            if scope:
                original = scope.inventory[key]
                verify_observations(original, row)
                if (original.get("updatedAt"), q._parent(original)) != (row.get("updatedAt"), q._parent(row)):
                    raise ValueError("Conflicting placement")
                if key not in scope.selected:
                    continue
            if p.archive != "all" and bool(row.get("archived")) != (p.archive == "archived"):
                continue
            if p.structural_parent_id and q._parent(row) != p.structural_parent_id:
                continue
            groups = [union]
            if tags:
                matches = set().union(*(ancestors[t["id"]] for t in row["tags"] or []))
                if not matches:
                    continue
                if p.tag_names:
                    groups.extend(tags[n] for n in matches)
                    if len(matches) == len(tags):
                        groups.append(common)
            dates = {k: calendar_day(row.get(k), zone) for k in date_keys}
            if any((lo and day < lo) or (hi and day > hi) for k, (lo, hi) in bounds.items() if (day := dates[k])):
                continue
            for group in groups:
                for k in reported_dates:
                    if not dates[k]:
                        group.missing_dates[k] += 1
            if any(not dates[k] for k in bounds):
                continue
            flags = {k for k in summary_fields if present(k, row[k])}
            flags.update(k for k in date_keys & required if dates[k])
            if "location" in required and scope and scope.placements[key]:
                flags.add("location")
            if "hasPrimaryPhoto" in required and row.get("imageId"):
                flags.add("hasPrimaryPhoto")
            units = InventoryStatistics._units(row)
            for group in groups:
                group.records += 1
                group.units += units
                group.coverage.update(flags)
                if p.group_by and (day := dates[p.group_by]):
                    bucket = day[: {"year": 4, "month": 7, "day": 10}[p.interval]]
                    if bucket not in group.buckets:
                        bucket_count += 1
                        if bucket_count > BUCKET_LIMIT:
                            raise QueryError(
                                "Too many calendar buckets. Narrow the date range or use a larger interval."
                            )
                    group.buckets[bucket] += 1
            if details:
                pending.append((row, groups))
        for start in range(0, len(pending), PARALLEL):
            batch = pending[start : start + PARALLEL]
            await gather_reads(fetch(row) for row, _ in batch if row["id"] not in cached)
            for row, groups in batch:
                flags = cached.pop(row["id"])
                for group in groups:
                    group.coverage.update(flags)
    if not p.tag_names:
        return union.result(p)
    return {
        "tags": [{"tag": n, **t.result(p)} for n, t in tags.items()],
        "union": union.result(p),
        "shared_by_all_tags": common.result(p),
        "unique_total": union.records,
        "unique_units": float(union.units),
    }
