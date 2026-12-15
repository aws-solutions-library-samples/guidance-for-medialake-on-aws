"""POST /search — one blended resource over assets and timeline moments.

Replaces ``POST /search/query`` (assets) and ``POST /search/segments`` (moments). The
two routes shared almost everything: resolve a profile, read its bindings, parse the
query under its syntax policy, compile, execute, return the plan. What they did NOT
share was the index — and that was the whole problem. BM25's ``N``, ``df`` and
``avgdl`` are per collection, so an asset's ``12.4`` and a moment's ``2.43`` were never
on one scale, and merging the two lists by ``_score`` produced an order that looked
plausible and was arbitrary.

**Each kind has its own projection, and the profile declares a CHANNEL per index it
reads.** Scores are comparable within a channel by construction — one population, one
IDF, ``combined_fields`` (BM25F) pooling statistics across the fields it scores — and
are made comparable ACROSS channels by rank-space fusion rather than by sharing an
index. Every declared channel is accounted for in the plan, including any that did not
run: a channel missing from the plan is indistinguishable from one that was never
declared, so a lane dropping out of retrieval would look like a profile that never had
it. If no channel could be searched the request is refused, because an empty page
asserts that the question was answered.

**Moments stay flat.** One row per matched moment, never collapsed into its asset. A
moment's own score is the honest unit; collapsing introduces a second, derived score
that has to be explained, and it caps the moments returned per asset — the wrong trade
for a feature whose whole point is finding specific in and out points.

**Counts are per kind, never one blended total**. "47 results" over a mix of
assets and moments answers neither "how many videos" nor "how many places to look".

**Overlapping segments merge into one moment**. A transcript utterance, a
speaker turn and a scene summary covering 0–7 s of one asset are one moment, and
returning them as three rows makes every per-segment count wrong. Merging happens over a
fetched WINDOW of documents rather than the whole result set, so ``counts`` stays global
and exact while the merge reports its own effect per page under ``merge`` — a global
merged-moment count would require merging every matching segment in the corpus, and
printing a page-scoped number beside the global ones is how "7 moments" becomes the
answer to "how many moments matched".

**What is searchable is governed by the PROFILE.** A clause can only resolve through an
activated binding, so a field no projection revision bound cannot produce
one. Which KINDS come back is decided by the channels the profile declares, because a
channel names the index it reads — there is no ``document_kind`` filter left to compile,
since choosing kinds now IS choosing indexes.

**No profile ⇒ 503, never a fallback**. With no profile there are no
bindings, and guessing a default field is exactly the unvalidated behaviour the binding
model exists to remove.

"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from aws_lambda_powertools import Logger
from domain import grammar
from domain.channel_execution import (
    AllChannelsUnavailable,
    ChannelSkipReason,
    channel_degradations,
    channel_skipped,
    is_partial,
    require_any_searched,
)
from domain.channel_weighting import is_routable, resolve_channel_weights
from domain.composite_cursor import (
    ChannelStream,
    CompositeCursor,
    merge_sorted_channels,
)
from domain.diversity import apply_diversity_cap
from domain.exceptions import FgacDenialError
from domain.field_binding import BindingSet, Operation
from domain.field_order import order_rows_by_field
from domain.fusion import hits_from_documents, render_join_key, rrf
from domain.modality_mapping import channel_weights_from_modalities
from domain.moment_merge import MOMENT_KEY, MOMENT_KINDS, merge_moments, overlay_of
from domain.phase_timings import PhaseTimings
from domain.profile import (
    DEFAULT_MAX_CLIPS_PER_ASSET,
    ChannelKind,
    Degradation,
    DegradationKind,
    RoutingMode,
    SearchChannel,
    SemanticGranularity,
    document_kinds_for,
    executable_view,
    resolve_profile,
    resolve_semantic,
    selectable_profiles,
    semantic_is_executable,
)
from domain.query_builder import (
    INTRINSIC_SORT_KEYS,
    PRESENCE_MODES,
    build_query,
    physical_sort_field,
)
from domain.request_shaping import (
    EntityFilter,
    narrow_targets,
    project_item,
    read_list_param,
    resolve_entity_filter,
    resolve_fields,
    resolve_types,
)
from domain.rerank import (
    RERANK_NOT_ATTEMPTED,
    RerankSkipReason,
    apply_rerank,
    rerank_skipped,
)
from domain.rerank_rendering import render_rows, rendering_plan
from domain.result_set import (
    MaterializedResultSet,
    ResultRow,
    page_of,
    result_set_key,
)
from handler import app, tracer
from infra import (
    collection_access_gateway,
    diagnostics,
    intent_router_gateway,
    profile_store,
    rerank_gateway,
    result_set_store,
    search_gateway,
)
from infra.content_kinds import (
    PROJECTION_ENTITY,
    PROJECTION_FOR_KIND,
    PROJECTION_IDS,
    projected_fields,
    read_index,
)
from infra.search_gateway import ChannelRequest

from shared_utilities import encode_cursor, error_response, get_current_context, json_response
from shared_utilities.exceptions import ValidationError

logger = Logger(child=True)


def _projections_for(kinds: tuple[str, ...]) -> tuple[str, ...]:
    """The projections a set of document kinds lives in, in stable order.

    One index per kind, so choosing kinds IS choosing indexes — there is no
    ``document_kind`` filter left to compile. Empty kinds yields every projection
    rather than none: a request that resolved no kind has asked a question with no
    possible answer, and searching nothing returns an empty page indistinguishable
    from no matches.
    """
    ordered = [
        p
        for p in PROJECTION_IDS
        if p in {PROJECTION_FOR_KIND[k] for k in kinds if k in PROJECTION_FOR_KIND}
    ]
    return tuple(ordered) or PROJECTION_IDS


_MAX_PAGE_SIZE = 100
_DEFAULT_PAGE_SIZE = 24

#: Ceiling on vector lanes run at once by :func:`_resolve_vector_channels`.
#:
#: A bound rather than "one thread per lane" because the lane count comes from the
#: PROFILE, which an operator edits — an unbounded pool would let a profile author
#: decide how many concurrent OpenSearch requests a single search issues, and a
#: k-NN query is the most expensive thing this service asks the cluster for.
#:
#: Six is above the realistic lane count (a modality-complete profile has one lane per
#: modality) so the bound normally does not bind at all; it exists to keep a
#: mis-authored profile from turning one request into a fan-out. Raising it costs
#: cluster concurrency, not Lambda CPU: every step in a lane is I/O.
_MAX_VECTOR_LANE_WORKERS = 6

#: Ceiling for ``POST /search/suggestions``' ``limit``. A suggest list is a typeahead
#: affordance, not a page of results.
_MAX_SUGGEST_LIMIT = 50
_DEFAULT_SUGGEST_LIMIT = 20

#: The over-fetch multiplier is GONE, along with the fetch ceiling it was capped by.
#:
#: Both existed because merging ran over a PAGE-sized window and had to guess how many
#: documents a page's worth of merged rows would need. The merge now runs over each
#: channel's whole retrieved window before fusion, so there is no page boundary for a
#: moment to straddle and nothing to over-fetch against: depth is `channel.retrieve_depth`
#: bounded by `fusion.depth`, both of them profile settings rather than guesses.


class _NoProfile(Exception):
    """Raised internally when no profile resolves, so each route can 503 in one place."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def _required_str(raw: object, *, name: str, default: str) -> str:
    """Take a string out of the request body, or raise ``ValidationError``.

    The companion to :func:`_bounded_int`, and it exists for the same reason: an
    unhandled type in a route surfaces as a **500**, so a malformed request is reported
    to the caller as a server fault with nothing to correct.

    The live case was ``sort``. It is a field id — a plain string — but a sort control
    naturally suggests the object shape ``{"fieldId": ..., "direction": ...}``, and a
    dict reaching ``sort_key not in INTRINSIC_SORT_KEYS`` raises ``TypeError:
    unhashable type: 'dict'``. The message names the expected shape, because "internal
    server error" told the caller their perfectly reasonable guess was our fault.

    An absent value (or ``""``) takes the default; a present value of the wrong type is
    the caller's error, never coerced with ``str()`` — ``str({...})`` would produce a
    field id nothing binds and turn a clear 400 into a silent empty page.
    """
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        raise ValidationError(f"{name} must be a string, not {type(raw).__name__}")
    return raw


def _bounded_int(raw: object, *, name: str, default: int, minimum: int, maximum: int) -> int:
    """Parse an integer out of the request body, or raise ``ValidationError``.

    Every numeric body value goes through here because the two obvious shortcuts are
    both wrong at the same place:

    * ``int(raw)`` raises ``ValueError`` for ``"abc"`` and ``TypeError`` for a list, and
      an uncaught exception in a route surfaces as a **500** — a malformed request
      reported to the caller as a server fault.
    * ``min(int(raw), maximum)`` bounds only the top. ``min(-5, 50)`` is ``-5``, so a
      negative page/limit reaches OpenSearch as a negative ``size``.

    An absent value (or ``""``, which is what an empty form field sends) takes the
    default; anything present but out of range is the caller's error, not a clamp.
    """
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)  # type: ignore[call-overload]
    except (TypeError, ValueError) as exc:
        raise ValidationError(f"{name} must be an integer between {minimum} and {maximum}") from exc
    if value < minimum or value > maximum:
        raise ValidationError(f"{name} must be an integer between {minimum} and {maximum}")
    return value


def _body_mapping(raw: object, *, name: str) -> dict:
    """Return a JSON object from the request body, or raise ``ValidationError``.

    ``body.get(name) or {}`` tolerates only a *falsy* wrong type: ``"filters": []``
    works by accident, while ``"filters": [{"a": 1}]`` reaches ``.get`` on a list and
    raises ``AttributeError`` — another 500 for what is a malformed request. Validating
    the type is the same amount of code and answers 400.
    """
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValidationError(f"{name} must be an object")
    return raw


#: The only keys ``filters`` may carry. Anything else is a request this contract does not
#: speak, refused rather than reinterpreted (4).
_FILTER_KEYS: tuple[str, ...] = ("values", "ranges", "presence", "entities", "collectionId")

#: Longest collection id the filter accepts. Ids are minted by Collections and are short;
#: the bound keeps a hostile value out of the query body and the cache key.
_COLLECTION_ID_MAX = 128


def _collection_id(raw: object) -> str | None:
    """Validate ``filters.collectionId``: one collection id, or ``None`` when absent.

    A string, not a list: the filter answers "what is in this collection", and one
    request names one collection. Anything else is a 400 the caller can fix.
    """
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip() or len(raw) > _COLLECTION_ID_MAX:
        raise ValidationError(
            f"filters.collectionId must be a collection id of 1 to {_COLLECTION_ID_MAX} characters"
        )
    return raw.strip()


def _split_filters(raw: dict) -> tuple[dict, dict, dict]:
    """Split a request's ``filters`` into ``(values, ranges, presence)``.

    One shape only (4): ``{"values": {fieldId: [...]}, "ranges": {fieldId:
    {"gte": .., "lte": ..}}, "presence": {fieldId: "exists" | "missing"}}``, every member
    optional. The frontend and the interface agent's Gateway spec both send it. A fourth
    member, ``entities`` (2), is read by :func:`resolve_entity_filter`.

    A flat ``{fieldId: [...]}`` body used to be accepted as an alias for the agent. It is
    refused now, by name, because the spec that taught it is gone and "accepted" was never
    "honoured": the spec's flat names (``assetType``) were not the profile's field ids
    (``asset.assetType``), so the agent's filters degraded to ``fieldNotExposedByProfile``
    and returned unfiltered rows. A 400 naming the allowed keys is a request the caller can
    fix; a reinterpretation is not.

    Field ids are not validated here — :func:`domain.query_builder._facet_filters` reports an
    unexposed field (``fieldNotExposedByProfile``) and an unbound one
    (``projectionBindingMissing``) separately, because they have different fixes.
    """
    unknown = sorted(k for k in raw if k not in _FILTER_KEYS)
    if unknown:
        raise ValidationError(
            f"filters accepts only {list(_FILTER_KEYS)}; got {[k[:40] for k in unknown[:5]]}. "
            'Nest selections as {"values": {"<fieldId>": ["..."]}}'
        )
    return (
        _body_mapping(raw.get("values"), name="filters.values"),
        _body_mapping(raw.get("ranges"), name="filters.ranges"),
        _body_mapping(raw.get("presence"), name="filters.presence"),
    )


def _media_selections(facet_selections: dict, entity_filter: EntityFilter, profile) -> dict:
    """The facet selections the MEDIA channels compile: the caller's plus the entity filter.

    Under ``assetCombination: and`` the selected ids and type ids become selections on the
    profile's logical entity fields at its ``linkDepth`` — from there they travel through the
    same binding resolution every facet uses, so a projection that lacks the field reports
    ``projectionBindingMissing`` for its lane rather than silently matching everything.
    Under ``none`` the media channels compile exactly what the caller sent.
    """
    if not entity_filter or not profile.entities.narrows_media:
        return facet_selections
    ids_field, types_field = profile.entities.entity_field_ids
    merged = {k: list(v) for k, v in facet_selections.items()}
    if entity_filter.ids:
        merged[ids_field] = sorted({*merged.get(ids_field, []), *entity_filter.ids})
    if entity_filter.type_ids:
        merged[types_field] = sorted({*merged.get(types_field, []), *entity_filter.type_ids})
    return merged


def _validate_presence_modes(presence: dict) -> None:
    """Reject a presence mode that is not one of the two the query builder can compile.

    A 400 here, unlike the field-level checks below, because the caller CAN fix it: the field
    id is a per-tenant question that only binding resolution can answer, but the operator
    vocabulary is fixed by this contract. Dropping an unknown mode instead would run an
    unfiltered search and return a plausible page — a silent success the caller cannot see.
    """
    unsupported = sorted(
        f"{field_id}={mode!r}"
        for field_id, mode in presence.items()
        if not (isinstance(mode, str) and mode in PRESENCE_MODES)
    )
    if unsupported:
        allowed = ", ".join(sorted(PRESENCE_MODES))
        raise ValidationError(
            f"filters.presence accepts only {allowed}; got {', '.join(unsupported)}"
        )


def _decode_offset(cursor: str | None) -> int:
    """Decode the opaque pagination cursor into an OFFSET into the materialized ordering.

    An offset, not a ``search_after`` tuple: a fused ordering is not any index's sort order,
    so there is nothing for a sort tuple to resume from. Position within the
    materialized set is the only cursor that means anything.

    **The cursor carries the offset and nothing else.** The cache key is always recomputed
    from the request, so a cursor cannot point at an ordering the caller did not derive —
    and since the key hashes the tenant, a cursor that carried it would make a forged cursor
    a cross-tenant read.

    A malformed, stale or negative cursor yields 0 rather than raising: the caller then
    serves page 1, which is a better outcome than a 400 on a bookmarked URL.
    """
    if not cursor:
        return 0
    try:
        from shared_utilities import decode_cursor

        offset = decode_cursor(cursor).get("offset")
        return max(0, int(offset)) if isinstance(offset, int | str) else 0
    except Exception:  # noqa: BLE001 — a bad cursor must not fail the request
        logger.info("Ignoring an undecodable search cursor")
        return 0


def _decode_cursor_payload(cursor: str | None) -> dict:
    """Decode an opaque cursor into its payload dict, or ``{}``.

    Undecodable is page one, never a 400. The regimes read different shapes out of the same
    envelope — an offset under relevance, per-channel positions under a field sort — and a
    cursor minted under one regime simply does not carry the other's key, so switching sort
    mid-paging restarts rather than resuming at a position that means nothing.
    """
    if not cursor:
        return {}
    try:
        from shared_utilities import decode_cursor

        payload = decode_cursor(cursor)
        return payload if isinstance(payload, dict) else {}
    except Exception:  # noqa: BLE001 — a bad cursor must not fail the request
        logger.info("Ignoring an undecodable search cursor")
        return {}


