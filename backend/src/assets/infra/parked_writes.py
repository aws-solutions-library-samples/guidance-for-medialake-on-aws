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

**No tombstone check.** The indexes service owns the tenant's ``CONTENTINDEX`` row, and this
service may not read another service's table. A write for an erased tenant therefore keeps
failing with ``index_not_found`` and reaches the DLQ at the end of its window instead of
being dropped early. Nothing is written for that tenant either way.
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


def on_write_failure(
    error: BaseException,
    body: Mapping[str, Any],
    *,
    tenant_id: str,
    previous: shared.ParkedEnvelope | None = None,
    metrics: Any = None,
) -> ParkOutcome:
    """Park or re-raise one failed assets index write.

    Returns ``PARK`` when the message was parked (the caller is finished with it); raises
    ``error`` when it is not a missing index or its window has run out.
    """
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
        send=lambda payload: _client().send_message(QueueUrl=url, MessageBody=payload),
        previous=previous,
        metrics=metrics,
    )
