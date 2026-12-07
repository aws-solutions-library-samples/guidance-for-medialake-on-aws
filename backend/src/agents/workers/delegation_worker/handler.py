"""delegation_worker — starts a delegated child run.

Reads the delegation queue and invokes the IAM-inbound runtime on ``live``
with ``{ runId }``. It runs on HEAVY: the invoke returns when the child's run
ends, which its 840 s deadline bounds. A failed invoke ends the child
failed with ``runtime-not-started`` and records a failed run start;
the parent learns it from get_delegation_result.
"""

from __future__ import annotations

import json
import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_runtime = None


def _gateway():
    global _runtime
    if _runtime is None:
        from infra.runtime_gateway import RuntimeGateway

        _runtime = RuntimeGateway()
    return _runtime


def _session_id(run_id: str) -> str:
    return run_id if len(run_id) >= 33 else f"{run_id}{'0' * 33}"[:33]


def start_child(tenant_id: str, run_id: str, *, runtime: Any, runs: Any, fail: Any) -> str:
    """Invoke the child's runtime; return ``started``, ``skipped`` or ``failed``."""
    run = runs.get(run_id, tenant_id=tenant_id)
    if run is None or getattr(run.status, "value", run.status) != "starting":
        return "skipped"  # redelivered, cancelled or already running
    arn = (run.stream or {}).get("runtimeArn") or os.environ.get("WORKFLOW_RUNTIME_ARN", "")
    qualifier = (run.stream or {}).get("qualifier") or "live"
    try:
        response = runtime.invoke_runtime(
            runtime_arn=arn,
            runtime_session_id=_session_id(run_id),
            run_id=run_id,
            qualifier=qualifier,
        )
        body = response.get("response") if isinstance(response, dict) else None
        if body is not None and hasattr(body, "read"):
            body.read()  # wait for the run to finish inside this invoke
    except Exception as exc:  # noqa: BLE001 — a failed start is recorded, never retried blindly
        logger.warning("child invoke failed", extra={"run_id": run_id, "error": type(exc).__name__})
        fail(tenant_id, run_id)
        return "failed"
    return "started"


def _runs():
    from infra.fabric_repositories import RunRepository

    return RunRepository()


def _fail_start(tenant_id: str, run_id: str) -> None:
    from datetime import UTC, datetime

    from domain.runs import RunService

    class _Clock:
        def now_iso(self) -> str:
            return datetime.now(UTC).isoformat().replace("+00:00", "Z")

    runs = _runs()
    run = runs.get(run_id, tenant_id=tenant_id)
    if run is None:
        return
    # Expire the start window now; the sweep ends it failed and records the
    # failed run start in the same write.
    run.runtime_expected_by = _Clock().now_iso()
    runs.put(run)
    from infra.fabric_repositories import ActionRepository, InterruptRepository

    service = RunService(
        runs=runs,
        snapshots=None,
        sessions=None,
        prefs=None,
        actions=ActionRepository(),
        interrupts=InterruptRepository(),
        idempotency=None,
        clock=_Clock(),
        ids=None,
        catalog=None,
    )
    service.sweep_runtime_start(run_id)


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    failures: list[dict[str, str]] = []
    for record in event.get("Records", []):
        try:
            body = json.loads(record.get("body") or "{}")
            outcome = start_child(
                str(body["tenantId"]),
                str(body["runId"]),
                runtime=_gateway(),
                runs=_runs(),
                fail=_fail_start,
            )
            metrics.add_metric(name=f"DelegationStart_{outcome}", unit=MetricUnit.Count, value=1)
        except Exception as exc:  # noqa: BLE001
            logger.exception("delegation message failed", extra={"error": type(exc).__name__})
            failures.append({"itemIdentifier": record.get("messageId", "")})
    return {"batchItemFailures": failures}
