"""Trigger-state table access — the only AWS-touching part of the compound trigger.

Rows (spec pipeline-state-live-entities, keys from:mod:`domain.state_keys`):

- compound trigger ``PK=TENANT#{tenant}#PIPE#{pipeline}#TRIG``,
  ``SK=TS#{trigger_instance_id}#{asset_id}``;
- single-flight gate, same partition, ``SK=SF#{gk}``.

The partition names the pipeline so IAM ``dynamodb:LeadingKeys`` can confine the
tenant trigger role to ``TENANT#{t}#PIPE#*#TRIG`` (plus, exactly, ``TENANT#{t}`` for
the trigger's start-admission ledger) and a pipeline's node role to a
read of its own ``#TRIG`` partition. The same table holds the pipeline state rows
(``#STATE#{s}`` partitions), which this module never touches.

While a trigger row is not ``started`` it carries the sparse ``OPEN`` index
attributes (``open_pk``/``open_sk``); the reconciler queries that index
instead of scanning a table that now also holds node state. ``_to_item`` writes
the full item, so omitting them once the row is ``started`` removes it from the
index.

Concurrency model: **optimistic revision**. Every write is a conditional
``PutItem`` asserting the row's ``revision`` is what the caller read (or that the
row does not exist). Two deliveries racing on the same asset both read revision N;
one writes N+1 and wins; the other's put fails with
``ConditionalCheckFailedException``, re-reads, re-applies its observation on the
fresh row, and writes. The state machine is pure, so re-applying is free and
correct. This is simpler and easier to reason about than hand-built
``UpdateExpression`` conditions per field, and it is what makes "exactly one
starter" true without a lock service.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

import boto3
from botocore.exceptions import ClientError
from domain.state_keys import (
    open_pk,
    open_sk,
    single_flight_sk,
    trigger_pk,
    trigger_sk,
)
from domain.trigger_conditions import Observation, TriggerState, TriggerStatus

_NINETY_DAYS = 90 * 24 * 3600
_ONE_DAY = 24 * 3600


class RevisionConflict(Exception):
    """The row changed under us; re-read and re-apply."""


@dataclass(frozen=True, slots=True)
class SingleFlightRow:
    """The ``SF#{gk}`` gate row: which execution holds the group, since when.

    ``revision`` 0 means the row does not exist. ``waiter_execution`` /
    ``waiter_sticky`` name the one held start a streaming pipeline keeps
    (``settings.state.coalesce``; ``""`` = none).
    """

    gk: str
    execution_name: str = ""
    started_at: float = 0.0
    revision: int = 0
    waiter_execution: str = ""
    waiter_sticky: bool = False


def _utc_iso_now() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


class TriggerStateRepository:
    def __init__(self, table_name: str, *, dynamodb_resource: Any = None) -> None:
        if not table_name:
            raise ValueError("TRIGGER_STATE_TABLE is not configured")
        resource = dynamodb_resource or boto3.resource(
            "dynamodb", region_name=os.environ.get("AWS_REGION", "us-east-1")
        )
        self._table = resource.Table(table_name)

    # -- keys ---------------------------------------------------------------

    @staticmethod
    def key(state: TriggerState) -> dict[str, str]:
        return TriggerStateRepository.key_for(
            state.tenant_id, state.pipeline_id, state.trigger_instance_id, state.asset_id
        )

    @staticmethod
    def key_for(
        tenant_id: str, pipeline_id: str, trigger_instance_id: str, asset_id: str
    ) -> dict[str, str]:
        return {
            "PK": trigger_pk(tenant_id, pipeline_id),
            "SK": trigger_sk(trigger_instance_id, asset_id),
        }

    # -- read ---------------------------------------------------------------

    def get(
        self,
        tenant_id: str,
        pipeline_id: str,
        trigger_instance_id: str,
        asset_id: str,
        *,
        fingerprint: str,
    ) -> TriggerState:
        """The row, or a fresh ``pending`` state at revision 0 when none exists."""
        resp = self._table.get_item(
            Key=self.key_for(tenant_id, pipeline_id, trigger_instance_id, asset_id),
            ConsistentRead=True,
        )
        item = resp.get("Item")
        if not item:
            return TriggerState(
                tenant_id=tenant_id,
                pipeline_id=pipeline_id,
                trigger_instance_id=trigger_instance_id,
                asset_id=asset_id,
                fingerprint=fingerprint,
            )
        return self._from_item(item)

    # -- write --------------------------------------------------------------

    def put(self, state: TriggerState, *, now_epoch: int) -> TriggerState:
        """Conditional put at ``state.revision``; returns the state at revision+1.

        Raises :class:`RevisionConflict` when another writer moved the row.
        """
        new_revision = state.revision + 1
        item = self._to_item(
            state,
            revision=new_revision,
            ttl=now_epoch + _NINETY_DAYS,
            updated_at=_utc_iso_now(),
        )
        self._conditional_put(item, expected_revision=state.revision, what=state.asset_id)
        return replace(state, revision=new_revision)

    # -- single flight ----------------------------------------------

    def get_single_flight(self, tenant_id: str, pipeline_id: str, gk: str) -> SingleFlightRow:
        """The group's gate row (consistent read); revision 0 when absent."""
        resp = self._table.get_item(
            Key={"PK": trigger_pk(tenant_id, pipeline_id), "SK": single_flight_sk(gk)},
            ConsistentRead=True,
        )
        item = resp.get("Item")
        if not item:
            return SingleFlightRow(gk=gk)
        return SingleFlightRow(
            gk=gk,
            execution_name=str(item.get("execution_name") or ""),
            started_at=float(item.get("started_at") or 0),
            revision=int(item.get("revision") or 0),
            waiter_execution=str(item.get("waiter_execution") or ""),
            waiter_sticky=bool(item.get("waiter_sticky") or False),
        )

    def put_single_flight(
        self,
        tenant_id: str,
        pipeline_id: str,
        row: SingleFlightRow,
        *,
        execution_name: str,
        now_epoch: float,
        hold_budget_seconds: int,
        waiter_execution: str = "",
        waiter_sticky: bool = False,
    ) -> SingleFlightRow:
        """Claim the group for ``execution_name``, conditioned on ``row.revision``.

        The TTL is the hold budget plus one day: past that no held start can still
        be waiting on the row, and a terminal or missing execution reads as free
        anyway, so the row needs no cleanup of its own. ``waiter_execution`` /
        ``waiter_sticky`` are the waiter the claimed row carries
        (``domain.single_flight.waiter_after_claim``; ``""`` = none).
        """
        new_revision = row.revision + 1
        item = {
            "PK": trigger_pk(tenant_id, pipeline_id),
            "SK": single_flight_sk(row.gk),
            "type": "SINGLE_FLIGHT",
            "tenant_id": tenant_id,
            "pipeline_id": pipeline_id,
            "gk": row.gk,
            "execution_name": execution_name,
            "started_at": int(now_epoch),
            "revision": new_revision,
            "updated_at": _utc_iso_now(),
            "ttl": int(now_epoch) + int(hold_budget_seconds) + _ONE_DAY,
        }
        if waiter_execution:
            item["waiter_execution"] = waiter_execution
            item["waiter_sticky"] = bool(waiter_sticky)
        self._conditional_put(item, expected_revision=row.revision, what=row.gk)
        return SingleFlightRow(
            gk=row.gk,
            execution_name=execution_name,
            started_at=float(int(now_epoch)),
            revision=new_revision,
            waiter_execution=waiter_execution,
            waiter_sticky=bool(waiter_sticky) if waiter_execution else False,
        )

    def set_waiter(
        self,
        tenant_id: str,
        pipeline_id: str,
        row: SingleFlightRow,
        *,
        waiter_execution: str,
        waiter_sticky: bool,
    ) -> SingleFlightRow:
        """Name (or clear, with ``""``) the group's waiter, conditioned on ``row.revision``.

        Bumps the revision, so a claim racing this write re-reads and re-decides.
        A row that does not exist yet (revision 0) cannot carry a waiter: a held
        start always reads an existing row.

        Raises :class:`RevisionConflict` when another writer moved the row.
        """
        if row.revision == 0:
            raise RevisionConflict(row.gk)
        new_revision = row.revision + 1
        names = {"#r": "revision"}
        values: dict[str, Any] = {
            ":expected": row.revision,
            ":next": new_revision,
            ":now": _utc_iso_now(),
        }
        if waiter_execution:
            update = "SET #r = :next, updated_at = :now, waiter_execution = :w, waiter_sticky = :s"
            values[":w"] = waiter_execution
            values[":s"] = bool(waiter_sticky)
        else:
            update = "SET #r = :next, updated_at = :now REMOVE waiter_execution, waiter_sticky"
        try:
            self._table.update_item(
                Key={"PK": trigger_pk(tenant_id, pipeline_id), "SK": single_flight_sk(row.gk)},
                UpdateExpression=update,
                ConditionExpression="#r = :expected",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise RevisionConflict(row.gk) from exc
            raise
        return replace(
            row,
            revision=new_revision,
            waiter_execution=waiter_execution,
            waiter_sticky=bool(waiter_sticky) if waiter_execution else False,
        )

    def _conditional_put(self, item: dict[str, Any], *, expected_revision: int, what: str) -> None:
        if expected_revision == 0:
            condition = "attribute_not_exists(PK)"
            values: dict[str, Any] = {}
        else:
            condition = "revision = :expected"
            values = {":expected": expected_revision}
        try:
            kwargs: dict[str, Any] = {"Item": item, "ConditionExpression": condition}
            if values:
                kwargs["ExpressionAttributeValues"] = values
            self._table.put_item(**kwargs)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise RevisionConflict(what) from exc
            raise

    # -- (de)serialisation --------------------------------------------------

    @staticmethod
    def _to_item(
        state: TriggerState, *, revision: int, ttl: int, updated_at: str
    ) -> dict[str, Any]:
        item: dict[str, Any] = {
            **TriggerStateRepository.key(state),
            "type": "TRIGGER_STATE",
            "tenant_id": state.tenant_id,
            "pipeline_id": state.pipeline_id,
            "trigger_instance_id": state.trigger_instance_id,
            "asset_id": state.asset_id,
            "fingerprint": state.fingerprint,
            "observed": {cid: o.to_dict() for cid, o in state.observed.items()},
            "status": state.status.value,
            "generation": state.generation,
            "execution_name": state.execution_name,
            "lease_owner": state.lease_owner,
            "lease_expires_at": state.lease_expires_at,
            "attempts": state.attempts,
            "started_generation": state.started_generation,
            "revision": revision,
            "updated_at": updated_at,
            "ttl": ttl,
        }
        # Sparse OPEN index: present only while the row still has a start
        # to make, so the index holds open trigger rows and nothing else.
        if state.status is not TriggerStatus.STARTED:
            item["open_pk"] = open_pk(state.pipeline_id)
            item["open_sk"] = open_sk(updated_at, state.pipeline_id)
        return item

    @staticmethod
    def _from_item(item: dict[str, Any]) -> TriggerState:
        observed_raw = item.get("observed") or {}
        return TriggerState(
            tenant_id=str(item["tenant_id"]),
            pipeline_id=str(item["pipeline_id"]),
            trigger_instance_id=str(item["trigger_instance_id"]),
            asset_id=str(item["asset_id"]),
            fingerprint=str(item.get("fingerprint") or ""),
            observed={
                str(cid): Observation.from_dict(raw) for cid, raw in dict(observed_raw).items()
            },
            status=TriggerStatus(str(item.get("status") or "pending")),
            generation=str(item.get("generation") or ""),
            execution_name=str(item.get("execution_name") or ""),
            lease_owner=str(item.get("lease_owner") or ""),
            lease_expires_at=str(item.get("lease_expires_at") or ""),
            attempts=int(item.get("attempts") or 0),
            started_generation=str(item.get("started_generation") or ""),
            revision=int(item.get("revision") or 0),
        )
