"""OpenSearch gateway for the Search Service query path.

Backs ``POST /search`` against the tenant's content indexes: one channel reads one
document kind (``infra.content_kinds``), through ``shared_utilities.content_indexes``,
which adds the ``tenant_id`` and ``document_kind`` filters to every request.

**Retrieval fans out.** One channel reads one kind, so a request becomes N
sub-requests in one ``msearch`` rather than one query over a shared index. That changes
what an empty answer means, and :func:`execute_channels` is where the difference is kept
honest: a channel that could not be reached is NAMED, never folded into an empty
contribution, and a request in which nothing was searched errors instead of returning a
page. The single-index ``execute_query`` this file used to expose is gone
along with its tolerant missing-index branch.

**Exposure is governed by the tenant's search PROFILE, not by this module.** There
is no static facet or field list here, and no fallback one either: what a query may
match, facet and sort on comes from the profile's activated field bindings, built by
Config and read through ``profile_store``. ``domain.query_builder`` turns a typed
AST plus that profile into the request body per channel; this module only executes them
and shapes the response.

The SEARCHCONFIG-era machinery this file used to carry is gone: a
per-tenant ``SEARCHCONFIG#`` projection, its ``project_search_config`` worker, the
in-container TTL cache, and a ``_FALLBACK_SEARCHABLE = ["title"]`` degradation path.
Field-level exposure is now decided by binding activation, which fails loudly at
publish time instead of silently narrowing a tenant's searchable set at query time.

The client comes from the opensearch-client Lambda layer attached to the Search API
function (SigV4 + FGAC ``search`` category).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from domain.channel_execution import (
    ChannelFailureReason,
    ChannelOutcome,
    channel_ok,
    channel_skipped,
    channel_unavailable,
    require_any_searched,
)
from domain.exceptions import FgacDenialError, OpenSearchError
from domain.moment_merge import MOMENT_KINDS
from domain.query_builder import (
    ASSET_COUNT_AGG,
    FACET_ASSET_COUNT_AGG,
    KIND_COUNT_AGG,
)
from infra.content_kinds import PROJECTION_IDS, kind_of, projection_of_index
from opensearchpy.exceptions import AuthorizationException, OpenSearchException

from shared_utilities import content_indexes, encode_cursor
from shared_utilities.content_indexes import MultiSearchTarget

logger = Logger(child=True)


def _client() -> Any:
    from opensearch_client import get_client

    return get_client()


def _projections(projections: Sequence[str] | None) -> tuple[str, ...]:
    """The channel ids to read; empty means every one rather than none.

    A caller that resolved no channel has asked a question with no possible answer, and
    searching nothing would return an empty page indistinguishable from no matches.
    """
    return tuple(projections or PROJECTION_IDS)


# ---------------------------------------------------------------------------
# Shared hit shaping
# ---------------------------------------------------------------------------


def _is_missing_index(message: str) -> bool:
    """Whether an OpenSearch error message names a missing index."""
    lowered = message.lower()
    return "index_not_found" in lowered or "no such index" in lowered


def _item(hit: dict[str, Any], *, include_score: bool) -> dict[str, Any]:
    """One hit's ``_source``, optionally carrying its score and highlight.

    Shared by the single-index and fan-out paths so a row's shape does not depend on
    which one fetched it — a client that got ``highlight`` from one and not the other
    would render matches inconsistently for the same query.
    """
    if not include_score:
        return hit.get("_source", {})
    item = dict(hit.get("_source", {}))
    item["score"] = hit.get("_score")
    highlight = hit.get("highlight")
    if highlight:
        # The matched fragment. Without it the client has to re-find the match inside
        # the raw line itself.
        item["highlight"] = highlight
    return item


# ---------------------------------------------------------------------------
# Fan-out: one multi-search across every channel
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ChannelRequest:
    """One channel's compiled retrieval, or the reason it will not be dispatched.

    Dispatchable and skipped channels travel in ONE ordered list rather than two,
    because the order is load-bearing: fusion tie-breaks on channel order, so two
    identical requests fused in a different order would paginate differently. Splitting
    the list would mean re-deriving that order downstream, and a skipped channel would
    lose its position — which is exactly the information the plan needs to show a lane
    where the operator expects it.

    ``body`` of ``None`` means "not dispatchable", and then ``skip_reason`` is required:
    a channel that is neither runnable nor explained is a bug, not a degradation.
    """

    channel_id: str
    #: The channel id of the kind this channel reads (``infra.content_kinds``).
    projection: str
    #: The tenant's read alias for that kind, as reported in the plan.
    index: str
    body: dict[str, Any] | None = None
    skip_reason: str = ""
    skip_detail: str = ""

    @property
    def dispatchable(self) -> bool:
        return self.body is not None


def execute_channels(
    requests: Sequence[ChannelRequest],
    *,
    tenant_id: str,
    include_score: bool = True,
    require_searched: bool = True,
) -> tuple[ChannelOutcome, ...]:
    """Execute every dispatchable channel in ONE multi-search round trip.

    Args:
        requests: Every declared channel, in the profile's order, dispatchable or not.
        include_score: Carry each hit's ``_score`` on its document. On by default: RRF
            ignores scores, but a fused row whose per-channel scores are unknowable is
            unfalsifiable, and the score is what explains ordering *within* a channel.

    Returns:
        One :class:`ChannelOutcome` per request, in the request order.

    Raises:
        FgacDenialError: the request as a whole was refused.
        AllChannelsUnavailable: not one channel produced a result set. Enforced HERE
            rather than left to the caller, because the failure it prevents is a caller
            that forgets: an all-failed set of outcomes reads, to any code that just
            concatenates documents, exactly like an empty corpus. The invariant belongs
            at the boundary that can still tell the difference.
        ValueError: a request is neither dispatchable nor carries a skip reason.

    **One round trip, not N.** ``msearch`` runs the sub-requests concurrently inside the
    cluster, so latency is one network hop plus the slowest channel rather than the sum
    — which is the whole reason fan-out is affordable at all.

    **The URL is the top-level ``/_msearch``, deliberately, with each channel's index in
    its own header line** (``content_indexes.msearch``). Qualifying the URL with the
    joined index list would make a missing index fail the WHOLE call with a 404,
    collapsing per-channel granularity into exactly the all-or-nothing answer this
    function exists to avoid. FGAC still authorizes each sub-request against its own
    index.

    **``ignore_unavailable`` is deliberately NOT set.** It would turn a missing index
    into a successful response with zero hits — the precise disguise this function
    exists to strip off.
    """
    for request in requests:
        if not request.dispatchable and not request.skip_reason:
            raise ValueError(
                f"channel {request.channel_id!r} has no body and no skip reason: a "
                "channel that is neither runnable nor explained would vanish from the "
                "plan silently"
            )

    dispatched = [r for r in requests if r.dispatchable]

    outcomes_by_channel: dict[str, ChannelOutcome] = {
        r.channel_id: channel_skipped(
            r.channel_id, r.index, reason=r.skip_reason, detail=r.skip_detail
        )
        for r in requests
        if not r.dispatchable
    }

    if dispatched:
        outcomes_by_channel.update(
            _dispatch(dispatched, tenant_id=tenant_id, include_score=include_score)
        )

    # Request order, not completion order and not dict order.
    ordered = tuple(outcomes_by_channel[r.channel_id] for r in requests)
    # ``require_searched=False`` is for a caller that retrieves more lanes after this call
    # (the vector lanes) and applies the same check over the COMBINED outcomes. Checking here
    # refused every profile with no lexical channel before its vector lanes ran.
    return require_any_searched(ordered) if require_searched else ordered


def _dispatch(
    dispatched: Sequence[ChannelRequest], *, tenant_id: str, include_score: bool
) -> dict[str, ChannelOutcome]:
    """Run the multi-search and map each response back to its channel.

    ``lifecycle=False``: the query builder compiles the lifecycle clauses into every
    channel body itself, beside the profile's own filters.
    """
    targets = [MultiSearchTarget(*kind_of(r.projection), r.body or {}) for r in dispatched]
    try:
        resp = content_indexes.msearch(_client(), targets, tenant=tenant_id, lifecycle=False)
    except AuthorizationException as exc:
        # A top-level 403 is not a channel-shaped fact: the role was refused outright,
        # so reporting it as "these channels degraded" would name the wrong problem and
        # invite an operator to go looking at index provisioning.
        raise FgacDenialError(str(exc)) from exc
    except OpenSearchException as exc:
        # The round trip failed, so no channel has per-channel facts to report. Each is
        # marked unavailable rather than raising here, so the caller's error names every
        # lane that was supposed to run — and so a total outage and a total set of
        # channel failures reach the caller as ONE condition rather than two.
        logger.error(
            "Channel multi-search failed; every channel is unavailable.",
            extra={
                "channels": [r.channel_id for r in dispatched],
                "error": str(exc),
            },
        )
        return {
            r.channel_id: channel_unavailable(
                r.channel_id,
                r.index,
                reason=ChannelFailureReason.TRANSPORT_FAILED,
                detail=str(exc),
            )
            for r in dispatched
        }

    responses = resp.get("responses")
    if not isinstance(responses, list):
        raise OpenSearchError(
            "multi-search returned no 'responses' array; channel results cannot be "
            "attributed to their channels"
        )
    if len(responses) > len(dispatched):
        # More responses than requests means the positional contract is broken, and
        # positions are the ONLY thing tying a response to a channel. Guessing which
        # extra to drop would attribute one channel's hits to another — a plausible,
        # wrong answer, which is worse than a failed request.
        raise OpenSearchError(
            f"multi-search returned {len(responses)} responses for {len(dispatched)} "
            "channels; responses cannot be attributed positionally"
        )

    outcomes: dict[str, ChannelOutcome] = {}
    for position, request in enumerate(dispatched):
        if position >= len(responses):
            logger.error(
                "Channel multi-search returned no response for a channel.",
                extra={"channel": request.channel_id, "index": request.index},
            )
            outcomes[request.channel_id] = channel_unavailable(
                request.channel_id,
                request.index,
                reason=ChannelFailureReason.RESPONSE_MISSING,
                detail=(
                    f"multi-search returned {len(responses)} responses for "
                    f"{len(dispatched)} channels"
                ),
            )
            continue
        outcomes[request.channel_id] = _outcome_of(
            request, responses[position], include_score=include_score
        )
    return outcomes


def _outcome_of(request: ChannelRequest, response: Any, *, include_score: bool) -> ChannelOutcome:
    """Turn one multi-search sub-response into its channel's outcome."""
    if not isinstance(response, dict):
        return channel_unavailable(
            request.channel_id,
            request.index,
            reason=ChannelFailureReason.CHANNEL_ERRORED,
            detail=f"unexpected response type {type(response).__name__}",
        )

    error = response.get("error")
    status = response.get("status")
    if error or (isinstance(status, int) and status >= 400):
        reason, detail = _classify(error, status)
        logger.error(
            "Search channel did not contribute; results will be partial.",
            extra={
                "channel": request.channel_id,
                "index": request.index,
                "reason": reason,
                "error": detail,
            },
        )
        return channel_unavailable(request.channel_id, request.index, reason=reason, detail=detail)

    hits = ((response.get("hits") or {}).get("hits")) or []
    total = (response.get("hits") or {}).get("total") or {}
    total_value = total.get("value", 0) if isinstance(total, dict) else int(total or 0)

    return channel_ok(
        request.channel_id,
        request.index,
        documents=[_item(hit, include_score=include_score) for hit in hits],
        scores=[hit.get("_score") for hit in hits],
        sort_values=[hit.get("sort") for hit in hits],
        aggregations=response.get("aggregations") or {},
        total=total_value,
    )


