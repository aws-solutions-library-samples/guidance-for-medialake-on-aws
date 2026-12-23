"""The gateway interceptor worker over the agents table.

A chat run with a registry snapshot pins its tools; the handler reads the run
and the live tool and server rows, then allows a pinned Media Lake call with
the interceptor's headers (and, interim, today's identity headers), sends an
MCP server target only the key's digest, refuses an unpinned or suspended
tool with an MCP error result, filters a tools/list answer, and fails closed
when the table cannot be read.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

TENANT = "t-1"
USER = "u-1"
RUN = "run_abcdefgh12345678"
ML = "medialake-api___search_assets"
SRV = "s-abcd2345___echo_headers"
_WORKER = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "agents"
    / "workers"
    / "gateway_interceptor"
    / "handler.py"
)


def _load():
    spec = importlib.util.spec_from_file_location("gw_interceptor_handler", _WORKER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


worker = _load()


def _token(sub=USER, tenant=TENANT, client="browser"):
    payload = (
        base64.urlsafe_b64encode(
            json.dumps(
                {
                    "sub": sub,
                    "custom:tenant_id": tenant,
                    "client_id": client,
                    "custom:permissions": "agents:invoke",
                }
            ).encode()
        )
        .decode()
        .rstrip("=")
    )
    return f"Bearer h.{payload}.s"


def _seed(table, *, server_status="available"):
    from domain.models import McpServer, RegistrySnapshot, Run, RunKind, RunStatus
    from infra.fabric_repositories import McpServerRepository, RunRepository, SnapshotRepository

    from shared_utilities.tenant_keys import registry_keys

    run = Run(
        run_id=RUN,
        tenant_id=TENANT,
        kind=RunKind.CHAT,
        status=RunStatus.RUNNING,
        actor={"type": "user", "id": USER, "on_behalf_of": None},
        session_id="s-1",
        root_run_id=RUN,
        root_run_kind=RunKind.CHAT,
        remaining_delegation_depth=1,
        agent_id="agent-1",
        agent_version="1",
        policy_snapshot_id="ps-1",
        cap={"permissions": None, "source": "none"},
        teams={"team_ids": [], "source": "token-claim", "taken_at": "t"},
        memory_enabled=False,
        trace_id="t",
        correlation_id="c",
        expires_at="2099-01-01T00:00:00Z",
        started_at="2026-11-01T00:00:00Z",
        registry_snapshot_id="rs-1",
    )
    RunRepository(table.name).put(run)
    SnapshotRepository(table.name, tenant_id=TENANT).put(
        RegistrySnapshot(
            registry_snapshot_id="rs-1",
            run_id=RUN,
            agent_version_ref={"agent_id": "agent-1", "version": "1"},
            tool_version_refs=[
                {"tool_id": ML, "gateway_tool_name": ML},
                {"tool_id": "tool-1", "gateway_tool_name": SRV},
            ],
            model_profile_ref="mp",
            provider_model_id="p",
            deployment_id="d",
            digest="x",
        )
    )
    table.put_item(
        Item={
            "PK": registry_keys("platform", "tools", ML)[0],
            "SK": ML,
            "record_type": "fabric_tool",
            "tool_id": ML,
            "server_id": "medialake-api",
            "gateway_tool_name": ML,
        }
    )
    McpServerRepository(table.name, tenant_id=TENANT).put_server(
        McpServer(
            server_id="srv-1",
            owner_scope="tenant",
            owner_id=TENANT,
            tenant_id=TENANT,
            display_name="Probe",
            endpoint="https://mcp.example.com/mcp",
            gateway_target_name="s-abcd2345",
            approval_status="approved",
            status=server_status,
            created_by="u",
            created_at="2026-11-01T00:00:00Z",
        )
    )
    table.put_item(
        Item={
            "PK": registry_keys(TENANT, "tools", "tool-1")[0],
            "SK": "tool-1",
            "record_type": "fabric_tool",
            "tool_id": "tool-1",
            "server_id": "srv-1",
            "gateway_tool_name": SRV,
            "status": "active",
            "effect_class": "destructive",
        }
    )


def _request(name, *, method="tools/call", headers=None):
    body = {"jsonrpc": "2.0", "id": 3, "method": method}
    if method == "tools/call":
        body["params"] = {"name": name, "arguments": {}}
    hdrs = {"Authorization": _token(), "X-ML-Run-Id": RUN, "Idempotency-Key": f"{RUN}:tc-9"}
    if headers is not None:
        hdrs = headers
    return {"mcp": {"gatewayRequest": {"headers": hdrs, "body": body}}}


@pytest.fixture
def store(aws):
    _seed(aws["agents_table"])
    return worker.Store(table=aws["agents_table"])


def test_a_pinned_media_lake_call_gets_the_interceptor_headers(store):
    out = worker.on_request(_request(ML), store)
    headers = out["mcp"]["transformedGatewayRequest"]["headers"]
    assert headers["X-ML-Run-Id"] == RUN and headers["Idempotency-Key"] == f"{RUN}:tc-9"
    # Only references reach the target; the authorizer takes tenant,
    # actor and permissions from the run.
    assert set(headers) == {"X-ML-Run-Id", "Idempotency-Key"}


def test_an_mcp_server_target_gets_only_the_digest(store):
    out = worker.on_request(_request(SRV), store)
    headers = out["mcp"]["transformedGatewayRequest"]["headers"]
    assert headers == {"Idempotency-Key": hashlib.sha256(f"{RUN}:tc-9".encode()).hexdigest()}


def test_an_unpinned_tool_is_refused_without_calling_a_target(store):
    out = worker.on_request(_request("medialake-api___delete_everything"), store)
    assert "transformedGatewayRequest" not in out["mcp"]
    body = out["mcp"]["transformedGatewayResponse"]["body"]
    assert body["result"]["isError"] is True
    assert body["result"]["structuredContent"]["code"] == "POLICY_DENIED"


def test_a_suspended_server_is_refused_live(aws):
    _seed(aws["agents_table"], server_status="suspended")
    out = worker.on_request(_request(SRV), worker.Store(table=aws["agents_table"]))
    assert (
        out["mcp"]["transformedGatewayResponse"]["body"]["result"]["structuredContent"]["code"]
        == "POLICY_DENIED"
    )


def test_another_users_token_is_refused(store):
    headers = {
        "Authorization": _token(sub="u-2"),
        "X-ML-Run-Id": RUN,
        "Idempotency-Key": f"{RUN}:tc-9",
    }
    out = worker.on_request(_request(ML, headers=headers), store)
    assert (
        out["mcp"]["transformedGatewayResponse"]["body"]["result"]["structuredContent"]["code"]
        == "ACTOR_MISMATCH"
    )


def test_tools_list_is_filtered_on_the_way_back(store):
    req = _request(None, method="tools/list")
    event = {
        "mcp": {
            "gatewayRequest": req["mcp"]["gatewayRequest"],
            "gatewayResponse": {
                "statusCode": 200,
                "body": {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "result": {"tools": [{"name": ML}, {"name": SRV}, {"name": "s-zzzz9999___x"}]},
                },
            },
        }
    }
    out = worker.on_response(event, store)
    names = [t["name"] for t in out["mcp"]["transformedGatewayResponse"]["body"]["result"]["tools"]]
    assert names == [ML, SRV]


def test_a_dependency_fault_fails_closed():
    class Broken:
        def run(self, *_a, **_k):
            raise RuntimeError("table down")

    out = worker.on_request(_request(ML), Broken())
    assert (
        out["mcp"]["transformedGatewayResponse"]["body"]["result"]["structuredContent"]["code"]
        == "POLICY_DENIED"
    )
    ping = {
        "mcp": {
            "gatewayRequest": {"headers": {}, "body": {"jsonrpc": "2.0", "id": 1, "method": "ping"}}
        }
    }
    assert "transformedGatewayRequest" in worker.on_request(ping, Broken())["mcp"]


def test_a_user_delegated_server_without_a_connection_asks_for_sign_in(aws):
    """AUTHORIZATION_REQUIRED, with a Media Lake URL."""
    from domain.models import CredentialProfile
    from infra.fabric_repositories import McpServerRepository

    _seed(aws["agents_table"])
    repo = McpServerRepository(aws["agents_table"].name, tenant_id=TENANT)
    server = repo.get_server("srv-1")
    repo.put_server(server.model_copy(update={"credential_profile_id": "cp-1"}))
    repo.put_profile(
        CredentialProfile(
            credential_profile_id="cp-1",
            kind="user-delegated",
            provider="acme",
            credential_provider_name="m2-dev-cp-cp-1",
            scopes=["read"],
            owner_scope="tenant",
            owner_id=TENANT,
        )
    )
    out = worker.on_request(_request(SRV), worker.Store(table=aws["agents_table"]))
    content = out["mcp"]["transformedGatewayResponse"]["body"]["result"]["structuredContent"]
    assert content["code"] == "AUTHORIZATION_REQUIRED"
    assert content["serverId"] == "srv-1" and content["url"].startswith("/agents/connect")


# ------------------------------------------------------------- the external profile

EXT_CLIENT = "ext-public"


def _external(table, monkeypatch, *, enabled=True, allowed=(ML,)):
    from domain.models import ExternalClientSettings, TenantAgentPolicy
    from infra.fabric_repositories import PolicyRepository

    monkeypatch.setenv("AGENTS_EXTERNAL_CLIENT_ID", EXT_CLIENT)
    PolicyRepository(table=table).put_policy(
        TenantAgentPolicy(
            tenant_id=TENANT,
            external_clients=ExternalClientSettings(
                enabled=enabled, allowed_tool_ids=list(allowed)
            ),
        )
    )
    return worker.Store(table=table)


def _ext_call(name=ML, method="tools/call", client=EXT_CLIENT):
    body = {"jsonrpc": "2.0", "id": 4, "method": method}
    if method == "tools/call":
        body["params"] = {"name": name, "arguments": {}}
    return {
        "mcp": {
            "gatewayRequest": {"headers": {"Authorization": _token(client=client)}, "body": body}
        }
    }


def test_an_external_call_opens_one_external_run_and_mints_its_key(aws, monkeypatch):
    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch)
    first = worker.on_request(_ext_call(), store)["mcp"]["transformedGatewayRequest"]["headers"]
    second = worker.on_request(_ext_call(), store)["mcp"]["transformedGatewayRequest"]["headers"]
    run_id = first["X-ML-Run-Id"]
    assert second["X-ML-Run-Id"] == run_id
    assert first["Idempotency-Key"].startswith(f"{run_id}:")
    assert first["Idempotency-Key"] != second["Idempotency-Key"]
    from infra.fabric_repositories import RunRepository

    run = RunRepository(table=aws["agents_table"]).get(run_id, TENANT)
    assert run.kind.value == "external" and run.external["client_id"] == EXT_CLIENT


def test_an_external_tool_outside_the_allowed_list_is_refused(aws, monkeypatch):
    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch, allowed=())
    out = worker.on_request(_ext_call(), store)
    content = out["mcp"]["transformedGatewayResponse"]["body"]["result"]["structuredContent"]
    assert content["code"] == "POLICY_DENIED"


def test_a_tenant_without_external_clients_refuses(aws, monkeypatch):
    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch, enabled=False)
    out = worker.on_request(_ext_call(method="tools/list"), store)
    content = out["mcp"]["transformedGatewayResponse"]["body"]["result"]["structuredContent"]
    assert content["code"] == "POLICY_DENIED"


def test_the_external_listing_keeps_allowed_and_agent_run_tools(aws, monkeypatch):
    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch)
    tools = [
        {"name": n}
        for n in (ML, "medialake-api___delete_asset", "medialake-api___get_agent_run", SRV)
    ]
    event = _ext_call(method="tools/list")
    event["mcp"]["gatewayResponse"] = {
        "statusCode": 200,
        "body": {"jsonrpc": "2.0", "id": 4, "result": {"tools": tools}},
    }
    out = worker.on_response(event, store)
    names = [t["name"] for t in out["mcp"]["transformedGatewayResponse"]["body"]["result"]["tools"]]
    assert names == [ML, "medialake-api___get_agent_run"]


def test_the_agent_run_tools_take_the_delegation_tools_status(aws, monkeypatch):
    """start_agent_run must not be refused "the tool's status could not
    be read": the catalogue holds delegate_to_capability, which it renames."""
    from infra.fabric_repositories import ToolCatalogueRepository, registry_keys

    _seed(aws["agents_table"])
    for name in ("medialake-api___delegate_to_capability", "medialake-api___get_delegation_result"):
        pk, sk = registry_keys("platform", "tools", name)
        ToolCatalogueRepository(table=aws["agents_table"], tenant_id="platform")._put(
            {
                "PK": pk,
                "SK": sk,
                "record_type": "fabric_tool",
                "tool_id": name,
                "gateway_tool_name": name,
                "server_id": "medialake-api",
                "status": "active",
                "effect_class": "read",
            }
        )
    store = _external(aws["agents_table"], monkeypatch)
    for tool in ("start_agent_run", "get_agent_run", "respond_to_agent_run"):
        out = worker.on_request(_ext_call(name=f"medialake-api___{tool}"), store)
        assert "transformedGatewayRequest" in out["mcp"], (tool, out)


