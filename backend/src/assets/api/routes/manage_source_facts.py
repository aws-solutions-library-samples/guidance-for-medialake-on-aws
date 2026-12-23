"""PUT /assets/<asset_id>/source-facts — the connector that copied a file reports on it.

A connector that copies a file from another system (a file-sharing service, a drive) into
a bucket an S3 connector watches does not own the asset the S3 connector registers. It
reports what the source knows: the file's name, display path, owner, dates and
description, and whether the source removed or restored the file. The Assets service
records them as the asset's ``sourceFacts`` and applies the effects itself, so the
connector needs neither ``assets:update`` nor ``assets:delete``:

* ``followName: true`` makes the source name the asset's title (the existing rename).
* ``removedAtSource: true`` with ``onRemoved: trash`` moves the asset to trash (the
  existing trash command, cause ``source_removed``: reversible, no purge date). With
  ``keep`` (the default) the asset is only marked.
* ``removedAtSource: false`` clears the mark and restores the asset when it was trashed
  by this route. A person's own trash stays trashed.
* ``location: {key, versionId?, state}`` (``key`` 1 to 1,024 bytes, ``state``
  ``available`` or ``deleted``) writes or updates the asset's Original location: on its
  source component, under the caller's source root ``source:{callerConnectorId}``, with
  the address built from that root (``domain.original_location``). ``removedAtSource:
  true`` makes it ``deleted``; a new ``versionId`` moves its ``objectVersionId``. The
  copy's own location never changes. 409 ``SOURCE_ROOT_NOT_FOUND`` (the connector's
  source root is not projected yet) and 409 ``SOURCE_COMPONENT_NOT_FOUND`` change
  nothing and can be retried.

Who may write: the route's service capability (``assets.source-facts:write``) is checked
by the authorizer and again here, and the caller must be the Worker of the connector
recorded as the asset's source at registration (``source_facts.connector_id``, from the
``contracts/source-copy-tags`` object tags; compared with ``callerConnectorId`` from the
signed identity). Not the asset's own S3 connector, and not a human. Absent that identity,
or an asset with no recorded source, the write is refused.

Idempotent: a repeat changes nothing. A report older than the stored facts (its
``sequence``, else its ``sourceModifiedAt``) is refused with 409 ``SOURCE_FACTS_STALE``;
an equal one is accepted. A report naming another ``fileId`` than the recorded one is
refused with 409. Fields not sent are left as they are.

Events: nothing new. The lifecycle effects publish the existing ``AssetMovedToTrash``,
``AssetRestoredFromTrash`` and ``AssetUpdated`` events; a change to the facts publishes
``AssetUpdated`` (``updatedFields: ["source_facts"]``) so the search index refreshes.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Literal

from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler.exceptions import NotFoundError
from domain import source_facts as sf
from domain.caller_connector import caller_connector_id
from domain.events import AssetUpdated
from domain.original_location import MAX_KEY_BYTES, key_is_valid
from domain.source_facts_service import (
    SourceComponentMissing,
    SourceFactsForbidden,
    SourceFactsNotFound,
    SourceFactsRaceLost,
    SourceRootMissing,
    apply_source_facts,
)
from handler import app, tracer
from infra.event_outbox import publish_committed
from infra.repositories import AssetRepository, SourceFactsRaced
from infra.root_directory import RootDirectory
from infra.storage_root_repository import StorageRootRepository
from pydantic import Field, field_validator, model_validator

from shared_utilities import error_response, get_current_context, json_response, parse_request_body
from shared_utilities.events import publish_event
from shared_utilities.exceptions import ForbiddenError
from shared_utilities.models import BaseRequest
from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

_repository = AssetRepository(os.environ.get("ASSETS_TABLE_NAME", ""))
_roots = RootDirectory(StorageRootRepository(os.environ.get("ASSETS_TABLE_NAME", "")))

#: The service capability this route requires (granted to connector Workers only).
SOURCE_FACTS_WRITE = "assets.source-facts:write"

SOURCE_FACTS_STALE = "SOURCE_FACTS_STALE"
SOURCE_FACTS_IDENTITY = "SOURCE_FACTS_IDENTITY_MISMATCH"
SOURCE_ROOT_MISSING = "SOURCE_ROOT_NOT_FOUND"
SOURCE_COMPONENT_MISSING = "SOURCE_COMPONENT_NOT_FOUND"


class SourceLocationReport(BaseRequest):
    """Where the file is in the source system, for the asset's Original location."""

    # The key is the source's own name, kept byte for byte: no whitespace stripping.
    model_config = {**BaseRequest.model_config, "str_strip_whitespace": False}

    key: str
    version_id: str | None = Field(default=None, min_length=1, max_length=256)
    state: Literal["available", "deleted"]

    @field_validator("key")
    @classmethod
    def _key_bytes(cls, value: str) -> str:
        if not key_is_valid(value):
            raise ValueError(f"key must be 1 to {MAX_KEY_BYTES} bytes")
        return value