def _classify(error: Any, status: Any) -> tuple[str, str]:
    """Name a channel's failure from its sub-response error.

    Classification is by CAUSE rather than by status code alone, because the two causes
    that matter most share a code family and have opposite fixes: a missing index is an
    incomplete deploy, a security exception is a misgranted role.
    """
    detail = _error_detail(error, status)
    lowered = detail.lower()
    if _is_missing_index(lowered):
        return ChannelFailureReason.INDEX_MISSING.value, detail
    if "security_exception" in lowered or "forbidden" in lowered or status == 403:
        return ChannelFailureReason.CHANNEL_FORBIDDEN.value, detail
    return ChannelFailureReason.CHANNEL_ERRORED.value, detail


def _error_detail(error: Any, status: Any) -> str:
    """A readable one-line cause from a sub-response's ``error`` object."""
    if isinstance(error, dict):
        parts = [str(error[key]) for key in ("type", "reason", "index") if error.get(key)]
        if parts:
            return " ".join(parts)
    if error:
        return str(error)
    return f"status {status}"


# ---------------------------------------------------------------------------
# Fetching documents by id — the other half of a materialized result set
# ---------------------------------------------------------------------------


def fetch_documents(
    refs: Sequence[tuple[str, str]], *, include_score: bool = False
) -> dict[str, dict[str, Any]]:
    """Fetch documents by ``(index, doc_id)``, returning ``{doc_id: source}``.

    The result-set cache stores row IDENTITIES, never documents: the ordering
    is the expensive, unrepeatable part, while a document can go stale independently of it.
    So a cache HIT has ids and needs this to render a page.

    One ``ids`` search per kind on the page, not one get per row. Each ref carries its
    own read alias because a page is heterogeneous: an asset row and a segment row are
    different kinds.

    **A missing document is OMITTED, and the caller must notice.** A row cached ten minutes
    ago whose document has since been deleted genuinely no longer exists, so rendering it
    would show a deleted asset; substituting a placeholder would be worse. The page is
    therefore short by one, and the caller compares what it asked for against what came back
    and names the difference. Returning a dict rather than a list is what makes that
    comparison possible at all — a list would silently close the gap.

    ``include_score`` is accepted for symmetry with the fan-out path but there is no score
    to attach: the fetch is in filter context, and the fused score is carried on the
    cached row instead. Passing ``True`` therefore adds ``score: None``.
    """
    unique: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for ref in refs:
        if ref not in seen:
            seen.add(ref)
            unique.append(ref)
    if not unique:
        return {}

    found: dict[str, dict[str, Any]] = {}
    for (projection, tenant_id), ids in _group(unique).items():
        family, kind = kind_of(projection)
        try:
            # An ``ids`` search on the read alias, never ``mget``: a cached page then
            # cannot render a document of another tenant or kind, or a trashed or
            # superseded one.
            sources = content_indexes.fetch_by_ids(
                _client(), family, kind, tenant=tenant_id, ids=ids, lifecycle=True
            )
        except AuthorizationException as exc:
            raise FgacDenialError(str(exc)) from exc
        except OpenSearchException as exc:
            if _is_missing_index(str(exc)):
                # Unreachable documents, which the caller reports as rows no longer
                # available. Not raised: a page of a cached ordering whose index has
                # since been rebuilt is a stale-cache event, and re-running the
                # pipeline is the correct answer.
                logger.error(
                    "Cannot fetch page documents; an index is missing.",
                    extra={"projection": projection, "error": str(exc)},
                )
                continue
            raise OpenSearchError(str(exc)) from exc
        for doc_id, source in sources.items():
            item = dict(source)
            if include_score:
                # The fetch does not score. Stating that as `None` beats omitting the
                # key, which a client would read as "this row has no relevance".
                item["score"] = None
            found[doc_id] = item
    return found