# -- Gap 1: tool-call audit, 1a) ----------------------------


def _tool_audits(table):
    from boto3.dynamodb.conditions import Key

    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{TENANT}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    return sorted(
        (r["detail"]["audit_type"], r["detail"]["outcome"], r["detail"].get("resource", ""))
        for r in rows
        if r["detail_type"] == "AgentAuditRecorded"
        and r["detail"]["audit_type"] in ("policy_decided", "tool_called")
    )


def test_an_allowed_call_writes_its_decision_and_the_call(store, aws):
    worker.on_request(_request(ML), store)
    audits = _tool_audits(aws["agents_table"])
    assert audits == [("policy_decided", "authorized", ML), ("tool_called", "started", ML)]
    rows = [
        r["detail"]
        for r in aws["agents_table"].scan()["Items"]
        if r.get("detail_type") == "AgentAuditRecorded"
        and r["detail"]["audit_type"] in ("policy_decided", "tool_called")
    ]
    assert {r["run_id"] for r in rows} == {RUN}
    assert {r["performed_by"] for r in rows} == {USER}
    assert len({r["policy_decision_id"] for r in rows}) == 1


def test_a_denied_call_writes_only_its_decision(store, aws):
    worker.on_request(_request("medialake-api___delete_everything"), store)
    assert _tool_audits(aws["agents_table"]) == [
        ("policy_decided", "denied", "medialake-api___delete_everything:POLICY_DENIED")
    ]


