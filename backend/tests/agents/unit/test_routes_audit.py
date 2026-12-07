"""Gap 1: the route-level audit records.

* A start the agents service refuses writes ``run_start_refused`` (no run row
  exists for it).
* A read of ANOTHER user's recorded run content writes ``run_content_read``:
  the run events and the step documents. The actor's own reads
  write nothing.
"""

from __future__ import annotations

from boto3.dynamodb.conditions import Key
from test_routes_runs_list import _seed_run


def _audits(table, kind, tenant="t-1"):
    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    return [
        r["detail"]
        for r in rows
        if r["detail_type"] == "AgentAuditRecorded" and r["detail"]["audit_type"] == kind
    ]


def test_another_users_run_events_are_an_audited_read(invoke, agents_backend, claims):
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    admin = claims(
        tenant="t-1", user="admin-1", permissions="agents:invoke,agents:read_run_content"
    )
    assert invoke("GET", "/agents/runs/run-1/events", claims=admin)["statusCode"] == 200
    (read,) = _audits(agents_backend, "run_content_read")
    assert (read["performed_by"], read["subject_id"], read["run_id"]) == ("admin-1", "u-1", "run-1")


def test_the_actors_own_read_is_not_audited(invoke, agents_backend, claims):
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    owner = claims(tenant="t-1", user="u-1")
    assert invoke("GET", "/agents/runs/run-1/events", claims=owner)["statusCode"] == 200
    assert _audits(agents_backend, "run_content_read") == []


def test_another_users_step_documents_are_an_audited_read(invoke, agents_backend, claims):
    _seed_run(agents_backend, run_id="run-1", tenant_id="t-1", actor_id="u-1")
    admin = claims(
        tenant="t-1", user="admin-1", permissions="agents:invoke,agents:read_run_content"
    )
    resp = invoke("GET", "/agents/runs/run-1/steps/tc-1/documents", claims=admin)
    assert resp["statusCode"] == 200, resp["body"]
    assert [r["performed_by"] for r in _audits(agents_backend, "run_content_read")] == ["admin-1"]


def test_a_refused_start_is_audited(invoke, agents_backend, claims):
    resp = invoke(
        "POST",
        "/agents/runs",
        claims=claims(tenant="t-1", user="u-1"),
        body={
            "agentRef": {"agentId": "no-such-agent"},
            "sessionId": "s-1",
            "input": {"parts": [{"type": "text", "text": "hi"}]},
        },
        headers={"Idempotency-Key": "key-30000001"},
    )
    assert resp["statusCode"] == 422, resp["body"]
    (refused,) = _audits(agents_backend, "run_start_refused")
    assert refused["performed_by"] == "u-1"
    assert refused["resource"].startswith("no-such-agent:")
