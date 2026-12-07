"""Step Replay Pointer + Invalidation repository.

Folds asset-centric replay state **into the existing Pipeline Executions
table** — no new table. Item families:

Step Replay Pointer (replaces the legacy Step Output Cache):
    PK = TENANT#{tenant_id}#ENV#{environment}#ASSET#{asset_id}
    SK = REPLAY#STEP#{identity_hash}

    ``identity_hash`` is the composite ``stepReplayKey`` computed
    by :func:`domain.step_reuse.compute_identity_hash` — it already folds
    in the asset checksum, step digest (code identity), resolved config
    digest, and declared input-set digest, so one deterministic SK is a
    point read. Component digests are stored as separate attributes for
    queryability and miss-debugging.

Invalidation record (immutable):
    PK = TENANT#{tenant_id}#ENV#{environment}#INVALIDATION
    SK = {scope}#{target}#{issued_at}

Tenancy: every key is tenant-partitioned (NFR-P2-6) — cross-tenant reuse
is structurally unrepresentable because the tenant id is baked into both
the PK and the identity hash.

Pointer advancement: conditional ``UpdateItem`` guarded on
``latestCompletedAt < :completed_at`` so concurrent/out-of-order
completions never interleave into a torn pointer, and a stale retry can
never clobber a newer result. **Failed steps never write pointers**
 — callers only invoke :meth:`advance_pointer` on success.
"""

from __future__ import annotations

from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from domain.step_reuse import ReplayPointer

logger = Logger(child=True)

# Module-level singleton — reused across warm invocations
_dynamodb = boto3.resource("dynamodb")

_POINTER_SK_PREFIX = "REPLAY#STEP#"


def _pointer_to_item(pointer: ReplayPointer) -> dict[str, Any]:
    """Convert a ReplayPointer to its DynamoDB item."""
    item: dict[str, Any] = {
        "PK": ReplayPointerRepository.pointer_pk(
            pointer.tenant_id, pointer.environment, pointer.asset_id
        ),
        "SK": f"{_POINTER_SK_PREFIX}{pointer.identity_hash}",
        "entityType": "StepReplayPointer",
        "stepReplayKey": pointer.identity_hash,
        "tenant_id": pointer.tenant_id,
        "environment": pointer.environment,
        "asset_id": pointer.asset_id,
        "node_type": pointer.node_type,
        "node_version": pointer.node_version,
        "latestSuccessfulStepManifestUri": pointer.output_manifest_uri,
        "latestSuccessfulExecutionId": pointer.execution_id,
        "latestCompletedAt": pointer.completed_at or pointer.created_at,
        "status": "SUCCEEDED",
        "invalidated": pointer.invalidated,
    }
    optional = {
        "created_at": pointer.created_at,
        "pipeline_id": pointer.pipeline_id,
        "pipelineDigest": pointer.pipeline_digest,
        "stepName": pointer.step_name,
        "node_run_id": pointer.node_run_id,
        "assetChecksum": pointer.asset_checksum,
        "stepDigest": pointer.step_digest,
        "resolvedStepConfigDigest": pointer.resolved_config_digest,
        "declaredInputSetDigest": pointer.declared_input_set_digest,
        "invalidated_at": pointer.invalidated_at,
        "invalidated_by": pointer.invalidated_by,
        "invalidation_reason": pointer.invalidation_reason,
    }
    for key, value in optional.items():
        if value:
            item[key] = value
    # GSI1 overload for admin/pipeline listing.
    if pointer.pipeline_id:
        item["GSI1PK"] = (
            f"TENANT#{pointer.tenant_id}#ENV#{pointer.environment}#PIPELINE#{pointer.pipeline_id}"
        )
        item["GSI1SK"] = f"REPLAY#STEP#{pointer.completed_at or pointer.created_at}"
    return item


def _pointer_from_item(item: dict[str, Any]) -> ReplayPointer:
    """Convert a pointer DynamoDB item back to a ReplayPointer."""
    return ReplayPointer(
        identity_hash=item.get("stepReplayKey") or item["SK"].removeprefix(_POINTER_SK_PREFIX),
        tenant_id=item.get("tenant_id", ""),
        environment=item.get("environment", ""),
        asset_id=item.get("asset_id", ""),
        node_type=item.get("node_type", ""),
        node_version=item.get("node_version", ""),
        output_manifest_uri=item.get("latestSuccessfulStepManifestUri", ""),
        created_at=item.get("created_at", ""),
        completed_at=item.get("latestCompletedAt", ""),
        pipeline_id=item.get("pipeline_id", ""),
        pipeline_digest=item.get("pipelineDigest", ""),
        step_name=item.get("stepName", ""),
        execution_id=item.get("latestSuccessfulExecutionId", ""),
        node_run_id=item.get("node_run_id", ""),
        asset_checksum=item.get("assetChecksum", ""),
        step_digest=item.get("stepDigest", ""),
        resolved_config_digest=item.get("resolvedStepConfigDigest", ""),
        declared_input_set_digest=item.get("declaredInputSetDigest", ""),
        status=item.get("status", "SUCCEEDED"),
        invalidated=bool(item.get("invalidated", False)),
        invalidated_at=item.get("invalidated_at"),
        invalidated_by=item.get("invalidated_by"),
        invalidation_reason=item.get("invalidation_reason"),
    )


