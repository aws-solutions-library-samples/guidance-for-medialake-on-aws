"""Per-state Lambda cost for one Step Functions execution.

The arithmetic behind ``pipeline-usage-tracking``, ported from Media2Cloud V6's
``StateUsageTracking`` (``states/usage_tracking/lambda_function.py`` in its deployed
image). Pure functions over plain dicts: no boto3, no I/O, so the pricing and the history
folding are testable without an execution to read.

WHAT THE HISTORY GIVES YOU, AND WHAT IT DOES NOT

Step Functions records ``LambdaFunctionScheduled`` / ``LambdaFunctionSucceeded`` /
``LambdaFunctionFailed`` / ``LambdaFunctionTimedOut`` per task attempt, each carrying a
timestamp and an id chain back to the state that scheduled it. It does NOT record billed
duration, memory or architecture:

* **Billed duration is APPROXIMATED** as succeeded-minus-scheduled, which is m2cv6's
  choice and is a slight OVER-estimate — it includes Step Functions' own scheduling
  overhead (tens of milliseconds). Named in the output as ``billed_sec_source`` so a
  reader is not misled into treating it as the figure on the invoice.
* **Memory and architecture come from the function's own configuration**, which the
  caller resolves and passes in. They are a property of the function at read time, so a
  reconfigured function reprices history it did not run under. Also recorded.

A MAP STATE IS MANY ATTEMPTS UNDER ONE NAME. Each iteration emits its own
scheduled/succeeded pair, so costs SUM across iterations while wall time is the
max — summing wall time would claim a fan-out took as long as its parts serially.

"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final

__all__ = [
    "ARM64",
    "PRICING",
    "X86_64",
    "estimate_cost",
    "fold_history",
    "summarise",
]

X86_64: Final = "x86_64"
ARM64: Final = "arm64"

#: us-east-1 Lambda pricing, matching m2cv6's table exactly so the two agree on a run.
#:
#: These are REGION-SPECIFIC and this table is us-east-1's. A deployment elsewhere prices
#: slightly differently, which is why the output records ``pricing_region`` rather than
#: presenting the number as universal. arm64 is ~20% cheaper per GB-second, which is why
#: the architecture has to be resolved rather than assumed.
PRICING: Final[dict[str, dict[str, float]]] = {
    X86_64: {"per_gb_second": 0.0000166667, "per_request": 0.0000002},
    ARM64: {"per_gb_second": 0.0000133334, "per_request": 0.0000002},
}

#: The region ``PRICING`` was taken from, published alongside every figure.
PRICING_REGION: Final = "us-east-1"

#: How ``total_billed_sec`` was obtained, published so it is not read as invoice truth.
BILLED_SEC_SOURCE: Final = "succeeded_minus_scheduled_from_execution_history"

_SCHEDULED: Final = "LambdaFunctionScheduled"
_STARTED: Final = "LambdaFunctionStarted"
_SUCCEEDED: Final = "LambdaFunctionSucceeded"
_FAILED: Final = "LambdaFunctionFailed"
_TIMED_OUT: Final = "LambdaFunctionTimedOut"
_ENTERED: Final = "TaskStateEntered"

_TERMINAL: Final = frozenset({_SUCCEEDED, _FAILED, _TIMED_OUT})


def _epoch(value: Any) -> float:
    """A history timestamp as a UTC epoch float.

    boto3 hands back ``datetime``; a serialised fixture hands back a number or an ISO
    string. All three are accepted because the fixtures in the tests are the honest way to
    exercise the folding, and requiring boto3's exact type would make them untestable.
    """
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    raise TypeError(f"unusable history timestamp: {value!r}")


def estimate_cost(
    *,
    memory_mb: int,
    duration_sec: float,
    architecture: str,
    invocations: int = 1,
) -> float:
    """Estimated USD for ``invocations`` totalling ``duration_sec`` billed seconds.

    ``duration_sec`` is ALREADY SUMMED across the invocations, matching m2cv6's contract —
    a Map state's cost is the sum of its iterations, so passing a per-invocation figure
    here would under-count a fan-out by its iteration count.

    An unknown architecture prices as x86_64, the more expensive of the two, so an
    unresolved configuration over-states rather than under-states the bill.
    """
    price = PRICING.get(architecture, PRICING[X86_64])
    compute = (memory_mb / 1024.0) * duration_sec * price["per_gb_second"]
    requests = invocations * price["per_request"]
    return round(compute + requests, 8)


def fold_history(events: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group a raw execution history into per-STATE Lambda attempts.

    Returns ``{state_name: [{scheduled, ended, failed, resource}, ...]}``.

    The id chain is what makes this possible. A ``LambdaFunctionScheduled`` event names no
    state, so its owning state is found by walking ``previousEventId`` back to the nearest
    ``TaskStateEntered``. Attributing by "the most recent state entered" instead breaks on
    a Map, where several iterations interleave — which is exactly the case that matters
    here, since the whole point of the fan-out is concurrency.

    An attempt with no terminal event is kept and marked ``ended=None``: this node runs as
    the LAST state, so its own invocation is always mid-flight and dropping unterminated
    attempts would silently omit it.
    """
    by_id: dict[int, dict[str, Any]] = {}
    for event in events:
        event_id = event.get("id")
        if event_id is not None:
            by_id[int(event_id)] = event

    def owning_state(event: dict[str, Any]) -> str | None:
        """Walk back to the nearest TaskStateEntered and return its state name."""
        seen: set[int] = set()
        cursor: dict[str, Any] | None = event
        while cursor is not None:
            previous = cursor.get("previousEventId")
            if previous in (None, 0):
                return None
            previous_id = int(previous)
            if previous_id in seen:
                # A malformed history would otherwise spin here forever.
                return None
            seen.add(previous_id)
            cursor = by_id.get(previous_id)
            if cursor is None:
                return None
            if cursor.get("type") == _ENTERED:
                details = cursor.get("stateEnteredEventDetails") or {}
                name = details.get("name")
                return str(name) if name else None
        return None

    attempts: dict[str, list[dict[str, Any]]] = {}
    # scheduled event id -> the attempt record, so its terminal event can complete it.
    pending: dict[int, dict[str, Any]] = {}

    for event in events:
        kind = event.get("type")
        if kind == _SCHEDULED:
            state = owning_state(event)
            if state is None:
                continue
            details = event.get("lambdaFunctionScheduledEventDetails") or {}
            record = {
                "scheduled": _epoch(event["timestamp"]),
                "ended": None,
                "failed": False,
                "resource": details.get("resource"),
            }
            attempts.setdefault(state, []).append(record)
            pending[int(event["id"])] = record
            continue

        if kind in _TERMINAL:
            # The terminal event chains back through Started to its Scheduled event.
            cursor: dict[str, Any] | None = event
            record: dict[str, Any] | None = None
            hops = 0
            while cursor is not None and hops < 4:
                previous = cursor.get("previousEventId")
                if previous in (None, 0):
                    break
                record = pending.get(int(previous))
                if record is not None:
                    break
                cursor = by_id.get(int(previous))
                hops += 1
            if record is None:
                continue
            record["ended"] = _epoch(event["timestamp"])
            record["failed"] = kind in (_FAILED, _TIMED_OUT)

    return attempts