class PutSourceFactsRequest(BaseRequest):
    """What the source says. Every field is optional; one that is absent is left as stored."""

    file_id: str | None = Field(default=None, min_length=1, max_length=256)
    version_id: str | None = Field(default=None, min_length=1, max_length=256)
    name: str | None = Field(default=None, min_length=1, max_length=1024)
    path: str | None = Field(default=None, max_length=4096)
    owner: str | None = Field(default=None, max_length=512)
    source_created_at: datetime | None = None
    source_modified_at: datetime | None = None
    description: str | None = Field(default=None, max_length=8192)
    #: A counter the caller owns; when sent (and stored) it orders reports instead of
    #: the modified time.
    sequence: int | None = Field(default=None, ge=0)
    removed_at_source: bool | None = None
    on_removed: Literal["keep", "trash"] | None = None
    follow_name: bool | None = None
    #: Where the file is in the source; written as the asset's Original location.
    location: SourceLocationReport | None = None

    @field_validator("name")
    @classmethod
    def _name_has_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("name must not be blank")
        return value

    @model_validator(mode="after")
    def _something_reported(self):
        if not self.model_fields_set:
            raise ValueError("send at least one field")
        return self


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    moment = value if value.tzinfo else value.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _report(body: PutSourceFactsRequest) -> dict:
    """The body as the snake_case report the domain merges (absent stays absent)."""
    return {
        key: value
        for key, value in {
            "file_id": body.file_id,
            "version_id": body.version_id,
            "name": body.name,
            "path": body.path,
            "owner": body.owner,
            "created_at": _iso(body.source_created_at),
            "modified_at": _iso(body.source_modified_at),
            "description": body.description,
            "sequence": body.sequence,
            "removed_at_source": body.removed_at_source,
            "on_removed": body.on_removed,
            "follow_name": body.follow_name,
            "location": _location(body.location),
        }.items()
        if value is not None
    }


def _location(location: SourceLocationReport | None) -> dict | None:
    if location is None:
        return None
    out = {"key": location.key, "state": location.state}
    if location.version_id:
        out["version_id"] = location.version_id
    return out


@app.put("/assets/<asset_id>/source-facts")
@tracer.capture_method
def put_source_facts(asset_id: str):
    """Merge one report into the asset's ``source_facts`` and apply its effects."""
    ctx = get_current_context()
    if getattr(ctx, "is_service", False) is not True or not ctx.has_permission(SOURCE_FACTS_WRITE):
        raise ForbiddenError(f"Reporting source facts requires {SOURCE_FACTS_WRITE}")
    caller = caller_connector_id(ctx)
    if caller is None:
        raise ForbiddenError("Source facts are reported only by a connector Worker")
    body = parse_request_body(app, PutSourceFactsRequest)

    try:
        result = apply_source_facts(
            _repository,
            ctx.tenant_id,
            asset_id,
            caller_connector_id=caller,
            report=_report(body),
            raced=SourceFactsRaced,
            now_iso=utc_iso(),
            source_root=lambda root_id: _roots.get(ctx.tenant_id, root_id),
        )
    except SourceRootMissing:
        return error_response(
            status_code=409,
            code=SOURCE_ROOT_MISSING,
            message="This connector's source root is not known yet; retry the report",
        )
    except SourceComponentMissing:
        return error_response(
            status_code=409,
            code=SOURCE_COMPONENT_MISSING,
            message="The asset has no source/original component for the Original location",
        )
    except SourceFactsNotFound as exc:
        raise NotFoundError(f"Asset {asset_id} not found") from exc
    except SourceFactsForbidden as exc:
        raise ForbiddenError("This asset was not copied by your connector") from exc
    except sf.SourceFactsStale:
        return error_response(
            status_code=409,
            code=SOURCE_FACTS_STALE,
            message="A newer report is already stored for this asset",
        )
    except sf.SourceFactsIdentityMismatch:
        return error_response(
            status_code=409,
            code=SOURCE_FACTS_IDENTITY,
            message="fileId is not the file this asset was copied from",
        )
    except SourceFactsRaceLost:
        return error_response(
            status_code=409,
            code="CONFLICT",
            message="The source facts kept changing under this write; retry it",
        )

    for committed in result.results:
        publish_committed(committed)
    if result.changed:
        # The search document projects the facts; AssetUpdated is the reindex trigger
        # (the lifecycle effects above publish their own).
        core = _repository.find_meta_core(ctx.tenant_id, asset_id) or {}
        publish_event(
            AssetUpdated(
                asset_id=asset_id,
                tenant_id=ctx.tenant_id,
                title=str(core.get("title") or ""),
                updated_fields=["source_facts"],
                updated_by=f"connector:{caller}",
            )
        )
        logger.info(
            "source facts recorded",
            extra={"asset_id": asset_id, "applied": result.applied},
        )
    return json_response(
        data={
            "assetId": asset_id,
            "sourceFacts": sf.wire({sf.CORE_KEY: result.facts}),
            "changed": result.changed,
            "applied": result.applied,
        },
        convert_case=False,
    )