def _group(refs: Sequence[tuple[str, str]]) -> dict[tuple[str, str], list[str]]:
    """Group ``(read alias, doc_id)`` refs by ``(channel id, tenant)``.

    Raises:
        OpenSearchError: a ref names an index that is no tenant's read alias. A ref is
            built by this service from a channel's index, so another name is a bug.
    """
    groups: dict[tuple[str, str], list[str]] = {}
    for index, doc_id in refs:
        parsed = content_indexes.parse_name(index)
        projection = projection_of_index(index)
        if parsed is None or projection is None:
            raise OpenSearchError(f"{index!r} is not a tenant's content read alias")
        groups.setdefault((projection, parsed.tenant), []).append(doc_id)
    return groups


def fetch_documents_admitted(
    refs: Sequence[tuple[str, str]],
    *,
    filter_clauses: Sequence[dict[str, Any]],
    include_score: bool = False,
) -> dict[str, dict[str, Any]]:
    """Fetch documents by ``(index, doc_id)``, keeping only those a filter set admits.

    The constraint half of a provider-backed profile. A provider lane is
    asked for the nearest embeddings to a query and answers exactly that — it cannot
    evaluate a facet clause, so on its own a selected facet would WIDEN a provider-only
    result set rather than narrow it, which is the one thing a filter must never do.

    Rather than ask the provider to filter, this re-asks the index the same question the
    lexical lane would have: of these specific documents, which satisfy every clause?
    This is a ``search`` over an ``ids`` clause plus the compiled filters — one call, bounded by
    the provider's own retrieve depth, and authoritative because the clauses are the
    SAME compiled objects the lexical lane enforces. Compiling a second set here would
    be a second definition of the tenant's access rules, which is how the two drift.

    A document the filters exclude is OMITTED, exactly as a deleted one is — see
    :func:`fetch_documents` on why omission rather than substitution, and why the caller
    is expected to compare what it asked for against what came back.
    """
    unique: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for ref in refs:
        if ref not in seen:
            seen.add(ref)
            unique.append(ref)
    if not unique:
        return {}
    if not filter_clauses:
        # Nothing to enforce. The cheaper call is also the more honest one: an empty
        # filter list must not turn into a `search` whose scoring and paging differ
        # subtly from the fetch every other path uses.
        return fetch_documents(unique, include_score=include_score)

    found: dict[str, dict[str, Any]] = {}
    for (projection, tenant_id), ids in _group(unique).items():
        family, kind = kind_of(projection)
        try:
            response = content_indexes.search(
                _client(),
                family,
                kind,
                tenant=tenant_id,
                body={
                    # `filter` context throughout: none of these clauses should score, and
                    # the order that matters is the provider's, restored by the caller
                    # from its own ranking rather than taken from here.
                    "query": {"bool": {"filter": [{"ids": {"values": ids}}, *filter_clauses]}},
                    "size": len(ids),
                    "track_total_hits": False,
                },
                # The compiled clauses carry the lifecycle, as on the lexical lane.
                lifecycle=False,
            )
        except AuthorizationException as exc:
            raise FgacDenialError(str(exc)) from exc
        except OpenSearchException as exc:
            if _is_missing_index(str(exc)):
                logger.error(
                    "Cannot resolve provider constraints; an index is missing.",
                    extra={"projection": projection, "error": str(exc)},
                )
                continue
            raise OpenSearchError(str(exc)) from exc
        for hit in (response.get("hits") or {}).get("hits") or []:
            source = hit.get("_source")
            if not isinstance(source, dict):
                continue
            item = dict(source)
            if include_score:
                # Scored in filter context, so every hit carries the same constant.
                # `None` says "not scored here" instead of implying the constraint pass
                # ranked anything — the provider's own relevance orders these rows.
                item["score"] = None
            found[str(hit.get("_id"))] = item
    return found


