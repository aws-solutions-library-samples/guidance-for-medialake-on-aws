"""Lambda handler body for a name-history relay worker.

Each owner service ships a two-line ``workers/name_history_relay/handler.py``
that re-exports :func:`handler`; the stream wiring is
``infra/constructs/domain/name_history_relay.py``. Partial-batch reporting: a
record whose announcement fails is returned in ``batchItemFailures`` so only it
is retried (and eventually lands on the DLQ), while the rest of the batch is
acknowledged.
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger

from shared_utilities.name_history import relay_stream_records

logger = Logger(child=True)


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    failures: list[dict[str, str]] = []
    announced = 0
    for record in event.get("Records") or []:
        try:
            announced += relay_stream_records([record])
        except Exception:
            sequence = (record.get("dynamodb") or {}).get("SequenceNumber")
            logger.exception("name-history relay failed", extra={"sequence_number": sequence})
            if sequence:
                failures.append({"itemIdentifier": sequence})
            else:  # no sequence number means the whole batch must retry
                raise
    if announced:
        logger.info("name-history announced", extra={"count": announced})
    return {"batchItemFailures": failures}
