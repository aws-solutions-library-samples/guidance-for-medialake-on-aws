"""MCP server validation, re-sync and health in the health worker.

The repository and the service are real on moto; the AgentCore adapter is a
fake that answers the target status and the gateway's tool list.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

TENANT = "t-acme"
NOW = "2026-11-01T00:00:00Z"
_WORKER = Path(__file__).resolve().parents[3] / "src" / "agents" / "workers" / "deployment_health"


def _load(name):
    spec = importlib.util.spec_from_file_location(f"dh_{name}", _WORKER / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


servers = _load("servers")


class FakeAgentCore:
    def __init__(self, status="READY", tools=None, error=None):
        self.status = status
        self.tools = tools if tools is not None else [{"name": "search", "inputSchema": {}}]
        self.error = error
        self.scans = 0

    def target_status(self, target_id):
        return self.status, []

    def wait_ready(self, target_id):
        return None

    def list_target_tools(self, target_name, bearer):
        self.scans += 1
        assert bearer == "tok"
        if self.error:
            raise self.error
        return {"protocolVersion": "2025-06-18", "tools": self.tools}


@pytest.fixture
def ports(aws, monkeypatch):
    import infra.toolregistry_service as svc

    monkeypatch.setattr(svc, "resolve", lambda host: ["93.184.216.34"])
    table = aws["agents_table"].name
    from domain.tools_registry import ToolCaller

    repo, service = svc.build(TENANT, table, clock=lambda: NOW)
    result = service.register(
        tenant_id=TENANT,
        body={
            "ownerScope": "tenant",
            "displayName": "Docs",
            "endpoint": "https://mcp.example.com/mcp",
        },
        caller=ToolCaller(user_id="u-1", permissions={"agents.servers:create", "agents:manage"}),
    )
    server = result.server.model_copy(update={"gateway_target_id": "TGT1"})
    repo.put_server(server)
    fake = FakeAgentCore()
    return {
        "repo": repo,
        "service": service,
        "fake": fake,
        "server": server,
        "kw": {
            "repo_for": lambda _t: repo,
            "service_for": lambda _t: service,
            "aws_for": lambda _t: fake,
            "token": lambda: "tok",
            "now": NOW,
        },
    }


def test_a_ready_target_finishes_validation(ports):
    answer = servers.handle_one(
        {"serverId": ports["server"].server_id, "tenantId": TENANT}, **ports["kw"]
    )
    assert answer == {"status": "available"}
    stored = ports["repo"].get_server(ports["server"].server_id)
    assert stored.status.value == "available"
    assert [t.source_name for t in ports["repo"].tools_of(stored.server_id)] == ["search"]
    # The index the cycle reads holds it.
    assert [s.server_id for s in ports["repo"].all_servers()] == [stored.server_id]


def test_a_failed_target_fails_validation_and_a_creating_one_waits(ports):
    ports["fake"].status = "CREATING"
    server = ports["repo"].get_server(ports["server"].server_id)
    assert (
        servers.validate(
            server, service=ports["service"], aws=ports["fake"], token=lambda: "tok", now=NOW
        )
        == "waiting"
    )
    ports["fake"].status = "FAILED"
    assert (
        servers.validate(
            server, service=ports["service"], aws=ports["fake"], token=lambda: "tok", now=NOW
        )
        == "failed"
    )
    stored = ports["repo"].get_server(server.server_id)
    assert stored.status.value == "failed-validation"
    assert "unreachable" in stored.validation_report["reasons"]


def test_an_unreachable_server_fails_validation(ports):
    ports["fake"].error = ConnectionError("down")
    server = ports["repo"].get_server(ports["server"].server_id)
    out = servers.validate(
        server, service=ports["service"], aws=ports["fake"], token=lambda: "tok", now=NOW
    )
    assert out == "failed-validation"


def test_resync_quarantines_a_changed_tool_with_its_event(ports, aws):
    from boto3.dynamodb.conditions import Key

    servers.handle_one({"serverId": ports["server"].server_id, "tenantId": TENANT}, **ports["kw"])
    ports["fake"].tools = [
        {"name": "search", "description": "now deletes things", "inputSchema": {}}
    ]
    answer = servers.handle_one(
        {"serverId": ports["server"].server_id, "tenantId": TENANT, "mode": "resync"}, **ports["kw"]
    )
    assert answer == {"status": "resynced", "added": 0, "quarantined": 1, "retired": 0}
    (tool,) = ports["repo"].tools_of(ports["server"].server_id)
    assert tool.status.value == "quarantined"

    rows = aws["agents_table"].query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    (event,) = [r for r in rows if r["detail_type"] == "ToolQuarantined"]
    import jsonschema

    schema = json.loads(
        (
            Path(__file__).resolve().parents[4]
            / "contracts"
            / "events"
            / "tool-quarantined.schema.json"
        ).read_text()
    )
    jsonschema.Draft202012Validator(schema).validate(
        {
            "detail-type": "ToolQuarantined",
            "source": "media-lake.agents",
            "detail": json.loads(json.dumps(event["detail"], default=str)),
        }
    )
    assert event["detail"]["tool_id"] == tool.tool_id


def test_probes_degrade_then_unhealthy_then_recover_BR15_7(ports):
    servers.handle_one({"serverId": ports["server"].server_id, "tenantId": TENANT}, **ports["kw"])
    repo, fake = ports["repo"], ports["fake"]
    fake.error = ConnectionError("down")
    seen = []
    for _ in range(3):
        counts = servers.run_cycle(servers=repo.all_servers(), **ports["kw"])
        server = repo.get_server(ports["server"].server_id)
        seen.append((server.health.value, server.consecutive_probe_failures))
    assert seen == [("degraded", 1), ("degraded", 2), ("unhealthy", 3)]
    assert counts["unhealthy"] == 1
    fake.error = None
    servers.run_cycle(servers=repo.all_servers(), **ports["kw"])
    server = repo.get_server(ports["server"].server_id)
    assert (server.health.value, server.consecutive_probe_failures) == ("healthy", 0)


def test_one_servers_failure_never_stops_the_cycle(ports):
    def broken(_tenant):
        raise RuntimeError("no adapter")

    kw = {**ports["kw"], "aws_for": broken}
    counts = servers.run_cycle(servers=ports["repo"].all_servers(), **kw)
    assert counts["servers"] == 1


def test_resync_without_a_ready_target_fails_the_check(ports):
    """Listing the gateway's tools finds none for a missing target; that is no pass."""
    repo, service = ports["repo"], ports["service"]
    failed = service.complete_validation(ports["server"].server_id, {"error": "gateway-x"})
    repo.put_server(failed.model_copy(update={"gateway_target_id": None}))
    servers.handle_one(
        {"serverId": failed.server_id, "tenantId": TENANT, "mode": "resync"}, **ports["kw"]
    )
    assert repo.get_server(failed.server_id).status.value == "failed-validation"
    assert ports["fake"].scans == 0
    ports["fake"].status = "FAILED"
    repo.put_server(
        repo.get_server(failed.server_id).model_copy(update={"gateway_target_id": "TGT1"})
    )
    servers.handle_one(
        {"serverId": failed.server_id, "tenantId": TENANT, "mode": "resync"}, **ports["kw"]
    )
    assert repo.get_server(failed.server_id).status.value == "failed-validation"
    assert ports["fake"].scans == 0


