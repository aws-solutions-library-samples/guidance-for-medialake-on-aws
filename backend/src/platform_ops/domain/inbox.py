"""Failed-message inbox logic — filtering, grouping, and what may be acted on. Pure.

Two ideas carry this module.

**Grouping is what makes the inbox legible.** Forty-four ``ASSET_NOT_FOUND``
failures from one bad batch is *one* problem, and an inbox that shows it as
forty-four rows is an inbox nobody uses twice. Items collapse on
``(domain, error_code)``, and the group is a lens over the items rather than a
separate entity — a group action is just the same per-item action applied to each
member, with a per-item result so a partial failure is legible instead of silent.

**Not every stored item can be replayed, and saying so early is the point.**
Three eligibility rules, each of which exists because the alternative is worse
than a refusal:

- A **Lambda failure destination** has no partner queue. There is nowhere to send
  the message back to, so replay is not "hard", it is undefined. Attempting it
  would either error obscurely or, worse, send the payload somewhere arbitrary.
- A **truncated payload** is not the message. Replaying 128 KB of a 400 KB batch
  looks like a successful replay and produces a silently wrong result downstream —
  the single most dangerous outcome this whole feature could have.
- A **terminal state** has already been decided. Replaying a discarded item
  undoes an operator's decision without recording that it was undone.

``explain_replay_refusal`` returns the reason rather than a bare ``False``, because
"replay unavailable" with no explanation is what makes an operator try again
harder, and then work around the tool.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.dlq_events import DlqEventState, group_id

__all__ = [
    "MAX_BULK_ITEMS",
    "GroupSummary",
    "collapse_into_groups",
    "explain_discard_refusal",
    "explain_replay_refusal",
    "is_discardable",
    "is_replayable",
    "matches_filter",
    "matches_search",
    "normalize_filter",
    "summarize_results",
    "within_time_window",
]

#: Upper bound on a single bulk action.
#:
#: Matches the connector inbox's existing cap, deliberately: an operator's mental
#: model of "act on everything matching" should not change depending on which inbox
#: they are looking at. The cap exists so recovering a 40,000-item backlog stays
#: responsive and rate-limited, and the caller reports when it was hit — an operator
#: who asked to act on everything needs to know they got the first 500 of it.
MAX_BULK_ITEMS = 500

#: ``dlq_kind`` value marking a queue with no partner to replay into.
LAMBDA_FAILURE_KIND = "lambda-failure"
#: ``dlq_kind`` of an EventsV2 subscriber's dead-letter queue (failure records).
DELIVERY_FAILURE_KIND = "delivery-failure"

# Wire filter keys (camelCase) -> stored attribute names (snake_case).
_FILTER_FIELDS: dict[str, str] = {
    "status": "status",
    "domain": "domain",
    "errorCode": "error_code",
    "retryability": "retryability",
    "severity": "severity",
    "failureClass": "failure_class",
    "queueName": "queue_name",
}


class GroupSummary:
    """One collapsed failure signature.

    Attributes:
        group_id: URL-safe id resolving back to ``(domain, error_code)``.
        domain: Owning domain.
        error_code: The shared failure code.
        count: Members in this group.
        replayable_count: Members replay could actually be attempted on. Shown
            separately from ``count`` so an operator sees "44 failures, 12
            replayable" before pressing anything, rather than discovering the gap
            in a results summary afterwards.
        severity: Worst severity across members.
        first_seen_at: Earliest arrival — how long this has been broken.
        last_seen_at: Most recent arrival — whether it still is.
    """

    __slots__ = (
        "count",
        "domain",
        "error_code",
        "first_seen_at",
        "group_id",
        "last_seen_at",
        "replayable_count",
        "severity",
    )

    def __init__(
        self,
        *,
        group_id: str,
        domain: str,
        error_code: str,
        count: int,
        replayable_count: int,
        severity: str,
        first_seen_at: str,
        last_seen_at: str,
    ) -> None:
        self.group_id = group_id
        self.domain = domain
        self.error_code = error_code
        self.count = count
        self.replayable_count = replayable_count
        self.severity = severity
        self.first_seen_at = first_seen_at
        self.last_seen_at = last_seen_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id,
            "domain": self.domain,
            "error_code": self.error_code,
            "count": self.count,
            "replayable_count": self.replayable_count,
            "severity": self.severity,
            "first_seen_at": self.first_seen_at,
            "last_seen_at": self.last_seen_at,
        }


# Ordered worst-first, matching the error taxonomy's severity vocabulary.
_SEVERITY_ORDER = ("CRITICAL", "HIGH", "MEDIUM", "LOW")


def _worst_severity(current: str, candidate: str) -> str:
    """Worst-wins, because a group is as urgent as its most urgent member.

    An unrecognised severity loses to a recognised one rather than being treated
    as worst: a typo in one item should not escalate an entire group.
    """
    try:
        return min(current, candidate, key=_SEVERITY_ORDER.index)
    except ValueError:
        return current if current in _SEVERITY_ORDER else candidate


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------


def normalize_filter(raw: dict[str, Any] | None) -> dict[str, str]:
    """Keep only recognised filter keys with non-empty values.

    Unknown keys are dropped rather than rejected. A filter is a narrowing hint
    from a UI that may be a version ahead or behind the API; failing the whole
    request over a key the server does not know would break the inbox during a
    rollout, and silently ignoring it only widens the result set, which is visible.
    """
    if not raw:
        return {}
    return {
        key: str(value)
        for key, value in raw.items()
        if key in _FILTER_FIELDS and value not in (None, "")
    }


def matches_filter(item: dict[str, Any], filt: dict[str, str] | None) -> bool:
    """True when the item satisfies every clause (AND semantics)."""
    for key, value in (filt or {}).items():
        field = _FILTER_FIELDS.get(key)
        if field is None:
            continue
        if str(item.get(field, "")) != str(value):
            return False
    return True


#: Fields the free-text search looks in. The inbox search box promises "error code
#: or queue", so both are covered — with OR semantics, unlike the exact AND filters.
_SEARCH_FIELDS = ("error_code", "queue_name")


def matches_search(item: dict[str, Any], term: str | None) -> bool:
    """Case-insensitive substring match across the searchable fields (OR semantics).

    Deliberately looser than :func:`matches_filter`. A filter clause is an API
    contract — ``errorCode=ASSET_NOT_FOUND`` means exactly that item population — but
    a search box is a human typing "asset" from memory, and exact-equality matching
    there returns nothing while forty-four matching failures sit in the store.
    """
    if not term:
        return True
    needle = term.strip().lower()
    if not needle:
        return True
    return any(needle in str(item.get(field, "")).lower() for field in _SEARCH_FIELDS)


def within_time_window(item: dict[str, Any], since_iso: str | None) -> bool:
    """True when the item was last seen at or after ``since_iso``.

    Compares ISO-8601 strings lexicographically, which is only valid because every
    stored timestamp is UTC with a fixed offset — the escalator normalises to UTC
    before writing, so there is no mixed-offset case to get wrong here.
    """
    if not since_iso:
        return True
    seen = item.get("last_seen_at") or item.get("first_seen_at") or ""
    return str(seen) >= since_iso


# ---------------------------------------------------------------------------
# Eligibility
# ---------------------------------------------------------------------------


def explain_replay_refusal(item: dict[str, Any]) -> str | None:
    """Why this item cannot be replayed, or ``None`` if it can.

    Returns a reason rather than a bare boolean because "replay unavailable" with
    no explanation is what makes an operator retry harder and then work around the
    tool. Each message names the constraint and what to do instead.
    """
    status = str(item.get("status") or "")
    if status in (DlqEventState.RESOLVED.value, DlqEventState.DISCARDED.value):
        return (
            f"This message is already {status}. Replaying it would undo that "
            "decision without recording that it was undone."
        )
    if status == DlqEventState.REPLAYING.value:
        return "A replay of this message is already in flight."

    if str(item.get("dlq_kind") or "") == DELIVERY_FAILURE_KIND:
        return (
            "This is an EventBridge delivery-failure record: it names the event that "
            "could not be delivered, but does not contain the event. Recover it by "
            "replaying the event bus from the time shown, or discard it."
        )

    if str(item.get("dlq_kind") or "") == LAMBDA_FAILURE_KIND:
        return (
            "This failure came from a Lambda asynchronous invocation, which has no "
            "source queue to send the message back to. Inspect the payload and "
            "re-trigger the work at its origin, or discard it."
        )

    if item.get("payload_truncated"):
        return (
            "The stored payload was truncated because the original message exceeded "
            "the store's size limit, so replaying it would deliver an incomplete "
            "message. Recover this one from the source system."
        )

    if not str(item.get("replay_target_url") or "").strip():
        return (
            "No replay target was recorded for this message — its dead-letter queue "
            "carried no replay-target tag, or the queue no longer exists."
        )

    if not str(item.get("original_message") or ""):
        return "No payload was stored for this message, so there is nothing to replay."

    return None


def is_replayable(item: dict[str, Any]) -> bool:
    """Whether replay may be attempted on this item."""
    return explain_replay_refusal(item) is None


def explain_discard_refusal(item: dict[str, Any]) -> str | None:
    """Why this item cannot be discarded, or ``None`` if it can.

    Discard is available far more often than replay — it needs no target queue and
    no intact payload, because its whole purpose is to close out a failure that
    cannot be recovered. Only a terminal state blocks it.
    """
    status = str(item.get("status") or "")
    if status in (DlqEventState.RESOLVED.value, DlqEventState.DISCARDED.value):
        return f"This message is already {status}."
    return None


def is_discardable(item: dict[str, Any]) -> bool:
    """Whether discard may be attempted on this item."""
    return explain_discard_refusal(item) is None


# ---------------------------------------------------------------------------
# Grouping
# ---------------------------------------------------------------------------


def collapse_into_groups(items: list[dict[str, Any]]) -> list[GroupSummary]:
    """Collapse items into one row per ``(domain, error_code)``.

    Sorted worst severity first, then most recent — the order an operator triages
    in. Sorting by count would put a large batch of low-severity noise above a
    single critical failure.
    """
    grouped: dict[tuple[str, str], dict[str, Any]] = {}

    for item in items:
        domain = str(item.get("domain") or "")
        error_code = str(item.get("error_code") or "")
        key = (domain, error_code)
        first_seen = str(item.get("first_seen_at") or "")
        last_seen = str(item.get("last_seen_at") or first_seen)
        severity = str(item.get("severity") or "MEDIUM")

        bucket = grouped.get(key)
        if bucket is None:
            grouped[key] = {
                "domain": domain,
                "error_code": error_code,
                "count": 1,
                "replayable_count": 1 if is_replayable(item) else 0,
                "severity": severity,
                "first_seen_at": first_seen,
                "last_seen_at": last_seen,
            }
            continue

        bucket["count"] += 1
        if is_replayable(item):
            bucket["replayable_count"] += 1
        bucket["severity"] = _worst_severity(bucket["severity"], severity)
        if first_seen and (not bucket["first_seen_at"] or first_seen < bucket["first_seen_at"]):
            bucket["first_seen_at"] = first_seen
        if last_seen > bucket["last_seen_at"]:
            bucket["last_seen_at"] = last_seen

    summaries = [
        GroupSummary(group_id=group_id(bucket["domain"], bucket["error_code"]), **bucket)
        for bucket in grouped.values()
    ]

    # Two stable passes rather than one composite key, because the two axes sort in
    # opposite directions: most recent first, worst severity first. Sorting by
    # recency and then stable-sorting by severity gives exactly that; a single key
    # would need the timestamps negated, which strings cannot be.
    summaries.sort(key=lambda summary: summary.last_seen_at, reverse=True)
    summaries.sort(key=lambda summary: _severity_rank(summary.severity))
    return summaries


def _severity_rank(severity: str) -> int:
    """Sort position for a severity; unrecognised values sort last, not first."""
    try:
        return _SEVERITY_ORDER.index(severity)
    except ValueError:
        return len(_SEVERITY_ORDER)


# ---------------------------------------------------------------------------
# Bulk results
# ---------------------------------------------------------------------------


def summarize_results(results: list[dict[str, Any]]) -> dict[str, int]:
    """Aggregate per-item outcomes.

    Every outcome is counted, including ``skipped`` and ``failed``. A bulk action
    that reports only its successes is how an operator comes to believe a backlog
    was cleared when a third of it was not.
    """
    summary = {
        "total": len(results),
        "replayed": 0,
        "discarded": 0,
        "skipped": 0,
        "failed": 0,
    }
    for result in results:
        outcome = result.get("outcome")
        if outcome in summary and outcome != "total":
            summary[outcome] += 1
    return summary