def _resolve_runnable(
    tenant_id: str,
    has_permission,
    *,
    requested_id: str | None = None,
    last_used_id: str | None = None,
    user_default_id: str | None = None,
):
    """Resolve a profile, read its bindings, and return the EXECUTABLE view of it.

    The three routes in this module must agree on every step of this, or the UI
    advertises controls the query path drops — which is how a facet over nothing looked
    like a working filter. Sharing the resolution rather than repeating it is what keeps
    ``/search/capabilities`` honest about ``POST /search``.
    """
    all_profiles = profile_store.list_profiles(tenant_id)
    available = selectable_profiles(all_profiles, has_permission=has_permission)
    profile, resolution_degradations = resolve_profile(
        requested_id=requested_id,
        last_used_id=last_used_id,
        user_default_id=user_default_id,
        tenant_default_id=profile_store.get_default_profile_id(tenant_id),
        available=available,
    )
    if profile is None:
        # Explicit and actionable. Silently searching a guessed field would look
        # like a working search returning poor results.
        raise _NoProfile(
            "No search profile is available for this request. An administrator "
            "must publish a profile and set the tenant default."
        )

    # ONE channel is dispatched per request, and every channel that is not is NAMED.
    #
    # Channels come from the profile now, not from its targets: a channel states the
    # index it reads and the fields it reads there, which is a fact `targets` could only
    # imply. Deriving from targets meant guessing a projection per kind.
    #
    # It is tempting to query every declared channel at once and send one body — but
    # that is structurally wrong, not merely unfused:
    #
    # * the same logical field binds to DIFFERENT physical fields per projection
    #   (`fld-…-title` → `title` on an asset, `asset_title` on a segment), which one
    #   flat binding map cannot represent;
    # * `combined_fields` ERRORS on a field that is unmapped or non-text in any queried
    #   index rather than skipping that clause, so one body over heterogeneous indexes
    #   takes the whole query down;
    # * a `search_after` cursor is per-index and does not compose across them.
    #
    # All three are answered by per-channel compilation plus rank fusion and a composite
    # cursor. Compilation exists; fusion and the cursor do not yet. So exactly one
    # channel is dispatched and the rest are SKIPPED WITH A REASON — carried through the
    # same fan-out machinery as a channel that fails, so a caller is told what it did not
    # get instead of receiving a silently partial answer.
    targets = _channel_targets(profile, tenant_id)

    # EVERY projection the profile's channels read, not just the dispatched one.
    #
    # A field is bound in exactly one projection, so validating a blended profile against a
    # single projection reports every other channel's fields as unbound — `executable_view`
    # then trims them, empties those channels, and refuses a profile that is entirely
    # healthy. Loading the set makes each channel answerable against the index it reads.
    bindings = BindingSet(
        {
            projection: loaded
            for projection in sorted({t.projection for t in targets})
            if (loaded := profile_store.latest_binding_projection(tenant_id, projection))
            is not None
        }
    )
    runnable, degradations = executable_view(profile, bindings)

    return (
        runnable,
        bindings,
        tuple(resolution_degradations) + tuple(degradations),
        targets,
        # The AUTHORED profile, before `executable_view` trimmed anything.
        #
        # Needed to tell "this profile never offered that sort" from "this profile offers it
        # and no projection binds it". The trimmed view cannot distinguish them — an unbound
        # sort is simply absent from it — and the two are different faults: the first is a
        # closed door the caller should not have knocked on, the second is an advertised
        # control that cannot be honoured, which the sort contract says to REFUSE rather than answer
        # in a different order.
        profile,
    )


@dataclass(frozen=True)
class _ChannelTarget:
    """One declared channel and whether this request will dispatch it.

    Resolved BEFORE the query is compiled, because the set of channels — and which one
    runs — decides which projection's bindings compile the query at all.
    """

    channel_id: str
    projection: str
    index: str
    #: The declared channel, or ``None`` for a profile that declares none and is being
    #: served from its targets. ``build_query(channel=None)`` compiles the flattened
    #: field set, which is correct for exactly that case: with no channels there is no
    #: per-channel field split to honour.
    channel: SearchChannel | None
    dispatch: bool
    skip_reason: str = ""
    skip_detail: str = ""
    #: Set when the request's ``types`` excluded this channel's kind. Such a channel is not
    #: dispatched AND is not retrieved by the semantic path either — ``dispatch`` alone
    #: does not say that, because vector lanes are never dispatched yet still retrieve.
    excluded: bool = False


def _channel_targets(profile, tenant_id: str) -> tuple[_ChannelTarget, ...]:
    """Every channel this request will account for, in the profile's channel order.

    **Every LEXICAL channel is dispatched.** A vector channel is not: its body is a KNN
    query rather than a compiled ``bool``, so dispatching one would either fail or, worse,
    silently send it a lexical body and return lexical rows from a lane the user believes is
    semantic.

    A vector channel is instead retrieved SEPARATELY, by
    :func:`_retrieve_semantic_outcomes`, which embeds the query and asks the Indexes
    Service. It still occupies its position in this list, because fusion tie-breaks on
    channel order and a lane that moved would paginate differently.

    A profile whose every channel is a vector channel therefore has NO dispatchable target
    for the multi-search — which is correct and no longer fatal: the semantic lane can
    still answer. What IS refused is a request where no lane at all produced a result set.

    A profile that declares no channel at all is served from its targets, and the projections
    it does not search are reported the same way a channel would be. That path exists for a
    profile projected before channels were stored; it is not a fallback for a channel that
    failed to resolve.
    """
    channels = tuple(profile.channels or ())
    if channels:
        return tuple(
            _ChannelTarget(
                channel_id=channel.channel_id,
                projection=channel.projection,
                index=read_index(channel.projection, tenant_id),
                channel=channel,
                dispatch=channel.is_lexical,
                skip_reason=(
                    ""
                    if channel.is_lexical
                    else ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE.value
                ),
                skip_detail=(
                    ""
                    if channel.is_lexical
                    else (
                        f"channel {channel.channel_id!r} retrieves by vector; it is served "
                        "by the semantic path rather than the multi-search"
                    )
                ),
            )
            for channel in channels
        )

    projections = _projections_for(document_kinds_for(profile.targets)[0])
    return tuple(
        _ChannelTarget(
            channel_id=projection,
            projection=projection,
            index=read_index(projection, tenant_id),
            channel=None,
            dispatch=True,
        )
        for projection in projections
    )


#: Top-level document fields each channel's kind maps, for validating ``fields``.
_PROJECTED_FIELDS: dict[str, frozenset[str]] = {p: projected_fields(p) for p in PROJECTION_IDS}


def _narrow_to_types(
    targets: tuple[_ChannelTarget, ...], kinds: tuple[str, ...] | None
) -> tuple[_ChannelTarget, ...]:
    """Mark every channel whose projection holds no requested kind as excluded.

    Marked, never removed: fusion tie-breaks on channel order and the plan reports every
    declared channel, so a lane the caller narrowed away is still accounted for — with a
    reason that says the caller chose it rather than that something failed.
    """
    if kinds is None:
        return targets
    wanted = {PROJECTION_FOR_KIND[k] for k in kinds if k in PROJECTION_FOR_KIND}
    return tuple(
        t
        if t.projection in wanted
        else replace(
            t,
            dispatch=False,
            excluded=True,
            skip_reason=ChannelSkipReason.TYPE_NOT_REQUESTED.value,
            skip_detail=(
                f"channel {t.channel_id!r} reads {t.projection!r}, which holds no type "
                f"this request asked for ({', '.join(kinds)})"
            ),
        )
        for t in targets
    )


def _retrieve_semantic_outcomes(
    outcomes: tuple,
    targets: tuple[_ChannelTarget, ...],
    *,
    query_text: str,
    tenant_id: str,
    semantic_requested: bool,
    field_sorted: bool = False,
    granularity: SemanticGranularity = SemanticGranularity.SEGMENT,
    max_clips_per_asset: int = DEFAULT_MAX_CLIPS_PER_ASSET,
    relevance_channel_ids: frozenset[str] | None = None,
    constraint_filters: Sequence[dict] = (),
    rebound_providers: list[tuple[str, str]] | None = None,
    narrowing_by_projection: dict[str, Sequence[dict]] | None = None,
    timings: PhaseTimings | None = None,
) -> tuple:
    """Replace each vector channel's placeholder outcome with a real retrieval.

    Runs AFTER the multi-search rather than inside it, because a k-NN query over the
    vector plane is a different call to a different service — it cannot ride in an
    OpenSearch ``_msearch`` body. The channel keeps its POSITION in the outcome list
    either way, since fusion tie-breaks on channel order and a lane that moved would
    paginate differently.

    **Semantic runs only when it is asked for.** The profile makes the lane available;
    the request turns it on. Embedding a query costs a Bedrock round trip measured at
    about five seconds, so doing it unrequested would put that on every keyword search
    — and the toggle would then be a control that changes nothing but latency.
    An unrequested vector channel keeps its skip, with a reason that says so.

    A failure here is contained to its own channel: the lexical lanes have already
    returned, and one unreachable lane must not take down an answer the others can
    give. That is the whole contract of ``ChannelOutcome`` — a failed lane is
    distinguishable from an empty one, and the reason travels with the row count.
    """
    if not targets:
        return outcomes

    # Vector AND provider channels: both are the semantic half, both are switched on by
    # the same toggle, and both cost a model call per query — one through the Models
    # Service, the other inside the tenant's knowledge base.
    vector_targets = {
        t.channel_id: t
        for t in targets
        if t.channel is not None and t.channel.is_semantic and not getattr(t, "excluded", False)
    }
    if not vector_targets:
        return outcomes

    # A provider-backed profile ranks from its provider alone. The vector
    # lanes are dropped BEFORE the embed, because their cost is the embed: paying a
    # Bedrock round trip for rows that are excluded from fusion by configuration is the
    # one case where the lane is both perfectly healthy and definitely not wanted.
    if relevance_channel_ids is not None:
        excluded = {
            channel_id: target
            for channel_id, target in vector_targets.items()
            if channel_id not in relevance_channel_ids
        }
        if excluded:
            vector_targets = {
                channel_id: target
                for channel_id, target in vector_targets.items()
                if channel_id in relevance_channel_ids
            }
            outcomes = tuple(
                channel_skipped(
                    outcome.channel_id,
                    outcome.index,
                    reason=ChannelSkipReason.PROVIDER_EXCLUSIVE.value,
                    detail=(
                        f"channel {outcome.channel_id!r} did not retrieve: this profile "
                        "ranks from its search provider only"
                    ),
                )
                if outcome.channel_id in excluded
                else outcome
                for outcome in outcomes
            )
        if not vector_targets:
            return outcomes

    if not semantic_requested or field_sorted:
        # Skipped BEFORE the embed. A field sort renders by merge-sorting each channel's
        # natively sorted lane, which needs a sort value per row; a vector lane is
        # ordered by similarity and has none, so including it would either corrupt the
        # merge or silently append its rows after every sorted one. Paying for an
        # embedding whose rows cannot be used is worse than not offering the lane.
        detail = (
            "semantic retrieval was not requested for this search"
            if not semantic_requested
            else (
                "a field sort merges each channel's natively sorted lane, and a vector "
                "lane is ordered by similarity with no sort value to merge on"
            )
        )
        return tuple(
            channel_skipped(
                outcome.channel_id,
                outcome.index,
                # Not requested is a CHOICE; a field sort excluding vector lanes is a
                # real limit on this search and stays "unavailable".
                reason=(
                    ChannelSkipReason.SEMANTIC_NOT_REQUESTED.value
                    if not semantic_requested
                    else ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE.value
                ),
                detail=detail,
            )
            if outcome.channel_id in vector_targets
            else outcome
            for outcome in outcomes
        )

    # Imported lazily so a keyword-only deployment never pays the import, and so the
    # test seam is a patch on this module rather than a global.
    from infra.query_embedding_gateway import embed_query_with_source  # noqa: PLC0415
    from infra.vector_retrieval import retrieve_vector_channel  # noqa: PLC0415
    from infra.vector_route_gateway import query_route  # noqa: PLC0415

    # ONE embedding per (model, text) for the whole search, however many lanes share it. The
    # lanes run concurrently, so each used to miss the container cache at the same moment and
    # embed the same text again: three Marengo calls per new query on the default profile.
    # The first lane to ask embeds; the others wait on its future and get the same vector, or
    # the same error.
    embedded: dict[tuple[str, str], Future] = {}
    embed_lock = threading.Lock()

    def _embed(text: str, model_id: str) -> list[float]:
        with embed_lock:
            future = embedded.get((model_id, text))
            owner = future is None
            if owner:
                future = embedded[(model_id, text)] = Future()
        if owner:
            started = time.perf_counter()
            try:
                vector, source = embed_query_with_source(text, model_id, tenant_id=tenant_id)
            except BaseException as exc:  # noqa: BLE001 — handed to every waiting lane
                future.set_exception(exc)
            else:
                future.set_result(vector)
                if timings is not None:
                    timings.note("queryVectorSource", source)
            finally:
                if timings is not None:
                    timings.add("queryEmbed", time.perf_counter() - started)
        return future.result()

    def _timed(channel_id: str, name: str, fn):
        """``fn`` with each call timed as step ``name`` of lane ``channel_id``."""
        if timings is None:
            return fn

        def call(*args, **kwargs):
            with timings.lane(channel_id, name):
                return fn(*args, **kwargs)

        return call

    # The tenant's provider row, read ONCE per request and only when a provider channel
    # is in play. One per tenant by construction, so one read serves every provider
    # channel; a lane naming a different provider id is skipped by the retrieval.
    provider_row = None
    if any(t.channel.is_provider for t in vector_targets.values()):
        from infra import provider_store  # noqa: PLC0415

        provider_row = provider_store.get_active_provider(tenant_id)

    # Lanes served by a provider other than the one they name, collected for the caller so
    # the substitution reaches the plan rather than only the log.
    rebound: list[tuple[str, str]] = rebound_providers if rebound_providers is not None else []

    def _retrieve(target) -> Any:
        if target.channel.is_provider:
            from infra.bedrock_kb_gateway import retrieve as kb_retrieve  # noqa: PLC0415
            from infra.provider_retrieval import retrieve_provider_channel  # noqa: PLC0415

            # THE CHANNEL'S id WINS WHILE IT NAMES A PROVIDER THAT EXISTS, so a lane can
            # never be served by a provider it did not ask for. When it names one that is
            # GONE, the tenant's active provider serves it instead and the substitution is
            # reported.
            #
            # Strict matching alone looked correct and broke the feature in its most
            # ordinary workflow. A tenant may hold one provider, so the only way to
            # reconfigure is to delete and re-add — which mints a new id and leaves every
            # profile channel naming the deleted one. Retrieval then skipped the lane, and
            # skipped it SILENTLY: the knowledge base was healthy and fully indexed, the
            # provider read `ready`, and search returned zero rows from it with nothing in
            # `degradations` to say why. Requiring an operator to re-save a profile they
            # never edited, to repair a link they never authored, is not a contract worth
            # keeping over a self-healing one.
            named_is_live = (
                provider_row is not None and provider_row.provider_id == target.channel.provider_id
            )
            matching = provider_row if named_is_live else None
            if (
                matching is None
                and provider_row is not None
                and target.channel.provider_id is not None
            ):
                matching = provider_row
                rebound.append((target.channel.channel_id, target.channel.provider_id))
            # The constraint half: a provider lane cannot evaluate a facet clause, so when
            # the profile ranks from it alone the admitted set has to come from the index.
            # Passed as the FETCHER rather than applied afterwards so the lane's own
            # "asked for N, got back M" accounting already sees the exclusions — a hit the
            # filters refuse is indistinguishable, and should be, from one whose document
            # has been deleted.
            provider_narrowing = constraint_filters or (
                (narrowing_by_projection or {}).get(getattr(target.channel, "projection", None))
                or ()
            )
            fetch = (
                partial(search_gateway.fetch_documents_admitted, filter_clauses=provider_narrowing)
                if provider_narrowing
                else search_gateway.fetch_documents
            )
            return retrieve_provider_channel(
                target.channel,
                matching,
                query_text=query_text,
                tenant_id=tenant_id,
                index=target.index,
                k=target.channel.retrieve_depth or 50,
                retrieve=kb_retrieve,
                fetch_documents=fetch,
                granularity=granularity,
                max_clips_per_asset=max_clips_per_asset,
            )
        # Held to the reader's narrowing at hydration, exactly as the provider lane is.
        lane_narrowing = (narrowing_by_projection or {}).get(
            getattr(target.channel, "projection", None)
        ) or ()
        vector_fetch = (
            partial(search_gateway.fetch_documents_admitted, filter_clauses=lane_narrowing)
            if lane_narrowing
            else search_gateway.fetch_documents
        )
        return retrieve_vector_channel(
            target.channel,
            query_text=query_text,
            tenant_id=tenant_id,
            index=target.index,
            k=target.channel.retrieve_depth or 50,
            embed_query=_embed,
            query_route=_timed(target.channel_id, "routeQuery", query_route),
            fetch_documents=_timed(target.channel_id, "fetchDocuments", vector_fetch),
            granularity=granularity,
            max_clips_per_asset=max_clips_per_asset,
        )

    # CONCURRENTLY, because each vector channel independently embeds the query, queries
    # its route and joins the documents back — three network round trips per lane, and
    # a serial loop paid them once per channel. A three-lane profile therefore spent
    # roughly three times what one lane costs while every request sat waiting on I/O.
    #
    # Threads rather than processes: every step is I/O-bound, so the GIL is released
    # for the part that takes the time. `retrieve_vector_channel` is safe to run this
    # way because it NEVER RAISES — every failure travels back inside the
    # `ChannelOutcome`, which is what keeps a failed lane distinguishable from an empty
    # one whether it ran first or last.
    #
    # ORDER IS REBUILT FROM THE INPUT, not from completion. `rrf` documents that
    # channel order decides tie-breaks, so collecting in completion order would let two
    # identical requests fuse in different orders and paginate differently — a race
    # that would surface as an occasional reshuffled page rather than as an error.
    ordered: dict[int, Any] = {}
    pending = [
        (position, target)
        for position, outcome in enumerate(outcomes)
        if (target := vector_targets.get(outcome.channel_id)) is not None
        and target.channel is not None
    ]

    def _lane(target) -> Any:
        if timings is None:
            return _retrieve(target)
        with timings.lane(target.channel_id, "total"):
            return _retrieve(target)

    if len(pending) == 1:
        # One lane: a pool would add a thread and a queue to do the same single call.
        position, target = pending[0]
        ordered[position] = _lane(target)
    elif pending:
        with ThreadPoolExecutor(
            max_workers=min(len(pending), _MAX_VECTOR_LANE_WORKERS),
            thread_name_prefix="vector-lane",
        ) as pool:
            futures = {pool.submit(_lane, target): position for position, target in pending}
            for future in futures:
                ordered[futures[future]] = future.result()

    return tuple(ordered.get(position, outcome) for position, outcome in enumerate(outcomes))


