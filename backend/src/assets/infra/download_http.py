"""HTTP glue for the ``/downloads`` routes: request models and error mapping."""

from __future__ import annotations

import json
from typing import Literal

from aws_lambda_powertools.event_handler import Response, content_types
from domain.download_jobs import SelectionItem
from domain.download_service import DownloadError
from pydantic import Field, field_validator

from shared_utilities.models import BaseRequest

#: Upper bound on a request body's item list, independent of the deploy-config file
#: limit: the API must refuse an absurd body before it resolves anything.
MAX_REQUEST_ITEMS = 10_000


class DownloadItemRequest(BaseRequest):
    asset_id: str = Field(alias="assetId", min_length=1, max_length=128)
    purpose: str | None = None
    representation_id: str | None = Field(default=None, alias="representationId")
    #: An exact representation version to download (wire ``versionId``).
    version_id: str | None = Field(default=None, min_length=1, max_length=64)
    component_id: str | None = Field(default=None, alias="componentId")
    #: A part of the asset (the ``Extent`` of an asset segment). Validated per item by the
    #: selection, so one malformed segment is a rejection, not a 400 for the whole bin.
    extent: dict | None = None

    model_config = {"populate_by_name": True}

    def to_item(self, quality: str | None = None) -> SelectionItem:
        return SelectionItem(
            asset_id=self.asset_id,
            purpose=self.purpose,
            representation_id=self.representation_id,
            version_id=self.version_id,
            component_id=self.component_id,
            extent=self.extent,
            quality=quality,
        )


class _Options(BaseRequest):
    include_metadata: bool = Field(default=False, alias="includeMetadata")
    archive_name: str | None = Field(default=None, alias="archiveName", max_length=180)
    restore_tier: str | None = Field(default=None, alias="restoreTier")
    #: ``viewing`` (default: what the player shows) or ``original``.
    quality: Literal["viewing", "original"] = "viewing"
    #: A caller with nowhere to put a URL minted now (a pipeline step acting for the
    #: user) asks for a job row even for one hot file, so the user finds it in Activity.
    always_job: bool = Field(default=False, alias="alwaysJob")

    model_config = {"populate_by_name": True}


class CreateDownloadRequest(_Options):
    """Body of ``POST /downloads``."""

    items: list[DownloadItemRequest]

    @field_validator("items")
    @classmethod
    def _bounded(cls, value: list[DownloadItemRequest]) -> list[DownloadItemRequest]:
        if not value:
            raise ValueError("select at least one asset")
        if len(value) > MAX_REQUEST_ITEMS:
            raise ValueError(f"at most {MAX_REQUEST_ITEMS} items per request")
        return value


class ConfirmRestoreRequest(BaseRequest):
    tier: str | None = None


def error_from(exc: DownloadError) -> Response:
    """The standard error envelope for a :class:`DownloadError`."""
    from shared_utilities.api_helpers import to_camel_case_dict

    error: dict = {"code": exc.code, "message": str(exc)}
    if exc.details:
        # Under ``details``: that is where the frontend's ApiError reads extras from.
        error["details"] = to_camel_case_dict(exc.details)
    return Response(
        status_code=exc.status,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"data": None, "error": error}, default=str),
    )


def result_status(result: dict) -> int:
    """200 for URLs to use now or a restore decision; 202 for a job still in progress."""
    if result.get("mode") in ("direct", "restore_required"):
        return 200  # URLs to use now, or a restore decision to make (nothing was created)
    state = (result.get("job") or {}).get("state")
    return 200 if state == "ready" else 202