# ---------------------------------------------------------------------------
# Shaping a channel's rows into the query path's page (POST /search)
# ---------------------------------------------------------------------------


def result_of(outcome: ChannelOutcome, *, page_size: int) -> dict[str, Any]:
    """Shape one channel's outcome into the page dict the query path returns.

    Facets, per-kind counts and the distinct-asset correction all live in one place
    because they are decisions, and two copies of a decision drift. A facet that counted
    documents on one path and assets on another would make the same query report two
    different numbers depending on how it was routed.

    The single-index ``execute_query`` this replaced is GONE, not deprecated. It had no
    caller left once the route fanned out, and it carried a branch that returned an empty
    page for a missing index — defensible when there was one index and indefensible now,
    since a channel that cannot be reached must be named rather than emptied.
    Keeping it would have left a second, more forgiving way into the same query path.
    """
    return _shape(
        items=list(outcome.documents),
        sort_values=list(outcome.sort_values),
        aggregations=outcome.aggregations,
        total_value=outcome.total,
        requested_size=page_size,
    )


def _shape(
    *,
    items: list[dict[str, Any]],
    sort_values: list[Any],
    aggregations: dict[str, Any],
    total_value: int,
    requested_size: int,
) -> dict[str, Any]:
    """Turn one index's raw rows and aggregations into the query path's result dict."""
    next_cursor: str | None = None
    if requested_size and len(items) == requested_size and sort_values and sort_values[-1]:
        next_cursor = encode_cursor({"after": sort_values[-1]})

    # Aggregations are keyed by logical fieldId (the builder names them that way),
    # so the response speaks the profile's vocabulary, not the index's. The builder's
    # own count aggregations are pulled out first — reporting them as facets would
    # offer `document_kind` as a filter control the profile never exposed.
    facets: dict[str, Any] = {}
    for field_id, agg in aggregations.items():
        if field_id in _COUNT_AGG_NAMES:
            continue
        if "buckets" in agg:
            facets[field_id] = {
                "control": "multiselect",
                "buckets": [
                    {
                        "value": _bucket_value(b),
                        # Distinct ASSETS, not documents. A raw `doc_count`
                        # counts an asset plus every one of its matching moments, so
                        # the honest number is the sub-aggregation's. `documentCount`
                        # travels alongside it rather than being dropped: the gap
                        # between the two is how many moments contributed, which is
                        # information, and hiding it would make the corrected count
                        # look like a smaller version of the same thing.
                        "count": _bucket_count(b),
                        "documentCount": b.get("doc_count", 0),
                    }
                    for b in agg.get("buckets", [])
                ],
            }
        else:
            facets[field_id] = {
                "control": "range",
                "min": agg.get("min"),
                "max": agg.get("max"),
            }

    return {
        "items": items,
        "next_cursor": next_cursor,
        # Every hit's sort tuple, positionally aligned with `items`. A caller that
        # collapses documents into rows (moment merging) cannot page from
        # `next_cursor`: that cursor points past the LAST FETCHED document, while the
        # caller may have consumed only the first 40 of them. Paging from it would skip
        # everything in between, and the skip is invisible — the next page is full and
        # plausible.
        "sort_values": sort_values,
        "total": total_value,
        "facets": facets,
        "counts": _counts(aggregations, total_value),
    }