def _unavailable(exc: _NoProfile):
    return error_response(code="PROFILE_UNAVAILABLE", message=exc.message, status_code=503)


def _profile_revision_conflict(raw: object, profile):
    """A 409 when the request was shaped for a different profile revision, else ``None``.

    Absent means the caller did not shape the request from capabilities (an agent, a script),
    and is not checked. A present value of the wrong type is the caller's error. The conflict
    carries the CURRENT revision so a client can tell "refresh and retry" from a loop.
    """
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValidationError("profileRevision must be an integer")
    if raw == profile.revision:
        return None
    return error_response(
        code="PROFILE_REVISION_CHANGED",
        message=(
            f"profile {profile.profile_id!r} is at revision {profile.revision}; this request "
            f"was built for revision {raw}. Refresh the search capabilities and retry."
        ),
        status_code=409,
        details=[{"field": "profileRevision", "message": str(profile.revision)}],
    )


def _channels_unavailable(exc: AllChannelsUnavailable):
    """503 for a search whose every retrieval lane was unreachable or unrunnable.

    503 rather than 200-with-nothing: an empty page asserts that the question was
    answered and the answer was "nothing", which is the one claim that cannot be made
    when nothing was searched. And 503 rather than 500: the service is intact and the
    request was valid, so this is a dependency failure the caller may retry.

    The per-channel breakdown travels in ``details`` because "search is unavailable"
    alone leaves an operator with nothing to check.
    """
    return error_response(
        code="SEARCH_UNAVAILABLE",
        message=(
            "No search channel could be queried, so no result set exists to return. "
            "This is not an empty library."
        ),
        status_code=503,
        details=[
            {"field": o.channel_id, "message": f"{o.state.value}: {o.reason}"} for o in exc.outcomes
        ],
    )


def _pin_collection(body: object, collection_id: str) -> dict:
    """The body of ``POST /search/collections/<id>``: the path's collection as the filter."""
    pinned = dict(_body_mapping(body, name="body"))
    filters = dict(_body_mapping(pinned.get("filters"), name="filters"))
    named = filters.get("collectionId")
    if named is not None and named != collection_id:
        raise ValidationError("filters.collectionId must match the collection in the path")
    filters["collectionId"] = collection_id
    pinned["filters"] = filters
    return pinned


