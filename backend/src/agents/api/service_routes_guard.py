"""Service binding for the agents service routes.

``POST /agents/runs/{runId}/context``, ``POST /agents/runs/{runId}/events``
and ``POST /agents/tasks`` are served by ``/agents/{proxy+}`` and authorized
by the shared custom authorizer's IAM strategy, which names the service from the
SigV4 call's ``X-Source-Service`` and grants the route's service-only capability
only if that service's seeded ceiling holds it. The shared ``api_middleware``
installs the result as the request context; this module checks it before any
route code runs and installs the route's own context (so route code still
reads only ``get_current_context()``):

  * context/events accept only the ``agents-run-contract`` service (both
    AgentCore runtimes). The authorizer took its tenant from the run; the Lambda
    finds the run through the lookup, refuses a run whose tenant is not the
    authorizer's, and installs the ``agents-runtime`` context with the run's
    tenant and actor. A run the lookup does not have yet is answered 503
    Retry-After, which the adapter retries.
  * tasks accept only the ``pipeline-node`` service (the agent-task node).
    The authorizer's tenant (``X-Tenant-ID``) must be non-empty and equal the
    body's ``tenantId``; the context is ``agent-task-node`` for that tenant.

A user token, an API key, a gateway call and any other service are refused with
``ACTOR_MISMATCH`` (403). Mirrors the teams guard
(``backend/src/teams/api/agents_service_guard.py``).
"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger
from domain.errors import FabricError, FabricErrorCode

from shared_utilities import get_current_context
from shared_utilities.request_context import RequestContext, set_request_context

logger = Logger(child=True)

# Principal ids the routes install (contract "Service principals").
PRINCIPAL_AGENTS_RUNTIME = "agents-runtime"
PRINCIPAL_AGENT_TASK_NODE = "agent-task-node"

# Service ids the custom authorizer's IAM strategy emits for the callers.
SERVICE_RUN_CONTRACT = "agents-run-contract"
SERVICE_PIPELINE_NODE = "pipeline-node"


def _actor_mismatch(message: str) -> FabricError:
    return FabricError(FabricErrorCode.ACTOR_MISMATCH, message, http_status=403)


def _service_caller(expected_service: str) -> RequestContext:
    """The authorizer's context, if it is ``expected_service`` via the IAM strategy."""
    ctx = get_current_context()
    strategy = str((ctx.raw_claims or {}).get("authStrategy") or "")
    if not ctx.is_service or strategy != "iam" or ctx.principal_id != expected_service:
        logger.warning(
            "Refusing agents service route: wrong caller",
            extra={
                "expected": expected_service,
                "principal_type": ctx.principal_type,
                "principal_id": ctx.principal_id,
                "auth_strategy": strategy,
            },
        )
        raise _actor_mismatch(f"this route is restricted to the {expected_service} service")
    return ctx


def bind_runtime_context(
    event: dict,  # noqa: ARG001 — kept: the routes' call signature
    run_id: str,
    *,
    runs_repo: Any,
) -> RequestContext:
    """Bind a context/events caller to the run it writes to.

    Requires the ``agents-run-contract`` service, finds the run with the run-index
    lookup (the caller knows only the run id), refuses unless the run's tenant
    is the authorizer's, and builds the request context from the run's tenant
    and actor.
    """
    caller = _service_caller(SERVICE_RUN_CONTRACT)

    projected = runs_repo.lookup(run_id)
    if projected is None:
        # Index lag, not a caller fault: retryable.
        raise FabricError(
            FabricErrorCode.RUN_NOT_OPEN,
            "run not found yet; retry",
            http_status=503,
            retryable=True,
        )
    tenant_id = projected.get("tenant_id") or ""
    if not tenant_id or tenant_id != (caller.tenant_id or ""):
        logger.warning("Refusing runtime route: the run's tenant is not the caller's")
        raise _actor_mismatch("the run belongs to another tenant than the caller's")
    run = runs_repo.get(run_id, tenant_id=tenant_id)
    if run is None:
        raise FabricError(
            FabricErrorCode.RUN_NOT_OPEN,
            "run not found yet; retry",
            http_status=503,
            retryable=True,
        )

    actor = getattr(run, "actor", {}) or {}
    ctx = RequestContext(
        tenant_id=tenant_id,
        user_id=actor.get("id") or "",
        principal_type="service",
        principal_id=PRINCIPAL_AGENTS_RUNTIME,
    )
    set_request_context(ctx)
    return ctx


def bind_task_node_context(
    event: dict,  # noqa: ARG001 — kept: the routes' call signature
    *,
    declared_tenant_id: str,
) -> RequestContext:
    """Bind a ``POST /agents/tasks`` caller to its tenant.

    Requires the ``pipeline-node`` service and an authorizer tenant equal to the
    body's ``tenantId`` (ACTOR_MISMATCH otherwise). The actor is the pipeline.
    """
    caller = _service_caller(SERVICE_PIPELINE_NODE)

    tenant_id = (caller.tenant_id or "").strip()
    if not tenant_id or declared_tenant_id != tenant_id:
        raise _actor_mismatch("the request tenantId does not match the caller's tenant")

    ctx = RequestContext(
        tenant_id=tenant_id,
        user_id="",
        principal_type="service",
        principal_id=PRINCIPAL_AGENT_TASK_NODE,
    )
    set_request_context(ctx)
    return ctx


def current_is_service() -> None:
    """Assert the current context is a service principal (defence in depth)."""
    if not get_current_context().is_service:
        raise _actor_mismatch("this route is restricted to the service principal")