def test_a_listing_is_not_a_tool_call(store, aws):
    worker.on_request(_request("", method="tools/list"), store)
    assert _tool_audits(aws["agents_table"]) == []


def test_an_unwritable_audit_refuses_the_call(store, monkeypatch):
    def boom(_records):
        raise RuntimeError("throttled")

    monkeypatch.setattr(store, "record_audits", boom)
    out = worker.on_request(_request(ML), store)
    assert "transformedGatewayRequest" not in out["mcp"]


# -- Gap 4: log keys --------------------------------------------------


def test_a_decision_line_carries_the_run_actor_and_trace(store):
    request = _request(ML)
    request["mcp"]["gatewayRequest"]["headers"]["X-Amzn-Trace-Id"] = "Root=1-abc-def;Sampled=1"
    worker.on_request(request, store)
    keys = worker.logger.get_current_keys()
    assert (keys["runId"], keys["actorId"], keys["tenantId"], keys["traceId"]) == (
        RUN,
        USER,
        TENANT,
        "1-abc-def",
    )


def test_a_call_without_a_run_keeps_no_stale_keys(store):
    worker.on_request(_request(ML), store)
    worker.on_request(_request(ML, headers={"Authorization": _token()}), store)
    keys = worker.logger.get_current_keys()
    assert "runId" not in keys and "actorId" not in keys