@app.post("/search")
@app.post("/search/collections/<collection_id>")
@tracer.capture_method
def content_search(collection_id: str | None = None):
    """Execute one profile-resolved search over every kind the profile targets.

    ``POST /search/collections/<collection_id>`` is the same search limited to one collection
    (the Gateway's ``search_collection`` tool): the id from the path becomes
    ``filters.collectionId``, and a body that names another collection is a 400.
    """
    ctx = get_current_context()
    body = app.current_event.json_body or {}
    if collection_id is not None:
        body = _pin_collection(body, collection_id)
    # Wall time per phase, reported as `searchPlan.timings` and in one log line.
    timings = PhaseTimings()

    # `int()` on a non-numeric body value raises ValueError, which surfaces as a 500 —
    # a malformed request reported as a server fault. Parse it as the validation it is.
    page_size = _bounded_int(
        body.get("pageSize"),
        name="pageSize",
        default=_DEFAULT_PAGE_SIZE,
        minimum=1,
        maximum=_MAX_PAGE_SIZE,
    )

    try:
        with timings.phase("profile"):
            runnable, bindings, degradations, targets, authored = _resolve_runnable(
                ctx.tenant_id,
                ctx.has_permission,
                requested_id=body.get("profileId"),
                last_used_id=body.get("lastUsedProfileId"),
                user_default_id=body.get("userDefaultProfileId"),
            )
    except _NoProfile as exc:
        return _unavailable(exc)

    # The caller shaped this request from capabilities for ONE revision of the profile — its
    # facets, sorts, scope and entity behaviour. If the profile has been republished since,
    # executing the request would apply revision N's controls to revision N+1's semantics, and
    # the page would look like a working search over a contract nobody asked for. Refused so
    # the client refreshes capabilities and retries once.
    revision_conflict = _profile_revision_conflict(body.get("profileRevision"), authored)
    if revision_conflict is not None:
        return revision_conflict

    # Caller-side narrowing (see `domain.request_shaping`). Read from the body, or from the
    # query string for a caller that forwards parameters verbatim; the body wins.
    query_params = app.current_event.query_string_parameters or {}
    # The kinds this request CAN return are the ones its channels read — not `targets`
    # alone, because a profile that declares channels is served from them.
    channel_projections = {t.projection for t in targets}
    profile_kinds = tuple(
        kind
        for kind, projection in PROJECTION_FOR_KIND.items()
        if projection in channel_projections
    )
    requested_types = resolve_types(
        read_list_param(body, query_params, "types"), profile_kinds=profile_kinds
    )
    targets = _narrow_to_types(targets, requested_types)
    # Keys the materialized ordering. The requested kinds are spelled out as well as the
    # narrowed target names, so two requests differing only in `types` can never share a
    # cached ordering even for a profile that declares no `targets`.
    effective_targets = (
        narrow_targets(tuple(runnable.targets or ()), requested_types)
        + (f"types={','.join(requested_types)}",)
        if requested_types is not None
        else tuple(runnable.targets or ())
    )
    searched_projections = (
        {PROJECTION_FOR_KIND[k] for k in requested_types}
        if requested_types is not None
        else {t.projection for t in targets}
    )
    item_fields = resolve_fields(
        read_list_param(body, query_params, "fields"),
        projected_fields=frozenset().union(
            *(_PROJECTED_FIELDS.get(p, frozenset()) for p in searched_projections)
        ),
    )

    def _parse_under(policy) -> grammar.ParsedQuery:
        return grammar.parse(
            body.get("q") or "",
            implicit_operator=policy.implicit_operator,
            allow_quoted_phrases=policy.allow_quoted_phrases,
            allow_explicit_operators=policy.allow_explicit_operators,
            allowed_explicit_operators=policy.allowed_explicit_operators,
            allow_negation=policy.allow_negation,
            allow_parentheses=policy.allow_parentheses,
            max_terms=policy.max_terms,
            max_or_groups=policy.max_or_groups,
        )

    # The profile's parse is the plan's and the semantic lanes' reading of the query. A channel
    # with its own grammar (2 — the entity lane parses under implicit OR) gets its
    # own parse; channels sharing a grammar share one, so the default case parses once.
    parsed = _parse_under(runnable.syntax)
    _parses: dict[str, grammar.ParsedQuery] = {repr(runnable.syntax.as_dict()): parsed}

    def _parsed_for(channel) -> grammar.ParsedQuery:
        policy = runnable.syntax_for(channel)
        key = repr(policy.as_dict())
        if key not in _parses:
            _parses[key] = _parse_under(policy)
        return _parses[key]

    # Defeat-only. A request may switch merging OFF — that is what proves the
    # merge lossless — but it may not switch it ON, because a profile with merging
    # disabled never had its span validated at publish, and honouring an unvalidated
    # span at query time is how a 0-second or hour-long span reaches the merge.
    merging = runnable.merge_moments and body.get("mergeMoments", True) is not False

    # Resolved against the PROFILE, never read from the body alone. Reading the body was
    # the bug: a profile that hid the toggle retrieved keyword-only by omission, so a
    # provider-backed profile — whose only lane is semantic — returned nothing at all
    # while every layer reported success. `resolve_semantic` owns the three rules and
    # names the cause when a request loses, because the caller sent a control and is owed
    # an answer about it.
    semantic_requested, semantic_override = resolve_semantic(
        runnable, requested=body.get("semantic") if "semantic" in body else None
    )

    filters = _body_mapping(body.get("filters"), name="filters")
    # One canonical shape (`_split_filters`). Split ONCE, before channel compilation, so
    # every channel compiles the same selections — splitting per channel would let one lane
    # disagree with another about what the caller asked for.
    facet_selections, facet_ranges, facet_presence = _split_filters(filters)
    _validate_presence_modes(facet_presence)
    # `filters.collectionId`: members of one collection, an exact match on `collection_ids` that
    # every channel compiles (assets, moments and entities all carry it).
    collection_id = _collection_id(filters.get("collectionId"))
    # Whether the caller may read that collection, asked of Collections once per request (see
    # `infra.collection_access_gateway`). A collection they cannot read matches nothing.
    collection_readable = (
        collection_access_gateway.readability_for(ctx)(collection_id) if collection_id else None
    )
    # `filters.entities` is its own member, NOT folded into facet values by the client
    # (2): the profile decides what a selection does to media
    # (`entities.assetCombination`) and at which depth (`entities.linkDepth`), so the server
    # must see the selection as a selection. Resolved here to the profile's logical entity
    # fields and merged into the MEDIA channels' selections below; the entity channel never
    # sees them (its documents have no `entity_ids`).
    entity_filter = resolve_entity_filter(
        filters.get("entities"), scope_types=runnable.entities.scope_types
    )
    media_selections = _media_selections(facet_selections, entity_filter, runnable)
    dispatchable = [t for t in targets if t.dispatch]
    semantic_targets = [t for t in targets if t.channel is not None and t.channel.is_semantic]
    # What the request is COMPILED for: the lexical lanes it dispatches, or, for a profile
    # whose every channel retrieves by vector, those lanes. Their compiled bodies are never
    # dispatched (`requests` below sends only `t.dispatch`); they supply the plan, the filter
    # narrowing the vector lanes push down, and the projection bindings. Without them a
    # vector-only profile was refused with 503 on every search although its lanes could run.
    compile_targets = dispatchable or (semantic_targets if semantic_requested else [])
    if not compile_targets:
        # Nothing this service can run: no lexical lane, and the vector lanes are not
        # requested. Same 503 and same per-channel breakdown as a fan-out that failed, so a
        # caller sees one condition rather than two.
        return _channels_unavailable(
            AllChannelsUnavailable(
                [
                    channel_skipped(
                        t.channel_id, t.index, reason=t.skip_reason, detail=t.skip_detail
                    )
                    for t in targets
                ]
            )
        )

    # `sort` and `order` are STRINGS. A caller sending the object shape a sort control
    # naturally suggests — `{"fieldId": ..., "direction": ...}` — used to reach
    # `sort_key not in INTRINSIC_SORT_KEYS` as a dict and raise `TypeError: unhashable
    # type`, i.e. a malformed request reported as a server fault. Same reasoning as
    # `pageSize` above: parse it as the validation it is, and name the shape, because a
    # 500 gives a client nothing to correct.
    sort_key = _required_str(body.get("sort"), name="sort", default="relevance")
    order = _required_str(body.get("order"), name="order", default="desc")
    include_deleted = bool(body.get("includeDeleted", False))

    # WHICH PAGINATION REGIME. The two are not variants of one mechanism.
    #
    # Relevance is a FUSED order — not any index's sort order — so nothing can resume it and
    # the ordering has to be materialized and paged from. A field sort is a real value that
    # means the same thing in every projection, so each channel can sort natively and the
    # app merges already-sorted lanes: deep paging, no cache, no bound.
    field_sorted = sort_key != "relevance"

    # WHICH REGIME a field sort actually runs in, decided once and used for query SHAPE.
    #
    # `field_sorted` says what the caller asked for; these say how it is answered, and the
    # two are not the same thing once a vector lane is involved:
    #
    # * `lane_merge` — merge each channel's natively sorted lane, resumed by a composite
    #   cursor. Deep, unbounded, no materialization. Needs a sort value per row, so it is
    #   only available with no vector lane.
    # * `post_fusion_order` — retrieve and fuse by RELEVANCE, then order the fused window by
    #   the field in process (`domain.field_order`). Bounded by `fusion.depth`, which is the
    #   price of keeping semantic matching.
    #
    # Everything below that shapes the QUERY — the sort clause, the per-channel page size,
    # the cursor — keys on `lane_merge`, never on `field_sorted`. Keying on the latter is
    # what would send a field sort clause into channels whose ranks then get fused: RRF
    # combines per-channel RANK, so a lexical lane ranked by duration fused against a vector
    # lane ranked by similarity produces a blend of two incomparable orders that still looks
    # like an ordering.
    lane_merge = field_sorted and not semantic_requested
    post_fusion_order = field_sorted and semantic_requested

    # A sort on a field NO targeted channel binds is REFUSED, never downgraded.
    #
    # A caller who asked for an order and silently got a different one has no way to tell:
    # the rows come back in a perfectly plausible order that is not the one requested. This
    # is checked before compiling, because the only alternative is discovering it per
    # channel — where each channel individually looks like the survivable case.
    sort_binding = None
    if field_sorted and sort_key not in INTRINSIC_SORT_KEYS:
        # Checked against the AUTHORED sorts, not the executable view. `executable_view`
        # trims an unbound sort out of the profile, so the trimmed view reports it as "never
        # offered" — collapsing the two faults into the more forgiving one and downgrading
        # exactly the case the sort contract says to refuse.
        offered = {b.field_id for b in authored.sorts}
        resolved = bindings.resolve_any(sort_key, Operation.SORT) if sort_key in offered else None
        if sort_key in offered and resolved is None:
            return error_response(
                code="VALIDATION_ERROR",
                message=(
                    f"sort field {sort_key!r} is offered by this profile but no projection it "
                    "searches binds it for sorting, so the requested order cannot be produced"
                ),
                status_code=400,
                details=[{"field": "sort", "message": "sortFieldNotBound"}],
            )
        if resolved is not None:
            sort_binding = bindings.of(resolved[0]).get(sort_key)

    composite = (
        CompositeCursor.from_dict(_decode_cursor_payload(body.get("cursor")))
        if lane_merge
        else CompositeCursor()
    )

    # ONE compiled body PER CHANNEL, each against its OWN projection's bindings.
    #
    # This is the whole reason the read path could not be cut over before fusion existed:
    # one logical field binds to DIFFERENT physical fields per projection, and
    # `combined_fields` errors on a field unmapped or non-text in any queried index rather
    # than skipping that clause. One body over heterogeneous indexes takes the query down.
    #
    # The plan comes from the FIRST channel's compilation. Every channel shares the query
    # text, filters and syntax policy, so their plans agree on everything a caller reads;
    # what differs is the keyword field set, which the plan reports per channel.
    compiled: list[tuple[_ChannelTarget, object]] = []
    for target in compile_targets:
        channel = runnable.channel(target.channel_id) if target.channel is not None else None
        compiled.append(
            (
                target,
                build_query(
                    tenant_id=ctx.tenant_id,
                    # The channel's OWN reading of the query: the entity lane parses under its
                    # grammar override, every other channel under the profile's.
                    parsed=_parsed_for(channel),
                    profile=runnable,
                    bindings=bindings.of(target.projection),
                    channel=channel,
                    facet_selections=(
                        facet_selections
                        if target.projection == PROJECTION_ENTITY
                        else media_selections
                    ),
                    facet_ranges=facet_ranges,
                    facet_presence=facet_presence,
                    collection_id=collection_id,
                    # The caller's readable-collection check, answered once above. See
                    # `query_builder._collection_filter`.
                    collection_readable=(
                        None if collection_readable is None else lambda _id: collection_readable
                    ),
                    # RELEVANCE under `post_fusion_order`, not the requested key. The
                    # channels must be ranked comparably for fusion to mean anything; the
                    # requested field is applied to the fused window afterwards.
                    sort_key=sort_key if not post_fusion_order else "relevance",
                    order=order,
                    # Under a field sort, exactly one page per channel: the composite cursor
                    # resumes each lane where the PAGE left it, so there is nothing for a
                    # deeper fetch to do. Under relevance, this channel's retrieval depth,
                    # because the whole window is merged and fused before a page is cut.
                    page_size=page_size if lane_merge else _retrieve_depth(channel, runnable),
                    # One `search_after` per channel, and only under a field sort. A fused
                    # ordering is not any index's sort order, so no sort tuple can resume it
                    # — which is exactly why the relevance regime materializes instead.
                    search_after=composite.after_for(target.channel_id),
                    include_deleted=include_deleted,
                    semantic_requested=semantic_requested,
                    degradations=degradations,
                    # Resolved across every targeted projection, so a channel that does not
                    # bind the field still sorts BY it (all values missing, so all its rows
                    # last) rather than falling back to another key. Two lanes sorted by
                    # different keys cannot be merged — and the merged order would look
                    # perfectly ordered while being meaningless.
                    sort_binding=sort_binding,
                ),
            )
        )
    # The plan comes from a channel compiled under the PROFILE's grammar when one exists, so its
    # parsed query, keyword plan and truncation notices describe the profile's reading — an
    # entity-only request (all of its channels under the override) reports the override's.
    built = next(
        (b for t, b in compiled if runnable.syntax_for(t.channel) is runnable.syntax),
        compiled[0][1],
    )
    _merge_channel_degradations(built.plan, compiled)
    if entity_filter:
        built.plan.entity_filter = {
            **entity_filter.as_dict(),
            "assetCombination": runnable.entities.asset_combination,
            "linkDepth": runnable.entities.link_depth,
            # The media lanes the selection narrowed — none under `assetCombination: none`.
            "appliedToChannels": [
                t.channel_id
                for t in dispatchable
                if t.projection != PROJECTION_ENTITY and runnable.entities.narrows_media
            ],
        }

    if semantic_override is not None:
        # The caller asked for a semantic state it did not get. Named rather than dropped:
        # a client that sent `semantic: false` and received semantic results needs to know
        # the profile decided otherwise, not conclude the toggle is broken.
        built.plan.add_degradation(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason=semantic_override,
                feature="semantic",
                detail=(
                    "this profile decides whether semantic retrieval runs; the value sent "
                    f"with the request was not applied (effective: {semantic_requested})"
                ),
            )
        )

    # ---- Provider-backed retrieval -----------------------------------
    #
    # Two derived facts, computed once here because both fan-out paths below need them
    # and recomputing either would be a second chance to disagree.
    #
    # `relevance_lane_ids` is `None` in the default mode, which the fan-out reads as "no
    # restriction" — deliberately distinct from an empty set, which means "this profile
    # ranks from nothing" and must not silently behave like "rank from everything".
    relevance_lane_ids: frozenset[str] | None = None
    provider_constraints: tuple[dict, ...] = ()
    #: Filled by the fan-out with `(channel_id, the provider id it named)` for any lane
    #: served by the tenant's active provider after the one it named turned out to be gone.
    rebound_providers: list[tuple[str, str]] = []
    # The reader's and profile's OWN narrowing — facet selections and scope filters — per
    # projection, as the lexical lane for that projection compiled them. Semantic lanes
    # are held to it at hydration: a vector or provider lane is asked for the nearest
    # embeddings and answers exactly that, so left alone it sails past every facet the
    # reader set while the lexical lane obeys them, and the page shows a mix of filtered
    # and unfiltered rows that reads as "the filter is broken". Seen live: `#person:ujiri`
    # narrowed the keyword lane to nothing and the vector lanes returned 17 unrelated shows.
    #
    # Only the NARROWING travels, never the system clauses (tenant, lifecycle, kind,
    # namespace): the lanes already own those, and a kind pin correct for the asset lane
    # would empty a vector lane over segments.
    #
    # Keyed by projection because a clause names PHYSICAL fields, and the same logical
    # field binds to different ones per projection.
    #
    # Every compiled target, not only the dispatched ones: `compiled` IS the dispatched
    # lanes whenever there are any, and for a vector-only profile it is the vector lanes,
    # compiled for exactly this narrowing. Filtering on `dispatch` left that profile with
    # none, so a filtered search answered unfiltered rows.
    narrowing_by_projection: dict[str, tuple[dict, ...]] = {
        target.projection: tuple(getattr(query, "narrowing", ()) or ())
        for target, query in compiled
    }
    if runnable.is_provider_exclusive:
        relevance_lane_ids = frozenset(c.channel_id for c in runnable.relevance_channels())
        for provider_channel in runnable.provider_channels():
            clauses = narrowing_by_projection.get(provider_channel.projection) or ()
            if clauses:
                provider_constraints = tuple(clauses)
                break
        if not provider_constraints and (
            facet_selections or facet_ranges or facet_presence or collection_id
        ):
            # Said out loud rather than filtered on a best effort. A provider-backed profile
            # with no lexical lane on the provider's projection has nothing to intersect
            # against, so a selected facet cannot narrow the rows — and a filter that
            # silently does nothing is the failure mode this whole path exists to prevent.
            built.plan.add_degradation(
                Degradation(
                    kind=DegradationKind.STRATEGY_UNAVAILABLE,
                    reason="providerFiltersNotEnforceable",
                    feature="filters",
                    detail=(
                        "the selected filters were not applied to the provider's results: "
                        "this profile ranks from a search provider, which cannot evaluate a "
                        "filter clause, and it has no lexical channel on the provider's "
                        "projection to resolve them against"
                    ),
                )
            )

    requests = tuple(
        ChannelRequest(
            channel_id=t.channel_id,
            projection=t.projection,
            index=t.index,
            body=next(b.body for target, b in compiled if target is t),
        )
        if t.dispatch
        else ChannelRequest(
            channel_id=t.channel_id,
            projection=t.projection,
            index=t.index,
            skip_reason=t.skip_reason,
            skip_detail=t.skip_detail,
        )
        for t in targets
    )

    # ------------------------------------------------------------------
    # Field sort — merge already-sorted lanes, page with a composite cursor
    # ------------------------------------------------------------------
    # ONLY when no vector lane is in play. A field sort and semantic retrieval cannot both
    # be delegated to the index: this path merge-sorts each channel's natively sorted lane,
    # which needs a sort value per row, and a vector lane is ordered by similarity and has
    # none. It used to resolve that by dropping the vector lanes, which on a
    # natural-language query left only BM25 over titles and tags and therefore, routinely,
    # nothing — "sort these semantic results by duration" answered with an empty page.
    #
    # So when semantic is requested, the field sort is applied AFTER fusion instead, on the
    # relevance path below (see `domain.field_order`). That trades the unbounded deep paging
    # this path gives for an order over the fused window, which is the bound that makes the
    # answer possible at all; it is reported rather than assumed.
    #
    # Keyword-only field sorts keep this path unchanged — with no vector lane there is no
    # conflict, and merging sorted lanes pages deeper than any materialized window can.
    if lane_merge:
        try:
            with timings.phase("lexical"):
                outcomes = search_gateway.execute_channels(
                    requests, tenant_id=ctx.tenant_id, include_score=True, require_searched=False
                )
            with timings.phase("vector"):
                outcomes = _retrieve_semantic_outcomes(
                    outcomes,
                    targets,
                    query_text=parsed.original_text,
                    tenant_id=ctx.tenant_id,
                    semantic_requested=semantic_requested,
                    # A vector lane has no sort value to merge-sort on, so it is skipped
                    # here with that reason rather than retrieved and then discarded.
                    field_sorted=True,
                    granularity=runnable.semantic_granularity,
                    max_clips_per_asset=runnable.max_clips_per_asset,
                    relevance_channel_ids=relevance_lane_ids,
                    constraint_filters=provider_constraints,
                    rebound_providers=rebound_providers,
                    narrowing_by_projection=narrowing_by_projection,
                    timings=timings,
                )
            # Over lexical AND vector outcomes: a profile with only vector channels was
            # refused before its lanes ran ("No search channel could be queried").
            outcomes = require_any_searched(outcomes)
            for channel_id, named in rebound_providers:
                # Named rather than counted: an operator reading this needs to know WHICH
                # provider id the profile still points at, because that is the value a
                # profile edit would replace.
                built.plan.add_degradation(
                    Degradation(
                        kind=DegradationKind.PROFILE_SUBSTITUTED,
                        reason="providerChannelRebound",
                        feature="provider",
                        detail=(
                            f"channel {channel_id!r} names search provider {named!r}, which no "
                            "longer exists; it was served by this tenant's current provider "
                            "instead. Re-save the profile to record the new id."
                        ),
                    )
                )
        except FgacDenialError as exc:
            return error_response(code="FORBIDDEN", message=str(exc), status_code=403)
        except AllChannelsUnavailable as exc:
            return _channels_unavailable(exc)

        _record_timings(built.plan, timings)
        return _field_sorted_page(
            outcomes=outcomes,
            compiled=compiled,
            profile=runnable,
            plan=built.plan,
            bindings=bindings,
            page_size=page_size,
            order=order,
            composite=composite,
            merging=merging,
            item_fields=item_fields,
            tenant_id=ctx.tenant_id,
        )

    # ------------------------------------------------------------------
    # Relevance — fuse, materialize once, page from the materialized ordering
    # ------------------------------------------------------------------
    # The cache key is recomputed from the REQUEST, never taken from the cursor.
    #
    # A cursor carrying the key would let a client page through an ordering whose key they
    # did not derive — and since the key hashes the tenant, a forged cursor would be a
    # cross-tenant read. Recomputing makes that unexpressible; the cursor carries only an
    # offset, which is meaningless outside the key it is used with.
    cache_key = result_set_key(
        tenant_id=ctx.tenant_id,
        profile_id=runnable.profile_id,
        profile_revision=runnable.revision,
        query_text=body.get("q") or "",
        syntax={
            **runnable.syntax.as_dict(),
            # Per-channel overrides change membership on those channels, so they key the
            # ordering too. Only overrides are listed: a profile with none keys exactly as
            # it did before the field existed.
            "channelOverrides": {
                t.channel_id: t.channel.syntax.as_dict()
                for t in dispatchable
                if t.channel is not None and t.channel.syntax is not None
            },
        },
        # The split selections, not the raw body: members the body carries empty (`"ranges":
        # {}`) or omits compile to the same query and must reach the same materialized
        # ordering — keying on the raw body would give them separate entries for identical
        # work.
        filters={
            "values": facet_selections,
            "ranges": facet_ranges,
            "presence": facet_presence,
            "collectionId": collection_id or "",
            # A caller who may not read the collection gets an empty ordering; keyed apart so
            # one caller's cursor never pages through an ordering materialized for another.
            **({"collectionReadable": collection_readable} if collection_id else {}),
            # The NORMALIZED selection plus how this profile applies it: the same ids under
            # `none` and under `and` are two different orderings.
            "entities": (
                {
                    **entity_filter.as_dict(),
                    "assetCombination": runnable.entities.asset_combination,
                    "linkDepth": runnable.entities.link_depth,
                }
                if entity_filter
                else {}
            ),
        },
        sort=sort_key,
        order=order,
        # NARROWED by `types`, so an assets-only request and a blended one over the same
        # profile never share a materialized ordering.
        targets=effective_targets,
        channels=tuple(t.channel_id for t in dispatchable),
        namespaces={
            t.channel_id: tuple(t.channel.namespaces)
            for t in dispatchable
            if t.channel is not None and t.channel.namespaces
        },
        scope_filters=tuple(f.as_dict() for f in runnable.scope_filters),
        fusion=runnable.fusion.as_dict(),
        # The key function hashes rerank already; the route never passed it, so the key's
        # coverage of the rerank stage depended on every profile edit bumping the revision.
        rerank=runnable.rerank.as_dict(),
        # What `_materialize` is actually told — merging is off under a field order — so a
        # field-sorted request keys the same whatever `mergeMoments` it sent.
        merge_moments=merging and not post_fusion_order,
        semantic=semantic_requested,
        include_deleted=include_deleted,
    )
    offset = _decode_offset(body.get("cursor"))

    cached = result_set_store.load(ctx.tenant_id, cache_key) if offset else None
    outcomes: tuple = ()
    if cached is not None:
        result_set = cached
        counts: dict = dict(result_set.stages.get("counts") or {})
        facets: dict = dict(result_set.stages.get("facets") or {})
        built.plan.channels = list(result_set.stages.get("channels") or ())
        built.plan.partial = bool(result_set.stages.get("partial"))
        built.plan.diversity = dict(result_set.stages.get("diversity") or {})
        # The stage summary travels WITH the ordering, so a later page describes the
        # pipeline that produced the rows it is showing rather than the one a fresh run
        # would produce now.
        built.plan.fusion = dict(result_set.stages.get("fusion") or {})
        built.plan.rerank = dict(result_set.stages.get("rerank") or RERANK_NOT_ATTEMPTED)
        # Restored with the ordering, so page 2 of a field-ordered set still reports the
        # order it is a slice of — and its bound — rather than looking like a relevance page.
        built.plan.field_order = dict(result_set.stages.get("fieldOrder") or {})
    else:
        try:
            # One multi-search across every dispatched channel. A channel that fails is
            # reported, never folded into an empty contribution; if not one channel
            # produced a result set the call raises rather than returning a page that
            # would read as "nothing matched".
            # The router is started BEFORE retrieval and awaited before fusion. Its answer
            # orders results and never decides what is retrieved, so the two are
            # independent; run serially, a cache miss added the model's whole latency to
            # every search on top of retrieval.
            router_call = _start_router_consultation(
                runnable,
                targets,
                query_text=body.get("q") or "",
                tenant_id=ctx.tenant_id,
                semantic_requested=semantic_requested,
            )
            with timings.phase("lexical"):
                outcomes = search_gateway.execute_channels(
                    requests, tenant_id=ctx.tenant_id, include_score=True, require_searched=False
                )
            with timings.phase("vector"):
                outcomes = _retrieve_semantic_outcomes(
                    outcomes,
                    targets,
                    query_text=parsed.original_text,
                    tenant_id=ctx.tenant_id,
                    semantic_requested=semantic_requested,
                    granularity=runnable.semantic_granularity,
                    max_clips_per_asset=runnable.max_clips_per_asset,
                    relevance_channel_ids=relevance_lane_ids,
                    constraint_filters=provider_constraints,
                    rebound_providers=rebound_providers,
                    narrowing_by_projection=narrowing_by_projection,
                    timings=timings,
                )
            # Over lexical AND vector outcomes: a profile with only vector channels was
            # refused before its lanes ran ("No search channel could be queried").
            outcomes = require_any_searched(outcomes)
            for channel_id, named in rebound_providers:
                # Named rather than counted: an operator reading this needs to know WHICH
                # provider id the profile still points at, because that is the value a
                # profile edit would replace.
                built.plan.add_degradation(
                    Degradation(
                        kind=DegradationKind.PROFILE_SUBSTITUTED,
                        reason="providerChannelRebound",
                        feature="provider",
                        detail=(
                            f"channel {channel_id!r} names search provider {named!r}, which no "
                            "longer exists; it was served by this tenant's current provider "
                            "instead. Re-save the profile to record the new id."
                        ),
                    )
                )
        except FgacDenialError as exc:
            return error_response(code="FORBIDDEN", message=str(exc), status_code=403)
        except AllChannelsUnavailable as exc:
            return _channels_unavailable(exc)

        # The router call started before retrieval (see `_start_router_consultation`):
        # awaited here, with its outcome recorded for the plan and telemetry.
        with timings.phase("routerWait"):
            router_answer, router_outcome = router_call.result()

        if post_fusion_order and merging:
            # Said out loud, because the stage the user configured did not run.
            #
            # Scoped to what merging ACTUALLY does, and no further. An earlier wording here
            # claimed a field sort "returns whole assets rather than merged moments", which
            # was wrong twice over: the rows are still clip-scoped and carry their timecodes,
            # and the per-asset diversity cap still applies, because this path materializes.
            # The card's "Merged from N segments" badge counts THIS stage's `contributors`,
            # never the asset-wide `semanticMoment.clipCount`, so on this path, where the
            # stage does not run, the badge is simply absent.
            #
            # What is genuinely lost is the consolidation of ADJACENT matches into one span,
            # which needs them to arrive next to each other — and only a relevance order does
            # that. Once the window is ordered by a field they are spread across it, so
            # merging would collapse some and miss others depending where the page fell.
            built.plan.add_degradation(
                Degradation(
                    kind=DegradationKind.STRATEGY_UNAVAILABLE,
                    reason="momentMergeRequiresRelevanceSort",
                    feature="merge",
                    detail=(
                        "adjacent matches inside one asset were not consolidated into a "
                        "single moment: merging needs them to arrive next to each other, "
                        "which only a relevance order gives"
                    ),
                    user_visible=True,
                )
            )

        with timings.phase("materialize"):
            result_set, counts, facets = _materialize(
                outcomes=outcomes,
                compiled=compiled,
                # Every channel, so a non-dispatchable (vector) lane still reaches fusion.
                targets=targets,
                profile=runnable,
                bindings=bindings,
                tenant_id=ctx.tenant_id,
                cache_key=cache_key,
                # MERGING OFF under a post-fusion field order. Merging needs one moment's
                # segments to arrive near each other, which only a relevance order gives; once
                # the window is reordered by a field they are spread across it, so merging would
                # collapse some moments and miss others depending where the page fell.
                merging=merging and not post_fusion_order,
                plan=built.plan,
                query_text=body.get("q") or "",
                router_answer=router_answer,
                router_outcome=router_outcome,
                # The field to order the fused window by, or None on the relevance path.
                field_order_field=(
                    physical_sort_field(sort_key, sort_binding=sort_binding)
                    if post_fusion_order
                    else None
                ),
                field_order_direction=order,
            )

    page = page_of(result_set, offset=offset, page_size=page_size)

    # Cache the ordering only when a later page can actually ask for it.
    #
    # `page_of` issues no cursor when the set is exhausted (`next_offset is None`), and the
    # only reader of this cache is the pagination path — `load` is gated on a non-zero
    # offset. So for a result set that fits in one page the write was serializing up to
    # `bounded_at` rows to JSON and putting them in DynamoDB where nothing could ever read
    # them. That is the COMMON case here, not an edge: the per-asset diversity cap means a
    # blended query routinely returns fewer rows than one page holds, and every one of
    # those queries paid a full materialization write for a page 2 that cannot exist.
    #
    # Still best effort, and still only on the freshly-materialized path — a set that came
    # FROM the cache is already stored. A failed write costs the next page one re-run, and
    # the re-run reproduces the identical ordering because fusion's ordering is total; the
    # router is the one non-reproducible input, which is why `route_query` caches its
    # answer. Without that property this would have to be fatal rather than best effort.
    if cached is None and page.next_offset is not None:
        with timings.phase("resultSetSave"):
            result_set_store.save(result_set)
    # Which regime served this page, and the facts that are only true of THIS one. A caller
    # cannot tell the regimes apart from a page of rows, and they have different guarantees:
    # this one is bounded and cached; the composite one is neither and cannot run the merge
    # or the diversity cap at all.
    built.plan.pagination = {
        "regime": "materialized",
        "cacheHit": cached is not None,
        "boundedAt": result_set.bounded_at,
        "offset": offset,
    }
    hydrate_started = time.perf_counter()
    items, missing = _documents_for(page.rows, tenant_id=ctx.tenant_id)
    if missing:
        # A row cached minutes ago whose document has since been deleted. The page is
        # SHORT rather than padded, and the shortfall is named — a silently short page
        # reads as the end of the results.
        built.plan.add_degradation(
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="rowNoLongerAvailable",
                feature="pagination",
                detail=(
                    f"{missing} row(s) on this page no longer exist and were omitted; the "
                    "ordering was computed before they were removed"
                ),
                user_visible=True,
            )
        )
    if page.bounded_reason:
        built.plan.add_degradation(
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason=page.bounded_reason,
                feature="pagination",
                detail=(
                    f"the ordering stops at {result_set.bounded_at} rows; there are more "
                    "matches and none of them are rankable here — the counts report the "
                    "true total"
                ),
                user_visible=True,
            )
        )

    page_items = [
        project_item(item, item_fields)
        for item in _attach_owning_assets(items, tenant_id=ctx.tenant_id)
    ]
    timings.add("hydrate", time.perf_counter() - hydrate_started)
    _record_timings(built.plan, timings)

    return json_response(
        {
            "items": page_items,
            "pagination": {
                # An OFFSET, not a sort tuple. A fused ordering is not any index's sort
                # order, so there is nothing to resume from; the position within the
                # materialized set is the only meaningful cursor.
                "nextCursor": (
                    encode_cursor({"offset": page.next_offset})
                    if page.next_offset is not None
                    else None
                ),
                "hasMore": page.has_more,
                "pageSize": page_size,
                # No `total`. A single number over a mix of kinds is the one count
                # nobody can act on, so the counts live under `counts`, per kind, and
                # the raw document tally is named for what it is.
            },
            "merge": dict(result_set.stages.get("merge") or {"applied": False}),
            # Assets, segments, and the per-kind breakdown. Computed AFTER the
            # authorization filter, so no count can disclose the cardinality of
            # documents the caller cannot see.
            "counts": counts,
            # Facets are keyed by the profile's logical fieldId; attach the human
            # label from the binding so the UI never has to humanize a minted id
            # like `fld-system-asset-base-tags` into "Fld system asset base tags".
            "facets": _label_facets(facets, bindings, runnable),
            "searchPlan": _label_plan_channels(built.plan.as_dict(), runnable, ctx.tenant_id),
        }
    )


