"""SFN ``GetExecutionHistory`` → normalized step lifecycle entries.

Production wiring for :class:`SfnHistorySource` (see the execution_reconciler /
execution_event_processor terminal step-ingest path). Used ON DEMAND at terminal
time (never on the hot ingest path): given an execution ARN, fetch the full SFN
execution history and reduce it to one normalized entry per state — the same
canonical shape the CloudWatch-Logs ingest (``sfn_events_ingest``) produces:

    {"step_name", "status", "epoch",
     "start_time"?, "end_time"?, "error_type"?, "error_message"?,
     "branch_taken"?, "item_count"?}

``status`` is left as the raw SFN event-type token (e.g. ``"TaskSucceeded"``) so
the caller normalizes it via :func:`domain.models.normalize_node_status` at its
boundary — matching the reconciler's contract and its unit tests.

State-name resolution: SFN history entries carry the state name inside a
type-specific ``*EventDetails`` object (``stateEnteredEventDetails``,
``stateExitedEventDetails``, ``taskFailedEventDetails`` sometimes lacks a name,
etc.). We track the most-recently-entered state name so terminal events that
omit it (TaskSucceeded/TaskFailed) still attribute to the right step.

Redrive epochs: a Resume (``RedriveExecution``) appends to the SAME history,
behind an ``ExecutionRedriven`` event whose ``redriveCount`` numbers the new
attempt. Step rows are keyed by that epoch, and the vended-log
ingest stamps every row and event with it, so this reduction yields one entry
per ``(state, epoch)``: a state that failed in epoch 0 and succeeded in epoch 1
is two entries, each citing evidence from its own epoch. Folding both into one
epoch-0 entry made the fill cite epoch-1 events under epoch 0, which the
coverage check (keyed on ``(epoch, source_event_id)``) could never match.

Read cost: the terminal path asks only for the epoch the status-change event
reports (``since_epoch``), read newest-first and stopped at the event that
opens the epoch. Re-reading the whole history on every terminal event made a
much-redriven execution (2,447 redrives, 5,115 events) cost tens of thousands of
``GetExecutionHistory`` calls. Every read uses 1,000-event pages and a page cap.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: Events per ``GetExecutionHistory`` call (the API maximum). The default page
#: is 100 events, which made a 5,000-event history cost 52 calls per read.
HISTORY_PAGE_SIZE = 1000

#: Hard cap on pages per read. SFN caps a history at 25,000 events, so 25 pages
#: of 1,000 covers any full history; the cap is a backstop so one execution can
#: never cause an unbounded run of calls from a single read.
MAX_HISTORY_PAGES = 25

#: Events that open a redrive epoch; a current-epoch read stops at the first one
#: it meets reading newest-first.
_EPOCH_BOUNDARY_EVENT_TYPES: frozenset[str] = frozenset({"ExecutionRedriven", "ExecutionStarted"})

#: ``since_epoch`` value meaning "the current epoch, whatever its number" (for a
#: status-change event that carries no ``redriveCount``).
LATEST_EPOCH = -1

# SFN history event types that carry a load-bearing lifecycle transition. The
# value is the raw token handed to normalize_node_status (kept raw per the
# SfnHistorySource contract). Scheduling/heartbeat noise is intentionally absent.
_LIFECYCLE_EVENT_TYPES: dict[str, str] = {
    "TaskStateEntered": "TaskStateEntered",
    "TaskSucceeded": "TaskSucceeded",
    "TaskStateExited": "TaskStateExited",
    "TaskFailed": "TaskFailed",
    "TaskTimedOut": "TaskTimedOut",
    "TaskAborted": "TaskAborted",
    # A state Step Functions cancelled because something else ended the run, e.g.
    # the sibling branch of a Parallel whose other branch failed. Without these the
    # cancelled branch stayed "entered", and the terminal sweep marked it failed
    # with the failing branch's error.
    "TaskStateAborted": "TaskAborted",
    "ParallelStateAborted": "TaskAborted",
    "MapStateAborted": "TaskAborted",
    "MapStateEntered": "TaskStateEntered",
    "MapStateSucceeded": "TaskSucceeded",
    "MapStateFailed": "TaskFailed",
    "MapStateExited": "TaskStateExited",
    "ChoiceStateEntered": "TaskStateEntered",
    "ChoiceStateExited": "TaskStateExited",
    "WaitStateEntered": "TaskStateEntered",
    "WaitStateExited": "TaskStateExited",
    "ParallelStateEntered": "TaskStateEntered",
    "ParallelStateSucceeded": "TaskSucceeded",
    "ParallelStateFailed": "TaskFailed",
    "PassStateEntered": "TaskStateEntered",
    "PassStateExited": "TaskStateExited",
    "SucceedStateEntered": "TaskStateEntered",
    "SucceedStateExited": "TaskSucceeded",
    "FailStateEntered": "TaskFailed",
}

#: The kind of state each ``*StateEntered`` opens; a nameless cancellation is
#: matched to an open state of its own kind.
_STATE_KIND: dict[str, str] = {
    "ParallelStateEntered": "parallel",
    "MapStateEntered": "map",
}

#: Nameless events that end a state Step Functions cancelled or failed from
#: outside, by the kind of state they end.
_CANCEL_EVENT_KIND: dict[str, str] = {
    "TaskStateAborted": "task",
    "ParallelStateAborted": "parallel",
    "ParallelStateFailed": "parallel",
    "MapStateAborted": "map",
    "MapStateFailed": "map",
}

#: Failure tokens a later ``TaskSucceeded`` in the same attempt supersedes (Retry).
_RETRYABLE_FAILURE_TOKENS: frozenset[str] = frozenset({"TaskFailed", "TaskTimedOut"})

# Rank so one entry per state reflects the most-advanced transition seen:
# entered(1) < exited/succeeded(2) < failed/timeout/abort(3, wins ties).
_ENTRY_RANK: dict[str, int] = {
    "TaskStateEntered": 1,
    "TaskStateExited": 2,
    "TaskSucceeded": 2,
    "TaskFailed": 3,
    "TaskTimedOut": 3,
    "TaskAborted": 3,
}


def _iso(ts: Any) -> str | None:
    """Coerce an SFN history ``timestamp`` (datetime | epoch) to ISO-8601 Z."""
    if ts is None:
        return None
    if isinstance(ts, datetime):
        return ts.astimezone(UTC).isoformat().replace("+00:00", "Z")
    try:
        return datetime.fromtimestamp(float(ts), tz=UTC).isoformat().replace("+00:00", "Z")
    except (TypeError, ValueError, OSError):
        return None


def _duration_ms(start_iso: str, end_iso: str) -> int | None:
    """Wall-clock milliseconds between two ISO-8601 Z timestamps."""
    try:
        start = datetime.fromisoformat(start_iso.replace("Z", "+00:00"))
        end = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return max(0, int((end - start).total_seconds() * 1000))


def _redrive_count(details: dict[str, Any], *, fallback: int) -> int:
    """The ``redriveCount`` of an ``ExecutionRedriven`` event, else ``fallback``."""
    try:
        return int(details.get("redriveCount", fallback))
    except (TypeError, ValueError):
        return fallback


def _find_details(entry: dict[str, Any]) -> dict[str, Any]:
    """Return the first ``*EventDetails`` object on a history entry."""
    for key, value in entry.items():
        if key.endswith("EventDetails") and isinstance(value, dict):
            return value
    return {}


class SfnGetHistorySource:
    """``SfnHistorySource`` backed by Step Functions ``GetExecutionHistory``."""

    def __init__(self, client: Any | None = None) -> None:
        self._client = client or boto3.client("stepfunctions")
        #: Pages the most recent ``get_step_states`` call read (0 before any).
        self.last_page_count = 0

    def get_step_states(
        self, execution_arn: str, *, since_epoch: int | None = None
    ) -> list[dict[str, Any]]:
        """Reduce an execution's SFN history to one entry per (state, epoch).

        Paginates ``GetExecutionHistory`` in pages of :data:`HISTORY_PAGE_SIZE`
        events and stops after :data:`MAX_HISTORY_PAGES` pages (a warning is
        logged when the cap cuts a read short). ``last_page_count`` records how
        many pages the call read, for the caller's ``SfnHistoryPages`` metric.

        ``since_epoch=None`` reads the whole history. An int reads newest-first
        and stops at the ``ExecutionRedriven`` (or ``ExecutionStarted``) that
        opens redrive epoch ``since_epoch``, so the result holds that epoch and
        any later one; :data:`LATEST_EPOCH` stops at the first epoch opener met,
        i.e. reads the current epoch only. A much-redriven execution then costs
        about one call per terminal event instead of a re-read of every earlier
        epoch. ``GetExecutionHistory`` cannot start at an event id and its
        ``nextToken`` expires after 24 h, so this is the incremental form. The
        slice is self-contained: a state's events point back through
        ``previousEventId`` to its ``*StateEntered`` in the same epoch. Earlier
        epochs were reduced when their own terminal event was processed.
        """
        self.last_page_count = 0
        if not execution_arn:
            return []

        try:
            paginator = self._client.get_paginator("get_execution_history")
        except Exception:
            logger.exception("GetExecutionHistory failed", extra={"execution_arn": execution_arn})
            return []
        # A failure while paging propagates, as before: the terminal caller must
        # not fill or sweep steps from a half-read history.
        events = self._read_events(paginator, execution_arn, since_epoch=since_epoch)
        return _reduce_events(events)

    def _read_events(
        self, paginator: Any, execution_arn: str, *, since_epoch: int | None
    ) -> list[dict[str, Any]]:
        """Fetch history events in chronological order, bounded by the page cap."""
        kwargs: dict[str, Any] = {
            "executionArn": execution_arn,
            "includeExecutionData": False,
            "PaginationConfig": {"PageSize": HISTORY_PAGE_SIZE},
        }
        incremental = since_epoch is not None
        if incremental:
            kwargs["reverseOrder"] = True
        events: list[dict[str, Any]] = []
        reached_boundary = False
        for page in paginator.paginate(**kwargs):
            self.last_page_count += 1
            for entry in page.get("events", []):
                events.append(entry)
                if incremental and _opens_epoch_at_or_before(entry, since_epoch):
                    reached_boundary = True
                    break
            if reached_boundary:
                break
            if self.last_page_count >= MAX_HISTORY_PAGES:
                logger.warning(
                    "GetExecutionHistory page cap reached; history read truncated",
                    extra={
                        "execution_arn": execution_arn,
                        "pages": self.last_page_count,
                        "since_epoch": since_epoch,
                    },
                )
                break
        if incremental:
            if not reached_boundary and events:
                # Without the epoch's opening event the slice's epoch is unknown;
                # attributing it to epoch 0 would write rows under the wrong key.
                logger.warning(
                    "Incremental history read found no epoch opener; returning nothing",
                    extra={"execution_arn": execution_arn, "since_epoch": since_epoch},
                )
                return []
            events.reverse()
        return events


def _opens_epoch_at_or_before(entry: dict[str, Any], since_epoch: int | None) -> bool:
    """True when ``entry`` opens a redrive epoch numbered ``<= since_epoch``.

    ``ExecutionStarted`` opens epoch 0; ``ExecutionRedriven`` opens the epoch its
    ``redriveCount`` names. An opener whose count is unreadable stops the read
    (fail toward fewer calls). :data:`LATEST_EPOCH` matches any opener.
    """
    ev_type = entry.get("type")
    if ev_type not in _EPOCH_BOUNDARY_EVENT_TYPES:
        return False
    if since_epoch is None or since_epoch == LATEST_EPOCH:
        return True
    if ev_type == "ExecutionStarted":
        return True
    details = entry.get("executionRedrivenEventDetails") or {}
    try:
        return int(details["redriveCount"]) <= since_epoch
    except (KeyError, TypeError, ValueError):
        return True


def _reduce_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reduce chronological history events to one entry per (state, epoch).

    Tracks the current state name across events that omit it, and keeps the
    most-advanced lifecycle transition per state (plus first-seen start /
    last-seen end timestamps and any error / branch detail).
    """
    # (step_name, redrive epoch) → accumulated entry
    acc: dict[tuple[str, int], dict[str, Any]] = {}
    current_state: str | None = None
    epoch = 0

    # History event id → the state it belongs to. A task's own events
    # (TaskScheduled/Started/Failed...) carry no state name; each points at
    # its cause through previousEventId, back to the TaskStateEntered. Inside
    # a Parallel the branches interleave, so "the last state entered" names
    # the wrong one: seen live, branch a's TaskFailed was recorded on branch b.
    owner: dict[str, str] = {}

    for entry in events:
        ev_type = entry.get("type", "")
        details = _find_details(entry)
        name = details.get("name")
        event_id = str(entry.get("id", ""))
        previous = str(entry.get("previousEventId", ""))
        resolved = name or owner.get(previous)
        if event_id and resolved:
            owner[event_id] = resolved
        if ev_type == "ExecutionRedriven":
            # Everything after this belongs to the redriven attempt. The
            # count is the attempt number the live ingest keys rows by.
            epoch = _redrive_count(details, fallback=epoch + 1)
            current_state = None
            continue
        token = _LIFECYCLE_EVENT_TYPES.get(ev_type)
        if token is None:
            continue
        if ev_type.endswith("StateEntered") and name:
            current_state = name
        step_name = name or owner.get(previous) or current_state
        if not name and ev_type in _CANCEL_EVENT_KIND:
            # previousEventId does NOT lead back to the cancelled state here:
            # seen live, both TaskStateAborted events of a failed Parallel and
            # its ParallelStateFailed pointed at the failing branch's
            # FailStateEntered. Following it put every cancellation on the
            # failing branch and left the cancelled ones "entered", so the
            # terminal sweep marked them failed with the other branch's error.
            step_name = _open_state(
                acc, epoch, _CANCEL_EVENT_KIND[ev_type], prefer=owner.get(previous)
            )
            if step_name and event_id:
                owner[event_id] = step_name
        if not step_name:
            continue

        ts = _iso(entry.get("timestamp"))
        cur = acc.get((step_name, epoch))
        if cur is None:
            cur = {"step_name": step_name, "status": token, "epoch": epoch}
            acc[(step_name, epoch)] = cur
        if ev_type.endswith("StateEntered") and name:
            cur["_kind"] = _STATE_KIND.get(ev_type, "task")

        # Advance the status token only to a STRICTLY higher-ranked
        # transition, so an equal-rank later event (e.g. TaskStateExited
        # after TaskSucceeded — both rank 2) doesn't overwrite the more
        # specific terminal token already seen.
        #
        # One exception: a TaskSucceeded AFTER a TaskFailed in the same
        # attempt is a Retry that recovered (TaskFailed → TaskScheduled →
        # TaskStarted → TaskSucceeded → TaskStateExited), so the state
        # succeeded and its earlier error no longer describes it. A
        # caught failure routed onward never emits TaskSucceeded (it goes
        # TaskFailed → TaskStateExited), so "failed" still sticks there.
        # Without this, every step that failed once and then succeeded on
        # retry was corrected to Failed at terminal time.
        if token == "TaskSucceeded" and cur["status"] in _RETRYABLE_FAILURE_TOKENS:
            cur["status"] = token
            cur.pop("error_type", None)
            cur.pop("error_message", None)
        elif _ENTRY_RANK.get(token, 0) > _ENTRY_RANK.get(cur["status"], 0):
            cur["status"] = token

        # Ordering evidence: stamp the history event id
        # (and predecessor) of the highest-ranked NAMED observation,
        # letting a LATER equal-rank one refresh it. This deliberately
        # lands on the *named* terminal transition (TaskStateExited /
        # MapStateExited) — the same event the vended-log ingest
        # projects as the canonical step.completed — so a row filled
        # from GetExecutionHistory carries an id the coverage
        # check can find among projected events. Without it, native
        # states with no NodeRun (the Map state) were reconcile-written
        # evidence-less and every map run sat at coverage=partial.
        #
        # Named only: a task's own TaskFailed / TaskSucceeded carry no
        # state name, and the vended-log ingest cannot attribute (so
        # never projects) a nameless event. Stamping TaskFailed's id —
        # it outranks the TaskStateExited that follows a caught failure
        # — left every failed step citing an event that could never
        # exist, and its run stuck at partial.
        evidence_rank = _ENTRY_RANK.get(token, 0)
        if name and evidence_rank >= cur.get("_evidence_rank", 0):
            event_id = entry.get("id")
            if event_id is not None and str(event_id).strip():
                cur["source_event_id"] = str(event_id)
                cur["_evidence_rank"] = evidence_rank
            previous_id = entry.get("previousEventId")
            if previous_id is not None and str(previous_id).strip():
                cur["previous_source_event_id"] = str(previous_id)

        # First-seen entered → start_time; any terminal → end_time.
        if ev_type.endswith("StateEntered") and ts and "start_time" not in cur:
            cur["start_time"] = ts
        if _ENTRY_RANK.get(token, 0) >= 2 and ts:
            cur["end_time"] = ts

        # Per-step wall-clock (ms) once both bounds are known, so the
        # timeline shows a duration + relative bar per node.
        if cur.get("start_time") and cur.get("end_time"):
            dur = _duration_ms(cur["start_time"], cur["end_time"])
            if dur is not None:
                cur["duration_ms"] = dur

        # Error detail on failure.
        if token == "TaskFailed":
            if details.get("error"):
                cur["error_type"] = details["error"]
            if details.get("cause"):
                cur["error_message"] = details["cause"]

    for cur in acc.values():
        cur.pop("_evidence_rank", None)
        cur.pop("_kind", None)
    return list(acc.values())


def _open_state(
    acc: dict[tuple[str, int], dict[str, Any]],
    epoch: int,
    kind: str,
    *,
    prefer: str | None,
) -> str | None:
    """The state of ``kind`` a nameless cancellation belongs to.

    A state is open when it was entered in this epoch and has seen nothing
    beyond that. ``prefer`` (the previousEventId owner) wins when it is itself
    open and of that kind; otherwise the most recently entered open state does,
    so the next cancellation lands on the next open one, and a nested Parallel
    fails before the one around it.
    """

    def is_open(cur: dict[str, Any] | None) -> bool:
        return (
            cur is not None
            and cur.get("_kind") == kind
            and _ENTRY_RANK.get(cur["status"], 0) == _ENTRY_RANK["TaskStateEntered"]
        )

    if prefer and is_open(acc.get((prefer, epoch))):
        return prefer
    for (step_name, ep), cur in reversed(list(acc.items())):
        if ep == epoch and is_open(cur):
            return step_name
    return None
