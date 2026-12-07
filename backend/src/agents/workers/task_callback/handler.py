"""task_callback worker Lambda entry point.

Triggered by EventBridge on ``AgentTaskCompleted`` (source ``media-lake.agents``,
published by the outbox relay). Reads the Step Functions token from the run row
and calls SendTaskSuccess / SendTaskFailure to resume the pipeline ``agent-task``
node's parked step.
"""

from aws_lambda_powertools import Logger, Metrics, Tracer

# Absolute import: the worker is packaged with handler.py + logic.py at the zip
# root (entry=.../task_callback, handler="handler.handler"), so `handler` loads
# as a top-level module with no parent package — a relative `from .logic` import
# raises "attempted relative import with no known parent package" at cold start.
try:  # pragma: no cover - the Lambda flat-module context
    from logic import resume_tasks
except ImportError:  # pragma: no cover - exercised by tests loading by path
    from .logic import resume_tasks  # type: ignore[no-redef]

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()


@background_middleware(logger, tracer, metrics)
def handler(event, _context):
    """Handle an AgentTaskCompleted event."""
    # The run and tenant this event is about, on every line.
    from infra.log_keys import bind

    detail = event.get("detail") or {}
    bind(logger, runId=detail.get("run_id"), tenantId=detail.get("tenant_id"))
    return resume_tasks(event)
