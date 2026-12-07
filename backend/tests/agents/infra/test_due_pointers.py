"""Due-time pointer tests: DueRepository + cost unpriced pointer.

The four expiry sweeps and the pricing worker read sparse pointer items keyed by
DUE time; each pointer is written/cleared in the same write as the state change
it tracks. These cover the ``due`` query returning only due items, the
write/clear coupling, and the cost-facts unpriced pointer written on an unpriced
write and cleared on price.
"""

from __future__ import annotations

import infra.fabric_repositories as fr  # noqa: E402


def test_due_returns_only_items_at_or_before_now(aws):
    repo = fr.DueRepository(table=aws["agents_table"])
    repo.put_pointer(
        fr.DUE_OPEN_INTERRUPT_PK, due_at="2026-10-25T01:00:00Z", tenant_id="t-1", item_id="i1"
    )
    repo.put_pointer(
        fr.DUE_OPEN_INTERRUPT_PK, due_at="2026-10-25T05:00:00Z", tenant_id="t-1", item_id="i2"
    )
    due = repo.due(fr.DUE_OPEN_INTERRUPT_PK, now="2026-10-25T02:00:00Z")
    # Only i1 (01:00) is due by 02:00; i2 (05:00) is in the future.
    assert [p["item_id"] for p in due] == ["i1"]
    assert due[0]["tenant_id"] == "t-1"
    assert due[0]["due_at"] == "2026-10-25T01:00:00Z"


def test_due_is_inclusive_of_now(aws):
    repo = fr.DueRepository(table=aws["agents_table"])
    repo.put_pointer(
        fr.DUE_RUNTIME_PK, due_at="2026-10-25T02:00:00Z", tenant_id="t-1", item_id="r1"
    )
    due = repo.due(fr.DUE_RUNTIME_PK, now="2026-10-25T02:00:00Z")
    assert [p["item_id"] for p in due] == ["r1"]


def test_due_partitions_are_separate(aws):
    repo = fr.DueRepository(table=aws["agents_table"])
    repo.put_pointer(
        fr.DUE_OPEN_INTERRUPT_PK, due_at="2026-10-25T01:00:00Z", tenant_id="t-1", item_id="i1"
    )
    repo.put_pointer(
        fr.DUE_RUNTIME_PK, due_at="2026-10-25T01:00:00Z", tenant_id="t-1", item_id="r1"
    )
    assert [
        p["item_id"] for p in repo.due(fr.DUE_OPEN_INTERRUPT_PK, now="2026-10-25T09:00:00Z")
    ] == ["i1"]
    assert [p["item_id"] for p in repo.due(fr.DUE_RUNTIME_PK, now="2026-10-25T09:00:00Z")] == ["r1"]


def test_put_and_delete_pointer(aws):
    repo = fr.DueRepository(table=aws["agents_table"])
    repo.put_pointer(
        fr.DUE_ANSWERED_INTERRUPT_PK, due_at="2026-10-25T01:00:00Z", tenant_id="t-1", item_id="i1"
    )
    assert len(repo.due(fr.DUE_ANSWERED_INTERRUPT_PK, now="2026-10-25T09:00:00Z")) == 1
    repo.delete_pointer(
        fr.DUE_ANSWERED_INTERRUPT_PK, due_at="2026-10-25T01:00:00Z", tenant_id="t-1", item_id="i1"
    )
    assert repo.due(fr.DUE_ANSWERED_INTERRUPT_PK, now="2026-10-25T09:00:00Z") == []


def test_put_with_state_writes_both_atomically(aws):
    """A state row and its due pointer ride ONE TransactWriteItems.

    moto 5.2.2's ``transact_write_items`` cannot deserialise transact items
    (it raises ``TypeError`` for any item body — a moto defect the existing
    outbox test documents), so this verifies the transaction *construction*:
    both Puts ride a single transact call, which is what makes them commit or
    fail together. Real DynamoDB executes it; the adapter uses a real transact.
    """
    captured: dict = {}

    class _SpyTable:
        def __init__(self):
            self.meta = type(
                "M",
                (),
                {
                    "client": type(
                        "C",
                        (),
                        {
                            "transact_write_items": lambda _self, *, TransactItems: captured.update(  # noqa: N803
                                items=TransactItems
                            )
                        },
                    )()
                },
            )()

    repo = fr.DueRepository(table=_SpyTable())
    state_item = {
        "PK": "TENANT#t-1#RUN#run-1",
        "SK": "INTERRUPT#int-1",
        "tenant_id": "t-1",
        "record_type": "fabric_interrupt",
    }
    repo.put_with_state(
        state_item,
        pk=fr.DUE_OPEN_INTERRUPT_PK,
        due_at="2026-10-25T01:00:00Z",
        tenant_id="t-1",
        item_id="int-1",
    )
    # One call: the row, its pointer, and the row's audit record (Gap 1).
    items = [
        i for i in captured["items"] if i["Put"]["Item"].get("detail_type") != "AgentAuditRecorded"
    ]
    assert len(items) == 2 and len(captured["items"]) == 3
    keys = {(i["Put"]["Item"]["PK"], i["Put"]["Item"]["SK"]) for i in items}
    assert keys == {
        ("TENANT#t-1#RUN#run-1", "INTERRUPT#int-1"),
        (fr.DUE_OPEN_INTERRUPT_PK, "2026-10-25T01:00:00Z#t-1#int-1"),
    }


