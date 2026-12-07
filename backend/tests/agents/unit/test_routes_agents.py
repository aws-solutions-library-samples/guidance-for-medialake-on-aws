"""Agent, version and default-version routes on the Fabric registry.

Every answer is checked against the agents API's component schema; every event the routes
write lands in the outbox in the same transaction and validates against its
schema in contracts/events.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
from c1_schemas import validate

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"

ADMIN = "agents:manage"


def _post(invoke, claims, path, body, key="key-00000001"):
    return invoke("POST", path, claims=claims, body=body, headers={"Idempotency-Key": key})


def _outbox(table, tenant):
    from boto3.dynamodb.conditions import Key

    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    return {row["detail_type"]: row for row in rows}


def _check_event(row):
    name = {
        "AgentCreated": "agent-created",
        "AgentVersionPublished": "agent-version-published",
        "AgentDeleted": "agent-deleted",
    }[row["detail_type"]]
    schema = json.loads((_EVENTS / f"{name}.schema.json").read_text())
    event = {
        "detail-type": row["detail_type"],
        "source": "media-lake.agents",
        "detail": json.loads(json.dumps(row["detail"], default=str)),
    }
    jsonschema.Draft202012Validator(schema).validate(event)


def _model(table):
    from domain.models import ModelProfile
    from infra.fabric_repositories import ModelRegistryRepository

    ModelRegistryRepository(table.name).put_profile(
        ModelProfile(
            model_profile_id="mp-1",
            display_name="Sonnet",
            provider_model_id="anthropic.claude-sonnet",
            modalities=["text"],
            chat=True,
        )
    )


_VERSION = {
    "instructions": "Review the clip.",
    "supportedModels": {"rule": "all-active-chat-profiles"},
    "defaultModelProfileId": "mp-1",
    "limits": {"maxInvocations": 10, "maxDurationSeconds": 300, "maxDelegationDepth": 2},
    "releaseNotes": "First version.",
}


def test_agent_crud_c1(invoke, agents_backend, claims):
    _model(agents_backend)
    admin = claims(tenant="t-1", user="u-1", permissions=ADMIN)

    created = _post(invoke, admin, "/agents", {"ownerScope": "tenant", "displayName": "Reviewer"})
    assert created["statusCode"] == 201, created["body"]
    agent = created["body"]["data"]
    validate("Agent", agent)
    assert (agent["status"], agent["systemManaged"], agent["defaultVersion"]) == (
        "draft",
        False,
        None,
    )
    agent_id = agent["id"]

    got = invoke("GET", f"/agents/{agent_id}", claims=admin)
    assert got["statusCode"] == 200
    validate("Agent", got["body"]["data"])

    listed = invoke("GET", "/agents", claims=admin)["body"]["data"]["items"]
    assert [a["id"] for a in listed] == [agent_id]

    patched = invoke(
        "PATCH", f"/agents/{agent_id}", claims=admin, body={"displayName": "Clip reviewer"}
    )
    assert patched["statusCode"] == 200
    assert patched["body"]["data"]["displayName"] == "Clip reviewer"

    events = _outbox(agents_backend, "t-1")
    assert events["AgentCreated"]["detail"]["agent_id"] == agent_id
    _check_event(events["AgentCreated"])

    assert invoke("DELETE", f"/agents/{agent_id}", claims=admin)["statusCode"] == 204
    assert invoke("GET", f"/agents/{agent_id}", claims=admin)["body"]["data"]["status"] == "retired"
    _check_event(_outbox(agents_backend, "t-1")["AgentDeleted"])


def test_default_version(invoke, agents_backend, claims):
    _model(agents_backend)
    admin = claims(tenant="t-1", user="u-1", permissions=ADMIN)
    agent_id = _post(invoke, admin, "/agents", {"ownerScope": "tenant", "displayName": "Reviewer"})[
        "body"
    ]["data"]["id"]

    published = _post(invoke, admin, f"/agents/{agent_id}/versions", _VERSION, key="key-00000002")
    assert published["statusCode"] == 201, published["body"]
    version = published["body"]["data"]
    validate("AgentVersion", version)
    assert version["version"] == "1"
    assert version["releaseNotes"] == "First version."
    _check_event(_outbox(agents_backend, "t-1")["AgentVersionPublished"])

    versions = invoke("GET", f"/agents/{agent_id}/versions", claims=admin)["body"]["data"]["items"]
    assert [v["version"] for v in versions] == ["1"]
    one = invoke("GET", f"/agents/{agent_id}/versions/1", claims=admin)
    assert one["statusCode"] == 200
    validate("AgentVersion", one["body"]["data"])
    assert invoke("GET", f"/agents/{agent_id}/versions/9", claims=admin)["statusCode"] == 404

    activated = invoke(
        "PUT", f"/agents/{agent_id}/default-version", claims=admin, body={"version": "1"}
    )
    assert activated["statusCode"] == 200, activated["body"]
    agent = activated["body"]["data"]
    validate("Agent", agent)
    assert (agent["defaultVersion"], agent["status"]) == ("1", "active")
    assert agent["modelSummary"] == {"allActiveChatProfiles": True}

    unknown = invoke(
        "PUT", f"/agents/{agent_id}/default-version", claims=admin, body={"version": "7"}
    )
    assert unknown["statusCode"] == 422


def test_publish_validation_names_the_field(invoke, agents_backend, claims):
    admin = claims(tenant="t-1", user="u-1", permissions=ADMIN)
    agent_id = _post(invoke, admin, "/agents", {"ownerScope": "tenant", "displayName": "R"})[
        "body"
    ]["data"]["id"]
    resp = _post(
        invoke,
        admin,
        f"/agents/{agent_id}/versions",
        {**_VERSION, "limits": {}},
        key="key-00000003",
    )
    assert resp["statusCode"] == 422
    assert resp["body"]["error"]["code"] == "UNPROCESSABLE_ENTITY"


def test_owner_checks_BR2_2_and_platform_carve_out(invoke, agents_backend, claims):
    editor = claims(tenant="t-1", user="u-2", permissions="agents:create")
    assert (
        _post(invoke, editor, "/agents", {"ownerScope": "tenant", "displayName": "R"})["statusCode"]
        == 403
    )
    # A tenant *:* never grants platform work.
    tenant_admin = claims(tenant="t-1", user="u-1", permissions="*:*")
    assert (
        _post(invoke, tenant_admin, "/agents", {"ownerScope": "tenant", "displayName": "R"})[
            "statusCode"
        ]
        == 201
    )
    platform = _post(
        invoke,
        tenant_admin,
        "/agents",
        {"ownerScope": "platform", "displayName": "P"},
        key="key-00000009",
    )
    assert platform["statusCode"] == 403


def test_a_system_managed_agent_is_refused_to_every_caller_BR2_7(invoke, agents_backend, claims):
    from domain.models import FabricAgent, FabricAgentStatus
    from infra.fabric_repositories import AgentRegistryRepository

    AgentRegistryRepository(agents_backend.name, tenant_id="platform").put_agent(
        FabricAgent(
            agent_id="agent_interface",
            owner_scope="platform",
            owner_tenant_id="platform",
            display_name="Media Lake assistant",
            status=FabricAgentStatus.ACTIVE,
            default_version="1",
            system_managed=True,
        )
    )
    operator = claims(tenant="t-1", user="u-1", permissions="platform.agents:manage,agents:manage")
    # Every tenant sees the platform agent.
    listed = invoke("GET", "/agents", claims=claims(tenant="t-1", user="u-3"))["body"]["data"][
        "items"
    ]
    assert [(a["id"], a["systemManaged"]) for a in listed] == [("agent_interface", True)]
    assert (
        invoke("PATCH", "/agents/agent_interface", claims=operator, body={"displayName": "x"})[
            "statusCode"
        ]
        == 403
    )
    assert invoke("DELETE", "/agents/agent_interface", claims=operator)["statusCode"] == 403
    assert (
        _post(invoke, operator, "/agents/agent_interface/versions", _VERSION)["statusCode"] == 403
    )


def test_another_tenants_agent_is_not_found_BR1_3(invoke, agents_backend, claims):
    other = claims(tenant="t-2", user="u-9", permissions=ADMIN)
    agent_id = _post(invoke, other, "/agents", {"ownerScope": "tenant", "displayName": "Theirs"})[
        "body"
    ]["data"]["id"]
    mine = claims(tenant="t-1", user="u-1", permissions=ADMIN)
    assert invoke("GET", f"/agents/{agent_id}", claims=mine)["statusCode"] == 404
    assert (
        invoke("PATCH", f"/agents/{agent_id}", claims=mine, body={"displayName": "x"})["statusCode"]
        == 404
    )
    assert invoke("GET", "/agents", claims=mine)["body"]["data"]["items"] == []


def test_post_needs_an_idempotency_key_and_replays_BR17(invoke, agents_backend, claims):
    admin = claims(tenant="t-1", user="u-1", permissions=ADMIN)
    body = {"ownerScope": "tenant", "displayName": "Reviewer"}
    missing = invoke("POST", "/agents", claims=admin, body=body)
    assert missing["statusCode"] == 400
    assert missing["body"]["error"]["code"] == "VALIDATION_ERROR"

    first = _post(invoke, admin, "/agents", body, key="same-key-123")
    again = _post(invoke, admin, "/agents", body, key="same-key-123")
    assert first["body"]["data"]["id"] == again["body"]["data"]["id"]
    assert len(invoke("GET", "/agents", claims=admin)["body"]["data"]["items"]) == 1

    changed = _post(invoke, admin, "/agents", {**body, "displayName": "Other"}, key="same-key-123")
    assert changed["statusCode"] == 409
    assert changed["body"]["error"]["code"] == "IDEMPOTENCY_MISMATCH"


def test_chat_capabilities_read_the_registry_agent(invoke, agents_backend, claims):
    """The kept chat-capabilities route finds Fabric agents, platform ones included."""
    from domain.models import FabricAgent, FabricAgentStatus
    from infra.fabric_repositories import AgentRegistryRepository

    AgentRegistryRepository(agents_backend.name, tenant_id="platform").put_agent(
        FabricAgent(
            agent_id="agent_interface",
            owner_scope="platform",
            owner_tenant_id="platform",
            display_name="Media Lake assistant",
            status=FabricAgentStatus.ACTIVE,
            system_managed=True,
        )
    )
    user = claims(tenant="t-1", user="u-1")
    resp = invoke("GET", "/agents/agent_interface/chat-capabilities", claims=user)
    assert resp["statusCode"] == 200, resp["body"]
    assert invoke("GET", "/agents/agent_none/chat-capabilities", claims=user)["statusCode"] == 404


def test_publish_copies_a_referenced_prompt_BR4_4(invoke, agents_backend, claims, monkeypatch):
    """The agents API promptRefs: the copy comes from the projection and the prompts read."""
    import infra.prompts_client as pc
    from domain.prompt_projection import apply_event
    from infra.fabric_repositories import PromptTemplateRefRepository

    digest = "sha256:" + "d" * 64
    apply_event(
        PromptTemplateRefRepository(agents_backend.name),
        {
            "detail-type": "PromptVersionPublished",
            "source": "media-lake.prompts",
            "detail": {
                "tenant_id": "t-1",
                "event_id": "e1",
                "prompt_id": "pr-1",
                "version": 2,
                "name": "Clip summary",
                "content_digest": digest,
            },
        },
    )
    monkeypatch.setattr(
        pc.PromptsClient,
        "read_version",
        lambda self, **kw: {
            "segments": [{"role": "system", "templateBody": "Hi"}],
            "contentDigest": digest,
        },
    )
    _model(agents_backend)
    admin = claims(tenant="t-1", user="u-1", permissions=ADMIN)
    agent_id = _post(invoke, admin, "/agents", {"ownerScope": "tenant", "displayName": "R"})[
        "body"
    ]["data"]["id"]
    body = {**_VERSION, "promptRefs": [{"promptId": "pr-1", "version": 2}]}
    published = _post(invoke, admin, f"/agents/{agent_id}/versions", body, key="key-00000009")
    assert published["statusCode"] == 201, published["body"]
    from infra.fabric_repositories import AgentRegistryRepository

    stored = AgentRegistryRepository(agents_backend.name, tenant_id="t-1").get_version(
        agent_id, "1"
    )
    assert [(s["prompt_id"], s["content_digest"]) for s in stored.prompt_snapshots] == [
        ("pr-1", digest)
    ]

    stale = {**_VERSION, "promptRefs": [{"promptId": "pr-1", "version": 1}]}
    refused = _post(invoke, admin, f"/agents/{agent_id}/versions", stale, key="key-00000010")
    assert refused["statusCode"] == 422


def test_versions_list_newest_first_with_semver_versions(invoke, agents_backend, claims):
    """A semver version (written by a template package) used to make the list a 400."""
    _model(agents_backend)
    admin = claims(tenant="t-1", user="u-1", permissions=ADMIN)
    agent_id = _post(invoke, admin, "/agents", {"ownerScope": "tenant", "displayName": "Packaged"})[
        "body"
    ]["data"]["id"]
    published = _post(invoke, admin, f"/agents/{agent_id}/versions", _VERSION, key="key-00000002")
    assert published["statusCode"] == 201, published["body"]

    stored = [
        item for item in agents_backend.scan()["Items"] if item["SK"].endswith(f"{agent_id}#VER#1")
    ]
    assert len(stored) == 1
    for label in ("2.0.0", "10.0.0"):
        agents_backend.put_item(
            Item={**stored[0], "SK": stored[0]["SK"][: -len("1")] + label, "version": label}
        )

    listed = invoke("GET", f"/agents/{agent_id}/versions", claims=admin)
    assert listed["statusCode"] == 200, listed["body"]
    assert [v["version"] for v in listed["body"]["data"]["items"]] == ["10.0.0", "2.0.0", "1"]
