"""GatewayClientStrategy (tests first; gateway delegated calls).

A gateway's Media Lake target calls with an OAuth token AgentCore Identity
attached. The strategy recognises the gateway client by client id, binds the
call to the run X-ML-Run-Id names through the lookup, and resolves the
actor's permissions live, intersected with the gateway ceiling and
the run's cap. A lookup miss or a DynamoDB fault is a dependency error (503 with
Retry-After at API Gateway); a closed, expired or mismatched run is 401.
"""

from __future__ import annotations

import asyncio

import pytest

from models import AuthStrategy, InvalidTokenError, PrincipalType  # noqa: E402
from strategies.gateway_client_strategy import (  # noqa: E402
    GATEWAY_CEILING,
    DependencyError,
    GatewayClientStrategy,
)

GW_CLIENT = "gwclient123"
MACHINE = "machine456"
RUN = "run_abcdefgh12345678"
NOW = 1_800_000_000


def _projection(**over):
    base = {
        "PK": f"TENANT#t-1#RUN#{RUN}",
        "tenant_id": "t-1",
        "actor": {"type": "user", "id": "u-1"},
        "run_kind": "chat",
        "status": "running",
        "cap": {"permissions": None, "source": "none"},
        "teams": {"team_ids": ["team-a"], "source": "token-claim"},
        "expires_at": "2027-02-01T00:00:00Z",
    }
    base.update(over)
    return base


class Ports:
    def __init__(self, projection=None, rows=None, lookup_error=None, read_error=None):
        self.projection = projection
        self.rows = rows if rows is not None else []
        self.lookup_error = lookup_error
        self.read_error = read_error
        self.reads = []
        self.cognito_calls = 0

    def lookup(self, run_id):
        if self.lookup_error:
            raise self.lookup_error
        return self.projection

    def read(self, keys):
        self.reads.append(list(keys))
        if self.read_error:
            raise self.read_error
        return self.rows


def _strategy(ports, *, claims=None):
    token_claims = claims or {
        "client_id": GW_CLIENT,
        "token_use": "access",
        "scope": "m2-dev-agents/gateway",
    }
    return GatewayClientStrategy(
        clients={GW_CLIENT: "agents-gateway"},
        lookup=ports.lookup,
        read=ports.read,
        verify=lambda token: dict(token_claims),
        peek=lambda token: dict(token_claims),
        now=lambda: NOW,
    )


def _headers(run=RUN):
    h = {"authorization": "Bearer tok"}
    if run is not None:
        h["x-ml-run-id"] = run
    return h


def _rows(user_perms, team_perms=(), status="active"):
    return [
        {"PK": "TENANT#t-1", "SK": "CONFIG", "status": status},
        {
            "PK": "TENANT#t-1#USER#u-1",
            "SK": "RESOLVED_PERMISSIONS",
            "permissions": list(user_perms),
        },
        {
            "PK": "TENANT#t-1#TEAM#team-a",
            "SK": "RESOLVED_PERMISSIONS",
            "permissions": list(team_perms),
        },
    ]


def _auth(strategy, headers=None):
    return asyncio.run(strategy.authenticate(headers if headers is not None else _headers()))


def test_recognises_gateway_and_machine_clients():
    ports = Ports(projection=_projection(), rows=_rows(["assets:read"]))
    assert _strategy(ports).can_handle(_headers())
    other = _strategy(ports, claims={"client_id": "browser-client", "token_use": "access"})
    assert not other.can_handle(_headers())
    assert not _strategy(ports).can_handle({"authorization": "AWS4-HMAC-SHA256 Credential=x"})
    assert len(GATEWAY_CEILING) == 30 and "agents:invoke" in GATEWAY_CEILING
    assert {
        "prompts:publish",
        "pipelines.executions:list",
        "pipelines:read_logs",
    } <= GATEWAY_CEILING
    assert "collections.items:remove" in GATEWAY_CEILING
    assert not {
        p
        for p in GATEWAY_CEILING
        if p.startswith(("collections.grants", "collections.rules", "collection-types"))
    }
    assert {"collections:update", "collections:delete", "collections:admin"}.isdisjoint(
        GATEWAY_CEILING
    )
    principal = _auth(_strategy(ports))
    assert principal.auth_strategy is AuthStrategy.GATEWAY
    assert principal.principal_type is PrincipalType.SERVICE
    assert principal.principal_id == "agents-gateway"
    assert principal.tenant_id == "t-1"
    assert principal.metadata["on_behalf_of"] == {"user_id": "u-1"}
    assert principal.metadata["run_id"] == RUN
    assert principal.metadata["acting_service"] == "agents-gateway"
    assert principal.teams == ["team-a"]


