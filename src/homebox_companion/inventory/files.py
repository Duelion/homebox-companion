"""Inventory attachment operations. Raw bytes never appear in serialized results."""

import base64
import hashlib
from io import BytesIO
from typing import Any, Literal, Self

from PIL import Image
from pydantic import BaseModel, Field, PrivateAttr, model_validator

from ..homebox.client import HomeboxGateway
from .commands import AttachmentTarget, attachment, current, entity
from .dispatch import Query, QueryError
from .mutations import Mutation
from .queries import Identifier
from .receipts import Outcome

LIMIT = 8 * 1024 * 1024
FORMATS = {"image/jpeg": ".jpg", "image/png": ".png", "application/pdf": ".pdf"}


class Digest(Query):
    algorithm: Literal["sha-256"]
    value: str = Field(pattern=r"^[a-zA-Z0-9_-]{43}$")


class FileInput(Query):
    id: Identifier
    name: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_. -]*$")
    mimeType: Literal["image/jpeg", "image/png", "application/pdf"]
    size: int = Field(gt=0, le=LIMIT)
    digest: Digest


class Upload(Query):
    item_id: Identifier
    file: FileInput
    attachment_type: Literal["photo", "manual", "receipt", "attachment"]

    @model_validator(mode="after")
    def compatible(self) -> Self:
        f = self.file
        if not f.name.lower().replace(".jpeg", ".jpg").endswith(FORMATS[f.mimeType]) or (
            self.attachment_type == "photo" and not f.mimeType.startswith("image/")
        ):
            raise ValueError("Filename, type and category must match")
        return self

    def intent(self) -> dict[str, Any]:
        # Host references identify one transfer. Only content and metadata define the intended change.
        return self.model_dump(exclude={"file": {"id"}})


def detect(data: bytes) -> str:
    if not 0 < len(data) <= LIMIT:
        raise QueryError("Invalid attachment size.")
    if data.startswith(b"%PDF-") and b"%%EOF" in data[-1024:]:
        return "application/pdf"
    try:
        with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
            if image.width * image.height > 32_000_000:
                raise QueryError("Image too large.")
            mime = "image/jpeg" if image.format == "JPEG" else "image/png"
            image.verify()
        # JPEG verification alone does not decode pixels and misses truncation.
        with Image.open(BytesIO(data), formats=("JPEG", "PNG")) as image:
            image.load()
        return mime
    except Exception:
        raise QueryError("Unsupported or invalid attachment.") from None


def verify(f: FileInput, data: bytes) -> None:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
    if len(data) != f.size or digest != f.digest.value or detect(data) != f.mimeType:
        raise QueryError("File metadata or digest mismatch.")


class Download(BaseModel):
    attachment_id: str
    size: int
    mime_type: str
    _content: bytes = PrivateAttr()

    @property
    def content(self) -> bytes:
        return self._content


async def member(gateway: HomeboxGateway, p: AttachmentTarget) -> None:
    entry = attachment(await current(gateway, p), p.attachment_id)
    if (
        entry.get("mimeType") == "link/url"
        or entry.get("mime") == "link/url"
        or entry.get("type") in ("link", "url")
        or entry.get("url")
    ):
        raise QueryError("External links cannot be downloaded.")


async def download(gateway: HomeboxGateway, p: AttachmentTarget) -> Download:
    await member(gateway, p)
    data = await gateway.download_attachment(p.item_id, p.attachment_id, LIMIT)
    result = Download(attachment_id=p.attachment_id, size=len(data), mime_type=detect(data))
    result._content = data
    return result


async def upload(ctx: Mutation, p: Upload) -> Outcome:
    if ctx.file is None:
        raise QueryError("Missing file.")
    verify(p.file, ctx.file)
    row = await entity(ctx.gateway, p.item_id, location=False)
    before = {a["id"] for a in row.get("attachments") or []}
    ctx.checkpoint(
        id=p.item_id,
        before_attachments=sorted(before)[:100],
        before_count=len(before),
        before_truncated=len(before) > 100,
    )
    ctx.begin()
    updated = await ctx.gateway.upload_attachment(p.item_id, ctx.file, p.file.name, p.file.mimeType, p.attachment_type)
    added = {a["id"] for a in updated.get("attachments") or []} - before
    if updated.get("id") != p.item_id or len(added) != 1:
        raise QueryError("Verify attachment membership before retrying.")
    key = added.pop()
    ctx.checkpoint(attachment_id=key)
    return Outcome(status="completed", id=p.item_id, attachment_id=key)