def test_delete_with_state_removes_pointer_atomically(aws):
    """A state update and its pointer DELETE ride ONE TransactWriteItems.

    Verified by construction (see ``test_put_with_state_writes_both_atomically``
    for why moto cannot execute the transact).
    """
    captured: dict = {}

    class _SpyTable:
        def __init__(self):
            self.meta = type(
                "M",
                (),
                {
                    "client": type(
                        "C",
                        (),
                        {
                            "transact_write_items": lambda _self, *, TransactItems: captured.update(  # noqa: N803
                                items=TransactItems
                            )
                        },
                    )()
                },
            )()

    repo = fr.DueRepository(table=_SpyTable())
    state_item = {"PK": "TENANT#t-1#RUN#run-1", "SK": "INTERRUPT#int-1", "status": "answered"}
    repo.delete_with_state(
        state_item,
        pk=fr.DUE_OPEN_INTERRUPT_PK,
        due_at="2026-10-25T01:00:00Z",
        tenant_id="t-1",
        item_id="int-1",
    )
    items = captured["items"]
    assert len(items) == 2
    # One Put (the state update) and one Delete (the pointer).
    assert "Put" in items[0] and "Delete" in items[1]
    assert items[1]["Delete"]["Key"]["SK"] == "2026-10-25T01:00:00Z#t-1#int-1"


# -- cost-facts unpriced pointer --------------------------------


def _unpriced_fact(fact_id="f-1", tenant_id="t-1", occurred_at="2026-10-01T00:00:00Z"):
    from shared_utilities.cost import CostDimension, CostFact

    return CostFact.unpriced(
        tenant_id=tenant_id,
        dimension=CostDimension.MODEL_TOKENS,
        source_service="agents",
        provider="bedrock",
        resource_id="anthropic.claude",
        region="us-east-1",
        quantity={"input_tokens": 1000, "output_tokens": 500},
        caller_context={"agent_id": "a-1", "turn_id": "turn-1"},
        work_id="w-1",
        fact_id=fact_id,
        occurred_at=occurred_at,
    )


def test_unpriced_write_creates_a_due_pointer(aws):
    from infra.cost_facts_repository import CostFactsRepository

    repo = CostFactsRepository(table=aws["agents_table"], ttl_days=7)
    assert repo.put_fact(_unpriced_fact()) is True
    due = repo.due_unpriced()
    assert len(due) == 1
    assert due[0]["item_id"] == "f-1"
    assert due[0]["tenant_id"] == "t-1"


def test_clear_unpriced_pointer_removes_it(aws):
    from infra.cost_facts_repository import CostFactsRepository

    repo = CostFactsRepository(table=aws["agents_table"], ttl_days=7)
    repo.put_fact(_unpriced_fact())
    repo.clear_unpriced_pointer("t-1", "f-1", "2026-10-01T00:00:00Z")
    assert repo.due_unpriced() == []


def test_due_unpriced_bounded_by_now(aws):
    from infra.cost_facts_repository import CostFactsRepository

    repo = CostFactsRepository(table=aws["agents_table"], ttl_days=7)
    repo.put_fact(_unpriced_fact(fact_id="old", occurred_at="2026-10-01T00:00:00Z"))
    repo.put_fact(_unpriced_fact(fact_id="new", occurred_at="2026-10-20T00:00:00Z"))
    due = repo.due_unpriced(now="2026-10-10T00:00:00Z")
    assert [p["item_id"] for p in due] == ["old"]


# -- the repositories write the pointers from each row's state
#
# Without the INTERRUPT, RUNTIME, ACTION and ANSWERED pointers the expiry job's
# four sweeps find nothing. Each put the pointers its row's state calls for, before the row itself (a
# pointer to a row that never landed is read once and dropped), and the
# RECONCILE pointer of every run and action without a terminal record.


