"""Split an utterance list into per-request batches, and wait for all their jobs at once.

Pure arithmetic plus a caller-supplied poll callable. No boto3, no middleware.

WHY THIS NODE EXISTS

The WeSpeaker serving image caps one request at 256 regions, and `voice-embed-submit` refuses
above it with a message that names the remedy: "window the batch upstream rather than
discovering the limit at the model". Nothing did that windowing, so an asset with more than 256
utterances could not be voiceprinted at all. A 61-minute asset has 441.

This is the THIRD per-request ceiling a long asset meets, and the three are independent:

    transcribe  one model job is one 900 s Lambda      -> the per-window fan-out
    align       a span under ~1.7 s fails the stride   -> MIN_SPAN_SECONDS
    embed       256 regions per request                -> this

Same shape as the transcription fan-out, deliberately: batch, submit EVERY batch, then wait on
all of them under one budget. The jobs run concurrently in separate model invocations, so the
wall cost is the slowest batch rather than the sum.

WHY ONE NODE HERE RATHER THAN A MAP

Transcription needed a Map because one window's decode is minutes long, so N windows cannot
share a single Lambda's timeout. Embedding is not like that: a batch is 256 short spans and
returns in seconds to tens of seconds, so even a three-hour asset's ~20 batches fit one
invocation comfortably. Reaching for a Map here would buy per-item retry at the cost of a
planner, a processor and a fold — for a stage whose ceiling is a COUNT, not a clock.

"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

__all__ = [
    "DEFAULT_MAX_WAIT_SECONDS",
    "DEFAULT_POLL_INTERVAL_SECONDS",
    "FAILED_STATUSES",
    "SUCCEEDED_STATUSES",
    "TRANSIENT_FAILURE_MARKERS",
    "BatchError",
    "JobFailed",
    "JobTimedOut",
    "await_jobs",
    "is_transient_failure",
    "merge_items",
    "split_batches",
    "terminal_status",
]

#: How long to wait for every batch's job before giving up.
#:
#: Under the node's 870 s timeout with room for the middleware's own timeout guard (which fires
#: 30 s early) so THIS refusal is what the operator sees rather than a SIGALRM.
DEFAULT_MAX_WAIT_SECONDS: Final = 780.0

#: Seconds between job-status polls. Shorter than the transcription node's 10 s because an
#: embedding batch finishes in seconds to tens of seconds, and a 10 s interval would spend most
#: of the wall waiting past completion rather than working.
DEFAULT_POLL_INTERVAL_SECONDS: Final = 5.0

SUCCEEDED_STATUSES: Final = frozenset({"succeeded", "completed", "success"})
FAILED_STATUSES: Final = frozenset({"failed", "error", "cancelled", "canceled", "timed_out"})

#: Substrings that mark a job failure as worth ANOTHER ATTEMPT rather than final.
#:
#: Identical set to the transcription node's, and for the same live fault: this deployment
#: intermittently signs a request minutes in the future and AWS rejects it. Duplicated rather
#: than imported because these are separate Lambda zips, and gated against drift by
#: ``extensions/nodes/tests/test_transient_markers_agree.py``.
TRANSIENT_FAILURE_MARKERS: Final = (
    "signature not yet current",
    "signature expired",
    "requesttimetooskewed",
    "invalidsignature",
    "rate exceeded",
    "toomanyrequests",
    "throttl",
    "serviceunavailable",
    "service unavailable",
    "connection reset",
    # The Models Service's own deadline: a job it closes as JOB_TIMEOUT "exceeded its deadline
    # without completing. Its worker was lost; resubmit the request." The service says to
    # resubmit, so this is infrastructure. MODEL_TIMEOUT ("did not complete within the function
    # timeout") and a Lambda's "Task timed out" are about the work and stay permanent.
    "job_timeout",
    "worker was lost",
)


class BatchError(ValueError):
    """The batches, or a job's answer about one, cannot be used."""


class JobFailed(BatchError):
    """A batch's job reached a terminal FAILED status.

    Carries the job id and the provider's own reason so the caller can decide whether the
    failure is worth retrying — which for a signature skew or a throttle it is.
    """

    def __init__(self, message: str, *, job_id: str = "", detail: str = "") -> None:
        super().__init__(message)
        self.job_id = job_id
        self.detail = detail


class JobTimedOut(BatchError):
    """A batch's job did not reach a terminal status inside the budget."""


def split_batches(
    regions: list[dict[str, Any]], *, max_per_request: int
) -> list[list[dict[str, Any]]]:
    """Split embeddable regions into batches no larger than the image accepts.

    Order is PRESERVED and contiguous — batch 0 holds the first ``max_per_request`` regions and
    so on. Nothing here reorders or reweights: a region's identity is its ``id``, and the merge
    is keyed on that, so the only thing batching may not do is lose one.

    Splitting by COUNT, not by duration, because the ceiling being respected is a count. The
    image's own length check is per region and unaffected by how many share a request.
    """
    if max_per_request <= 0:
        raise BatchError(f"maxRegionsPerRequest must be positive, got {max_per_request}")
    if not regions:
        return []
    return [regions[i : i + max_per_request] for i in range(0, len(regions), max_per_request)]


