"""RunRepository adapter tests: sparse projection, GSI3, outbox.

Covers the run row keyed through the tenant key helpers, the sparse GSI3 run
lookup, the outbox-and-state transaction, the idempotency
ledger and the tombstone / ERASED# marker.
"""

from __future__ import annotations

import infra.fabric_repositories as fr  # noqa: E402
import pytest


def _run(**overrides):
    from domain.models import Run, RunKind, RunStatus

    base = {
        "run_id": "run-1",
        "tenant_id": "t-1",
        "kind": RunKind.CHAT,
        "status": RunStatus.STARTING,
        "actor": {"type": "user", "id": "u-1", "on_behalf_of": None},
        "root_run_id": "run-1",
        "root_run_kind": RunKind.CHAT,
        "depth": 0,
        "remaining_delegation_depth": 3,
        "policy_snapshot_id": "ps-1",
        "cap": {"permissions": None, "source": "none"},
        "teams": {
            "team_ids": ["team-a"],
            "source": "token-claim",
            "taken_at": "2026-10-25T00:00:00Z",
        },
        "memory_enabled": True,
        "trace_id": "trace-1",
        "correlation_id": "corr-1",
        "expires_at": "2026-10-25T01:00:00Z",
        "started_at": "2026-10-25T00:00:00Z",
    }
    base.update(overrides)
    return Run(**base)


def _outbox(**overrides):
    from domain.models import OutboxRecord

    base = {
        "event_id": "evt-1",
        "tenant_id": "t-1",
        "detail_type": "AgentRunStarted",
        "detail": {"run_id": "run-1"},
        "correlation_ids": {"correlation_id": "corr-1"},
        "performed_by": "u-1",
        "created_at": "2026-10-25T00:00:00Z",
    }
    base.update(overrides)
    return OutboxRecord(**base)


