"""The failed-message inbox.

Eight routes over the store the escalator writes. Two things about the shape are
worth stating up front.

**Groups are the default view, items are the drill-down.** Forty-four
``ASSET_NOT_FOUND`` failures from one bad batch is one problem. An inbox that leads
with items shows it as forty-four rows and gets abandoned.

**The verb is in the path, not the body.** Group actions are ``/replay`` and
``/discard`` rather than one ``/action`` endpoint taking a verb. The edge authorizer
cannot read a request body, so a combined endpoint could only be mapped to one
scope — either letting a ``:replay`` holder bulk-discard, or blocking a
``:discard`` holder from bulk discarding. Since the whole point of separate scopes
is that they are separately grantable, the verb has to be somewhere the edge can
see it.

Authorization is two layers, and neither is redundant. The edge enforces the
per-action scope (``:read`` / ``:replay`` / ``:discard``) from the route table, so a
caller without the right scope never reaches this code. ``require_observability_access``
then re-checks plane membership — which matters because the edge check is
configuration and this one is code, so a route added without a table entry fails
closed here rather than being open.

Note that these routes use ``require_observability_access``, **not** the
``require_platform_admin`` gate the rest of this API uses. That gate demands a
``platform.console`` scope, and reusing it would mean nobody could be given a DLQ
inbox without also being given a shell for arbitrary OpenSearch and Neptune
commands — the exact coupling ``platform.observability`` exists to break.

**Every view spans tenants.** This is the platform plane's inbox: groups and lists
cover every tenant's failures unless ``tenantId`` narrows them, and an event id
encodes the item's full key (tenant partition and sort key), so opening, replaying
or discarding an item needs nothing but its id.

The detail endpoint returns the original message body. That makes it a
data-exposure surface on a par with the Neptune console: it is a read, but not a
cheap one to grant.
"""

from __future__ import annotations

import base64
import json
import os
from typing import Any

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import MetricUnit
from domain.inbox import (
    MAX_BULK_ITEMS,
    collapse_into_groups,
    explain_discard_refusal,
    explain_replay_refusal,
    matches_filter,
    matches_search,
    normalize_filter,
    summarize_results,
    within_time_window,
)
from handler import app, metrics, tracer
from infra.dlq_events_repository import DlqEventsRepository
from services import dlq_inbox

from auth import require_observability_access
from models import DiscardRequest, GroupDiscardRequest, ModifiedReplayRequest
from shared_utilities import json_response, paginated_response, parse_request_body
from shared_utilities.dlq_events import (
    PLATFORM_SCOPE,
    DlqEventState,
    dlq_event_pk,
    event_key_from_id,
    parse_group_id,
)
from shared_utilities.dlq_events import event_id as stored_event_id
from shared_utilities.exceptions import ConflictError, NotFoundError

#: Default and maximum page sizes. The cap is lower than the bulk cap because a
#: page is rendered and a bulk target set is not.
_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 100

#: The spelling for "every lifecycle state". An explicit value rather than
#: omit-the-parameter, because an absent status has always defaulted to pending —
#: the inbox is a work queue first — and changing the default would silently widen
#: every existing caller. ``status=any`` is an opt-in.
_STATUS_ANY = "any"

#: Subtrees whose keys are customer data and must round-trip verbatim.
#:
#: The response envelope camelCases every key on the way out, which is right for our
#: own field names and wrong for these two: a failed message's attributes and body are
#: whatever the producer put there. Without this, a message carrying ``tenant_id`` came
#: back as ``tenantId`` — so the payload an operator inspects, and then replays, is not
#: the payload that failed. That is the one thing this surface must never do, because
#: the stored original is the evidence.
_OPAQUE_PAYLOAD_KEYS = frozenset({"message_attributes", "original_message"})

_repository: DlqEventsRepository | None = None


def _repo() -> DlqEventsRepository:
    """Lazily built so importing this module does not require the environment."""
    global _repository
    if _repository is None:
        _repository = DlqEventsRepository(os.environ["DLQ_EVENTS_TABLE"])
    return _repository


def _query(name: str, default: str | None = None) -> str | None:
    return app.current_event.get_query_string_value(name, default)


