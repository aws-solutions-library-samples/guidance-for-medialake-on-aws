"""Agent Fabric — DynamoDB adapters for the phase-1 row types.

These adapters satisfy the duck-typed ports the domain services declare in
``domain/{runs,sessions,actions,interrupts,agents_registry,skills_registry,
models_registry,policy,router}.py``. The domain stays pure; every AWS call,
key build and serialisation lives here.

Every key is built through the tenant key helpers
(``shared_utilities.tenant_keys``) so every written row carries the caller's
tenant partition. The run row's own key is the ``base_key``
(``TENANT#{tenantId}#RUN#{runId}`` / ``META``) and it alone also carries the
sparse ``GSI3`` projection (``GSI3PK = RUN#{runId}``, ``GSI3SK = RUN``), so the custom authorizer and the AWS_IAM request context can find a run
by its id without knowing the tenant.

The outbox row is written in the **same** ``TransactWriteItems`` as
its state change, so the two commit or fail together.

It replaces today's ``infra.repositories``: the interface-agent overlay is the
only legacy record still read, through :class:`InterfaceOverlayRepository`.
"""

from __future__ import annotations

import contextlib
import os
import uuid
from typing import Any

from boto3.dynamodb.conditions import Key

from shared_utilities import get_current_context
from shared_utilities.dynamo_utils import floats_to_decimal, strip_dynamo_keys
from shared_utilities.tenant_keys import (
    action_keys,
    erased_marker_keys,
    idempotency_keys,
    interrupt_keys,
    message_keys,
    outbox_keys,
    registry_keys,
    run_keys,
    run_pk,
    run_tombstone_keys,
    session_keys,
)

_TABLE_ENV = "AGENTS_TABLE_NAME"

#: The sparse run index. Infrastructure design fixed the name.
RUN_INDEX_NAME = "GSI3"

#: projected fields a consumer may rely on. We mirror them onto the run row
#: so the ``INCLUDE`` projection carries exactly these plus ``traceId``.
_RUN_PROJECTION_FIELDS: tuple[str, ...] = (
    "tenant_id",
    "actor",
    "run_kind",
    "status",
    "cap",
    "teams",
    "expires_at",
    "trace_id",
)


def _table_name(table_name: str | None) -> str:
    return table_name or os.environ.get(_TABLE_ENV, "")


# =============================================================================
# Local key builders for the read paths. No new GSI: every access pattern below
# overloads GSI1/GSI2 or uses a sparse pointer item, never a Scan. Each builder
# refuses a missing/empty tenant so no row can land in an un-tenanted partition.
# =============================================================================


def _require_tenant_id(tenant_id: str) -> str:
    """Refuse a missing/empty tenant before a key is built."""
    if not tenant_id:
        raise ValueError("tenant_id is required for this Fabric key")
    return tenant_id


# -- Run list overloading ("by tenant+actor" / "by tenant") -----------
#
# A run row carries two extra index entries so GET /agents/runs is a Query, not
# a scan: one in the tenant+actor partition and one in the tenant-wide partition,
# both sorted by ``{startedAt}#{runId}`` (newest first via ScanIndexForward=False).


def run_actor_runs_gsi1(
    tenant_id: str, actor_id: str, started_at: str, run_id: str
) -> tuple[str, str]:
    """GSI1 entry for the per-actor run list (``TENANT#{t}#ACTOR#{actorId}#RUNS``)."""
    _require_tenant_id(tenant_id)
    return f"TENANT#{tenant_id}#ACTOR#{actor_id}#RUNS", f"{started_at}#{run_id}"


def run_tenant_runs_gsi2(tenant_id: str, started_at: str, run_id: str) -> tuple[str, str]:
    """GSI2 entry for the tenant-wide run list (``TENANT#{t}#RUNS``)."""
    _require_tenant_id(tenant_id)
    return f"TENANT#{tenant_id}#RUNS", f"{started_at}#{run_id}"


def run_actor_runs_pk(tenant_id: str, actor_id: str) -> str:
    _require_tenant_id(tenant_id)
    return f"TENANT#{tenant_id}#ACTOR#{actor_id}#RUNS"


def run_tenant_runs_pk(tenant_id: str) -> str:
    _require_tenant_id(tenant_id)
    return f"TENANT#{tenant_id}#RUNS"


# -- Interrupt / Action by-id overloading ------------------
#
# The by-id lookups (GET /agents/interrupts/{id}, GET /agents/actions/{id}) do
# not know the run, so the row carries a GSI1 entry keyed by its own id under the
# tenant. One Query, Limit 1, finds it; the row carries run_id.


def interrupt_by_id_gsi1(tenant_id: str, interrupt_id: str) -> tuple[str, str]:
    _require_tenant_id(tenant_id)
    return f"TENANT#{tenant_id}#INTERRUPT#{interrupt_id}", "INTERRUPT"


def action_by_id_gsi1(tenant_id: str, action_id: str) -> tuple[str, str]:
    _require_tenant_id(tenant_id)
    return f"TENANT#{tenant_id}#ACTION#{action_id}", "ACTION"


# -- Session / registry tenant enumeration overloading (tenant eraser) -----------
#
# Session and registry rows are read by their own keys in the request path, but
# the deprovision eraser needs EVERY row of a tenant without a scan. Each such
# row therefore carries a GSI1 entry in a tenant-wide "all rows" partition so the
# eraser enumerates them with one Query per kind.


def session_tenant_gsi1(tenant_id: str, session_id: str) -> tuple[str, str]:
    _require_tenant_id(tenant_id)
    return f"TENANT#{tenant_id}#SESSIONS", f"SESSION#{session_id}"


def session_tenant_pk(tenant_id: str) -> str:
    _require_tenant_id(tenant_id)
    return f"TENANT#{tenant_id}#SESSIONS"


# -- Due-time pointer partitions (the expiry job) ----------------------------
#
# The expiry job's four sweeps read sparse pointer items keyed by DUE time, so
# the scheduled scan is a Query ``SK <= now`` with a Limit — never a table scan.
# Each pointer is written/deleted in the SAME write as the state change that
# opens/clears the thing it points at. A single partition per sweep is enough at
# phase-1 volume (a handful of open interrupts / in-flight runs per tenant);
# sharding (``#{shard}`` on the PK) is NOT needed here and is deliberately left
# out — add it only if a hot partition ever appears.

DUE_OPEN_INTERRUPT_PK = "FABRIC#DUE#INTERRUPT"  # open interrupts past expiresAt
DUE_RUNTIME_PK = "FABRIC#DUE#RUNTIME"  # runs past runtimeExpectedBy
DUE_EXECUTING_ACTION_PK = "FABRIC#DUE#ACTION"  # executing actions, run ended
DUE_ANSWERED_INTERRUPT_PK = "FABRIC#DUE#ANSWERED"  # answered-not-resumed
DUE_UNPRICED_FACT_PK = "FABRIC#DUE#UNPRICED"  # unpriced cost facts
DUE_RECONCILE_PK = "FABRIC#DUE#RECONCILE"  # no terminal record 24 h past due

_RUN_OPEN = ("starting", "running", "awaiting-input", "awaiting-approval", "awaiting-authorization")
_ACTION_OPEN = ("proposed", "authorized", "awaiting-approval", "executing")


def _value(v: Any) -> Any:
    return getattr(v, "value", v)


def _pointer(pk: str, due_at: str, tenant_id: str, item_id: str, kind: str) -> dict[str, Any]:
    return {
        "PK": pk,
        "SK": _due_sk(due_at, tenant_id, item_id),
        "tenant_id": tenant_id,
        "item_id": item_id,
        "due_at": due_at,
        "kind": kind,
        "record_type": "fabric_due_pointer",
    }


def run_pointers(run: Any) -> list[dict[str, Any]]:
    """The due pointers a run's state calls for."""
    if _value(run.status) not in _RUN_OPEN:
        return []
    from domain.reconciliation import run_due_at

    out = [_pointer(DUE_RECONCILE_PK, run_due_at(run), run.tenant_id, run.run_id, "run")]
    if getattr(run, "runtime_expected_by", None) and _value(run.status) in ("starting", "running"):
        out.append(
            _pointer(DUE_RUNTIME_PK, run.runtime_expected_by, run.tenant_id, run.run_id, "run")
        )
    return out


def interrupt_pointers(interrupt: Any) -> list[dict[str, Any]]:
    """An open interrupt expires; an answered one must resume."""
    pk = {"open": DUE_OPEN_INTERRUPT_PK, "answered": DUE_ANSWERED_INTERRUPT_PK}.get(
        _value(interrupt.status)
    )
    if pk is None:
        return []
    return [
        _pointer(pk, interrupt.expires_at, interrupt.tenant_id, interrupt.interrupt_id, "interrupt")
    ]


def action_pointers(action: Any) -> list[dict[str, Any]]:
    """The due pointers an action's state calls for."""
    if _value(action.status) not in _ACTION_OPEN:
        return []
    from domain.reconciliation import action_due_at

    out = [
        _pointer(
            DUE_RECONCILE_PK, action_due_at(action), action.tenant_id, action.action_id, "action"
        )
    ]
    if _value(action.status) == "executing":
        # Checked from now on: the sweep reads the run's end and re-points while
        # the run is open.
        out.append(
            _pointer(
                DUE_EXECUTING_ACTION_PK,
                action.created_at,
                action.tenant_id,
                action.action_id,
                "action",
            )
        )
    return out


def _due_sk(due_at: str, tenant_id: str, item_id: str) -> str:
    """A due-pointer sort key: ``{dueAt}#{tenant}#{id}`` (sorts by due time)."""
    _require_tenant_id(tenant_id)
    return f"{due_at}#{tenant_id}#{item_id}"


def _encode_cursor(last_key: dict[str, Any] | None) -> str | None:
    """Opaque pagination cursor: base64 of the LastEvaluatedKey JSON."""
    if not last_key:
        return None
    import base64
    import json

    raw = json.dumps(last_key, default=str, sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str | None) -> dict[str, Any] | None:
    """Decode an opaque cursor back into an ExclusiveStartKey, or None."""
    if not cursor:
        return None
    import base64
    import json

    raw = base64.urlsafe_b64decode(cursor.encode("ascii"))
    return json.loads(raw)


def _to_item(value: Any) -> Any:
    """Serialise a pydantic/domain value into a DynamoDB-safe dict.

    Floats become ``Decimal`` (DynamoDB rejects floats); enums become their
    ``.value``; nested models become plain dicts.
    """
    if hasattr(value, "model_dump"):
        return floats_to_decimal(value.model_dump(mode="json"))
    return floats_to_decimal(value)


#: DynamoDB's TransactWriteItems limit.
_TRANSACT_LIMIT = 100