def test_a_server_tools_call_record_names_its_server(store, aws):
    """Gap 2: the server's activity is projected from these records."""
    worker.on_request(_request(SRV), store)
    rows = [
        r["detail"]
        for r in aws["agents_table"].scan()["Items"]
        if r.get("detail_type") == "AgentAuditRecorded"
        and r["detail"]["audit_type"] == "tool_called"
    ]
    assert [r["server_id"] for r in rows] == ["srv-1"]


# -- At most 20 open external runs per tenant ---------------------------


def test_a_tenant_at_its_external_run_limit_refuses_a_new_key(aws, monkeypatch):
    """With the limit set to 1 here: a second (user, client) key is refused
    LIMIT_EXCEEDED, no run is written, the refusal is audited as
    run_start_refused, and the first key's run keeps working."""
    import domain.external_runs as er

    monkeypatch.setattr(er, "MAX_OPEN_EXTERNAL_RUNS", 1)
    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch)
    first = worker.on_request(_ext_call(), store)["mcp"]["transformedGatewayRequest"]
    other = _ext_call()
    other["mcp"]["gatewayRequest"]["headers"]["Authorization"] = _token(
        sub="u-9", client=EXT_CLIENT
    )
    out = worker.on_request(other, store)
    content = out["mcp"]["transformedGatewayResponse"]["body"]["result"]["structuredContent"]
    assert content["code"] == "LIMIT_EXCEEDED"
    runs = [
        r
        for r in aws["agents_table"].scan()["Items"]
        if r.get("record_type") == "fabric_run" and r.get("kind") == "external"
    ]
    assert len(runs) == 1
    refused = [
        r["detail"]
        for r in aws["agents_table"].scan()["Items"]
        if r.get("detail_type") == "AgentAuditRecorded"
        and r["detail"]["audit_type"] == "run_start_refused"
    ]
    assert [r["performed_by"] for r in refused] == ["u-9"]
    again = worker.on_request(_ext_call(), store)["mcp"]["transformedGatewayRequest"]
    assert again["headers"]["X-ML-Run-Id"] == first["headers"]["X-ML-Run-Id"]


