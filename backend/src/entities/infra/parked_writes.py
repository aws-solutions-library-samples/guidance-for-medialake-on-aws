"""The entity indexer's parked-write adapter: the parked queue's client.

A write that reaches a missing ``entities_{t}`` index fails with ``index_not_found``,
because ``action.auto_create_index`` excludes the family. The message is parked on the
indexer's parked queue and retried for up to 24 hours, then dead-lettered. The decision is
``shared_utilities.parked_writes.handle_failure``.

**One send, then SQS retries.** A parked message that fails again is raised, not re-sent:
the parked queue redelivers it after its 15-minute visibility timeout and its redrive (96
receives) dead-letters it at the end of the window.

**No tombstone check, but the tenant lifecycle row.** The indexes service owns the tenant's
``CONTENTINDEX`` row, and this service may not read another service's table. The entities
erasure worker flips its own tenant lifecycle row to ``deleted`` before it removes anything,
and a missing-index write for such a tenant is dropped (INFO). Any other tenant keeps the
park and retry, and reaches the DLQ at the end of the window if the index never appears.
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
    from infra.repositories import EntityRepository

    return EntityRepository().tenant_erasing(tenant_id)


def on_write_failure(
    error: BaseException,
    body: Mapping[str, Any],
    *,
    tenant_id: str,
    previous: shared.ParkedEnvelope | None = None,
    metrics: Any = None,
) -> ParkOutcome:
    """Park, drop or re-raise one failed entities index write.

    A missing index for a deleted or erasing tenant is dropped at INFO: the erasure removed
    it on purpose. Any other tenant keeps the park and retry.
    """
    if tenant_id and is_index_not_found(error) and _tenant_erasing(tenant_id):
        logger.info(
            "Index is gone because the tenant is being erased; dropping the write",
            extra={"tenant_id": tenant_id, "family": Family.ENTITIES.value},
        )
        return ParkOutcome.DROP
    if previous is not None:
        raise error
    url = shared.queue_url(PARKED_QUEUE_ENV)
    return shared.handle_failure(
        error,
        body,
        tenant=tenant_id,
        family=Family.ENTITIES,
        row=None,
        send=lambda payload: send_message(
            url, payload, tenant_id=tenant_id or PLATFORM_TENANT, client=_client()
        ),
        previous=previous,
        metrics=metrics,
    )
