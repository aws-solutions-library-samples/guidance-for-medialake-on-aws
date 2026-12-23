"""The AgentCore Gateway REQUEST and RESPONSE interceptor.

Moved from ``infra/custom_resources/agent_gateway_interceptor``. For every MCP
request it reads the bound run, the tools the run pinned at start and the
live status of the tool it names, and applies ``domain.interceptor``:

- REQUEST: allow with the interceptor's per-target headers, or answer an MCP
  error result so no target is called (fail closed on any dependency fault).
- RESPONSE: filter list and gateway-search results to the run's effective
  tools, and log a tools/call's outcome.

Only references reach a target: the Media Lake target authenticates
with the gateway's OAuth token and the custom authorizer takes the tenant,
actor and permissions from the run ``X-ML-Run-Id`` names. Approval
pauses stay with the runtime until the action flow lands
(``INTERCEPTOR_ENFORCE_APPROVALS``).

DynamoDB reads use a 2-second timeout and one retry. The token is decoded
without verification because the gateway's CUSTOM_JWT authorizer verified it.
"""

from __future__ import annotations

import base64
import json
import os
import uuid
from datetime import UTC
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

try:  # the Lambda asset root is this folder
    import mcp_apps
except ImportError:  # imported as part of the agents package (tests)
    from workers.gateway_interceptor import mcp_apps

logger = Logger()
tracer = Tracer()
metrics = Metrics(namespace="MediaLake/Agents")

OUTPUT_VERSION = "1.0"

_table = None


def _agents_table() -> Any:
    global _table
    if _table is None:
        import boto3
        from botocore.config import Config

        config = Config(
            connect_timeout=2, read_timeout=2, retries={"max_attempts": 2, "mode": "standard"}
        )
        _table = boto3.resource("dynamodb", config=config).Table(
            os.environ.get("AGENTS_TABLE_NAME", "")
        )
    return _table


# ------------------------------------------------------------------ claims


def _claims(headers: dict[str, Any]) -> dict[str, Any]:
    auth = next(
        (str(v) for k, v in (headers or {}).items() if str(k).lower() == "authorization"), ""
    )
    if not auth.startswith("Bearer "):
        return {}
    parts = auth.split(" ", 1)[1].split(".")
    if len(parts) < 2:
        return {}
    try:
        return json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, TypeError):
        return {}


def caller_of(claims: dict[str, Any]) -> Any:
    from domain.interceptor import Caller

    client_id = str(claims.get("client_id") or claims.get("aud") or "")
    machine_client = os.environ.get("AGENTS_RUNTIME_CLIENT_ID", "")
    return Caller(
        sub=str(claims.get("sub") or ""),
        tenant_id=str(claims.get("custom:tenant_id") or claims.get("tenant_id") or ""),
        client_id=client_id,
        machine=bool(machine_client) and client_id == machine_client,
    )


def _external_ids() -> frozenset[str]:
    from domain.interceptor import external_client_ids

    return external_client_ids(
        os.environ.get("AGENTS_EXTERNAL_CLIENT_ID", ""),
        os.environ.get("MCP_CLIENT_FAMILIES_JSON", ""),
    )


def is_external(caller: Any) -> bool:
    """A token of an external client: the external public client
    or an MCP client family's Cognito client."""
    return caller.client_id in _external_ids() and not caller.machine


def token_teams(claims: dict[str, Any]) -> list[str]:
    raw = claims.get("custom:teams") or ""
    if isinstance(raw, list):
        return [str(t) for t in raw]
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(t) for t in parsed]
    except (TypeError, ValueError):
        pass
    return [t for t in str(raw).split(",") if t]


