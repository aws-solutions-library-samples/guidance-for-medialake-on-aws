"""Erase a deleted tenant's saved matches, match state and percolator index, then acknowledge.

    tenants: TenantDeletionRequested ──► EventBridge ──► SQS (+ DLQ) ──► this worker
                                                                            │
        saved-matches rows · match-state rows · search-config rows · saved-matches_{tenant}
                                                                            │
                          TenantDataErased{domain: "search-saved-matches"} ──► Audit's verifier

The work is ``logic.erase_tenant``. Failure handling, per record (partial batch response), like
Auth's projection erasure:

* A record that is not a ``TenantDeletionRequested`` event from the Tenants service, or carries no
  tenant id, can never succeed. It is reported as failed and lands in the dead-letter queue, where
  the alarm makes it visible. It is never acknowledged: an ack for data that was not erased would
  let the verifier pass.
* A run that cannot finish inside the invocation (a large tenant) or meets a DynamoDB or
  OpenSearch error is reported as failed. The redelivery resumes where it stopped, because
  deleted rows are gone from the query.
* The ack is published only after the index is gone. A failed publish fails the record; the
  redelivery erases nothing more and acknowledges again, which the verifier tolerates.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from domain.tenant_erasure import TenantDataErased

try:  # Lambda loads handler.py as a top-level module; the suite imports the package.
    import logic
except ImportError:
    from workers.tenant_erasure import logic

from shared_utilities import background_middleware
from shared_utilities.events import publish_event

logger = Logger()
tracer = Tracer()
metrics = Metrics()

SAVED_MATCHES_TABLE_ENV = "SEARCH_SAVED_MATCHES_TABLE_NAME"
MATCH_STATE_TABLE_ENV = "SEARCH_SAVED_MATCH_STATE_TABLE_NAME"
SEARCH_CONFIG_TABLE_ENV = "SEARCH_CONFIG_TABLE_NAME"
TENANT_DELETION_REQUESTED = "TenantDeletionRequested"
TENANTS_SOURCE = "media-lake.tenants"

#: Stop starting pages when less than this is left, so the last batch and the ack fit.
SAFETY_MARGIN_MS = 20_000


def _table(env_name: str) -> Any:
    return boto3.resource("dynamodb").Table(os.environ[env_name])


def _client() -> Any:
    from infra.search_gateway import _client as search_client

    return search_client()


def _count(name: str, value: int = 1) -> None:
    metrics.add_metric(name=name, unit=MetricUnit.Count, value=value)


def tenant_of(envelope: Any) -> str:
    """The tenant of a ``TenantDeletionRequested`` event. Raises ``ValueError`` otherwise."""
    if not isinstance(envelope, dict):
        raise ValueError("message body must be a JSON object")
    if envelope.get("detail-type") != TENANT_DELETION_REQUESTED:
        raise ValueError(f"unexpected detail-type {envelope.get('detail-type')!r}")
    if envelope.get("source") != TENANTS_SOURCE:
        raise ValueError(f"{TENANT_DELETION_REQUESTED} must come from {TENANTS_SOURCE}")
    detail = envelope.get("detail")
    tenant_id = detail.get("tenant_id") if isinstance(detail, dict) else None
    if not isinstance(tenant_id, str) or not tenant_id:
        raise ValueError("detail.tenant_id must be a non-empty string")
    return tenant_id


def process(envelope: Any, *, context: LambdaContext | None) -> logic.Erased:
    """Erase the event's tenant and acknowledge.

    Raises:
        ValueError: The event is unusable (includes ``logic.InvalidTenant``).
        logic.ErasureIncomplete: Out of time; the redelivery resumes.
        Exception: A storage, OpenSearch or publish failure.
    """
    tenant_id = tenant_of(envelope)

    def has_time() -> bool:
        return context is None or context.get_remaining_time_in_millis() > SAFETY_MARGIN_MS

    erased = logic.erase_tenant(
        tenant_id,
        saved_matches_table=_table(SAVED_MATCHES_TABLE_ENV),
        match_state_table=_table(MATCH_STATE_TABLE_ENV),
        search_config_table=_table(SEARCH_CONFIG_TABLE_ENV),
        client=_client(),
        has_time=has_time,
    )
    ack = TenantDataErased(
        tenant_id=tenant_id,
        counts=erased.counts(),
        erased_at=datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )
    if publish_event(ack) is None:
        # ``publish_event`` swallows a failed publish and returns None. Treat it as a failure:
        # an unacknowledged erasure must not look finished.
        raise RuntimeError("TenantDataErased could not be published")
    return erased


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        message_id = record.get("messageId", "")
        try:
            erased = process(json.loads(record.get("body") or ""), context=context)
        except logic.ErasureIncomplete as exc:
            logger.warning(
                "Erasure ran out of time; the redelivery resumes", extra={"reason": str(exc)}
            )
            _count("SavedMatchErasureResumed")
            failures.append({"itemIdentifier": message_id})
            continue
        except ValueError as exc:  # includes bad JSON and an invalid tenant
            logger.error(
                "Unusable erasure event; leaving it for the dead-letter queue",
                extra={"message_id": message_id, "reason": str(exc)},
            )
            _count("SavedMatchErasureMalformed")
            failures.append({"itemIdentifier": message_id})
            continue
        except Exception:
            logger.exception("Saved-match erasure failed", extra={"message_id": message_id})
            _count("SavedMatchErasureFailed")
            failures.append({"itemIdentifier": message_id})
            continue
        _count("SavedMatchErasureAcknowledged")
        _count("SavedMatchRowsErased", erased.saved_match_rows)
        _count("SavedMatchStateRowsErased", erased.match_state_rows)
        _count("SearchConfigRowsErased", erased.search_config_rows)
    return {"batchItemFailures": failures}
