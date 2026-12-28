"""Binary tools for clients which can transfer bytes out of band."""

from ..homebox.client import HomeboxGateway
from ..inventory import files
from ..inventory.commands import AttachmentTarget
from ..inventory.dispatch import Permission
from ..inventory.mutations import Mutation
from ..inventory.receipts import Outcome
from .catalog import Exposure, inventory_tool


@inventory_tool(permission=Permission.READ, exposure=Exposure.MCP_ONLY)
async def get_attachment(gateway: HomeboxGateway, params: AttachmentTarget) -> files.Download:
    """Download a member JPEG, PNG or PDF via the host. Links cannot be downloaded."""
    return await files.download(gateway, params)


@inventory_tool(permission=Permission.WRITE, exposure=Exposure.MCP_ONLY)
async def upload_attachment(ctx: Mutation, params: files.Upload) -> Outcome:
    """Attach one host-provided JPEG, PNG or PDF. Reuse the same UUID and digest on retry."""
    return await files.upload(ctx, params)


FILES = (get_attachment, upload_attachment)