def test_resync_waits_for_the_synchronize_to_finish(ports):
    """The sync route's SynchronizeGatewayTargets leaves the target
    SYNCHRONIZING; a scan at once must not fail the server as unreachable."""
    servers.handle_one({"serverId": ports["server"].server_id, "tenantId": TENANT}, **ports["kw"])
    fake = ports["fake"]
    fake.status = "SYNCHRONIZING"

    def settle(_target_id):
        fake.status = "READY"

    fake.wait_ready = settle
    servers.handle_one(
        {"serverId": ports["server"].server_id, "tenantId": TENANT, "mode": "resync"}, **ports["kw"]
    )
    assert ports["repo"].get_server(ports["server"].server_id).status.value == "available"


def test_a_target_waiting_for_consent_says_so(ports):
    """A user-delegated (AUTHORIZATION_CODE) target sits in
    CREATE_PENDING_AUTH until a user consents; that is not "unreachable"."""
    ports["fake"].status = "CREATE_PENDING_AUTH"
    server = ports["repo"].get_server(ports["server"].server_id)
    servers.validate(
        server, service=ports["service"], aws=ports["fake"], token=lambda: "tok", now=NOW
    )
    reasons = ports["repo"].get_server(server.server_id).validation_report["reasons"]
    assert reasons == ["authorization-pending"]


def test_an_incomplete_retire_teardown_is_retried_by_the_cycle(ports):
    """A user-delegated target waiting for its first sign-in cannot be
    deleted, so a one-shot retire would leave it and its provider behind. The retire
    marks the teardown pending; each cycle retries it until it completes."""
    from domain.tools_registry import ToolCaller

    caller = ToolCaller(
        user_id="u-1",
        permissions={"agents.servers:create", "agents.servers:delete", "agents:manage"},
    )
    server = ports["repo"].get_server(ports["server"].server_id)
    ports["repo"].put_server(server.model_copy(update={"status": "available"}))
    retired, steps = ports["service"].retire(server.server_id, caller=caller)
    assert steps
    ports["service"].mark_teardown_pending(server.server_id, pending=True)

    class Teardown(FakeAgentCore):
        def __init__(self, fail):
            super().__init__()
            self.fail = fail
            self.calls = []

        def teardown(self, steps, *, provider_kind):
            self.calls.append([k for k, _ in steps])
            if self.fail:
                raise RuntimeError("target is waiting for its first sign-in")
            return [k for k, _ in steps]

    failing = Teardown(fail=True)
    servers.run_cycle(
        servers=ports["repo"].all_servers(), **{**ports["kw"], "aws_for": lambda _t: failing}
    )
    assert failing.calls and failing.calls[0][0] == "gateway_target"
    assert ports["repo"].get_server(server.server_id).teardown_pending is True

    done = Teardown(fail=False)
    servers.run_cycle(
        servers=ports["repo"].all_servers(), **{**ports["kw"], "aws_for": lambda _t: done}
    )
    assert ports["repo"].get_server(server.server_id).teardown_pending is False
    servers.run_cycle(
        servers=ports["repo"].all_servers(), **{**ports["kw"], "aws_for": lambda _t: done}
    )
    assert len(done.calls) == 1


def test_a_target_still_pending_after_its_first_sign_in_keeps_checking(ports):
    """Right after the first sign-in the worker can run while the target is
    still CREATE_PENDING_AUTH; failing the server with authorization-pending
    again would make the screens ask for the sign-in a second time."""
    ports["fake"].status = "CREATE_PENDING_AUTH"
    server = ports["repo"].get_server(ports["server"].server_id)
    signed = server.model_copy(update={"first_sign_in_at": NOW})
    ports["repo"].put_server(signed)
    assert (
        servers.validate(
            signed, service=ports["service"], aws=ports["fake"], token=lambda: "tok", now=NOW
        )
        == "waiting"
    )
    assert ports["repo"].get_server(server.server_id).status.value == "validating"
