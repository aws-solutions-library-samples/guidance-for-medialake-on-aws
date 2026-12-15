"""GET /pipelines/executions/{executionId} — Retrieve a single execution by ID."""

from __future__ import annotations

import os

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from domain.models import Execution
from domain.produced_ref import refs_to_wire
from infra.repositories import ExecutionRepository, _execution_from_item

from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

#: Subjects are canonical platform refs: their OTIO ``timeRange`` children
#: (``start_time``) are never camel-cased at the API edge.
_REF_PRESERVE = frozenset({"timeRange"})

logger = Logger(child=True)
tracer = Tracer()

# ---------------------------------------------------------------------------
# Lazy repository initialization
# ---------------------------------------------------------------------------

_repository: ExecutionRepository | None = None


def _get_repository() -> ExecutionRepository:
    global _repository
    if _repository is None:
        _repository = ExecutionRepository(os.environ["EXECUTIONS_TABLE_NAME"])
    return _repository


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _execution_to_dict(execution: Execution) -> dict:
    """Serialize an Execution domain object to a JSON-safe dict.

    ``produced_assets`` is the single produced-artifact field. There was
    previously also a ``produced[]`` projection carrying the same fact under
    different key names (``repId`` vs ``representationId``); two shapes for one
    fact meant every reader had to know which surface returned which, so the
    projection is gone. ``json_response`` camelCases at the boundary.
    """
    data = execution.model_dump(mode="json")
    data["status"] = str(execution.status.value)
    # Re-serialized through the shared ref serializer so this surface and the
    # list's include=produced hydration emit byte-identical refs.
    data["produced_assets"] = refs_to_wire(execution.produced_assets)
    return data


def _cold_to_dict(cold) -> dict:
    """Serialize a cold read with the SAME shape as a hot execution.

    The archived parent row is rebuilt into the ``Execution`` model and run
    through ``_execution_to_dict``, so a caller sees identical keys whichever tier
    answered. Cold-only facts (steps, completeness) are added alongside, under the
    markers ``ColdReadResult.to_dict`` always used.
    """
    data = _execution_to_dict(_execution_from_item(cold.execution))
    data["steps"] = cold.steps
    data["_cold"] = True
    data["_read_only"] = True
    data["_complete"] = cold.complete
    return data


def _try_cold_read(tenant_id: str, execution_id: str, repo: ExecutionRepository):
    """Attempt a direct-reference cold read; returns a ColdReadResult or None.

    Best-effort: if the cold fetcher is unavailable (e.g. not configured in a
    given environment) we treat it as a miss rather than erroring the request.
    """
    from infra.cold_read import ColdReadError, resolve_cold_execution

    pointer = repo.get_cold_pointer(tenant_id, execution_id)
    if pointer is None:
        return None
    try:
        from infra.cold_store import get_cold_fetcher  # production wiring

        fetcher = get_cold_fetcher()
    except Exception:  # noqa: BLE001 — cold store not wired in this env
        logger.warning("Cold fetcher unavailable; treating as miss")
        return None
    try:
        return resolve_cold_execution(
            tenant_id, execution_id, cold_pointer=pointer, fetcher=fetcher
        )
    except ColdReadError:
        logger.exception("Cold read failed", extra={"execution_id": execution_id})
        return None


# ---------------------------------------------------------------------------
# Route registration
# ---------------------------------------------------------------------------


def register_get_execution_route(app: APIGatewayRestResolver) -> None:
    """Register GET /pipelines/executions/{executionId} route on the given resolver."""

    @app.get("/pipelines/executions/<executionId>")
    @tracer.capture_method
    def get_execution(executionId: str):
        """Return the full execution record with step-level details.

        Point read from DynamoDB via ExecutionRepository.get_execution().
        Returns 404 if the execution does not exist.
        """
        ctx = get_current_context()
        repo = _get_repository()

        execution = repo.get_execution(ctx.tenant_id, executionId)
        if execution:
            return json_response(data=_execution_to_dict(execution), preserve_keys=_REF_PRESERVE)

        # Hot-tier miss → try a direct-reference cold read.
        # Cold records resolve read-only; interactive archive search is out of v1.
        cold = _try_cold_read(ctx.tenant_id, executionId, repo)
        if cold is not None:
            return json_response(data=_cold_to_dict(cold), preserve_keys=_REF_PRESERVE)

        raise NotFoundError(f"Execution {executionId} not found")