def audit_items_for(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The AgentAuditRecorded outbox rows the written ``items`` imply.

    ``domain.audit_records.derive`` reads each state or outbox row; its records
    go in the same transaction as the row. A record whose key is already
    among ``items`` is skipped, so one transaction never names a key twice.
    """
    from datetime import UTC, datetime

    from domain.audit_records import derive_all

    now = datetime.now(UTC).isoformat()
    taken = {(i.get("PK"), i.get("SK")) for i in items}
    out: list[dict[str, Any]] = []
    for record in derive_all(items, now=now):
        pk, sk = outbox_keys(record.tenant_id, record.event_id)
        if (pk, sk) in taken:
            continue
        taken.add((pk, sk))
        row = _to_item(record)
        row["PK"], row["SK"], row["record_type"] = pk, sk, "fabric_outbox"
        out.append(row)
    return out


class _TableAdapter:
    """Shared base: one boto3 Table, lazily bound, and the transact helper."""

    def __init__(self, table_name: str | None = None, *, table: Any = None) -> None:
        self._table_name = _table_name(table_name)
        self._table = table
        self._client = None

    @property
    def table(self) -> Any:
        if self._table is None:
            from infra import dynamo

            self._table = dynamo.table(self._table_name)
        return self._table

    @property
    def client(self) -> Any:
        """The low-level client, for ``TransactWriteItems``."""
        if self._client is None:
            self._client = self.table.meta.client
        return self._client

    def _put(
        self, item: dict[str, Any], *, extra_items: list[dict[str, Any]] | None = None
    ) -> None:
        """Write ``item``; rows in ``extra_items`` land in the same transaction.

        Writes queued by :meth:`with_extra` (Puts and ready-made Deletes) join
        the next ``_put``'s transaction.
        """
        pending = getattr(self, "_pending_extra", None)
        others: list[dict[str, Any]] = []
        if pending is not None:
            self._pending_extra = None
            extra_puts, others = pending
            extra_items = [*(extra_items or []), *extra_puts]
        outbox = getattr(self, "_pending_outbox", None)
        if others:
            self._pending_outbox = None
            if callable(outbox):
                outbox = outbox(item)
            records = (
                [] if outbox is None else outbox if isinstance(outbox, list | tuple) else [outbox]
            )
            rows = []
            for record in records:
                o_pk, o_sk = outbox_keys(record.tenant_id, record.event_id)
                row = _to_item(record)
                row["PK"], row["SK"], row["record_type"] = o_pk, o_sk, "fabric_outbox"
                rows.append(row)
            self._transact([item, *rows, *(extra_items or [])], others=others)
            if outbox is not None:
                self._emitted = True
            return
        if outbox is None:
            # _transact adds the row's audit records; a row with none
            # stays a single PutItem.
            if extra_items or audit_items_for([item]):
                self._transact([item, *(extra_items or [])])
            else:
                self.table.put_item(Item=item)
            return
        # The first write inside ``emitting`` carries the event. A
        # factory builds it from that row, for an event that names a value the
        # write assigns (a published version and its digest).
        self._pending_outbox = None
        if callable(outbox):
            outbox = outbox(item)
        if isinstance(outbox, list | tuple) and not outbox:
            if extra_items or audit_items_for([item]):
                self._transact([item, *(extra_items or [])])
            else:
                self.table.put_item(Item=item)
            self._emitted = True
            return
        self._transact_with_outbox(item, outbox, extra_items=extra_items)
        self._emitted = True

    @contextlib.contextmanager
    def with_extra(self, puts: list[dict[str, Any]], others: list[dict[str, Any]]):
        """Add ``puts`` and ``others`` (Delete entries) to the next state write's
        transaction, so they land with it or not at all. A block that writes
        nothing writes none of them."""
        self._pending_extra = (list(puts), list(others))
        try:
            yield self
        finally:
            self._pending_extra = None

    @contextlib.contextmanager
    def emitting(self, outbox: Any):
        """Write the next state row and ``outbox`` in one TransactWriteItems.

        ``outbox`` is an OutboxRecord, or a callable that builds one from the
        state row. The domain services keep calling their repository port
        unchanged; the route wraps the call so its event lands with the state
        change, or not at all. A block that writes nothing writes no
        event.
        """
        self._pending_outbox = outbox
        self._emitted = False
        try:
            yield self
        finally:
            self._pending_outbox = None

    def _transact_with_outbox(
        self,
        state_item: dict[str, Any],
        outbox: Any,
        *,
        extra_items: list[dict[str, Any]] | None = None,
    ) -> None:
        # A list carries one event per change of a single write.
        records = outbox if isinstance(outbox, list | tuple) else [outbox]
        outbox_items = []
        for record in records:
            o_pk, o_sk = outbox_keys(record.tenant_id, record.event_id)
            outbox_item = _to_item(record)
            outbox_item["PK"], outbox_item["SK"] = o_pk, o_sk
            outbox_item["record_type"] = "fabric_outbox"
            outbox_items.append(outbox_item)
        self._transact([state_item, *outbox_items, *(extra_items or [])])

    def _put_pointers(self, pointers: list[dict[str, Any]]) -> None:
        """Write due pointers BEFORE the row they track.

        Not in the row's transaction: a pointer whose row never landed is read
        once by its sweep, found not due, and cleared; the other order could
        leave a due row with no pointer. Rewriting the same pointer is a no-op.
        """
        for pointer in pointers:
            self.table.put_item(Item=pointer)

    def _transact(self, items: list[dict[str, Any]], *, others: list[dict] | None = None) -> None:
        """One TransactWriteItems of ``items`` (Puts), ``others`` (ready-made
        Update/Delete entries), and the audit records the items imply."""
        name = self._table_name or self.table.name
        audits = audit_items_for(items)
        entries = [{"Put": {"TableName": name, "Item": _marshal(i)}} for i in items]
        entries += list(others or [])
        spill: list[dict[str, Any]] = []
        room = _TRANSACT_LIMIT - len(entries)
        if len(audits) > room:
            # Never fails the state write over its audit: the rest go right after.
            audits, spill = audits[: max(room, 0)], audits[max(room, 0) :]
        entries += [{"Put": {"TableName": name, "Item": _marshal(i)}} for i in audits]
        self.client.transact_write_items(TransactItems=entries)
        for row in spill:
            self.table.put_item(Item=row)

    def record_audits(self, records: list[Any]) -> None:
        """Write audit records for work that changes no row."""
        for record in records:
            pk, sk = outbox_keys(record.tenant_id, record.event_id)
            row = _to_item(record)
            row["PK"], row["SK"], row["record_type"] = pk, sk, "fabric_outbox"
            self.table.put_item(Item=row)

    def _get(self, pk: str, sk: str) -> dict[str, Any] | None:
        resp = self.table.get_item(Key={"PK": pk, "SK": sk})
        return resp.get("Item")

    def _delete(self, pk: str, sk: str) -> None:
        self.table.delete_item(Key={"PK": pk, "SK": sk})

    def _query_sk_prefix(self, pk: str, sk_prefix: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        condition = Key("PK").eq(pk)
        if sk_prefix:
            # DynamoDB rejects begins_with on an empty string, so an empty
            # prefix means "every row in the partition".
            condition = condition & Key("SK").begins_with(sk_prefix)
        kwargs: dict[str, Any] = {"KeyConditionExpression": condition}
        while True:
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                return items
            kwargs["ExclusiveStartKey"] = last


# =============================================================================
# RunRepository — the run row, its sparse GSI3 projection, children,
# the tombstone, the ERASED# marker and the outbox-with-state transaction.
# Satisfies the duck-typed ``runs`` port used by RunService.
# =============================================================================


class RunRepository(_TableAdapter):
    """Run rows (``base_key``, sparse GSI3 projection)."""

    _MODEL = None  # resolved lazily to avoid a domain import at module load

    @staticmethod
    def _run_model() -> Any:
        from domain.models import Run

        return Run

    def _run_item(self, run: Any) -> dict[str, Any]:
        pk, sk = run_keys(run.tenant_id, run.run_id)
        item = _to_item(run)
        item["PK"] = pk
        item["SK"] = sk
        item["record_type"] = "fabric_run"
        # sparse index: only the run row carries these, so GSI3 holds one
        # entry per run (one Query, Limit 1, finds it by run id alone).
        item["GSI3PK"] = f"RUN#{run.run_id}"
        item["GSI3SK"] = "RUN"
        # The INCLUDE projection carries exactly the fields plus traceId.
        item["run_kind"] = run.kind.value if hasattr(run.kind, "value") else run.kind
        # Run-list overloading: two extra index entries so
        # GET /agents/runs is a Query — one per-actor (GSI1), one tenant-wide
        # (GSI2), both sorted {startedAt}#{runId}. The projected fields (actor,
        # kind, status) are rewritten with every change (projected_fields),
        # so a status/agent filter reads them off the projection row directly.
        actor_id = (run.actor or {}).get("id") if isinstance(run.actor, dict) else None
        if actor_id:
            g1pk, g1sk = run_actor_runs_gsi1(run.tenant_id, actor_id, run.started_at, run.run_id)
            item["GSI1PK"], item["GSI1SK"] = g1pk, g1sk
        g2pk, g2sk = run_tenant_runs_gsi2(run.tenant_id, run.started_at, run.run_id)
        item["GSI2PK"], item["GSI2SK"] = g2pk, g2sk
        return item

    def put(self, run: Any) -> None:
        self._put_pointers(run_pointers(run))
        item = self._run_item(run)
        # The run-start observation is written with this status change,
        # and is not kept on the run row.
        observation = item.pop("run_start_observation", None)
        extra = [health_observation_item_for_start(observation)] if observation else None
        self._put(item, extra_items=extra)
        if observation is not None:
            run.run_start_observation = None
        if getattr(run, "parent_run_id", None):
            # A pointer in the parent's partition, so the cancel cascade
            # reads a run's children with one Query instead of a scan.
            pk, _ = run_keys(run.tenant_id, run.parent_run_id)
            self._put(
                {
                    "PK": pk,
                    "SK": f"CHILD#{run.run_id}",
                    "record_type": "fabric_run_child",
                    "tenant_id": run.tenant_id,
                    "run_id": run.run_id,
                }
            )

    def get(self, run_id: str, tenant_id: str | None = None) -> Any:
        """Point-read a run.

        RunService calls ``get(run_id)`` with no tenant; we resolve the tenant
        through the index (one Query, Limit 1) and then read the base row.
        When a tenant is known the caller may pass it to skip the index.
        """
        if tenant_id is None:
            projected = self.lookup(run_id)
            if projected is None:
                return None
            tenant_id = projected["tenant_id"]
        pk, sk = run_keys(tenant_id, run_id)
        item = self._get(pk, sk)
        if item is None:
            return None
        return self._run_model().model_validate(strip_dynamo_keys(item))

    def lookup(self, run_id: str) -> dict[str, Any] | None:
        """run-auth projection: one Query on GSI3 by run id (never a scan)."""
        resp = self.table.query(
            IndexName=RUN_INDEX_NAME,
            KeyConditionExpression=Key("GSI3PK").eq(f"RUN#{run_id}") & Key("GSI3SK").eq("RUN"),
            Limit=1,
        )
        items = resp.get("Items", [])
        if not items:
            return None
        item = items[0]
        projection: dict[str, Any] = {"PK": item.get("PK")}
        for field in _RUN_PROJECTION_FIELDS:
            if field in item:
                projection[field] = item[field]
        return projection

    def list_runs(
        self,
        tenant_id: str,
        *,
        actor_id: str | None = None,
        agent_id: str | None = None,
        kind: str | None = None,
        status: str | None = None,
        started_from: str | None = None,
        started_to: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> tuple[list[Any], str | None]:
        """List a tenant's runs, newest first.

        Two access patterns on one method:

        * with ``actor_id`` — the per-actor list via GSI1
          (``TENANT#{t}#ACTOR#{actorId}#RUNS``);
        * without it — the tenant-wide list via GSI2 (``TENANT#{t}#RUNS``).

        Both are keyed ``{startedAt}#{runId}`` and read with
        ``ScanIndexForward=False`` so the newest run comes first. ``started_from`` /
        ``started_to`` bound the key range on ``startedAt`` (a Query condition, not
        a post-filter); ``agent_id``, ``kind`` and ``status`` are applied as a
        DynamoDB ``FilterExpression`` over the ALL-projected rows. The cursor is
        opaque (base64 of ``LastEvaluatedKey``); ``next_cursor`` is ``None`` on the
        last page. Never a scan: both partitions are tenant-scoped by construction.
        """
        _require_tenant_id(tenant_id)
        if actor_id:
            index = "GSI1"
            pk_name, sk_name = "GSI1PK", "GSI1SK"
            condition = Key(pk_name).eq(run_actor_runs_pk(tenant_id, actor_id))
        else:
            index = "GSI2"
            pk_name, sk_name = "GSI2PK", "GSI2SK"
            condition = Key(pk_name).eq(run_tenant_runs_pk(tenant_id))

        # Bound the sort key by startedAt. The sort key is "{startedAt}#{runId}";
        # "{from}" <= key is inclusive of that instant, and appending U+FFFF to
        # "{to}" makes the upper bound inclusive of every run at that instant.
        if started_from and started_to:
            condition = condition & Key(sk_name).between(started_from, f"{started_to}\uffff")
        elif started_from:
            condition = condition & Key(sk_name).gte(started_from)
        elif started_to:
            condition = condition & Key(sk_name).lte(f"{started_to}\uffff")

        filters = self._run_list_filter(agent_id=agent_id, kind=kind, status=status)
        kwargs: dict[str, Any] = {
            "IndexName": index,
            "KeyConditionExpression": condition,
            "ScanIndexForward": False,
            "Limit": limit,
        }
        if filters is not None:
            kwargs["FilterExpression"] = filters
        start = _decode_cursor(cursor)
        if start:
            kwargs["ExclusiveStartKey"] = start

        resp = self.table.query(**kwargs)
        model = self._run_model()
        items = [model.model_validate(strip_dynamo_keys(i)) for i in resp.get("Items", [])]
        return items, _encode_cursor(resp.get("LastEvaluatedKey"))

    @staticmethod
    def _run_list_filter(*, agent_id: str | None, kind: str | None, status: str | None) -> Any:
        """Build the optional FilterExpression for the run list, or None."""
        from boto3.dynamodb.conditions import Attr

        clauses = []
        if agent_id:
            clauses.append(Attr("agent_id").eq(agent_id))
        if kind:
            # The run row carries both ``kind`` (model field) and the projected
            # ``run_kind``; filter on ``run_kind`` so it matches the enum .value.
            clauses.append(Attr("run_kind").eq(kind))
        if status:
            clauses.append(Attr("status").eq(status))
        if not clauses:
            return None
        combined = clauses[0]
        for clause in clauses[1:]:
            combined = combined & clause
        return combined

    def children_of(self, run_id: str) -> list[Any]:
        """Direct children of a run (the cancel cascade).

        ``put`` writes a ``CHILD#{childId}`` pointer into the parent's own
        partition, so this is one Query there, then a keyed read per child.
        Children share the parent's tenant.
        """
        parent = self.get(run_id)
        if parent is None:
            return []
        pk, _ = run_keys(parent.tenant_id, run_id)
        children: list[Any] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with("CHILD#")
        }
        while True:
            resp = self.table.query(**kwargs)
            for pointer in resp.get("Items", []):
                child = self.get(pointer["run_id"], tenant_id=parent.tenant_id)
                if child is not None:
                    children.append(child)
            last = resp.get("LastEvaluatedKey")
            if not last:
                return children
            kwargs["ExclusiveStartKey"] = last

    # -- the documents route's reads --------------------------

    def tombstone_of(self, run_id: str) -> dict[str, Any] | None:
        """Return the run's tombstone row if one stands, else None."""
        projected = self.lookup(run_id)
        # Once the run row is archived the entry is gone with it; the
        # tombstone is then read in the caller's own tenant. Another tenant's
        # tombstone is not found, which the documents route answers as 404
        # so no cross-tenant index is needed.
        tenant_id = projected["tenant_id"] if projected else get_current_context().tenant_id
        if not tenant_id:
            return None
        pk, sk = run_tombstone_keys(tenant_id, run_id)
        item = self._get(pk, sk)
        if item is None:
            return None
        return {"tenant_id": tenant_id, "run_id": run_id, **strip_dynamo_keys(item)}

    def actor_of(self, run_id: str) -> dict[str, Any] | None:
        """The run's actor id and tenant, for the documents route."""
        projected = self.lookup(run_id)
        if projected is None:
            return None
        actor = projected.get("actor") or {}
        return {"tenant_id": projected["tenant_id"], "actor_id": actor.get("id")}

    # -- tombstone + erased marker ---------------------------

    def put_tombstone(self, tombstone: Any) -> None:
        pk, sk = run_tombstone_keys(tombstone.tenant_id, tombstone.run_id)
        item = _to_item(tombstone)
        item["PK"] = pk
        item["SK"] = sk
        item["record_type"] = "fabric_run_tombstone"
        self._put(item)

    def put_erased_marker(self, tenant_id: str, *, created_at: str) -> None:
        pk, sk = erased_marker_keys(tenant_id)
        self._put(
            {
                "PK": pk,
                "SK": sk,
                "tenant_id": tenant_id,
                "created_at": created_at,
                "record_type": "fabric_erased_marker",
            }
        )

    def erased_marker(self, tenant_id: str) -> dict[str, Any] | None:
        pk, sk = erased_marker_keys(tenant_id)
        item = self._get(pk, sk)
        return strip_dynamo_keys(item) if item else None

    # -- outbox-with-state -----------------------------------------

    def put_run_with_outbox(self, run: Any, outbox: Any) -> None:
        """Write a run row and its outbox event in one transaction.

        Both land, or neither does. The outbox row is keyed under the
        tenant partition by ``outbox_keys`` and carries ``acting_service`` and
        the detail; the stream dispatcher forwards it to the relay queue.
        """
        self._put_pointers(run_pointers(run))
        self.transact_state_and_outbox(self._run_item(run), outbox)

    def transact_state_and_outbox(self, state_item: dict[str, Any], outbox: Any) -> None:
        """Commit any state row and an outbox row atomically."""
        o_pk, o_sk = outbox_keys(outbox.tenant_id, outbox.event_id)
        outbox_item = _to_item(outbox)
        outbox_item["PK"] = o_pk
        outbox_item["SK"] = o_sk
        outbox_item["record_type"] = "fabric_outbox"
        self._transact([state_item, outbox_item])


# =============================================================================
# SnapshotRepository — the registry snapshot a run pins.
# =============================================================================


class RunEventRepository(_TableAdapter):
    """Canonical run events, in the run's own partition (run ingest).

    Keyed ``EVENT#{sequence:012d}`` so a read from a sequence is one Query in
    order (``GET /agents/runs/{runId}/events``). A redelivered batch rewrites
    the same keys, so storing is idempotent.
    """

    _PREFIX = "EVENT#"

    def put_events(self, *, tenant_id: str, run_id: str, events: list[dict[str, Any]]) -> None:
        pk = run_pk(tenant_id, run_id)
        for event in events:
            item = {
                "PK": pk,
                "SK": f"{self._PREFIX}{int(event['sequence']):012d}",
                "record_type": "fabric_run_event",
                "run_id": run_id,
                "tenant_id": tenant_id,
                **{k: v for k, v in event.items() if v is not None},
            }
            self._put(item)

    def list_from(
        self, *, tenant_id: str, run_id: str, from_sequence: int, limit: int = 100
    ) -> list[dict[str, Any]]:
        resp = self.table.query(
            KeyConditionExpression=Key("PK").eq(run_pk(tenant_id, run_id))
            & Key("SK").between(f"{self._PREFIX}{max(from_sequence, 0):012d}", f"{self._PREFIX}~"),
            Limit=max(1, min(limit, 100)),
        )
        drop = {"PK", "SK", "record_type", "run_id", "tenant_id"}
        return [{k: v for k, v in i.items() if k not in drop} for i in resp.get("Items", [])]


class SnapshotRepository(_TableAdapter):
    """Registry snapshots, grouped under the run's partition.

    A snapshot carries no tenant of its own; it lives under its run's partition.
    RunService calls ``put(snapshot)`` with no tenant, so the adapter is bound to
    the request's tenant at construction (the API layer builds one RunService per
    request). A tenant may also be passed per call to override.
    """

    def __init__(self, table_name: str | None = None, *, tenant_id: str = "", table: Any = None):
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id

    def put(self, snapshot: Any, *, tenant_id: str | None = None) -> None:
        tid = tenant_id or self._tenant_id or _env_tenant()
        pk = run_pk(tid, snapshot.run_id)
        item = _to_item(snapshot)
        item["PK"] = pk
        item["SK"] = f"SNAPSHOT#{snapshot.registry_snapshot_id}"
        item["tenant_id"] = tid
        item["record_type"] = "fabric_registry_snapshot"
        self._put(item)

    def get(self, run_id: str, snapshot_id: str, *, tenant_id: str) -> Any:
        from domain.models import RegistrySnapshot

        item = self._get(run_pk(tenant_id, run_id), f"SNAPSHOT#{snapshot_id}")
        if item is None:
            return None
        return RegistrySnapshot.model_validate(strip_dynamo_keys(item))


# =============================================================================
# SessionRepository / MessageRepository / PreferenceRepository.
# Satisfy the SessionService ports (sessions.py).
# =============================================================================


def _session_user_pk(tenant_id: str, user_id: str) -> str:
    _require_tenant_id(tenant_id)
    if not user_id:
        raise ValueError("a user's session list needs the user id")
    return f"TENANT#{tenant_id}#USER#{user_id}#SESSIONS"


class SessionRepository(_TableAdapter):
    def get(self, tenant_id: str, session_id: str) -> Any:
        from domain.models import FabricSession

        pk, sk = session_keys(tenant_id, session_id)
        item = self._get(pk, sk)
        if item is None:
            return None
        return FabricSession.model_validate(strip_dynamo_keys(item))

    def put(self, session: Any) -> None:
        pk, sk = session_keys(session.tenant_id, session.session_id)
        item = _to_item(session)
        item["PK"] = pk
        item["SK"] = sk
        item["record_type"] = "fabric_session"
        # Tenant-wide enumeration (tenant eraser / actor enumeration): a GSI1
        # entry in the tenant's "all sessions" partition, so the deprovision
        # eraser lists every session (and from it every actor) with one Query
        # rather than a scan.
        g1pk, g1sk = session_tenant_gsi1(session.tenant_id, session.session_id)
        item["GSI1PK"], item["GSI1SK"] = g1pk, g1sk
        # The owner's chat list (GET /agents/sessions): GSI2, keyed by last
        # activity so the list reads newest first. GSI1 holds the tenant-wide
        # enumeration above, and an item has one entry per index.
        item["GSI2PK"] = _session_user_pk(session.tenant_id, session.user_id)
        item["GSI2SK"] = f"{session.updated_at}#{session.session_id}"
        self._put(item)

    def list_for_user(self, tenant_id: str, user_id: str) -> list[Any]:
        """The user's own chats, newest activity first (one GSI2 Query)."""
        from domain.models import FabricSession

        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "IndexName": "GSI2",
            "KeyConditionExpression": Key("GSI2PK").eq(_session_user_pk(tenant_id, user_id)),
            "ScanIndexForward": False,
        }
        while True:
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return [FabricSession.model_validate(strip_dynamo_keys(i)) for i in items]

    def list_for_tenant(self, tenant_id: str) -> list[Any]:
        """Every session of a tenant (tenant eraser / actor enumeration).

        One Query on the tenant's ``#SESSIONS`` GSI1 partition — never a scan.
        Returns the full session rows so the caller can both delete them and
        enumerate their ``(user_id, agent_id)`` actors for the Memory delete.
        """
        from domain.models import FabricSession

        _require_tenant_id(tenant_id)
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(session_tenant_pk(tenant_id)),
        }
        while True:
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return [FabricSession.model_validate(strip_dynamo_keys(i)) for i in items]

    def delete(self, tenant_id: str, session_id: str) -> None:
        pk, sk = session_keys(tenant_id, session_id)
        self._delete(pk, sk)


class MessageRepository(_TableAdapter):
    """Canonical message history, grouped with the session partition.

    SessionService's port is ``list(session_id)`` / ``append(message)`` /
    ``delete_for_session(session_id)`` — no tenant on the read calls, because
    the service has already proved ownership. The message key needs a tenant,
    so ``append`` reads it off the message and the read calls use a secondary
    key the message carries: the session's canonical history is stored under the
    session's partition, so we scope reads by a run-time tenant the caller sets.
    """

    def __init__(self, table_name: str | None = None, *, tenant_id: str = "", table: Any = None):
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id

    def for_tenant(self, tenant_id: str) -> MessageRepository:
        """Return a view bound to a tenant (so the id-only reads can key rows)."""
        return MessageRepository(self._table_name, tenant_id=tenant_id, table=self._table)

    def list(self, session_id: str) -> list[Any]:
        from domain.models import FabricMessage

        pk, _ = session_keys(self._require_tenant(), session_id)
        items = self._query_sk_prefix(pk, "MSG#")
        messages = [FabricMessage.model_validate(strip_dynamo_keys(i)) for i in items]
        return sorted(messages, key=lambda m: m.sequence)

    def append(self, message: Any) -> None:
        tenant_id = self._require_tenant()
        pk, sk = message_keys(tenant_id, message.session_id, f"{message.sequence:012d}")
        item = _to_item(message)
        item["PK"] = pk
        item["SK"] = sk
        item["record_type"] = "fabric_message"
        self._put(item)

    def delete_for_session(self, session_id: str) -> None:
        pk, _ = session_keys(self._require_tenant(), session_id)
        for item in self._query_sk_prefix(pk, "MSG#"):
            self._delete(item["PK"], item["SK"])

    def _require_tenant(self) -> str:
        if not self._tenant_id:
            raise ValueError(
                "MessageRepository needs a tenant; use .for_tenant(tenant_id) before reading"
            )
        return self._tenant_id


class PreferenceRepository(_TableAdapter):
    """The saved default model per user per agent."""

    @staticmethod
    def _keys(tenant_id: str, user_id: str, agent_id: str) -> tuple[str, str]:
        from shared_utilities.tenant_keys import user_pk

        return user_pk(tenant_id, user_id), f"AGENTPREF#{agent_id}"

    def get(self, tenant_id: str, user_id: str, agent_id: str) -> Any:
        from domain.models import UserAgentPreference

        pk, sk = self._keys(tenant_id, user_id, agent_id)
        item = self._get(pk, sk)
        if item is None:
            return None
        return UserAgentPreference.model_validate(strip_dynamo_keys(item))

    def put(self, pref: Any) -> None:
        pk, sk = self._keys(pref.tenant_id, pref.user_id, pref.agent_id)
        item = _to_item(pref)
        item["PK"] = pk
        item["SK"] = sk
        item["record_type"] = "fabric_user_agent_pref"
        self._put(item)

    def delete(self, tenant_id: str, user_id: str, agent_id: str) -> None:
        pk, sk = self._keys(tenant_id, user_id, agent_id)
        self._delete(pk, sk)

    def list_for_user(self, tenant_id: str, user_id: str) -> list[Any]:
        from domain.models import UserAgentPreference

        from shared_utilities.tenant_keys import user_pk

        items = self._query_sk_prefix(user_pk(tenant_id, user_id), "AGENTPREF#")
        prefs = [UserAgentPreference.model_validate(strip_dynamo_keys(i)) for i in items]
        prefs = [p for p in prefs if p.default_model_profile_id]
        return sorted(prefs, key=lambda p: p.updated_at, reverse=True)

    # RunService's prefs port is get_default/set_default (runs.py).
    def get_default(self, user_id: str, agent_id: str, *, tenant_id: str = "") -> str | None:
        pref = self.get(tenant_id or _env_tenant(), user_id, agent_id)
        return pref.default_model_profile_id if pref else None

    def set_default(
        self, user_id: str, agent_id: str, value: str | None, *, tenant_id: str = ""
    ) -> None:
        from domain.models import UserAgentPreference

        from shared_utilities.time_utils import utc_iso

        tid = tenant_id or _env_tenant()
        if value is None:
            self.delete(tid, user_id, agent_id)
            return
        self.put(
            UserAgentPreference(
                tenant_id=tid,
                user_id=user_id,
                agent_id=agent_id,
                default_model_profile_id=value,
                updated_at=utc_iso(),
            )
        )


# =============================================================================
# ActionRepository — ActionService port (actions.py).
# Also used by RunService's ``actions`` port (put / for_run).
# =============================================================================


class ActionRepository(_TableAdapter):
    def put_action(self, action: Any) -> None:
        self._put_pointers(action_pointers(action))
        pk, sk = action_keys(action.tenant_id, action.run_id or "orphan", action.action_id)
        item = _to_item(action)
        item["PK"] = pk
        item["SK"] = sk
        item["record_type"] = "fabric_action"
        # By-id overloading ("by actionId within the tenant"): one GSI1
        # entry keyed by the action's own id, so GET /agents/actions/{id} is a
        # Query (Limit 1) even for a scope action with no run.
        g1pk, g1sk = action_by_id_gsi1(action.tenant_id, action.action_id)
        item["GSI1PK"], item["GSI1SK"] = g1pk, g1sk
        # A sparse GSI2 entry while the action waits for a decision, so
        # GET /agents/actions?status=pending is one Query; rewriting the row
        # in any other status drops it from the index.
        status = getattr(action.status, "value", action.status)
        if status == "awaiting-approval":
            item["GSI2PK"] = f"TENANT#{action.tenant_id}#PENDING-ACTIONS"
            item["GSI2SK"] = f"{action.created_at}#{action.action_id}"
        self._put(item)

    def list_pending(self, tenant_id: str, *, limit: int = 200) -> list[Any]:
        """The tenant's actions waiting for a decision, oldest first."""
        from boto3.dynamodb.conditions import Key

        _require_tenant_id(tenant_id)
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "IndexName": "GSI2",
            "KeyConditionExpression": Key("GSI2PK").eq(f"TENANT#{tenant_id}#PENDING-ACTIONS"),
        }
        while len(items) < limit:
            resp = self.table.query(**kwargs)
            items.extend(resp.get("Items") or [])
            if not resp.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
        from domain.models import Action

        return [Action.model_validate(strip_dynamo_keys(i)) for i in items[:limit]]

    #: RunService's ``actions`` port names the write ``put``.
    put = put_action

    def put_approval(self, approval: Any) -> None:
        # The approval row is grouped with its action's run partition. The
        # action id encodes the run, but an approval carries only action_id;
        # we store it under the action's partition via a back-reference key.
        pk = f"APPROVAL#{approval.action_id}"
        item = _to_item(approval)
        item["PK"] = pk
        item["SK"] = f"APPROVAL#{approval.approval_id}"
        item["record_type"] = "fabric_approval"
        self._put(item)

    def approval_for(self, action: Any) -> Any:
        """The latest approval row of an action the caller already read.

        Approvals are keyed by their action id (``put_approval`` has only the
        approval). Callers pass the action they read through the tenant-scoped
        ``get_by_id``, so an approval is never read for another tenant's action.
        """
        from domain.models import ApprovalRequest

        items = self._query_sk_prefix(f"APPROVAL#{action.action_id}", "APPROVAL#")
        if not items:
            return None
        items.sort(key=lambda i: str(i.get("requested_at", "")))
        return ApprovalRequest.model_validate(strip_dynamo_keys(items[-1]))

    def for_run(self, run_id: str, *, tenant_id: str = "") -> list[Any]:
        from domain.models import Action

        tid = tenant_id or _env_tenant()
        items = self._query_sk_prefix(run_pk(tid, run_id), "ACTION#")
        return [Action.model_validate(strip_dynamo_keys(i)) for i in items]

    def get_action(self, run_id: str, action_id: str, *, tenant_id: str) -> Any:
        from domain.models import Action

        pk, sk = action_keys(tenant_id, run_id, action_id)
        item = self._get(pk, sk)
        if item is None:
            return None
        return Action.model_validate(strip_dynamo_keys(item))

    def get_by_id(self, tenant_id: str, action_id: str) -> Any:
        """Point-find an action by id within the tenant.

        One Query on GSI1 (``TENANT#{t}#ACTION#{id}``, Limit 1). The row carries
        ``run_id`` (or ``None`` for a Me-page scope action). A wrong-tenant id
        keys a different GSI1 partition and returns ``None``.
        """
        from domain.models import Action

        _require_tenant_id(tenant_id)
        g1pk, g1sk = action_by_id_gsi1(tenant_id, action_id)
        resp = self.table.query(
            IndexName="GSI1",
            KeyConditionExpression=Key("GSI1PK").eq(g1pk) & Key("GSI1SK").eq(g1sk),
            Limit=1,
        )
        items = resp.get("Items", [])
        if not items:
            return None
        return Action.model_validate(strip_dynamo_keys(items[0]))


