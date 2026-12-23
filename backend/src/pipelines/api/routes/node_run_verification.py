"""GET /pipelines/node-runs/{nodeRunId}/verification — sanctioned
execution-mode verification.

The pipelines domain — the owner of the executions table — resolves a
metadata write's TRUE execution mode from the run record itself:
``created_by_run_id == node_run_id`` → strongly-consistent
``NODERUN#{node_run_id}`` pointer row → owning execution record →
``is_test`` / ``draft_id``. Scope owners (Assets, Entities) call this route
instead of reading the executions table directly, so the table's shape stays
a private implementation detail of this domain.

A public route like any other: the authorizer's route table maps it to
``pipelines:read``. The callers are the Assets and Entity services over
SigV4 (``execute-api``) with ``X-Source-Service``, and their seeded ceilings
hold ``pipelines:read``. Tenant scoping flows from the caller's
``X-Tenant-ID`` header via the authorizer's IAM strategy into
``get_current_context()``.

Response is ALWAYS 200 with the verification payload — an unresolvable run
is a legitimate outcome (``verified: false``), not an error; callers fail
closed to ``candidate`` on it. The bounded pointer-lookup retry schedule
lives HERE (server-side): the node's metadata write races the async
NodeRunStarted → pointer ingest (EventBridge → SQS → Lambda), so a short
wait absorbs typical delivery lag in ONE client call instead of client-side
HTTP retries.

"""

from __future__ import annotations

import os
import time
from decimal import Decimal
from typing import Any

from aws_lambda_powertools import Logger, Tracer
from aws_lambda_powertools.event_handler import APIGatewayRestResolver
from infra.repositories import ExecutionRepository

from shared_utilities import get_current_context, json_response

logger = Logger(child=True)
tracer = Tracer()

# ---------------------------------------------------------------------------
# Lazy repository initialization
# ---------------------------------------------------------------------------

_repository: ExecutionRepository | None = None


def _version_number(value: Any) -> int | None:
    """A whole-number pipeline version, or None (``"unknown"``, blank, junk).

    DynamoDB hands numbers back as ``Decimal``; a whole one is a version too.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal) and value == value.to_integral_value():
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _get_repository() -> ExecutionRepository:
    global _repository
    if _repository is None:
        _repository = ExecutionRepository(os.environ["EXECUTIONS_TABLE_NAME"])
    return _repository


#: Bounded pointer-lookup retry schedule (seconds). A miss after the schedule
#: still resolves to ``verified: false`` — the caller fails closed.
_RETRY_WAITS = (0.0, 0.3, 0.6, 1.2)

_UNVERIFIED = {
    "verified": False,
    "isTest": False,
    "isDraft": False,
    "executionId": None,
    "writerRun": None,
}


def register_node_run_verification_route(app: APIGatewayRestResolver) -> None:
    """Register the node-run verification route on the resolver."""

    @app.get("/pipelines/node-runs/<nodeRunId>/verification")
    @tracer.capture_method
    def get_node_run_verification(nodeRunId: str):  # noqa: N803 — path param casing
        """Resolve a node run to its owning execution's true test/draft binding.

        Always returns 200: ``verified: false`` is the fail-closed answer for
        an unknown/unresolvable run, never an error the caller must interpret.
        """
        ctx = get_current_context()
        repo = _get_repository()

        execution_id: str | None = None
        pointer: dict | None = None
        for wait in _RETRY_WAITS:
            if wait:
                time.sleep(wait)
            pointer = repo.get_node_run_pointer(ctx.tenant_id, nodeRunId)
            execution_id = pointer.get("execution_id") if pointer else None
            if execution_id:
                break

        if not execution_id:
            logger.warning(
                "Node-run verification: pointer not found; returning unverified",
                extra={"node_run_id": nodeRunId},
            )
            return json_response(data=dict(_UNVERIFIED))

        execution = repo.get_execution(ctx.tenant_id, execution_id)
        if execution is None:
            logger.warning(
                "Node-run verification: execution record missing; returning unverified",
                extra={"node_run_id": nodeRunId, "execution_id": execution_id},
            )
            return json_response(data=dict(_UNVERIFIED))

        pointer = pointer or {}
        node_id = pointer.get("node_id") or ""
        node_version = pointer.get("node_version") or ""
        # A pointer written before the ingest learnt to refuse non-numeric versions
        # may carry the SDK's literal "unknown"; the execution record is the fallback.
        pipeline_version = _version_number(pointer.get("pipeline_version"))
        if pipeline_version is None:
            pipeline_version = _version_number(execution.pipeline_version)
        # Everything a provenance stamp's ``writerRun`` needs (contract
        # provenance.defs.schema.json): the run, the pipeline as it was named when
        # the run started, and the node that wrote. Snapshots, so the scope owner
        # never calls back for a label.
        writer_run = {
            "executionId": execution_id,
            "nodeRunId": nodeRunId,
            "pipeline": {
                "kind": "pipeline",
                "id": execution.pipeline_id,
                "nameAtWrite": execution.pipeline_name or "",
                **({"version": pipeline_version} if pipeline_version is not None else {}),
            },
            "node": {
                "kind": "node",
                "id": node_id,
                "nameAtWrite": node_id,
                **({"version": node_version} if node_version else {}),
                **({"coordinate": f"{node_id}@{node_version}"} if node_id and node_version else {}),
            },
            **(
                {"nodeInstanceId": pointer["node_instance_id"]}
                if pointer.get("node_instance_id")
                else {}
            ),
            **(
                {"manifestDigest": pointer["manifest_digest"]}
                if pointer.get("manifest_digest")
                else {}
            ),
            "isTest": bool(execution.is_test),
            "isDraft": bool(execution.draft_id),
        }
        return json_response(
            data={
                "verified": True,
                "isTest": bool(execution.is_test),
                "isDraft": bool(execution.draft_id),
                "executionId": execution_id,
                "writerRun": writer_run,
            },
            preserve_keys=frozenset({"writerRun"}),
        )