def test_run_keyed_by_tenant(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    repo.put(_run())
    raw = aws["agents_table"].get_item(Key={"PK": "TENANT#t-1#RUN#run-1", "SK": "META"})["Item"]
    assert raw["PK"] == "TENANT#t-1#RUN#run-1"
    assert raw["SK"] == "META"
    # The sparse base_key carries the tenant, so the tenant_guard check passes and
    # the tenant_keys extractor returns it.
    from shared_utilities.tenant_guard import validate_tenant_pk
    from shared_utilities.tenant_keys import validate_tenant_pk as extract_tenant

    validate_tenant_pk(raw["PK"], "t-1")  # does not raise
    assert extract_tenant(raw["PK"]) == "t-1"


def test_round_trip_run(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    repo.put(_run(model_profile_id="mp-1"))
    got = repo.get("run-1", tenant_id="t-1")
    assert got is not None
    assert got.run_id == "run-1"
    assert got.tenant_id == "t-1"
    assert got.model_profile_id == "mp-1"


def test_gsi3_sparse_projection_C14(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    repo.put(_run())
    # The run is found by run id alone (no tenant), exactly as the authorizer
    # does it: one Query on GSI3, Limit 1.
    projection = repo.lookup("run-1")
    assert projection is not None
    assert projection["PK"] == "TENANT#t-1#RUN#run-1"
    assert projection["tenant_id"] == "t-1"
    assert projection["actor"]["id"] == "u-1"
    assert projection["run_kind"] == "chat"
    assert projection["expires_at"] == "2026-10-25T01:00:00Z"
    assert projection["trace_id"] == "trace-1"
    # get() with no tenant resolves through the same index.
    assert repo.get("run-1").run_id == "run-1"


def test_gsi3_is_sparse_only_run_rows(aws):
    """The tombstone and snapshot rows must not carry a GSI3 entry (sparse)."""
    repo = fr.RunRepository(table=aws["agents_table"])
    repo.put(_run())
    from domain.models import RunTombstone

    repo.put_tombstone(
        RunTombstone(
            run_id="run-1",
            tenant_id="t-1",
            created_at="2026-10-25T00:00:00Z",
            expires_at="2027-10-25T00:00:00Z",
        )
    )
    # Exactly one GSI3 entry for the run id.
    from boto3.dynamodb.conditions import Key

    resp = aws["agents_table"].query(
        IndexName="GSI3",
        KeyConditionExpression=Key("GSI3PK").eq("RUN#run-1"),
    )
    assert len(resp["Items"]) == 1
    assert resp["Items"][0]["SK"] == "META"


def test_tombstone_after_archive_is_read_in_the_callers_tenant_only(aws):
    """With the run row gone, the tombstone is found in the caller's tenant and
    not in another's (a cross-tenant runId answers 404)."""
    from domain.models import RunTombstone

    from shared_utilities.request_context import RequestContext, set_request_context

    repo = fr.RunRepository(table=aws["agents_table"])
    repo.put_tombstone(
        RunTombstone(
            run_id="run-9",
            tenant_id="t-1",
            created_at="2026-10-25T00:00:00Z",
            expires_at="2027-10-25T00:00:00Z",
        )
    )
    try:
        set_request_context(RequestContext(tenant_id="t-1"))
        assert repo.tombstone_of("run-9")["tenant_id"] == "t-1"
        set_request_context(RequestContext(tenant_id="t-2"))
        assert repo.tombstone_of("run-9") is None
        set_request_context(RequestContext())
        assert repo.tombstone_of("run-9") is None
    finally:
        set_request_context(RequestContext())


def test_outbox_and_state_commit_or_fail_together_FR14_4(aws):
    """The run row and its outbox row are written in ONE TransactWriteItems."""
    captured: dict = {}

    class _SpyTable:
        meta = None

        class _Client:
            def transact_write_items(self, *, TransactItems):  # noqa: N803
                captured["items"] = TransactItems

        def __init__(self):
            self.meta = type("M", (), {"client": _SpyTable._Client()})()

        def put_item(self, **_kw):  # the run's due pointers
            return None

    repo = fr.RunRepository(table=_SpyTable())
    repo.put_run_with_outbox(_run(), _outbox())

    items = captured["items"]
    puts = [i["Put"]["Item"] for i in items]
    # One call: the run, its event, and the event's and run's audit records (Gap 1).
    audits = [p for p in puts if p.get("detail_type") == "AgentAuditRecorded"]
    state = [p for p in puts if p not in audits]
    assert len(state) == 2 and audits
    keys = {(p["PK"], p["SK"]) for p in state}
    assert keys == {("TENANT#t-1#RUN#run-1", "META"), ("TENANT#t-1", "OUTBOX#evt-1")}
    # Every Put is on the one agents table (same transaction scope).
    assert {i["Put"]["TableName"] for i in items} == {"test-agents-table"}


def test_outbox_and_state_land_together_on_a_real_table_FR14_4(aws):
    """Through moto: the run row (with its nested maps) and the outbox row both land."""
    repo = fr.RunRepository(table=aws["agents_table"])
    repo.put_run_with_outbox(_run(), _outbox())
    table = aws["agents_table"]
    run_row = table.get_item(Key={"PK": "TENANT#t-1#RUN#run-1", "SK": "META"}).get("Item")
    outbox_row = table.get_item(Key={"PK": "TENANT#t-1", "SK": "OUTBOX#evt-1"}).get("Item")
    assert run_row is not None and isinstance(run_row.get("actor"), dict)
    assert outbox_row is not None and outbox_row["record_type"] == "fabric_outbox"


def test_outbox_transaction_rejects_duplicate_keys_FR14_4(aws):
    """Two Puts on the same key in one transaction are rejected before commit.

    moto raises ``MultipleTransactionsException`` during validation (before it
    deserialises item bodies), so this exercises the real failure path and
    proves neither row lands.
    """
    repo = fr.RunRepository(table=aws["agents_table"])
    state_item = repo._run_item(_run(run_id="run-x"))
    # Point the outbox at the same key as the state row, forcing a reject.
    state_item["PK"] = "TENANT#t-1"
    state_item["SK"] = "OUTBOX#evt-x"
    from botocore.exceptions import ClientError

    with pytest.raises(ClientError):
        repo.transact_state_and_outbox(state_item, _outbox(event_id="evt-x"))
    assert (
        aws["agents_table"].get_item(Key={"PK": "TENANT#t-1", "SK": "OUTBOX#evt-x"}).get("Item")
        is None
    )


def test_idempotency_ledger(aws):
    from domain.models import OutboxRecord  # noqa: F401  (ensures domain loaded)

    ledger = fr.IdempotencyRepository(table=aws["agents_table"])
    scope = "t-1|POST /agents/runs"
    assert ledger.get(scope, "key-123") is None
    ledger.put_in_progress(scope, "key-123", tenant_id="t-1", request_hash="h1")
    rec = ledger.get(scope, "key-123")
    assert rec["status"] == "in-progress"
    assert rec["request_hash"] == "h1"
    # the row is keyed under the tenant partition.
    assert rec["tenant_id"] == "t-1"
    ledger.complete(scope, "key-123", request_hash="h1", result={"runId": "run-1"})
    done = ledger.get(scope, "key-123")
    assert done["status"] == "completed"
    assert done["result"] == {"runId": "run-1"}
    ledger.release(scope, "key-123")
    assert ledger.get(scope, "key-123") is None


def test_tombstone_and_erased_marker(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    repo.put(_run())
    from domain.models import RunTombstone

    repo.put_tombstone(
        RunTombstone(
            run_id="run-1",
            tenant_id="t-1",
            created_at="2026-10-25T00:00:00Z",
            expires_at="2027-10-25T00:00:00Z",
        )
    )
    tomb = repo.tombstone_of("run-1")
    assert tomb is not None
    assert tomb["tenant_id"] == "t-1"
    # ERASED# marker under the bare tenant partition.
    repo.put_erased_marker("t-1", created_at="2026-10-25T00:00:00Z")
    marker = repo.erased_marker("t-1")
    assert marker is not None
    assert marker["tenant_id"] == "t-1"
    raw = aws["agents_table"].get_item(Key={"PK": "TENANT#t-1", "SK": "ERASED#agents"}).get("Item")
    assert raw is not None


def test_children_of_cancel_cascade(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    repo.put(_run(run_id="parent"))
    from domain.models import RunKind

    repo.put(_run(run_id="child-1", parent_run_id="parent", kind=RunKind.CHILD))
    repo.put(_run(run_id="child-2", parent_run_id="parent", kind=RunKind.CHILD))
    repo.put(_run(run_id="other", parent_run_id="someone-else", kind=RunKind.CHILD))
    children = repo.children_of("parent")
    assert {c.run_id for c in children} == {"child-1", "child-2"}


def test_actor_of_for_documents_route(aws):
    repo = fr.RunRepository(table=aws["agents_table"])
    repo.put(_run())
    actor = repo.actor_of("run-1")
    assert actor == {"tenant_id": "t-1", "actor_id": "u-1"}
    assert repo.actor_of("missing") is None