class _ExternalRunPort:
    """ExternalRuns' port over the run repository and a current-run pointer row
    ``EXTERNAL-RUN#{user}#{client}`` in the tenant partition."""

    def __init__(self, table: Any, tenant_id: str) -> None:
        from infra.fabric_repositories import RunRepository

        self.table = table
        self.tenant_id = tenant_id
        self.repo = RunRepository(table=table)

    def get(self, run_id: str) -> Any:
        return self.repo.get(run_id, self.tenant_id)

    def put(self, run: Any) -> None:
        self.repo.put(run)

    def children_of(self, run_id: str) -> list[Any]:
        return list(self.repo.children_of(run_id))

    def _key(self, key: Any) -> dict[str, str]:
        return {
            "PK": f"TENANT#{key.tenant_id}",
            "SK": f"EXTERNAL-RUN#{key.user_id}#{key.client_id}",
        }

    def current_external(self, key: Any) -> str | None:
        item = self.table.get_item(Key=self._key(key), ConsistentRead=True).get("Item")
        return str(item["run_id"]) if item else None

    def current_externals(self, tenant_id: str) -> list[str]:
        """The run ids of the tenant's current-run pointers."""
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}")
            & Key("SK").begins_with("EXTERNAL-RUN#"),
            "ProjectionExpression": "run_id",
        }
        ids: list[str] = []
        while True:
            resp = self.table.query(**kwargs)
            ids.extend(str(i["run_id"]) for i in resp.get("Items", []) if i.get("run_id"))
            if not resp.get("LastEvaluatedKey"):
                return ids
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    def swap_current_external(self, key: Any, run_id: str, previous: str | None) -> bool:
        from botocore.exceptions import ClientError

        item = {**self._key(key), "record_type": "fabric_external_run", "run_id": run_id}
        condition = (
            {"ConditionExpression": "attribute_not_exists(PK)"}
            if previous is None
            else {
                "ConditionExpression": "run_id = :previous",
                "ExpressionAttributeValues": {":previous": previous},
            }
        )
        try:
            self.table.put_item(Item=item, **condition)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True


# ------------------------------------------------------------------ the run and live status


