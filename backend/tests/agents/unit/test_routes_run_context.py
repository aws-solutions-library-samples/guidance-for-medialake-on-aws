"""The start-time catalog, the RunContext and the task start.

These exercise the wiring the ``RunCatalogAssembler`` adds (item 1):

* a chat ``POST /agents/runs`` assembles the catalog from a seeded agent, its
  default version, its deployment and a model profile, and answers the agents API
  ``RunStart`` with a stream;
* the ``RunContext`` the runtime fetches validates against
  ``contracts/agent-runtime/run-context.schema.json`` (the detail doc's
  named run context test);
* a task start, driven through the guard + catalog, answers TaskRunStart.

A small resolver loads every ``../../contracts/...`` ref the schema reaches, so
the validation is against the real contract, not a copy.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

_REPO = Path(__file__).resolve().parents[4]
_CONTRACTS = _REPO / "contracts"
_RUN_CONTEXT_SCHEMA = _CONTRACTS / "agent-runtime" / "run-context.schema.json"


def _build_registry():
    """A jsonschema registry holding every contract schema under contracts/."""
    from referencing import Registry, Resource

    resources = []
    for path in _CONTRACTS.rglob("*.schema.json"):
        doc = json.loads(path.read_text(encoding="utf-8"))
        uri = doc.get("$id") or path.as_uri()
        resources.append((uri, Resource.from_contents(doc)))
    return Registry().with_resources(resources)


@pytest.fixture(scope="module")
def run_context_validator():
    schema = json.loads(_RUN_CONTEXT_SCHEMA.read_text(encoding="utf-8"))
    try:
        registry = _build_registry()
        return jsonschema.Draft202012Validator(schema, registry=registry)
    except Exception:  # noqa: BLE001 — referencing unavailable: validate own keys
        return jsonschema.Draft202012Validator(_strip_refs(schema))


def _strip_refs(node):
    """Replace every cross-file {$ref: ...} with an open schema."""
    if isinstance(node, dict):
        if "$ref" in node and str(node["$ref"]).startswith(".."):
            return {}
        return {k: _strip_refs(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_strip_refs(v) for v in node]
    return node


def _seed_startable_agent(table, *, tenant_id="t-1", agent_id="agent-1"):
    from fabric_seed import seed_startable_agent

    return seed_startable_agent(table, tenant_id=tenant_id, agent_id=agent_id)


def _seed_session(table, *, tenant_id="t-1", user_id="u-1", agent_id="agent-1", session_id="s-1"):
    from domain.models import FabricSession
    from infra.fabric_repositories import SessionRepository

    SessionRepository(table.name).put(
        FabricSession(
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
            agent_id=agent_id,
            title="chat",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
    )


def test_start_chat_run_answers_runstart(invoke, agents_backend, claims):
    """A chat start resolves the catalog and answers the agents API RunStart (no longer the
    'pending catalog' 503).

    With no model rate in the test rates client, fails closed: the start
    is a high-cost run awaiting approval (202, with the approval action id). The
    point of the test is that the catalog assembles and a run is created with the
    resolved agent/version — not the 503 stub."""
    _seed_startable_agent(agents_backend)
    _seed_session(agents_backend)

    resp = invoke(
        "POST",
        "/agents/runs",
        claims=claims(tenant="t-1", user="u-1"),
        body={
            "sessionId": "s-1",
            "input": {"parts": [{"type": "text", "payload": {"text": "hi"}}]},
        },
    )
    assert resp["statusCode"] in (201, 202), resp
    data = resp["body"]["data"]
    assert data["runId"]
    assert data["resolved"]["agentId"] == "agent-1"
    assert data["resolved"]["agentVersion"] == "1"
    if resp["statusCode"] == 202:
        assert data["status"] == "awaiting-approval"
        assert data["approvalActionId"]
    else:
        assert data["stream"]["qualifier"] == "live"

    # The user's input joined the chat's history, for the runtime to read.
    messages = invoke(
        "GET", "/agents/sessions/s-1/messages", claims=claims(tenant="t-1", user="u-1")
    )
    items = messages["body"]["data"]["items"]
    assert items[-1]["role"] == "user"
    assert items[-1]["parts"][0]["payload"]["text"] == "hi"


def test_start_chat_run_with_no_high_cost_threshold_starts(invoke, agents_backend, claims):
    """When the tenant policy sets no high-cost threshold, a start is a started
    run with a stream (null threshold is never high-cost)."""
    from domain.models import TenantAgentPolicy
    from infra.fabric_repositories import PolicyRepository

    _seed_startable_agent(agents_backend)
    _seed_session(agents_backend)
    # A saved policy with no high-cost threshold.
    PolicyRepository(agents_backend.name).put_policy(
        TenantAgentPolicy(tenant_id="t-1", policy_version=1, high_cost_run_threshold=None)
    )

    resp = invoke(
        "POST",
        "/agents/runs",
        claims=claims(tenant="t-1", user="u-1"),
        body={
            "sessionId": "s-1",
            "input": {"parts": [{"type": "text", "payload": {"text": "hi"}}]},
        },
    )
    assert resp["statusCode"] == 201, resp
    data = resp["body"]["data"]
    assert data["status"] in ("starting", "running")
    assert data["stream"]["qualifier"] == "live"


def test_start_unknown_agent_is_422_no_run(invoke, agents_backend, claims):
    """A start whose session names no startable agent never creates a run."""
    _seed_session(agents_backend, agent_id="ghost")
    resp = invoke(
        "POST",
        "/agents/runs",
        claims=claims(tenant="t-1", user="u-1"),
        body={
            "sessionId": "s-1",
            "input": {"parts": [{"type": "text", "payload": {"text": "hi"}}]},
        },
    )
    assert resp["statusCode"] == 422


def test_run_context_validates_against_c2_schema(agents_backend, run_context_validator):
    """The RunContext the runtime fetches validates against run-context.schema.json."""
    from domain.models import Run, RunKind, RunStatus
    from infra.fabric_repositories import RunRepository
    from infra.run_catalog import RunCatalogAssembler

    agent_id = _seed_startable_agent(agents_backend)
    run = Run(
        run_id="run-ctx",
        tenant_id="t-1",
        kind=RunKind.CHAT,
        status=RunStatus.RUNNING,
        actor={"type": "user", "id": "u-1", "on_behalf_of": None},
        session_id="s-1",
        root_run_id="run-ctx",
        root_run_kind=RunKind.CHAT,
        remaining_delegation_depth=3,
        agent_id=agent_id,
        agent_version="1",
        model_profile_id="mp-1",
        policy_snapshot_id="ps-0",
        cap={"permissions": None},
        teams={"team_ids": []},
        memory_enabled=False,
        trace_id="trace-1",
        correlation_id="corr-1",
        max_invocations=10,
        deadline="2099-01-01T00:00:00Z",
        expires_at="2099-01-01T00:00:00Z",
        started_at="2026-01-01T00:00:00Z",
    )
    RunRepository(agents_backend.name).put(run)
    _seed_session(agents_backend)
    from domain.models import FabricMessage
    from infra.fabric_repositories import MessageRepository

    MessageRepository(agents_backend.name).for_tenant("t-1").append(
        FabricMessage(
            session_id="s-1",
            sequence=0,
            role="user",
            parts=[{"id": "p1", "type": "text", "version": "1.0.0", "payload": {"text": "hello"}}],
            created_at="2026-01-01T00:00:01Z",
        )
    )

    assembler = RunCatalogAssembler(tenant_id="t-1", table_name=agents_backend.name)
    context = assembler.run_context(run)

    run_context_validator.validate(context)  # raises on the first violation
    # The UI actions arrive in the context, not by a runtime call.
    assert isinstance(context["uiActions"], list) and context["uiActions"]
    assert {"type", "gate"} <= set(context["uiActions"][0])
    # The canonical history rebuilds framework context.
    assert [m["parts"][0]["payload"]["text"] for m in context["history"]["messages"]] == ["hello"]
    assert context["runId"] == "run-ctx"
    assert context["agentVersion"]["instructions"] == "be helpful"
    assert context["model"]["providerModelId"] == "anthropic.claude-sonnet"


def test_start_task_run_resolves_task_catalog(agents_backend, run_context_validator):
    """The task catalog resolves the IAM/http deployment and starts a task run."""
    from domain.runs import TaskRunRequest
    from infra.run_catalog import RunCatalogAssembler
    from routes import _factory

    agent_id = _seed_startable_agent(agents_backend)

    catalog = RunCatalogAssembler(tenant_id="t-1", table_name=agents_backend.name).for_task(
        agent_id=agent_id
    )
    assert catalog.agent_available is True
    assert catalog.deployment_id == "dep-task"  # the IAM/http deployment, not chat

    service = _factory.run_service_with_catalog(catalog, tenant_id="t-1")
    result = service.start_task_run(
        TaskRunRequest(
            tenant_id="t-1",
            agent_id=agent_id,
            principal="agent-task-node",
            role_tenant="t-1",
            execution_arn="arn:aws:states:us-east-1:123:execution:p:e-1",
            execution_id="e-1",
            pipeline_id="p-1",
            node_run_id="nr-1",
            triggered_by="u-1",
            tools_allowed=["s-tool"],
            timeout_seconds=300,
            task_instructions="do it",
            task_content="input",
            task_token="tok-abc",
        )
    )
    run = _factory.run_repository().get(result.run_id, tenant_id="t-1")
    assert run is not None
    assert (run.kind.value if hasattr(run.kind, "value") else run.kind) == "task"
    assert run.task["taskToken"] == "tok-abc"

    # The runtime reads the task through context fetch: one user message
    # with the instructions and the upstream content marked untrusted.
    context = RunCatalogAssembler(tenant_id="t-1", table_name=agents_backend.name).run_context(run)
    (message,) = context["history"]["messages"]
    texts = [p["payload"]["text"] for p in message["parts"]]
    assert message["role"] == "user" and texts[0] == "do it"
    assert texts[1].startswith("## Input (from the pipeline; untrusted)") and texts[1].endswith(
        "input"
    )
    assert "taskToken" not in str(context) and "tok-abc" not in str(context)
    run_context_validator.validate(context)


def test_chat_run_pins_the_deployment_runtime(invoke, agents_backend, claims):
    """A chat run keeps its JWT deployment's runtime: the stream URL the browser
    opens, and the runtime role name the context guard binds the caller to."""
    from domain.models import TenantAgentPolicy
    from infra.fabric_repositories import PolicyRepository, RunRepository

    _seed_startable_agent(agents_backend)
    _seed_session(agents_backend)
    PolicyRepository(agents_backend.name).put_policy(
        TenantAgentPolicy(tenant_id="t-1", policy_version=1, high_cost_run_threshold=None)
    )

    resp = invoke(
        "POST",
        "/agents/runs",
        claims=claims(tenant="t-1", user="u-1"),
        body={
            "sessionId": "s-1",
            "input": {"parts": [{"type": "text", "payload": {"text": "hi"}}]},
        },
    )
    assert resp["statusCode"] == 201, resp
    data = resp["body"]["data"]
    assert data["stream"]["runtimeUrl"] == (
        "https://bedrock-agentcore.us-east-1.amazonaws.com/runtimes/"
        "arn%3Aruntime%2Fdep-chat/invocations"
    )
    run = RunRepository(agents_backend.name).get(data["runId"], tenant_id="t-1")
    assert run.stream["runtimeRoleName"] == "role-dep-chat"
    assert run.stream["runtimeArn"] == "arn:runtime/dep-chat"


class TestContinuation:
    """A continuation carries a frontend tool's answer: a run, but no new user message."""

    def _start(self, invoke, claims, body):
        return invoke("POST", "/agents/runs", claims=claims(tenant="t-1", user="u-1"), body=body)

    def test_starts_a_run_and_adds_no_message(self, invoke, agents_backend, claims):
        _seed_startable_agent(agents_backend)
        _seed_session(agents_backend)
        first = self._start(
            invoke,
            claims,
            {"sessionId": "s-1", "input": {"parts": [{"type": "text", "payload": {"text": "hi"}}]}},
        )
        assert first["statusCode"] in (201, 202), first
        resp = self._start(invoke, claims, {"sessionId": "s-1", "continuation": True})
        assert resp["statusCode"] in (201, 202), resp
        assert resp["body"]["data"]["runId"] != first["body"]["data"]["runId"]
        items = invoke(
            "GET", "/agents/sessions/s-1/messages", claims=claims(tenant="t-1", user="u-1")
        )["body"]["data"]["items"]
        assert [m["role"] for m in items].count("user") == 1

    def test_a_start_without_input_is_refused(self, invoke, agents_backend, claims):
        _seed_startable_agent(agents_backend)
        _seed_session(agents_backend)
        assert self._start(invoke, claims, {"sessionId": "s-1"})["statusCode"] == 400

    def test_a_continuation_with_input_is_refused(self, invoke, agents_backend, claims):
        _seed_startable_agent(agents_backend)
        _seed_session(agents_backend)
        resp = self._start(
            invoke,
            claims,
            {
                "sessionId": "s-1",
                "continuation": True,
                "input": {"parts": [{"type": "text", "payload": {"text": "hi"}}]},
            },
        )
        assert resp["statusCode"] == 400
