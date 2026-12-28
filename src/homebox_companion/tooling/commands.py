"""One registration per inventory change. Approval flows belong to chat."""

from ..inventory import commands as c
from ..inventory.dispatch import Permission, Query
from ..inventory.mutations import Mutation
from ..inventory.receipts import Outcome
from .catalog import Exposure, inventory_tool


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.BOTH)
async def create_item(ctx: Mutation, params: c.NewItem) -> Outcome:
    """Create one item in a location. Inspect any incomplete creation by ID before updating it."""
    return await c.create(ctx, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.BOTH)
async def update_item(ctx: Mutation, params: c.ItemEdit) -> Outcome:
    """Update supplied fields. Add tags with add_tag_ids or overwrite the entire set with replace_tag_ids."""
    return await c.edit_item(ctx, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.BOTH)
async def create_location(ctx: Mutation, params: c.NewLocation) -> Outcome:
    """Create a location optionally nested under another location."""
    return await c.create(ctx, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.BOTH)
async def update_location(ctx: Mutation, params: c.LocationEdit) -> Outcome:
    """Rename or move a location. Use clear_parent for a top-level location."""
    return await c.edit_location(ctx, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.BOTH)
async def create_tag(ctx: Mutation, params: c.NewTag) -> Outcome:
    """Create a new tag."""
    return await c.create(ctx, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.BOTH)
async def update_tag(ctx: Mutation, params: c.TagEdit) -> Outcome:
    """Change tag name, description or color while preserving hierarchy and icon."""
    return await c.edit_tag(ctx, params)


@inventory_tool(permission=Permission.DESTRUCTIVE, exposure=Exposure.BOTH)
async def delete_item(ctx: Mutation, params: c.ItemTarget) -> Outcome:
    """Permanently delete an item. Attachments and maintenance history may be removed and children detached,
    even on partial failure."""
    return await c.delete(ctx, params)


@inventory_tool(permission=Permission.DESTRUCTIVE, exposure=Exposure.BOTH)
async def delete_location(ctx: Mutation, params: c.LocationTarget) -> Outcome:
    """Delete a location. Attachments, children and physical location overrides may be affected."""
    return await c.delete(ctx, params)


@inventory_tool(permission=Permission.DESTRUCTIVE, exposure=Exposure.BOTH)
async def delete_tag(ctx: Mutation, params: c.TagTarget) -> Outcome:
    """Delete a tag, removing assignments and potentially detaching child tags."""
    return await c.delete(ctx, params)


@inventory_tool(permission=Permission.DESTRUCTIVE, exposure=Exposure.MCP_ONLY)
async def delete_attachment(ctx: Mutation, params: c.AttachmentTarget) -> Outcome:
    """Remove one verified attachment from an item. Shared files may still exist."""
    return await c.delete(ctx, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.CHAT_ONLY)
async def ensure_asset_ids(ctx: Mutation, params: Query) -> Outcome:
    """Assign asset IDs to every unassigned item in the collection."""
    ctx.begin()
    return Outcome(status="completed", items_updated=await ctx.gateway.ensure_asset_ids())


@create_item.external
async def create_extended(ctx: Mutation, params: c.ExtendedNew) -> Outcome:
    """Create an item with positive fractional quantity, purchase, sale, warranty and typed custom fields.
    verified_fields identifies saved price and tag summaries. Read other values or incomplete results by ID."""
    return await c.create(ctx, params)


@update_item.external
async def edit_extended(ctx: Mutation, params: c.ExtendedEdit) -> Outcome:
    """Edit only supplied fields. Use get_item for expected_revision and update_fields IDs. add_fields appends.
    replace_tag_ids replaces all tags. Synced containers require editing in Homebox."""
    return await c.edit_item(ctx, params)


@create_tag.external
async def new_tag(ctx: Mutation, params: c.NestedTag) -> Outcome:
    """Create a tag with optional icon and parent tag."""
    return await c.create(ctx, params)


@update_tag.external
async def move_tag(ctx: Mutation, params: c.HierarchyEdit) -> Outcome:
    """Edit a tag, set an icon, move under parent_id or clear_parent to make it a root. Get the revision from
    get_tag."""
    return await c.edit_tag(ctx, params)


COMMANDS = (
    create_extended,
    edit_extended,
    create_location,
    update_location,
    new_tag,
    move_tag,
    delete_item,
    delete_location,
    delete_tag,
    delete_attachment,
    ensure_asset_ids,
)