class Store:
    """Reads for one invocation, against the agents table."""

    def __init__(self, table: Any = None) -> None:
        self._table = table

    @property
    def table(self) -> Any:
        return self._table if self._table is not None else _agents_table()

    def run(self, run_id: str, tenant_id: str | None) -> Any:
        from domain.interceptor import RunFacts
        from infra.fabric_repositories import RunRepository, SnapshotRepository

        repo = RunRepository(table=self.table)
        run = repo.get(run_id, tenant_id or None)
        if run is None and tenant_id:
            run = repo.get(run_id)  # a machine call's token carries no tenant
        if run is None:
            return None
        names: list[str] = []
        if run.registry_snapshot_id:
            snap = SnapshotRepository(table=self.table).get(
                run.run_id, run.registry_snapshot_id, tenant_id=run.tenant_id
            )
            if snap is not None:
                names = [
                    str(r.get("gateway_tool_name") or r.get("tool_id"))
                    for r in snap.tool_version_refs
                ]
        if not names:
            names = self._direct_tools(run)
        task = run.task or {}
        grant = None
        if run.kind.value in ("task", "child"):
            grant = [str(t) for t in task.get("toolsAllowed") or names]
        actor = run.actor or {}
        return RunFacts(
            run_id=run.run_id,
            tenant_id=run.tenant_id,
            kind=run.kind.value,
            status=run.status.value,
            actor_id=str(actor.get("id") or ""),
            allowed_tools=names,
            grant=grant,
            approval_required=self._approval_list(run.tenant_id),
        )

    def _direct_tools(self, run: Any) -> list[str]:
        """A run started before tool pinning pinned no tools: its version's direct tools."""
        from infra.fabric_repositories import AgentRegistryRepository

        version = AgentRegistryRepository(table=self.table, tenant_id=run.tenant_id).get_version(
            run.agent_id, run.agent_version
        )
        return list(version.direct_tool_ids) if version is not None else []

    def _approval_list(self, tenant_id: str) -> frozenset[str]:
        from domain.interceptor import DEFAULT_APPROVAL_REQUIRED
        from infra.fabric_repositories import PolicyRepository

        policy = PolicyRepository(table=self.table).get_policy(tenant_id)
        if policy is None:
            return DEFAULT_APPROVAL_REQUIRED
        return frozenset(getattr(e, "value", e) for e in policy.approval_required_actions)

    def external_settings(self, tenant_id: str) -> Any:
        from domain.models import ExternalClientSettings
        from infra.fabric_repositories import PolicyRepository

        policy = PolicyRepository(table=self.table).get_policy(tenant_id)
        return policy.external_clients if policy is not None else ExternalClientSettings()

    def external_run(self, caller: Any, claims: dict[str, Any], settings: Any) -> Any:
        """Bind the call to the key's external run, opening one when needed."""
        from domain.external_runs import EXTERNAL_RUN_TOOLS, ExternalKey, ExternalRuns
        from domain.interceptor import MEDIA_LAKE_TARGET, RunFacts

        class _Clock:
            def now_iso(self) -> str:
                from datetime import datetime

                return datetime.now(UTC).isoformat().replace("+00:00", "Z")

        class _Ids:
            def new_id(self, prefix: str = "id") -> str:
                return f"{prefix}-{uuid.uuid4().hex[:16]}"

        key = ExternalKey(caller.tenant_id, caller.sub, caller.client_id)
        service = ExternalRuns(
            runs=_ExternalRunPort(self.table, caller.tenant_id),
            clock=_Clock(),
            ids=_Ids(),
            # Interim (open item): the claim's teams as pre_token_gen issued them
            # from the tenant's membership. The keep-existing lookup is
            # an AWS_IAM route bound to the agents API's role, so the
            # interceptor cannot call it yet; a deleted team can stay for at
            # most one access-token lifetime.
            keep_to_tenant_teams=list,
            policy_snapshot_id=f"policy-{caller.tenant_id}",
        )
        run = service.bind(
            key, token_teams=token_teams(claims), permission_cap=settings.permission_cap
        )
        # allowedToolIds are catalogue tool ids, which are the gateway names.
        allowed = [
            *settings.allowed_tool_ids,
            *(f"{MEDIA_LAKE_TARGET}___{t}" for t in EXTERNAL_RUN_TOOLS),
        ]
        return RunFacts(
            run_id=run.run_id,
            tenant_id=run.tenant_id,
            kind="external",
            status=run.status.value,
            actor_id=str((run.actor or {}).get("id") or ""),
            allowed_tools=allowed,
            approval_required=self._approval_list(run.tenant_id),
            client_id=caller.client_id,
        )

    def record_audits(self, records: list[Any]) -> None:
        """Write the call's audit records to the agents outbox."""
        from infra.fabric_repositories import RunRepository

        RunRepository(table=self.table).record_audits(records)

    def live(self, tenant_id: str, names: list[str]) -> dict[str, Any]:
        """Each named tool's status and its server's, read now."""
        from domain.interceptor import MEDIA_LAKE_TARGET, ToolLive, target_of
        from infra.fabric_repositories import McpServerRepository, ToolCatalogueRepository

        wanted = set(names)
        rows = {
            str(r.get("gateway_tool_name") or r.get("tool_id")): r
            for r in ToolCatalogueRepository(table=self.table, tenant_id=tenant_id).list_tools()
        }
        servers = McpServerRepository(table=self.table, tenant_id=tenant_id)
        server_cache: dict[str, Any] = {}
        out: dict[str, Any] = {}
        # The external gateway's spec renames the delegation tools; their
        # status is the catalogue row of the tool they rename. The input route
        # (respond_to_agent_run) has no catalogue row: a message, read-class.
        aliases = {
            f"{MEDIA_LAKE_TARGET}___start_agent_run": f"{MEDIA_LAKE_TARGET}___delegate_to_capability",
            f"{MEDIA_LAKE_TARGET}___get_agent_run": f"{MEDIA_LAKE_TARGET}___get_delegation_result",
        }
        for name in wanted:
            row = rows.get(aliases.get(name, name))
            if row is None and name == f"{MEDIA_LAKE_TARGET}___respond_to_agent_run":
                row = {"server_id": MEDIA_LAKE_TARGET, "status": "active", "effect_class": "read"}
            if row is None:
                continue
            server_id = str(row.get("server_id") or "")
            server_status, health = "available", "unknown"
            if target_of(name) != MEDIA_LAKE_TARGET:
                if server_id not in server_cache:
                    server_cache[server_id] = servers.get_server(server_id)
                server = server_cache[server_id]
                if server is None:
                    continue
                server_status = (
                    server.status.value
                    if server.approval_status.value == "approved"
                    else "unapproved"
                )
                health = server.health.value
            out[name] = ToolLive(
                status=str(row.get("status") or "active"),
                server_status=server_status,
                health=health,
                effect_class=str(row.get("effect_class") or "read"),
                approval_need=str(row.get("approval_need") or "policy"),
                server_id="" if target_of(name) == MEDIA_LAKE_TARGET else server_id,
            )
        return out

    def authorization_prompt(
        self, tenant_id: str, user_id: str, tool_name: str
    ) -> dict[str, Any] | None:
        """AUTHORIZATION_REQUIRED content when the tool's server is
        user-delegated and the user's connection is not authorized."""
        from domain.oauth import authorization_required
        from infra.fabric_repositories import ToolCatalogueRepository
        from infra.oauth_ports import ConnectionRepository, ServerProfiles

        row = next(
            (
                r
                for r in ToolCatalogueRepository(table=self.table, tenant_id=tenant_id).list_tools()
                if str(r.get("gateway_tool_name") or r.get("tool_id")) == tool_name
            ),
            None,
        )
        if row is None or not row.get("server_id"):
            return None
        credential = ServerProfiles(tenant_id=tenant_id, table=self.table).for_server(
            str(row["server_id"])
        )
        if credential is None or credential.kind != "user-delegated":
            return None
        conn = ConnectionRepository(table=self.table, tenant_id=tenant_id).find_connection(
            owner_scope="user", owner_id=user_id, server_id=credential.server_id
        )
        if conn is not None and conn.status.value == "authorized":
            return None
        return authorization_required(credential, conn.connection_id if conn else None)