def _record_timings(plan, timings: PhaseTimings) -> None:
    """Put the phase timings on the plan, the log and the X-Ray segment. Never raises.

    The search took seconds in places its plan did not account for (the intent router, the
    query embed, the vector lanes' calls to the Indexes Service), so where the time went had to
    be reconstructed from other services' logs.
    """
    try:
        recorded = timings.as_dict()
        plan.timings = recorded
        logger.info("search_timings", extra={"search_timings": recorded})
        tracer.put_metadata(key="searchTimings", value=recorded)
        tracer.put_annotation(key="search_total_ms", value=recorded["totalMs"])
    except Exception:  # noqa: BLE001 — observability must not fail the search
        logger.debug("Could not record search timings", exc_info=True)


def _merge_channel_degradations(plan, compiled) -> None:
    """Carry every channel's compile-time degradations onto the ONE plan the caller reads.

    Each channel compiles against its own projection's bindings, so a filter the asset
    projection can evaluate may be unbound on the segment projection — and that lane then
    contributes nothing (`match_none`). Only the plan-source channel's degradations used to
    survive, so the lane reported `ok` with zero documents and no reason. Seen live: one entity
    filter → 35 assets, 0 segments, nothing in the plan (0b).

    A degradation from another channel is tagged with that channel's id so the reader knows
    WHICH lane could not evaluate it. A report the plan already carries UNTAGGED (the same
    reason, field and feature) is a fact about the profile, not about a lane — every channel
    says it identically — so it is not repeated per channel.
    """
    profile_level = {
        (d.reason, d.field_id, d.feature) for d in plan.degradations if d.channel_id is None
    }
    seen = {(d.reason, d.field_id, d.channel_id, d.feature) for d in plan.degradations}
    for target, other in compiled:
        if other.plan is plan:
            continue
        for d in other.plan.degradations:
            if d.channel_id is None and (d.reason, d.field_id, d.feature) in profile_level:
                continue
            tagged = d if d.channel_id is not None else replace(d, channel_id=target.channel_id)
            key = (tagged.reason, tagged.field_id, tagged.channel_id, tagged.feature)
            if key in seen:
                continue
            seen.add(key)
            plan.add_degradation(tagged)


def _label_plan_channels(plan: dict, profile, tenant_id: str) -> dict:
    """Attach each vector channel's route display name to its plan entry as ``label``.

    The rationale panel otherwise shows ``vector-video-visual-segment-m35``. Only
    vector channels get a label here — a lexical channel is named by its projection,
    which the client already translates. Best-effort: with no names available the
    entries are returned untouched and the client falls back to the id.
    """
    entries = plan.get("channels") or []
    aliases: dict[str, str] = {}
    for entry in entries:
        channel = profile.channel(entry.get("channelId")) if isinstance(entry, dict) else None
        if channel is not None and channel.is_vector and channel.route_alias:
            aliases[entry["channelId"]] = channel.route_alias
    if not aliases:
        return plan

    # A label is decoration: nothing about it — an import, a transport error, a bad
    # payload — may fail the search it decorates.
    try:
        from infra.vector_route_gateway import route_names  # noqa: PLC0415 — lazy, test seam

        names = route_names(tenant_id)
    except Exception:  # noqa: BLE001
        logger.warning("Channel labels unavailable; returning ids", exc_info=True)
        return plan
    for entry in entries:
        name = names.get(aliases.get(entry.get("channelId"), ""))
        if name:
            entry["label"] = name
    return plan


def _field_sorted_page(
    *,
    outcomes,
    compiled,
    profile,
    plan,
    bindings,
    page_size: int,
    order: str,
    composite: CompositeCursor,
    merging: bool,
    item_fields: tuple[str, ...] | None = None,
    tenant_id: str = "",
) -> dict:
    """Render one page by merge-sorting the channels' own sorted lanes.

    No fusion, no cache, no bound. A field sort is a real value that means the same thing in
    every projection, so each channel sorts natively and the app only merges — which is what
    makes deep paging available here and nowhere else.

    **Two stages that run under relevance do NOT run here, and both are named rather than
    quietly skipped.**

    *Moment merging* is not well-defined under a field sort. It merges overlapping time
    intervals, which requires one moment's contributors to be near each other in the fetched
    window. Under relevance they are. Sorted by `duration` or `title` they are
    scattered arbitrarily through the whole result set, so merging a page-sized window would
    collapse whichever contributors happened to land together and miss the rest — making the
    SAME data produce different rows depending on the page size. Silently merging some
    moments and not others is worse than not merging: the rows that did merge look
    authoritative.

    *The diversity cap* is a prefix cap over a total ordering. Applied to a page it counts
    per page, so page 2 shows exactly the rows page 1 suppressed — the argument that kept it
    out of the route before the ordering was materialized. There is no materialized ordering
    here by design, so the cap cannot run.
    """
    plan.channels = [o.as_plan_entry() for o in outcomes]
    plan.partial = is_partial(outcomes)
    plan.extend_degradations(channel_degradations(outcomes))

    by_channel = {o.channel_id: o for o in outcomes}
    streams: list[ChannelStream] = []
    for target, _built in compiled:
        outcome = by_channel.get(target.channel_id)
        if outcome is None or not outcome.searched:
            continue
        documents = tuple(outcome.documents)
        streams.append(
            ChannelStream(
                channel_id=target.channel_id,
                documents=documents,
                sort_values=tuple(outcome.sort_values),
                resume_from=composite.positions.get(target.channel_id),
                # Fewer rows than the page asked for is the only reliable end-of-lane
                # signal. Exactly a page could be the last page or could have one more row.
                exhausted=len(documents) < page_size,
            )
        )

    merged = merge_sorted_channels(streams, page_size=page_size, descending=order != "asc")

    # No fusion ran, and that is a FACT about the ordering rather than an omission. Reporting
    # the settings here would suggest they governed this page; reporting nothing would leave a
    # reader unable to tell "fusion is off in this regime" from "the plan forgot to say".
    plan.fusion = {"strategy": None, "applied": False, "reason": "fieldSortIsNotFused"}
    plan.pagination = {
        "regime": "composite",
        # Neither applies here, stated rather than omitted: a client that reads a missing
        # `boundedAt` as zero would conclude nothing is page-able.
        "cacheHit": False,
        "boundedAt": None,
        "channelsResumed": sorted(k for k, v in merged.positions.items() if v is not None),
    }

    if merging:
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="momentMergeRequiresRelevanceSort",
                feature="merge",
                detail=(
                    "moment merging needs one moment's segments to arrive near each other, "
                    "which only a relevance order gives; under a field sort they are spread "
                    "across the whole result set, so merging a page would collapse some "
                    "moments and miss others depending on the page size"
                ),
                user_visible=True,
            )
        )
    plan.diversity = {
        "maxRowsPerAsset": profile.max_rows_per_asset,
        "applied": False,
        # Named, because a cap reported as active while every row of one asset comes back is
        # a setting the operator cannot debug.
        "reason": "requiresMaterializedOrdering",
    }
    # Rerank is meaningful only under a relevance sort. The user gave an explicit
    # order here, so reordering by model score would override the instruction they typed —
    # and it would look like the sort was broken rather than overridden. `requested` reflects
    # the PROFILE, so a profile with the stage on is told its stage did not run instead of
    # having the skip pass silently.
    plan.rerank = {
        "requested": profile.rerank.is_executable,
        "applied": False,
        "reason": RerankSkipReason.NOT_RELEVANCE_SORT,
    }
    if profile.rerank.is_executable:
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.RERANK_UNAVAILABLE,
                reason=RerankSkipReason.NOT_RELEVANCE_SORT,
                feature="rerank",
                detail=(
                    "reranking is skipped under a field sort: it reorders by model score, "
                    "which would override the order the request asked for"
                ),
                user_visible=True,
            )
        )

    counts, facets = _merge_channel_aggregations(outcomes)
    next_cursor = (
        encode_cursor(CompositeCursor(positions=merged.positions).as_dict())
        if merged.has_more
        else None
    )

    return json_response(
        {
            "items": [
                project_item(row, item_fields)
                for row in _attach_owning_assets(list(merged.rows), tenant_id=tenant_id)
            ],
            "pagination": {
                # One resume tuple PER CHANNEL. Two lanes reach different depths on the same
                # page, so a single tuple would resume both at the same value and skip
                # everything one lane had not yet shown.
                "nextCursor": next_cursor,
                "hasMore": merged.has_more,
                "pageSize": page_size,
            },
            "merge": {"applied": False, "scope": "resultSet"},
            "counts": counts,
            "facets": _label_facets(facets, bindings, profile),
            "searchPlan": plan.as_dict(),
        }
    )