def _page_size() -> int:
    raw = _query("pageSize") or str(_DEFAULT_PAGE_SIZE)
    try:
        requested = int(raw)
    except ValueError:
        raise BadRequestError(f"pageSize must be an integer, got {raw!r}") from None
    return max(1, min(requested, _MAX_PAGE_SIZE))


def _scope() -> tuple[str | None, str | None]:
    """Optional narrowing: a tenant, a domain, or neither (every tenant).

    ``tenantId=PLATFORM`` selects the unattributed partition explicitly — the items
    nobody is watching, since no tenant can see them.
    """
    return _query("tenantId"), _query("domain")


def _requested_status() -> str | None:
    """The status the caller asked for; ``None`` means every lifecycle state.

    Absent still defaults to pending — the inbox is a work queue, and a caller who
    said nothing wants the rows that need a decision, not four states of history.
    """
    raw = _query("status") or DlqEventState.PENDING.value
    return None if raw.lower() == _STATUS_ANY else raw


def _filters() -> dict[str, str]:
    raw = {
        key: _query(key)
        for key in (
            "status",
            "domain",
            "errorCode",
            "retryability",
            "severity",
            "failureClass",
            "queueName",
        )
    }
    # ``status=any`` is a widening of the query scope, not a clause an item could
    # ever satisfy — left in, it would exact-match against item statuses and filter
    # everything out.
    if (raw.get("status") or "").lower() == _STATUS_ANY:
        raw["status"] = None
    return normalize_filter(raw)


def _collect_scope(*, status: str | None) -> list[dict[str, Any]]:
    """Load a bounded slice of one scope for in-app filtering or grouping.

    ``status=None`` means every lifecycle state. With a domain scope that is one
    GSI2 walk; without one it has to fan out per status, because GSI1 embeds the
    status in its partition key and there is no index spanning all four. The fan-out
    respects the same overall cap, filling from ``pending`` outward so the states
    that still need a decision are never the ones truncated away.
    """
    tenant_id, domain = _scope()
    repo = _repo()

    if status is not None or domain:
        return repo.collect(
            tenant_id=tenant_id,
            domain=domain,
            status=status,
            cap=MAX_BULK_ITEMS,
        )

    items: list[dict[str, Any]] = []
    for state in DlqEventState:
        remaining = MAX_BULK_ITEMS - len(items)
        if remaining <= 0:
            break
        items.extend(repo.collect(tenant_id=tenant_id, status=state.value, cap=remaining))
    return items


def _in_tenant_scope(item: dict[str, Any]) -> bool:
    """True when no tenant was requested, or the item is in the requested partition.

    Applied on every path (groups, domain lists, group drill-downs and group
    actions), not only where an index could filter, so a group's count, the members
    listed under it and the members a group action touches are one population.
    """
    tenant_id, _ = _scope()
    if not tenant_id:
        return True
    scope = PLATFORM_SCOPE if tenant_id == PLATFORM_SCOPE else dlq_event_pk(tenant_id)
    return item.get("PK") == scope