# ------------------------------------------------------------------ the hooks


def _request_names(req: Any, run: Any) -> list[str]:
    from domain.interceptor import method_class

    if method_class(req.method) == "authorized":
        return [req.tool_name]
    return list(run.allowed_tools) if run is not None else []


def _bind_keys(headers: dict[str, Any] | None, caller: Any, run: Any) -> None:
    """RunId, traceId, tenantId and the run's actorId on every line.

    ``headers`` None keeps the trace id this request already bound.
    """
    from infra.log_keys import bind, trace_id_from

    trace_id = (
        trace_id_from(headers) if headers is not None else logger.get_current_keys().get("traceId")
    )
    bind(
        logger,
        runId=run.run_id if run is not None else None,
        traceId=trace_id,
        tenantId=(run.tenant_id if run is not None else "") or caller.tenant_id or None,
        actorId=run.actor_id if run is not None else None,
    )


def _audit_call(
    store: Store, req: Any, caller: Any, run: Any, decision: Any, live: dict[str, Any] | None = None
) -> Any:
    """Every tools/call is audited here.

    An allowed call writes ``policy_decided`` and ``tool_called``; a denied call
    writes ``policy_decided``. The records go out before the call is let
    through: if they cannot be written, the call is refused (no unaudited agent
    work). A failed write for a denied call is only logged.
    """
    from datetime import UTC, datetime

    from domain.audit_records import policy_decided, tool_called
    from domain.interceptor import fail_closed

    if req.method != "tools/call":
        return decision
    tenant_id = (run.tenant_id if run is not None else "") or caller.tenant_id or ""
    actor_id = (run.actor_id if run is not None else "") or caller.sub or ""
    run_id = run.run_id if run is not None else (req.run_id or None)
    decision_id = f"pd-{uuid.uuid4().hex}"
    server_id = getattr((live or {}).get(req.tool_name or ""), "server_id", "") or None
    now = datetime.now(UTC).isoformat()
    correlation_id = run_id or decision_id
    records = [
        policy_decided(
            tenant_id=tenant_id,
            run_id=run_id,
            actor_id=actor_id,
            tool_ref=req.tool_name or "",
            allowed=decision.allow,
            decision_id=decision_id,
            code=None if decision.allow else decision.code,
            correlation_id=correlation_id,
            now=now,
            server_id=server_id,
        )
    ]
    if decision.allow:
        records.append(
            tool_called(
                tenant_id=tenant_id,
                run_id=run_id,
                actor_id=actor_id,
                tool_ref=req.tool_name or "",
                decision_id=decision_id,
                idempotency_key=(decision.headers or {}).get("Idempotency-Key"),
                correlation_id=correlation_id,
                now=now,
                server_id=server_id,
            )
        )
    try:
        store.record_audits(records)
    except Exception as exc:  # noqa: BLE001 — an unaudited call does not go through
        logger.warning("tool-call audit write failed", extra={"error": type(exc).__name__})
        metrics.add_metric(name="AuditWriteFailures", unit=MetricUnit.Count, value=1)
        if decision.allow:
            return fail_closed(req.method)
    return decision


