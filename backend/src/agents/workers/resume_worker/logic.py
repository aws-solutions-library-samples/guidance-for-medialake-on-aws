"""Agent Fabric — resume worker, pure decision.

When an interrupt is answered on a non-chat run, ``InterruptService.resume``
dispatches to this worker (``via="resume-worker"``). The worker re-invokes the
run's IAM-inbound deployment on the ``live`` endpoint with the run id only
(``invoke_runtime``). If the invoke fails after the worker's retries,
the run is ended failed with ``runtime-not-resumed`` so it never hangs.

Pure: the decision drives the injected runtime gateway and run service; the
handler owns the queue read and the real adapters.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

#: The reason a resume whose runtime does not come back ends the run.
RUNTIME_NOT_RESUMED = "runtime-not-resumed"

#: The endpoint every deployed caller invokes.
LIVE_QUALIFIER = "live"


class RuntimePort(Protocol):
    def invoke_runtime(
        self, *, runtime_arn: str, runtime_session_id: str, run_id: str, qualifier: str
    ) -> Any: ...


class RunFailurePort(Protocol):
    def end_runtime_failure(self, run_id: str, reason: str) -> None: ...


@dataclass
class ResumeOutcome:
    run_id: str
    resumed: bool


def run_id_from_message(message: dict[str, Any]) -> str:
    """Read the run id from a resume SQS message (``{run_id, via}``)."""
    body = message.get("body", "{}")
    parsed = json.loads(body) if isinstance(body, str) else (body or {})
    run_id = parsed.get("run_id") or parsed.get("runId") or ""
    if not run_id:
        raise ValueError("resume message carried no run_id")
    return run_id


def resume_run(
    run_id: str,
    *,
    runtime: RuntimePort,
    runs: RunFailurePort,
    runtime_arn: str,
    runtime_session_id: str,
    qualifier: str = LIVE_QUALIFIER,
) -> ResumeOutcome:
    """Re-invoke the run's pinned runtime, on ``live`` unless it is pinned elsewhere.

     On a failed invoke the run is ended failed with ``runtime-not-resumed``;
    the exception is swallowed because the terminal end is the correct
     outcome and a stuck run is the only thing worse than a failed one.
    """
    try:
        runtime.invoke_runtime(
            runtime_arn=runtime_arn,
            runtime_session_id=runtime_session_id,
            run_id=run_id,
            qualifier=qualifier,
        )
        return ResumeOutcome(run_id=run_id, resumed=True)
    except Exception:  # noqa: BLE001
        runs.end_runtime_failure(run_id, RUNTIME_NOT_RESUMED)
        return ResumeOutcome(run_id=run_id, resumed=False)
