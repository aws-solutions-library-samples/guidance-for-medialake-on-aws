"""Decisions and run input apply the answer before resuming."""

from __future__ import annotations

from c1_schemas import validate


def _seed(
    table, *, status="awaiting-approval", kind="chat", interrupt_kind="approval", tenant="t-1"
):
    from domain.models import (
        Action,
        ActionStatus,
        ApprovalRequest,
        ApprovalStatus,
        EffectClass,
        FabricSession,
        InterruptKind,
        Run,
        RunInterrupt,
        RunKind,
        RunStatus,
    )
    from infra.fabric_repositories import (
        ActionRepository,
        InterruptRepository,
        RunRepository,
        SessionRepository,
    )

    interrupt_id = "act-1" if interrupt_kind == "approval" else "int-1"
    SessionRepository(table.name).put(
        FabricSession(
            session_id="s-1",
            tenant_id=tenant,
            user_id="u-1",
            agent_id="agent-1",
            title="Chat",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
    )
    RunRepository(table.name).put(
        Run(
            run_id="run-1",
            tenant_id=tenant,
            kind=RunKind(kind),
            status=RunStatus(status),
            actor={"type": "user", "id": "u-1", "on_behalf_of": None},
            session_id="s-1",
            root_run_id="run-1",
            root_run_kind=RunKind(kind),
            remaining_delegation_depth=3,
            agent_id="agent-1",
            agent_version="1",
            model_profile_id="mp-1",
            policy_snapshot_id="ps-1",
            cap={},
            teams={},
            memory_enabled=False,
            trace_id="trace-1",
            correlation_id="corr-1",
            expires_at="2099-01-01T00:00:00Z",
            started_at="2026-01-01T00:00:00Z",
            open_interrupt_id=interrupt_id,
        )
    )
    InterruptRepository(table.name).put(
        RunInterrupt(
            interrupt_id=interrupt_id,
            tenant_id=tenant,
            run_id="run-1",
            root_run_id="run-1",
            kind=InterruptKind(interrupt_kind),
            message="approve?",
            url=f"https://ui/interrupts/{interrupt_id}",
            approver_rule={"rule": "actor", "userId": "u-1", "teamIds": []},
            opened_at="2026-01-01T00:00:00Z",
            expires_at="2099-01-01T00:00:00Z",
        )
    )
    if interrupt_kind == "approval":
        actions = ActionRepository(table.name)
        actions.put(
            Action(
                action_id="act-1",
                tenant_id=tenant,
                run_id="run-1",
                invocation_id="inv-1",
                requested_by={"type": "user", "id": "u-1"},
                tool_ref="assets.delete",
                input_digest="sha256:x",
                effect_class=EffectClass.WRITE,
                policy_decision_id="pd-1",
                idempotency_key="k-1",
                status=ActionStatus.AWAITING_APPROVAL,
                approval_status=ApprovalStatus.PENDING,
                expires_at="2099-01-01T00:00:00Z",
                created_at="2026-01-01T00:00:00Z",
            )
        )
        actions.put_approval(
            ApprovalRequest(
                approval_id="apr-1",
                action_id="act-1",
                interrupt_id="act-1",
                reason="writes",
                approver_scope={"rule": "actor", "userId": "u-1", "teamIds": []},
                requested_at="2026-01-01T00:00:00Z",
            )
        )


def _interrupt(table, interrupt_id="act-1"):
    from infra.fabric_repositories import InterruptRepository

    return InterruptRepository(table.name).get_by_id("t-1", interrupt_id)


def _action(table):
    from infra.fabric_repositories import ActionRepository

    return ActionRepository(table.name).get_by_id("t-1", "act-1")


def test_approve_then_resume_a_chat_run(invoke, agents_backend, claims):
    _seed(agents_backend)
    user = claims(tenant="t-1", user="u-1")

    # Resuming before the decision is refused: the interrupt is not answered.
    early = invoke(
        "POST",
        "/agents/runs/run-1/input",
        claims=user,
        body={"kind": "approval", "interruptId": "act-1"},
    )
    assert early["statusCode"] == 409
    assert early["body"]["error"]["code"] == "INTERRUPT_NOT_OPEN"

    decided = invoke(
        "POST", "/agents/actions/act-1/decision", claims=user, body={"decision": "approve"}
    )
    assert decided["statusCode"] == 200, decided["body"]
    validate("ActionDecisionResult", decided["body"]["data"])
    assert decided["body"]["data"]["resume"] == "run-input"
    # Back to authorized with approval approved; the interrupt is answered.
    action = _action(agents_backend)
    assert (action.status.value, action.approval_status.value) == ("authorized", "approved")
    interrupt = _interrupt(agents_backend)
    assert (interrupt.status.value, interrupt.outcome, interrupt.answered_by) == (
        "answered",
        "approved",
        "u-1",
    )

    # A second decision is refused: the action is no longer pending.
    again = invoke(
        "POST", "/agents/actions/act-1/decision", claims=user, body={"decision": "reject"}
    )
    assert again["statusCode"] == 409

    resumed = invoke(
        "POST",
        "/agents/runs/run-1/input",
        claims=user,
        body={"kind": "approval", "interruptId": "act-1"},
    )
    assert resumed["statusCode"] == 200, resumed["body"]
    assert resumed["body"]["data"]["status"] == "running"


def test_reject_cancels_the_action(invoke, agents_backend, claims):
    _seed(agents_backend)
    user = claims(tenant="t-1", user="u-1")
    decided = invoke(
        "POST",
        "/agents/actions/act-1/decision",
        claims=user,
        body={"decision": "reject", "comment": "no"},
    )
    assert decided["statusCode"] == 200
    action = _action(agents_backend)
    assert (action.status.value, action.approval_status.value) == ("cancelled", "rejected")
    assert _interrupt(agents_backend).outcome == "rejected"


def test_a_task_run_is_resumed_by_the_worker(invoke, agents_backend, claims, monkeypatch):
    sent = []
    import routes._factory as factory

    monkeypatch.setattr(
        factory._ResumeWorkerPort, "resume", lambda self, run_id, *, via: sent.append((run_id, via))
    )
    _seed(agents_backend, kind="task")
    decided = invoke(
        "POST",
        "/agents/actions/act-1/decision",
        claims=claims(tenant="t-1", user="u-1"),
        body={"decision": "approve"},
    )
    assert decided["statusCode"] == 200, decided["body"]
    assert decided["body"]["data"]["resume"] == "resume-worker"
    assert sent == [("run-1", "resume-worker")]


def test_the_resume_worker_message_is_stamped_with_the_requests_tenant(monkeypatch):
    import json
    from unittest.mock import MagicMock

    import routes._factory as factory

    client = MagicMock()
    monkeypatch.setattr("shared_utilities.sqs_send._client", client)
    monkeypatch.setattr(factory, "_current_tenant", lambda: "t-1")
    monkeypatch.setenv("AGENTS_RESUME_QUEUE_URL", "https://sqs/resume")

    factory._ResumeWorkerPort().resume("run-1", via="resume-worker")

    kwargs = client.send_message.call_args.kwargs
    assert kwargs["QueueUrl"] == "https://sqs/resume"
    assert json.loads(kwargs["MessageBody"]) == {"run_id": "run-1", "via": "resume-worker"}
    assert kwargs["MessageAttributes"]["tenant_id"]["StringValue"] == "t-1"


def test_a_chat_run_sends_nothing_to_the_resume_worker(monkeypatch):
    from unittest.mock import MagicMock

    import routes._factory as factory

    client = MagicMock()
    monkeypatch.setattr("shared_utilities.sqs_send._client", client)
    monkeypatch.setenv("AGENTS_RESUME_QUEUE_URL", "https://sqs/resume")

    factory._ResumeWorkerPort().resume("run-1", via="run-input")

    client.send_message.assert_not_called()


def test_a_message_answers_an_input_interrupt(invoke, agents_backend, claims):
    _seed(agents_backend, status="awaiting-input", interrupt_kind="input")
    user = claims(tenant="t-1", user="u-1")

    missing = invoke("POST", "/agents/runs/run-1/input", claims=user, body={"kind": "message"})
    assert missing["statusCode"] == 400

    resp = invoke(
        "POST",
        "/agents/runs/run-1/input",
        claims=user,
        body={"kind": "message", "parts": [{"type": "text", "text": "Use the second clip."}]},
    )
    assert resp["statusCode"] == 200, resp["body"]
    interrupt = _interrupt(agents_backend, "int-1")
    assert (interrupt.status.value, interrupt.outcome) == ("answered", "answered")
    messages = invoke("GET", "/agents/sessions/s-1/messages", claims=user)["body"]["data"]["items"]
    assert messages[-1]["parts"] == [{"type": "text", "text": "Use the second clip."}]


def test_an_unpaused_run_refuses_input(invoke, agents_backend, claims):
    _seed(agents_backend, status="running")
    resp = invoke(
        "POST",
        "/agents/runs/run-1/input",
        claims=claims(tenant="t-1", user="u-1"),
        body={"kind": "approval", "interruptId": "act-1"},
    )
    assert resp["statusCode"] == 409
    assert resp["body"]["error"]["code"] == "RUN_NOT_OPEN"