def on_request(event: dict[str, Any], store: Store) -> dict[str, Any]:
    from domain.interceptor import (
        Decision,
        decide,
        error_result,
        fail_closed,
        parse_request,
    )

    gw = (event.get("mcp") or {}).get("gatewayRequest") or {}
    headers = gw.get("headers") or {}
    # Argument allowlists and the whole-asset comment subject apply to every
    # caller.
    body = mcp_apps.restrict_arguments(gw.get("body") or {})
    req = parse_request(headers, body)
    claims = _claims(headers)
    caller = caller_of(claims)
    run = None
    live: dict[str, Any] = {}
    _bind_keys(headers, caller, None)
    if is_external(caller):
        return _on_external_request(req, caller, claims, body, store)
    try:
        run = store.run(req.run_id, caller.tenant_id) if req.run_id else None
        _bind_keys(headers, caller, run)
        live = store.live(run.tenant_id, _request_names(req, run)) if run is not None else {}
        decision: Decision = decide(
            req,
            caller,
            run,
            live,
            # Interim: the runtime asks for approval before the call until the
            # action flow (X-ML-Action-Id on the retry) lands.
            enforce_approvals=os.environ.get("INTERCEPTOR_ENFORCE_APPROVALS", "false") == "true",
        )
    except Exception as exc:  # noqa: BLE001 — fail closed
        logger.warning("interceptor dependency failed", extra={"error": type(exc).__name__})
        metrics.add_metric(name="FailClosedRefusals", unit=MetricUnit.Count, value=1)
        decision = fail_closed(req.method)

    logger.info(
        "interceptor request",
        extra={
            "method": req.method,
            "allow": decision.allow,
            "code": decision.code,
            "target": decision.target,
            "run_bound": bool(req.run_id),
        },
    )
    if (
        decision.allow
        and req.method == "tools/call"
        and decision.target not in (None, "medialake-api")
        and run is not None
        and caller.sub
        and not caller.machine
    ):
        try:
            prompt = store.authorization_prompt(run.tenant_id, caller.sub, req.tool_name)
        except Exception as exc:  # noqa: BLE001 — fail closed
            logger.warning("connection check failed", extra={"error": type(exc).__name__})
            prompt = None
            decision = fail_closed(req.method)
        if prompt is not None:
            from domain.interceptor import Decision as _Decision

            decision = _Decision(
                allow=False,
                code="AUTHORIZATION_REQUIRED",
                message=prompt["message"],
                target=decision.target,
                approval={k: v for k, v in prompt.items() if k not in ("code", "message")},
            )

    decision = _audit_call(store, req, caller, run, decision, live)
    if not decision.allow:
        metrics.add_metric(name="InterceptorRefusals", unit=MetricUnit.Count, value=1)
        return {
            "interceptorOutputVersion": OUTPUT_VERSION,
            "mcp": {
                "transformedGatewayResponse": {
                    "statusCode": 200,
                    "body": error_result(decision, rpc_id=req.rpc_id),
                }
            },
        }
    out_headers = dict(decision.headers)
    return {
        "interceptorOutputVersion": OUTPUT_VERSION,
        "mcp": {"transformedGatewayRequest": {"headers": out_headers, "body": body}},
    }


def _limit_refusal(store: Store, caller: Any, message: str) -> Any:
    """LIMIT_EXCEEDED, counted and audited as run_start_refused."""
    from datetime import UTC, datetime

    from domain.audit_records import run_start_refused
    from domain.interceptor import Decision

    metrics.add_metric(name="ExternalRunLimitRefusals", unit=MetricUnit.Count, value=1)
    try:
        store.record_audits(
            [
                run_start_refused(
                    tenant_id=caller.tenant_id,
                    performed_by=caller.sub or "agents",
                    agent_id="external",
                    code="LIMIT_EXCEEDED",
                    correlation_id=f"ext-{uuid.uuid4().hex}",
                    now=datetime.now(UTC).isoformat(),
                )
            ]
        )
    except Exception as exc:  # noqa: BLE001 — the refusal stands either way
        logger.warning("refusal audit write failed", extra={"error": type(exc).__name__})
    return Decision(allow=False, code="LIMIT_EXCEEDED", message=message)


