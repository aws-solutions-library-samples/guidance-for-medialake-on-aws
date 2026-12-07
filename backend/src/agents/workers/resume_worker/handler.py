"""resume_worker worker Lambda entry point.

Reads the resume queue (the resume port's dispatch for non-chat runs) and
re-invokes each run's IAM-inbound runtime on ``live``. A failed invoke
ends the run failed with ``runtime-not-resumed`` inside the decision, so
the worker only reports a transport failure (a message it could not process at
all) for redelivery.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit

try:  # pragma: no cover - the Lambda flat-module context
    from logic import LIVE_QUALIFIER, resume_run, run_id_from_message
except ImportError:  # pragma: no cover - exercised by tests loading by path
    from .logic import LIVE_QUALIFIER, resume_run, run_id_from_message  # type: ignore[no-redef]

from infra.runtime_gateway import RuntimeGateway

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

#: The Strands IAM-inbound runtime: the fallback for a run with no pinned stream.
#: Chat runs resume from the browser, so this worker never targets the chat runtime.
_TASK_RUNTIME_ARN_ENV = "WORKFLOW_RUNTIME_ARN"

_gateway: RuntimeGateway | None = None


def _runtime() -> RuntimeGateway:
    global _gateway
    if _gateway is None:
        _gateway = RuntimeGateway()
    return _gateway


class _RunFailureAdapter:
    """Ends a run failed with ``runtime-not-resumed``.

    [assumption] Wires ``RunService.sweep_runtime_start`` / ``end_run`` through
    the fabric repositories per deploy; pending that wiring it logs loudly so the
    stuck run is visible rather than silently lost.
    """

    def end_runtime_failure(self, run_id: str, reason: str) -> None:
        logger.error(
            "Resume invoke failed; run must be ended failed",
            extra={"run_id": run_id, "reason": reason},
        )
        metrics.add_metric(name="ResumeRuntimeFailure", unit=MetricUnit.Count, value=1)


def _runs():
    from infra.fabric_repositories import RunRepository

    return RunRepository()


def _pinned_target(run_id: str) -> tuple[str, str]:
    """The runtime and qualifier the run is pinned to.

    The run row's ``stream`` names its pinned deployment's runtime (the delegation
    worker reads the same field), so a LangGraph run resumes on the LangGraph
    runtime. A run with no pinned stream (started before deployments carried one)
    falls back to the Strands IAM-inbound runtime. A read error is raised, so the
    message is redelivered instead of resuming on a runtime the run never used.
    """
    run = _runs().get(run_id)
    stream = (getattr(run, "stream", None) or {}) if run is not None else {}
    arn = str(stream.get("runtimeArn") or "") or os.environ.get(_TASK_RUNTIME_ARN_ENV, "")
    qualifier = str(stream.get("qualifier") or "") or LIVE_QUALIFIER
    return arn, qualifier


def _resume_one(run_id: str) -> None:
    """Resume one run on its pinned runtime's endpoint."""
    runtime_arn, qualifier = _pinned_target(run_id)
    resume_run(
        run_id,
        runtime=_runtime(),
        runs=_RunFailureAdapter(),
        runtime_arn=runtime_arn,
        runtime_session_id=run_id if len(run_id) >= 33 else f"{run_id}{'0' * 33}"[:33],
        qualifier=qualifier,
    )


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """Resume each queued run, returning partial-batch failures."""
    failures: list[dict[str, str]] = []
    for message in event.get("Records", []):
        message_id = message.get("messageId", "")
        try:
            run_id = run_id_from_message(message)
            # This run's lines carry its runId (no stale one from the last).
            from infra.log_keys import bind

            bind(logger, runId=run_id)
            _resume_one(run_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception(
                "Resume message could not be processed; queue will redeliver",
                extra={"message_id": message_id, "error": str(exc)},
            )
            failures.append({"itemIdentifier": message_id})
    return {"batchItemFailures": failures}
