"""DynamoDB repository for the dedicated duplicate-review store.

A quarantined ``link_and_review`` candidate is NOT a full Asset — it lives here, in its
own tenant-partitioned table, separate from both the main asset model and the DLQ Human
Review store, and is invisible to every app surface until a human promotion.

    PK = TENANT#{tenantId}#REVIEW#{candidateId}   SK = CANDIDATE
    GSI1PK = TENANT#{tenantId}#REVIEW             GSI1SK = {created_at}#{candidateId}  (listing)

Business attributes are snake_case; structural keys (PK/SK/GSI*) are UPPERCASE. A bounded
TTL (``purge_at``) backs the escalation window.
"""

from __future__ import annotations

import time

import boto3
from boto3.dynamodb.conditions import Attr, Key
from infra import keys

#: Bounded review window: a pending candidate carries a ``purge_at`` TTL so
#: unresolved reviews cannot pile up unattended. The matching pending LOCPTR/HASHCLAIM
#: guards in the assets table carry the same TTL, so an expired candidate releases its
#: identity holds (a future re-ingest is not silently suppressed forever).
DUPLICATE_REVIEW_TTL_DAYS = 30
_TTL_SECONDS = DUPLICATE_REVIEW_TTL_DAYS * 86_400


def review_purge_at(now: float | None = None) -> int:
    """Epoch-seconds TTL for a duplicate-review hold (now + the bounded review window)."""
    return int((now if now is not None else time.time()) + _TTL_SECONDS)


class ReviewRepository:
    """DynamoDB adapter for the duplicate-review store."""

    _dynamodb = None

    def __init__(self, table_name: str) -> None:
        self._table_name = table_name
        if ReviewRepository._dynamodb is None:
            ReviewRepository._dynamodb = boto3.resource("dynamodb")
        self._table = ReviewRepository._dynamodb.Table(table_name)

    def put_candidate(self, tenant_id: str, candidate: dict) -> None:
        """Write a quarantined candidate. ``candidate`` carries at least ``candidate_id`` and
        the dedup-context snapshot (effective config, matched canonical, decision inputs).

        A bounded ``purge_at`` TTL (the review window) is stamped when the caller did not
        supply one, so pending reviews are auto-expired rather than accumulating unbounded.
        """
        candidate_id = candidate["candidate_id"]
        created_at = candidate.get("created_at", "")
        item = {
            **{k: v for k, v in candidate.items() if v is not None},
            "PK": keys.review_candidate_pk(tenant_id, candidate_id),
            "SK": keys.sk_review_candidate(),
            "entity_type": "review_candidate",
            "tenant_id": tenant_id,
            "status": candidate.get("status", "pending"),
            "purge_at": candidate.get("purge_at") or review_purge_at(),
            "GSI1PK": keys.gsi1_review(tenant_id),
            "GSI1SK": f"{created_at}#{candidate_id}",
        }
        self._table.put_item(Item=item)

    def list_candidates(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        limit: int = 50,
        cursor: dict | None = None,
    ) -> tuple[list[dict], dict | None]:
        """List a tenant's review candidates newest-first, served from the review store.

        Tenant-isolated (GSI1 partition ``TENANT#{tenant}#REVIEW``), cursor-paginated, with an
        optional ``status`` filter. Never reads the search index and never crosses tenants.
        """
        kwargs: dict = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(keys.gsi1_review(tenant_id)),
            "ScanIndexForward": False,  # GSI1SK = {created_at}#{id} → newest first
            "Limit": limit,
        }
        if status:
            kwargs["FilterExpression"] = Attr("status").eq(status)
        if cursor:
            kwargs["ExclusiveStartKey"] = cursor
        resp = self._table.query(**kwargs)
        return resp.get("Items", []), resp.get("LastEvaluatedKey")

    def update_candidate(
        self,
        tenant_id: str,
        candidate_id: str,
        updates: dict,
        *,
        expected_status: str | None = None,
    ) -> dict:
        """Apply field updates to a candidate, optionally guarded by its current ``status``.

        ``expected_status`` provides optimistic concurrency for a resolution transition
        (e.g. ``pending`` → ``resolved``); a mismatch raises ``ValueError`` so a double
        resolution cannot double-apply. Returns the updated attributes.
        """
        set_parts: list[str] = []
        names: dict[str, str] = {}
        values: dict = {}
        for idx, (key, value) in enumerate(updates.items()):
            names[f"#f{idx}"] = key
            values[f":v{idx}"] = value
            set_parts.append(f"#f{idx} = :v{idx}")
        kwargs: dict = {
            "Key": {
                "PK": keys.review_candidate_pk(tenant_id, candidate_id),
                "SK": keys.sk_review_candidate(),
            },
            "UpdateExpression": "SET " + ", ".join(set_parts),
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
            "ReturnValues": "ALL_NEW",
        }
        if expected_status is not None:
            names["#st"] = "status"
            values[":expected"] = expected_status
            kwargs["ConditionExpression"] = "#st = :expected"
        try:
            resp = self._table.update_item(**kwargs)
        except self._table.meta.client.exceptions.ConditionalCheckFailedException as exc:
            raise ValueError(
                f"review candidate {candidate_id} is not in the expected status "
                f"'{expected_status}' (already resolved?)"
            ) from exc
        return resp.get("Attributes", {})

    def get_candidate(self, tenant_id: str, candidate_id: str) -> dict | None:
        resp = self._table.get_item(
            Key={
                "PK": keys.review_candidate_pk(tenant_id, candidate_id),
                "SK": keys.sk_review_candidate(),
            },
            ConsistentRead=True,
        )
        return resp.get("Item")