#: Aggregations the builder adds for counts, which are NOT facets.
_COUNT_AGG_NAMES = frozenset({KIND_COUNT_AGG, ASSET_COUNT_AGG})

#: The asset kind, for the distinct-asset fallback.
_ASSET_KIND = "asset"

#: How OpenSearch spells a boolean bucket's ``key_as_string``.
_BOOLEAN_KEY_STRINGS = frozenset({"true", "false"})


def _bucket_value(bucket: dict[str, Any]) -> Any:
    """The value a facet bucket offers, in the form a filter selection accepts back.

    A ``terms`` aggregation over a ``boolean`` field keys its buckets ``1`` / ``0`` and
    spells them ``"true"`` / ``"false"`` only in ``key_as_string``. Offering the numeric key
    made a boolean facet unusable: the panel showed ``1`` and ``0``, and selecting one sent
    ``"1"`` back as a ``terms`` value, which a boolean field refuses outright ("Can't parse
    boolean value [1], expected [true] or [false]"), failing the whole channel.

    Only the boolean spelling is taken. A date bucket also carries ``key_as_string``, and
    switching every bucket to it would change the value every existing date facet sends.
    """
    key_as_string = bucket.get("key_as_string")
    if key_as_string in _BOOLEAN_KEY_STRINGS and bucket.get("key") in (0, 1):
        return key_as_string
    return bucket.get("key")


