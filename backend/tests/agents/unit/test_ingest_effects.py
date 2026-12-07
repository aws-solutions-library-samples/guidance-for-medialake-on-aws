"""Run ingest side effects, the run events read and step documents.

``side_effects``: MessageCompleted messages are appended to the session
(SessionService); ApprovalRequested, AuthorizationRequired and InputRequired
open a RunInterrupt and pause the run (an approval also opens its action and
approval request); UsageReported becomes cost facts priced through the models service. Every
event is kept, so ``GET /agents/runs/{runId}/events`` can replay them, and a
step's documents are read from the run's own messages.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from fabric_seed import seed_startable_agent as _seed_startable_agent

TENANT, USER = "t-1", "u-1"


def _seed_session(table, session_id="s-1", agent_id="agent-1"):
    from domain.models import FabricSession
    from infra.fabric_repositories import SessionRepository

    SessionRepository(table.name).put(
        FabricSession(
            session_id=session_id,
            tenant_id=TENANT,
            user_id=USER,
            agent_id=agent_id,
            title="t",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
    )


@pytest.fixture
def started(invoke, agents_backend, claims):
    from domain.models import TenantAgentPolicy
    from infra.fabric_repositories import PolicyRepository

    _seed_startable_agent(agents_backend)
    _seed_session(agents_backend)
    PolicyRepository(agents_backend.name).put_policy(
        TenantAgentPolicy(tenant_id=TENANT, policy_version=1, high_cost_run_threshold=None)
    )
    resp = invoke(
        "POST",
        "/agents/runs",
        claims=claims(tenant=TENANT, user=USER),
        body={
            "sessionId": "s-1",
            "input": {
                "parts": [
                    {"id": "u1", "type": "text", "version": "1.0.0", "payload": {"text": "hi"}}
                ]
            },
        },
    )
    assert resp["statusCode"] == 201, resp
    return resp["body"]["data"]["runId"]


class _Pricing:
    def __init__(self, cost=Decimal("0.0123")):
        self.cost = cost
        self.calls = []

    def price_call(self, **kwargs):
        self.calls.append(kwargs)
        return (
            None
            if self.cost is None
            else {"cost": self.cost, "currency": "USD", "rate_version": "r1"}
        )


class _Costs:
    def __init__(self):
        self.facts = []

    def put_fact(self, fact, *, agent_id=""):
        self.facts.append((fact, agent_id))
        return True


def _effects(table, pricing=None, costs=None):
    from api.routes._factory import ingest_effects

    return ingest_effects(tenant_id=TENANT, pricing=pricing or _Pricing(), costs=costs or _Costs())


def _batch(seq, events, *, messages=(), usage=(), terminal=None, batch_sequence=0):
    from domain.runs import IngestBatch

    evs = [
        {
            "sequence": seq + i,
            "occurredAt": "2026-01-01T00:00:01Z",
            "traceId": "t",
            "spanId": "s",
            **e,
        }
        for i, e in enumerate(events)
    ]
    return IngestBatch(
        batch_sequence=batch_sequence,
        events=evs,
        terminal=terminal,
        messages=list(messages),
        usage=list(usage),
    )


def _tool_call(call_id):
    return {
        "id": "p1",
        "type": "tool.call",
        "version": "1.0.0",
        "payload": {
            "toolCallId": call_id,
            "toolId": "medialake-api___get_asset",
            "gatewayToolName": "medialake-api___get_asset",
            "arguments": {"asset_id": "a-1"},
        },
    }


def _tool_result(call_id):
    return {
        "id": "p2",
        "type": "tool.result",
        "version": "1.0.0",
        "payload": {"toolCallId": call_id, "status": "ok", "content": '{"name":"x"}'},
    }


def test_messages_are_appended_to_the_session(agents_backend, started):
    from infra.fabric_repositories import MessageRepository

    _effects(agents_backend).apply(
        started,
        _batch(
            0,
            [
                {"type": "RunStarted", "payload": {}},
                {"type": "MessageCompleted", "payload": {"parts": 1}},
            ],
            messages=[
                {
                    "role": "assistant",
                    "parts": [
                        {
                            "id": "a1",
                            "type": "text",
                            "version": "1.0.0",
                            "payload": {"text": "hello"},
                        }
                    ],
                    "modelProfileId": "mp-1",
                }
            ],
        ),
    )

    roles = [
        (m.role, m.parts[0]["payload"].get("text"))
        for m in MessageRepository(agents_backend.name, tenant_id=TENANT).list("s-1")
    ]
    assert roles == [("user", "hi"), ("assistant", "hello")]


def test_events_are_kept_and_read_back(invoke, agents_backend, claims, started):
    _effects(agents_backend).apply(
        started,
        _batch(
            0,
            [
                {"type": "RunStarted", "payload": {}},
                {
                    "type": "ToolInvocationStarted",
                    "payload": {"toolCallId": "c-1", "toolName": "x"},
                },
            ],
        ),
    )

    resp = invoke(
        "GET",
        f"/agents/runs/{started}/events",
        claims=claims(tenant=TENANT, user=USER),
        query={"fromSequence": "1"},
    )
    assert resp["statusCode"] == 200, resp
    items = resp["body"]["data"]["items"]
    assert [(e["sequence"], e["type"]) for e in items] == [(1, "ToolInvocationStarted")]
    assert items[0]["payload"] == {"toolCallId": "c-1", "toolName": "x"}


def test_another_users_events_are_not_readable(invoke, agents_backend, claims, started):
    _effects(agents_backend).apply(started, _batch(0, [{"type": "RunStarted", "payload": {}}]))
    resp = invoke(
        "GET",
        f"/agents/runs/{started}/events",
        claims=claims(tenant=TENANT, user="someone-else"),
        query={"fromSequence": "0"},
    )
    assert resp["statusCode"] in (403, 404)


def test_an_approval_request_pauses_the_run_with_its_action(agents_backend, started):
    from domain.models import ActionStatus, InterruptKind, RunStatus
    from infra.fabric_repositories import ActionRepository, InterruptRepository, RunRepository

    _effects(agents_backend).apply(
        started,
        _batch(
            0,
            [
                {"type": "RunStarted", "payload": {}},
                {
                    "type": "ApprovalRequested",
                    "actionId": "act-1",
                    "interruptId": "act-1",
                    "payload": {"message": "Tag 3 assets", "toolCallId": "c-1"},
                },
            ],
            messages=[{"role": "assistant", "parts": [_tool_call("c-1")]}],
        ),
    )

    run = RunRepository(agents_backend.name).get(started, tenant_id=TENANT)
    assert run.status == RunStatus.AWAITING_APPROVAL
    assert run.open_interrupt_id == "act-1"
    interrupt = InterruptRepository(agents_backend.name).get_by_id(TENANT, "act-1")
    assert interrupt.kind == InterruptKind.APPROVAL and interrupt.action_id == "act-1"
    actions = ActionRepository(agents_backend.name)
    action = actions.get_by_id(TENANT, "act-1")
    assert action.status == ActionStatus.AWAITING_APPROVAL
    assert action.summary == "Tag 3 assets"
    assert actions.approval_for(action) is not None


def test_an_input_request_pauses_the_run(agents_backend, started):
    from domain.models import InterruptKind, RunStatus
    from infra.fabric_repositories import InterruptRepository, RunRepository

    _effects(agents_backend).apply(
        started,
        _batch(
            0,
            [
                {"type": "RunStarted", "payload": {}},
                {
                    "type": "InputRequired",
                    "interruptId": "int-9",
                    "payload": {"message": "Which one?"},
                },
            ],
        ),
    )
    assert (
        RunRepository(agents_backend.name).get(started, tenant_id=TENANT).status
        == RunStatus.AWAITING_INPUT
    )
    assert (
        InterruptRepository(agents_backend.name).get_by_id(TENANT, "int-9").kind
        == InterruptKind.INPUT
    )


def test_usage_becomes_priced_cost_facts(agents_backend, started):
    costs, pricing = _Costs(), _Pricing()
    usage = [
        {
            "providerModelId": "anthropic.claude-sonnet",
            "inputTokens": 1000,
            "outputTokens": 200,
            "occurredAt": "2026-01-01T00:00:02Z",
        }
    ]
    effects = _effects(agents_backend, pricing=pricing, costs=costs)
    batch = _batch(0, [{"type": "RunStarted", "payload": {}}], usage=usage)
    effects.apply(started, batch)
    effects.apply(started, batch)  # a redelivery bills once: same deterministic id

    (fact, agent_id), (again, _) = costs.facts
    assert fact.fact_id == again.fact_id
    assert agent_id == "agent-1"
    assert fact.amount == Decimal("0.0123") and fact.status.value == "PRICED"
    assert fact.quantity == {"input_tokens": 1000, "output_tokens": 200}
    assert fact.caller_context["invocation_id"] == started


def test_unpriced_usage_is_kept_unpriced(agents_backend, started):
    costs = _Costs()
    usage = [
        {
            "providerModelId": "unknown",
            "inputTokens": 5,
            "outputTokens": 1,
            "occurredAt": "2026-01-01T00:00:02Z",
        }
    ]
    _effects(agents_backend, pricing=_Pricing(cost=None), costs=costs).apply(
        started, _batch(0, [{"type": "RunStarted", "payload": {}}], usage=usage)
    )
    [(fact, _)] = costs.facts
    assert fact.amount is None and fact.status.value == "PRICING_UNAVAILABLE"


def test_step_documents_come_from_the_runs_messages(invoke, agents_backend, claims, started):
    _effects(agents_backend).apply(
        started,
        _batch(
            0,
            [{"type": "RunStarted", "payload": {}}],
            messages=[
                {"role": "assistant", "parts": [_tool_call("c-1")]},
                {"role": "tool", "parts": [_tool_result("c-1")]},
            ],
        ),
    )

    resp = invoke(
        "GET",
        f"/agents/runs/{started}/steps/c-1/documents",
        claims=claims(tenant=TENANT, user=USER),
    )
    assert resp["statusCode"] == 200, resp
    docs = {d["kind"]: d for d in resp["body"]["data"]["documents"]}
    assert set(docs) == {"arguments", "result"}
    assert docs["arguments"]["recorded"] is True and docs["arguments"]["retained"] is True
    assert (
        '"asset_id": "a-1"' in docs["arguments"]["content"]
        or '"asset_id":"a-1"' in docs["arguments"]["content"]
    )
    assert docs["result"]["content"] == '{"name":"x"}'


def test_an_unknown_step_has_no_documents(invoke, agents_backend, claims, started):
    resp = invoke(
        "GET",
        f"/agents/runs/{started}/steps/nope/documents",
        claims=claims(tenant=TENANT, user=USER),
    )
    assert resp["statusCode"] == 200
    assert resp["body"]["data"]["documents"] == []


def test_usage_rolls_up_into_the_run_summary(invoke, agents_backend, claims, started):
    usage = [
        {
            "providerModelId": "m",
            "inputTokens": 1000,
            "outputTokens": 200,
            "occurredAt": "2026-01-01T00:00:02Z",
        },
        {
            "providerModelId": "m",
            "inputTokens": 10,
            "outputTokens": 5,
            "occurredAt": "2026-01-01T00:00:03Z",
        },
    ]
    _effects(agents_backend).apply(
        started, _batch(0, [{"type": "RunStarted", "payload": {}}], usage=usage)
    )

    resp = invoke("GET", f"/agents/runs/{started}", claims=claims(tenant=TENANT, user=USER))
    summary = resp["body"]["data"]["usageSummary"]
    assert summary["inputTokens"] == 1010 and summary["outputTokens"] == 205
    assert summary["cost"] == 0.0246 and summary["currency"] == "USD"
    assert summary["pricePending"] is False


def test_an_unpriced_call_marks_the_run_price_pending(invoke, agents_backend, claims, started):
    usage = [
        {
            "providerModelId": "x",
            "inputTokens": 5,
            "outputTokens": 1,
            "occurredAt": "2026-01-01T00:00:02Z",
        }
    ]
    _effects(agents_backend, pricing=_Pricing(cost=None)).apply(
        started, _batch(0, [{"type": "RunStarted", "payload": {}}], usage=usage)
    )
    summary = invoke("GET", f"/agents/runs/{started}", claims=claims(tenant=TENANT, user=USER))[
        "body"
    ]["data"]["usageSummary"]
    assert (
        summary["inputTokens"] == 5 and summary["cost"] is None and summary["pricePending"] is True
    )


class _Outputs:
    def __init__(self):
        self.bodies = []

    def put_output(self, *, tenant_id, run_id, body):
        self.bodies.append((tenant_id, run_id, body))
        return f"s3://runs-bucket/runs/{tenant_id}/{run_id}/payloads/output.json"


def test_a_terminal_task_run_emits_agent_task_completed(agents_backend, started):
    from api.routes._factory import ingest_effects
    from domain.models import RunKind
    from infra.fabric_repositories import RunRepository

    runs = RunRepository(agents_backend.name)
    run = runs.get(started, tenant_id=TENANT)
    run.kind = RunKind.TASK
    runs.put(run)
    outputs = _Outputs()
    effects = ingest_effects(tenant_id=TENANT, pricing=_Pricing(), costs=_Costs(), outputs=outputs)
    answer = {
        "role": "assistant",
        "parts": [{"id": "a1", "type": "text", "version": "1.0.0", "payload": {"text": "OK"}}],
    }
    effects.apply(
        started,
        _batch(
            0,
            [{"type": "RunStarted", "payload": {}}],
            messages=[answer],
            terminal={"status": "completed"},
        ),
    )

    (tenant_id, run_id, body) = outputs.bodies[0]
    assert (tenant_id, run_id) == (TENANT, started) and b"OK" in body
    rows = agents_backend.query(
        KeyConditionExpression="PK = :p AND begins_with(SK, :s)",
        ExpressionAttributeValues={":p": f"TENANT#{TENANT}", ":s": "OUTBOX#"},
    )["Items"]
    events = [r for r in rows if r["detail_type"] == "AgentTaskCompleted"]
    assert len(events) == 1
    detail = events[0]["detail"]
    assert detail["run_id"] == started and detail["status"] == "completed"
    assert detail["output_ref"].endswith(f"/runs/{TENANT}/{started}/payloads/output.json")
    assert events[0]["record_type"] == "fabric_outbox"


def test_a_chat_run_emits_no_task_completion(agents_backend, started):
    from api.routes._factory import ingest_effects

    effects = ingest_effects(
        tenant_id=TENANT, pricing=_Pricing(), costs=_Costs(), outputs=_Outputs()
    )
    effects.apply(
        started,
        _batch(0, [{"type": "RunStarted", "payload": {}}], terminal={"status": "completed"}),
    )
    rows = agents_backend.query(
        KeyConditionExpression="PK = :p AND begins_with(SK, :s)",
        ExpressionAttributeValues={":p": f"TENANT#{TENANT}", ":s": "OUTBOX#"},
    )["Items"]
    assert not [r for r in rows if r["detail_type"] == "AgentTaskCompleted"]


def test_each_model_call_is_audited_once(agents_backend, started):
    """Gap 1: one model_invoked record per model call in a run's usage; a
    redelivered batch writes the same record (same fact id)."""
    from boto3.dynamodb.conditions import Key

    usage = [
        {
            "providerModelId": "m-1",
            "inputTokens": 10,
            "outputTokens": 2,
            "occurredAt": "2026-01-01T00:00:02Z",
        },
        {
            "providerModelId": "m-2",
            "inputTokens": 5,
            "outputTokens": 1,
            "occurredAt": "2026-01-01T00:00:03Z",
        },
    ]
    effects = _effects(agents_backend)
    batch = _batch(0, [{"type": "RunStarted", "payload": {}}], usage=usage)
    effects.apply(started, batch)
    effects.apply(started, batch)
    rows = agents_backend.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    invoked = sorted(
        r["detail"]["resource"]
        for r in rows
        if r["detail_type"] == "AgentAuditRecorded" and r["detail"]["audit_type"] == "model_invoked"
    )
    assert invoked == ["m-1", "m-2"]