def terminal_status(job: Any) -> tuple[str, bool | None]:
    """``(status, is_success)`` for a job document; ``is_success`` is None while running.

    Read from ``status`` or ``state``, at the top level or under ``data`` — the job read goes
    through the API envelope on one path and the raw record on another, and a missing status
    must not read as "still running" forever.
    """
    record = job if isinstance(job, dict) else {}
    inner = record.get("data")
    if isinstance(inner, dict) and ("status" in inner or "state" in inner):
        record = inner
    raw = record.get("status") or record.get("state")
    status = str(raw or "").strip()
    if not status:
        raise BatchError(
            f"job document carries no status or state (keys: {sorted(record)}). Treating that "
            "as 'still running' would poll out the whole budget and report a timeout for what "
            "is really an unreadable response."
        )
    folded = status.lower()
    if folded in SUCCEEDED_STATUSES:
        return status, True
    if folded in FAILED_STATUSES:
        return status, False
    return status, None


def failure_detail(job: Any) -> str:
    """The most specific failure text a job document offers.

    ``result.error.message`` FIRST, because that is where the Models Service puts it:
    ``collect-job.renderJob`` returns a failed job as ``result: {error: {code, message}}``.
    Reading only the top level reports "no error detail" for a failure that named its own cause.
    """
    record = job if isinstance(job, dict) else {}
    inner = record.get("data")
    if isinstance(inner, dict):
        record = {**record, **inner}

    result = record.get("result")
    if isinstance(result, dict):
        error = result.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code")
            if message:
                return str(message)
        elif error:
            return str(error)

    for key in ("error", "errorMessage", "error_message", "failureReason", "reason"):
        value = record.get(key)
        if isinstance(value, dict):
            message = value.get("message") or value.get("code")
            if message:
                return str(message)
        elif value:
            return str(value)
    return "no error detail on the job record"


def is_transient_failure(detail: str) -> bool:
    """Whether a job's failure reason names an infrastructure fault, not a bad request."""
    folded = str(detail or "").lower()
    return any(marker in folded for marker in TRANSIENT_FAILURE_MARKERS)


def await_jobs(
    job_ids: list[str],
    fetch: Callable[[str], Any],
    *,
    sleep: Callable[[float], None],
    now: Callable[[], float],
    max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
) -> dict[str, dict[str, Any]]:
    """Poll every batch's job until all are terminal, or raise. One shared budget.

    All of them together, not one after another: the jobs were submitted before this is called
    so they run concurrently, and waiting together costs the SLOWEST batch while waiting in turn
    costs the sum.

    Every job is fetched once BEFORE any sleep — an embedding batch can finish while this node
    is still cold, and a bad job id must fail immediately rather than after the full budget.
    """
    if not job_ids:
        raise BatchError("no job ids to wait for")
    if any(not job_id for job_id in job_ids):
        raise BatchError("no job id to wait for")
    if max_wait_seconds <= 0:
        raise BatchError(f"maxWaitSeconds must be positive, got {max_wait_seconds}")
    if poll_interval_seconds <= 0:
        raise BatchError(f"pollIntervalSeconds must be positive, got {poll_interval_seconds}")

    started = now()
    polls = 0
    outstanding = list(dict.fromkeys(job_ids))
    done: dict[str, dict[str, Any]] = {}
    last_status: dict[str, str] = dict.fromkeys(outstanding, "unknown")

    while True:
        polls += 1
        still_running: list[str] = []
        for job_id in outstanding:
            job = fetch(job_id)
            status, is_success = terminal_status(job)
            last_status[job_id] = status
            if is_success is True:
                record = job.get("data") if isinstance(job.get("data"), dict) else job
                done[job_id] = {
                    "job": record,
                    "polls": polls,
                    "waited_seconds": round(now() - started, 3),
                }
                continue
            if is_success is False:
                detail = failure_detail(job)
                raise JobFailed(
                    f"batch job {job_id} is {status!r} after {polls} poll(s): {detail}",
                    job_id=job_id,
                    detail=detail,
                )
            still_running.append(job_id)

        outstanding = still_running
        if not outstanding:
            return done

        elapsed = now() - started
        if elapsed + poll_interval_seconds > max_wait_seconds:
            pending = ", ".join(f"{job_id}={last_status[job_id]!r}" for job_id in outstanding)
            raise JobTimedOut(
                f"{len(outstanding)} of {len(job_ids)} batch job(s) still running after "
                f"{elapsed:.1f}s; the budget is {max_wait_seconds}s. Outstanding: {pending}."
            )
        sleep(poll_interval_seconds)


def merge_items(per_batch: list[list[dict[str, Any]]]) -> tuple[list[dict[str, Any]], list[Any]]:
    """Concatenate every batch's items, in batch order. Returns ``(items, duplicate_ids)``.

    Batch order, which is region order, so the merged list is in the same sequence a single
    unbatched request would have returned. ``voice-embed``'s ``merge_results`` keys on ``id``
    and does not depend on order, but preserving it means a human diffing a batched run against
    an unbatched one sees no spurious difference.

    Duplicate ids are REPORTED rather than silently collapsed. Batches are disjoint slices of
    one list, so a duplicate means the batching or the model echoed a region twice — a
    correctness signal, not something to tidy away. The first occurrence wins so the merged
    list stays usable either way.
    """
    merged: list[dict[str, Any]] = []
    seen: set[Any] = set()
    duplicates: list[Any] = []
    for items in per_batch:
        for item in items if isinstance(items, list) else []:
            identifier = item.get("id") if isinstance(item, dict) else None
            if identifier is not None:
                if identifier in seen:
                    duplicates.append(identifier)
                    continue
                seen.add(identifier)
            merged.append(item)
    return merged, duplicates
