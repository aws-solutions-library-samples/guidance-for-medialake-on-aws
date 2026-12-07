"""Shared batch operation models for Media Lake.

Provides base models for batch (multi-item) operations across all domains.

Usage:
    from shared_utilities.batch_models import BatchRequest, BatchResultItem, BatchResponse
"""

from typing import Literal

from pydantic import Field

from shared_utilities.models import BaseRequest, BaseResponse


class BatchRequest(BaseRequest):
    """Base batch request model (max 100 items)."""

    ids: list[str] = Field(..., min_length=1, max_length=100)


class BatchResultItem(BaseResponse):
    """Per-item result in a batch response."""

    id: str
    status: Literal["success", "error"]
    error: dict | None = None


class BatchResponse(BaseResponse):
    """Standard batch response."""

    total: int
    succeeded: int
    failed: int
    results: list[BatchResultItem] = Field(default_factory=list)