def _bucket_count(bucket: dict[str, Any]) -> int:
    """A facet bucket's distinct-asset count, falling back to its document count.

    The fallback matters for an index that predates the sub-aggregation: reporting
    ``0`` for every bucket would read as "no matches" rather than "no sub-agg".
    """
    sub = bucket.get(FACET_ASSET_COUNT_AGG)
    if isinstance(sub, dict) and sub.get("value") is not None:
        return int(sub["value"])
    return int(bucket.get("doc_count", 0))


def _counts(aggregations: dict[str, Any], total_documents: int) -> dict[str, Any]:
    """Per-kind counts instead of one blended total.

    ``assets`` is the number of DISTINCT assets represented, including assets that
    matched only through one of their moments — "12 moments across 5 assets" is the
    sentence a user can act on. ``matchedDocuments`` is the raw hit count, named for
    what it actually is so nothing in the response claims to be a count of *results*.

    ``segments`` counts the declared moment kinds (``MOMENT_KINDS``, i.e. the
    ``segments`` target's vocabulary) rather than "everything that is not an asset".
    The comment here used to claim the latter was what kept ``entity`` from being
    counted as a moment, but the expression did the opposite: it summed every non-asset
    bucket, so an ``entity`` bucket would have landed in ``segments`` the day the entity
    projection joined. Deriving the set from the domain catalog means a new kind has to
    be declared a moment to be counted as one.
    """
    kinds = {
        str(b.get("key")): int(b.get("doc_count", 0))
        for b in (aggregations.get(KIND_COUNT_AGG) or {}).get("buckets", [])
    }
    asset_count = (aggregations.get(ASSET_COUNT_AGG) or {}).get("value")
    return {
        "byDocumentKind": kinds,
        "assets": int(asset_count) if asset_count is not None else kinds.get(_ASSET_KIND, 0),
        "segments": sum(count for kind, count in kinds.items() if kind in MOMENT_KINDS),
        "matchedDocuments": total_documents,
    }