# =============================================================================
# InterruptRepository — InterruptService port (interrupts.py) and
# RunService's ``interrupts`` port (put / for_run).
# =============================================================================


class InterruptRepository(_TableAdapter):
    def put(self, interrupt: Any) -> None:
        self._put_pointers(interrupt_pointers(interrupt))
        self._put(self._interrupt_item(interrupt))

    def _interrupt_item(self, interrupt: Any) -> dict[str, Any]:
        pk, sk = interrupt_keys(interrupt.tenant_id, interrupt.run_id, interrupt.interrupt_id)
        item = _to_item(interrupt)
        item["PK"] = pk
        item["SK"] = sk
        item["record_type"] = "fabric_interrupt"
        # By-id overloading ("by interruptId within the tenant"): one
        # GSI1 entry keyed by the interrupt's own id, so GET /agents/interrupts/
        # {id} is a Query (Limit 1) that does not need the run.
        g1pk, g1sk = interrupt_by_id_gsi1(interrupt.tenant_id, interrupt.interrupt_id)
        item["GSI1PK"], item["GSI1SK"] = g1pk, g1sk
        return item

    def for_run(self, run_id: str, *, tenant_id: str = "") -> list[Any]:
        from domain.models import RunInterrupt

        tid = tenant_id or _env_tenant()
        items = self._query_sk_prefix(run_pk(tid, run_id), "INTERRUPT#")
        return [RunInterrupt.model_validate(strip_dynamo_keys(i)) for i in items]

    def list_for_run(
        self, tenant_id: str, run_id: str, *, limit: int = 50, cursor: str | None = None
    ) -> tuple[list[Any], str | None]:
        """A run's interrupts, newest first (GET /agents/runs/{runId}/interrupts).

        The interrupts share the run's partition keyed ``INTERRUPT#{id}``;
        this Queries that partition with ``ScanIndexForward=False`` so the most
        recently opened interrupt comes first, cursor-paged. Never a scan — the
        run partition is tenant-scoped by construction.
        """
        from domain.models import RunInterrupt

        _require_tenant_id(tenant_id)
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(run_pk(tenant_id, run_id))
            & Key("SK").begins_with("INTERRUPT#"),
            "ScanIndexForward": False,
            "Limit": limit,
        }
        start = _decode_cursor(cursor)
        if start:
            kwargs["ExclusiveStartKey"] = start
        resp = self.table.query(**kwargs)
        items = [RunInterrupt.model_validate(strip_dynamo_keys(i)) for i in resp.get("Items", [])]
        return items, _encode_cursor(resp.get("LastEvaluatedKey"))

    def get(self, run_id: str, interrupt_id: str, *, tenant_id: str) -> Any:
        from domain.models import RunInterrupt

        pk, sk = interrupt_keys(tenant_id, run_id, interrupt_id)
        item = self._get(pk, sk)
        if item is None:
            return None
        return RunInterrupt.model_validate(strip_dynamo_keys(item))

    def get_by_id(self, tenant_id: str, interrupt_id: str) -> Any:
        """Point-find an interrupt by id within the tenant.

        One Query on GSI1 (``TENANT#{t}#INTERRUPT#{id}``, Limit 1). The row
        carries ``run_id``, so a caller that then needs run context has it. A
        wrong-tenant id keys a different GSI1 partition and returns ``None``.
        """
        from domain.models import RunInterrupt

        _require_tenant_id(tenant_id)
        g1pk, g1sk = interrupt_by_id_gsi1(tenant_id, interrupt_id)
        resp = self.table.query(
            IndexName="GSI1",
            KeyConditionExpression=Key("GSI1PK").eq(g1pk) & Key("GSI1SK").eq(g1sk),
            Limit=1,
        )
        items = resp.get("Items", [])
        if not items:
            return None
        return RunInterrupt.model_validate(strip_dynamo_keys(items[0]))


