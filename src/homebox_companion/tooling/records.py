"""MCP-only records. Every write uses the shared mutation dispatcher."""

from ..homebox.client import HomeboxGateway
from ..inventory import commands, maintenance, templates
from ..inventory.dispatch import Permission
from ..inventory.mutations import Mutation
from ..inventory.queries import Page, Paged
from ..inventory.receipts import Outcome
from .catalog import Exposure, inventory_tool


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY, scan=True)
async def list_maintenance_entries(gateway: HomeboxGateway, params: maintenance.Entries) -> maintenance.Ledger:
    """List scheduled, completed or overdue work across the collection or for an item. Inclusive date filters.
    Any completion date counts as done. Overdue uses UTC. total_cost sums all matches before paging."""
    return await maintenance.entries(gateway, params)


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY)
async def list_templates(gateway: HomeboxGateway, params: Paged) -> Page:
    """Find reusable item template IDs and descriptions."""
    return await templates.templates(gateway, params)


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY)
async def get_template(gateway: HomeboxGateway, params: templates.TemplateID) -> templates.Template:
    """Inspect template defaults, custom fields and revision. Confirm numeric and boolean defaults independently
    before creating."""
    return await templates.template(gateway, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.MCP_ONLY)
async def create_maintenance_entry(ctx: Mutation, params: maintenance.NewEntry) -> Outcome:
    """Schedule or record maintenance on one item. Include a scheduled_date or completed_date and optional cost
    as a decimal string. Returns the entry ID."""
    return await maintenance.save_entry(ctx, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.MCP_ONLY)
async def update_maintenance_entry(ctx: Mutation, params: maintenance.EntryEdit) -> Outcome:
    """Edit or complete one maintenance entry by item_id and entry_id. Omitted fields are preserved. Empty dates
    clear them."""
    return await maintenance.save_entry(ctx, params)


@inventory_tool(permission=Permission.DESTRUCTIVE, exposure=Exposure.MCP_ONLY)
async def delete_maintenance_entry(ctx: Mutation, params: maintenance.EntryTarget) -> Outcome:
    """Permanently delete one maintenance entry from its verified item. This removes its cost from maintenance
    totals."""
    return await maintenance.remove_entry(ctx, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.MCP_ONLY)
async def create_from_template(ctx: Mutation, params: templates.FromTemplate) -> Outcome:
    """Create one item using get_template defaults and supplied overrides. Supply the full fields list for non-
    text templates. Inspect incomplete creation by ID."""
    return await templates.instantiate(ctx, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.MCP_ONLY)
async def update_attachment(ctx: Mutation, params: commands.AttachmentEdit) -> Outcome:
    """Edit a stored file title, category or primary status. Setting a primary photo demotes others. Changing
    away from photo clears primary. Use list_attachments first."""
    return await commands.edit_attachment(ctx, params)


RECORDS = (
    list_maintenance_entries,
    list_templates,
    get_template,
    create_maintenance_entry,
    update_maintenance_entry,
    delete_maintenance_entry,
    create_from_template,
    update_attachment,
)
