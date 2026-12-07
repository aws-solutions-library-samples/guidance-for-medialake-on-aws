"""DynamoDB repository for VECTOR_INDEX records — Config table, single-table design.

Keys are built by :mod:`infra.vector_keys`, never inline. Every mutating operation
is optimistic-concurrency guarded, and there is deliberately **no** ``delete_item``
anywhere in this module: a hard delete of an index record makes the vectors it
addressed unreachable with no record of what they were, so retirement is a status
transition plus a TTL.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.vector_index import IndexStatus, VectorIndex, validate_index_status_transition
from infra.vector_keys import (
    INDEX_SEQUENCE_SK,
    index_gsi1pk,
    index_gsi1sk,
    index_pk,
    index_sk,
)

from shared_utilities.dynamo_utils import floats_to_decimal, strip_dynamo_keys
from shared_utilities.exceptions import ConflictError, NotFoundError
from shared_utilities.pagination import decode_cursor, encode_cursor

logger = Logger(child=True)

__all__ = ["VectorIndexRepository"]

#: Lazily-created resource — see :func:`_resource`.
_dynamodb: Any = None


def _resource():
    """Lazily create the DynamoDB resource, once per execution context.

    Deliberately NOT a module-level ``boto3.resource(...)`` call. That binds
    credentials at *import* time, which breaks under ``moto``: the resource is
    created before ``mock_aws`` patches anything, so every call fails with
    ``UnrecognizedClientException``. That is exactly why the sibling
    ``infra/repositories.py`` cannot be exercised against a mocked table.

    The ``Table`` handle itself is built per repository instance — it is a cheap
    local object with no network cost, and caching it by name across contexts is
    what would leak a stale, wrongly-bound table between tests.
    """
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


_ENTITY_TYPE = "VECTOR_INDEX"

#: Storage-only attributes stripped before hydration. ``VectorIndex`` would ignore
#: them anyway (``InternalModel.extra="ignore"``); stripping is explicit so a future
#: field named ``ttl`` on the model cannot silently pick up the TTL value.
_EXTRA_KEYS = frozenset({"tenant_id", "entity_type", "ttl"})

#: Retention for a retired record. Long enough to answer "what was in that index?"
#: after someone notices it is gone.
_RETIRE_TTL_DAYS = 90

#: Ordinals below this are reserved for the seeded system declarations.
#:
#: The counter is initialised here so an admin-created index can never collide with
#: a system one — and it is a floor rather than an exact count so adding a fifth
#: system declaration does not require migrating the counter.
SYSTEM_ORDINAL_CEILING = 100


def _now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class VectorIndexRepository:
    """Reads and writes VECTOR_INDEX records for one tenant at a time."""

    def __init__(self, table_name: str | None = None) -> None:
        self._table_name = table_name or os.environ["CONFIG_TABLE_NAME"]
        self._table = _resource().Table(self._table_name)

    # ------------------------------------------------------------------
    # Ordinal allocation
    # ------------------------------------------------------------------

    def allocate_ordinal(self, tenant_id: str) -> int:
        """Reserve the next never-before-used ordinal for this tenant.

        A DynamoDB atomic counter (``ADD next_ordinal :one``), which is the right
        primitive here precisely because index creation is rare — the hot-key
        concern that normally argues against counters does not apply.

        **Monotonic, and never decremented.** An ordinal drives every physical name,
        so reusing one after a retirement would point a stale alias or a cached
        route target at unrelated vectors. The counter therefore only ever goes up,
        and gaps (from a failed create) are expected and meaningless.

        Args:
            tenant_id: Tenant to allocate within.

        Returns:
            An ordinal strictly greater than :data:`SYSTEM_ORDINAL_CEILING` and
            greater than every ordinal previously returned for this tenant.
        """
        response = self._table.update_item(
            Key={"PK": index_pk(tenant_id), "SK": INDEX_SEQUENCE_SK},
            UpdateExpression="SET #entity = :entity ADD #next :one",
            ExpressionAttributeNames={"#next": "next_ordinal", "#entity": "entity_type"},
            ExpressionAttributeValues={":one": 1, ":entity": "VECTOR_INDEX_SEQUENCE"},
            ReturnValues="UPDATED_NEW",
        )
        allocated = int(response["Attributes"]["next_ordinal"])
        # `ADD` on a missing attribute starts from 0, so the first allocation returns
        # 1 — which is a SYSTEM ordinal. Offsetting here rather than seeding the
        # counter at deploy time means a fresh table needs no bootstrap step, and a
        # table whose counter was somehow lost cannot hand out a system ordinal.
        return allocated + SYSTEM_ORDINAL_CEILING

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def put_index(self, index: VectorIndex, *, tenant_id: str) -> VectorIndex:
        """Insert a new index record.

        Args:
            index: The record to write. Its ``version`` is ignored and set to 1.
            tenant_id: Owning tenant.

        Returns:
            The written record.

        Raises:
            ConflictError: A record with this ``index_id`` already exists.
        """
        now = _now()
        item = index.model_dump(exclude_none=True)
        item.update(
            {
                "PK": index_pk(tenant_id),
                "SK": index_sk(index.index_id),
                "GSI1PK": index_gsi1pk(tenant_id),
                "GSI1SK": index_gsi1sk(index.status, index.geometry.dimension, index.index_id),
                "tenant_id": tenant_id,
                "entity_type": _ENTITY_TYPE,
                "version": 1,
                "created_at": index.created_at or now,
                "updated_at": now,
            }
        )

        try:
            self._table.put_item(
                Item=floats_to_decimal(item),
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ConflictError(
                    f"vector index {index.index_id!r} already exists for tenant {tenant_id!r}"
                ) from exc
            raise

        logger.info(
            "Created vector index",
            extra={"index_id": index.index_id, "ordinal": index.ordinal},
        )
        return self.get_index(tenant_id, index.index_id)

    def upsert_system_index(self, index: VectorIndex, *, tenant_id: str) -> bool:
        """Seed a system record, preserving any operator edit.

        ``attribute_not_exists(PK) OR version = :one`` — so a record an operator has
        changed (version > 1) is never clobbered by a redeploy. The seeder runs on
        every deploy, so this condition is the difference between "idempotent" and
        "silently reverts whatever anyone fixed by hand".

        Args:
            index: The declaration, as a record.
            tenant_id: Owning tenant.

        Returns:
            True when written, False when skipped because the record had advanced.
        """
        now = _now()
        item = index.model_dump(exclude_none=True)
        item.update(
            {
                "PK": index_pk(tenant_id),
                "SK": index_sk(index.index_id),
                "GSI1PK": index_gsi1pk(tenant_id),
                "GSI1SK": index_gsi1sk(index.status, index.geometry.dimension, index.index_id),
                "tenant_id": tenant_id,
                "entity_type": _ENTITY_TYPE,
                "version": 1,
                "created_at": index.created_at or now,
                "created_by": index.created_by or "system",
                "updated_at": now,
            }
        )

        try:
            self._table.put_item(
                Item=floats_to_decimal(item),
                ConditionExpression="attribute_not_exists(PK) OR #ver = :one",
                ExpressionAttributeNames={"#ver": "version"},
                ExpressionAttributeValues={":one": 1},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                logger.info(
                    "Skipped seeded vector index — record has advanced past version 1",
                    extra={"index_id": index.index_id},
                )
                return False
            raise
        return True

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get_index(self, tenant_id: str, index_id: str) -> VectorIndex:
        """Fetch one index record.

        Raises:
            NotFoundError: No such record.
        """
        response = self._table.get_item(Key={"PK": index_pk(tenant_id), "SK": index_sk(index_id)})
        item = response.get("Item")
        if not item:
            raise NotFoundError(f"vector index {index_id!r} not found for tenant {tenant_id!r}")
        return VectorIndex.model_validate(strip_dynamo_keys(item, extra_keys=_EXTRA_KEYS))

    def list_indexes(
        self,
        tenant_id: str,
        *,
        status: str | None = None,
        backend: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[VectorIndex], str | None]:
        """List a tenant's index records.

        Queries **GSI1** when ``status`` is given, because ``GSI1SK`` leads with
        status — so "every active index" is a key condition rather than a filter
        over the whole partition. ``backend`` is always a filter: it is not in any
        key, and adding it would have meant choosing between it and geometry.

        Args:
            tenant_id: Owning tenant.
            status: Optional status to narrow to.
            backend: Optional backend to filter by.
            limit: Page size.
            cursor: Opaque continuation token from a previous call.

        Returns:
            ``(records, next_cursor)``. ``next_cursor`` is None on the last page.
        """
        kwargs: dict[str, Any] = {"Limit": limit}
        if cursor:
            kwargs["ExclusiveStartKey"] = decode_cursor(cursor)

        if status:
            kwargs["IndexName"] = "GSI1"
            kwargs["KeyConditionExpression"] = "GSI1PK = :gsi1pk AND begins_with(GSI1SK, :gsi1sk)"
            kwargs["ExpressionAttributeValues"] = {
                ":gsi1pk": index_gsi1pk(tenant_id),
                ":gsi1sk": f"STATUS#{status}#",
            }
        else:
            kwargs["KeyConditionExpression"] = "PK = :pk AND begins_with(SK, :sk)"
            kwargs["ExpressionAttributeValues"] = {
                ":pk": index_pk(tenant_id),
                # Excludes the ordinal counter, whose SK is deliberately not
                # prefixed `VECTOR_INDEX#` — see infra.vector_keys.
                ":sk": "VECTOR_INDEX#",
            }

        if backend:
            kwargs["FilterExpression"] = "#backend = :backend"
            kwargs["ExpressionAttributeNames"] = {"#backend": "backend"}
            kwargs["ExpressionAttributeValues"][":backend"] = backend

        response = self._table.query(**kwargs)
        records = [
            VectorIndex.model_validate(strip_dynamo_keys(item, extra_keys=_EXTRA_KEYS))
            for item in response.get("Items", [])
        ]
        return records, encode_cursor(response.get("LastEvaluatedKey"))

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    def update_status(
        self,
        tenant_id: str,
        index_id: str,
        new_status: str,
        *,
        expected_version: int,
        current_status: str | None = None,
        extra_updates: dict[str, Any] | None = None,
        updated_by: str | None = None,
    ) -> VectorIndex:
        """Move a record to a new status, rebuilding GSI1SK.

        The transition is validated against the state machine **before** the write
        when ``current_status`` is supplied, so an illegal move fails as a domain
        error naming both states rather than as a successful write into a status
        nothing expects.

        Args:
            tenant_id: Owning tenant.
            index_id: Record to update.
            new_status: Target status.
            expected_version: Optimistic-concurrency token.
            current_status: The status being moved from, for validation.
            extra_updates: Additional attributes to set in the same write.
            updated_by: Actor.

        Returns:
            The updated record.

        Raises:
            VectorIndexError: The transition is not permitted.
            ConflictError: ``expected_version`` did not match.
            NotFoundError: No such record.
        """
        if current_status is not None:
            validate_index_status_transition(current_status, new_status)

        # GSI1SK embeds the dimension, so rebuilding it needs the record. Read it
        # rather than accepting a dimension argument: a caller-supplied dimension
        # that disagreed with the record would silently move the row to a sort key
        # no query looks under.
        existing = self.get_index(tenant_id, index_id)

        parts = [
            "#st = :status",
            "#updated_at = :updated_at",
            "#ver = #ver + :one",
            "#gsi1sk = :gsi1sk",
        ]
        names = {
            "#st": "status",
            "#updated_at": "updated_at",
            "#ver": "version",
            "#gsi1sk": "GSI1SK",
        }
        values: dict[str, Any] = {
            ":status": new_status,
            ":updated_at": _now(),
            ":one": 1,
            ":expected_ver": expected_version,
            ":gsi1sk": index_gsi1sk(new_status, existing.geometry.dimension, index_id),
        }

        if updated_by is not None:
            parts.append("#updated_by = :updated_by")
            names["#updated_by"] = "updated_by"
            values[":updated_by"] = updated_by

        for key, value in (extra_updates or {}).items():
            parts.append(f"#{key} = :{key}")
            names[f"#{key}"] = key
            values[f":{key}"] = value

        return self._guarded_update(
            tenant_id,
            index_id,
            update_expression="SET " + ", ".join(parts),
            names=names,
            values=values,
        )

    def update_metadata(
        self,
        tenant_id: str,
        index_id: str,
        *,
        expected_version: int,
        name: str | None = None,
        description: str | None = None,
        replicas: int | None = None,
        updated_by: str | None = None,
    ) -> VectorIndex:
        """Update the only three mutable fields.

        **Geometry is deliberately not updatable.** Every field of it is a
        creation-time-only OpenSearch setting, so accepting a change here would
        record a geometry the physical index does not have — and the next reader
        would trust the record. A geometry change is a new revision.

        ``replicas`` is mutable because it is the one placement value OpenSearch
        genuinely accepts on a live index.

        Raises:
            ValueError: Nothing was supplied to change.
            ConflictError: ``expected_version`` did not match.
            NotFoundError: No such record.
        """
        parts = ["#updated_at = :updated_at", "#ver = #ver + :one"]
        names = {"#updated_at": "updated_at", "#ver": "version"}
        values: dict[str, Any] = {
            ":updated_at": _now(),
            ":one": 1,
            ":expected_ver": expected_version,
        }

        if name is not None:
            parts.append("#name = :name")
            names["#name"] = "name"
            values[":name"] = name
        if description is not None:
            parts.append("#description = :description")
            names["#description"] = "description"
            values[":description"] = description
        if replicas is not None:
            parts.append("#os.#replicas = :replicas")
            names["#os"] = "opensearch"
            names["#replicas"] = "replicas"
            values[":replicas"] = replicas
        if updated_by is not None:
            parts.append("#updated_by = :updated_by")
            names["#updated_by"] = "updated_by"
            values[":updated_by"] = updated_by

        if len(parts) == 2:
            raise ValueError("update_metadata was called with nothing to change")

        return self._guarded_update(
            tenant_id,
            index_id,
            update_expression="SET " + ", ".join(parts),
            names=names,
            values=values,
        )

    def retire_index(
        self,
        tenant_id: str,
        index_id: str,
        *,
        expected_version: int,
        current_status: str,
        updated_by: str | None = None,
    ) -> VectorIndex:
        """Retire a record — a soft delete with a TTL, never a ``delete_item``.

        A hard delete would make the vectors this index addressed unreachable with
        no record of what they were, which is the difference between "we removed an
        index" and "some vectors are now unattributable".
        """
        return self.update_status(
            tenant_id,
            index_id,
            IndexStatus.RETIRED.value,
            expected_version=expected_version,
            current_status=current_status,
            extra_updates={"ttl": int(time.time()) + _RETIRE_TTL_DAYS * 86_400},
            updated_by=updated_by,
        )

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _guarded_update(
        self,
        tenant_id: str,
        index_id: str,
        *,
        update_expression: str,
        names: dict[str, str],
        values: dict[str, Any],
    ) -> VectorIndex:
        """Apply an optimistic-concurrency-guarded update.

        On a condition failure, re-reads to tell ``NotFoundError`` from
        ``ConflictError`` — the two are indistinguishable from the failure itself,
        and returning a 409 for a record that never existed sends a caller looking
        for a concurrent writer that is not there.
        """
        try:
            response = self._table.update_item(
                Key={"PK": index_pk(tenant_id), "SK": index_sk(index_id)},
                UpdateExpression=update_expression,
                ConditionExpression="attribute_exists(PK) AND #ver = :expected_ver",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=floats_to_decimal(values),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            current = self.get_index(tenant_id, index_id)  # raises NotFoundError
            raise ConflictError(
                f"vector index {index_id!r} version conflict (expected "
                f"{values[':expected_ver']}, current {current.version})"
            ) from exc

        return VectorIndex.model_validate(
            strip_dynamo_keys(response["Attributes"], extra_keys=_EXTRA_KEYS)
        )
