"""Queue-stats sampling — AWS adapters (DynamoDB debounce slots + SQS depths).

Companion to ``domain.queue_stats`` (pure logic). Ships in the
domain-connectors layer so both the event-driven sampler worker and the
scheduled liveness probe share one implementation.

Debounce/trailing state lives on the connector INFO item:
- ``queue_stats_sampled_at`` (epoch ms) — conditional-write slot; at most one
  event-driven sample per connector per ``DEBOUNCE_MS``.
- ``queue_stats_trailing`` (bool) — at most ONE trailing resample pending per
  connector at a time (set by the first debounce loser, cleared when it fires).

All reads are best-effort: an unreadable queue samples as 0 (matching the
health endpoints' behavior) rather than failing the sweep.
"""

from __future__ import annotations

from typing import Any

from botocore.exceptions import ClientError

try:  # pragma: no cover - runtime path (domain layer unpacks at root)
    from domain.keys import connector_pk
except ImportError:  # pragma: no cover - test path (backend/src root)
    from connectors.domain.keys import connector_pk


def _is_conditional_failure(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code", "") == "ConditionalCheckFailedException"


def try_acquire_sample_slot(
    connectors_table: Any,
    tenant_id: str,
    connector_id: str,
    *,
    now_ms: int,
    interval_ms: int,
) -> dict[str, Any] | None:
    """Claim the debounce slot; returns the FULL item on a win, ``None`` on a loss.

    Wins when no sample was taken in the last ``interval_ms`` (pass 0 to force,
    e.g. for a trailing resample). The win also clears ``queue_stats_trailing``
    so a subsequent burst can schedule a fresh trailing sample. ``ALL_NEW``
    returns the item in the same round trip — the caller needs its queue URLs.

    ``attribute_exists(PK)`` guards against DynamoDB's upsert semantics: without
    it, a late trigger (e.g. the delayed trailing marker) for a just-deleted
    connector would CREATE a phantom item carrying only the debounce fields and
    publish bogus all-zero gauges. With the guard, a missing item loses the slot.
    """
    try:
        resp = connectors_table.update_item(
            Key={"PK": connector_pk(tenant_id, connector_id), "SK": "INFO"},
            UpdateExpression=("SET queue_stats_sampled_at = :now, queue_stats_trailing = :false"),
            ConditionExpression=(
                "attribute_exists(PK) AND "
                "(attribute_not_exists(queue_stats_sampled_at)"
                " OR queue_stats_sampled_at <= :cutoff)"
            ),
            ExpressionAttributeValues={
                ":now": now_ms,
                ":cutoff": now_ms - interval_ms,
                ":false": False,
            },
            ReturnValues="ALL_NEW",
        )
        return resp.get("Attributes")
    except ClientError as exc:
        if _is_conditional_failure(exc):
            return None
        raise


def try_mark_trailing(connectors_table: Any, tenant_id: str, connector_id: str) -> bool:
    """Mark a trailing resample as pending; True only for the FIRST loser.

    Conditional on the flag being absent/false so a burst of debounce losers
    schedules exactly one trailing message (the winner-side clear in
    ``try_acquire_sample_slot`` re-arms it for the next burst).
    ``attribute_exists(PK)`` prevents upserting a phantom item for a
    just-deleted connector (same rationale as ``try_acquire_sample_slot``).
    """
    try:
        connectors_table.update_item(
            Key={"PK": connector_pk(tenant_id, connector_id), "SK": "INFO"},
            UpdateExpression="SET queue_stats_trailing = :true",
            ConditionExpression=(
                "attribute_exists(PK) AND "
                "(attribute_not_exists(queue_stats_trailing) OR queue_stats_trailing = :false)"
            ),
            ExpressionAttributeValues={":true": True, ":false": False},
        )
        return True
    except ClientError as exc:
        if _is_conditional_failure(exc):
            return False
        raise


def sample_depths(sqs_client: Any, item: dict[str, Any]) -> dict[str, int]:
    """Read live depths for the connector's ingestion queue + both DLQ tiers.

    Missing/unreadable queues sample as 0 (best-effort, mirroring
    ``manage_health``) so one bad queue never blocks the others.
    """
    depths = {"queue_depth": 0, "sqs_dlq_depth": 0, "lambda_dlq_depth": 0}
    for attr_key, stat_key in (
        ("sqs_queue_url", "queue_depth"),
        ("dlq_tier1_url", "sqs_dlq_depth"),
        ("dlq_tier2_url", "lambda_dlq_depth"),
    ):
        url = item.get(attr_key)
        if not url:
            continue
        try:
            attrs = sqs_client.get_queue_attributes(
                QueueUrl=url,
                AttributeNames=["ApproximateNumberOfMessages"],
            )["Attributes"]
            depths[stat_key] = int(attrs.get("ApproximateNumberOfMessages", 0))
        except Exception:  # noqa: BLE001 — best-effort; cross-account 403 / missing queue
            pass
    return depths


def count_human_review(hr_table: Any, tenant_id: str, connector_id: str) -> int:
    """Pending Human Review items for the connector (0 on any error)."""
    if hr_table is None:
        return 0
    from boto3.dynamodb.conditions import Key

    try:
        resp = hr_table.query(
            KeyConditionExpression=Key("PK").eq(connector_pk(tenant_id, connector_id))
            & Key("SK").begins_with("HUMAN_REVIEW#"),
            Select="COUNT",
        )
        return resp.get("Count", 0)
    except Exception:  # noqa: BLE001 — best-effort per docstring; never fails the sample
        return 0


def stamp_queue_stats(
    connectors_table: Any,
    tenant_id: str,
    connector_id: str,
    stats: dict[str, Any],
) -> None:
    """Persist the sampled stats map on the item (for list/detail initial paint).

    Deliberately does NOT touch ``updated_at``/``updated_by`` — a background
    gauge sample is not a user edit and must not churn the card's
    "last updated" display.
    """
    connectors_table.update_item(
        Key={"PK": connector_pk(tenant_id, connector_id), "SK": "INFO"},
        UpdateExpression="SET queue_stats = :s",
        ExpressionAttributeValues={":s": stats},
    )