def _ids(repo, pk, now="2030-01-01T00:00:00Z"):
    return sorted(
        (p["item_id"], p["due_at"], p.get("kind")) for p in repo.due(pk, now=now, limit=50)
    )


def test_a_starting_run_gets_its_runtime_and_reconcile_pointers(aws):
    from domain.reconciliation import run_due_at
    from test_run_repository import _run

    run = _run(runtime_expected_by="2026-10-25T00:02:00Z")
    fr.RunRepository(table=aws["agents_table"]).put(run)
    due = fr.DueRepository(table=aws["agents_table"])
    assert _ids(due, fr.DUE_RUNTIME_PK) == [("run-1", "2026-10-25T00:02:00Z", "run")]
    assert _ids(due, fr.DUE_RECONCILE_PK) == [("run-1", run_due_at(run), "run")]


def test_a_terminal_run_writes_no_pointer(aws):
    from domain.models import RunStatus
    from test_run_repository import _run

    run = _run(
        status=RunStatus.COMPLETED, ended_at="2026-10-25T00:03:00Z", runtime_expected_by=None
    )
    fr.RunRepository(table=aws["agents_table"]).put(run)
    due = fr.DueRepository(table=aws["agents_table"])
    assert _ids(due, fr.DUE_RUNTIME_PK) == [] and _ids(due, fr.DUE_RECONCILE_PK) == []


def _interrupt(**kw):
    from domain.models import InterruptKind, RunInterrupt

    base = {
        "interrupt_id": "int-1",
        "tenant_id": "t-1",
        "run_id": "run-1",
        "root_run_id": "run-1",
        "kind": list(InterruptKind)[0],
        "message": "m",
        "url": "https://example.com/i",
        "approver_rule": {"type": "requester"},
        "opened_at": "2026-10-25T00:00:00Z",
        "expires_at": "2026-10-25T01:00:00Z",
    }
    base.update(kw)
    return RunInterrupt(**base)


def test_an_open_interrupt_is_pointed_at_its_expiry_and_an_answered_one_at_resume(aws):
    from domain.models import InterruptStatus

    repo = fr.InterruptRepository(table=aws["agents_table"])
    due = fr.DueRepository(table=aws["agents_table"])
    repo.put(_interrupt())
    assert _ids(due, fr.DUE_OPEN_INTERRUPT_PK) == [("int-1", "2026-10-25T01:00:00Z", "interrupt")]
    repo.put(_interrupt(interrupt_id="int-2", status=InterruptStatus.ANSWERED, outcome="answered"))
    assert _ids(due, fr.DUE_ANSWERED_INTERRUPT_PK) == [
        ("int-2", "2026-10-25T01:00:00Z", "interrupt")
    ]


def _action(**kw):
    from domain.models import Action, ActionStatus, EffectClass

    base = {
        "action_id": "act-1",
        "tenant_id": "t-1",
        "run_id": "run-1",
        "requested_by": {"type": "agent", "id": "a-1"},
        "tool_ref": "medialake-api___update_asset_details",
        "input_digest": "d",
        "effect_class": EffectClass.WRITE,
        "policy_decision_id": "p",
        "idempotency_key": "run-1:tc-1",
        "status": ActionStatus.EXECUTING,
        "created_at": "2026-10-25T00:00:00Z",
    }
    base.update(kw)
    return Action(**base)


def test_an_executing_action_gets_the_outcome_and_reconcile_pointers(aws):
    from domain.reconciliation import action_due_at

    action = _action()
    fr.ActionRepository(table=aws["agents_table"]).put_action(action)
    due = fr.DueRepository(table=aws["agents_table"])
    assert _ids(due, fr.DUE_EXECUTING_ACTION_PK) == [("act-1", "2026-10-25T00:00:00Z", "action")]
    assert _ids(due, fr.DUE_RECONCILE_PK) == [("act-1", action_due_at(action), "action")]


def test_a_sweep_clears_a_pointer_it_read(aws):
    due = fr.DueRepository(table=aws["agents_table"])
    due.put_pointer(fr.DUE_RUNTIME_PK, due_at="2026-10-25T01:00:00Z", tenant_id="t-1", item_id="r1")
    (pointer,) = due.due(fr.DUE_RUNTIME_PK, now="2026-10-25T02:00:00Z")
    due.clear(fr.DUE_RUNTIME_PK, pointer)
    assert due.due(fr.DUE_RUNTIME_PK, now="2026-10-25T02:00:00Z") == []