class ReplayPointerRepository:
    """DynamoDB adapter for replay pointers + invalidation records.

    Shares the Pipeline Executions table (decision B). All operations are
    tenant-partitioned; no method accepts a raw PK from callers.
    """

    def __init__(self, table_name: str) -> None:
        self._table = _dynamodb.Table(table_name)

    # ------------------------------------------------------------------
    # Key helpers
    # ------------------------------------------------------------------

    @staticmethod
    def pointer_pk(tenant_id: str, environment: str, asset_id: str) -> str:
        """Asset-centric partition key."""
        return f"TENANT#{tenant_id}#ENV#{environment}#ASSET#{asset_id}"

    @staticmethod
    def invalidation_pk(tenant_id: str, environment: str) -> str:
        """Invalidation-audit partition key."""
        return f"TENANT#{tenant_id}#ENV#{environment}#INVALIDATION"

    # ------------------------------------------------------------------
    # Write path — pointer advancement
    # ------------------------------------------------------------------

    def advance_pointer(self, pointer: ReplayPointer) -> bool:
        """Advance the pointer by conditional write — success path only.

        Only moves **forward in time**: the write succeeds when the item
        doesn't exist yet or ``latestCompletedAt < pointer.completed_at``.
        A stale retry or out-of-order completion loses the condition and
        is dropped (returns ``False``) — never a torn pointer.

        Also (re)sets ``invalidated=False``: a later successful execution
        with the same key naturally supersedes a soft invalidation.

        Returns:
            True when the pointer advanced, False when a newer pointer
            already existed (condition failed).
        """
        item = _pointer_to_item(pointer)
        completed_at = item["latestCompletedAt"]
        pk, sk = item.pop("PK"), item.pop("SK")
        # ``invalidated`` is set explicitly below (advancement clears it).
        item.pop("invalidated", None)

        update_parts = []
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        for i, (attr, value) in enumerate(item.items()):
            names[f"#a{i}"] = attr
            values[f":v{i}"] = value
            update_parts.append(f"#a{i} = :v{i}")
        # Advancement always clears invalidation (self-clearing).
        names["#inv"] = "invalidated"
        values[":false"] = False
        update_parts.append("#inv = :false")
        values[":c"] = completed_at

        try:
            self._table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression="SET " + ", ".join(update_parts),
                ConditionExpression=(
                    "attribute_not_exists(latestCompletedAt) OR latestCompletedAt < :c"
                ),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                logger.info(
                    "Replay pointer not advanced — newer pointer exists",
                    extra={"identity_hash": pointer.identity_hash},
                )
                return False
            raise
        return True

    # ------------------------------------------------------------------
    # Read path — lookup by identity hash
    # ------------------------------------------------------------------

    def get_pointer(
        self,
        tenant_id: str,
        environment: str,
        asset_id: str,
        identity_hash: str,
    ) -> ReplayPointer | None:
        """Point-read a Step Replay Pointer by its composite replay key.

        Eligibility is the reader's call (TTL is hygiene, not correctness):
        the node middleware's lookup rejects ``invalidated`` and
        non-``SUCCEEDED`` pointers.
        """
        response = self._table.get_item(
            Key={
                "PK": self.pointer_pk(tenant_id, environment, asset_id),
                "SK": f"{_POINTER_SK_PREFIX}{identity_hash}",
            },
        )
        item = response.get("Item")
        return _pointer_from_item(item) if item else None

    def list_pointers_for_asset(
        self,
        tenant_id: str,
        environment: str,
        asset_id: str,
    ) -> list[ReplayPointer]:
        """List every step replay pointer for one asset (admin/invalidation)."""
        pointers: list[ReplayPointer] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": (
                Key("PK").eq(self.pointer_pk(tenant_id, environment, asset_id))
                & Key("SK").begins_with(_POINTER_SK_PREFIX)
            ),
        }
        while True:
            response = self._table.query(**kwargs)
            pointers.extend(_pointer_from_item(i) for i in response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return pointers
            kwargs["ExclusiveStartKey"] = last_key

    # ------------------------------------------------------------------
    # Soft invalidation
    # ------------------------------------------------------------------

    def put_invalidation_record(
        self,
        tenant_id: str,
        environment: str,
        record: dict[str, Any],
    ) -> dict[str, Any]:
        """Write an **immutable** invalidation audit record.

        The SK embeds the scope, target, and issue timestamp; the put is
        conditional on the item not existing, so a record can never be
        overwritten (update/delete of audit history is a programming
        error and fails conditionally).
        """
        scope = str(record.get("scope", "unknown")).upper()
        target = (
            record.get("identity_hash")
            or record.get("asset_id")
            or record.get("node_type")
            or record.get("pipeline_id")
            or "ALL"
        )
        issued_at = record["invalidated_at"]
        item = {
            "PK": self.invalidation_pk(tenant_id, environment),
            "SK": f"{scope}#{target}#{issued_at}",
            "entityType": "ReplayInvalidation",
            "tenant_id": tenant_id,
            "environment": environment,
            "scope": record.get("scope", "unknown"),
            "targetValue": target,
            "issuedBy": record.get("invalidated_by", ""),
            "reason": record.get("reason", ""),
            "issuedAt": issued_at,
        }
        for key in ("identity_hash", "asset_id", "node_type", "pipeline_id"):
            if record.get(key):
                item[key] = record[key]
        self._table.put_item(
            Item=item,
            ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
        )
        return item

    def list_invalidation_records(
        self,
        tenant_id: str,
        environment: str,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List invalidation audit records, newest-issued last (SK order)."""
        response = self._table.query(
            KeyConditionExpression=Key("PK").eq(self.invalidation_pk(tenant_id, environment)),
            Limit=limit,
        )
        return list(response.get("Items", []))

    def mark_pointer_invalidated(
        self,
        pointer: ReplayPointer,
        *,
        invalidated_by: str,
        reason: str,
        invalidated_at: str,
    ) -> None:
        """Soft-invalidate one pointer — sets the flag, destroys nothing."""
        self._table.update_item(
            Key={
                "PK": self.pointer_pk(pointer.tenant_id, pointer.environment, pointer.asset_id),
                "SK": f"{_POINTER_SK_PREFIX}{pointer.identity_hash}",
            },
            UpdateExpression=(
                "SET invalidated = :t, invalidated_at = :at, "
                "invalidated_by = :by, invalidation_reason = :r"
            ),
            ExpressionAttributeValues={
                ":t": True,
                ":at": invalidated_at,
                ":by": invalidated_by,
                ":r": reason,
            },
        )

    def invalidate_matching_pointers(
        self,
        tenant_id: str,
        environment: str,
        *,
        identity_hash: str | None = None,
        asset_id: str | None = None,
        node_type: str | None = None,
        pipeline_id: str | None = None,
        invalidated_by: str,
        reason: str,
        invalidated_at: str,
    ) -> int:
        """Set ``invalidated=true`` on every pointer matching the scope.

        Scopes: by ``identity_hash`` (requires ``asset_id`` for
        the partition), by ``asset_id``, by ``node_type``, or by
        ``pipeline_id``. Asset-scoped sweeps are partition queries; the
        node-type/pipeline scopes use the GSI1 pipeline view when
        available and fall back to a filtered scan of pointer items
        (admin-frequency operation — soundness over speed).

        Returns:
            The number of pointers invalidated.
        """
        matched: list[ReplayPointer] = []

        if asset_id and identity_hash:
            pointer = self.get_pointer(tenant_id, environment, asset_id, identity_hash)
            if pointer:
                matched.append(pointer)
        elif asset_id:
            matched.extend(self.list_pointers_for_asset(tenant_id, environment, asset_id))
            if node_type:
                matched = [p for p in matched if p.node_type == node_type]
        else:
            # Tenant-wide sweep by node_type / pipeline_id / identity_hash.
            matched.extend(
                self._scan_pointers(
                    tenant_id,
                    environment,
                    identity_hash=identity_hash,
                    node_type=node_type,
                    pipeline_id=pipeline_id,
                )
            )

        count = 0
        for pointer in matched:
            if pointer.invalidated:
                continue
            self.mark_pointer_invalidated(
                pointer,
                invalidated_by=invalidated_by,
                reason=reason,
                invalidated_at=invalidated_at,
            )
            count += 1
        return count

    def _scan_pointers(
        self,
        tenant_id: str,
        environment: str,
        *,
        identity_hash: str | None = None,
        node_type: str | None = None,
        pipeline_id: str | None = None,
    ) -> list[ReplayPointer]:
        """Filtered scan for tenant-wide invalidation sweeps (admin-only path)."""
        filter_expr = (
            Attr("entityType").eq("StepReplayPointer")
            & Attr("tenant_id").eq(tenant_id)
            & Attr("environment").eq(environment)
        )
        if identity_hash:
            filter_expr = filter_expr & Attr("stepReplayKey").eq(identity_hash)
        if node_type:
            filter_expr = filter_expr & Attr("node_type").eq(node_type)
        if pipeline_id:
            filter_expr = filter_expr & Attr("pipeline_id").eq(pipeline_id)

        pointers: list[ReplayPointer] = []
        kwargs: dict[str, Any] = {"FilterExpression": filter_expr}
        while True:
            response = self._table.scan(**kwargs)
            pointers.extend(_pointer_from_item(i) for i in response.get("Items", []))
            last_key = response.get("LastEvaluatedKey")
            if not last_key:
                return pointers
            kwargs["ExclusiveStartKey"] = last_key
