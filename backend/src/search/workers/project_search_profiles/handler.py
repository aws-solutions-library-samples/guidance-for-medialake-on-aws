"""Project Config-authored Search Profiles into Search's local read model.

**Why this worker exists.** Profiles are authored in Config (the tenant-settings
owner) but executed by Search. Reading them from Config on every query would put
another service's latency and availability on the search path — the thing the architecture
forbids, and the reason the shipped ``SEARCHCONFIG#`` projection exists at all.

So the boundary is an event, not a call:

    Config: publish/archive/delete/default-change  ──EventBridge──►  this worker
                                                                        │
                                                    writes SEARCHPROFILE# rows
                                                    into the search-owned table
                                                                        │
                                             query path reads ONLY its own store

The projection is **idempotent and last-writer-wins on revision**: a replayed or
out-of-order delivery cannot roll a profile backwards, because a lower revision
is ignored rather than applied. EventBridge gives at-least-once delivery, so
"applied twice" has to be harmless.

Blocked profiles are projected too, deliberately — Search needs to know a profile
exists and is unusable so `resolve_profile` can fall through to the tenant
default instead of treating it as absent and silently substituting.

"""

from __future__ import annotations

from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.types import PartialItemFailureResponse
from aws_lambda_powertools.utilities.data_classes.sqs_event import SQSRecord
from aws_lambda_powertools.utilities.typing import LambdaContext
from infra import profile_store

from shared_utilities import EventTypes, background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# Partial-batch failure reporting: one poison message is retried on its own
# instead of failing (and eventually DLQ-ing) its whole batch.
processor = BatchProcessor(event_type=EventType.SQS)

#: Detail-types that replace a profile's projected state.
_UPSERT_EVENTS = frozenset(
    {
        EventTypes.SEARCH_PROFILE_PUBLISHED,
        EventTypes.SEARCH_PROFILE_DEGRADED,
        EventTypes.SEARCH_PROFILE_BLOCKED,
        EventTypes.SEARCH_PROFILE_ARCHIVED,
    }
)


def _rerank_from_wire(raw: object):
    """Rebuild the profile's rerank settings from the event payload.

    Same defaulting contract as :func:`_fusion_from_wire`, with one direction that matters:
    an absent or unreadable block reads as DISABLED. A payload from an older publisher, or a
    corrupt one, must never start calling a model on the query path — the safe default here
    is the one that spends nothing and changes no ordering.
    """
    from domain.profile import DEFAULT_RERANK_DEPTH, DEFAULT_RERANK_TIMEOUT_MS, RerankSettings

    if not isinstance(raw, dict):
        return RerankSettings()

    def _int(key, default):
        try:
            return int(raw[key])
        except (KeyError, TypeError, ValueError):
            return default

    model_ref = raw.get("modelRef") or raw.get("model_ref")
    return RerankSettings(
        enabled=bool(raw.get("enabled", False)),
        model_ref=str(model_ref) if model_ref else None,
        depth=_int("depth", DEFAULT_RERANK_DEPTH),
        timeout_ms=_int("timeoutMs", DEFAULT_RERANK_TIMEOUT_MS),
    )


def _max_rows_per_asset_from_wire(raw: object) -> int:
    """Rebuild the diversity cap from the event payload.

    Anything unreadable falls back to the default rather than failing the projection: an
    unprojected profile takes every search it serves offline. A stored ``0`` cannot be
    published — the gate refuses it — so ``or DEFAULT`` treating it as unset is safe, and
    is better than projecting a cap that suppresses every row.
    """
    from domain.profile import DEFAULT_MAX_ROWS_PER_ASSET

    if not isinstance(raw, dict):
        return DEFAULT_MAX_ROWS_PER_ASSET
    try:
        return int(raw.get("maxRowsPerAsset") or DEFAULT_MAX_ROWS_PER_ASSET)
    except (TypeError, ValueError):
        return DEFAULT_MAX_ROWS_PER_ASSET