def _retrieve_depth(channel, profile) -> int:
    """How many documents one channel fetches.

    The channel's own ``retrieve_depth`` when it declares one, bounded by the fused set's
    depth: retrieving deeper than the fused set can hold spends cluster work on rows that
    are discarded before they can be paged to.
    """
    depth = channel.retrieve_depth if channel is not None else 0
    return max(1, min(depth or profile.fusion.depth, profile.fusion.depth))


#: The PUBLIC name for a semantic match's evidence on an API item.
#:
#: The document carries it as :data:`MOMENT_KEY` — ``_semanticMoment`` — where the leading
#: underscore says "computed by retrieval, never stored", which is worth signalling on a
#: dict that also holds real projection fields. That underscore must not reach the wire:
#: the envelope camelises keys but leaves a leading underscore alone, so the client would
#: have to know an internal naming convention to read its own results.
#:
#: Renamed HERE, at the one place a row becomes an item, rather than by dropping the
#: underscore at the source — so the internal marker keeps its meaning and the public
#: contract stays conventional. Named as a constant so the two cannot drift.
PUBLIC_MOMENT_KEY = "semanticMoment"


#: The asset facts a card can show (the Fields menu), copied onto each moment row of a page.
#: Only these: a whole asset document per moment would multiply the page by its moments.
_OWNING_ASSET_KEYS: tuple[str, ...] = (
    "asset_id",
    "title",
    "asset_type",
    "created_at",
    "updated_at",
    "created_by",
    "tags",
)
#: Per-representation keys the card's size / dimensions / duration fallback reads.
_OWNING_REPRESENTATION_KEYS: tuple[str, ...] = ("purposes", "size_bytes", "technical")
#: Technical facts the card reads, so large provenance-like blocks never ride along.
_OWNING_TECHNICAL_KEYS: tuple[str, ...] = (
    "durationSeconds",
    "duration_seconds",
    "fileSizeBytes",
    "file_size_bytes",
    "width",
    "height",
    "resolution",
)


def _card_facts(asset: Mapping[str, Any]) -> dict[str, Any]:
    """The compact owning-asset summary a moment card renders."""
    out: dict[str, Any] = {k: asset[k] for k in _OWNING_ASSET_KEYS if k in asset}
    technical = (asset.get("metadata") or {}).get("technical")
    if technical:
        out["metadata"] = {"technical": technical}
    reps = []
    for rep in asset.get("representations") or ():
        if not isinstance(rep, Mapping):
            continue
        slim = {k: rep[k] for k in _OWNING_REPRESENTATION_KEYS if k in rep and k != "technical"}
        tech = rep.get("technical")
        if isinstance(tech, Mapping):
            slim["technical"] = {k: tech[k] for k in _OWNING_TECHNICAL_KEYS if k in tech}
        if slim:
            reps.append(slim)
    if reps:
        out["representations"] = reps
    return out


def _attach_owning_assets(items: list[dict], *, tenant_id: str) -> list[dict]:
    """Attach the owning asset's card facts to every SEGMENT row on the page.

    A segment document denormalises only its asset's id, title and type, so a moment card
    could not show the size, dimensions, duration, dates or tags the reader selected in the
    Fields menu. An asset row on the same page already carries them and is reused; the rest
    are fetched in ONE ``ids`` search. Best effort: a failed fetch leaves the rows as they were,
    because these are presentation facts and never worth failing a page over.
    """
    segments = [i for i in items if i.get("document_kind") == "segment" and i.get("asset_id")]
    if not segments:
        return items
    known: dict[str, dict] = {
        str(i["asset_id"]): i
        for i in items
        if i.get("document_kind") == "asset" and i.get("asset_id")
    }
    wanted = [
        aid for aid in dict.fromkeys(str(i["asset_id"]) for i in segments) if aid not in known
    ]
    if wanted:
        index = read_index(PROJECTION_FOR_KIND["asset"], tenant_id)
        try:
            found = search_gateway.fetch_documents(
                [(index, f"{tenant_id}:{aid}") for aid in wanted]
            )
        except Exception as exc:  # noqa: BLE001 — presentation enrichment only
            logger.warning(
                "Could not fetch owning assets for moment rows", extra={"error": str(exc)}
            )
            found = {}
        for doc in found.values():
            if doc.get("asset_id"):
                known[str(doc["asset_id"])] = doc
    out: list[dict] = []
    for item in items:
        asset = (
            known.get(str(item.get("asset_id"))) if item.get("document_kind") == "segment" else None
        )
        out.append({**item, "owning_asset": _card_facts(asset)} if asset else item)
    return out


def _documents_for(rows, *, tenant_id: str) -> tuple[list[dict], int]:
    """Fetch each row's document, preserving the fused order.

    Returns ``(items, missing_count)``. The order comes from ``rows`` — the materialized
    ordering — and never from whatever order the fetch answered in, which is unspecified.
    """
    refs = [
        (read_index(PROJECTION_FOR_KIND[row.document_kind], tenant_id), row.doc_id)
        for row in rows
        if row.document_kind in PROJECTION_FOR_KIND
    ]
    # Deduplicated, order-preserving. Several rows legitimately share one document now:
    # per-segment semantic rows are N moments of ONE asset, so they re-fetch the same asset
    # source and are told apart by their overlays. Without this the `mget` grew by the
    # number of moments per asset while returning the same document each time.
    refs = list(dict.fromkeys(refs))
    found = search_gateway.fetch_documents(refs) if refs else {}
    items: list[dict] = []
    for row in rows:
        document = found.get(row.doc_id)
        if document is None:
            continue
        # The fused score and provenance live on the cached ROW, not on the document —
        # they are outputs of the fusion that produced this ordering and cannot be
        # recomputed from the document.
        item = dict(document)
        if row.score is not None:
            item["score"] = row.score
        if row.matched_by:
            item["matchedBy"] = list(row.matched_by)
        # A merged moment's `doc_id` is its REPRESENTATIVE contributor's, so the document
        # that comes back is one segment out of several. Re-applying the overlay is what
        # keeps it a moment; without it the row silently loses the other namespaces that
        # agreed with it and renders as an ordinary single hit.
        if row.overlay:
            item.update(row.overlay)
        # The clip evidence goes out under its public name. `pop` rather than a copy, so
        # the internal key cannot also appear on the item — two names for one value is how
        # a client ends up reading the one that later stops being populated.
        moment = item.pop(MOMENT_KEY, None)
        if moment is not None:
            item[PUBLIC_MOMENT_KEY] = moment
        items.append(item)
    return items, len(rows) - len(items)


def _document_score(document: Mapping[str, Any]) -> float | None:
    """A document's channel score as a float, or None when the gateway attached none."""
    value = document.get("score")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


#: How many fused keys a capture records (``fusedKeys``). Covers every page an
#: evaluation scores (nDCG@10 over assets after folding) with a wide margin.
FUSED_KEYS_CAPTURED = 100

#: One worker per concurrent router call. The calls are I/O-bound Lambda invocations, and
#: a search Lambda serves one request at a time, so a small pool is never the bottleneck.
_ROUTER_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="intent-router")


@dataclass(frozen=True)
class _RouterCall:
    """A router consultation that may still be running."""

    future: Any = None
    outcome: dict | None = None

    def result(self) -> tuple[Any, dict | None]:
        if self.future is None:
            return None, self.outcome
        try:
            answer = self.future.result()
        except Exception as exc:  # noqa: BLE001 — the router is never on the correctness path
            logger.warning("intent router consultation failed (%s); profile weights", exc)
            answer = None
        if answer is None:
            return None, {"outcome": "unavailable"}
        return answer, {
            "outcome": "cached" if answer.cached else "answered",
            "latencyMs": answer.latency_ms,
        }


def _routable_channel_ids(targets, *, semantic_requested: bool) -> list[str]:
    """The channels that WILL fuse, as far as is knowable before retrieval.

    A lexical lane fuses when dispatched; a vector lane only when semantic retrieval was
    requested (an unrequested one keeps its skip). The resolver applies `is_routable` again
    over what actually fused, so this estimate can only save a call, never cost a weighting.
    """
    out: list[str] = []
    for target in targets or ():
        channel = target.channel
        if channel is None:
            continue
        if target.dispatch or (semantic_requested and channel.kind is not ChannelKind.LEXICAL):
            out.append(target.channel_id)
    return out


def _start_router_consultation(
    profile, targets, *, query_text: str, tenant_id: str, semantic_requested: bool
) -> _RouterCall:
    """Decide whether to consult the router and, if so, start it. Never raises.

    Skipped — recorded as ``skipped`` with a reason, never as a degradation, because nothing
    the router could say would apply — when:

    * the profile is provider-exclusive (one relevance lane: a relative weighting is moot);
    * the profile's ``fusion.routingMode`` is ``off``;
    * fewer than two channels can fuse (``is_routable``). This is the check
      ``is_routable`` exists for; it used to run only AFTER the model had been called.
    """
    if profile.is_provider_exclusive:
        return _RouterCall(outcome={"outcome": "skipped", "reason": "providerExclusive"})
    if profile.fusion.routing_mode is RoutingMode.OFF:
        return _RouterCall(outcome={"outcome": "skipped", "reason": "profileRoutingOff"})
    if not is_routable(_routable_channel_ids(targets, semantic_requested=semantic_requested)):
        return _RouterCall(outcome={"outcome": "skipped", "reason": "singleChannel"})
    if not intent_router_gateway.is_enabled():
        return _RouterCall(outcome={"outcome": "skipped", "reason": "deploymentDisabled"})
    if not (query_text or "").strip():
        return _RouterCall(outcome={"outcome": "skipped", "reason": "emptyQuery"})
    return _RouterCall(
        future=_ROUTER_POOL.submit(
            intent_router_gateway.route_query, query_text, tenant_id=tenant_id
        )
    )


def _capture_channel_ranks(channel_hits, targets) -> list[dict]:
    """Each fusing channel's ranked keys, shaped so an offline run can replay them.

    Emits the channel FACTS an evaluation needs — id, kind, projection,
    representation ids — alongside the ranked keys, rather than only the keys. Modality
    mapping derives a channel's meaning from ``representation_ids`` for a vector channel
    and from ``projection`` for a lexical one, so keys alone would record a fusion nobody
    could re-weight: the replay would have no way to decide what the channel is FOR.

    Keys are rendered through :func:`render_join_key` because fusion joins on a tuple and
    a recording has to be JSON. See that function for why the token must not be split
    back apart.

    Never raises. This is a diagnostic on a user-facing read path, and a capture that
    could fail the request would be a worse defect than the missing diagnostic — the
    channel metadata is looked up defensively for the same reason.
    """
    by_id = {t.channel_id: t.channel for t in (targets or []) if t.channel is not None}
    captured: list[dict] = []
    for channel_id, hits in channel_hits:
        channel = by_id.get(channel_id)
        captured.append(
            {
                "channelId": channel_id,
                "kind": channel.kind.value if channel is not None else None,
                "projection": channel.projection if channel is not None else None,
                "representationIds": (
                    list(channel.representation_ids) if channel is not None else []
                ),
                # A vector `text` representation maps to transcription or metadata by the
                # channel's SOURCE modality; without it a replay maps `video-text` wrongly.
                "modalities": list(channel.modalities) if channel is not None else [],
                # Rank IS the position, so the order of this list is the whole payload.
                "rankedKeys": [render_join_key(hit.key) for hit in hits],
                # The channel's own score per hit, same order. RRF ignores it; the convex
                # combination does not, and an offline harness can only compare the two if
                # the capture carries what the second one would read (fusion evaluation).
                "rankedScores": [hit.score for hit in hits],
            }
        )
    return captured


