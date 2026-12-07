"""respond_to_agent_run: the external gateway answers input only."""

from __future__ import annotations

from test_published_deployments import TENANT, USER

EXT_RUN = "run_ext_000000000000000000000000001"
CHILD = "run_child_00000000000000000000000001"


def _gateway(principal="agents-external-gateway", user=USER):
    perms = "agents:invoke,agents:read"
    return {
        "principalType": "service",
        "principalId": principal,
        "userId": user,
        "tenantId": TENANT,
        "permissions": perms,
        "custom:tenant_id": TENANT,
        "sub": user,
        "custom:permissions": perms,
    }


def _seed(table, *, child_actor=USER):
    from domain.models import InterruptKind, Run, RunInterrupt, RunKind, RunStatus
    from infra.fabric_repositories import InterruptRepository, RunRepository

    base = {
        "tenant_id": TENANT,
        "policy_snapshot_id": "ps-1",
        "cap": {"permissions": None, "source": "external-cap"},
        "teams": {"team_ids": [], "source": "token-claim", "taken_at": "t"},
        "memory_enabled": False,
        "trace_id": "tr",
        "correlation_id": "co",
        "expires_at": "2099-01-01T00:00:00Z",
        "started_at": "2026-11-03T00:00:00Z",
        "remaining_delegation_depth": 3,
        "root_run_id": EXT_RUN,
        "root_run_kind": RunKind.EXTERNAL,
    }
    repo = RunRepository(table.name)
    repo.put(
        Run(
            run_id=EXT_RUN,
            kind=RunKind.EXTERNAL,
            status=RunStatus.RUNNING,
            actor={"type": "user", "id": child_actor, "on_behalf_of": None},
            external={"client_id": "ext-public"},
            **base,
        )
    )
    repo.put(
        Run(
            run_id=CHILD,
            kind=RunKind.CHILD,
            status=RunStatus.AWAITING_INPUT,
            actor={"type": "user", "id": child_actor, "on_behalf_of": None},
            parent_run_id=EXT_RUN,
            depth=1,
            open_interrupt_id="int-ext-1",
            **{**base, "remaining_delegation_depth": 2},
        )
    )
    InterruptRepository(table.name).put(
        RunInterrupt(
            interrupt_id="int-ext-1",
            tenant_id=TENANT,
            run_id=CHILD,
            root_run_id=EXT_RUN,
            kind=InterruptKind.INPUT,
            message="Which one?",
            url="/agents/interrupts/int-ext-1",
            approver_rule={"rule": "actor"},
            opened_at="2026-11-03T00:00:00Z",
            expires_at="2099-01-01T00:00:00Z",
        )
    )


def _answer(invoke, claims_, body, key):
    return invoke(
        "POST",
        f"/agents/runs/{CHILD}/input",
        claims=claims_,
        body=body,
        headers={"Idempotency-Key": key, "X-ML-Run-Id": EXT_RUN},
    )


MESSAGE = {
    "kind": "message",
    "interruptId": "int-ext-1",
    "parts": [{"type": "text", "text": "the first"}],
}


def test_the_external_gateway_answers_an_input_interrupt_BR13_7(invoke, agents_backend):
    _seed(agents_backend)
    out = _answer(invoke, _gateway(), MESSAGE, "key-ext-in-0001")
    assert out["statusCode"] == 200, out["body"]


def test_the_external_gateway_may_not_send_approvals_BR13_7(invoke, agents_backend):
    _seed(agents_backend)
    out = _answer(
        invoke, _gateway(), {"kind": "approval", "interruptId": "int-ext-1"}, "key-ext-in-0002"
    )
    assert out["statusCode"] == 403


def test_another_users_child_is_refused_BR13_4(invoke, agents_backend):
    _seed(agents_backend, child_actor="u-other")
    out = _answer(invoke, _gateway(), MESSAGE, "key-ext-in-0003")
    assert out["statusCode"] == 403


def test_the_internal_gateway_is_still_refused_R_33(invoke, agents_backend):
    _seed(agents_backend)
    out = _answer(invoke, _gateway(principal="agents-gateway"), MESSAGE, "key-ext-in-0004")
    assert out["statusCode"] == 403