def _apply_filters(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    filters = _filters()
    since = _query("sinceIso")
    search = _query("search")
    return [
        item
        for item in items
        if _in_tenant_scope(item)
        and matches_filter(item, filters)
        and matches_search(item, search)
        and within_time_window(item, since)
    ]


def _view(item: dict[str, Any], *, include_payload: bool = False) -> dict[str, Any]:
    """Project a stored item for the wire.

    The payload is excluded unless explicitly requested: a list of 50 items would
    otherwise carry up to 50 customer message bodies, turning every list call into a
    bulk data export. ``replay_target_url`` is never returned — it is an internal
    routing detail, and the caller has no use for a queue URL.
    """
    view = {
        "event_id": stored_event_id(item.get("PK", ""), item.get("SK", "")),
        "tenant_id": item.get("tenant_id", ""),
        "domain": item.get("domain", ""),
        "queue_name": item.get("queue_name", ""),
        "dlq_kind": item.get("dlq_kind", ""),
        # "transport" (EventBridge could not deliver; never reached the
        # consumer, always safe to replay) or "processing" (the consumer failed).
        "failure_path": item.get("failure_path", "processing"),
        "rule_arn": item.get("rule_arn", ""),
        "error_code": item.get("error_code", ""),
        "retryability": item.get("retryability", ""),
        "failure_class": item.get("failure_class", ""),
        "severity": item.get("severity", ""),
        "status": item.get("status", ""),
        "attempt_count": item.get("attempt_count", 0),
        "first_seen_at": item.get("first_seen_at", ""),
        "last_seen_at": item.get("last_seen_at", ""),
        "payload_truncated": bool(item.get("payload_truncated")),
        "taxonomy_version": item.get("taxonomy_version", 1),
        # Surfaced on every item so the UI can disable an action and say why,
        # rather than offering a button that fails.
        "replay_refusal": explain_replay_refusal(item),
        "discard_refusal": explain_discard_refusal(item),
    }
    if include_payload:
        view.update(
            {
                "original_message": item.get("original_message"),
                "message_attributes": item.get("message_attributes") or {},
                "retry_history": item.get("retry_history") or [],
                "discard_reason": item.get("discard_reason"),
                "resolved_at": item.get("resolved_at"),
                "resolved_by": item.get("resolved_by"),
            }
        )
    return view


def _load(item_id: str) -> dict[str, Any]:
    """Resolve an event id to its stored item.

    The id carries the item's full key, so no scope parameter is involved. A
    malformed id is a 400 and a missing item is a 404 — deliberately different,
    because a corrupt id and an item that never existed are different bugs and
    collapsing them sends the reader hunting for a record that was never there.
    """
    try:
        pk, sk = event_key_from_id(item_id)
    except ValueError as exc:
        raise BadRequestError(f"Invalid event id: {item_id}") from exc

    item = _repo().get(pk, sk)
    if item is None:
        raise NotFoundError(f"Failed message {item_id} not found")
    return item


def _list_events_across_statuses(
    *, tenant_id: str | None, page_size: int, cursor: str | None
) -> tuple[list[dict[str, Any]], str | None]:
    """One page of ``status=any`` for a tenant scope, statuses walked in order.

    GSI1 embeds the status in its partition key, so "every status" is four separate
    key ranges and no single DynamoDB cursor can span them. The page is filled by
    walking the statuses in lifecycle order and the position is carried in a
    composite cursor — ``{"s": status, "c": inner}`` — that records which status the
    walk is in and where inside it. An unreadable cursor restarts from the beginning,
    matching the repository's own cursor policy: it is an opaque value only we mint,
    so a bad one is our bug, and restarting a read-only list beats a 500.
    """
    states = [state.value for state in DlqEventState]
    index = 0
    inner: str | None = None

    if cursor:
        try:
            decoded = json.loads(base64.urlsafe_b64decode(cursor.encode()))
            index = states.index(decoded["s"])
            inner = decoded.get("c") or None
        except (ValueError, KeyError, TypeError):
            index, inner = 0, None

    items: list[dict[str, Any]] = []
    while index < len(states) and len(items) < page_size:
        page, inner = _repo().list_by_status(
            tenant_id=tenant_id,
            status=states[index],
            limit=page_size - len(items),
            cursor=inner,
        )
        items.extend(page)
        if inner is None:
            index += 1

    if index >= len(states):
        return items, None
    composite = {"s": states[index], "c": inner}
    return items, base64.urlsafe_b64encode(json.dumps(composite).encode()).decode()


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


@app.get("/platform/observability/dlq/groups")
@tracer.capture_method
def list_dlq_groups():
    """The default inbox view: one row per failure signature."""
    require_observability_access()
    metrics.add_metric(name="DlqInboxGroupsListed", unit=MetricUnit.Count, value=1)

    items = _collect_scope(status=_requested_status())
    filtered = _apply_filters(items)
    groups = collapse_into_groups(filtered)

    return json_response(
        data={
            "groups": [group.to_dict() for group in groups],
            # Post-filter, so the headline agrees with the rows under it. Counting
            # the raw collection said "3 groups, 500 messages" the moment a filter
            # narrowed the view.
            "total_items": len(filtered),
            # An operator who asked about "everything" needs to know when they were
            # shown the first 500 of it instead. Judged on the raw collection: the
            # scope was truncated whether or not the filters then narrowed it.
            "capped": len(items) >= MAX_BULK_ITEMS,
        }
    )


@app.get("/platform/observability/dlq/events")
@tracer.capture_method
def list_dlq_events():
    """Items, cursor-paginated.

    A ``groupId`` narrows to one failure signature by querying GSI3 directly, which
    is what makes expanding a group cheap rather than a filtered scan of the scope.
    """
    require_observability_access()
    metrics.add_metric(name="DlqInboxEventsListed", unit=MetricUnit.Count, value=1)

    page_size = _page_size()
    cursor = _query("cursor")
    group = _query("groupId")
    status = _requested_status()

    if group:
        domain, error_code = _decode_group(group)
        # The status narrows the drill-down too, so expanding a group under a
        # status filter lists the same population the group row counted.
        items, next_cursor = _repo().list_by_group(
            domain=domain, error_code=error_code, limit=page_size, cursor=cursor, status=status
        )
    else:
        tenant_id, domain = _scope()
        if domain:
            items, next_cursor = _repo().list_by_domain(
                domain=domain, limit=page_size, cursor=cursor, status=status
            )
        elif status is None:
            items, next_cursor = _list_events_across_statuses(
                tenant_id=tenant_id, page_size=page_size, cursor=cursor
            )
        else:
            items, next_cursor = _repo().list_by_status(
                tenant_id=tenant_id, status=status, limit=page_size, cursor=cursor
            )

    return paginated_response(
        [_view(item) for item in _apply_filters(items)],
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        page_size=page_size,
    )


@app.get("/platform/observability/dlq/events/<event_id>")
@tracer.capture_method
def get_dlq_event(event_id: str):
    """Full detail, including the original payload and the retry history."""
    require_observability_access()
    metrics.add_metric(name="DlqInboxEventRead", unit=MetricUnit.Count, value=1)
    return json_response(
        data=_view(_load(event_id), include_payload=True),
        preserve_keys=_OPAQUE_PAYLOAD_KEYS,
    )


# ---------------------------------------------------------------------------
# Single-item actions
# ---------------------------------------------------------------------------


@app.post("/platform/observability/dlq/events/<event_id>/replay")
@tracer.capture_method
def replay_dlq_event(event_id: str):
    """Send the stored payload back to the queue it came from."""
    ctx = require_observability_access()
    metrics.add_metric(name="DlqInboxReplay", unit=MetricUnit.Count, value=1)

    outcome = dlq_inbox.replay_item(_repo(), _load(event_id), actor=ctx.user_id)
    return _single_action_response(outcome)


@app.post("/platform/observability/dlq/events/<event_id>/replay-modified")
@tracer.capture_method
def replay_modified_dlq_event(event_id: str):
    """Replay with a corrected payload.

    The high-value case: a batch that failed on one bad field usually needs the same
    correction across all of it. The stored original is never overwritten, so the
    audit trail still shows what actually failed rather than what somebody decided
    to send instead.
    """
    ctx = require_observability_access()
    metrics.add_metric(name="DlqInboxReplayModified", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, ModifiedReplayRequest)
    outcome = dlq_inbox.replay_item(
        _repo(),
        _load(event_id),
        actor=ctx.user_id,
        modified_body=request.body,
    )
    return _single_action_response(outcome)


@app.post("/platform/observability/dlq/events/<event_id>/discard")
@tracer.capture_method
def discard_dlq_event(event_id: str):
    """Close out a failure without recovering it. A reason is required."""
    ctx = require_observability_access()
    metrics.add_metric(name="DlqInboxDiscard", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, DiscardRequest)
    outcome = dlq_inbox.discard_item(
        _repo(), _load(event_id), actor=ctx.user_id, reason=request.reason
    )
    return _single_action_response(outcome)


def _single_action_response(outcome: dlq_inbox.ActionOutcome):
    """Turn one outcome into an HTTP result.

    A skip becomes a 409, not a 200. For a single deliberate action, "nothing
    happened and here is why" is a failed request — reporting it as success is how
    an operator comes to believe they replayed something they did not.
    """
    if outcome.outcome == "skipped":
        raise ConflictError(outcome.reason or "This message cannot be acted on.")
    if outcome.outcome == "failed":
        raise BadRequestError(outcome.reason or "The action could not be completed.")
    return json_response(data=outcome.to_dict())


# ---------------------------------------------------------------------------
# Group actions
# ---------------------------------------------------------------------------


def _decode_group(group: str) -> tuple[str, str]:
    """Resolve a group id back to ``(domain, error_code)``.

    Exact rather than a lookup, but the id is attacker-controlled input, so a
    malformed or wrong-shaped id must be a 400 and never a partial match against
    some other group.
    """
    try:
        return parse_group_id(group)
    except ValueError as exc:
        raise BadRequestError(f"Invalid group id: {group}") from exc


def _group_members(group: str) -> list[dict[str, Any]]:
    """Every member of a group, bounded, filtered to actionable statuses.

    Terminal items are excluded here rather than reported as skips, because an
    operator acting on "the group" means the part of it still outstanding — padding
    the result summary with hundreds of already-discarded items would bury the
    outcomes they care about.
    """
    domain, error_code = _decode_group(group)
    members: list[dict[str, Any]] = []
    cursor: str | None = None

    while len(members) < MAX_BULK_ITEMS:
        page, cursor = _repo().list_by_group(
            domain=domain,
            error_code=error_code,
            limit=min(200, MAX_BULK_ITEMS - len(members)),
            cursor=cursor,
        )
        members.extend(page)
        if not cursor:
            break

    actionable = {DlqEventState.PENDING.value, DlqEventState.REPLAYING.value}
    return [
        item
        for item in members[:MAX_BULK_ITEMS]
        if item.get("status") in actionable and _in_tenant_scope(item)
    ]


@app.post("/platform/observability/dlq/groups/<group_id>/replay")
@tracer.capture_method
def replay_dlq_group(group_id: str):
    """Replay every replayable member of a group.

    ``dryRun`` returns the eligibility counts without acting. That is not a
    convenience — it is how an operator learns that 12 of 44 are replayable
    *before* pressing the button rather than from the results.
    """
    ctx = require_observability_access()
    metrics.add_metric(name="DlqInboxGroupReplay", unit=MetricUnit.Count, value=1)

    members = _group_members(group_id)
    if _query("dryRun") in ("true", "1"):
        return _dry_run_response(group_id, members, refusal=explain_replay_refusal)

    results = [
        dlq_inbox.replay_item(_repo(), item, actor=ctx.user_id).to_dict() for item in members
    ]
    return _group_action_response(group_id, results)


@app.post("/platform/observability/dlq/groups/<group_id>/discard")
@tracer.capture_method
def discard_dlq_group(group_id: str):
    """Discard every member of a group under a single recorded reason."""
    ctx = require_observability_access()
    metrics.add_metric(name="DlqInboxGroupDiscard", unit=MetricUnit.Count, value=1)

    request = parse_request_body(app, GroupDiscardRequest)
    members = _group_members(group_id)
    # Honoured from the body *or* the query string. Replay reads it from the query
    # (the edge authorizer cannot see a body), so a client that learned "dryRun goes
    # in the URL" from that endpoint must not have this one silently execute a
    # discard it was asked to preview.
    if request.dry_run or _query("dryRun") in ("true", "1"):
        return _dry_run_response(group_id, members, refusal=explain_discard_refusal)

    results = [
        dlq_inbox.discard_item(_repo(), item, actor=ctx.user_id, reason=request.reason).to_dict()
        for item in members
    ]
    return _group_action_response(group_id, results)


def _dry_run_response(group: str, members: list[dict[str, Any]], *, refusal) -> Any:
    eligible = [item for item in members if refusal(item) is None]
    return json_response(
        data={
            "group_id": group,
            "dry_run": True,
            "matched": len(members),
            "eligible": len(eligible),
            "ineligible": len(members) - len(eligible),
            "capped": len(members) >= MAX_BULK_ITEMS,
        }
    )


def _group_action_response(group: str, results: list[dict[str, Any]]) -> Any:
    """A group action always returns 200 with per-item outcomes.

    Unlike a single action, a partial failure here is the expected case rather than
    an error: some members will be ineligible, some will lose a race. Returning a
    4xx would discard the results of the members that did succeed, which is worse
    than reporting a mixed outcome honestly.
    """
    return json_response(
        data={
            "group_id": group,
            "summary": summarize_results(results),
            "results": results,
            "capped": len(results) >= MAX_BULK_ITEMS,
        }
    )
