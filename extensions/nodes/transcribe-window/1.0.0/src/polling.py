"""Polling a Models Service job to a terminal state, under one budget, for many jobs at once.

Pure: a caller-supplied ``fetch``, ``sleep`` and ``now``. No boto3, no middleware — so the
wall-clock budget, the terminal-status vocabulary and the transient-failure classification
are testable without a deployment.

NOTE: this file is duplicated between ``transcribe-window`` and ``segment-window``,
deliberately. A node is packaged as its own Lambda zip from its own ``src/``, so there is no
import path between them, and the alternative is promoting it into the shared
node-middleware layer — which reaches neither existing nor new pipelines until the layer, the
PipelinesServiceStack and every pipeline are redeployed in turn. The duplication is gated
byte-for-byte by ``extensions/nodes/tests/test_job_polling_agrees.py``, so the two copies
drifting is a loud failure rather than two fan-outs that wait differently.

WHY IT WAITS BY POLLING RATHER THAN ON A TASK TOKEN

The platform's sanctioned wait is ``wait-for-async-job``, a ``.waitForTaskToken`` node. It
cannot be used inside a Map processor, for two reasons that are both in the compiler rather
than in this module:

* ``sfn_generator._build_map_items_states`` injects ``taskToken.$`` only when the processor
  ``_is_approval(...)`` — i.e. HUMAN_APPROVAL. A ``task_token`` processor is declared
  Map-eligible by ``_MAP_ELIGIBLE_PATTERNS`` but is compiled with the plain
  ``lambda:invoke`` shape and no token, so it raises on every iteration.
* The async-job router writes a completed job's ``output.json`` to the NODE's shared prefix.
  Under a Map every iteration shares that key, so N windows would overwrite one document and
  every window would read the last one's result.

Fixing both is the right end state and is recorded as such; it spans the pipelines compiler,
the node middleware and the async-job router, and would change the wait path every existing
async node depends on. Polling a job the node submitted itself needs none of that.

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
    "JobError",
    "JobFailed",
    "JobTimedOut",
    "await_job",
    "await_jobs",
    "is_transient_failure",
    "terminal_status",
]

#: How long to wait for this window's job before giving up.
#:
#: Under the node's 870 s timeout with room for the middleware's own timeout guard (which
#: fires 30 s early) so THIS refusal is what the operator sees, not a SIGALRM.
DEFAULT_MAX_WAIT_SECONDS: Final = 780.0

#: Seconds between job-status polls. 10 s costs ~78 requests on the worst-case wait, which
#: is negligible against a decode, and bounds the overshoot past completion to 10 s.
DEFAULT_POLL_INTERVAL_SECONDS: Final = 10.0

#: Terminal job statuses. Matched case-insensitively; both vocabularies are accepted
#: because the Models Service and its EventBridge detail have historically differed in case
#: and the pipelines router already tolerates both.
SUCCEEDED_STATUSES: Final = frozenset({"succeeded", "completed", "success"})
FAILED_STATUSES: Final = frozenset({"failed", "error", "cancelled", "canceled", "timed_out"})


class JobError(ValueError):
    """The job, or its answer, cannot be used. Base of every error this module raises."""


class JobFailed(JobError):
    """The job reached a terminal FAILED status.

    Carries the job id and the provider's own reason so the caller can decide whether the
    failure is worth retrying — which for a signature skew or a throttle it is, and for a
    model that cannot decode the audio it is not.
    """

    def __init__(self, message: str, *, job_id: str = "", detail: str = "") -> None:
        super().__init__(message)
        self.job_id = job_id
        self.detail = detail


class JobTimedOut(JobError):
    """The job did not reach a terminal status inside the budget."""


def terminal_status(job: Any) -> tuple[str, bool | None]:
    """``(status, is_success)`` for a job document; ``is_success`` is None while running.

    The status is read from ``status`` or ``state``, at the top level or nested under
    ``data`` — the job read goes through the API envelope on one path and the raw record on
    another, and a missing status must not read as "still running" forever.
    """
    record = job if isinstance(job, dict) else {}
    inner = record.get("data")
    if isinstance(inner, dict) and ("status" in inner or "state" in inner):
        record = inner
    raw = record.get("status") or record.get("state")
    status = str(raw or "").strip()
    if not status:
        raise JobError(
            f"job document carries no status or state (keys: {sorted(record)}). Treating "
            "that as 'still running' would poll until the budget expired and report a "
            "timeout for what is really an unreadable response."
        )
    folded = status.lower()
    if folded in SUCCEEDED_STATUSES:
        return status, True
    if folded in FAILED_STATUSES:
        return status, False
    return status, None


def await_job(
    job_id: str,
    fetch: Callable[[str], Any],
    *,
    sleep: Callable[[float], None],
    now: Callable[[], float],
    max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
) -> dict[str, Any]:
    """Poll one job until it is terminal, or raise.

    A single-job convenience over :func:`await_jobs`, so a caller with one window has no
    dictionary to unpack. All the behaviour is there.
    """
    return await_jobs(
        [job_id],
        fetch,
        sleep=sleep,
        now=now,
        max_wait_seconds=max_wait_seconds,
        poll_interval_seconds=poll_interval_seconds,
    )[job_id]


def await_jobs(
    job_ids: list[str],
    fetch: Callable[[str], Any],
    *,
    sleep: Callable[[float], None],
    now: Callable[[], float],
    max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
    poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
) -> dict[str, dict[str, Any]]:
    """Poll every job until all are terminal, or raise. One shared budget.

    WHY ALL OF THEM UNDER ONE BUDGET, AND NOT ONE AFTER ANOTHER

    This is the difference between working and not, and it is the whole reason the caller
    submits every window before waiting on any of them. The jobs decode CONCURRENTLY in
    separate model Lambdas, so waiting on them together costs the SLOWEST window. Awaiting
    them one at a time would cost the SUM: four windows at ~400 s each is 1600 s against
    this node's 870 s ceiling, so the fan-out would reliably time out on exactly the assets
    it exists to handle.

    ``sleep`` and ``now`` are injected so the budget is testable without elapsing it.

    Every job is fetched once BEFORE any sleep: a short window can finish while this node is
    still cold, and a bad job id must fail immediately rather than after the full budget.

    Raises:
        JobFailed: a job reached a terminal failure. Raised as soon as it is seen — the
            remaining windows could only produce a transcript with a hole in it — and the
            message names the job so the window is identifiable.
        JobTimedOut: the budget expired with jobs still running. The message names how many
            and their last statuses, because "which of my windows was still going" is the
            first question asked of a fan-out that timed out.
    """
    if not job_ids:
        raise JobError("no job ids to wait for")
    if any(not job_id for job_id in job_ids):
        raise JobError("no job id to wait for")
    if max_wait_seconds <= 0:
        raise JobError(f"maxWaitSeconds must be positive, got {max_wait_seconds}")
    if poll_interval_seconds <= 0:
        raise JobError(f"pollIntervalSeconds must be positive, got {poll_interval_seconds}")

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
                detail = _failure_detail(job)
                raise JobFailed(
                    f"job {job_id} is {status!r} after {polls} poll(s): {detail}",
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
                f"{len(outstanding)} of {len(job_ids)} job(s) still running after "
                f"{elapsed:.1f}s; the budget is {max_wait_seconds}s. Outstanding: {pending}. "
                "A window whose speech content approaches the model Lambda's 900s ceiling "
                "will do this, and so will more windows than the Models Service will run at "
                "once — lower the planner's windowSeconds, or raise maxWaitSeconds if the "
                "node's own timeout allows it."
            )
        sleep(poll_interval_seconds)


def _failure_detail(job: Any) -> str:
    """The most specific failure text a job document offers.

    ``result.error.message`` FIRST, because that is where the Models Service actually puts it:
    ``collect-job.renderJob`` returns a failed job as ``result: {error: {code, message}}``.
    Reading only the top level reported "no error detail on the job record" for a failure that
    named its own cause precisely — a wasted diagnosis, and worse, it made the failure look
    unclassifiable when it was not.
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


#: Substrings that mark a job failure as worth ANOTHER ATTEMPT rather than final.
#:
#: All infrastructure, none about the audio. The signature cases are the live one: this
#: deployment intermittently signs a request several minutes in the future — measured at +324 s
#: and +5m17s on two different 61-minute runs — and AWS rejects it. It is per-container and
#: transient: 7 to 8 of 11-13 windows succeed in the same run while one fails, so the same
#: window submitted again almost always lands on a healthy container.
#:
#: Matched on the message because that is what the service gives us. The alternative — treating
#: every failure as retryable — would re-run a model that genuinely cannot decode the audio and
#: turn one clear error into three.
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


def is_transient_failure(detail: str) -> bool:
    """Whether a job's failure reason names an infrastructure fault, not a bad request."""
    folded = str(detail or "").lower()
    return any(marker in folded for marker in TRANSIENT_FAILURE_MARKERS)
