"""The lane maintenance queue: what a request cannot finish inside itself.

Two messages ride one SQS queue (``LANE_MAINTENANCE_QUEUE_URL``), both delayed:

* ``finish_split_commit`` — sent by the write path just before a split commit is
  staged, 60 s out. A version still ``applying`` that the finisher cannot finish is
  looked at again (the message is re-sent, delayed) until it is older than
  ``lane_applying_stale_seconds``; then it is rolled back and ends ``failed``. By the time it arrives the request has normally applied every
  batch and the worker finds the version at ``production`` and does nothing. After
  a crash it finds ``applying`` and resumes from ``applied`` (
  commits").
* ``sweep_purged_lanes`` — sent after an asset's lanes are purged, 900 s out, naming
  the lanes (the ``LANE#`` directory went with the asset partition, so the message
  has to carry them). A chunk a straggling writer put back between the purge mark
  and the delete is deleted by the sweep.

With no queue configured (tests, a local run) nothing is sent: the write still
applies in-request and the first purge pass still runs; only the backstops are
missing, and that is logged.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

from aws_lambda_powertools import Logger

from shared_utilities.sqs_send import send_message

if TYPE_CHECKING:
    from infra.lane_repository import SplitCommitRef

logger = Logger(child=True)

QUEUE_URL_ENV = "LANE_MAINTENANCE_QUEUE_URL"

#: How long after staging the finisher looks: long enough for a large re-run to apply
#: its batches in-request, short enough that a crashed one is not left half-applied
#: for a reader to notice.
FINISH_DELAY_SECONDS = 60
#: The purge's second sweep (SQS's maximum delay).
SWEEP_DELAY_SECONDS = 900

FINISH_SPLIT_COMMIT = "finish_split_commit"
SWEEP_PURGED_LANES = "sweep_purged_lanes"


def _queue_url() -> str | None:
    return os.environ.get(QUEUE_URL_ENV) or None


def _send(body: dict[str, Any], *, tenant_id: str, delay_seconds: int) -> bool:
    url = _queue_url()
    if url is None:
        logger.warning(
            "lane maintenance queue not configured; backstop not scheduled",
            extra={"type": body.get("type"), "env": QUEUE_URL_ENV},
        )
        return False
    send_message(url, body, tenant_id=tenant_id, delay_seconds=delay_seconds)
    return True


def enqueue_split_finish(ref: SplitCommitRef, *, delay_seconds: int | None = None) -> bool:
    """Schedule the finisher for a split commit. The ``LaneRepository``'s ``finisher``
    callback; the worker calls it again, with a delay, to look again at a version that is not
    done yet (the delay is capped at SQS's maximum)."""
    return _send(
        {
            "type": FINISH_SPLIT_COMMIT,
            "tenantId": ref.tenant_id,
            "assetId": ref.asset_id,
            "namespace": ref.namespace,
            "version": ref.version,
        },
        tenant_id=ref.tenant_id,
        delay_seconds=(
            FINISH_DELAY_SECONDS
            if delay_seconds is None
            else max(1, min(delay_seconds, SWEEP_DELAY_SECONDS))
        ),
    )


def enqueue_purge_sweep(tenant_id: str, asset_id: str, namespaces: list[str]) -> bool:
    """Schedule the second sweep of an asset's purged lanes."""
    if not namespaces:
        return False
    return _send(
        {
            "type": SWEEP_PURGED_LANES,
            "tenantId": tenant_id,
            "assetId": asset_id,
            "namespaces": list(namespaces),
        },
        tenant_id=tenant_id,
        delay_seconds=SWEEP_DELAY_SECONDS,
    )