def summarise(
    attempts: dict[str, list[dict[str, Any]]],
    configs: dict[str, dict[str, Any]],
    *,
    self_state: str | None = None,
    self_elapsed_sec: float = 0.0,
) -> list[dict[str, Any]]:
    """Per-state rows, priced.

    Args:
        attempts: From :func:`fold_history`.
        configs: ``{resource_arn: {"memory_mb": int, "architecture": str}}``. A resource
            with no entry prices at 128 MB / x86_64 and is flagged ``config_resolved:
            False`` — a missing configuration must not silently price as free.
        self_state: This node's own state name. Its terminal event does not exist yet, so
            its duration is measured inside the handler and passed here.
        self_elapsed_sec: Measured elapsed seconds for this node's own invocation.

    Returns rows ordered by first scheduling, so the list reads in execution order.
    """
    rows: list[dict[str, Any]] = []

    for state, records in attempts.items():
        durations: list[float] = []
        incomplete = 0
        for record in records:
            if record["ended"] is not None:
                durations.append(max(0.0, record["ended"] - record["scheduled"]))
            elif state == self_state:
                durations.append(max(0.0, self_elapsed_sec))
            else:
                incomplete += 1

        resource = next((r["resource"] for r in records if r.get("resource")), None)
        config = configs.get(str(resource), {})
        resolved = bool(config)
        memory_mb = int(config.get("memory_mb") or 128)
        architecture = str(config.get("architecture") or X86_64)

        total_billed = round(sum(durations), 3)
        # Wall time is the MAX, not the sum: a Map's iterations overlap, and summing would
        # claim a fan-out took as long as its parts run serially.
        wall = round(max(durations), 3) if durations else 0.0

        rows.append(
            {
                "state": state,
                "lambda_arn": resource,
                "architecture": architecture,
                "memory_mb": memory_mb,
                "config_resolved": resolved,
                "invocations": len(records),
                # Attempts that ended in a failure or a timeout. Non-zero is NORMAL for a
                # state whose ASL Retry re-invokes it; surfaced so a reader can see why a
                # state's billed time exceeds its wall time.
                "retried": sum(1 for r in records if r["failed"]),
                "incomplete": incomplete,
                "wall_sec": wall,
                "total_billed_sec": total_billed,
                "estimated_cost": estimate_cost(
                    memory_mb=memory_mb,
                    duration_sec=total_billed,
                    architecture=architecture,
                    invocations=len(records),
                ),
                "first_scheduled": min(r["scheduled"] for r in records),
            }
        )

    rows.sort(key=lambda row: row["first_scheduled"])
    for row in rows:
        del row["first_scheduled"]
    return rows