def _materialize(
    *,
    outcomes,
    compiled,
    targets=(),
    profile,
    bindings,
    tenant_id: str,
    cache_key: str,
    merging: bool,
    plan,
    query_text: str = "",
    channel_weights: dict[str, float] | None = None,
    router_answer=None,
    router_outcome: dict | None = None,
    field_order_field: str | None = None,
    field_order_direction: str = "desc",
) -> tuple[MaterializedResultSet, dict, dict]:
    """Merge each channel, fuse, cap, and build the ordering that will be paged from.

    The stage order is fixed and each step depends on the one before:

    1. **Merge per channel, BEFORE fusion.** Otherwise eight face segments covering one
       instant enter fusion as eight competing rows — the segment-count bias that inflates
       an asset for having been finely segmented. Merging after fusion cannot fix it: by
       then the eight have already crowded out other assets' rows.
    2. **Fuse in rank space.** Scores are per collection, so the only thing comparable
       across channels is position.
    3. **Cap per asset**, over the WHOLE ordering rather than a page — applied per page the
       counter resets at every boundary and page 2 shows exactly what page 1 suppressed.
    4. **Materialize**, because a fused ordering has no sort tuple to resume from.
    """
    plan.channels = [o.as_plan_entry() for o in outcomes]
    plan.partial = is_partial(outcomes)
    plan.extend_degradations(channel_degradations(outcomes))

    by_channel = {o.channel_id: o for o in outcomes}
    channel_hits: list[tuple[str, list]] = []
    merge_report: dict = {"applied": bool(merging), "scope": "resultSet"}
    contributors = 0
    moments = 0

    # Every channel that produced a result set, in PROFILE order — not just the
    # dispatchable ones.
    #
    # This used to iterate `compiled`, which is built only for channels whose body goes
    # into the OpenSearch multi-search. A vector channel deliberately has no compiled
    # body (a k-NN query cannot ride in an `_msearch`), so iterating `compiled` excluded
    # semantic lanes from fusion STRUCTURALLY: they retrieved, reported `state: ok` with
    # documents, the plan said `semantic.applied: true`, and the page came back empty.
    # Every layer reported success and no layer reported the rows.
    #
    # Profile order is preserved because fusion tie-breaks on it — falling back to
    # `compiled` when no targets are supplied keeps the older callers' ordering identical.
    fusable = list(targets) or [target for target, _built in compiled]
    # A provider-backed profile's lexical lanes are constraint machinery, not relevance.
    # They still RAN — the facet counts on this page and the admitted set the provider was
    # intersected against both come from them — so they are excluded here, at the fusion
    # input, rather than earlier: skipping their dispatch would take the facets with them.
    constraint_only = (
        frozenset(c.channel_id for c in profile.constraint_channels())
        if profile.is_provider_exclusive
        else frozenset()
    )
    for target in fusable:
        outcome = by_channel.get(target.channel_id)
        if outcome is None or not outcome.searched:
            continue
        if target.channel_id in constraint_only:
            continue
        documents = list(outcome.documents)
        if merging:
            merged = merge_moments(
                documents,
                max_span_seconds=profile.max_moment_span_seconds,
                adjacency_score_epsilon=profile.moment_adjacency_score_epsilon,
                adjacency_gap_seconds=profile.moment_adjacency_gap_seconds,
                # No limit and no held-back tail: this is the WHOLE retrieved window for
                # this channel, not a page of it, so there is no boundary a moment could
                # straddle. The page boundary moves after fusion, where documents have
                # already become rows.
                limit=None,
                window_is_complete=True,
            )
            contributors += merged.contributor_count
            moments += merged.moment_count
            documents = merged.items
        channel_hits.append(
            (
                target.channel_id,
                hits_from_documents(
                    target.channel_id,
                    documents,
                    # The channel's own relevance score, as the gateway attached it to each
                    # document. RRF never reads it; the capture (`rankedScores`) and the
                    # convex combination do, and without it both saw None for every hit.
                    scores=[_document_score(doc) for doc in documents],
                ),
            )
        )

    if merging:
        merge_report.update(
            {
                "maxSpanSeconds": profile.max_moment_span_seconds,
                # Reported so a page of near-identical moments has a number to point at.
                # Without these in the plan, "why did this 30-second passage come back as
                # five rows" has no answer short of reading the profile.
                "adjacencyScoreEpsilon": profile.moment_adjacency_score_epsilon,
                "adjacencyGapSeconds": profile.moment_adjacency_gap_seconds,
                "semanticGranularity": profile.semantic_granularity.value,
                "moments": moments,
                "contributors": contributors,
                "rowsRemoved": contributors - moments,
            }
        )

    # The router answers over four fixed MODALITIES, never over channel ids — it cannot be
    # trained on ids that vary per tenant. `modality_mapping` is where profile-awareness
    # lives: it derives each fusing channel's modality from what the channel already
    # declares (a vector channel's `representation_ids`, a lexical channel's `projection`)
    # and turns the modality weights into channel weights.
    #
    # An explicit `channel_weights` still wins, so a caller with weights from somewhere else
    # entirely — a future learned weighting, a test — does not have to go through a model.
    fusing_ids = [channel_id for channel_id, _hits in channel_hits]
    router_weights = channel_weights
    router_reasoning = None
    if router_weights is None and router_answer is not None:
        by_id = {t.channel_id: t.channel for t in (targets or []) if t.channel is not None}
        mapping = channel_weights_from_modalities(
            router_answer.weights,
            [by_id[cid] for cid in fusing_ids if cid in by_id],
            reasoning=router_answer.reasoning,
        )
        router_weights = mapping.weights or None
        router_reasoning = mapping.reasoning
        plan.degradations.extend(mapping.degradations)

    weighting = resolve_channel_weights(
        channel_ids=fusing_ids,
        profile_weights=profile.fusion.channel_weights,
        router_weights=router_weights,
        multiply_prior=profile.fusion.routing_mode is RoutingMode.MULTIPLY,
    )
    plan.degradations.extend(weighting.degradations)

    fused = rrf(
        channel_hits,
        rrf_k=profile.fusion.rrf_k,
        weights=weighting.weights,
        depth=profile.fusion.depth,
    )
    # Capture the fusion INPUT, not the output. `fused` has already applied the weights
    # and the depth cut, so recording it would record the answer rather than the question
    # — and an offline harness replaying it could never reproduce a DIFFERENT weighting.
    # Placed after `rrf` only so a capture failure cannot cost a user their results;
    # `channel_hits` is unchanged by fusion.
    if diagnostics.channel_ranks_enabled():
        plan.channel_ranks = _capture_channel_ranks(channel_hits, targets)
        # What fusion SERVED, pre-cap, so an offline replay can assert it reproduces this
        # page before it scores a single alternative (parity check).
        plan.fused_keys = [render_join_key(row.key) for row in fused[:FUSED_KEYS_CAPTURED]]
    # The SETTINGS, not just the outcome. Two profiles with different `rrf_k` or different
    # channel weights return differently-ordered rows that are equally plausible, and
    # without the numbers in the response a hybrid ordering cannot be argued with.
    #
    # `weighting.as_plan_entry()` goes LAST so its `channelWeights` overrides the
    # profile's stored map: what ordered this page is what a reader needs, and a
    # per-request weight set that reported the stored value would be undiagnosable.
    plan.fusion = {
        **profile.fusion.as_dict(),
        **weighting.as_plan_entry(),
        "rowsFused": len(fused),
    }
    if router_outcome:
        # Always present when the route consulted (or decided not to consult) the router,
        # so a profile-weighted page says WHY it was not routed rather than just that.
        plan.fusion["routerOutcome"] = dict(router_outcome)
    if router_answer is not None:
        # The router's own account of itself, so a reader can tell a routed page from a
        # profile-weighted one and attribute the weights to a specific model. `cached` is
        # reported because it is the reason two requests on one query agree — the model is
        # not deterministic, and without that fact their agreement looks like an assumption.
        plan.fusion["router"] = {
            "modalityWeights": dict(router_answer.weights),
            "modelId": router_answer.model_id,
            "cached": router_answer.cached,
            "latencyMs": router_answer.latency_ms,
            "reasoning": router_reasoning,
            "promptVersion": getattr(router_answer, "prompt_version", None),
            "modelArtifact": getattr(router_answer, "model_artifact", None),
            "renormalized": getattr(router_answer, "renormalized", None),
        }
    capped = apply_diversity_cap(fused, max_rows_per_asset=profile.max_rows_per_asset)
    plan.diversity = {
        **capped.as_plan_entry(max_rows_per_asset=profile.max_rows_per_asset),
        "applied": True,
    }

    # 5. **Rerank, after the cap.** Last, because reranking rows the cap is about to discard
    #    spends model budget scoring text nobody will see, and because the merged moment is
    #    the user-facing unit — a cross-encoder should read what the user reads. It changes
    #    the ORDER only: the row set, the counts and the facets are all already decided.
    reranked = _rerank(
        capped.rows,
        profile=profile,
        bindings=bindings,
        tenant_id=tenant_id,
        query_text=query_text,
    )
    plan.rerank = reranked.stage
    if reranked.failure_reason:
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.RERANK_UNAVAILABLE,
                reason=reranked.failure_reason,
                feature="rerank",
                detail=reranked.failure_detail
                or "reranking did not run; the rows are in fused order",
                # A user asked for better ordering and got the fused one. The rows are
                # CORRECT either way, which is why this is a degradation and not an error —
                # but silence would leave "why do these results look different today"
                # unanswerable.
                user_visible=True,
            )
        )

    # A field order over the SELECTED SET, applied here and nowhere else.
    #
    # Here because this is the last point the documents are still attached: `ResultRow`
    # below keeps only identifiers, so by the next statement the sort value is gone and
    # re-reading it would mean another round trip per page. And after the cap and the
    # rerank, so the set being ordered is exactly the set that would have been paged.
    ordered_rows = reranked.rows
    if field_order_field is not None:
        field_order = order_rows_by_field(
            reranked.rows, physical_field=field_order_field, order=field_order_direction
        )
        ordered_rows = field_order.rows
        plan.field_order = {
            "applied": field_order.applied,
            "field": field_order_field,
            "order": field_order_direction,
            # The bound is the honest part: this orders the fused window, so it answers
            # "of the N most relevant, oldest first" — not "the oldest in the corpus".
            "boundedAt": profile.fusion.depth,
            "rowsWithoutValue": field_order.unordered,
            **({"reason": field_order.reason} if field_order.reason else {}),
        }
        if not field_order.applied:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.STRATEGY_UNAVAILABLE,
                    reason=field_order.reason or "fieldOrderNotApplied",
                    feature="sort",
                    detail=(
                        "the requested order could not be applied to these rows, so they are "
                        "in relevance order; sorting by a field no retrieved row carries "
                        "would present the fused order as if it were the requested one"
                    ),
                    user_visible=True,
                )
            )

    rows = tuple(
        ResultRow(
            doc_id=str((row.document or {}).get("doc_id") or ""),
            document_kind=str((row.document or {}).get("document_kind") or ""),
            matched_by=row.matched_by,
            score=row.score,
            asset_id=(row.document or {}).get("asset_id"),
            overlay=overlay_of(row.document or {}),
        )
        for row in ordered_rows
    )

    # Counts and facets come from the channels' own aggregations, merged. Per channel and
    # server-side over the whole filtered set, so they are UNAFFECTED by fusion, the
    # diversity cap or the pagination bound — a user legitimately sees
    # "12,450 matching assets" while only `fusion.depth` rows are page-able.
    counts, facets = _merge_channel_aggregations(outcomes)

    result_set = MaterializedResultSet(
        key=cache_key,
        tenant_id=tenant_id,
        profile_id=profile.profile_id,
        profile_revision=profile.revision,
        rows=rows,
        bounded_at=profile.fusion.depth,
        # The stage summary travels WITH the ordering: a later page must describe the
        # pipeline that produced the rows it is showing, not the one a fresh run would.
        stages={
            "channels": plan.channels,
            "partial": plan.partial,
            "diversity": plan.diversity,
            "fusion": plan.fusion,
            "rerank": plan.rerank,
            "merge": merge_report,
            "counts": counts,
            "facets": facets,
            # Travels with the ordering, like every other stage: a later page must describe
            # the order it is a slice of, not the one a fresh run would produce.
            "fieldOrder": plan.field_order,
        },
    )
    return result_set, counts, facets


def _rerank(rows, *, profile, bindings, tenant_id: str, query_text: str):
    """Score the top `rerank.depth` rows with a cross-encoder, or say why not.

    Never raises and never fails the request. Every branch out of here returns an ordering:
    the reranked one when the model answered, the fused one otherwise. That is the whole
    posture of the stage — the fused order is already a good answer, so there is no rerank
    failure worth trading a result for.

    An EMPTY QUERY skips it. A cross-encoder scores `(query, document)` relevance, and with
    no query there is no relevance to score — the model would return arbitrary similarity to
    the empty string and reorder a browse listing by it.

    The rendering reads the profile's OWN bound free-text fields, so a tenant's custom
    searchable field is scored rather than invisible to the stage that decides the ordering
    (see ``domain.rerank_rendering``). ``profile`` here is the EXECUTABLE view, so a keyword
    field dropped as a degradation is not rendered either — the rerank reads exactly the text
    retrieval matched on.
    """
    if not profile.rerank.is_executable:
        # Not requested, so not a degradation. The shipped default.
        return rerank_skipped(rows, requested=False, reason=RerankSkipReason.NOT_ENABLED)

    if not query_text.strip():
        return rerank_skipped(
            rows,
            requested=True,
            reason=RerankSkipReason.NO_RENDERABLE_ROWS,
            detail=(
                "there is no query text to score relevance against, so the fused ordering "
                "is returned"
            ),
        )

    depth = max(1, min(profile.rerank.depth, len(rows) or 1))
    window = [row.document or {} for row in rows[:depth]]
    documents = render_rows(
        window,
        plan=rendering_plan(profile.channels, bindings),
        projection_for_kind=PROJECTION_FOR_KIND,
    )
    if not documents:
        return rerank_skipped(
            rows,
            requested=True,
            reason=RerankSkipReason.NO_RENDERABLE_ROWS,
            detail=(
                "no row in the reranked window carried text a cross-encoder could read, so "
                "the fused ordering is returned"
            ),
        )

    scored = rerank_gateway.score_documents(
        query=query_text,
        documents=documents,
        model_ref=str(profile.rerank.model_ref),
        tenant_id=tenant_id,
        timeout_ms=profile.rerank.timeout_ms,
    )
    if not scored.ok:
        return rerank_skipped(
            rows,
            requested=True,
            reason=scored.reason or RerankSkipReason.MODEL_ERROR,
            detail=scored.detail,
        )

    return apply_rerank(
        rows,
        scores=scored.scores,
        depth=depth,
        model_ref=str(profile.rerank.model_ref),
        elapsed_ms=scored.elapsed_ms,
        row_id=lambda row: (row.document or {}).get("doc_id") or "",
    )


def _merge_channel_aggregations(outcomes) -> tuple[dict, dict]:
    """Per-kind counts and facet buckets, summed across the channels that answered.

    **Per-kind counts add; a distinct-asset total does not.** Each projection holds exactly
    one kind, so ``byDocumentKind`` is a union and ``matchedDocuments`` a sum. A distinct
    ASSET count cannot be summed — an asset matching in both the asset and segment lanes
    would be counted twice — and a cross-index cardinality union is not expressible in one
    aggregation. So ``assets`` is reported PER CHANNEL rather than as an invented total.
    """
    by_kind: dict[str, int] = {}
    matched = 0
    per_channel_assets: dict[str, int] = {}
    facets: dict = {}

    for outcome in outcomes:
        if not outcome.searched:
            continue
        shaped = search_gateway.result_of(outcome, page_size=len(outcome.documents) or 1)
        channel_counts = shaped.get("counts") or {}
        for kind, count in (channel_counts.get("byDocumentKind") or {}).items():
            by_kind[kind] = by_kind.get(kind, 0) + int(count)
        matched += int(channel_counts.get("matchedDocuments") or 0)
        per_channel_assets[outcome.channel_id] = int(channel_counts.get("assets") or 0)
        for field_id, facet in (shaped.get("facets") or {}).items():
            existing = facets.get(field_id)
            facets[field_id] = facet if existing is None else _merge_facet(existing, facet)

    return (
        {
            "byDocumentKind": by_kind,
            "assetsByChannel": per_channel_assets,
            "segments": sum(count for kind, count in by_kind.items() if kind in MOMENT_KINDS),
            "matchedDocuments": matched,
        },
        facets,
    )


def _merge_facet(left: dict, right: dict) -> dict:
    """Combine one facet's aggregation from two channels.

    **Reachable, not theoretical.** A profile-level facet resolves in ANY projection that
    binds it, and the shared ``content.*`` spine is bound in all three — so both lanes
    aggregate the same ``fieldId`` and `setdefault` kept whichever answered first, reporting
    one lane's counts as the facet's. That is the "page reported as the corpus" failure the
    counts model exists to prevent, one level down.

    The two count columns merge DIFFERENTLY, for the same reason ``assetsByChannel`` exists:

    * ``documentCount`` SUMS. Each projection holds exactly one kind, so no document is in
      two lanes and the sum is exact.
    * ``count`` is DISTINCT ASSETS and cannot be summed — an asset matching in both the
      asset and the segment lane would be counted twice. The union's cardinality is not
      expressible across indexes, so the merged value is the per-lane MAXIMUM, which is a
      true lower bound (``|A ∪ B| >= max(|A|, |B|)``) and never overstates. It is FLAGGED,
      because a bucket count silently understated is a filter chip a user will not trust
      once they click it.

    A range facet needs no caveat: the union of two ranges is the min of the mins and the
    max of the maxes, exactly.
    """
    if left.get("control") == "range" or right.get("control") == "range":
        return {
            "control": "range",
            "min": _extreme(left.get("min"), right.get("min"), min),
            "max": _extreme(left.get("max"), right.get("max"), max),
        }

    buckets: dict[object, dict] = {}
    multi_lane: set[object] = set()
    for bucket in list(left.get("buckets") or ()) + list(right.get("buckets") or ()):
        value = bucket.get("value")
        seen = buckets.get(value)
        if seen is None:
            buckets[value] = dict(bucket)
            continue
        multi_lane.add(value)
        seen["documentCount"] = int(seen.get("documentCount") or 0) + int(
            bucket.get("documentCount") or 0
        )
        seen["count"] = max(int(seen.get("count") or 0), int(bucket.get("count") or 0))

    for value in multi_lane:
        # Only on the buckets that actually spanned lanes. Flagging every bucket would make
        # the caveat noise and hide the ones it applies to.
        buckets[value]["assetCountIsLowerBound"] = True

    merged = {"control": left.get("control") or right.get("control") or "multiselect"}
    # Descending by the count the UI orders on, so two channels merge to a stable order
    # rather than to whichever arrived first.
    merged["buckets"] = sorted(
        buckets.values(),
        key=lambda b: (-int(b.get("count") or 0), str(b.get("value"))),
    )
    return merged


def _extreme(left, right, pick):
    """``min``/``max`` over two values either of which may be absent."""
    if left is None:
        return right
    if right is None:
        return left
    try:
        return pick(left, right)
    except TypeError:
        # Two incomparable types cannot happen through the query path — a field is typed
        # identically in every projection or the cursor invariant is already broken — but a
        # TypeError here would take down a whole search over a facet's bounds.
        return left