def test_lookup_miss_503_retry_after():
    with pytest.raises(DependencyError):
        _auth(_strategy(Ports(projection=None)))
    with pytest.raises(DependencyError):
        _auth(_strategy(Ports(lookup_error=RuntimeError("throttled"))))
    with pytest.raises(DependencyError):
        _auth(_strategy(Ports(projection=_projection(), read_error=RuntimeError("throttled"))))
    # The dependency error is not a caller fault: never InvalidTokenError.
    assert not issubclass(DependencyError, InvalidTokenError)


@pytest.mark.parametrize(
    "projection",
    [
        _projection(status="completed"),
        _projection(status="cancelled"),
        _projection(expires_at="2020-01-01T00:00:00Z"),
        _projection(PK=f"TENANT#t-2#RUN#{RUN}"),
    ],
)
def test_closed_run_401(projection):
    with pytest.raises(InvalidTokenError):
        _auth(_strategy(Ports(projection=projection, rows=_rows(["assets:read"]))))


def test_other_tenant_401():
    claims = {"client_id": GW_CLIENT, "token_use": "access", "custom:tenant_id": "t-2"}
    with pytest.raises(InvalidTokenError):
        _auth(_strategy(Ports(projection=_projection(), rows=_rows([])), claims=claims))
    # No run header: nothing to bind, a caller fault.
    with pytest.raises(InvalidTokenError):
        _auth(_strategy(Ports(projection=_projection())), _headers(run=None))
    # An id token, or a wrong client, is refused.
    with pytest.raises(InvalidTokenError):
        _auth(
            _strategy(
                Ports(projection=_projection()), claims={"client_id": GW_CLIENT, "token_use": "id"}
            )
        )


def test_resolves_c12_from_dynamodb_only():
    ports = Ports(
        projection=_projection(
            cap={"permissions": ["assets:read", "search:read"], "source": "agent"}
        ),
        rows=_rows(
            ["assets:read", "assets:delete", "collections:read"], team_perms=["search:read"]
        ),
    )
    principal = _auth(_strategy(ports))
    # ceiling ∩ resolved (user ∪ teams) ∩ cap
    assert sorted(principal.permissions) == ["assets:read", "search:read"]
    keys = ports.reads[0]
    assert ("TENANT#t-1", "CONFIG") in keys
    assert ("TENANT#t-1#USER#u-1", "RESOLVED_PERMISSIONS") in keys
    assert ("TENANT#t-1#TEAM#team-a", "RESOLVED_PERMISSIONS") in keys
    # A null cap adds no narrowing; a suspended tenant has none.
    ports = Ports(
        projection=_projection(), rows=_rows(["assets:read", "agents:invoke", "assets:delete"])
    )
    assert sorted(_auth(_strategy(ports)).permissions) == ["agents:invoke", "assets:read"]
    ports = Ports(projection=_projection(), rows=_rows(["assets:read"], status="suspended"))
    assert _auth(_strategy(ports)).permissions == []


def test_a_pipeline_actor_is_the_ceiling_and_the_cap():
    projection = _projection(
        actor={"type": "pipeline", "id": "pipe-1"},
        run_kind="task",
        teams={"team_ids": [], "source": "none"},
        cap={"permissions": ["assets:read", "assets:update"], "source": "agent-task"},
    )
    ports = Ports(
        projection=projection, rows=[{"PK": "TENANT#t-1", "SK": "CONFIG", "status": "active"}]
    )
    principal = _auth(_strategy(ports))
    assert sorted(principal.permissions) == ["assets:read", "assets:update"]
    assert principal.metadata["on_behalf_of"] is None
    assert all("USER#" not in pk for pk, _ in ports.reads[0])


# ------------------------------------------------------------------ the handler (wiring)


def _event(run=RUN):
    headers = {"Authorization": "Bearer tok"}
    if run:
        headers["X-ML-Run-Id"] = run
    return {
        "type": "REQUEST",
        "methodArn": "arn:aws:execute-api:us-east-1:123456789012:api/v1/POST/agents/delegations",
        "headers": headers,
        "requestContext": {"identity": {"sourceIp": "1.2.3.4"}, "requestId": "r-1"},
    }


class _Context:
    function_name = "authorizer"
    memory_limit_in_mb = 256
    invoked_function_arn = "arn:aws:lambda:us-east-1:1:function:authorizer"
    aws_request_id = "req-1"


