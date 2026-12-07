"""Context Payload contract.

The versioned UI-state snapshot sent with each chat message. Server-side
Pydantic validation; stored on the message record; excluded from message-list
responses. Wire format is camelCase.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class AssetBinSelection(BaseModel):
    """The current Asset Bin selection state."""

    asset_ids: list[str] = Field(default_factory=list, description="Selected asset IDs")
    count: int = Field(default=0, description="Total selected count")


class AssetDetailContext(BaseModel):
    """Active page context: asset detail page."""

    type: str = Field(default="asset_detail")
    asset_id: str = Field(default="", description="The asset being viewed")
    representation_id: str | None = Field(default=None)
    # Player state (video/audio assets)
    player_timecode: float | None = Field(default=None, description="Current playback position (seconds)")
    player_state: str | None = Field(default=None, description="playing | paused | stopped")


class SearchContext(BaseModel):
    """Active page context: search page."""

    type: str = Field(default="search")
    query: str = Field(default="", description="Current search query")
    filters: dict[str, Any] = Field(default_factory=dict, description="Active filters")
    sort: str = Field(default="", description="Sort field")
    result_ids: list[str] = Field(
        default_factory=list, description="Current page result IDs"
    )
    total_results: int = Field(default=0)


class CanvasContext(BaseModel):
    """Active page context: pipeline canvas."""

    type: str = Field(default="canvas")
    pipeline_id: str = Field(default="")
    definition: dict[str, Any] | None = Field(
        default=None,
        description="React Flow definition (<= 256KB; omitted with definitionTruncated if over)",
    )
    definition_truncated: bool = Field(default=False)


class UploadContext(BaseModel):
    """Active page context: upload page."""

    type: str = Field(default="upload")
    upload_count: int = Field(default=0)
    status: str = Field(default="", description="idle | uploading | complete | error")


class NavigationEntry(BaseModel):
    """A navigation history entry."""

    path: str = Field(default="")
    timestamp: str = Field(default="")


class ActionEntry(BaseModel):
    """A recent user action entry."""

    action: str = Field(default="")
    target: str = Field(default="")
    timestamp: str = Field(default="")


class ContextPayload(BaseModel):
    """The full context payload sent with each chat message.

    Schema version: 1.0.0
    Wire format: camelCase (via alias_generator on the API response side).
    Transport limit: 256 KB.
    """

    schema_version: str = Field(default="1.0.0")
    current_page: str = Field(default="", description="Current route/page path")
    asset_bin_selection: AssetBinSelection | None = Field(default=None)
    # Exactly one active page context (the page the user is on)
    active_page_context: dict[str, Any] | None = Field(
        default=None,
        description="One of: asset_detail, search, canvas, upload (others recognized but undefined)",
    )
    # Ring buffers
    navigation_history: list[NavigationEntry] = Field(
        default_factory=list, description="Recent navigation entries (ring buffer)"
    )
    action_history: list[ActionEntry] = Field(
        default_factory=list, description="Recent user actions (ring buffer)"
    )