# =============================================================================
# IdempotencyRepository — RunService's ``idempotency`` port (runs.py).
# =============================================================================


class IdempotencyRepository(_TableAdapter):
    """The idempotency ledger.

    The scope the RunService passes is ``"{tenant}|{route}"``; the tenant is the
    part before the first ``|`` (see ``RunService.idempotent``). Every row is
    keyed by ``idempotency_keys`` under that tenant's partition.
    """

    @staticmethod
    def _tenant_of(scope: str) -> str:
        return scope.split("|", 1)[0]

    def _keys(self, scope: str, key: str) -> tuple[str, str]:
        return idempotency_keys(self._tenant_of(scope), f"{scope}#{key}")

    def get(self, scope: str, key: str) -> dict[str, Any] | None:
        pk, sk = self._keys(scope, key)
        item = self._get(pk, sk)
        return strip_dynamo_keys(item) if item else None

    def put_in_progress(self, scope: str, key: str, *, tenant_id: str, request_hash: str) -> None:
        pk, sk = self._keys(scope, key)
        self._put(
            {
                "PK": pk,
                "SK": sk,
                "tenant_id": tenant_id,
                "status": "in-progress",
                "request_hash": request_hash,
                "record_type": "fabric_idempotency",
            }
        )

    def complete(self, scope: str, key: str, *, request_hash: str, result: Any) -> None:
        pk, sk = self._keys(scope, key)
        self._put(
            {
                "PK": pk,
                "SK": sk,
                "tenant_id": self._tenant_of(scope),
                "status": "completed",
                "request_hash": request_hash,
                "result": floats_to_decimal(_result_payload(result)),
                "record_type": "fabric_idempotency",
            }
        )

    def release(self, scope: str, key: str) -> None:
        pk, sk = self._keys(scope, key)
        self._delete(pk, sk)