def _label_facets(facets: dict, bindings, profile=None) -> dict:
    """Attach each facet's ``label`` and return the facets in the profile's order.

    The label is the one the profile's author set on the facet, else the binding's
    logical name. A facet arrives keyed by its logical ``fieldId``; the client renders
    the label the backend supplies rather than deriving one from the id, so a bound
    field's minted id never leaks into the UI as a title.

    Order: the channels' aggregations are merged in whatever order they came back, which
    put "Frame rate" above every facet an author listed first. The response is a JSON
    object, and the panel renders its keys in order, so the profile's facet list is the
    order. A facet the profile does not list (none should arrive) goes last.
    """
    authored = {b.field_id: b for b in (getattr(profile, "facets", None) or ())}
    rank = {field_id: index for index, field_id in enumerate(authored)}
    labelled: dict = {}
    for field_id in sorted(facets, key=lambda f: (rank.get(f, len(rank)), str(f))):
        facet = facets[field_id]
        # `binding_for` searches every projection, because a facet is bound in whichever one
        # holds its field and the label is the same wherever it came from. Reporting only —
        # a CLAUSE must never resolve this way, since the physical field differs per
        # projection.
        binding = bindings.binding_for(field_id)
        own = getattr(authored.get(field_id), "label", None)
        label = own or (binding.logical_name if binding and binding.logical_name else None)
        labelled[field_id] = {**facet, "label": label} if label else facet
    return labelled


@app.get("/search/capabilities")
@tracer.capture_method
def search_capabilities():
    """What the resolved profile can actually do — drives the UI's controls.

    Reports only bindings that RESOLVE, so the frontend never renders a facet or
    sort the query path would drop.
    """
    ctx = get_current_context()
    requested = app.current_event.get_query_string_value(name="profileId", default_value=None)

    try:
        runnable, bindings, degradations, _targets, _authored = _resolve_runnable(
            ctx.tenant_id, ctx.has_permission, requested_id=requested
        )
    except _NoProfile as exc:
        return _unavailable(exc)

    def _label(field_id: str) -> str | None:
        # The binding's logical name — "Slug" for `fld-41b3c189-…`. Without it the client can
        # only humanize the minted id, so a tenant-authored facet could not be found by name
        # from the `@` picker: typing "@slug" matched nothing, and the bare-`@` menu showed a
        # hex id, when it showed the facet at all.
        binding = bindings.binding_for(field_id)
        return (binding.logical_name or None) if binding else None

    return json_response(
        {
            "profile": {
                "profileId": runnable.profile_id,
                "revision": runnable.revision,
                "status": runnable.status.value,
                "name": runnable.name,
            },
            "searchMode": runnable.search_mode.value,
            # The Semantic toggle's contract, in one place. `toggleAvailable` decides
            # whether the control is RENDERED at all — the profile's choice — and
            # `executable` says whether switching it on would change the retrieval.
            # Both are reported because a rendered switch that cannot change anything
            # has to say so: `unavailableReason` is what the UI shows next to it, so
            # the operator's decision to expose the control never turns into a silent
            # lie to the user.
            # Scope (3): which kinds a search covers by default, whether the
            # reader may change it, and which scopes the profile can actually SERVE. The
            # available set is derived from the RUNNABLE profile's channels — never from a
            # stored flag — so a profile cannot advertise an entity rail it cannot run, and
            # cannot hide one it can.
            "scope": {
                **runnable.scope.as_dict(),
                "available": list(runnable.available_scopes()),
            },
            # Entity FILTER behaviour only: which `#type` scopes the bar offers, and whether
            # a named entity narrows the asset rail.
            "entities": runnable.entities.as_dict(),
            "semantic": {
                "toggleAvailable": runnable.offers_semantic_toggle,
                #: The state the switch starts in — and, when `toggleAvailable` is false,
                #: the state every search on this profile runs with. A client that only
                #: read `toggleAvailable` had no way to know a hidden toggle meant ON.
                "defaultOn": resolve_semantic(runnable, requested=None)[0],
                "executable": semantic_is_executable(runnable),
                "unavailableReason": (
                    None if semantic_is_executable(runnable) else "semanticRetrievalUnavailable"
                ),
            },
            "syntax": runnable.syntax.as_dict(),
            # The kinds this profile returns. The client renders a heterogeneous list,
            # so it has to know which renderers it needs BEFORE the first result —
            # inferring them from whatever page 1 happened to contain would leave a
            # moment unrenderable on a page that held only assets.
            "targets": list(runnable.targets or ()),
            "searchableFieldIds": [b.field_id for b in runnable.keyword_fields],
            "facets": [
                {
                    "fieldId": b.field_id,
                    "control": b.control,
                    "label": b.label or _label(b.field_id),
                }
                for b in runnable.facets
            ],
            "sorts": [
                # The bound field's name, like facets: a minted id must never reach the
                # sort menu as "Fld system asset video duration".
                {
                    "fieldId": b.field_id,
                    "defaultOrder": b.default_order,
                    "label": _label(b.field_id),
                }
                for b in runnable.sorts
            ],
            "inlineCommands": [c.as_dict() for c in runnable.inline_commands],
            "suggestFieldIds": list(runnable.suggest_field_ids),
            # Whether `POST /search/suggestions` with NO `fieldId` will return anything.
            # The value-first picker (`@mp4`, field inferred) needs at least one suggestible
            # field to have something to aggregate; advertising it here means the client
            # renders the affordance from the contract rather than probing for it and
            # rendering an empty popup when the profile declares none.
            "valueSuggestAvailable": bool(runnable.suggest_field_ids),
            "degradations": [d.as_dict() for d in degradations],
            # The tenant's search PROVIDER (the Bedrock managed KB), if any, and whether
            # this Region can offer one at all. Reported here because it decides whether
            # a profile author may declare a `provider` channel, and the editor should
            # learn that from the same call that tells it everything else it may do.
            "provider": _provider_capability(ctx.tenant_id, runnable),
        }
    )


def _provider_capability(tenant_id: str, runnable) -> dict:
    """Region availability plus the tenant's provider, if one exists.

    A separate read from the profile resolution, and a cheap one (one GetItem for
    the pointer, one for the row). Never raises: a table hiccup here must not take
    down the capabilities call that the whole search page boots from.
    """
    import os  # noqa: PLC0415

    from domain.search_provider import provider_availability  # noqa: PLC0415
    from infra import provider_store  # noqa: PLC0415

    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or ""
    payload: dict = {
        "availability": provider_availability(region),
        "active": None,
        "declaredByProfile": [c.channel_id for c in runnable.channels if c.is_provider],
    }
    try:
        active = provider_store.get_active_provider(tenant_id)
    except Exception:  # noqa: BLE001 - capabilities must not fail on this read
        logger.warning("Provider lookup failed for capabilities", extra={"tenant_id": tenant_id})
        return payload
    if active is not None:
        payload["active"] = {
            "providerId": active.provider_id,
            "kind": active.kind,
            "name": active.name,
            "status": active.status.value,
            "queryable": active.is_queryable,
        }
    return payload


@app.post("/search/suggestions")
@tracer.capture_method
def search_suggestions():
    """Value suggestions for ``valueSuggestEligible`` fields.

    Two shapes, one route, because they answer the same question at different precision:

    - **``fieldId`` given** — values for that one field. What a user gets after naming the
      field (``@format:``).
    - **``fieldId`` omitted** — values for EVERY suggestible field the profile declares,
      grouped by field. What a user gets from typing a value first (``@mp4``), which is the
      completion people actually reach for: it needs no knowledge of field ids, and field ids
      here are opaque minted ids (``fld-system-asset-format``) that nobody types from memory.

    The multi-field form is **one** OpenSearch round trip regardless of how many fields are
    suggestible — one `terms` aggregation each in a single body. Per-field calls would put a
    request per field behind every debounce interval, which is what makes value-first
    completion unaffordable rather than merely slower.

    No counts in V1 — a count here would leak cardinality across the
    authorization boundary before the result set is filtered.
    """
    ctx = get_current_context()
    body = app.current_event.json_body or {}
    field_id = body.get("fieldId")

    try:
        runnable, bindings, _degradations, suggest_targets, _authored = _resolve_runnable(
            ctx.tenant_id, ctx.has_permission, requested_id=body.get("profileId")
        )
    except _NoProfile as exc:
        return _unavailable(exc)

    limit = _bounded_int(
        body.get("limit"),
        name="limit",
        default=_DEFAULT_SUGGEST_LIMIT,
        minimum=1,
        maximum=_MAX_SUGGEST_LIMIT,
    )
    prefix = body.get("prefix") or ""

    if field_id is None:
        return _suggest_across_fields(
            ctx=ctx, runnable=runnable, bindings=bindings, prefix=prefix, limit=limit
        )

    if not field_id:
        # An explicit empty string is a malformed request, not "every field": a caller that
        # meant every field omits the key. Answering it as the broad form would silently
        # widen a request that looks narrow.
        raise ValidationError("fieldId must be a non-empty string when provided")

    # A DECLARED MULTISELECT FACET is suggestible too, not only a `suggest_field_ids` entry.
    #
    # The two lists answer different questions and conflating them made the narrow one the
    # ceiling for both. `suggest_field_ids` is what the BROAD form fans out over — a bare
    # `@mp4` with no field named, where every extra field is another aggregation on one
    # request, so keeping it small is a cost decision. Naming a field is the opposite: it is
    # one aggregation on one field the profile already publishes as filterable, and the
    # resolution below already falls back to `Operation.FACET` for exactly this case.
    #
    # Without this, picking a filter key in the search bar could enumerate values for 2 of
    # the profile's 14 multiselect facets and answered VALIDATION_ERROR for the other 12 —
    # so "choose a value for Format" was not expressible, and the UI had to send the user to
    # the filter modal instead.
    #
    # A RANGE facet is deliberately not included: its values are bounds, not a term list, and
    # a terms aggregation over a continuous field returns as many buckets as there are
    # distinct numbers. Those keep answering "not suggestible", which is the honest answer for
    # a control that is two number inputs.
    suggestible_facets = {fb.field_id for fb in runnable.facets if fb.control != "range"}
    if field_id not in runnable.suggest_field_ids and field_id not in suggestible_facets:
        raise ValidationError(
            f"Field {field_id!r} is not suggestible under profile {runnable.profile_id!r}"
        )

    from domain.field_binding import Operation

    # Resolved across EVERY projection, and the projection that answered is what gets
    # queried. Resolving against the dispatched channel's projection alone would return an
    # empty list for a perfectly suggestible field that happens to live in another lane —
    # `shotType` is bound in the segment projection, and the dispatched channel may be the
    # asset one.
    resolved = bindings.resolve_any(field_id, Operation.SUGGEST) or bindings.resolve_any(
        field_id, Operation.FACET
    )
    physical = resolved[1] if resolved else None
    if physical is None:
        # Bound at the profile level but not in this projection revision — say so
        # rather than returning an empty list that reads as "no values exist".
        return json_response(
            {
                "fieldId": field_id,
                "values": [],
                "degradations": [
                    {
                        "kind": "fieldNotProvisioned",
                        "fieldId": field_id,
                        "feature": "suggest",
                        "reason": "projectionBindingMissing",
                        "userVisible": True,
                    }
                ],
            }
        )

    try:
        values = search_gateway.suggest_values(
            tenant_id=ctx.tenant_id,
            physical_field=physical,
            # The kind that actually resolved ``physical``. Suggesting against any other
            # would aggregate over documents that cannot carry the field and return an
            # empty list that reads as "no values exist".
            projections=(resolved[0],),
            prefix=prefix,
            limit=limit,
        )
    except FgacDenialError as exc:
        return error_response(code="FORBIDDEN", message=str(exc), status_code=403)

    return json_response({"fieldId": field_id, "values": values, "degradations": []})


def _suggest_across_fields(*, ctx, runnable, bindings, prefix: str, limit: int):
    """Values for every suggestible field the profile declares, grouped by field.

    Resolution is per field and across every projection, for the same reason the single-field
    form resolves that way: a field bound only in the segment projection must still answer.

    **A field that cannot resolve is skipped without a degradation here**, because there is no
    such field by this point: ``executable_view`` already checked every ``suggest_field_ids``
    entry against ``Operation.SUGGEST``, dropped the ones that failed, and recorded a
    ``fieldNotProvisioned`` degradation for each — which `GET /search/capabilities` reports.
    Re-reporting it would state the same fact twice, from the side that knows less about why.
    The skip stays only so an unexpected `None` cannot raise.
    """
    from domain.field_binding import Operation

    physical_fields: dict[str, str] = {}
    for field_id in runnable.suggest_field_ids:
        resolved = bindings.resolve_any(field_id, Operation.SUGGEST) or bindings.resolve_any(
            field_id, Operation.FACET
        )
        if resolved is None or resolved[1] is None:
            continue
        physical_fields[field_id] = resolved[1]

    if not physical_fields:
        return json_response({"fields": [], "degradations": []})

    try:
        # Every kind, not the resolving one per field: this is ONE body, and a `terms`
        # aggregation over a field absent from a kind contributes no buckets, so each
        # field answers from wherever it is mapped at no extra cost.
        by_field = search_gateway.suggest_values_across_fields(
            tenant_id=ctx.tenant_id,
            physical_fields=physical_fields,
            prefix=prefix,
            limit=limit,
            projections=PROJECTION_IDS,
        )
    except FgacDenialError as exc:
        return error_response(code="FORBIDDEN", message=str(exc), status_code=403)

    # Ordered by the profile's own declaration order, so the picker's groups are stable
    # between keystrokes rather than reshuffling as fields drop in and out of the matches.
    fields = [
        {"fieldId": field_id, "label": _suggest_label(bindings, field_id), "values": values}
        for field_id in runnable.suggest_field_ids
        if (values := by_field.get(field_id))
    ]
    return json_response({"fields": fields, "degradations": []})


def _suggest_label(bindings, field_id: str) -> str | None:
    """The binding's human label for a field id, or ``None`` to let the client decide.

    Returned because the value-first picker groups by field and an opaque ``fld-…`` id is not
    a group heading. ``None`` rather than the id itself: the client already has a label chain
    (i18n key → server label → humanized id) in `facet-labels.ts`, and sending the id here
    would pre-empt its first two steps — the same reason `_label_facets` leaves it alone.
    """
    binding = bindings.binding_for(field_id)
    return binding.logical_name if binding is not None else None


@app.post("/search/telemetry")
@tracer.capture_method
def search_telemetry():
    """Record one impression or click (search telemetry).

    The stream this endpoint exists to start: ``query → impression → click``, with the plan's stage
    summary attached, so relevance can eventually be measured instead of argued about. Its value
    is proportional to elapsed time — every day without it is a day of implicit judgements that
    cannot be recovered — which is why it lands before anything that reads it.

    **Always 202, never 4xx for a useless body.** A client cannot fix a telemetry rejection, and
    a 400 here would train the caller to retry a write that is on no critical path. A body that
    cannot describe an event is dropped and the response says nothing was recorded. Genuinely
    malformed JSON still 400s upstream, through the same ``_body_mapping`` guard every other
    route uses.

    **No profile resolution.** Unlike every other route here this does not call
    ``_resolve_runnable``: the caller already searched, and the plan it is reporting is in the
    body. Resolving a profile again would add a DynamoDB read to a bookkeeping call and, worse,
    could 503 a telemetry write on a tenant whose profile was unpublished between the search and
    the report — losing exactly the events from a misconfigured environment.

    Tenant and user come from the request context, never the body: a client that could name its
    own tenant on a fire-and-forget write could put judgement data in another tenant's stream
    with nothing to surface it.
    """
    from domain.telemetry import build_event

    ctx = get_current_context()
    body = _body_mapping(app.current_event.json_body, name="body")

    document = build_event(
        kind=str(body.get("kind") or ""),
        tenant_id=ctx.tenant_id,
        user_id=getattr(ctx, "user_id", None),
        body=body,
    )
    if document is None:
        return json_response({"recorded": False}, status_code=202)

    return json_response({"recorded": search_gateway.record_telemetry(document)}, status_code=202)
