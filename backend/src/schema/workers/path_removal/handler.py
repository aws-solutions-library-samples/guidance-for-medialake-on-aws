"""Record each ``PathRemovalRequested`` plan against the profile it came from.

The mount ``DELETE`` route plans which of the removed mount's paths leave the search plane
(``domain.path_removal.plan_path_removal``) and announces the plan. This worker is the
recorder: it writes one ``PATHREMOVAL#`` row per removal in the owning tenant's partition,
so "what did removing that mount do to the index" has an answer after the fact.

**It does not touch an index.** Withdrawing a path is a mapping concern, and the content
index plane that owns per-tenant mappings is reconciled by the indexes service. Until that reconciler consumes this event, a
``removed`` disposition means "no co-occurring profile still mounts this path", recorded,
and nothing more. ``reindex_required`` is carried through as published; it is always false
today (``domain.path_removal.reindex_required``).

Idempotent: the row key names the removal exactly (profile, mount, the profile revision
after the delete) and the put is conditional, so an at-least-once redelivery writes nothing.
A message without those identifiers is refused rather than recorded under a partial key.

"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra.constants import TABLE_NAME_ENV_VAR
from infra.record_repository import RecordRepository

from shared_utilities import EventTypes, background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

processor = BatchProcessor(event_type=EventType.SQS)


class MalformedPathRemovalEvent(ValueError):
    """The event lacks an identifier the record key needs; retried, then dead-lettered."""


def _repository() -> RecordRepository:
    return RecordRepository(os.environ[TABLE_NAME_ENV_VAR])


def process_event(detail_type: str, detail: dict[str, Any]) -> bool:
    """Record one removal. ``True`` when a row was written, ``False`` for a redelivery."""
    if detail_type != EventTypes.PATH_REMOVAL_REQUESTED:
        logger.debug("Ignoring %s", detail_type)
        return False

    tenant_id = detail.get("tenant_id") or ""
    profile_id = detail.get("profile_id") or ""
    mount_id = detail.get("mount_id") or ""
    revision = detail.get("profile_revision")
    if not tenant_id or not profile_id or not mount_id or revision is None:
        raise MalformedPathRemovalEvent(
            "PathRemovalRequested needs tenant_id, profile_id, mount_id and profile_revision "
            f"to be recorded; got tenant={tenant_id!r} profile={profile_id!r} "
            f"mount={mount_id!r} revision={revision!r}"
        )

    removed_paths = [
        {"path": str(p.get("path") or ""), "disposition": str(p.get("disposition") or "")}
        for p in detail.get("removed_paths") or []
        if isinstance(p, dict)
    ]
    written = _repository().record_path_removal(
        tenant_id,
        profile_id=profile_id,
        mount_id=mount_id,
        profile_revision=int(revision),
        attributes={
            "block_id": detail.get("block_id") or "",
            "major": int(detail.get("major") or 0),
            "removed_paths": removed_paths,
            "reindex_required": bool(detail.get("reindex_required")),
            "event_id": detail.get("event_id") or "",
            "performed_by": detail.get("performed_by") or "",
        },
    )
    logger.info(
        "Path removal recorded" if written else "Path removal already recorded",
        extra={
            "tenant_id": tenant_id,
            "profile_id": profile_id,
            "mount_id": mount_id,
            "profile_revision": revision,
            "removed": sum(1 for p in removed_paths if p["disposition"] == "removed"),
        },
    )
    return written


def record_handler(record: SQSRecord) -> None:
    """Handle one SQS-wrapped EventBridge message."""
    body = json.loads(record.body)
    process_event(body.get("detail-type", ""), body.get("detail") or {})


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Record mount-removal plans announced by the profile routes."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
