"""Pydantic models for the Search API layer.

A search hit is an asset projected from the ``assets-0001`` document. The
``type`` field is the result entity kind (always ``asset`` in V1); the media
classification is carried by ``assetType`` (type) and ``format`` (sub-type).
"""

from pydantic import Field

from shared_utilities.models import BaseResponse


class SearchResultResponse(BaseResponse):
    """A single search result, mapped from an ``assets-0001`` ``_source`` doc."""

    id: str = Field(..., description="Asset id")
    type: str = Field(default="asset", description="Result entity kind (asset in V1)")
    name: str = Field(default="", description="Display title")
    asset_type: str | None = Field(default=None, description="Media type (video/image/…)")
    format: str | None = Field(default=None, description="Sub-type / format (mp4/jpg/…)")
    status: str | None = Field(default=None, description="Asset lifecycle status")
    tags: list[str] = Field(default_factory=list)
    collection_ids: list[str] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    purposes: list[str] = Field(
        default_factory=list, description="Representation purposes present on the asset"
    )
    thumbnail_path: str | None = Field(
        default=None, description="Unsigned /media/thumb/{key} path (null when none)"
    )
    proxy_path: str | None = Field(
        default=None,
        description="Unsigned /media/proxy/{key} path for the viewing proxy (null when none)",
    )
    created_at: str | None = None
    updated_at: str | None = None
    created_by: str | None = None

    @classmethod
    def from_doc(cls, doc: dict) -> "SearchResultResponse":
        """Map an OpenSearch ``_source`` document to the API response shape."""
        return cls(
            id=doc.get("asset_id", ""),
            type="asset",
            name=doc.get("title", ""),
            asset_type=doc.get("asset_type"),
            format=doc.get("format"),
            status=doc.get("status"),
            tags=list(doc.get("tags") or []),
            collection_ids=list(doc.get("collection_ids") or []),
            projects=list(doc.get("projects") or []),
            purposes=list(doc.get("purposes") or []),
            thumbnail_path=doc.get("thumbnail_path"),
            proxy_path=doc.get("proxy_path"),
            created_at=doc.get("created_at"),
            updated_at=doc.get("updated_at"),
            created_by=doc.get("created_by"),
        )
