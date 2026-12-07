"""Cross-domain cost reads — the only place allowed to look across every domain.

WHY THIS LIVES IN PLATFORM_OPS
------------------------------
Every domain records the cost of what IT consumed into ITS OWN store. Answering
"which agent, pipeline or prompt is costing me the most" is inherently
cross-domain, so exactly one place is allowed to look across all of them — and it
looks at the PUBLISHED Iceberg exports, never at another domain's operational
store. Reading an export is reading a contract, which is what keeps this from
violating domain ownership.

This surface is READ-ONLY in the strongest available sense: the Lambda's role is
granted the cost read statements from one definition on the CostAnalytics
construct — the same set the reconciler's own reader role gets — and that set
contains no write permission on any domain namespace and cannot commit an Iceberg
snapshot even if a query were malformed.

TWO ENDPOINTS, TWO DIFFERENT QUESTIONS
--------------------------------------
``GET /platform/cost`` answers "where did the money go" — the conformed,
deduplicated breakdown by domain and dimension.

``GET /platform/cost/reconciliation`` answers "should I believe the number above"
— what we computed, what AWS billed, the drift between them, and how many facts
could not be priced. A cost dashboard without that second question is a number
with no error bar, and until now the drift lived only in a CloudWatch alarm and an
SNS topic, so nobody looking at spend could see whether it reconciled.

WHY THE BREAKDOWN IS QUERIED, NOT MATERIALISED
----------------------------------------------
The query IS the merge. A materialised rollup would be a second source of truth
for money, which reintroduces exactly the drift this design exists to prevent —
two dashboards disagreeing and no way to say which is right.

The deduplication on ``(fact_id, dimension)`` is not defensive: two domains can
describe the same unit of work, and ``fact_id`` is a deterministic hash of
(tenant, unit of work, dimension) precisely so those collapse to one row instead
of double-counting.

NOTE ON LATENCY. These are Athena queries over Iceberg, so they take seconds, not
milliseconds. That is why the frontend treats them as an explicitly requested
report rather than something it polls.
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from handler import app, tracer
from services.cost_analytics import ConformedCostQuery, CostQueryError, ReconciliationReader

from auth import require_observability_access, require_platform_admin
from shared_utilities import error_response, json_response

logger = Logger(child=True)

#: Athena identifiers, from the CostAnalytics construct. Configuration rather
#: than derived here so pointing this at another catalog is a deployment change.
_CATALOG = os.environ.get("COST_CATALOG", "")
_DATABASES = [d.strip() for d in os.environ.get("COST_DATABASES", "").split(",") if d.strip()]
_TABLE = os.environ.get("COST_TABLE", "cost_facts")
_WORKGROUP = os.environ.get("COST_WORKGROUP", "")

#: CloudWatch namespace the reconciler publishes into, and the service dimension
#: it attaches. Must match PlatformCost in infra/constants or the drift read finds
#: no metric — the same trap the alarms hit.
_METRIC_NAMESPACE = os.environ.get("COST_METRIC_NAMESPACE", "MediaLake/PlatformOps")
_RECONCILER_SERVICE = os.environ.get("COST_RECONCILER_SERVICE", "cost-reconciler")

#: The reconciler Lambda to invoke for an on-demand run. Empty when the
#: deployment has no reconciler, which the POST reports rather than 500s on.
_RECONCILER_FUNCTION = os.environ.get("COST_RECONCILER_FUNCTION", "")

_LAMBDA: Any | None = None


def _lambda_client() -> Any:
    """Per-container Lambda client, built on first use.

    Constructed lazily rather than at import so a cold start completes before any
    network call — the same rule the rest of these routes follow.
    """
    global _LAMBDA
    if _LAMBDA is None:
        _LAMBDA = boto3.client("lambda")
    return _LAMBDA


@app.get("/platform/cost")
@tracer.capture_method
def get_cross_domain_cost():
    """Conformed cost across every publishing domain, deduplicated.

    Query string: ``from`` / ``to`` as ISO dates (half-open, ``to`` exclusive),
    and optional ``groupBy`` of ``domain`` (default) or ``dimension``.

    The window is REQUIRED to be bounded. An unbounded scan of the cold tier is
    both slow and expensive, and a dashboard that silently reads all of history is
    how an Athena bill surprises somebody.
    """
    ctx = require_observability_access()
    params = app.current_event.query_string_parameters or {}

    query = ConformedCostQuery(
        catalog=_CATALOG,
        databases=_DATABASES,
        table=_TABLE,
        workgroup=_WORKGROUP,
    )
    try:
        result = query.breakdown(
            tenant_id=ctx.tenant_id,
            start=str(params.get("from") or ""),
            end=str(params.get("to") or ""),
            group_by=str(params.get("groupBy") or "domain"),
        )
    except CostQueryError as exc:
        # The cold tier is a DEPLOYMENT PREREQUISITE, not a runtime guarantee:
        # Athena can only read it once the account-level ``s3tablescatalog``
        # federated Glue catalog exists (an account singleton — see
        # ColdTierBucket.register_glue_catalog), and the workgroup/publishers must
        # be configured. When any of that is absent the query fails, and letting
        # it escape produced a bare 502 "Internal server error" — which tells an
        # operator nothing and looks identical to a broken service.
        #
        # Reported as 503 with a typed code so the client can say WHICH
        # dependency is missing. Deliberately NOT a 200 with zeros: a fabricated
        # $0 total would read as "nothing was spent", the exact false-confidence
        # failure this cost surface exists to prevent.
        logger.warning(
            "Cross-domain cost read unavailable",
            extra={"reason": str(exc), "catalog": _CATALOG, "workgroup": _WORKGROUP},
        )
        return error_response(
            503,
            "COST_STORE_UNAVAILABLE",
            f"The cost store could not be queried: {exc}",
        )
    return json_response(result)


@app.get("/platform/cost/reconciliation")
@tracer.capture_method
def get_cost_reconciliation():
    """The most recent reconciliation verdict: computed vs billed, and the drift.

    Read from the reconciler's published metrics rather than from a table, because
    the reconciler deliberately writes nothing — it is a read-only auditor, and
    giving it a store to write would make it capable of altering the evidence it
    reports on.
    """
    require_observability_access()
    reader = ReconciliationReader(
        namespace=_METRIC_NAMESPACE,
        service=_RECONCILER_SERVICE,
    )
    return json_response(reader.latest())


@app.post("/platform/cost/reconciliation")
@tracer.capture_method
def run_cost_reconciliation():
    """Run the reconciler NOW instead of waiting for the schedule.

    Safe to expose as a button because the reconciler writes NOTHING — no table,
    no export, no domain store; its only outputs are a metric and a log line — so
    an extra run cannot corrupt or double-count anything. It also never raises on
    unavailable inputs, so a manual run cannot leave a failed invocation behind.

    Invoked ASYNCHRONOUSLY (``Event``) and answered 202: the run performs a Cost
    Explorer request and an Athena scan over Iceberg, which takes far longer than
    an API round trip. The client polls the GET above until a verdict appears.

    Gated on ``require_platform_admin`` rather than the observability read that
    guards the GETs: this SPENDS money (one Cost Explorer request per run) and is
    an action, not a read.
    """
    require_platform_admin()

    if not _RECONCILER_FUNCTION:
        # Configuration, not a user error: the API cannot invoke a function whose
        # name it was never told. Say which knob is missing rather than 500ing.
        logger.error("Reconciler function name is not configured")
        return error_response(
            503,
            "RECONCILER_NOT_CONFIGURED",
            "No cost reconciler is configured for this deployment.",
        )

    try:
        _lambda_client().invoke(
            FunctionName=_RECONCILER_FUNCTION,
            InvocationType="Event",
        )
    except ClientError as exc:
        logger.exception("Could not start the cost reconciler")
        return error_response(
            502,
            "RECONCILER_START_FAILED",
            f"The cost reconciler could not be started: {exc}",
        )

    logger.info("Cost reconciliation requested on demand")
    return json_response(
        {
            "status": "started",
            "message": (
                "Reconciliation started. It reads the most recently settled window, "
                "so results appear here within a minute or two."
            ),
        },
        status_code=202,
    )
