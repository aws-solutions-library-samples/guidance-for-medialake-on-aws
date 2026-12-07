"""Query → impression → click documents (search telemetry).

This module's whole deliverable is *collection*: "a query issued in the UI produces one impression
record listing the returned row ids and their positions, and a click produces a record joinable
to it." Explicitly **not** in scope is any use of the data. So this module builds documents and
nothing else — no aggregation, no scoring, no inference.

Its value is proportional to elapsed time, which is the argument for landing it before anything
that reads it: every day without it is a day of implicit relevance judgements that cannot be
recovered later. Search Insights and the nDCG/MRR harness both read what
this writes.

## What the server decides, and what the client may not

`tenant_id` and `user_id` come from the request context, never the body. A client that could
name its own tenant on a telemetry write could write judgement data into another tenant's
stream — and because the write is fire-and-forget it would never surface. `occurred_at` is
likewise server-stamped: a client clock is not a timeline you can order events on.

The client *does* mint `impression_id`, and that is deliberate. A server-issued id would make
the click write depend on the impression write having completed, so a fast click after a slow
impression would be unrecordable — exactly the click most worth having.

## Why the stage summary is flattened

The full `searchPlan` is large, nested and revision-dependent. The telemetry index has the
highest write rate in the product and a `dynamic: strict` mapping, so storing the plan verbatim
would either grow the field count without bound or start rejecting documents. What is kept is
the summary telemetry needs — channels hit, fusion strategy, rerank applied, diversity
suppressions — plus the degradation kinds, which is what separates "a bad result" from "a
degraded search" when someone finally grades this.

## Reformulation

`search_session_id` / `query_sequence` / `previous_query` link consecutive searches into a chain,
which is what "search effectiveness — lower reformulation is better" is measured over. All three
are optional: the write is fire-and-forget, so requiring them would silently drop every event from
a caller that had not been updated. See :func:`_attach_reformulation`.

"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

#: Event kinds. A click is joinable to its impression by ``impression_id``.
KIND_IMPRESSION = "impression"
KIND_CLICK = "click"
VALID_KINDS = frozenset({KIND_IMPRESSION, KIND_CLICK})

#: Ceiling on rows recorded per impression.
#:
#: The API's own page ceiling is 100, so this cannot truncate a real page. It exists because the
#: rows are `nested` — each one is an internal Lucene document — and an unbounded array from a
#: malformed client would multiply the index's document count without bound.
MAX_ROWS = 100

#: Ceiling on the recorded query text.
#:
#: Matches the mapping's `ignore_above` on `query.keyword`. Beyond this the value would be
#: indexed as `text` but silently dropped from the keyword sub-field, so a very long query would
#: be readable and un-aggregatable — worse than truncated, because nothing would say so.
MAX_QUERY_CHARS = 256

#: Closed vocabularies for the scope fields. The mapping is a keyword
#: per field, and an open string from the client would grow the cardinality of every one of
#: them with whatever a buggy or hostile caller sent, so anything outside the set is dropped.
SCOPES = frozenset({"assets", "entities", "all"})
SCOPE_SOURCES = frozenset({"query", "url", "profile", "unavailable"})
TRANSITION_ORIGINS = frozenset({"new", "edit", "refine", "replay", "profile-change"})


def _attach_scope(document: dict[str, Any], body: dict[str, Any]) -> None:
    """Record what the page searched and how it got there, from closed vocabularies only."""
    for key, field, allowed in (
        ("scope", "scope", SCOPES),
        ("scopeSource", "scope_source", SCOPE_SOURCES),
        ("transitionOrigin", "transition_origin", TRANSITION_ORIGINS),
    ):
        value = _clean_str(body.get(key))
        if value in allowed:
            document[field] = value
    removed = _clean_int(body.get("railRowsRemoved"))
    if removed is not None and removed >= 0:
        document["rail_rows_removed"] = removed


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _clean_str(value: object, *, limit: int | None = None) -> str | None:
    if not isinstance(value, str):
        return None
    trimmed = value.strip()
    if not trimmed:
        return None
    return trimmed[:limit] if limit else trimmed


def _clean_int(value: object) -> int | None:
    # `bool` is an `int` in Python and would record `True` as position 1. A position is never a
    # boolean, and silently accepting one produces a plausible wrong number.
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _stage_summary(plan: Any) -> dict[str, Any]:
    """Flatten the parts of the search plan telemetry attaches.

    Takes the plan as a MAPPING (what the route already serialized for the response) rather than
    the domain object, so telemetry cannot drift from what the caller was actually told. Every
    field is optional: a plan missing a stage is a plan whose stage did not run, and recording
    `None` for it says that more honestly than a zero would.
    """
    if not isinstance(plan, dict):
        return {}

    summary: dict[str, Any] = {}

    profile = plan.get("profile")
    if isinstance(profile, dict):
        summary["profile_id"] = _clean_str(profile.get("profileId"))
        summary["profile_revision"] = _clean_int(profile.get("revision"))

    summary["search_mode"] = _clean_str(plan.get("searchMode"))

    semantic = plan.get("semantic")
    if isinstance(semantic, dict):
        summary["semantic_requested"] = bool(semantic.get("requested"))
        summary["semantic_applied"] = bool(semantic.get("applied"))

    sort = plan.get("sort")
    if isinstance(sort, dict):
        summary["sort_field"] = _clean_str(sort.get("field"))
        summary["sort_order"] = _clean_str(sort.get("order"))
    else:
        summary["sort_field"] = _clean_str(sort)
        summary["sort_order"] = _clean_str(plan.get("order"))

    pagination = plan.get("pagination")
    if isinstance(pagination, dict):
        summary["pagination_regime"] = _clean_str(pagination.get("regime"))

    # Channel ids rather than counts: "two channels ran" cannot tell you WHICH lane stopped
    # contributing, which is the question a relevance regression actually poses.
    channels = plan.get("channels")
    if isinstance(channels, list):
        dispatched: list[str] = []
        skipped: list[str] = []
        for channel in channels:
            if not isinstance(channel, dict):
                continue
            channel_id = _clean_str(channel.get("channelId")) or _clean_str(
                channel.get("channel_id")
            )
            if channel_id is None:
                continue
            status = _clean_str(channel.get("status")) or ""
            (skipped if status in {"skipped", "failed"} else dispatched).append(channel_id)
        summary["channels_dispatched"] = dispatched or None
        summary["channels_skipped"] = skipped or None

    fusion = plan.get("fusion")
    if isinstance(fusion, dict):
        summary["fusion_strategy"] = _clean_str(fusion.get("strategy")) or _clean_str(
            fusion.get("kind")
        )
        # Routing, so an online comparison of `fusion.routingMode` values can be read from
        # impressions alone: which weights ordered the page, where they came from, and what
        # the router did (answered, cached, skipped and why, or unavailable) at what cost.
        summary["routing_mode"] = _clean_str(fusion.get("routingMode"))
        summary["weight_source"] = _clean_str(fusion.get("weightSource"))
        weights = fusion.get("channelWeights")
        if isinstance(weights, dict):
            clean = {
                str(k): float(v)
                for k, v in weights.items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            }
            summary["channel_weights"] = clean or None
        outcome = fusion.get("routerOutcome")
        if isinstance(outcome, dict):
            summary["router_outcome"] = _clean_str(outcome.get("outcome"))
            summary["router_skip_reason"] = _clean_str(outcome.get("reason"))
            summary["router_latency_ms"] = _clean_int(outcome.get("latencyMs"))

    rerank = plan.get("rerank")
    if isinstance(rerank, dict):
        summary["rerank_applied"] = bool(rerank.get("applied"))

    diversity = plan.get("diversity")
    if isinstance(diversity, dict):
        # `rowsSuppressed` is the plan's wire name (see `DiversityOutcome.as_plan_entry`).
        # This read `suppressed`, which no plan has ever carried, so every impression
        # recorded the cap as having removed nothing.
        summary["diversity_suppressed"] = _clean_int(diversity.get("rowsSuppressed"))

    degradations = plan.get("degradations")
    if isinstance(degradations, list):
        kinds = [
            k for k in (_clean_str(d.get("kind")) for d in degradations if isinstance(d, dict)) if k
        ]
        # De-duplicated and sorted: the same kind on four facets is one fact about the search,
        # and a stable order keeps two identical searches comparable.
        summary["degradation_kinds"] = sorted(set(kinds)) or None

    filters = plan.get("filters")
    if isinstance(filters, dict):
        values = filters.get("values")
        ranges = filters.get("ranges")
        field_ids = sorted(
            {
                *(values.keys() if isinstance(values, dict) else ()),
                *(ranges.keys() if isinstance(ranges, dict) else ()),
            }
        )
        summary["filter_field_ids"] = field_ids or None

    return {k: v for k, v in summary.items() if v is not None}


def _rows(raw: object) -> tuple[list[dict[str, Any]], int]:
    """Normalize the impression's row list, dropping anything unusable.

    A row without a `doc_id` or a `position` cannot serve the one purpose telemetry has — a
    click joinable to a position — so it is dropped rather than stored as a partial. `row_count`
    reports what SURVIVED, not what was sent, so an analysis reading it is never counting rows
    that are not there.
    """
    if not isinstance(raw, list):
        return [], 0
    rows: list[dict[str, Any]] = []
    for entry in raw[:MAX_ROWS]:
        if not isinstance(entry, dict):
            continue
        doc_id = _clean_str(entry.get("docId")) or _clean_str(entry.get("doc_id"))
        position = _clean_int(entry.get("position"))
        if doc_id is None or position is None:
            continue
        row: dict[str, Any] = {"doc_id": doc_id, "position": position}
        kind = _clean_str(entry.get("documentKind")) or _clean_str(entry.get("document_kind"))
        if kind:
            row["document_kind"] = kind
        rows.append(row)
    return rows, len(rows)


def _attach_reformulation(document: dict[str, Any], body: dict[str, Any]) -> None:
    """Attach the query-chain fields, when the client sent them.

    "Search effectiveness — lower reformulation is better" is the one telemetry metric that needs
    more than a single search's record: it compares CONSECUTIVE queries. Timestamps alone cannot
    do that, because they cannot distinguish two users searching at once from one user rephrasing.

    All three fields are optional and independent. A client that sends none is recorded exactly as
    before — the write is fire-and-forget, so a mandatory field here would silently drop events
    from any caller that had not been updated, including the interface agent.

    `query_sequence` accepts 0 (`_clean_int` returns it, and `0 is not None`), which matters: the
    FIRST search in a chain is the baseline every reformulation is measured against, and treating
    its sequence as falsy would leave every chain looking like it started at its second query.
    """
    session_id = _clean_str(body.get("searchSessionId")) or _clean_str(
        body.get("search_session_id")
    )
    if session_id:
        document["search_session_id"] = session_id

    sequence = _clean_int(body.get("querySequence"))
    if sequence is None:
        sequence = _clean_int(body.get("query_sequence"))
    # Negative is nonsense from a malformed client and would sort before the real first query.
    if sequence is not None and sequence >= 0:
        document["query_sequence"] = sequence

    previous = _clean_str(body.get("previousQuery"), limit=MAX_QUERY_CHARS) or _clean_str(
        body.get("previous_query"), limit=MAX_QUERY_CHARS
    )
    if previous:
        document["previous_query"] = previous


def build_event(
    *,
    kind: str,
    tenant_id: str,
    user_id: str | None,
    body: dict[str, Any],
) -> dict[str, Any] | None:
    """Build one telemetry document, or ``None`` when the body cannot describe an event.

    Returns ``None`` rather than raising for a body that is merely useless (no
    ``impressionId``, an unknown ``kind``, a click with no ``docId``). The caller answers 202
    either way: a client cannot fix a telemetry rejection, and failing the call would train
    callers to retry a write that is not on any critical path.
    """
    if kind not in VALID_KINDS:
        return None

    impression_id = _clean_str(body.get("impressionId")) or _clean_str(body.get("impression_id"))
    if impression_id is None:
        # Without the join axis an impression cannot be matched to its clicks and a click cannot
        # be matched to anything — which is the entire point of the stream.
        return None

    document: dict[str, Any] = {
        "event_id": str(uuid.uuid4()),
        # Server-decided. A client naming its own tenant on a fire-and-forget write could put
        # judgement data in another tenant's stream with nothing to surface it.
        "tenant_id": tenant_id,
        "kind": kind,
        "impression_id": impression_id,
        # Server-stamped: a client clock is not a timeline you can order events on.
        "occurred_at": _utc_now_iso(),
        "ingested_at": _utc_now_iso(),
    }
    if user_id:
        document["user_id"] = user_id

    query = _clean_str(body.get("query"), limit=MAX_QUERY_CHARS)
    if query:
        document["query"] = query

    _attach_reformulation(document, body)

    document.update(_stage_summary(body.get("searchPlan")))

    if kind == KIND_IMPRESSION:
        rows, count = _rows(body.get("rows"))
        # An impression with no rows is a ZERO-RESULT search, which is the single most useful
        # signal in this stream — it is recorded, with `row_count: 0` saying so.
        document["rows"] = rows
        document["row_count"] = count
        matched = _clean_int(body.get("matchedDocuments"))
        if matched is not None:
            document["matched_documents"] = matched
        _attach_scope(document, body)
        return document

    doc_id = _clean_str(body.get("docId")) or _clean_str(body.get("doc_id"))
    position = _clean_int(body.get("position"))
    if doc_id is None or position is None:
        # A click without a position cannot answer any question this stream exists for, and
        # position bias means an unpositioned click is worse than no click: it would be counted
        # in a CTR that no longer knows where it happened.
        return None
    document["doc_id"] = doc_id
    document["position"] = position
    document_kind = _clean_str(body.get("documentKind")) or _clean_str(body.get("document_kind"))
    if document_kind:
        document["document_kind"] = document_kind
    return document
