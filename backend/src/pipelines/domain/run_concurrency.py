"""How many runs of one pipeline may be in flight at once.

The pipeline's ``settings.max_concurrent_executions`` is the limit. A trigger node
may declare its own ``max_concurrent_executions`` (``schedule-trigger`` 1.2.0 does;
``0`` there means "no limit of its own"), and a positive one can only LOWER the
pipeline's: every trigger of a pipeline feeds the same queue and the same trigger
Lambda, so there is one in-flight count and the tightest declared bound wins.

The limit is enforced twice at deploy:

- the trigger Lambda's ``MAX_CONCURRENT_EXECUTIONS``: a start that would exceed it
  is re-queued with backoff (``workers/trigger/handler.py``);
- the SQS event source mapping's ``ScalingConfig.MaximumConcurrency``, which caps
  how many trigger invocations run at once, so the count above cannot be raced
  past by many pollers at the same instant.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

#: Both the trigger's ``ListExecutions(maxResults=…)`` count and the event source
#: mapping's ``MaximumConcurrency`` stop at 1000.
MAX_CONCURRENT_EXECUTIONS_LIMIT = 1000

#: AWS accepts an SQS event source mapping ``MaximumConcurrency`` of 2–1000.
ESM_MAXIMUM_CONCURRENCY_MIN = 2


def trigger_node_cap(configuration: Mapping[str, Any] | None) -> int | None:
    """A trigger node's own in-flight cap, or ``None`` when it declares none.

    ``0``, a negative number or a non-number is "none": ``schedule-trigger``
    documents ``0`` as "disables the limit".
    """
    raw = (configuration or {}).get("max_concurrent_executions")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = int(float(raw))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def effective_max_concurrent(pipeline_limit: int, trigger_caps: Iterable[int | None]) -> int:
    """The in-flight limit to deploy: the pipeline's, lowered by any trigger's own cap."""
    caps = [cap for cap in trigger_caps if cap]
    value = min([int(pipeline_limit), *caps])
    return max(1, min(value, MAX_CONCURRENT_EXECUTIONS_LIMIT))


def esm_maximum_concurrency(max_concurrent: int) -> int:
    """The event source mapping ``MaximumConcurrency`` for an in-flight limit.

    Clamped into the 2–1000 AWS accepts. A limit of 1 still gets 2 pollers: the
    trigger's own count holds the line at 1 except when both read it in the same
    instant. Leaving ``ScalingConfig`` unset instead — what a limit of 1 used to
    do — removes the poller cap entirely.
    """
    return max(
        ESM_MAXIMUM_CONCURRENCY_MIN, min(int(max_concurrent), MAX_CONCURRENT_EXECUTIONS_LIMIT)
    )
