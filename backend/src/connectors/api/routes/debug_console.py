"""Connector Debug Console routes: single-object trace + invocation stream.

The single-object trace reconstructs an object's ingestion path (Received → Prefix → Classified
→ POST /assets Decision → Outcome) from the evidence the platform retains: the connector's
prefix scope, the Human Review item (on failure), and a best-effort by-location Asset lookup
(on success). It never surfaces credentials — it is assembled from typed signals.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import MetricUnit
from domain.prefix_scope import matches_prefix_filter
from domain.trace import assemble_trace_signals, build_ingestion_trace, step_to_dict
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

from handler import app, metrics, repository, tracer
from invocations_gateway import InvocationsGateway

# Reused across warm invocations; the boto3 logs client is created lazily on first query.
_invocations_gateway = InvocationsGateway()


def _object_key_from_uri(storage_uri: str) -> str | None:
    """Extract the object key from a canonical ``s3://bucket/key`` URI."""
    if "://" not in storage_uri:
        return storage_uri or None
    without_scheme = storage_uri.split("://", 1)[1]
    return without_scheme.split("/", 1)[1] if "/" in without_scheme else None


def _find_human_review_item(tenant_id: str, connector_id: str, storage_uri: str) -> dict | None:
    """Find the Human Review item (if any) for a specific object URI."""
    for event in repository.list_human_review_events(tenant_id, connector_id, limit=200):
        if event.get("storage_uri") == storage_uri:
            return event
    return None


@app.get("/connectors/<connector_id>/debug/trace")
@tracer.capture_method
def get_object_trace(connector_id: str):
    """Assemble the single-object ingestion trace for ``?storageUri=``."""
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="GetObjectTrace", unit=MetricUnit.Count, value=1)

    storage_uri = app.current_event.get_query_string_value("storageUri", "")
    if not storage_uri:
        raise BadRequestError("storageUri query parameter is required")

    connector = repository.get_connector(connector_id, tenant_id)
    if not connector:
        raise NotFoundError(f"Connector {connector_id} not found")

    key = _object_key_from_uri(storage_uri)
    prefix_filter = (connector.get("config") or {}).get("prefixFilter")
    prefix_matched = matches_prefix_filter(key, prefix_filter) if key else None

    hr_item = _find_human_review_item(tenant_id, connector_id, storage_uri)
    # Best-effort by-location Asset lookup: a successfully-registered object must show its
    # real outcome + asset link, not "pending". Skipped when a failure item exists
    # (the HR item drives the trace) or the object was prefix-rejected.
    asset_hit = None
    if hr_item is None and prefix_matched is not False:
        # Relative import so the SAME package instance resolves under both the Lambda
        # layout (routes.*) and the test layout (connectors.api.routes.*).
        from . import manage_explorer

        asset_hit = manage_explorer._lookup_asset_by_location(connector, storage_uri)
    signals = assemble_trace_signals(
        origin=(hr_item.get("origin") if hr_item else "realtime"),
        prefix_matched=prefix_matched,
        hr_item=hr_item,
        asset_hit=asset_hit,
        # A by-location hit on a quarantined candidate is HELD (pending duplicate
        # review), not an in-flight object — render the distinct held state.
        pending_duplicate_review=bool(
            asset_hit and asset_hit.get("decision") == "duplicate_review"
        ),
    )
    trace = build_ingestion_trace(signals)

    return json_response(
        {
            "connectorId": connector_id,
            "storageUri": storage_uri,
            "outcome": trace.outcome,
            "anchorStage": trace.anchor_stage,
            "noSecrets": trace.no_secrets,
            # Structured link target for the resulting Asset (cross-link).
            "resultingAssetId": signals.resulting_asset_id,
            "steps": [step_to_dict(s) for s in trace.steps],
        }
    )


@app.get("/connectors/<connector_id>/debug/invocations")
@tracer.capture_method
def get_invocation_stream(connector_id: str):
    """Recent Worker invocations for a connector — failure-first, filterable.

    Reads the Worker's structured ``worker.invocation`` log lines via CloudWatch Logs Insights.
    Filters: ``window`` (1h/6h/24h/7d), ``outcome``, ``origin``, ``errorClass``, ``q`` (object-key
    search), ``limit``. Degrades to an empty stream if the log group has no data yet.
    """
    ctx = get_current_context()
    tenant_id = ctx.tenant_id
    metrics.add_metric(name="GetInvocationStream", unit=MetricUnit.Count, value=1)

    connector = repository.get_connector(connector_id, tenant_id)
    if not connector:
        raise NotFoundError(f"Connector {connector_id} not found")

    qs = app.current_event.get_query_string_value
    try:
        limit = min(max(int(qs("limit", "200")), 1), 1000)
    except (ValueError, TypeError):
        limit = 200

    invocations = _invocations_gateway.get_recent_invocations(
        connector,
        window=qs("window", "24h"),
        limit=limit,
        outcome=qs("outcome") or None,
        origin=qs("origin") or None,
        error_class=qs("errorClass") or None,
        object_key_search=qs("q") or None,
    )
    return json_response(
        {
            "connectorId": connector_id,
            "window": qs("window", "24h"),
            "count": len(invocations),
            "invocations": invocations,
        }
    )
