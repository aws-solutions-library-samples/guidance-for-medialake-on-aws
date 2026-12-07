"""The entity indexer's parked-write adapter: the parked queue's client.

A write that reaches a missing ``entities_{t}`` index fails with ``index_not_found``,
because ``action.auto_create_index`` excludes the family. The message is parked on the
indexer's parked queue and retried for up to 24 hours, then dead-lettered. The decision is
``shared_utilities.parked_writes.handle_failure``.

**One send, then SQS retries.** A parked message that fails again is raised, not re-sent:
the parked queue redelivers it after its 15-minute visibility timeout and its redrive (96
receives) dead-letters it at the end of the window.

**No tombstone check.** The indexes service owns the tenant's ``CONTENTINDEX`` row, and this
service may not read another service's table, so a write for an erased tenant reaches the
DLQ at the end of its window instead of being dropped early.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from shared_utilities import parked_writes as shared
from shared_utilities.content_mapping import Family
from shared_utilities.tenant_index import ParkOutcome

__all__ = ["PARKED_QUEUE_ENV", "on_write_failure", "reset", "unwrap"]

PARKED_QUEUE_ENV = "PARKED_WRITES_QUEUE_URL"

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


def on_write_failure(
    error: BaseException,
    body: Mapping[str, Any],
    *,
    tenant_id: str,
    previous: shared.ParkedEnvelope | None = None,
    metrics: Any = None,
) -> ParkOutcome:
    """Park or re-raise one failed entities index write."""
    if previous is not None:
        raise error
    url = shared.queue_url(PARKED_QUEUE_ENV)
    return shared.handle_failure(
        error,
        body,
        tenant=tenant_id,
        family=Family.ENTITIES,
        row=None,
        send=lambda payload: _client().send_message(QueueUrl=url, MessageBody=payload),
        previous=previous,
        metrics=metrics,
    )