def _install(monkeypatch, strategy):
    import handler

    monkeypatch.setattr(
        handler, "STRATEGIES", [strategy, *handler.STRATEGIES[1:]] if False else [strategy]
    )
    monkeypatch.setattr(handler, "ENABLE_AVP_AUTHORIZATION", False)
    return handler


def test_the_handler_lets_a_dependency_error_escape(monkeypatch):
    """A miss is 503 at API Gateway (AUTHORIZER_FAILURE), never 401."""
    handler = _install(monkeypatch, _strategy(Ports(projection=None)))
    with pytest.raises(Exception) as raised:
        handler.handler(_event(), _Context())
    assert str(raised.value) != "Unauthorized"


def test_the_context_carries_the_run_and_the_acting_service(monkeypatch):
    ports = Ports(projection=_projection(), rows=_rows(["agents:invoke"]))
    handler = _install(monkeypatch, _strategy(ports))
    out = handler.handler(_event(), _Context())
    assert out["policyDocument"]["Statement"][0]["Effect"] == "Allow"
    ctx = out["context"]
    assert (ctx["runId"], ctx["actingService"], ctx["userId"], ctx["tenantId"]) == (
        RUN,
        "agents-gateway",
        "u-1",
        "t-1",
    )
    assert ctx["permissions"] == "agents:invoke"


def test_wildcard_grants_cover_the_ceiling():
    """Live: an admin's resolved row holds "*:*"; exact-string matching
    gave the gateway call no permissions and every tool call was refused."""
    ports = Ports(projection=_projection(), rows=_rows(["*:*"]))
    assert sorted(_auth(_strategy(ports)).permissions) == sorted(GATEWAY_CEILING)
    ports = Ports(projection=_projection(), rows=_rows(["assets:*", "pipelines:read"]))
    # assets:create is in the ceiling for save_generated_media.
    assert sorted(_auth(_strategy(ports)).permissions) == [
        "assets:create",
        "assets:read",
        "assets:update",
        "pipelines:read",
    ]
    capped = Ports(
        projection=_projection(cap={"permissions": ["assets:*"], "source": "agent"}),
        rows=_rows(["*:*"]),
    )
    assert sorted(_auth(_strategy(capped)).permissions) == [
        "assets:create",
        "assets:read",
        "assets:update",
    ]


def test_a_delegated_call_carries_templates_list_only_when_the_user_has_it():
    """Live: search_pipeline_templates (GET /templates/resources) answered 403
    TEMPLATE-003 "missing required permission: templates:list" for a user who
    holds it, because the catalog listing handlers check templates:list and the
    ceiling held only templates:read."""
    ports = Ports(projection=_projection(), rows=_rows(["templates:list", "templates:read"]))
    assert sorted(_auth(_strategy(ports)).permissions) == ["templates:list", "templates:read"]
    ports = Ports(projection=_projection(), rows=_rows(["templates:read"]))
    assert sorted(_auth(_strategy(ports)).permissions) == ["templates:read"]


def test_names_the_runs_agent_for_attribution():
    """The owner of a write reads the agent off the context."""
    from policy_generator import PolicyGenerator  # noqa: F401  (context shape below)

    ports = Ports(
        projection=_projection(agent_id="agent_x", agent_version="3", session_id="sess-1"),
        rows=_rows(["assets:read"]),
    )
    principal = _auth(_strategy(ports))
    assert principal.metadata["agent_id"] == "agent_x"
    assert principal.metadata["agent_version"] == "3"
    assert principal.metadata["agent_session_id"] == "sess-1"
    assert principal.metadata["run_kind"] == "chat"


def test_an_external_clients_run_names_no_agent():
    ports = Ports(projection=_projection(run_kind="external"), rows=_rows(["assets:read"]))
    principal = _auth(_strategy(ports))
    assert principal.metadata["agent_id"] == ""
    assert principal.metadata["run_kind"] == "external"


def test_the_default_lookup_reads_the_run_row_for_its_agent(monkeypatch):
    """GSI3's projection carries no agent: one GetItem on the run row adds it."""
    from strategies import gateway_client_strategy as gcs

    calls = []

    class Table:
        def query(self, **kw):
            calls.append("query")
            return {"Items": [_projection()]}

        def get_item(self, **kw):
            calls.append(("get", kw["Key"]["PK"], kw["Key"]["SK"]))
            return {"Item": {"agent_id": "agent_x", "agent_version": "3", "session_id": "s"}}

    class Db:
        def Table(self, name):  # noqa: N802
            return Table()

    monkeypatch.setattr(gcs, "_dynamodb", lambda: Db())
    found = gcs._default_lookup(RUN)
    assert calls == ["query", ("get", f"TENANT#t-1#RUN#{RUN}", "META")]
    assert (found["agent_id"], found["agent_version"], found["session_id"]) == ("agent_x", "3", "s")