#: Characters with special meaning in LUCENE regexp syntax.
#:
#: A terms aggregation's ``include`` is parsed by Lucene's ``RegExp`` with ALL optional
#: operators enabled — NOT by Python's ``re``. ``re.escape`` was therefore escaping the
#: wrong alphabet: it covers Python's operators but leaves ``@`` (Lucene ANYSTRING) and
#: ``<``/``>`` (Lucene INTERVAL) active.
#:
#: That gap was reachable by the most ordinary input the value picker gets. A prefix of
#: ``john@`` compiled to "john, then ANY string", so the suggest list silently returned
#: every value in the field rather than the matching ones — a wrong answer that looks
#: like a working, if oddly generous, autocomplete.
_LUCENE_REGEXP_SPECIALS = frozenset('.?+*|{}[]()"\\#@&<>~')


def _lucene_literal(text: str) -> str:
    """Escape ``text`` so a Lucene regexp matches it literally.

    Backslash-escapes each operator rather than wrapping the value in a quoted literal:
    Lucene's grammar defines a quoted section as a string *without* double quotes, so a
    prefix that itself contains ``"`` cannot be represented that way at all, whereas
    ``\\`` followed by any character is always that literal character.
    """
    return "".join(f"\\{ch}" if ch in _LUCENE_REGEXP_SPECIALS else ch for ch in text)


def _lucene_prefix_pattern(prefix: str) -> str:
    """A Lucene regexp matching values that START with ``prefix``, in any letter case.

    The ``terms`` aggregation's ``include`` has no case-insensitive flag, so each letter becomes
    a two-letter class (``mp`` → ``[mM][pP]``) and everything else is escaped literally. Typing
    ``MP`` into the picker then offers ``mp4``, which a case-sensitive prefix never did, while the
    value offered is still the term as indexed.
    """
    parts: list[str] = []
    for ch in prefix:
        lower, upper = ch.lower(), ch.upper()
        if lower != upper and len(lower) == 1 and len(upper) == 1:
            parts.append(f"[{lower}{upper}]")
        else:
            parts.append(_lucene_literal(ch))
    return "".join(parts) + ".*"


def _aggregations(
    tenant_id: str, projections: Sequence[str] | None, aggs: dict[str, Any]
) -> list[dict[str, Any]]:
    """Run one ``size: 0`` aggregation body on each channel's kind, in one ``msearch``.

    Returns each answered sub-request's ``aggregations``. A sub-request that errored (its
    index is not provisioned yet) contributes nothing, and so does a missing index on the
    whole call: an empty typeahead does not change what a user concludes about their
    library, so the picker is not failed closed on a freshly provisioned tenant.
    """
    body = {"size": 0, "aggs": aggs}
    targets = [MultiSearchTarget(*kind_of(p), body) for p in _projections(projections)]
    try:
        resp = content_indexes.msearch(_client(), targets, tenant=tenant_id, lifecycle=False)
    except AuthorizationException as exc:
        raise FgacDenialError(str(exc)) from exc
    except OpenSearchException as exc:
        if _is_missing_index(str(exc)):
            return []
        raise OpenSearchError(str(exc)) from exc
    return [
        part.get("aggregations") or {}
        for part in resp.get("responses") or []
        if isinstance(part, dict) and not part.get("error")
    ]


def _merged_keys(parts: list[dict[str, Any]], name: str, limit: int) -> list[Any]:
    """The distinct bucket keys of one aggregation across parts, first seen first."""
    keys: dict[Any, None] = {}
    for part in parts:
        for bucket in (part.get(name) or {}).get("buckets", []):
            key = bucket.get("key")
            if key is not None:
                keys.setdefault(key, None)
    return list(keys)[:limit]


def suggest_values(
    *,
    tenant_id: str,
    physical_field: str,
    prefix: str = "",
    limit: int = 20,
    projections: tuple[str, ...] | None = None,
) -> list[str]:
    """Distinct values for a bound field, for the inline-filter value picker.

    Tenant-filtered like every other read. No counts are returned: a
    count computed over the tenant slice would still expose cardinality the caller
    may not be entitled to see once per-document authz lands.

    ``projections`` exists because a bound field lives in ONE kind: suggesting values
    for ``shotType`` against the asset kind would aggregate over documents that cannot
    have it and return nothing, with nothing that looks wrong. Defaulting to every kind
    is safe — a terms aggregation over an absent field contributes no buckets — but a
    caller that knows the field's kind should say so.

    **A missing index returns an empty list here, unlike the query path** (which reports
    per channel under :func:`execute_channels`); see :func:`_aggregations`.
    """
    terms: dict[str, Any] = {"field": physical_field, "size": limit}
    if prefix:
        # `include` is anchored at the start and parsed as a LUCENE regexp, so the
        # prefix has to be escaped in Lucene's dialect before `.*` is appended.
        terms["include"] = _lucene_prefix_pattern(prefix)
    parts = _aggregations(tenant_id, projections, {"values": {"terms": terms}})
    return _merged_keys(parts, "values", limit)