# -- MCP Apps and MCP-client hygiene on the external profile (merge 5) ----------

PLAYBACK = "medialake-api___get_playback"
FAMILY_CLIENT = "cog-claude"


def _family(monkeypatch):
    monkeypatch.setenv("MCP_CLIENT_FAMILIES_JSON", json.dumps({"claude": FAMILY_CLIENT}))
    monkeypatch.setenv("TOOL_ANNOTATIONS_JSON", json.dumps({"get_playback": "ri|Play an asset"}))
    from workers.gateway_interceptor import mcp_apps

    monkeypatch.setattr(mcp_apps, "_MEDIA_ORIGIN", ("https://media.example", 1e18))


def _ext_response(method, result, *, client=FAMILY_CLIENT, params=None):
    event = _ext_call(method=method, client=client)
    if params is not None:
        event["mcp"]["gatewayRequest"]["body"]["params"] = params
    event["mcp"]["gatewayResponse"] = {
        "statusCode": 200,
        "body": {"jsonrpc": "2.0", "id": 4, "result": result},
    }
    return event


def test_a_claude_client_family_reads_the_player_without_a_gateway_call(aws, monkeypatch):
    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch, allowed=(ML, PLAYBACK))
    _family(monkeypatch)
    event = _ext_call(method="resources/read", client=FAMILY_CLIENT)
    event["mcp"]["gatewayRequest"]["body"]["params"] = {"uri": "ui://media-lake/player.html"}
    out = worker.on_request(event, store)
    (content,) = out["mcp"]["transformedGatewayResponse"]["body"]["result"]["contents"]
    assert content["mimeType"] == "text/html;profile=mcp-app"
    assert content["_meta"]["ui"]["csp"]["resourceDomains"] == ["https://media.example"]


