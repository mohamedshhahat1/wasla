"""Campaign header files, as the API shows them."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Self

from pydantic import BaseModel

from app.modules.media.models.header_files import CampaignHeaderMedia, HeaderMediaKind


class HeaderMediaRead(BaseModel):
    """A campaign header file as the API shows it (HM-02, HM-08).

    What a colleague needs to recognise the file and nothing else: no storage
    key, no link, and never Meta's id for it.
    """

    id: uuid.UUID
    kind: HeaderMediaKind
    mime_type: str
    size_bytes: int
    # A document's name; null for an image or a video.
    filename: str | None
    created_at: datetime

    @classmethod
    def from_model(cls, asset: CampaignHeaderMedia) -> Self:
        return cls(
            id=asset.id,
            kind=HeaderMediaKind(asset.kind),
            mime_type=asset.mime_type,
            size_bytes=asset.byte_size,
            filename=asset.filename,
            created_at=asset.created_at,
        )


class HeaderMediaUploadRead(HeaderMediaRead):
    """The answer to an upload: the file as stored, with its SHA-256."""

    sha256: str

    @classmethod
    def from_model(cls, asset: CampaignHeaderMedia) -> Self:
        return cls(
            id=asset.id,
            kind=HeaderMediaKind(asset.kind),
            mime_type=asset.mime_type,
            size_bytes=asset.byte_size,
            filename=asset.filename,
            created_at=asset.created_at,
            sha256=asset.content_hash,
        )