def _refusal(decision: Any, rpc_id: Any) -> dict[str, Any]:
    from domain.interceptor import error_result

    metrics.add_metric(name="InterceptorRefusals", unit=MetricUnit.Count, value=1)
    return {
        "interceptorOutputVersion": OUTPUT_VERSION,
        "mcp": {
            "transformedGatewayResponse": {
                "statusCode": 200,
                "body": error_result(decision, rpc_id=rpc_id),
            }
        },
    }


def _on_external_request(
    req: Any, caller: Any, claims: dict[str, Any], body: dict[str, Any], store: Store
) -> dict[str, Any]:
    """The external profile: the tenant must allow external clients; every
    call but the open methods binds to the key's external run, whose
    tools are the allowed Media Lake tools plus the agent-run tools.
    The client sends no run id or key: the interceptor names the run and
    mints the key."""
    from domain.errors import FabricError
    from domain.interceptor import decide, external_caller_refusal, fail_closed, method_class

    live: dict[str, Any] = {}
    run = None
    try:
        settings = store.external_settings(caller.tenant_id)
        refused = external_caller_refusal(
            caller,
            external_client_id=_external_ids(),
            enabled=bool(settings.enabled),
        )
        if refused is not None:
            return _refusal(refused, req.rpc_id)
        uri = (req.params or {}).get("uri")
        resource = mcp_apps.ui_resource(uri) if req.method == "resources/read" else None
        if resource is not None:
            # The inline viewer (MCP Apps) and its stream library: an OpenAPI target has
            # no resource of its own, so the interceptor answers without a gateway call.
            return {
                "interceptorOutputVersion": OUTPUT_VERSION,
                "mcp": {
                    "transformedGatewayResponse": {
                        "statusCode": 200,
                        "body": {
                            "jsonrpc": "2.0",
                            "id": req.rpc_id,
                            "result": {"contents": [resource]},
                        },
                    }
                },
            }
        run = None
        if method_class(req.method) != "open":
            run = store.external_run(caller, claims, settings)
            req.run_id = run.run_id
            _bind_keys(None, caller, run)
            req.idempotency_key = None  # a client-sent key never names our run
        live = store.live(run.tenant_id, _request_names(req, run)) if run is not None else {}
        decision = decide(
            req,
            caller,
            run,
            live,
            enforce_approvals=os.environ.get("INTERCEPTOR_ENFORCE_APPROVALS", "false") == "true",
        )
    except FabricError as exc:
        if exc.code.value != "LIMIT_EXCEEDED":
            raise
        # The tenant has its 20 open external runs; no run was written.
        decision = _limit_refusal(store, caller, str(exc))
        return _refusal(decision, req.rpc_id)
    except Exception as exc:  # noqa: BLE001 — fail closed
        logger.warning(
            "external interceptor dependency failed", extra={"error": type(exc).__name__}
        )
        metrics.add_metric(name="FailClosedRefusals", unit=MetricUnit.Count, value=1)
        decision = fail_closed(req.method)
    logger.info(
        "interceptor request",
        extra={
            "method": req.method,
            "allow": decision.allow,
            "code": decision.code,
            "external": True,
        },
    )
    decision = _audit_call(store, req, caller, run, decision, live)
    if not decision.allow:
        return _refusal(decision, req.rpc_id)
    # Which MCP client family made the call (audit, and the API issues the player's
    # embed only to MCP clients). Always written, so a client-sent value never survives.
    out_headers = {**dict(decision.headers), "X-MCP-Client": mcp_apps.family_of(caller.client_id)}
    return {
        "interceptorOutputVersion": OUTPUT_VERSION,
        "mcp": {"transformedGatewayRequest": {"headers": out_headers, "body": body}},
    }