def _result_payload(result: Any) -> Any:
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json")
    if isinstance(result, dict):
        return result
    return {"value": str(result)}


# =============================================================================
# Registry repositories — AgentRegistry / SkillRegistry / ModelRegistry /
# Router / Policy ports. Registry rows are keyed by ``registry_keys``.
# =============================================================================


class AgentRegistryRepository(_TableAdapter):
    """Satisfies ``agents_registry.AgentRepository``.

    An agent lives in its owner's partition: the owning tenant's
    registry, or the platform tenant's for a platform agent such as the seeded
    interface agent. Reads by id look in the caller's tenant first, then the
    platform; an agent's versions and deployments sit beside it.
    """

    _PLATFORM = "platform"

    def __init__(
        self,
        table_name: str | None = None,
        *,
        tenant_id: str = "",
        runtime_profiles: dict[str, Any] | None = None,
        table: Any = None,
    ) -> None:
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id or _env_tenant()
        self._runtime_profiles = runtime_profiles
        self._owner_cache: dict[str, str] = {}

    @property
    def runtime_profiles(self) -> dict[str, Any]:
        """The platform's runtime profiles (PlatformSeeder), for auto-deployments.

        Loaded on first use from the platform partition. Without them a publish
        wrote deployments with no runtime and no endpoint.
        """
        if self._runtime_profiles is None:
            profiles = RuntimeProfileRepository(self._table_name, table=self._table).list()
            self._runtime_profiles = {p.runtime_profile_id: p for p in profiles}
        return self._runtime_profiles

    def _reg(self, registry: str, entity_id: str, *, owner: str | None = None) -> tuple[str, str]:
        return registry_keys(owner or self._tenant_id, registry, entity_id)

    def _owner_of(self, agent_id: str) -> str:
        """The partition holding the agent: the caller's tenant, else the platform."""
        if agent_id in self._owner_cache:
            return self._owner_cache[agent_id]
        owner = self._tenant_id
        if self._get(*self._reg("agents", f"{agent_id}#META")) is None and self._get(
            *self._reg("agents", f"{agent_id}#META", owner=self._PLATFORM)
        ):
            owner = self._PLATFORM
        self._owner_cache[agent_id] = owner
        return owner

    @classmethod
    def _owner_for(cls, agent: Any) -> str:
        scope = getattr(agent.owner_scope, "value", agent.owner_scope)
        return cls._PLATFORM if scope == "platform" else agent.owner_tenant_id

    def get_agent(self, agent_id: str) -> Any:
        from domain.models import FabricAgent

        item = self._get(*self._reg("agents", f"{agent_id}#META", owner=self._owner_of(agent_id)))
        return FabricAgent.model_validate(strip_dynamo_keys(item)) if item else None

    def put_agent(self, agent: Any) -> None:
        owner = self._owner_for(agent)
        if owner not in (self._tenant_id, self._PLATFORM):
            raise ValueError("an agent is written only to the caller's tenant or the platform")
        pk, sk = self._reg("agents", f"{agent.agent_id}#META", owner=owner)
        item = _to_item(agent)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = "fabric_agent"
        self._put(item)
        self._owner_cache[agent.agent_id] = owner

    def list_agents(self) -> list[Any]:
        """The agents a tenant sees: its own, then the platform's (AgentList)."""
        from domain.models import FabricAgent

        agents: list[Any] = []
        for owner in dict.fromkeys((self._tenant_id, self._PLATFORM)):
            pk, _ = self._reg("agents", "", owner=owner)
            for item in self._query_sk_prefix(pk, ""):
                if item.get("record_type") == "fabric_agent":
                    agents.append(FabricAgent.model_validate(strip_dynamo_keys(item)))
        return agents

    def get_version(self, agent_id: str, version: str) -> Any:
        from domain.models import AgentVersion

        item = self._get(
            *self._reg("agents", f"{agent_id}#VER#{version}", owner=self._owner_of(agent_id))
        )
        return AgentVersion.model_validate(strip_dynamo_keys(item)) if item else None

    def list_versions(self, agent_id: str) -> list[Any]:
        from domain.models import AgentVersion
        from domain.versioning import version_sort_key

        pk, _ = self._reg("agents", "", owner=self._owner_of(agent_id))
        items = self._query_sk_prefix(pk, f"{agent_id}#VER#")
        versions = [AgentVersion.model_validate(strip_dynamo_keys(i)) for i in items]
        return sorted(versions, key=lambda v: version_sort_key(v.version))

    def put_version(self, version: Any) -> None:
        pk, sk = self._reg(
            "agents",
            f"{version.agent_id}#VER#{version.version}",
            owner=self._owner_of(version.agent_id),
        )
        item = _to_item(version)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = "fabric_agent_version"
        self._put(item)

    def put_deployment(self, dep: Any) -> None:
        pk, sk = self._reg(
            "agents", f"{dep.agent_id}#DEP#{dep.deployment_id}", owner=self._owner_of(dep.agent_id)
        )
        item = _to_item(dep)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = "fabric_deployment"
        owner = self._owner_of(dep.agent_id)
        item["deployment_owner"] = owner
        # The health worker lists every deployment through this entry.
        item["GSI1PK"], item["GSI1SK"] = deployment_index_gsi1(
            owner, dep.agent_id, dep.deployment_id
        )
        self._put(item)

    def list_deployments(self, agent_id: str) -> list[Any]:
        from domain.models import AgentDeployment

        pk, _ = self._reg("agents", "", owner=self._owner_of(agent_id))
        items = self._query_sk_prefix(pk, f"{agent_id}#DEP#")
        return [AgentDeployment.model_validate(strip_dynamo_keys(i)) for i in items]

    def list_active_for_version(self, agent_id: str, version: str) -> list[Any]:
        """Router port: active deployments of a resolved version."""
        from domain.models import DeploymentStatus

        return [
            d
            for d in self.list_deployments(agent_id)
            if d.version == version and d.status is DeploymentStatus.ACTIVE
        ]

    # publish-validation reference lookups
    def skill_version_entitled(self, skill_id: str, version: str, owner: str) -> bool:  # noqa: ARG002
        """A published version of a platform or tenant skill.

        Agents are platform- or tenant-owned, so they pin only skills every
        member of the tenant may use: a team or user skill is not entitled,
        and neither is a retired one.
        """
        for partition in dict.fromkeys((self._tenant_id, self._PLATFORM)):
            meta = self._get(*self._reg("skills", f"{skill_id}#META", owner=partition))
            if meta is None:
                continue
            if meta.get("owner_scope") not in ("platform", "tenant"):
                return False
            if meta.get("status") == "retired":
                return False
            return (
                self._get(*self._reg("skills", f"{skill_id}#VER#{version}", owner=partition))
                is not None
            )
        return False

    def tool_known(self, tool_id: str) -> bool:
        for owner in dict.fromkeys((self._tenant_id, self._PLATFORM)):
            if self._get(*self._reg("tools", tool_id, owner=owner)):
                return True
        return False

    def model_profile(self, model_profile_id: str) -> Any:
        from domain.models import ModelProfile

        # Model profiles are platform-curated, as ModelRegistryRepository keeps them.
        item = self._get(*self._reg("models", model_profile_id, owner=self._PLATFORM))
        return ModelProfile.model_validate(strip_dynamo_keys(item)) if item else None


# -- Health observations and the deployment index ----
#
# A HealthObservation names a deployment id and an outcome, never tenant
# content, so the rows live in the platform partition keyed by subject, sorted
# by time, and expire after a day (kept at least 15 minutes and 5 starts).
# Every deployment row carries a GSI1 entry in one platform partition, so the
# health worker lists the fleet with one Query instead of a scan.

_HEALTH_TTL_SECONDS = 24 * 60 * 60
DEPLOYMENT_INDEX_PK = "TENANT#platform#DEPLOYMENTS"


def health_observation_pk(subject_type: str, subject_id: str) -> str:
    return f"TENANT#platform#HEALTH#{subject_type}#{subject_id}"


def deployment_index_gsi1(owner: str, agent_id: str, deployment_id: str) -> tuple[str, str]:
    _require_tenant_id(owner)
    return DEPLOYMENT_INDEX_PK, f"{owner}#{agent_id}#{deployment_id}"


def _health_item(obs: Any) -> dict[str, Any]:
    from datetime import datetime

    item = _to_item(obs)
    item["PK"] = health_observation_pk(obs.subject_type, obs.subject_id)
    item["SK"] = f"{obs.observed_at}#{uuid.uuid4().hex[:8]}"
    item["record_type"] = "fabric_health_observation"
    observed = datetime.fromisoformat(obs.observed_at.replace("Z", "+00:00"))
    item["ttl"] = int(observed.timestamp()) + _HEALTH_TTL_SECONDS
    return item


def health_observation_item_for_start(observation: dict[str, Any]) -> dict[str, Any]:
    """The deployment-health observation row for a run's start."""
    from domain.models import HealthObservation

    return _health_item(
        HealthObservation(
            subject_type="deployment",
            subject_id=observation["deployment_id"],
            source="run-start",
            outcome=observation["outcome"],
            observed_at=observation["observed_at"],
        )
    )


class HealthObservationRepository(_TableAdapter):
    """Deployment-health observation rows: written by RunService (through RunRepository) and the health worker."""

    def put(self, obs: Any) -> None:
        self._put(_health_item(obs))

    def recent_starts(self, deployment_id: str, *, limit: int = 50) -> list[Any]:
        """The deployment's run starts, newest first (health reads the last 5 and 15 minutes)."""
        from domain.models import HealthObservation

        resp = self.table.query(
            KeyConditionExpression=Key("PK").eq(health_observation_pk("deployment", deployment_id)),
            ScanIndexForward=False,
            Limit=limit,
        )
        return [
            HealthObservation.model_validate(strip_dynamo_keys(i))
            for i in resp.get("Items", [])
            if i.get("source") == "run-start"
        ]


class DeploymentIndex(_TableAdapter):
    """Every deployment of every owner, through the GSI1 index entry."""

    def all(self) -> list[tuple[str, Any]]:
        from domain.models import AgentDeployment

        found: list[tuple[str, Any]] = []
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(DEPLOYMENT_INDEX_PK),
        }
        while True:
            resp = self.table.query(**kwargs)
            for item in resp.get("Items", []):
                found.append(
                    (
                        item.get("deployment_owner", ""),
                        AgentDeployment.model_validate(strip_dynamo_keys(item)),
                    )
                )
            last = resp.get("LastEvaluatedKey")
            if not last:
                return found
            kwargs["ExclusiveStartKey"] = last

    def put_health(self, owner: str, dep: Any, outbox: Any) -> None:
        """Set only health and its check time, with ``outbox``, in one transaction.

        Only the two health fields are written, so an operator change to the
        same row between the worker's read and this write is kept. The row must
        still exist and must not be retired.
        """
        pk, sk = registry_keys(owner, "agents", f"{dep.agent_id}#DEP#{dep.deployment_id}")
        o_pk, o_sk = outbox_keys(outbox.tenant_id, outbox.event_id)
        outbox_item = _to_item(outbox)
        outbox_item["PK"], outbox_item["SK"] = o_pk, o_sk
        outbox_item["record_type"] = "fabric_outbox"
        name = self._table_name or self.table.name
        self.client.transact_write_items(
            TransactItems=[
                {
                    "Update": {
                        "TableName": name,
                        "Key": _marshal({"PK": pk, "SK": sk}),
                        "UpdateExpression": "SET health = :h, health_checked_at = :t",
                        "ConditionExpression": "attribute_exists(PK) AND #s <> :retired",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": _marshal(
                            {
                                ":h": dep.health.value,
                                ":t": dep.health_checked_at,
                                ":retired": "retired",
                            }
                        ),
                    }
                },
                {"Put": {"TableName": name, "Item": _marshal(outbox_item)}},
                *[
                    {"Put": {"TableName": name, "Item": _marshal(i)}}
                    for i in audit_items_for([outbox_item])
                ],
            ]
        )


