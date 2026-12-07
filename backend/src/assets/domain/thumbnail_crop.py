"""Thumbnail-crop presentation attribute — pure domain logic (no AWS imports).

The crop rect is master-pixel-space art
direction for the asset's thumbnail ladder. Setting/clearing it triggers
regeneration through the thumbnail-ladder producer (``image-proxy`` since
the ``image-proxy-thumbnail`` node was retired); it is a
presentation attribute, NOT a version event.

``crop_revision`` is defined HERE as the canonical implementation: first 8
hex chars of sha256 over ``"{x}:{y}:{w}:{h}"``. A crop-consuming producer
must reimplement it byte-identically.
The revision addresses thumbnail output keys
(``…/thumb/{cropHash|auto}/{size}.webp``) so a changed crop mints new URLs
and the long-TTL media CDN can never serve a stale crop.
"""

from __future__ import annotations

import hashlib

from pydantic import BaseModel, Field

#: Revision segment for the uncropped ladder.
AUTO_REVISION = "auto"


class ThumbnailCropRect(BaseModel):
    """Master-pixel crop rect. Bounds clamping happens in the node (it has
    the actual source dimensions); the API validates shape and positivity."""

    x: int = Field(default=0, ge=0)
    y: int = Field(default=0, ge=0)
    width: int = Field(..., ge=1)
    height: int = Field(..., ge=1)


def crop_revision(rect: ThumbnailCropRect | None) -> str:
    """Crop-revision key segment (A-6) — parity with the node's cropRevision."""
    if rect is None:
        return AUTO_REVISION
    digest = hashlib.sha256(f"{rect.x}:{rect.y}:{rect.width}:{rect.height}".encode()).hexdigest()
    return digest[:8]
