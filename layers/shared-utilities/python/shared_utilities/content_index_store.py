"""The ``CONTENTINDEX#{family}#{tenant}`` rows, in the owner's own table.

**Why one adapter for three owners.** Each family's rows live in a different table — the
assets table for assets, the entities table for entities, the Config table for vectors
 — but they are the same row: the same key, the same attributes, the same write
condition. Three copies of that would be three chances for one owner's ``paths`` map to
mean something slightly different from another's, and search reads all three families'
``ContentIndexReconciled`` events through one code path. So the item shape lives here
once, and the owner supplies only its table name.

The key is ``PK = CONTENTINDEX#{family}``, ``SK = {tenant}``: one Query lists a family's
tenants for a sweep, and the key lies **outside** the tenant's own partition, so a tenant
erasure that deletes ``TENANT#{t}`` can never remove the tombstone that stops its index
from being rebuilt.

:class:`DynamoContentIndexStore` satisfies
:class:`shared_utilities.tenant_index.RowStore`, which is the only thing the shared
reconcile loop knows about rows.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.content_mapping import Family
from shared_utilities.tenant_index import (
    BackfillFailure,
    ContentIndexRow,
    IndexState,
    PathState,
    RowConflictError,
    row_partition,
)

__all__ = [
    "ROW_ENTITY_TYPE",
    "DynamoContentIndexStore",
    "row_from_item",
    "row_to_item",
]

logger = Logger(child=True)

#: The ``entity_type`` every row carries, as the repo's single-table rows do, so a scan or
#: a stream consumer can tell a reconcile row from the tenant data beside it.
ROW_ENTITY_TYPE = "content_index"

_STATE = "state"
_REVISION = "revision"


def row_to_item(family: Family | str, row: ContentIndexRow) -> dict[str, Any]:
    """The DynamoDB item of a row, at the revision it will be written with.

    ``None`` attributes are left out rather than written as NULL, so ``rebuildFrom``
    being absent means no rebuild is running.
    """
    item: dict[str, Any] = {
        "PK": row_partition(family),
        "SK": row.tenant,
        "entity_type": ROW_ENTITY_TYPE,
        "family": Family(family).value,
        "tenant_id": row.tenant,
        _STATE: row.state.value,
        "ledgerRevisions": {ns: int(rev) for ns, rev in row.ledger_revisions.items()},
        "extVersions": {ns: int(ext) for ns, ext in row.ext_versions.items()},
        "paths": {path: state.value for path, state in row.paths.items()},
        "tasks": dict(row.tasks),
        "baselineRevision": int(row.baseline_revision),
        "backfillFailures": {
            ns: {"count": int(f.count), "error": f.error, "at": f.at}
            for ns, f in row.backfill_failures.items()
        },
        _REVISION: int(row.revision) + 1,
    }
    for key, value in (
        ("physicalIndex", row.physical_index),
        ("rebuildFrom", row.rebuild_from),
        ("lastRunAt", row.last_run_at),
        ("pendingSince", row.pending_since),
        ("error", row.error),
    ):
        if value is not None:
            item[key] = value
    return item


def _states(raw: Any) -> dict[str, PathState]:
    """``paths`` as path states, dropping any value this version does not know.

    An unknown state is dropped rather than guessed: a path with no state is derived and
    mapped again by the next run, which is cheap, whereas guessing ``ready`` would stop a
    backfill that never finished.
    """
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, PathState] = {}
    for path, value in raw.items():
        try:
            out[str(path)] = PathState(str(value))
        except ValueError:
            logger.warning(
                "Dropping an unknown content-index path state",
                extra={"path": path, "value": str(value)},
            )
    return out


def _numbers(raw: Any) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        return {}
    return {str(key): int(value) for key, value in raw.items()}


def _failures(raw: Any) -> dict[str, BackfillFailure]:
    if not isinstance(raw, Mapping):
        return {}
    return {
        str(ns): BackfillFailure(
            count=int(value.get("count") or 0),
            error=str(value.get("error") or ""),
            at=str(value.get("at") or ""),
        )
        for ns, value in raw.items()
        if isinstance(value, Mapping)
    }


def row_from_item(item: Mapping[str, Any]) -> ContentIndexRow:
    """A row from its item. An unreadable ``state`` reads as ``provisioning``.

    Raises:
        RowConflictError: the item has no tenant, so it is not a row of this family.
    """
    tenant = str(item.get("SK") or item.get("tenant_id") or "")
    if not tenant:
        raise RowConflictError("A CONTENTINDEX item carries no tenant.")
    try:
        state = IndexState(str(item.get(_STATE) or IndexState.PROVISIONING.value))
    except ValueError:
        # Never silently "active": an unknown state must not let writes through as if
        # the index were ready. Provisioning parks writes, which is the safe reading.
        logger.warning(
            "Unknown content-index state; reading it as provisioning",
            extra={"tenant_id": tenant, "state": str(item.get(_STATE))},
        )
        state = IndexState.PROVISIONING
    return ContentIndexRow(
        tenant=tenant,
        state=state,
        physical_index=(str(item["physicalIndex"]) if item.get("physicalIndex") else None),
        rebuild_from=(str(item["rebuildFrom"]) if item.get("rebuildFrom") else None),
        ledger_revisions=_numbers(item.get("ledgerRevisions")),
        ext_versions=_numbers(item.get("extVersions")),
        paths=_states(item.get("paths")),
        tasks={str(k): str(v) for k, v in (item.get("tasks") or {}).items()},
        baseline_revision=int(item.get("baselineRevision") or 0),
        backfill_failures=_failures(item.get("backfillFailures")),
        last_run_at=(str(item["lastRunAt"]) if item.get("lastRunAt") else None),
        pending_since=(str(item["pendingSince"]) if item.get("pendingSince") else None),
        error=(str(item["error"]) if item.get("error") else None),
        revision=int(item.get(_REVISION) or 0),
    )


class DynamoContentIndexStore:
    """One family's rows in one table. Satisfies ``tenant_index.RowStore``.

    Args:
        table_name: The owner's table.
        family: The family whose rows this store holds.
        table: Injectable boto3 ``Table`` for tests; built lazily otherwise, so importing
            a worker module opens no connection.
    """

    def __init__(self, table_name: str, family: Family | str, *, table: Any | None = None) -> None:
        if not table_name:
            raise RowConflictError("A content-index store needs its table name.")
        self._table_name = table_name
        self._family = Family(family)
        self._table = table

    @property
    def family(self) -> Family:
        return self._family

    @property
    def partition(self) -> str:
        return row_partition(self._family)

    def _resource(self) -> Any:
        if self._table is None:
            region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
            self._table = boto3.resource("dynamodb", region_name=region).Table(self._table_name)
        return self._table

    # -- reads -------------------------------------------------------------

    def get(self, tenant: str) -> ContentIndexRow | None:
        """The row, read consistently, or ``None``.

        ``ConsistentRead`` because step 1 decides on this read whether a tenant's index
        may be created: an eventually-consistent miss of a tombstone would rebuild the
        index of a tenant that has just been erased.
        """
        response = self._resource().get_item(
            Key={"PK": self.partition, "SK": tenant}, ConsistentRead=True
        )
        item = response.get("Item")
        return row_from_item(item) if item else None

    def tenants(self) -> Iterator[str]:
        """Every tenant of this family that is not tombstoned.

        This is the ONLY source of the fan-out's tenant list: a reconciler never calls the
        tenants API, so a sweep cannot depend on another domain being up, and a tenant
        whose row was tombstoned is never reconciled again.
        """
        params: dict[str, Any] = {
            "KeyConditionExpression": "#pk = :pk",
            "ExpressionAttributeNames": {"#pk": "PK", "#state": _STATE},
            "ExpressionAttributeValues": {
                ":pk": self.partition,
                ":tombstoned": IndexState.TOMBSTONED.value,
            },
            "FilterExpression": "#state <> :tombstoned",
            "ProjectionExpression": "SK, #state",
        }
        table = self._resource()
        while True:
            page = table.query(**params)
            for item in page.get("Items") or ():
                tenant = str(item.get("SK") or "")
                if tenant:
                    yield tenant
            token = page.get("LastEvaluatedKey")
            if not token:
                return
            params["ExclusiveStartKey"] = token

    # -- writes ------------------------------------------------------------

    def delete(self, tenant: str) -> None:
        """Delete the tenant's row. Absent is success.

        Only the erasure does this, after the tombstone has stopped every run in flight: a run
        that read the row before then finds no row, and a run that is not a create drops.
        """
        self._resource().delete_item(Key={"PK": self.partition, "SK": tenant})

    def put(self, row: ContentIndexRow) -> ContentIndexRow:
        """Write the row conditionally and return it at its new revision.

        The condition is the row's ``revision``, plus ``state <> tombstoned`` on every
        write that is not itself the tombstone. So a run that read the row before a
        ``TenantDeletionRequested`` landed cannot write over the tombstone, while a
        repeated erasure still succeeds.

        Raises:
            RowConflictError: the condition failed.
        """
        item = row_to_item(self._family, row)
        names = {"#rev": _REVISION}
        values: dict[str, Any] = {":rev": int(row.revision)}
        if row.revision == 0:
            # A row written from revision 0 is a create: the condition also accepts an
            # existing row at revision 0, which no write produces, so a lost create is
            # reported as the conflict it is rather than overwriting another run's row.
            condition = "attribute_not_exists(#rev) OR #rev = :rev"
        else:
            condition = "#rev = :rev"
        if row.state is not IndexState.TOMBSTONED:
            condition = f"({condition}) AND #state <> :tombstoned"
            names["#state"] = _STATE
            values[":tombstoned"] = IndexState.TOMBSTONED.value
        try:
            self._resource().put_item(
                Item=item,
                ConditionExpression=condition,
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            raise RowConflictError(
                f"The {self._family.value} row of {row.tenant} moved or is tombstoned; "
                "the run is retried and re-reads it."
            ) from exc
        return row_from_item(item)