# -- Per-chat tool selection --------------------------------------


class ToolSelectionRepository(_TableAdapter):
    """The selection row beside its session; written only over the version it replaces."""

    def __init__(self, table_name: str | None = None, *, tenant_id: str = "", table: Any = None):
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id or _env_tenant()

    def _keys(self, session_id: str) -> tuple[str, str]:
        pk, _ = session_keys(self._tenant_id, session_id)
        return pk, "TOOL-SELECTION"

    def get_selection(self, session_id: str) -> Any:
        from domain.models import SessionToolSelection

        item = self._get(*self._keys(session_id))
        return SessionToolSelection.model_validate(strip_dynamo_keys(item)) if item else None

    def put_selection(self, selection: Any, *, expected_version: int) -> None:
        from botocore.exceptions import ClientError
        from domain.tool_selection import SelectionRace

        pk, sk = self._keys(selection.session_id)
        item = _to_item(selection)
        item.update(PK=pk, SK=sk, record_type="fabric_tool_selection")
        try:
            self.table.put_item(
                Item=item,
                ConditionExpression=(
                    "attribute_not_exists(PK)"
                    if expected_version == 0
                    else "configuration_version = :v"
                ),
                **(
                    {}
                    if expected_version == 0
                    else {"ExpressionAttributeValues": {":v": expected_version}}
                ),
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise SelectionRace() from exc
            raise


# -- Agent item assignments -------------------------------


class AssignmentRepository(_TableAdapter):
    """Assignments in the tenant's registry partition, platform ones in the platform's."""

    _PLATFORM = "platform"

    def __init__(self, table_name: str | None = None, *, tenant_id: str = "", table: Any = None):
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id or _env_tenant()

    def _owner(self, scope: Any) -> str:
        return self._PLATFORM if getattr(scope, "value", scope) == "platform" else self._tenant_id

    def for_agent(self, agent_id: str) -> list[Any]:
        from domain.models import AgentItemAssignment

        out: list[Any] = []
        for owner in dict.fromkeys((self._tenant_id, self._PLATFORM)):
            pk, _ = registry_keys(owner, "assignments", "")
            out.extend(
                AgentItemAssignment.model_validate(strip_dynamo_keys(i))
                for i in self._query_sk_prefix(pk, f"{agent_id}#")
                if i.get("record_type") == "fabric_assignment"
            )
        return out

    def get(self, assignment_id: str) -> Any:
        for owner in dict.fromkeys((self._tenant_id, self._PLATFORM)):
            pk, _ = registry_keys(owner, "assignments", "")
            for i in self._query_sk_prefix(pk, ""):
                if i.get("assignment_id") == assignment_id:
                    from domain.models import AgentItemAssignment

                    return AgentItemAssignment.model_validate(strip_dynamo_keys(i))
        return None

    def put(self, assignment: Any) -> bool:
        """At most one per (agent, type, item, scope): False when it exists."""
        from botocore.exceptions import ClientError

        pk, _ = registry_keys(self._owner(assignment.scope), "assignments", "")
        item = _to_item(assignment)
        item.update(
            PK=pk,
            SK=f"{assignment.agent_id}#{assignment.item_type}#{assignment.item_id}",
            record_type="fabric_assignment",
        )
        try:
            self.table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def for_item(self, item_type: str, item_id: str) -> list[Any]:
        """Every assignment of one skill, server or tool, in both partitions."""
        from domain.models import AgentItemAssignment

        out: list[Any] = []
        for owner in dict.fromkeys((self._tenant_id, self._PLATFORM)):
            pk, _ = registry_keys(owner, "assignments", "")
            out.extend(
                AgentItemAssignment.model_validate(strip_dynamo_keys(i))
                for i in self._query_sk_prefix(pk, "")
                if i.get("record_type") == "fabric_assignment"
                and i.get("item_type") == item_type
                and i.get("item_id") == item_id
            )
        return out

    def removal_entries(
        self, assignments: list[Any], *, performed_by: str, correlation_id: str | None = None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """The Delete entries and their audit rows, for another write's transaction.

        Retiring a skill or a server removes its assignments in the same
        TransactWriteItems as the retire, each with a
        ``registry_changed`` record naming what was removed.
        """
        from datetime import UTC, datetime

        from domain.audit_records import assignment_removed

        name = self._table_name or self.table.name
        now = datetime.now(UTC).isoformat()
        deletes: list[dict[str, Any]] = []
        audits: list[dict[str, Any]] = []
        for a in assignments:
            pk, _ = registry_keys(self._owner(a.scope), "assignments", "")
            sk = f"{a.agent_id}#{a.item_type}#{a.item_id}"
            deletes.append({"Delete": {"TableName": name, "Key": {"PK": pk, "SK": sk}}})
            record = assignment_removed(
                tenant_id=a.tenant_id or self._tenant_id,
                agent_id=a.agent_id,
                item_type=a.item_type,
                item_id=a.item_id,
                assignment_id=a.assignment_id,
                performed_by=performed_by,
                correlation_id=correlation_id,
                now=now,
            )
            o_pk, o_sk = outbox_keys(record.tenant_id, record.event_id)
            row = _to_item(record)
            row["PK"], row["SK"], row["record_type"] = o_pk, o_sk, "fabric_outbox"
            audits.append(row)
        return deletes, audits

    def delete(self, assignment: Any) -> None:
        pk, _ = registry_keys(self._owner(assignment.scope), "assignments", "")
        self.table.delete_item(
            Key={
                "PK": pk,
                "SK": f"{assignment.agent_id}#{assignment.item_type}#{assignment.item_id}",
            }
        )


# -- ToolRegistry -------------------------------
#
# A server, its credential profile and its tools live in the owner's registry
# partition: the tenant's, or the platform's for a platform server. Tools share
# the ``tools`` registry with the seeded medialake-api catalogue, so
# GET /agents/tools lists both. The server key claim lives in the platform
# partition and is never deleted.


SERVER_INDEX_PK = "TENANT#platform#MCP-SERVERS"


class ServerActivityRepository(_TableAdapter):
    """A server's activity, projected by the outbox relay.

    One partition per tenant and server, ``ACTIVITY#{occurredAt}#{eventId}``
    sorted, read newest first; entries expire after 30 days (TTL).
    """

    def list(
        self, tenant_id: str, server_id: str, *, limit: int, cursor: str | None = None
    ) -> tuple[list[dict[str, Any]], str | None]:
        _require_tenant_id(tenant_id)
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}#SERVERACTIVITY#{server_id}")
            & Key("SK").begins_with("ACTIVITY#"),
            "ScanIndexForward": False,
            "Limit": limit,
        }
        start = _decode_cursor(cursor)
        if start:
            kwargs["ExclusiveStartKey"] = start
        resp = self.table.query(**kwargs)
        return resp.get("Items", []), _encode_cursor(resp.get("LastEvaluatedKey"))