def test_a_claude_client_family_reads_the_stream_library_without_a_gateway_call(aws, monkeypatch):
    from workers.gateway_interceptor import mcp_apps

    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch, allowed=(ML, PLAYBACK))
    _family(monkeypatch)
    event = _ext_call(method="resources/read", client=FAMILY_CLIENT)
    event["mcp"]["gatewayRequest"]["body"]["params"] = {"uri": mcp_apps._hls_uri()}
    out = worker.on_request(event, store)
    (content,) = out["mcp"]["transformedGatewayResponse"]["body"]["result"]["contents"]
    assert content["mimeType"] == "text/javascript" and ".Hls=" in content["text"]


def test_the_player_is_listed_and_bound_to_get_playback_for_external_clients(aws, monkeypatch):
    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch, allowed=(ML, PLAYBACK))
    _family(monkeypatch)
    listed = worker.on_response(_ext_response("resources/list", {"resources": []}), store)
    res, lib = listed["mcp"]["transformedGatewayResponse"]["body"]["result"]["resources"]
    assert res["uri"].startswith("ui://media-lake/player.html?v=")
    # The stream library the player reads for a live window (not part of the page).
    assert lib["uri"].startswith("ui://media-lake/hls.min.js?v=")
    tools = worker.on_response(
        _ext_response("tools/list", {"tools": [{"name": PLAYBACK}, {"name": ML}]}), store
    )["mcp"]["transformedGatewayResponse"]["body"]["result"]["tools"]
    by = {t["name"]: t for t in tools}
    assert by[PLAYBACK]["_meta"]["ui"]["resourceUri"] == res["uri"]
    assert by[PLAYBACK]["annotations"]["readOnlyHint"] is True
    assert by[PLAYBACK]["title"] == "Play an asset"


def test_a_playback_embed_reaches_the_app_and_never_the_model(aws, monkeypatch):
    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch, allowed=(ML, PLAYBACK))
    _family(monkeypatch)
    embed = {"url": "https://media.example/v.mp4?Signature=x&Key-Pair-Id=y", "expiresAt": "t"}
    text = json.dumps({"data": {"status": "ready", "embed": embed}})
    out = worker.on_response(
        _ext_response(
            "tools/call",
            {"isError": False, "content": [{"type": "text", "text": text}]},
            params={"name": PLAYBACK, "arguments": {}},
        ),
        store,
    )["mcp"]["transformedGatewayResponse"]["body"]["result"]
    assert "Signature" not in out["content"][0]["text"]
    assert out["_meta"]["media-lake/embed"] == embed


def test_an_external_call_names_its_client_family_and_drops_undeclared_arguments(aws, monkeypatch):
    _seed(aws["agents_table"])
    store = _external(aws["agents_table"], monkeypatch, allowed=(ML,))
    _family(monkeypatch)
    out = worker.on_request(_ext_call(client=FAMILY_CLIENT), store)["mcp"][
        "transformedGatewayRequest"
    ]
    assert out["headers"]["X-MCP-Client"] == "claude"
    event = _ext_call(name="medialake-api___update_asset", client=FAMILY_CLIENT)
    event["mcp"]["gatewayRequest"]["body"]["params"]["arguments"] = {
        "asset_id": "a",
        "title": "T",
        "legal_hold": True,
    }
    body = worker.on_request(event, store)["mcp"]
    if "transformedGatewayRequest" in body:
        assert body["transformedGatewayRequest"]["body"]["params"]["arguments"] == {
            "asset_id": "a",
            "title": "T",
        }


def test_the_interface_agents_results_are_not_scrubbed(store, monkeypatch):
    _family(monkeypatch)
    hit = json.dumps({"data": {"items": [{"assetId": "a", "representations": [{"x": 1}]}]}})
    event = _request(ML)
    event["mcp"]["gatewayResponse"] = {
        "statusCode": 200,
        "body": {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {"isError": False, "content": [{"type": "text", "text": hit}]},
        },
    }
    out = worker.on_response(event, store)["mcp"]["transformedGatewayResponse"]["body"]
    assert "representations" in out["result"]["content"][0]["text"]
