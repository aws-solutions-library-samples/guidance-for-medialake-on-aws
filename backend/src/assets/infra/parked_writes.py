"""The assets indexers' parked-write adapter: the parked queue's client.

A write that reaches a missing ``assets_{t}`` index fails with ``index_not_found``, because
``action.auto_create_index`` excludes the family: the write never creates a dynamic index,
and a late write can never bring back a deleted tenant's index. The message is parked on
the indexers' parked queue and retried for up to 24 hours, then dead-lettered. The decision
is ``shared_utilities.parked_writes.handle_failure``.

**One send, then SQS retries.** The first failure sends the message to the parked queue. A
parked message that fails again is raised, not re-sent: the parked queue redelivers it
after its 15-minute visibility timeout, and its redrive policy (96 receives) dead-letters it
at the end of the 24-hour window. Re-sending would need a queue delivery delay to avoid a
tight retry loop, and would restart the receive count each time.

**No tombstone check, but an erasure marker.** The indexes service owns the tenant's
``CONTENTINDEX`` row, and this service may not read another service's table. The assets
erasure worker writes its own marker row (``keys.tenant_erasing_key``) before it deletes
anything, and a missing-index write for a tenant with that marker is dropped (INFO), never
parked or raised: the erasure removed the index on purpose. Any other tenant keeps the park
and retry above, and reaches the DLQ at the end of its window if the index never appears.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities import parked_writes as shared
from shared_utilities.content_mapping import Family
from shared_utilities.sqs_send import PLATFORM_TENANT, send_message
from shared_utilities.tenant_index import ParkOutcome, is_index_not_found

__all__ = ["PARKED_QUEUE_ENV", "on_write_failure", "reset", "unwrap"]

PARKED_QUEUE_ENV = "PARKED_WRITES_QUEUE_URL"

logger = Logger(child=True)

_sqs: Any | None = None

#: Re-exported so an indexer reads one module.
unwrap = shared.unwrap


def reset() -> None:
    """Drop the cached client. For tests."""
    global _sqs
    _sqs = None


def _client() -> Any:
    global _sqs
    if _sqs is None:
        import boto3

        _sqs = boto3.client("sqs", region_name=os.environ.get("AWS_REGION"))
    return _sqs


def _tenant_erasing(tenant_id: str) -> bool:
    from infra.repositories import AssetRepository

    return AssetRepository(os.environ.get("ASSETS_TABLE_NAME", "")).tenant_erasing(tenant_id)


def on_write_failure(
    error: BaseException,
    body: Mapping[str, Any],
    *,
    tenant_id: str,
    previous: shared.ParkedEnvelope | None = None,
    metrics: Any = None,
) -> ParkOutcome:
    """Park or re-raise one failed assets index write.

    Returns ``PARK`` when the message was parked (the caller is finished with it) and
    ``DROP`` when the tenant's erasure has begun: its index is gone on purpose, so the write
    is discarded at INFO. Raises ``error`` when it is not a missing index or its window has
    run out.
    """
    if tenant_id and is_index_not_found(error) and _tenant_erasing(tenant_id):
        logger.info(
            "Index is gone because the tenant is being erased; dropping the write",
            extra={"tenant_id": tenant_id, "family": Family.ASSETS.value},
        )
        return ParkOutcome.DROP
    if previous is not None:
        # Already parked: let the parked queue's visibility timeout and redrive do the
        # retrying (see the module docstring).
        raise error
    url = shared.queue_url(PARKED_QUEUE_ENV)
    return shared.handle_failure(
        error,
        body,
        tenant=tenant_id,
        family=Family.ASSETS,
        row=None,
        send=lambda payload: send_message(
            url, payload, tenant_id=tenant_id or PLATFORM_TENANT, client=_client()
        ),
        previous=previous,
        metrics=metrics,
    )
