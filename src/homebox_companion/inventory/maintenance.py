"""Maintenance uses one global status=both snapshot, including for item-specific filters."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from ..homebox.client import HomeboxGateway
from .commands import Day, Name, Revision, entity, saved
from .dispatch import Query, QueryError
from .mutations import Mutation
from .queries import Identifier, Page, Paged, Row, local_page, revision
from .receipts import Outcome

Cost = Annotated[
    str,
    Field(
        pattern=r"^(0|[1-9][0-9]{0,9})(\.[0-9]{1,4})?$", description="Nonnegative decimal string, for example 85.50."
    ),
]


class Entries(Paged):
    item_id: Identifier | None = None
    status: Literal["all", "scheduled", "completed", "overdue"] = "all"
    date_field: Literal["scheduledDate", "completedDate"] = "scheduledDate"
    start_date: Day | None = None
    end_date: Day | None = None

    @model_validator(mode="after")
    def dates(self) -> Self:
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("Invalid date range")
        return self


class Ledger(Page):
    total_cost: str


class NewEntry(Query):
    item_id: Identifier
    name: Name
    description: str = Field(default="", max_length=4000)
    scheduled_date: Day = ""
    completed_date: Day = ""
    cost: Cost = "0"


class EntryTarget(Revision):
    item_id: Identifier
    entry_id: Identifier


class EntryEdit(EntryTarget):
    name: Name | None = None
    description: str | None = Field(default=None, max_length=4000)
    scheduled_date: Day | None = None
    completed_date: Day | None = None
    cost: Cost | None = None


def _day(value: str | None) -> str:
    return "" if not value or value == "0001-01-01" else value


async def entries(g: HomeboxGateway, p: Entries) -> Ledger:
    pos = p.position(g)
    today = datetime.now(UTC).date().isoformat()
    matches = []
    total = Decimal(0)
    for row in await g.list_maintenance():
        if p.item_id and p.item_id != row["itemID"]:
            continue
        scheduled = _day(row["scheduledDate"])
        completed = _day(row["completedDate"])
        done = bool(completed)
        overdue = bool(not done and scheduled and scheduled < today)
        if (
            (p.status == "scheduled" and done)
            or (p.status == "completed" and not done)
            or (p.status == "overdue" and not overdue)
        ):
            continue
        when = _day(row[p.date_field])
        if (p.start_date and (not when or when < p.start_date)) or (p.end_date and (not when or when > p.end_date)):
            continue
        cost = Decimal(row["cost"])
        if not cost.is_finite():
            raise QueryError("Invalid maintenance cost.")
        total += cost
        matches.append(
            dict(
                entry_id=row["id"],
                item_id=row["itemID"],
                item_name=row["itemName"],
                name=row["name"],
                description=row["description"],
                scheduled_date=scheduled,
                completed_date=completed,
                cost=row["cost"],
                overdue=overdue,
                revision=revision(row),
            )
        )
    matches.sort(key=lambda r: (r["scheduled_date"], r["entry_id"]))
    page = local_page(p, pos, matches)
    return Ledger(**page.model_dump(), total_cost=format(total, "f"))


async def _entry(ctx: Mutation, p: EntryTarget) -> Row:
    await entity(ctx.gateway, p.item_id, location=False)
    for row in await ctx.gateway.list_maintenance():
        if row["id"] == p.entry_id and row["itemID"] == p.item_id:
            if p.expected_revision and revision(row) != p.expected_revision:
                raise QueryError("Maintenance entry changed. Read it again.")
            return row
    raise QueryError("Entry not found on the specified item.")


async def save_entry(ctx: Mutation, p: NewEntry | EntryEdit) -> Outcome:
    keys = {
        "name": "name",
        "description": "description",
        "scheduled_date": "scheduledDate",
        "completed_date": "completedDate",
        "cost": "cost",
    }
    changes = p.model_dump(include=set(keys), exclude_none=True)
    if not changes:
        raise QueryError("Provide a maintenance change.")
    data: Row = {}
    if isinstance(p, EntryEdit):
        old = await _entry(ctx, p)
        data = {key: old[key] for key in keys.values()}
    else:
        await entity(ctx.gateway, p.item_id, location=False)
    data.update({keys[k]: v for k, v in changes.items()})
    if not (_day(data["scheduledDate"]) or _day(data["completedDate"])):
        raise QueryError("Supply a scheduled or completed date.")
    if isinstance(p, EntryEdit):
        ctx.checkpoint(id=p.entry_id, item_id=p.item_id)
        ctx.begin()
        row = await ctx.gateway.update_maintenance(p.entry_id, data)
        return saved(row, sorted(changes), p.entry_id)
    ctx.checkpoint(item_id=p.item_id)
    ctx.begin()
    row = await ctx.gateway.create_maintenance(p.item_id, data)
    ctx.checkpoint(id=row["id"])
    return saved(row, sorted(changes))


async def remove_entry(ctx: Mutation, p: EntryTarget) -> Outcome:
    await _entry(ctx, p)
    ctx.checkpoint(id=p.entry_id, item_id=p.item_id)
    ctx.begin()
    await ctx.gateway.delete_maintenance(p.entry_id)
    return Outcome(status="completed", id=p.entry_id)
