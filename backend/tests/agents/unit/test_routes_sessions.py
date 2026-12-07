"""The phase-1 chat routes on SessionService, checked against the agents API.

Driven through the real handler against the moto agents table. Every route
acts on the caller's own chats: another user's, another tenant's and an
unknown id all answer 404.
"""

from __future__ import annotations

from c1_schemas import validate
from fabric_seed import seed_startable_agent


def _seed_session_with_message(table, *, session_id, tenant_id, user_id, agent_id="agent-1"):
    from domain.models import FabricMessage, FabricSession
    from infra.fabric_repositories import MessageRepository, SessionRepository

    SessionRepository(table.name).put(
        FabricSession(
            session_id=session_id,
            tenant_id=tenant_id,
            user_id=user_id,
            agent_id=agent_id,
            title="Chat",
            created_at="2026-01-01T00:00:00Z",
            updated_at="2026-01-01T00:00:00Z",
        )
    )
    MessageRepository(table.name).for_tenant(tenant_id).append(
        FabricMessage(
            session_id=session_id,
            sequence=0,
            role="user",
            parts=[{"type": "text", "text": "hello"}],
            created_at="2026-01-01T00:00:01Z",
        )
    )


_SID = "sess_" + "a" * 32


# ------------------------------------------------------------------ sessions


def test_session_crud_c1(invoke, agents_backend, claims):
    owner = claims(tenant="t-1", user="u-1")

    created = invoke(
        "POST", "/agents/sessions", claims=owner, body={"agentId": "agent-1", "title": "First"}
    )
    assert created["statusCode"] == 201
    session = created["body"]["data"]
    validate("Session", session)
    assert session["title"] == "First" and session["status"] == "active"
    sid = session["id"]
    # Today's readers use sessionId (ISPEC keeps the shape in this change).
    assert session["sessionId"] == sid
    assert len(sid) >= 33  # also the AgentCore runtime session id

    listed = invoke("GET", "/agents/sessions", claims=owner)
    assert listed["statusCode"] == 200
    assert [s["id"] for s in listed["body"]["data"]["items"]] == [sid]
    for item in listed["body"]["data"]["items"]:
        validate("Session", item)

    renamed = invoke("PATCH", f"/agents/sessions/{sid}", claims=owner, body={"title": "Renamed"})
    assert renamed["statusCode"] == 200
    validate("Session", renamed["body"]["data"])
    assert renamed["body"]["data"]["title"] == "Renamed"

    archived = invoke("PATCH", f"/agents/sessions/{sid}", claims=owner, body={"status": "archived"})
    assert archived["body"]["data"]["status"] == "archived"

    got = invoke("GET", f"/agents/sessions/{sid}", claims=owner)
    assert got["statusCode"] == 200 and got["body"]["data"]["title"] == "Renamed"

    assert invoke("DELETE", f"/agents/sessions/{sid}", claims=owner)["statusCode"] == 204
    assert invoke("GET", f"/agents/sessions/{sid}", claims=owner)["statusCode"] == 404


def test_sessions_are_the_callers_own(invoke, agents_backend, claims):
    invoke(
        "POST",
        "/agents/sessions",
        claims=claims(tenant="t-1", user="u-1"),
        body={"agentId": "agent-1", "sessionId": _SID},
    )

    other_user = claims(tenant="t-1", user="u-2")
    assert invoke("GET", "/agents/sessions", claims=other_user)["body"]["data"]["items"] == []
    for method, body in (("GET", None), ("PATCH", {"title": "x"}), ("DELETE", None)):
        resp = invoke(method, f"/agents/sessions/{_SID}", claims=other_user, body=body)
        assert resp["statusCode"] == 404, method
    other_tenant = claims(tenant="t-2", user="u-1")
    assert invoke("GET", f"/agents/sessions/{_SID}", claims=other_tenant)["statusCode"] == 404


def test_a_retried_create_answers_the_same_chat(invoke, agents_backend, claims):
    owner = claims(tenant="t-1", user="u-1")
    body = {"agentId": "agent-1", "sessionId": _SID}
    first = invoke("POST", "/agents/sessions", claims=owner, body=body)["body"]["data"]
    second = invoke("POST", "/agents/sessions", claims=owner, body=body)["body"]["data"]
    assert first["id"] == second["id"] == _SID
    # Another user cannot take the id over.
    taken = invoke("POST", "/agents/sessions", claims=claims(tenant="t-1", user="u-2"), body=body)
    assert taken["statusCode"] == 404


# ------------------------------------------------------------------ messages


def test_messages_from_parts(invoke, agents_backend, claims):
    _seed_session_with_message(agents_backend, session_id="sess-1", tenant_id="t-1", user_id="u-1")
    resp = invoke(
        "GET", "/agents/sessions/sess-1/messages", claims=claims(tenant="t-1", user="u-1")
    )
    assert resp["statusCode"] == 200
    items = resp["body"]["data"]["items"]
    assert len(items) == 1
    message = items[0]
    assert (message["sequence"], message["role"]) == (0, "user")
    assert message["parts"] == [{"type": "text", "text": "hello"}]
    assert "createdAt" in message


def test_messages_cross_tenant_404(invoke, agents_backend, claims):
    _seed_session_with_message(agents_backend, session_id="sess-2", tenant_id="t-2", user_id="u-9")
    resp = invoke(
        "GET", "/agents/sessions/sess-2/messages", claims=claims(tenant="t-1", user="u-1")
    )
    assert resp["statusCode"] == 404


