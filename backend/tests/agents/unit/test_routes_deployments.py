"""The agents API deployment, runtime-profile and capability routes.

Operators list, add and change deployments and list runtime profiles; anyone
else gets 403. Each change lands one
AgentDeploymentChanged per change in the deployment's transaction, valid
against its event schema. A run start that names an unknown capability is 422.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
from c1_schemas import validate
from test_published_deployments import ADMIN, TENANT, USER, _publish, _seed_platform

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
OPERATOR = ADMIN + ",platform.agents:manage"


def _changes(table):
    from boto3.dynamodb.conditions import Key

    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    schema = json.loads((_EVENTS / "agent-deployment-changed.schema.json").read_text())
    found = []
    for row in rows:
        if row["detail_type"] != "AgentDeploymentChanged":
            continue
        event = {
            "detail-type": row["detail_type"],
            "source": "media-lake.agents",
            "detail": json.loads(json.dumps(row["detail"], default=str)),
        }
        jsonschema.Draft202012Validator(schema).validate(event)
        found.append((row["detail"]["deployment_id"], row["detail"]["change"]))
    return sorted(found)


def test_deployments_are_operator_only(invoke, agents_backend, claims):
    _seed_platform(agents_backend)
    agent_id = _publish(invoke, claims)
    admin = claims(tenant=TENANT, user=USER, permissions=ADMIN)
    operator = claims(tenant=TENANT, user=USER, permissions=OPERATOR)

    assert invoke("GET", f"/agents/{agent_id}/deployments", claims=admin)["statusCode"] == 403
    listed = invoke("GET", f"/agents/{agent_id}/deployments", claims=operator)
    assert listed["statusCode"] == 200, listed["body"]
    items = listed["body"]["data"]["items"]
    assert {i["inbound"] for i in items} == {"jwt", "iam"}
    for item in items:
        validate("AgentDeployment", item)
        assert "endpointRef" not in item and "endpoint_ref" not in item

    refused = invoke(
        "POST",
        f"/agents/{agent_id}/deployments",
        claims=admin,
        body={"version": "1", "runtimeProfileId": "rp-chat"},
        headers={"Idempotency-Key": "key-dep-00001"},
    )
    assert refused["statusCode"] == 403


def test_operator_adds_and_changes_a_deployment(invoke, agents_backend, claims):
    _seed_platform(agents_backend)
    agent_id = _publish(invoke, claims)
    operator = claims(tenant=TENANT, user=USER, permissions=OPERATOR)

    added = invoke(
        "POST",
        f"/agents/{agent_id}/deployments",
        claims=operator,
        body={"version": "1", "runtimeProfileId": "rp-chat", "qualifier": "live", "weight": 5},
        headers={"Idempotency-Key": "key-dep-00002"},
    )
    assert added["statusCode"] == 201, added["body"]
    dep = added["body"]["data"]
    validate("AgentDeployment", dep)
    assert (dep["weight"], dep["health"], dep["inbound"]) == (5, "unknown", "jwt")
    assert _changes(agents_backend) == [(dep["id"], "created")]

    path = f"/agents/{agent_id}/deployments/{dep['id']}"
    patched = invoke("PATCH", path, claims=operator, body={"weight": 20, "tenantRouting": ["acme"]})
    assert patched["statusCode"] == 200, patched["body"]
    assert (patched["body"]["data"]["weight"], patched["body"]["data"]["tenantRouting"]) == (
        20,
        ["acme"],
    )
    assert _changes(agents_backend) == sorted(
        [(dep["id"], "created"), (dep["id"], "weight-changed"), (dep["id"], "routing-changed")]
    )
    # The same body changes nothing, so it writes no event.
    invoke("PATCH", path, claims=operator, body={"weight": 20})
    assert len(_changes(agents_backend)) == 3

    retired = invoke("PATCH", path, claims=operator, body={"status": "retired"})
    assert retired["body"]["data"]["status"] == "retired"
    assert (dep["id"], "retired") in _changes(agents_backend)
    again = invoke("PATCH", path, claims=operator, body={"status": "active"})
    assert again["statusCode"] == 422


def test_deployment_refs_are_checked(invoke, agents_backend, claims):
    _seed_platform(agents_backend)
    agent_id = _publish(invoke, claims)
    operator = claims(tenant=TENANT, user=USER, permissions=OPERATOR)
    for i, body in enumerate(
        (
            {"version": "1", "runtimeProfileId": "rp-missing"},
            {"version": "7", "runtimeProfileId": "rp-chat"},
            {"version": "1", "runtimeProfileId": "rp-chat", "qualifier": "DEFAULT"},
            {"version": "1", "runtimeProfileId": "rp-chat", "weight": 300},
        )
    ):
        answer = invoke(
            "POST",
            f"/agents/{agent_id}/deployments",
            claims=operator,
            body=body,
            headers={"Idempotency-Key": f"key-dep-bad-{i:04d}"},
        )
        assert answer["statusCode"] == 422, (body, answer["body"])
    assert _changes(agents_backend) == []


def test_runtime_profiles_are_operator_only(invoke, agents_backend, claims):
    _seed_platform(agents_backend)
    admin = claims(tenant=TENANT, user=USER, permissions=ADMIN)
    operator = claims(tenant=TENANT, user=USER, permissions=OPERATOR)
    assert invoke("GET", "/agents/runtime-profiles", claims=admin)["statusCode"] == 403
    listed = invoke("GET", "/agents/runtime-profiles", claims=operator)
    assert listed["statusCode"] == 200, listed["body"]
    items = listed["body"]["data"]["items"]
    assert [i["id"] for i in items] == ["rp-chat", "rp-task"]
    for item in items:
        validate("RuntimeProfile", item)
        assert not {"runtimeRef", "runtimeRoleRef"} & set(item)


def test_unknown_capability_refuses_the_run_start(invoke, agents_backend, claims):
    _seed_platform(agents_backend)
    user = claims(tenant=TENANT, user=USER, permissions=ADMIN)
    answer = invoke(
        "POST",
        "/agents/runs",
        claims=user,
        body={
            "sessionId": "s-unknown",
            "agentRef": {"capability": "no-such-capability"},
            "input": {"parts": [{"type": "text", "text": "hi"}]},
        },
        headers={"Idempotency-Key": "key-run-cap-0001"},
    )
    assert answer["statusCode"] == 422, answer["body"]