def suggest_values_across_fields(
    *,
    tenant_id: str,
    physical_fields: dict[str, str],
    prefix: str = "",
    limit: int = 20,
    projections: tuple[str, ...] | None = None,
) -> dict[str, list[str]]:
    """Distinct values for SEVERAL bound fields, in one round trip.

    The value-first half of the inline value picker: a user types ``@mp4`` and the picker
    tells them which field that value belongs to, instead of making them name
    ``fld-system-asset-format`` first. That is the completion people reach for, and it is
    only affordable as one request.

    **One body, N aggregations — not N calls to :func:`suggest_values`.** A profile may
    declare a dozen suggestible fields, and per-field calls would put a dozen requests behind
    every debounce interval, per user. One body with one `terms` agg per field is a single
    round trip whose cost is dominated by the shared query, which is the same tenant filter
    either way.

    **Fields of different kinds cost nothing extra.** A `terms` aggregation over a field
    absent from a kind contributes no buckets rather than failing, so every kind can be read
    in the same ``msearch`` and each field answers from wherever it is mapped. That is the
    same property :func:`suggest_values` relies on to make ``projections`` an optimization
    rather than a requirement.

    Args:
        physical_fields: logical ``field_id`` → physical field path. Keyed by field id
            because that is what the caller and the response speak; the physical path is an
            implementation detail of the binding that resolved it.

    Returns:
        ``field_id`` → values, **omitting** fields with no matching values. An empty list and
        an absent key would mean the same thing to a caller and the absent key is cheaper to
        render, so the picker never has to filter out empty groups itself.
    """
    if not physical_fields:
        return {}

    include = _lucene_prefix_pattern(prefix) if prefix else None
    aggs: dict[str, Any] = {}
    # Aggregation keys are the field ids, which are opaque minted ids (`fld-…`) and cannot
    # collide with the namespaced platform agg names used on the query path.
    for field_id, physical in physical_fields.items():
        terms: dict[str, Any] = {"field": physical, "size": limit}
        if include:
            terms["include"] = include
        aggs[field_id] = {"terms": terms}

    parts = _aggregations(tenant_id, projections, aggs)
    out: dict[str, list[str]] = {}
    for field_id in physical_fields:
        values = _merged_keys(parts, field_id, limit)
        if values:
            out[field_id] = values
    return out


#: Where the query → impression → click stream is written (search telemetry).
#:
#: The WRITE alias, never a concrete index: ISM rolls the stream, and a pinned index name would
#: keep writing to a rolled-over generation. Unset means telemetry is not provisioned in this
#: environment, which :func:`record_telemetry` treats as "do nothing" rather than an error.
_TELEMETRY_ALIAS_ENV = "SEARCH_TELEMETRY_WRITE_ALIAS"


def record_telemetry(document: dict[str, Any]) -> bool:
    """Append one impression or click event. Returns whether it was written.

    **Never raises.** This is called from a route that has already served the user's request,
    and telemetry is bookkeeping: an unwritable event must cost the event, not the response.
    Every failure path returns ``False`` and logs at INFO, which is the same posture
    `useRecordSearchHistory` takes on the client for the same reason.

    That tolerance is exactly why the mapping is `dynamic: strict` and why the provisioner
    converges the LIVE write index rather than only newly-created ones (see
    ``SEARCH_TELEMETRY_TEMPLATE_BODY``). A silent write means a rejected document is invisible,
    so the shape has to be wrong loudly at deploy time or not at all.

    No refresh is requested: nothing reads this back to serve a request, so paying for a refresh
    per event would be latency spent on an index only bulk analysis reads.
    """
    alias = os.environ.get(_TELEMETRY_ALIAS_ENV, "")
    if not alias:
        # Not provisioned here. Not a warning: a developer environment without the telemetry
        # stream is a supported posture, and warning per search would be noise.
        return False
    try:
        _client().index(index=alias, body=document)
        return True
    except Exception as exc:  # noqa: BLE001 — see the docstring: telemetry never fails a request
        logger.info(
            "Recording search telemetry failed",
            extra={"error": str(exc), "kind": document.get("kind")},
        )
        return False
