"""Invocation reads: the invocations three-tier facade, served from Fabric runs.

One Fabric run is one invocation, keyed by the run id.
Every tier answers the same row shape, built from the conformed invocation fact:

* ``hot`` (default) — the Fabric run list, instant and strongly consistent;
* ``recent`` — the OpenSearch fast tier, fed by the invocations indexer;
* ``archive`` — the Iceberg export, through the archive reader Lambda.

Escalation is the caller's choice: an archive read is an Athena scan.
``/agents/invocations/recent`` and ``/agents/invocations/<id>`` are declared
before any ``/agents/<agent_id>/...`` route (this module registers first), because
the resolver takes the first match.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger
from domain.models import InvocationResponse
from handler import app, tracer

from shared_utilities import get_current_context, json_response, paginated_response
from shared_utilities.exceptions import NotFoundError, ValidationError

logger = Logger(child=True)

#: Rows per page. Rejected, not clamped, outside 1..MAX_LIMIT (the invocations contract).
DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def _parse_limit(params: dict[str, Any]) -> int:
    raw = params.get("limit")
    if raw in (None, ""):
        return DEFAULT_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"limit must be an integer between 1 and {MAX_LIMIT}") from exc
    if value < 1 or value > MAX_LIMIT:
        raise ValidationError(f"limit must be an integer between 1 and {MAX_LIMIT}")
    return value


def _runs():
    from infra.fabric_repositories import RunRepository

    return RunRepository()


def _run_row(run: Any) -> dict[str, Any]:
    row = run.model_dump(mode="json")
    row["record_type"] = "fabric_run"
    return row


def _fact_row(run: Any) -> dict[str, Any] | None:
    """The run as a conformed fact row, or None for a run with no agent."""
    from domain.run_facts import is_run_row, run_to_fact

    row = _run_row(run)
    if not is_run_row(row):
        return None
    return run_to_fact(row).as_row()


def _from_conformed(row: dict[str, Any]) -> dict[str, Any]:
    """One API row from a conformed fact row (every tier goes through here)."""
    from shared_utilities.invocation_cold import conformed_view

    view = conformed_view(row, scope_key="agentId")
    attributes = view["attributes"]
    usage = view["usage"]
    cost = view["cost"]
    response = InvocationResponse(
        invocation_id=view["invocation_id"],
        agent_id=view["scope_id"],
        revision_id=str(attributes.get("agent_version") or ""),
        session_id=(view.get("caller_context") or {}).get("session_id"),
        correlation_id=str(view.get("correlation_id") or ""),
        kind=str(attributes.get("kind") or "chat"),
        status=view["status"],
        input_tokens=int(usage.get("input_tokens") or 0),
        output_tokens=int(usage.get("output_tokens") or 0),
        duration_ms=int(view["duration_ms"] or 0),
        model_id=str(attributes.get("model_profile_id") or ""),
        outcome=str(attributes.get("run_status") or ""),
        started_at=view["started_at"],
        completed_at=view["completed_at"] or None,
        cost_amount=(str(cost["total_cost"]) if cost.get("total_cost") is not None else None),
        cost_currency=cost.get("currency") or "USD",
        cost_unpriced_count=1 if cost.get("status") == "PARTIALLY_PRICED" else 0,
    ).model_dump(by_alias=True)
    return response


def _fast_tier_configured() -> bool:
    return bool(os.environ.get("OPENSEARCH_ENDPOINT"))


def _archive_configured() -> bool:
    return bool(os.environ.get("INVOCATIONS_ARCHIVE_READER_FUNCTION"))


_gateway = None


def _search_gateway():
    global _gateway
    if _gateway is None:
        from infra.search_gateway import AgentSearchGateway

        _gateway = AgentSearchGateway(endpoint=os.environ.get("OPENSEARCH_ENDPOINT"))
    return _gateway


def _invoke_reader(*, tenant_id: str, limit: int, since: str, agent_id: str) -> dict[str, Any]:
    import json

    import boto3

    payload: dict[str, Any] = {"tenantId": tenant_id, "limit": limit}
    if since:
        payload["since"] = since
    if agent_id:
        payload["agentId"] = agent_id
    response = boto3.client("lambda").invoke(
        FunctionName=os.environ["INVOCATIONS_ARCHIVE_READER_FUNCTION"],
        InvocationType="RequestResponse",
        Payload=json.dumps(payload).encode(),
    )
    body = json.loads(response["Payload"].read() or b"{}")
    if response.get("FunctionError"):
        # A failure is not an empty page: an empty page means nothing was recorded.
        raise RuntimeError(f"invocation archive reader failed: {body}")
    return body


def _list(agent_id: str | None):
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    limit = _parse_limit(params)
    since = (params.get("from") or "").strip()
    tier = (params.get("tier") or "hot").strip().lower()
    if tier not in ("hot", "recent", "archive"):
        raise ValidationError("tier must be one of hot, recent, archive")

    if tier == "recent":
        if not _fast_tier_configured():
            raise ValidationError("recent tier queries are not enabled in this environment")
        rows = _search_gateway().search_invocations(
            tenant_id=ctx.tenant_id,
            limit=limit,
            since=since,
            status=(params.get("status") or "").strip(),
            **({"agent_id": agent_id} if agent_id else {}),
        )
        return paginated_response(
            [_from_conformed(row) for row in rows],
            next_cursor=None,
            page_size=limit,
            convert_case=False,
            extra_meta={"searched_tier": "recent", "cold_query_available": _archive_configured()},
        )
    if tier == "archive":
        if not _archive_configured():
            raise ValidationError("archive tier queries are not enabled in this environment")
        archive = _invoke_reader(
            tenant_id=ctx.tenant_id, limit=limit, since=since, agent_id=agent_id or ""
        )
        return paginated_response(
            [_from_conformed(row) for row in archive.get("items", [])],
            next_cursor=None,
            page_size=limit,
            convert_case=False,
            extra_meta={
                "searched_tier": archive.get("searchedTier", "archive"),
                "cold_query_available": True,
            },
        )

    runs, next_cursor = _runs().list_runs(
        ctx.tenant_id,
        agent_id=agent_id,
        started_from=since or None,
        limit=limit,
        cursor=params.get("cursor") or None,
    )
    rows = [row for row in (_fact_row(run) for run in runs) if row is not None]
    return paginated_response(
        [_from_conformed(row) for row in rows],
        next_cursor=next_cursor,
        page_size=limit,
        convert_case=False,
        extra_meta={
            "searched_tier": "hot",
            "recent_query_available": _fast_tier_configured(),
            "cold_query_available": _archive_configured(),
        },
    )


@app.get("/agents/invocations/recent")
@tracer.capture_method
def list_recent_invocations():
    """Recent invocations across every agent of the tenant, newest first."""
    return _list(None)


@app.get("/agents/invocations/<invocation_id>")
@tracer.capture_method
def get_invocation(invocation_id: str):
    """One invocation: the run with this id, in the caller's tenant."""
    ctx = get_current_context()
    run = _runs().get(invocation_id, tenant_id=ctx.tenant_id)
    row = _fact_row(run) if run is not None else None
    if row is None:
        raise NotFoundError(f"Invocation {invocation_id} not found")
    return json_response(_from_conformed(row))


@app.get("/agents/<agent_id>/invocations")
@tracer.capture_method
def list_agent_invocations(agent_id: str):
    """One agent's invocations, newest first."""
    return _list(agent_id)