class McpServerRepository(_TableAdapter):
    """Satisfies the ToolRegistryService repository port."""

    _PLATFORM = "platform"

    def __init__(self, table_name: str | None = None, *, tenant_id: str = "", table: Any = None):
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id or _env_tenant()

    def _owners(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((self._tenant_id, self._PLATFORM)))

    @classmethod
    def _owner_of(cls, scope: Any, tenant_id: str) -> str:
        return cls._PLATFORM if getattr(scope, "value", scope) == "platform" else tenant_id

    def _read(self, registry: str, entity_id: str, model: Any) -> Any:
        for owner in self._owners():
            item = self._get(*registry_keys(owner, registry, entity_id))
            if item:
                return model.model_validate(strip_dynamo_keys(item))
        return None

    def _write(
        self, registry: str, entity_id: str, value: Any, owner: str, record_type: str
    ) -> None:
        pk, sk = registry_keys(owner, registry, entity_id)
        item = _to_item(value)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = record_type
        self._put(item)

    # servers
    def get_server(self, server_id: str) -> Any:
        from domain.models import McpServer

        return self._read("mcp-servers", server_id, McpServer)

    def put_server(self, server: Any) -> None:
        owner = self._owner_of(server.owner_scope, server.tenant_id)
        pk, sk = registry_keys(owner, "mcp-servers", server.server_id)
        item = _to_item(server)
        item.update(
            PK=pk,
            SK=sk,
            record_type="fabric_mcp_server",
            # The health worker reads every server through this index.
            GSI1PK=SERVER_INDEX_PK,
            GSI1SK=f"{owner}#{server.server_id}",
            server_owner=owner,
        )
        self._put(item)

    def all_servers(self) -> list[Any]:
        """Every server of every owner, through the GSI1 index entry."""
        from domain.models import McpServer

        found: list[Any] = []
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(SERVER_INDEX_PK),
        }
        while True:
            resp = self.table.query(**kwargs)
            found.extend(
                McpServer.model_validate(strip_dynamo_keys(i)) for i in resp.get("Items", [])
            )
            last = resp.get("LastEvaluatedKey")
            if not last:
                return found
            kwargs["ExclusiveStartKey"] = last

    def list_servers(self) -> list[Any]:
        from domain.models import McpServer

        out: list[Any] = []
        for owner in self._owners():
            pk, _ = registry_keys(owner, "mcp-servers", "")
            out.extend(
                McpServer.model_validate(strip_dynamo_keys(i))
                for i in self._query_sk_prefix(pk, "")
                if i.get("record_type") == "fabric_mcp_server"
            )
        return out

    # credential profiles
    def get_profile(self, profile_id: str) -> Any:
        from domain.models import CredentialProfile

        return (
            self._read("credential-profiles", profile_id, CredentialProfile) if profile_id else None
        )

    def put_profile(self, profile: Any) -> None:
        owner = (
            self._PLATFORM
            if getattr(profile.owner_scope, "value", profile.owner_scope) == "platform"
            else self._tenant_id
        )
        self._write(
            "credential-profiles",
            profile.credential_profile_id,
            profile,
            owner,
            "fabric_credential_profile",
        )

    # tools
    def get_tool(self, tool_id: str) -> Any:
        from domain.models import ToolDefinition

        for owner in self._owners():
            item = self._get(*registry_keys(owner, "tools", tool_id))
            if item and item.get("gateway_tool_name") and item.get("digest"):
                return ToolDefinition.model_validate(strip_dynamo_keys(item))
        return None

    def put_tool(self, tool: Any) -> None:
        server = self.get_server(tool.server_id)
        owner = self._owner_of(server.owner_scope, server.tenant_id) if server else self._tenant_id
        self._write("tools", tool.tool_id, tool, owner, "fabric_tool")

    def tools_of(self, server_id: str) -> list[Any]:
        from domain.models import ToolDefinition

        out: list[Any] = []
        for owner in self._owners():
            pk, _ = registry_keys(owner, "tools", "")
            out.extend(
                ToolDefinition.model_validate(strip_dynamo_keys(i))
                for i in self._query_sk_prefix(pk, "")
                if i.get("record_type") == "fabric_tool"
                and i.get("server_id") == server_id
                and i.get("digest")
            )
        return out

    def claim_server_key(self, key: str) -> bool:
        """Claim a server key for the whole deployment; False on a clash."""
        from botocore.exceptions import ClientError

        pk, sk = registry_keys(self._PLATFORM, "server-keys", f"SERVERKEY#{key}")
        try:
            self.table.put_item(
                Item={"PK": pk, "SK": sk, "record_type": "fabric_server_key", "server_key": key},
                ConditionExpression="attribute_not_exists(PK)",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True


# -- Delegation grants ---------------------------------------------
#
# A grant lives in its parent run's partition (``DELEGATION#{id}``), with a
# GSI1 by-id entry so GET /agents/delegations/{id} is a Query that does not
# need the run. The child run carries ``delegation_id``, so the child's grant
# is the child row's pointer plus one by-id read.


def delegation_by_id_gsi1(tenant_id: str, delegation_id: str) -> tuple[str, str]:
    _require_tenant_id(tenant_id)
    return f"TENANT#{tenant_id}#DELEGATION#{delegation_id}", "DELEGATION"


class DelegationGrantRepository(_TableAdapter):
    def put(self, grant: Any) -> None:
        item = _to_item(grant)
        item["PK"] = run_pk(_require_tenant_id(grant.tenant_id), grant.parent_run_id)
        item["SK"] = f"DELEGATION#{grant.delegation_id}"
        item["record_type"] = "fabric_delegation"
        item["GSI1PK"], item["GSI1SK"] = delegation_by_id_gsi1(grant.tenant_id, grant.delegation_id)
        self._put(item)

    def get(self, tenant_id: str, delegation_id: str) -> Any:
        from domain.models import DelegationGrant

        g1pk, g1sk = delegation_by_id_gsi1(tenant_id, delegation_id)
        resp = self.table.query(
            IndexName="GSI1",
            KeyConditionExpression=Key("GSI1PK").eq(g1pk) & Key("GSI1SK").eq(g1sk),
            Limit=1,
        )
        items = resp.get("Items") or []
        if not items or items[0].get("tenant_id") != tenant_id:
            return None
        return DelegationGrant.model_validate(strip_dynamo_keys(items[0]))

    def for_child(self, tenant_id: str, child_run_id: str) -> Any:
        child = RunRepository(self._table_name, table=self._table).get(
            child_run_id, tenant_id=tenant_id
        )
        if child is None or not getattr(child, "delegation_id", None):
            return None
        return self.get(tenant_id, child.delegation_id)

    def for_parent(self, tenant_id: str, parent_run_id: str) -> list[Any]:
        from domain.models import DelegationGrant

        items = self._query_sk_prefix(
            run_pk(_require_tenant_id(tenant_id), parent_run_id), "DELEGATION#"
        )
        return [DelegationGrant.model_validate(strip_dynamo_keys(i)) for i in items]


# -- The prompt projection ---------------------------------------
#
# One row per published prompt version, in the prompt's tenant registry, keyed
# so a prompt's versions are one Query. Each consumed event id is kept for a
# week, written with a condition, so a redelivered event changes nothing.

_PROMPT_EVENT_TTL_SECONDS = 7 * 24 * 60 * 60


class PromptTemplateRefRepository(_TableAdapter):
    """Satisfies ``prompt_projection.ProjectionStore``."""

    def _keys(self, tenant_id: str, prompt_id: str, version: int | None = None) -> tuple[str, str]:
        entity = f"{prompt_id}#" if version is None else f"{prompt_id}#{version:06d}"
        return registry_keys(_require_tenant_id(tenant_id), "prompt-refs", entity)

    def get(self, tenant_id: str, prompt_id: str, version: int) -> Any:
        from domain.models import PromptTemplateRef

        item = self._get(*self._keys(tenant_id, prompt_id, version))
        return PromptTemplateRef.model_validate(strip_dynamo_keys(item)) if item else None

    def put(self, ref: Any) -> None:
        pk, sk = self._keys(ref.tenant_id, ref.prompt_id, ref.version)
        item = _to_item(ref)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = "fabric_prompt_ref"
        self._put(item)

    def for_prompt(self, tenant_id: str, prompt_id: str) -> list[Any]:
        from domain.models import PromptTemplateRef

        pk, prefix = self._keys(tenant_id, prompt_id)
        return [
            PromptTemplateRef.model_validate(strip_dynamo_keys(i))
            for i in self._query_sk_prefix(pk, prefix)
        ]

    def list_for_tenant(self, tenant_id: str) -> list[Any]:
        from domain.models import PromptTemplateRef

        pk, _ = registry_keys(_require_tenant_id(tenant_id), "prompt-refs", "")
        return [
            PromptTemplateRef.model_validate(strip_dynamo_keys(i))
            for i in self._query_sk_prefix(pk, "")
            if i.get("record_type") == "fabric_prompt_ref"
        ]

    def first_time(self, event_id: str) -> bool:
        """Record ``event_id``; False when it was already consumed."""
        import time

        from botocore.exceptions import ClientError

        try:
            self.table.put_item(
                Item={
                    "PK": f"TENANT#platform#PROMPT-EVENTS#{event_id}",
                    "SK": "SEEN",
                    "record_type": "fabric_prompt_event_seen",
                    "ttl": int(time.time()) + _PROMPT_EVENT_TTL_SECONDS,
                },
                ConditionExpression="attribute_not_exists(PK)",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True


class SkillRegistryRepository(_TableAdapter):
    """Satisfies ``skills_registry.SkillRepository``.

    A skill lives in its owner's partition: the tenant's registry, or
    the platform tenant's for a platform skill. Reads by id look in the caller's
    tenant first, then the platform; versions sit beside their skill.
    """

    _PLATFORM = "platform"

    def __init__(self, table_name: str | None = None, *, tenant_id: str = "", table: Any = None):
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id or _env_tenant()
        self._owner_cache: dict[str, str] = {}

    def _reg(self, entity_id: str, *, owner: str | None = None) -> tuple[str, str]:
        return registry_keys(owner or self._tenant_id, "skills", entity_id)

    def _owner_of(self, skill_id: str) -> str:
        if skill_id in self._owner_cache:
            return self._owner_cache[skill_id]
        owner = self._tenant_id
        if self._get(*self._reg(f"{skill_id}#META")) is None and self._get(
            *self._reg(f"{skill_id}#META", owner=self._PLATFORM)
        ):
            owner = self._PLATFORM
        self._owner_cache[skill_id] = owner
        return owner

    def get_skill(self, skill_id: str) -> Any:
        from domain.models import FabricSkill

        item = self._get(*self._reg(f"{skill_id}#META", owner=self._owner_of(skill_id)))
        return FabricSkill.model_validate(strip_dynamo_keys(item)) if item else None

    def put_skill(self, skill: Any) -> None:
        scope = getattr(skill.owner_scope, "value", skill.owner_scope)
        owner = self._PLATFORM if scope == "platform" else skill.tenant_id
        if owner not in (self._tenant_id, self._PLATFORM):
            raise ValueError("a skill is written only to the caller's tenant or the platform")
        pk, sk = self._reg(f"{skill.skill_id}#META", owner=owner)
        item = _to_item(skill)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = "fabric_skill"
        self._put(item)
        self._owner_cache[skill.skill_id] = owner

    def list_skills(self) -> list[Any]:
        """The skills a tenant sees: its own, then the platform's (SkillList)."""
        from domain.models import FabricSkill

        skills: list[Any] = []
        for owner in dict.fromkeys((self._tenant_id, self._PLATFORM)):
            pk, _ = self._reg("", owner=owner)
            for item in self._query_sk_prefix(pk, ""):
                if item.get("record_type") == "fabric_skill":
                    skills.append(FabricSkill.model_validate(strip_dynamo_keys(item)))
        return skills

    def get_version(self, skill_id: str, version: str) -> Any:
        from domain.models import FabricSkillVersion

        item = self._get(*self._reg(f"{skill_id}#VER#{version}", owner=self._owner_of(skill_id)))
        return FabricSkillVersion.model_validate(strip_dynamo_keys(item)) if item else None

    def list_versions(self, skill_id: str) -> list[Any]:
        from domain.models import FabricSkillVersion
        from domain.versioning import version_sort_key

        pk, _ = self._reg("", owner=self._owner_of(skill_id))
        items = self._query_sk_prefix(pk, f"{skill_id}#VER#")
        versions = [FabricSkillVersion.model_validate(strip_dynamo_keys(i)) for i in items]
        return sorted(versions, key=lambda v: version_sort_key(v.version))

    def put_version(self, version: Any) -> None:
        pk, sk = self._reg(
            f"{version.skill_id}#VER#{version.version}", owner=self._owner_of(version.skill_id)
        )
        item = _to_item(version)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = "fabric_skill_version"
        self._put(item)

    def tool_known(self, tool_id: str) -> bool:
        for owner in dict.fromkeys((self._tenant_id, self._PLATFORM)):
            if self._get(*registry_keys(owner, "tools", tool_id)):
                return True
        return False


class ToolCatalogueRepository(_TableAdapter):
    """Tool rows a tenant sees: its own, then the platform's.

    PlatformSeeder writes the ``medialake-api`` catalogue in the platform
    partition; tenant-registered servers' tools land in the tenant's (phase 2).
    """

    _PLATFORM = "platform"

    def __init__(self, table_name: str | None = None, *, tenant_id: str = "", table: Any = None):
        super().__init__(table_name, table=table)
        self._tenant_id = tenant_id or _env_tenant()

    def list_tools(self) -> list[dict[str, Any]]:
        tools: list[dict[str, Any]] = []
        for owner in dict.fromkeys((self._tenant_id, self._PLATFORM)):
            pk, _ = registry_keys(owner, "tools", "")
            tools.extend(
                strip_dynamo_keys(i)
                for i in self._query_sk_prefix(pk, "")
                if i.get("record_type") == "fabric_tool"
            )
        return tools


class InterfaceOverlayRepository(_TableAdapter):
    """The interface agent's per-tenant skill overlay, as today's keys."""

    _SK = "OVERLAY#interface-agent"

    @staticmethod
    def _pk(tenant_id: str) -> str:
        return f"TENANT#{tenant_id}"

    def get(self, tenant_id: str) -> dict[str, Any] | None:
        item = self._get(self._pk(tenant_id), self._SK)
        return strip_dynamo_keys(item) if item else None

    def put(self, tenant_id: str, config: dict[str, Any]) -> None:
        self._put(
            {"PK": self._pk(tenant_id), "SK": self._SK, "record_type": "overlay_config", **config}
        )


class RuntimeProfileRepository(_TableAdapter):
    """Runtime profiles, in the platform partition (PlatformSeeder writes them)."""

    _PLATFORM = "platform"

    def _reg(self, entity_id: str) -> tuple[str, str]:
        return registry_keys(self._PLATFORM, "runtime-profiles", entity_id)

    def get(self, runtime_profile_id: str) -> Any:
        from domain.models import RuntimeProfile

        item = self._get(*self._reg(runtime_profile_id))
        return RuntimeProfile.model_validate(strip_dynamo_keys(item)) if item else None

    def put(self, profile: Any) -> None:
        pk, sk = self._reg(profile.runtime_profile_id)
        item = _to_item(profile)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = "fabric_runtime_profile"
        self._put(item)

    def list(self) -> list[Any]:
        from domain.models import RuntimeProfile

        pk, _ = self._reg("")
        return [
            RuntimeProfile.model_validate(strip_dynamo_keys(i))
            for i in self._query_sk_prefix(pk, "")
        ]


class ModelRegistryRepository(_TableAdapter):
    """Satisfies ``models_registry.ModelRepository``.

    Model profiles are platform-curated, so they live under the
    platform tenant partition.
    """

    _PLATFORM = "platform"

    def _reg(self, entity_id: str) -> tuple[str, str]:
        return registry_keys(self._PLATFORM, "models", entity_id)

    def get_profile(self, model_profile_id: str) -> Any:
        from domain.models import ModelProfile

        item = self._get(*self._reg(model_profile_id))
        return ModelProfile.model_validate(strip_dynamo_keys(item)) if item else None

    def put_profile(self, profile: Any) -> None:
        pk, sk = self._reg(profile.model_profile_id)
        item = _to_item(profile)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = "fabric_model_profile"
        self._put(item)

    def list_profiles(self) -> list[Any]:
        from domain.models import ModelProfile

        pk, _ = self._reg("")
        items = self._query_sk_prefix(pk, "")
        return [ModelProfile.model_validate(strip_dynamo_keys(i)) for i in items]

    def restricted_counts(self) -> tuple[int, dict[str, int]]:
        """Operator-only counts. Default: no tenant restricts.

        The real counts come from each tenant's policy allow-list; a cross-tenant
        aggregate is a dedicated read the functional design places elsewhere, so
        phase-1 returns ``(0, {})`` (no tenant has an allow-list), which gives a
        ``restricted_tenant_count`` of 0 per profile.
        """
        return 0, {}


class PolicyRepository(_TableAdapter):
    """Satisfies ``policy.PolicyRepository``."""

    @staticmethod
    def _keys(tenant_id: str) -> tuple[str, str]:
        return registry_keys(tenant_id, "policy", "AGENT")

    def get_policy(self, tenant_id: str) -> Any:
        from domain.models import TenantAgentPolicy

        item = self._get(*self._keys(tenant_id))
        return TenantAgentPolicy.model_validate(strip_dynamo_keys(item)) if item else None

    def put_policy(self, policy: Any) -> None:
        pk, sk = self._keys(policy.tenant_id)
        item = _to_item(policy)
        item["PK"], item["SK"] = pk, sk
        item["record_type"] = "fabric_tenant_policy"
        self._put(item)

    # One row per item, replaced in place (idempotent by item).
    def list_restrictions(self, tenant_id: str) -> list[Any]:
        from domain.models import EntitlementRestriction

        pk, _ = registry_keys(tenant_id, "policy", "")
        return [
            EntitlementRestriction.model_validate(strip_dynamo_keys(i))
            for i in self._query_sk_prefix(pk, "RESTRICTION#")
            if i.get("record_type") == "fabric_entitlement_restriction"
        ]

    def put_restriction(self, restriction: Any) -> None:
        pk, _ = registry_keys(restriction.tenant_id, "policy", "")
        item = _to_item(restriction)
        item["PK"] = pk
        item["SK"] = f"RESTRICTION#{restriction.item_type}#{restriction.item_id}"
        item["record_type"] = "fabric_entitlement_restriction"
        self._put(item)


# =============================================================================
# Helpers
# =============================================================================


# =============================================================================
# DueRepository (the expiry job's four
# sweeps). Sparse pointer items keyed by DUE time in platform partitions, each
# written/deleted in the SAME write as the state change it tracks. The expiry
# job reads due items with a Query ``SK <= now`` and a Limit — never a scan.
# =============================================================================


class DueRepository(_TableAdapter):
    """Due-time pointer items for the four scheduled sweeps (phase-1: unsharded).

    A pointer carries only what the sweep needs to drive the domain rule:
    ``tenant_id`` and the id of the thing due. The sweep reads a page of due
    pointers, loads each real row through its own repository, and drives the
    domain rule; the pointer is removed by whichever state change clears the
    condition (the interrupt answered/expired, the run started, the action
    resolved). One partition per sweep is enough at phase-1 volume — sharding is
    deliberately omitted (see the ``FABRIC#DUE#*`` constants above).
    """

    # -- writes: couple a pointer to the state change (TransactWriteItems) ----

    def _pointer_item(self, pk: str, due_at: str, tenant_id: str, item_id: str) -> dict[str, Any]:
        return {
            "PK": pk,
            "SK": _due_sk(due_at, tenant_id, item_id),
            "tenant_id": tenant_id,
            "item_id": item_id,
            "due_at": due_at,
            "record_type": "fabric_due_pointer",
        }

    def put_pointer(self, pk: str, *, due_at: str, tenant_id: str, item_id: str) -> None:
        """Write one due pointer on its own (used where the state write is a put)."""
        self._put(self._pointer_item(pk, due_at, tenant_id, item_id))

    def delete_pointer(self, pk: str, *, due_at: str, tenant_id: str, item_id: str) -> None:
        """Remove one due pointer (the condition it tracked has cleared)."""
        self._delete(pk, _due_sk(due_at, tenant_id, item_id))

    def put_with_state(
        self,
        state_item: dict[str, Any],
        *,
        pk: str,
        due_at: str,
        tenant_id: str,
        item_id: str,
    ) -> None:
        """Write a state row and its due pointer in ONE TransactWriteItems.

        Used where the state change that OPENS the due condition is itself a
        single write (an interrupt opening, a run entering starting): the pointer
        and the state commit or fail together, so a due thing can never exist
        without a pointer to find it.
        """
        pointer = self._pointer_item(pk, due_at, tenant_id, item_id)
        self._transact([state_item, pointer])

    def delete_with_state(
        self,
        state_item: dict[str, Any],
        *,
        pk: str,
        due_at: str,
        tenant_id: str,
        item_id: str,
    ) -> None:
        """Write a state row and DELETE its due pointer in ONE TransactWriteItems.

        Used where the state change that CLEARS the due condition is a single
        write: the row update and the pointer removal commit or fail together, so
        a cleared thing cannot keep being swept.
        """
        self._transact(
            [state_item],
            others=[
                {
                    "Delete": {
                        "TableName": self._table_name or self.table.name,
                        "Key": _marshal({"PK": pk, "SK": _due_sk(due_at, tenant_id, item_id)}),
                    }
                }
            ],
        )

    # -- read: the due page for one sweep -------------------------------------

    def clear(self, pk: str, pointer: dict[str, Any]) -> None:
        """Remove a pointer a sweep has handled (it was read from ``due``)."""
        self.delete_pointer(
            pk, due_at=pointer["due_at"], tenant_id=pointer["tenant_id"], item_id=pointer["item_id"]
        )

    def due(self, pk: str, *, now: str, limit: int = 100) -> list[dict[str, Any]]:
        """The pointers due at or before ``now`` in one sweep partition.

        One Query ``SK <= {now}\\uffff`` (the sentinel makes the bound inclusive
        of every pointer at this instant), ``Limit`` bounded. Returns the plain
        pointer dicts (``tenant_id``, ``item_id``, ``due_at``); the sweep loads
        each real row through its own repository. Never a scan.
        """
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").lte(f"{now}\uffff"),
            "Limit": limit,
        }
        resp = self.table.query(**kwargs)
        items.extend(resp.get("Items", []))
        return [strip_dynamo_keys(i) for i in items]


# =============================================================================
# TenantFabricEraser — delete EVERY Fabric row of one tenant for
# the deprovision subscriber. Enumerates each kind through its own tenant
# partition (never a scan), deletes in BatchWriteItem pages, and returns counts.
# The ``ERASED#`` marker is written first (it already exists on RunRepository).
# =============================================================================


class TenantFabricEraser(_TableAdapter):
    """Erase every Fabric table row of one tenant.

    Enumerates: the tenant's runs (and their run-scoped children — interrupts,
    actions, snapshots, tombstones, child pointers — which share the run
    partition), its sessions (and their messages), its user prefs and its
    registry/policy/idempotency/outbox rows. Each enumeration is a Query on a
    tenant-scoped partition or index; the eraser never scans. Deletes go out in
    BatchWriteItem pages of 25.

    Args:
        run_repository: the ``RunRepository`` (for the run list and the marker).
        session_repository: the ``SessionRepository`` (for session enumeration).
    """

    #: The registries whose rows live under ``TENANT#{t}#REG#{registry}``.
    _TENANT_REGISTRIES: tuple[str, ...] = ("agents", "skills", "tools", "policy")

    def __init__(
        self,
        table_name: str | None = None,
        *,
        run_repository: Any = None,
        session_repository: Any = None,
        table: Any = None,
    ) -> None:
        super().__init__(table_name, table=table)
        self._runs = run_repository or RunRepository(table_name, table=table)
        self._sessions = session_repository or SessionRepository(table_name, table=table)

    def erase(self, tenant_id: str) -> dict[str, int]:
        """Delete every Fabric row of ``tenant_id``; return per-partition counts.

        Writes the ``ERASED#`` marker first (so the run archiver stops accepting
        the tenant's runs), then deletes the run partitions, the session
        partitions and the tenant-prefix rows (prefs, idempotency, outbox,
        registry, policy, the marker's own partition's non-marker rows). The
        marker row itself is left in place: it is the proof erasure ran.
        """
        _require_tenant_id(tenant_id)
        from shared_utilities.time_utils import utc_iso

        self._runs.put_erased_marker(tenant_id, created_at=utc_iso())

        counts = {"runs": 0, "run_rows": 0, "sessions": 0, "session_rows": 0, "tenant_rows": 0}

        # 1. Run partitions — enumerate via the tenant run list (item 1), then
        #    delete every row in each run's partition (the run row, its GSI
        #    projections ride with it, plus interrupts/actions/snapshots/
        #    tombstone/child pointers that share the partition).
        run_pks = self._tenant_run_pks(tenant_id)
        counts["runs"] = len(run_pks)
        for pk in run_pks:
            counts["run_rows"] += self._delete_partition(pk)

        # 2. Session partitions — enumerate via the tenant session index, then
        #    delete each session's partition (the session row plus its messages).
        sessions = self._sessions.list_for_tenant(tenant_id)
        counts["sessions"] = len(sessions)
        for session in sessions:
            s_pk, _ = session_keys(tenant_id, session.session_id)
            counts["session_rows"] += self._delete_partition(s_pk)

        # 3. The bare tenant partition and registry partitions carry the prefs,
        #    idempotency, outbox, registry and policy rows (plus the ERASED#
        #    marker, which is preserved). Delete every non-marker row in each.
        from shared_utilities.tenant_keys import ERASED_PREFIX

        tenant_pk = f"TENANT#{tenant_id}"
        counts["tenant_rows"] += self._delete_partition(tenant_pk, keep_sk_prefix=ERASED_PREFIX)
        # User-pref rows live under each user's partition; enumerate users from
        # the tenant's sessions (every actor that chatted has a session) and
        # delete their pref rows. A user with no session has no agent pref.
        from shared_utilities.tenant_keys import user_pk

        seen_users: set[str] = set()
        for session in sessions:
            if session.user_id in seen_users:
                continue
            seen_users.add(session.user_id)
            counts["tenant_rows"] += self._delete_partition(user_pk(tenant_id, session.user_id))
        for registry in self._TENANT_REGISTRIES:
            counts["tenant_rows"] += self._delete_partition(f"TENANT#{tenant_id}#REG#{registry}")
        return counts

    def actors(self, tenant_id: str) -> list[dict[str, str]]:
        """The tenant's actors (``user_id`` + ``agent_id``) from its sessions.

        A memory actor is per-user-per-agent (sessions.py), so every
        distinct ``(user_id, agent_id)`` on a tenant session is one actor whose
        AgentCore Memory events must be deleted. Deduplicated.
        """
        _require_tenant_id(tenant_id)
        seen: set[tuple[str, str]] = set()
        out: list[dict[str, str]] = []
        for session in self._sessions.list_for_tenant(tenant_id):
            key = (session.user_id, session.agent_id)
            if key in seen:
                continue
            seen.add(key)
            out.append({"user_id": session.user_id, "agent_id": session.agent_id})
        return out

    def _tenant_run_pks(self, tenant_id: str) -> list[str]:
        """Every run's partition key for the tenant, via the tenant run list."""
        pks: list[str] = []
        cursor: str | None = None
        while True:
            runs, cursor = self._runs.list_runs(tenant_id, limit=100, cursor=cursor)
            pks.extend(run_pk(tenant_id, r.run_id) for r in runs)
            if not cursor:
                return pks

    def _delete_partition(self, pk: str, *, keep_sk_prefix: str | None = None) -> int:
        """Delete every row in a partition (optionally keeping one SK prefix).

        One Query on the partition key (tenant-scoped by construction, never a
        scan), then BatchWriteItem deletes via the Table batch writer (which
        pages at 25 and retries unprocessed items for us).
        """
        deleted = 0
        keys: list[dict[str, str]] = []
        kwargs: dict[str, Any] = {"KeyConditionExpression": Key("PK").eq(pk)}
        while True:
            resp = self.table.query(**kwargs)
            for item in resp.get("Items", []):
                sk = item["SK"]
                if keep_sk_prefix and str(sk).startswith(keep_sk_prefix):
                    continue
                keys.append({"PK": item["PK"], "SK": sk})
            last = resp.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        if keys:
            with self.table.batch_writer() as writer:
                for key in keys:
                    writer.delete_item(Key=key)
                    deleted += 1
        return deleted


def _env_tenant() -> str:
    """The caller's tenant from the request context, for the id-only ports.

    Some RunService ports (prefs, actions.for_run) carry no tenant; the API
    middleware and every worker set the request context first, so its tenant
    is the caller's. Outside one there is no tenant, and the call fails rather
    than guessing.
    """
    tid = get_current_context().tenant_id
    if not tid:
        raise ValueError(
            "this adapter call needs a tenant; pass tenant_id= or run inside a request context"
        )
    return tid


def _marshal(item: dict[str, Any]) -> dict[str, Any]:
    """Prepare a plain dict for ``transact_write_items`` on the table's client.

    ``self.client`` is the boto3 *resource's* client, which serializes native
    values itself (boto3's DynamoDB transformation injector), so items go in as
    plain dicts with Decimal numbers. Serializing them to ``{"S": ...}`` here as
    well made DynamoDB read each attribute as a map and refuse the key. Keys
    whose value is ``None`` are dropped, as ``put_item`` omits them.
    """
    return {k: v for k, v in item.items() if v is not None}
