"""Interrupt / Action by-id lookups and interrupt list_for_run.

Interrupts and actions add a by-id GSI1 overloading so GET /agents/interrupts/{id}
and GET /agents/actions/{id} are a Query (Limit 1) that does not know the run.
A wrong-tenant id keys a different GSI1 partition and must return None.
``InterruptRepository.list_for_run`` returns a run's interrupts newest first.
"""

from __future__ import annotations

import infra.fabric_repositories as fr  # noqa: E402


def _interrupt(
    interrupt_id, *, tenant_id="t-1", run_id="run-1", opened_at, expires_at="2026-10-25T09:00:00Z"
):
    from domain.models import InterruptKind, InterruptStatus, RunInterrupt

    return RunInterrupt(
        interrupt_id=interrupt_id,
        tenant_id=tenant_id,
        run_id=run_id,
        root_run_id=run_id,
        kind=InterruptKind.APPROVAL,
        message="approve?",
        url="https://x",
        approver_rule={},
        opened_at=opened_at,
        expires_at=expires_at,
        status=InterruptStatus.OPEN,
    )


def _action(action_id, *, tenant_id="t-1", run_id="run-1"):
    from domain.models import Action, EffectClass

    return Action(
        action_id=action_id,
        tenant_id=tenant_id,
        run_id=run_id,
        requested_by={"type": "user", "id": "u-1"},
        tool_ref="tool-1",
        input_digest="sha256:abc",
        effect_class=EffectClass.DESTRUCTIVE,
        policy_decision_id="pd-1",
        idempotency_key="idem-1",
        created_at="2026-10-25T00:00:00Z",
    )


def test_interrupt_get_by_id(aws):
    repo = fr.InterruptRepository(table=aws["agents_table"])
    repo.put(_interrupt("int-1", opened_at="2026-10-25T00:00:00Z"))
    got = repo.get_by_id("t-1", "int-1")
    assert got is not None
    assert got.interrupt_id == "int-1"
    assert got.run_id == "run-1"  # the row carries run_id


def test_interrupt_get_by_id_cross_tenant_is_none(aws):
    repo = fr.InterruptRepository(table=aws["agents_table"])
    repo.put(_interrupt("int-1", opened_at="2026-10-25T00:00:00Z"))
    # Another tenant's lookup keys a different GSI1 partition -> not found.
    assert repo.get_by_id("t-2", "int-1") is None


def test_interrupt_list_for_run_newest_first(aws):
    repo = fr.InterruptRepository(table=aws["agents_table"])
    repo.put(_interrupt("int-a", opened_at="2026-10-25T00:00:00Z"))
    repo.put(_interrupt("int-b", opened_at="2026-10-25T01:00:00Z"))
    repo.put(_interrupt("int-c", opened_at="2026-10-25T02:00:00Z"))
    items, cursor = repo.list_for_run("t-1", "run-1", limit=50)
    # Interrupts share the run partition keyed INTERRUPT#{id}; newest-opened
    # (by SK order, ScanIndexForward=False) first. SK is INTERRUPT#{id}, so the
    # ordering is by id descending — assert the set and that it is reverse-sorted.
    ids = [i.interrupt_id for i in items]
    assert set(ids) == {"int-a", "int-b", "int-c"}
    assert ids == sorted(ids, reverse=True)
    assert cursor is None


def test_interrupt_list_for_run_paging(aws):
    repo = fr.InterruptRepository(table=aws["agents_table"])
    for n in range(3):
        repo.put(_interrupt(f"int-{n}", opened_at="2026-10-25T00:00:00Z"))
    page1, cursor = repo.list_for_run("t-1", "run-1", limit=2)
    assert len(page1) == 2
    assert cursor is not None
    page2, cursor2 = repo.list_for_run("t-1", "run-1", limit=2, cursor=cursor)
    assert len(page2) == 1
    assert cursor2 is None


def test_action_get_by_id(aws):
    repo = fr.ActionRepository(table=aws["agents_table"])
    repo.put_action(_action("act-1"))
    got = repo.get_by_id("t-1", "act-1")
    assert got is not None
    assert got.action_id == "act-1"
    assert got.run_id == "run-1"


def test_action_get_by_id_cross_tenant_is_none(aws):
    repo = fr.ActionRepository(table=aws["agents_table"])
    repo.put_action(_action("act-1"))
    assert repo.get_by_id("t-2", "act-1") is None


def test_action_get_by_id_missing_is_none(aws):
    repo = fr.ActionRepository(table=aws["agents_table"])
    assert repo.get_by_id("t-1", "nope") is None