# ------------------------------------------------------- options and models


def test_chat_options(invoke, agents_backend, claims):
    seed_startable_agent(agents_backend)
    _seed_session_with_message(agents_backend, session_id="sess-1", tenant_id="t-1", user_id="u-1")

    resp = invoke("GET", "/agents/sessions/sess-1/options", claims=claims(tenant="t-1", user="u-1"))
    assert resp["statusCode"] == 200
    options = resp["body"]["data"]
    validate("ChatOptions", options)
    assert options["defaultModelProfileId"] == "mp-1"
    assert options["userDefaultModelProfileId"] is None
    assert [m["modelProfileId"] for m in options["models"]] == ["mp-1"]
    assert options["servers"] == []


def test_default_model(invoke, agents_backend, claims):
    """A model choice applies from the next turn and can be saved."""
    seed_startable_agent(agents_backend)
    _seed_session_with_message(agents_backend, session_id="sess-1", tenant_id="t-1", user_id="u-1")
    owner = claims(tenant="t-1", user="u-1")

    resp = invoke(
        "PUT",
        "/agents/sessions/sess-1/model",
        claims=owner,
        body={"modelProfileId": "mp-1", "saveAsDefault": True},
    )
    assert resp["statusCode"] == 200
    validate("Session", resp["body"]["data"])
    assert resp["body"]["data"]["selectedModelProfileId"] == "mp-1"

    options = invoke("GET", "/agents/sessions/sess-1/options", claims=owner)["body"]["data"]
    assert options["userDefaultModelProfileId"] == "mp-1"

    defaults = invoke("GET", "/agents/model-defaults", claims=owner)
    assert defaults["statusCode"] == 200
    items = defaults["body"]["data"]["items"]
    assert [(d["agentId"], d["modelProfileId"]) for d in items] == [("agent-1", "mp-1")]
    for item in items:
        validate("ModelDefault", item)

    assert invoke("DELETE", "/agents/model-defaults/agent-1", claims=owner)["statusCode"] == 204
    assert invoke("GET", "/agents/model-defaults", claims=owner)["body"]["data"]["items"] == []
    # Clearing again is still 204.
    assert invoke("DELETE", "/agents/model-defaults/agent-1", claims=owner)["statusCode"] == 204


def test_a_model_the_agent_does_not_allow_is_refused(invoke, agents_backend, claims):
    seed_startable_agent(agents_backend)
    _seed_session_with_message(agents_backend, session_id="sess-1", tenant_id="t-1", user_id="u-1")
    resp = invoke(
        "PUT",
        "/agents/sessions/sess-1/model",
        claims=claims(tenant="t-1", user="u-1"),
        body={"modelProfileId": "not-a-profile"},
    )
    assert resp["statusCode"] == 422
    assert resp["body"]["error"]["code"] == "MODEL_NOT_ALLOWED"


def test_saved_defaults_are_the_callers_own(invoke, agents_backend, claims):
    seed_startable_agent(agents_backend)
    _seed_session_with_message(agents_backend, session_id="sess-1", tenant_id="t-1", user_id="u-1")
    invoke(
        "PUT",
        "/agents/sessions/sess-1/model",
        claims=claims(tenant="t-1", user="u-1"),
        body={"modelProfileId": "mp-1", "saveAsDefault": True},
    )
    other = invoke("GET", "/agents/model-defaults", claims=claims(tenant="t-1", user="u-2"))
    assert other["body"]["data"]["items"] == []


def test_chat_options_list_the_servers_BR6_9(invoke, agents_backend, claims):
    """A15: a direct tool's seeded server is listed, switched on."""
    from shared_utilities.tenant_keys import registry_keys

    seed_startable_agent(agents_backend)
    _seed_session_with_message(agents_backend, session_id="sess-1", tenant_id="t-1", user_id="u-1")
    from infra.fabric_repositories import AgentRegistryRepository

    repo = AgentRegistryRepository(agents_backend.name, tenant_id="t-1")
    agent = next(a for a in repo.list_agents() if a.default_version)
    version = repo.get_version(agent.agent_id, agent.default_version)
    tool_id = (version.direct_tool_ids or ["medialake-api___search_assets"])[0]
    if not version.direct_tool_ids:
        repo.put_version(version.model_copy(update={"direct_tool_ids": [tool_id]}))
    agents_backend.put_item(
        Item={
            "PK": registry_keys("platform", "tools", tool_id)[0],
            "SK": tool_id,
            "record_type": "fabric_tool",
            "tool_id": tool_id,
            "server_id": "medialake-api",
            "gateway_tool_name": tool_id,
            "source_name": "search_assets",
            "effect_class": "read",
        }
    )
    resp = invoke("GET", "/agents/sessions/sess-1/options", claims=claims(tenant="t-1", user="u-1"))
    assert resp["statusCode"] == 200, resp["body"]
    options = resp["body"]["data"]
    validate("ChatOptions", options)
    (server,) = options["servers"]
    assert (server["serverId"], server["enabled"], server["availability"]["status"]) == (
        "medialake-api",
        True,
        "available",
    )
    assert [t["toolId"] for t in server["tools"]] == [tool_id]