def on_response(event: dict[str, Any], store: Store) -> dict[str, Any]:
    from domain.interceptor import (
        GATEWAY_SEARCH_TOOL,
        filter_listing,
        filter_search_result,
        lift_refusal,
        method_class,
        parse_request,
        response_outcome,
    )

    mcp = event.get("mcp") or {}
    resp = mcp.get("gatewayResponse") or {}
    gw = mcp.get("gatewayRequest") or {}
    body = resp.get("body") or {}
    status = int(resp.get("statusCode") or 200)
    req = parse_request(gw.get("headers") or {}, gw.get("body") or {})
    out = body
    caller = caller_of(_claims(gw.get("headers") or {}))
    if is_external(caller) and req.method == "tools/list":
        # The allowed Media Lake tools and the agent-run tools only.
        try:
            from domain.interceptor import external_listing

            settings = store.external_settings(caller.tenant_id)
            tools = (body.get("result") or {}).get("tools") or []
            keep = set(
                external_listing(
                    [t.get("name", "") for t in tools], allowed_tool_ids=settings.allowed_tool_ids
                )
            )
            out = {
                **body,
                "result": {**body["result"], "tools": [t for t in tools if t.get("name") in keep]},
            }
            out = mcp_apps.transform_response(gw.get("body") or {}, out, mcp_client=True)
        except Exception as exc:  # noqa: BLE001 — fail closed: list nothing
            logger.warning("external listing failed", extra={"error": type(exc).__name__})
            out = {**body, "result": {"tools": []}} if isinstance(body, dict) else body
        return {
            "interceptorOutputVersion": OUTPUT_VERSION,
            "mcp": {"transformedGatewayResponse": {"body": out, "statusCode": status}},
        }
    try:
        kind = method_class(req.method)
        is_search = req.method == "tools/call" and req.tool_name == GATEWAY_SEARCH_TOOL
        if (
            (kind == "filtered" or is_search)
            and isinstance(body, dict)
            and body.get("result")
            and req.run_id
        ):
            caller = caller_of(_claims(gw.get("headers") or {}))
            run = store.run(req.run_id, caller.tenant_id)
            if run is not None:
                live = store.live(run.tenant_id, list(run.allowed_tools))
                result = (
                    filter_search_result(body["result"], run, live)
                    if is_search
                    else filter_listing(req.method, body["result"], run, live)
                )
                out = {**body, "result": result}
        if (
            req.method == "tools/call"
            and isinstance(out, dict)
            and isinstance(out.get("result"), dict)
        ):
            out = {**out, "result": lift_refusal(req.tool_name, out["result"])}
            body = out
        outcome = response_outcome(req.method, body, status)
        if outcome is not None:
            result = body.get("result") if isinstance(body, dict) else None
            text = json.dumps(result or body)[:2000] if outcome == "failed" else ""
            logger.info(
                "tool call outcome",
                extra={
                    "outcome": outcome,
                    "tool": req.tool_name,
                    "status_code": status,
                    # What a failed answer carries, by shape only (no content).
                    "body_keys": sorted(body) if isinstance(body, dict) else None,
                    "has_code": '"code"' in text,
                    "has_structured": isinstance(result, dict) and "structuredContent" in result,
                },
            )
    except Exception as exc:  # noqa: BLE001 — a list may still answer; a call already ran
        logger.warning("interceptor response hook failed", extra={"error": type(exc).__name__})
    try:
        # MCP Apps and hygiene (merge 5): errors a model can act on, annotations and
        # titles, and for user-held clients the player and scrubbed results.
        if isinstance(out, dict):
            out = mcp_apps.transform_response(
                gw.get("body") or {}, out, mcp_client=is_external(caller)
            )
    except Exception as exc:  # noqa: BLE001 — never fail a call over its presentation
        logger.warning("mcp apps transform failed", extra={"error": type(exc).__name__})
    return {
        "interceptorOutputVersion": OUTPUT_VERSION,
        "mcp": {"transformedGatewayResponse": {"body": out, "statusCode": status}},
    }


@metrics.log_metrics
@tracer.capture_lambda_handler
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    store = Store()
    if (event.get("mcp") or {}).get("gatewayResponse") is not None:
        return on_response(event, store)
    return on_request(event, store)