def test_the_gateway_path_logs_its_run_tenant_and_trace():
    """The authorizer's gateway path sets runId, tenantId and
    traceId once the run lookup returns."""
    from strategies import gateway_client_strategy as gcs

    ports = Ports(projection=_projection(), rows=_rows(["assets:read"]))
    headers = {**_headers(), "x-amzn-trace-id": "Root=1-abc-def;Sampled=1"}
    _auth(_strategy(ports), headers)
    keys = gcs.logger.get_current_keys()
    assert (keys["runId"], keys["tenantId"], keys["traceId"]) == (RUN, "t-1", "1-abc-def")


def test_the_handler_drops_the_previous_requests_run_keys(monkeypatch):
    from strategies import gateway_client_strategy as gcs

    gcs.logger.append_keys(runId="run-old", tenantId="t-old", traceId="x")
    handler = _install(monkeypatch, _strategy(Ports(projection=None)))
    with pytest.raises(Exception):  # noqa: B017 — the lookup miss is a dependency error
        handler.handler(_event(), _Context())
    assert "runId" not in gcs.logger.get_current_keys()


def test_the_runs_user_is_the_member_whose_role_is_read():
    """The human behind a gateway agent call is a member, so the
    authorizer reads their role for the per-object grant filters. In the Fabric
    that human is the run's user actor (gateway_actor); a pipeline run has none."""
    import handler as authorizer_handler

    ports = Ports(projection=_projection(), rows=_rows(["assets:read"]))
    principal = _auth(_strategy(ports))
    assert principal.metadata["gateway_actor"] is True
    assert authorizer_handler._membership_holder(principal) == "u-1"
    pipeline = Ports(
        projection=_projection(actor={"type": "pipeline", "id": "p-1"}), rows=_rows(["*:*"])
    )
    assert _auth(_strategy(pipeline)).metadata["gateway_actor"] is False


def test_the_runs_user_gets_their_roles_baseline():
    """The membership role is the baseline permission set. Reading only the
    user's direct and team rows resolved 0 permissions for a role-only user;
    the run's user's role is read fresh and its ROLE row joins the union."""
    ports = Ports(
        projection=_projection(teams={"team_ids": [], "source": "token-claim"}),
        rows=[
            {"PK": "TENANT#t-1", "SK": "CONFIG", "status": "active"},
            {
                "PK": "TENANT#t-1#ROLE#editor",
                "SK": "RESOLVED_PERMISSIONS",
                "permissions": ["assets:read", "search:read"],
            },
        ],
    )
    roles = []
    strategy = _strategy(ports)
    strategy._member_role = lambda tenant, user: roles.append((tenant, user)) or "editor"
    principal = _auth(strategy)
    assert roles == [("t-1", "u-1")]
    assert {"assets:read", "search:read"} <= set(principal.permissions)
    assert ("TENANT#t-1#ROLE#editor", "RESOLVED_PERMISSIONS") in ports.reads[0]


def test_every_gateway_tool_needs_a_permission_inside_the_ceiling():
    """A gateway tool whose route needs a permission outside the ceiling is denied on every call.

    The ceiling is intersected with the user's permissions, so a tool can only work when
    its route's permission is in it. Found when adding the run-troubleshooting tools:
    the step and log routes need pipelines.executions:list and pipelines:read_logs.
    """
    import json
    import re
    from pathlib import Path

    from route_permissions import get_required_permission

    repo = Path(__file__).resolve().parents[5]
    spec = json.loads(
        (repo / "extensions/agents/interface-agent/gateway/medialake-openapi.json").read_text()
    )
    outside = []
    for path, ops in spec["paths"].items():
        concrete = re.sub(r"\{[^}]+\}", "x-1", path).lstrip("/")
        for method, op in ops.items():
            if not isinstance(op, dict) or "operationId" not in op:
                continue
            needed = get_required_permission(method.upper(), concrete)
            if needed and needed != "NOT_FOUND" and needed not in GATEWAY_CEILING:
                outside.append(f"{op['operationId']} {method.upper()} {path} needs {needed}")
    assert not outside, outside