def _projected_float(raw: object, default: float) -> float:
    """One numeric merge setting from the event payload, treating only absence as unset.

    Distinct from the ``or DEFAULT`` idiom used for the span and the diversity cap, and
    the difference matters: those two cannot legally be 0 (the publish gate refuses it),
    so treating 0 as unset is safe there. ``adjacencyScoreEpsilon: 0`` IS legal and means
    "adjacency merging off" — projecting it as the default would switch a feature back on
    behind the operator's back, on every republish, with the profile page still reading 0.

    Anything unreadable falls back rather than raising: an unprojected profile takes every
    search it serves offline, which is far worse than one setting reverting to its default.
    """
    if raw is None or raw == "":
        return default
    try:
        return float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _projected_int(raw: object, default: int) -> int:
    """One integer merge setting from the event payload.

    ``or default`` is safe for this one — unlike the adjacency epsilon — because the
    publish gate refuses a clip budget below 1, so a stored 0 cannot exist to be
    misread. Anything unreadable falls back rather than raising: an unprojected profile
    takes every search it serves offline.
    """
    if raw is None or raw == "":
        return default
    try:
        return int(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _projected_retrieval_mode(raw: object):
    """Project ``retrievalPolicy.retrievalMode``, defaulting to fusing every channel.

    Tolerant on purpose: a projection worker that raised on an unknown value would stop
    projecting the profile at all, which takes search down for the tenant over a field
    whose safe reading is the behaviour that shipped.
    """
    from domain.profile import RetrievalMode

    if raw is None or raw == "":
        return RetrievalMode.CHANNELS
    try:
        return RetrievalMode(str(raw))
    except ValueError:
        logger.warning(
            "Unknown retrievalMode on a published profile; ranking from every channel",
            extra={"raw": str(raw)},
        )
        return RetrievalMode.CHANNELS


def _projected_granularity(raw: object):
    """The semantic granularity from the event payload, defaulting to per-segment."""
    from domain.profile import SemanticGranularity

    if not isinstance(raw, str) or not raw:
        return SemanticGranularity.SEGMENT
    try:
        return SemanticGranularity(raw)
    except ValueError:
        return SemanticGranularity.SEGMENT


def _facet_label(raw: object) -> str | None:
    """A facet's label as the config service validated it; anything else reads as unset."""
    return raw.strip() or None if isinstance(raw, str) else None


def _fusion_from_wire(raw: object):
    """Rebuild the profile's fusion settings from the event payload.

    Anything unreadable falls back to its default rather than failing the projection, for
    the same reason an unknown channel ``kind`` does: a payload from a newer publisher
    must not make a whole profile unprojectable, because an unprojected profile takes
    every search it serves offline.

    Defaulting is safe here specifically because the publisher gated the values first —
    ``validate_profile`` refuses a non-positive ``rrfK``, an out-of-range depth and a
    weight naming an undeclared channel — so what arrives is either valid or corrupt.
    Out-of-range values are NOT clamped into range: clamping would invent a setting
    nobody chose and report nothing.
    """
    from domain.profile import (
        DEFAULT_FUSION_DEPTH,
        DEFAULT_RRF_K,
        Combination,
        FusionSettings,
        FusionStrategy,
        Normalization,
        RoutingMode,
    )

    if not isinstance(raw, dict):
        return FusionSettings()

    def _enum(cls, key, default):
        value = raw.get(key)
        return cls(value) if value in {member.value for member in cls} else default

    def _int(key, default):
        try:
            return int(raw[key])
        except (KeyError, TypeError, ValueError):
            return default

    weights: dict[str, float] = {}
    for channel_id, weight in (raw.get("channelWeights") or {}).items():
        try:
            weights[str(channel_id)] = float(weight)
        except (TypeError, ValueError):
            # One unreadable weight drops that weight, never the whole map: the other
            # channels were tuned deliberately, and dropping them too would silently
            # retune the profile.
            continue

    return FusionSettings(
        strategy=_enum(FusionStrategy, "strategy", FusionStrategy.RRF),
        rrf_k=_int("rrfK", DEFAULT_RRF_K),
        normalization=_enum(Normalization, "normalization", Normalization.THEORETICAL_MIN_MAX),
        combination=_enum(Combination, "combination", Combination.ARITHMETIC),
        channel_weights=weights,
        depth=_int("depth", DEFAULT_FUSION_DEPTH),
        routing_mode=_enum(RoutingMode, "routingMode", RoutingMode.REPLACE),
    )


def _channels_from_wire(wire: dict[str, Any]) -> tuple:
    """Rebuild the profile's channels from the event payload.

    One channel per index the profile retrieves from. An unknown ``kind``
    degrades to lexical rather than failing the projection: a payload from a newer
    publisher must not make a whole profile unreadable, and lexical is the half that can
    actually run today.

    A channel with no ``projection`` is DROPPED, not defaulted. A channel is defined by
    the index it reads, so defaulting one would silently point it at an index the author
    never chose — and it would then contribute rows the profile never declared.
    """
    from domain.profile import ChannelKind, KeywordFieldBinding, SearchChannel, SyntaxPolicy

    known = {k.value for k in ChannelKind}
    channels = []
    for raw in wire.get("channels") or []:
        if not isinstance(raw, dict):
            continue
        projection = str(raw.get("projection") or "")
        if not projection:
            logger.warning(
                "Dropping a channel with no projection: a channel is defined by the "
                "index it reads, so there is nothing safe to default it to",
                extra={"channel": raw.get("channelId")},
            )
            continue
        kind_raw = raw.get("kind")
        channels.append(
            SearchChannel(
                channel_id=str(raw.get("channelId") or projection),
                projection=projection,
                kind=ChannelKind(kind_raw) if kind_raw in known else ChannelKind.LEXICAL,
                keyword_fields=tuple(
                    KeywordFieldBinding(
                        field_id=b["fieldId"],
                        boost=float(b.get("boost", 1.0)),
                        highlight=bool(b.get("highlight", False)),
                        required=bool(b.get("required", False)),
                    )
                    for b in raw.get("keywordFields") or []
                    if isinstance(b, dict) and b.get("fieldId")
                ),
                namespaces=tuple(str(n) for n in (raw.get("namespaces") or []) if n),
                retrieve_depth=int(raw.get("retrieveDepth") or 100),
                # The route is a vector channel's ADDRESS. Dropping it here was
                # silent and total: the profile projected with `searchMode: hybrid`
                # and the Semantic toggle available, while every vector channel
                # arrived unaddressable — so `vector_channels_are_executable` said no
                # and the lane reported `semanticRetrievalUnavailable` on a profile
                # that had just been authored correctly.
                route_alias=raw.get("routeAlias"),
                index_id=raw.get("indexId"),
                embedding_set_id=raw.get("embeddingSetId"),
                model_id=raw.get("modelId"),
                model_version=raw.get("modelVersion"),
                model_provider_id=raw.get("modelProviderId"),
                dimensions=(int(raw["dimensions"]) if raw.get("dimensions") is not None else None),
                modalities=tuple(str(m) for m in (raw.get("modalities") or []) if m),
                representation_ids=tuple(str(r) for r in (raw.get("representationIds") or []) if r),
                # A provider channel's address, as the route is a vector channel's.
                provider_id=raw.get("providerId") or None,
                # The channel's grammar override (2); absent means the
                # profile's. Dropping it here would silently revert the entity lane to AND.
                syntax=(
                    SyntaxPolicy.from_dict(raw["syntax"])
                    if isinstance(raw.get("syntax"), dict)
                    else None
                ),
            )
        )
    return tuple(channels)


def _profile_from_event(detail: dict[str, Any]):
    """Rebuild the domain profile from the event's embedded wire payload.

    The event carries the whole profile rather than just an id on purpose: an
    id-only event would force this worker to call back into Config, reintroducing
    the cross-domain dependency the event was meant to remove.
    """
    from domain.profile import (
        DEFAULT_MAX_CLIPS_PER_ASSET,
        DEFAULT_MAX_MOMENT_SPAN_SECONDS,
        DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS,
        DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON,
        Degradation,
        DegradationKind,
        EntitySettings,
        FacetBinding,
        InlineCommand,
        ProfileStatus,
        RankingRule,
        ScopeFilter,
        ScopePolicy,
        SearchProfile,
        SortBinding,
        SyntaxPolicy,
    )

    _KNOWN_DEGRADATION_KINDS = {k.value for k in DegradationKind}
    # The earlier wire value, mapped to the kind it became.
    #
    # Config and Search deploy **independently**, so during a rolling deploy a Config
    # Lambda still on the old build publishes `fieldUnavailable` while this worker is
    # already on the new one. Without this alias that degradation fails the
    # `_KNOWN_DEGRADATION_KINDS` filter below and is *silently dropped* — projecting a
    # `published_degraded` profile with an empty reasons list, which renders as a
    # healthy profile. Dropping an unknown kind from a NEWER publisher is the right
    # trade (losing one reason beats losing the profile); dropping one we renamed
    # ourselves is just a self-inflicted blind spot.
    #
    # Mapped to `fieldNotProvisioned` rather than `fieldNotEnabled` because every
    # pre-6.3 emission carried its specific cause in `reason`, and the ambiguous ones
    # are the provisioning family (`projectionBindingMissing` was much the commonest).
    # Guessing the profile-decision kind would tell an admin to edit a profile that is
    # fine.
    _LEGACY_DEGRADATION_KINDS = {"fieldUnavailable": DegradationKind.FIELD_NOT_PROVISIONED.value}

    wire = detail.get("profile") or {}
    display = wire.get("display") or {}
    availability = wire.get("availability") or {}
    policy = wire.get("retrievalPolicy") or {}
    keyword = policy.get("keyword") or {}
    syntax_raw = keyword.get("syntax") or {}
    merge = wire.get("momentMerge") or {}

    return SearchProfile(
        profile_id=detail["profile_id"],
        tenant_id=detail["tenant_id"],
        name=display.get("name", ""),
        revision=int(wire.get("revision", detail.get("revision", 1))),
        status=ProfileStatus(wire.get("status", detail.get("status", "draft"))),
        description=display.get("description", "") or "",
        icon=display.get("icon"),
        allow_user_selection=bool(display.get("allowUserSelection", True)),
        selection_permission=availability.get("selectionPermission"),
        allow_user_default=bool(availability.get("allowUserDefault", True)),
        targets=tuple(wire.get("targets") or ("assets",)),
        # Sorted so the projected profile is byte-identical for one payload however
        # the publisher happened to order the object.
        merge_moments=bool(merge.get("enabled", True)),
        # Defaulted rather than required: a profile published before the merge policy
        # existed carries no `momentMerge` block, and projecting `0.0` there would
        # switch merging on with a span that can never merge anything.
        max_moment_span_seconds=float(
            merge.get("maxSpanSeconds") or DEFAULT_MAX_MOMENT_SPAN_SECONDS
        ),
        # `or DEFAULT` deliberately NOT used for the epsilon: 0 means "adjacency merging
        # off", and `0 or DEFAULT` would project it back on. Only an ABSENT key — a
        # profile published before these settings existed — may fall back.
        moment_adjacency_score_epsilon=_projected_float(
            merge.get("adjacencyScoreEpsilon"), DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON
        ),
        moment_adjacency_gap_seconds=_projected_float(
            merge.get("adjacencyGapSeconds"), DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS
        ),
        # Defaults to per-segment for a profile published before the setting existed,
        # which CHANGES that profile's result shape on its next projection. Deliberate:
        # the interval was always computed and always discarded, so per-segment is what
        # the profile already meant. Set `asset` explicitly to keep the old shape.
        semantic_granularity=_projected_granularity(merge.get("semanticGranularity")),
        # `or DEFAULT` is safe: the publish gate refuses 0, so 0 never ships.
        max_clips_per_asset=_projected_int(
            merge.get("maxClipsPerAsset"), DEFAULT_MAX_CLIPS_PER_ASSET
        ),
        # No `searchMode` read: it is DERIVED from the channels. A wire
        # value would be a second authority for one fact, and a publisher that sent a
        # mode disagreeing with its channels would project a profile that lies about how
        # it retrieves.
        show_semantic_toggle=bool(policy.get("showSemanticToggle", False)),
        # Projected from the published wire, defaulting to fusing every channel so a
        # profile published before this field existed keeps the ordering it had.
        retrieval_mode=_projected_retrieval_mode(policy.get("retrievalMode")),
        semantic_default=bool(policy.get("semanticDefault", False)),
        entities=EntitySettings.from_dict(wire.get("entities")),
        scope=ScopePolicy.from_dict(wire.get("scope")),
        syntax=SyntaxPolicy.from_dict(syntax_raw),
        channels=_channels_from_wire(wire),
        scope_filters=tuple(
            ScopeFilter(
                filter_id=str(f.get("filterId") or ""),
                field_id=str(f.get("fieldId") or ""),
                operator=str(f.get("operator") or ""),
                value=f.get("value"),
            )
            for f in wire.get("scopeFilters") or []
        ),
        fusion=_fusion_from_wire(wire.get("fusion")),
        rerank=_rerank_from_wire(wire.get("rerank")),
        max_rows_per_asset=_max_rows_per_asset_from_wire(wire.get("diversity")),
        facets=tuple(
            FacetBinding(
                field_id=b["fieldId"],
                control=b.get("control", "multiselect"),
                required=bool(b.get("required", False)),
                label=_facet_label(b.get("label")),
            )
            for b in wire.get("facets") or []
        ),
        sorts=tuple(
            SortBinding(
                field_id=b["fieldId"],
                default_order=b.get("defaultOrder", "desc"),
                required=bool(b.get("required", False)),
            )
            for b in wire.get("sorts") or []
        ),
        inline_commands=tuple(
            InlineCommand(
                command_id=c["commandId"],
                label=c.get("label", ""),
                field_ids=tuple(c.get("fieldIds") or ()),
                # `kind` is stored by `profile_to_item` and read back by
                # `item_to_profile`, but it was never read off the wire — so an
                # author's non-default kind was replaced by the dataclass default on
                # every projection, silently, on a field the publisher does emit.
                kind=c.get("kind", "searchFilter"),
                description=c.get("description", "") or "",
                aliases=tuple(c.get("aliases") or ()),
                icon=c.get("icon"),
                priority=int(c.get("priority", 100)),
            )
            for c in wire.get("inlineCommands") or []
        ),
        ranking_rules=tuple(
            RankingRule(
                rule_id=r["ruleId"],
                field_id=(r.get("when") or {}).get("fieldId", ""),
                operator=(r.get("when") or {}).get("operator", "equals"),
                value=(r.get("when") or {}).get("value"),
                boost=float(r.get("boost", 1.0)),
                kind=r.get("kind", "documentBoost"),
            )
            for r in wire.get("rankingRules") or []
        ),
        suggest_field_ids=tuple(wire.get("suggestFieldIds") or ()),
        # Projected, not recomputed. `_profile_to_wire` in Config emits this array, and
        # dropping it left a mirrored `published_degraded` profile carrying a degraded
        # STATUS with no reasons — the surface that renders "why is this profile
        # degraded?" had a status to show and nothing to say.
        degradations=tuple(
            Degradation(
                kind=DegradationKind(_LEGACY_DEGRADATION_KINDS.get(d["kind"], d["kind"])),
                reason=d.get("reason", ""),
                field_id=d.get("fieldId"),
                feature=d.get("feature"),
                detail=d.get("detail", "") or "",
                user_visible=bool(d.get("userVisible", False)),
            )
            for d in wire.get("degradations") or []
            # An unknown kind from a newer publisher must not fail the whole
            # projection: losing one reason is recoverable, losing the profile is not.
            if _LEGACY_DEGRADATION_KINDS.get(d.get("kind"), d.get("kind"))
            in _KNOWN_DEGRADATION_KINDS
        ),
        is_tenant_default=bool(wire.get("isTenantDefault", False)),
    )


def process_event(detail_type: str, detail: dict[str, Any]) -> str:
    """Apply one profile event to the local read model. Returns the action taken."""
    tenant_id = detail.get("tenant_id")
    profile_id = detail.get("profile_id")
    if not tenant_id or not profile_id:
        # Nothing addressable — drop rather than retry forever on a malformed event.
        logger.warning("Profile event missing tenant_id/profile_id", extra={"detail": detail})
        return "skipped"

    if detail_type == EventTypes.SEARCH_DEFAULT_PROFILE_CHANGED:
        profile_store.set_default_profile(tenant_id, profile_id)
        return "default_set"

    if detail_type == EventTypes.SEARCH_PROFILE_DELETED:
        profile_store.delete_profile(tenant_id, profile_id)
        return "deleted"

    if detail_type not in _UPSERT_EVENTS:
        return "ignored"

    incoming = _profile_from_event(detail)

    # Last-writer-wins on revision, enforced by the WRITE's condition expression rather
    # than by a read here. EventBridge is at-least-once and unordered, and records can
    # run concurrently across invocations, so a read-then-write pair let two deliveries
    # both observe the older row and land in the wrong order.
    if not profile_store.put_profile_projection(incoming):
        logger.info(
            "Ignoring stale profile event",
            extra={"profile_id": profile_id, "event_revision": incoming.revision},
        )
        return "stale"
    return "projected"


def record_handler(record: SQSRecord) -> None:
    """Project one SQS-wrapped EventBridge message."""
    import json

    body = json.loads(record.body)
    process_event(body.get("detail-type", ""), body.get("detail") or {})


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> PartialItemFailureResponse:
    """Project Config's profile lifecycle events into Search's read model."""
    return process_partial_response(
        event=event,
        record_handler=record_handler,
        processor=processor,
        context=context,
    )
