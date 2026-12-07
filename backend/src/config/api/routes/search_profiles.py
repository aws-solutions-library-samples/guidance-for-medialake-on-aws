"""Search Profile management — CRUD, validate, publish, archive, default.

Profiles are the tenant-owned search experience. These routes let an admin author
one, see exactly what would break before publishing it, and promote it.

The publish gate is the point of the whole feature: a profile reaches
``published`` only when every bound field is verified present in the projection
mapping. Otherwise it publishes ``published_degraded`` with each omission NAMED,
or is ``blocked`` when a required binding is missing. That is what stops a
rendered facet from matching nothing — the failure this service was built to
remove.

"""

from __future__ import annotations

import math
import uuid

from aws_lambda_powertools import Logger

from domain.search_binding import Operation
from domain.search_profile import (
    ASSET_COMBINATIONS,
    ChannelKind,
    Combination,
    DEFAULT_FUSION_DEPTH,
    DEFAULT_MAX_CLIPS_PER_ASSET,
    DEFAULT_MAX_MOMENT_SPAN_SECONDS,
    DEFAULT_MAX_ROWS_PER_ASSET,
    DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS,
    DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON,
    DEFAULT_RERANK_DEPTH,
    DEFAULT_RERANK_TIMEOUT_MS,
    DEFAULT_RRF_K,
    EntitySettings,
    FacetBinding,
    FusionSettings,
    FusionStrategy,
    InlineCommand,
    KeywordFieldBinding,
    LINK_DEPTHS,
    Normalization,
    RoutingMode,
    ProfileStatus,
    RankingRule,
    RerankSettings,
    RetrievalMode,
    ScopeFilter,
    ScopePolicy,
    SearchChannel,
    SearchProfile,
    SearchScope,
    SemanticGranularity,
    SortBinding,
    SyntaxPolicy,
    validate_profile,
)
from handler import app, tracer
from infra import search_profile_repository as profile_store

from domain.events import (
    SearchDefaultProfileChanged,
    SearchProfileArchived,
    SearchProfileBlocked,
    SearchProfileDegraded,
    SearchProfileDeleted,
    SearchProfilePublished,
)

from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    no_content_response,
    paginated_response,
    publish_event,
)
from shared_utilities.exceptions import ConflictError, ValidationError

logger = Logger(child=True)

#: The binding projection every profile is validated against at publish.
#:
#: One projection per KIND. The name here must match the one Search resolves bindings
#: against, and the history is worth keeping because it ran in BOTH directions: this
#: was ``"asset-search"``, then the unified ``content-search`` projection replaced it
#: and the seed retired the old ``BINDINGPROJECTION#asset-search#000001`` row, and
#: then ``content-search`` was itself split back into three per-kind projections and
#: ``asset-search`` became correct again (now spelled ``asset``, the document kind). Either way round, a stale name means the
#: lookup finds nothing, ``EMPTY_PROJECTION`` makes the gate declare every field
#: unbound, and publishing ANY profile returns ``blocked`` with
#: ``projectionBindingMissing`` per field plus ``noUsableKeywordField``. It reads as a
#: profile-authoring mistake, not as a stale constant, and it cannot fail earlier — an
#: absent projection is a legitimate state for a tenant whose bindings have not been
#: activated yet.
#:
#: Spelled as literals rather than imported: Config must not import the Search domain
#: (the contract between the services is the event payload), and the authoritative
#: definitions live in ``backend/src/search/infra/content_kinds.py``. The two sets are
#: held equal by a test, since a silent drift is exactly what happened here.
#:
#: The publish gate validates against the projection the QUERY PATH will search for this
#: profile, which is the first one its targets name — validating against any other would
#: recreate the original bug in a new form: a profile checked against bindings nobody
#: queries.
_PROJECTION_FOR_TARGET: dict[str, str] = {
    "assets": "asset",
    "segments": "segment",
    "entities": "entity",
}

#: Order the query path resolves targets in, so both sides pick the SAME projection.
_PROJECTION_ORDER: tuple[str, ...] = ("asset", "segment", "entity")


def _projection_for(profile_targets: tuple[str, ...] | list | None) -> str:
    """The projection this profile's searches resolve against.

    Mirrors the query path's rule exactly: the first projection, in
    :data:`_PROJECTION_ORDER`, that any declared target maps to. A profile declaring no
    recognised target falls back to the asset projection, which is also what the query
    path searches — agreeing on a wrong answer is recoverable, disagreeing is not.
    """
    named = {
        _PROJECTION_FOR_TARGET[t] for t in (profile_targets or ()) if t in _PROJECTION_FOR_TARGET
    }
    for projection in _PROJECTION_ORDER:
        if projection in named:
            return projection
    return _PROJECTION_ORDER[0]


# ---------------------------------------------------------------------------
# Wire <-> domain
# ---------------------------------------------------------------------------


def _profile_to_wire(profile: SearchProfile) -> dict:
    """camelCase API shape (business fields stay snake_case internally)."""
    return {
        "profileId": profile.profile_id,
        "revision": profile.revision,
        "status": profile.status.value,
        "display": {
            "name": profile.name,
            "description": profile.description,
            "icon": profile.icon,
            "allowUserSelection": profile.allow_user_selection,
        },
        "availability": {
            "selectionPermission": profile.selection_permission,
            "allowUserDefault": profile.allow_user_default,
        },
        "targets": list(profile.targets),
        # The moment-merge policy. Emitted at the top level beside the targets
        # it governs, because it decides how many ROWS a target produces — not inside
        # `retrievalPolicy`, which is about what matches and how it scores.
        "momentMerge": {
            "enabled": profile.merge_moments,
            "maxSpanSeconds": profile.max_moment_span_seconds,
            "adjacencyScoreEpsilon": profile.moment_adjacency_score_epsilon,
            "adjacencyGapSeconds": profile.moment_adjacency_gap_seconds,
            "semanticGranularity": profile.semantic_granularity.value,
            "maxClipsPerAsset": profile.max_clips_per_asset,
        },
        # Entity behaviour: one block, so the editor's "Entities" section reads
        # and writes exactly what the query path consults.
        "entities": profile.entities.as_dict(),
        "scope": profile.scope.as_dict(),
        "retrievalPolicy": {
            # DERIVED from the channels, emitted read-only so the editor can show it
            # A writable field here would let the wire disagree with the
            # channels, and neither would be obviously wrong.
            "searchMode": profile.search_mode.value,
            #: WRITABLE, unlike ``searchMode`` above, and the distinction is the whole
            #: reason both keys exist: one reports what the channels are, this one
            #: records which of them the operator wants ranking to come from.
            "retrievalMode": profile.retrieval_mode.value,
            #: What the operator STORED, not what will run — the editor has to render
            #: the checkbox they ticked. Whether the toggle actually reaches the search
            #: bar is decided by the executable view and reported by
            #: ``GET /search/capabilities``.
            "showSemanticToggle": profile.show_semantic_toggle,
            #: The switch's initial position, and the FORCED state when the switch is
            #: hidden. Read together with `showSemanticToggle`: hidden-and-on is a
            #: perfectly ordinary configuration, and the pair is what expresses it.
            "semanticDefault": profile.semantic_default,
            "keyword": {
                "syntax": profile.syntax.as_dict(),
                # DERIVED from the lexical channels and read-only, for the same reason
                # `searchMode` above is: a reader asking "is any text searchable at all"
                # should not have to re-implement the flatten, and re-implementing it
                # client-side is what left the settings page dereferencing a key this
                # response never carried.
                #
                # Authoring goes through `channels[].keywordFields`, which is the single
                # authority — a field is bound in exactly one projection, and a flat list
                # cannot say which. Sending this key back is REFUSED by
                # `_profile_from_wire` rather than ignored.
                "fieldBindings": [
                    {
                        "fieldId": b.field_id,
                        "boost": b.boost,
                        "highlight": b.highlight,
                        "required": b.required,
                    }
                    for b in profile.keyword_fields
                ],
            },
        },
        # One channel per index the profile retrieves from. Keyword fields
        # live here because a field is bound in exactly one projection.
        "channels": [
            {
                "channelId": c.channel_id,
                "projection": c.projection,
                "kind": c.kind.value,
                "keywordFields": [
                    {
                        "fieldId": b.field_id,
                        "boost": b.boost,
                        "highlight": b.highlight,
                        "required": b.required,
                    }
                    for b in c.keyword_fields
                ],
                "namespaces": list(c.namespaces),
                "retrieveDepth": c.retrieve_depth,
                "routeAlias": c.route_alias,
                "indexId": c.index_id,
                "embeddingSetId": c.embedding_set_id,
                "modelId": c.model_id,
                "modelVersion": c.model_version,
                "modelProviderId": c.model_provider_id,
                "dimensions": c.dimensions,
                "modalities": list(c.modalities),
                "representationIds": list(c.representation_ids),
                "providerId": c.provider_id,
                # Present only when the channel overrides the profile's grammar (2).
                **({"syntax": c.syntax.as_dict()} if c.syntax is not None else {}),
            }
            for c in profile.channels
        ],
        "scopeFilters": [f.as_dict() for f in profile.scope_filters],
        "fusion": profile.fusion.as_dict(),
        "rerank": profile.rerank.as_dict(),
        "diversity": {"maxRowsPerAsset": profile.max_rows_per_asset},
        "facets": [
            {
                "fieldId": b.field_id,
                "control": b.control,
                "required": b.required,
                **({"label": b.label} if b.label else {}),
            }
            for b in profile.facets
        ],
        "sorts": [
            {
                "fieldId": b.field_id,
                "defaultOrder": b.default_order,
                "required": b.required,
            }
            for b in profile.sorts
        ],
        "inlineCommands": [c.as_dict() for c in profile.inline_commands],
        "rankingRules": [r.as_dict() for r in profile.ranking_rules],
        "suggestFieldIds": list(profile.suggest_field_ids),
        "degradations": [d.as_dict() for d in profile.degradations],
        "isTenantDefault": profile.is_tenant_default,
        # ISO-8601 UTC. The UI formats it in the viewer's locale and timezone —
        # the server must not pre-format, or every client sees the author's zone.
        "updatedAt": profile.updated_at,
    }


#: The operators a policy may name, and the upper bound on its term budgets.
_SYNTAX_OPERATORS = frozenset({"and", "or"})
_MAX_SYNTAX_TERMS = 1024


def _syntax_from_wire(raw: object, *, field: str) -> SyntaxPolicy:
    """Parse and VALIDATE a keyword grammar, for a profile or a channel override.

    Validated here, at the authoring edge, because the grammar reads anything that is not
    exactly ``"or"`` as AND: a typo such as ``"OR "`` would otherwise publish a profile that
    silently answers a different question than its author wrote. The term budgets must be
    positive integers, so a ``0`` cannot quietly drop every term of every query.
    """
    if raw is None:
        return SyntaxPolicy()
    if not isinstance(raw, dict):
        raise ValidationError(f"{field} must be an object")
    operator = raw.get("implicitOperator", "and")
    if operator not in _SYNTAX_OPERATORS:
        raise ValidationError(f"{field}.implicitOperator must be one of: and, or")
    allowed = raw.get("allowedExplicitOperators")
    if allowed is not None and (
        not isinstance(allowed, list) or any(o not in _SYNTAX_OPERATORS for o in allowed)
    ):
        raise ValidationError(f"{field}.allowedExplicitOperators may contain only: and, or")
    for key in ("maxTerms", "maxOrGroups"):
        if key in raw:
            value = _wire_int(raw[key], field=f"{field}.{key}")
            if not 1 <= value <= _MAX_SYNTAX_TERMS:
                raise ValidationError(f"{field}.{key} must be between 1 and {_MAX_SYNTAX_TERMS}")
    for key in (
        "allowQuotedPhrases",
        "allowExplicitOperators",
        "allowNegation",
        "allowParentheses",
        "prefixLastTerm",
    ):
        if key in raw and not isinstance(raw[key], bool):
            raise ValidationError(f"{field}.{key} must be a boolean")
    return SyntaxPolicy.from_dict(raw)


#: Longest facet label an author may set; the filter panel heading is one line.
MAX_FACET_LABEL_LENGTH = 80


def _facet_label(raw: object) -> str | None:
    """A facet's authored label: trimmed text, or ``None`` when absent or blank."""
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise ValidationError("facets[].label must be a string")
    label = raw.strip()
    if len(label) > MAX_FACET_LABEL_LENGTH:
        raise ValidationError(f"facets[].label must be at most {MAX_FACET_LABEL_LENGTH} characters")
    return label or None


def _channels_from_wire(
    body: dict, *, existing: SearchProfile | None = None
) -> tuple[SearchChannel, ...]:
    """Parse ``channels`` from an authoring request.

    An **absent** ``channels`` key on an update means "leave them alone", not "delete
    them". The distinction is load-bearing: this endpoint REPLACES the profile from the
    request body, and the profile editor does not author channels yet, so treating absence
    as an empty list erased every lane the moment anyone pressed Save — leaving a profile
    with no keyword field, which the publish gate then correctly reports as ``blocked``.
    An explicitly sent ``[]`` still clears them, so an author who means to can.

    Rejected at the EDGE rather than at the publish gate, for the reasons the gate cannot
    cover: a missing ``projection`` has nothing safe to default to (a channel is defined
    by the index it reads), and an unknown ``kind`` is a typo whose only other outcome is
    silently retrieving lexically when the author asked for vectors.

    A vector channel must pin its corpus, and for the vector index plane that means
    ``routeAlias``. The route is the stable name: minting a revision and repointing
    the route is the sanctioned way to change an index's geometry, so a channel
    holding an ``indexId`` would keep querying the retired index while every other
    reader followed the cutover.

    ``indexId`` is still accepted, and either satisfies the requirement — it addresses
    one physical index deliberately (a migration comparison), and it is what the
    retired plane's profiles carry. What is refused is a vector channel pinning
    NEITHER: index resolution tie-breaks on ``(not is_default, not is_system,
    created_at)``, so a modality with more than one registered index resolves by
    creation order, and a channel that silently reaches a different index queries
    vectors of a width its query embedding does not match — returning nothing at all
    rather than failing.
    """
    raw_channels = body.get("channels")
    if raw_channels is None:
        return existing.channels if existing is not None else ()
    if not isinstance(raw_channels, list):
        raise ValidationError("channels must be a list of channel objects")

    known_kinds = {k.value for k in ChannelKind}
    channels: list[SearchChannel] = []
    seen: set[str] = set()
    for raw in raw_channels:
        if not isinstance(raw, dict):
            raise ValidationError("each channel must be an object")
        projection = str(raw.get("projection") or "")
        if not projection:
            raise ValidationError("each channel must name a projection")
        kind_raw = raw.get("kind", ChannelKind.LEXICAL.value)
        if kind_raw not in known_kinds:
            raise ValidationError(
                f"Unknown channel kind {kind_raw!r}. Allowed: {sorted(known_kinds)}"
            )
        kind = ChannelKind(kind_raw)
        channel_id = str(raw.get("channelId") or projection)
        if channel_id in seen:
            # Two channels under one id makes `channel_weights` ambiguous and the plan
            # unreadable — a weight would name a channel that is two things.
            raise ValidationError(f"duplicate channelId {channel_id!r}")
        seen.add(channel_id)
        if kind is ChannelKind.VECTOR and not (raw.get("routeAlias") or raw.get("indexId")):
            raise ValidationError(
                f"vector channel {channel_id!r} must pin routeAlias (preferred) or "
                "indexId: resolving an index from a modality picks by creation order, "
                "and the wrong index returns nothing rather than failing"
            )
        if kind is ChannelKind.PROVIDER and not raw.get("providerId"):
            raise ValidationError(
                f"provider channel {channel_id!r} must name providerId: the tenant's "
                "search provider is what the channel retrieves through"
            )
        channels.append(
            SearchChannel(
                channel_id=channel_id,
                projection=projection,
                kind=kind,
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
                retrieve_depth=(
                    _wire_int(raw["retrieveDepth"], field=f"channels[{channel_id!r}].retrieveDepth")
                    if raw.get("retrieveDepth") is not None
                    else 100
                ),
                route_alias=raw.get("routeAlias"),
                index_id=raw.get("indexId"),
                embedding_set_id=raw.get("embeddingSetId"),
                model_id=raw.get("modelId"),
                model_version=raw.get("modelVersion"),
                model_provider_id=raw.get("modelProviderId"),
                dimensions=(
                    _wire_int(raw["dimensions"], field=f"channels[{channel_id!r}].dimensions")
                    if raw.get("dimensions") is not None
                    else None
                ),
                modalities=tuple(str(m) for m in (raw.get("modalities") or []) if m),
                representation_ids=tuple(str(r) for r in (raw.get("representationIds") or []) if r),
                provider_id=(str(raw["providerId"]) if raw.get("providerId") else None),
                # The channel's own grammar (2), validated like the profile's.
                syntax=(
                    _syntax_from_wire(raw["syntax"], field=f"channels[{channel_id!r}].syntax")
                    if raw.get("syntax") is not None
                    else None
                ),
            )
        )
    return tuple(channels)


def _wire_int(value: object, *, field: str) -> int:
    """An integer off the wire, or a ValidationError naming the field.

    `bool` is rejected explicitly because it is an `int` in Python, so `true` would pass
    every type check and arrive as `1` — a depth of one row, reported as configured.

    Shared by the channel and fusion blocks. They had separate implementations and only one
    of them guarded: a malformed channel integer escaped as a `ValueError` and surfaced as a
    500 for what is plainly a client mistake.
    """
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValidationError(f"{field} must be an integer")
    try:
        return int(value)
    except ValueError as exc:
        raise ValidationError(f"{field} must be an integer") from exc


def _rerank_from_wire(raw: object, *, existing: SearchProfile | None = None) -> RerankSettings:
    """Parse ``rerank`` — the cross-encoder pass over the fused rows.

    Absent on an update means UNCHANGED, on the same reasoning as `fusion`: the editor has
    no rerank controls yet, so absence-as-defaults would silently switch the stage off on the
    next Save. That direction is quieter than the fusion case and therefore worse — a profile
    that stopped reranking returns plausible rows in a slightly different order, with nothing
    in the response to say a stage disappeared.

    An explicit ``null`` still RESETS, which is how a caller clears the block deliberately.

    Shape here, RANGE at the publish gate. `depth: 0` and a depth past `fusion.depth` are
    policy decisions that need the gate's explanation of what they would do to the ordering;
    `depth: "deep"` is a typo the author can fix from the 400.
    """
    if raw is None:
        return existing.rerank if existing is not None else RerankSettings()
    if not isinstance(raw, dict):
        raise ValidationError("rerank must be an object")

    model_ref = raw.get("modelRef")
    if model_ref is not None and not isinstance(model_ref, str):
        raise ValidationError("rerank.modelRef must be a string model reference")
    if isinstance(model_ref, str) and not model_ref.strip():
        # An empty string is not a model and not an absence — it is a field the author
        # emptied, which means "no model". Storing "" would make `is_executable` true for a
        # reference the Models Service cannot resolve.
        model_ref = None

    enabled = raw.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValidationError("rerank.enabled must be a boolean")

    return RerankSettings(
        enabled=enabled,
        model_ref=model_ref.strip() if isinstance(model_ref, str) else None,
        depth=(
            _wire_int(raw["depth"], field="rerank.depth")
            if raw.get("depth") is not None
            else DEFAULT_RERANK_DEPTH
        ),
        timeout_ms=(
            _wire_int(raw["timeoutMs"], field="rerank.timeoutMs")
            if raw.get("timeoutMs") is not None
            else DEFAULT_RERANK_TIMEOUT_MS
        ),
    )


def _scope_filters_from_wire(
    raw: object, *, existing: SearchProfile | None = None
) -> tuple[ScopeFilter, ...]:
    """Parse ``scopeFilters`` — the profile's own, user-immutable scope.

    Absent on an update means unchanged, for the same reason ``channels`` does: the editor
    does not author scope filters yet, and this endpoint replaces the profile wholesale, so
    absence-as-empty would silently WIDEN a profile from its declared slice to its whole
    lane. An explicit ``[]`` still clears them.

    Shape is checked here; whether each field is BOUND for ``FILTER`` is the publish
    gate's job, because that needs the activated binding projection. Both matter: a
    malformed filter is a 400 the author can fix, while an unbound one publishes a
    profile whose scope silently widens to its whole lane.
    """
    if raw is None:
        return existing.scope_filters if existing is not None else ()
    if not isinstance(raw, list):
        raise ValidationError("scopeFilters must be a list of filter objects")
    filters: list[ScopeFilter] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValidationError("each scope filter must be an object")
        field_id = str(entry.get("fieldId") or "")
        operator = str(entry.get("operator") or "")
        if not field_id or not operator:
            raise ValidationError("each scope filter needs a fieldId and an operator")
        filters.append(
            ScopeFilter(
                filter_id=str(entry.get("filterId") or f"sf-{field_id}"),
                field_id=field_id,
                operator=operator,
                value=entry.get("value"),
            )
        )
    return tuple(filters)


def _fusion_from_wire(raw: object, *, existing: SearchProfile | None = None) -> FusionSettings:
    """Parse ``fusion`` — how this profile's channels combine.

    Absent on an update means unchanged. The editor has no fusion controls yet — added
    deliberately only once fusion actually runs, because an input that changes nothing is
    a lie to the operator — so absence-as-defaults would reset every tuned profile on the
    next Save, and relevance has no visible ground truth to notice it by.

    Shape and vocabulary are checked here; RANGE is left to the publish gate. Same split
    the merge span uses, and for the same reason: a bad type or an unknown enum value is
    the author's typo and they can fix it from the 400, whereas ``rrfK: 0`` is a policy
    decision that needs the gate's explanation of what it would do to the ordering.

    An unknown ``strategy`` is a 400 rather than a silent fall back to ``rrf``. Falling
    back would run a different fusion from the one named in the document, which is the
    one outcome an operator cannot detect: the results are plausible either way.
    """
    if raw is None:
        return existing.fusion if existing is not None else FusionSettings()
    if not isinstance(raw, dict):
        raise ValidationError("fusion must be an object")

    def _enum(cls, key: str, default):
        value = raw.get(key)
        if value is None:
            return default
        allowed = {member.value for member in cls}
        if value not in allowed:
            raise ValidationError(f"fusion.{key} must be one of {sorted(allowed)}")
        return cls(value)

    def _int(key: str, default: int) -> int:
        value = raw.get(key)
        if value is None:
            return default
        return _wire_int(value, field=f"fusion.{key}")

    raw_weights = raw.get("channelWeights")
    if raw_weights is not None and not isinstance(raw_weights, dict):
        raise ValidationError("fusion.channelWeights must be an object keyed by channelId")
    weights: dict[str, float] = {}
    for channel_id, weight in (raw_weights or {}).items():
        if isinstance(weight, bool) or not isinstance(weight, int | float | str):
            raise ValidationError(f"fusion.channelWeights[{channel_id!r}] must be a number")
        try:
            weights[str(channel_id)] = float(weight)
        except ValueError as exc:
            raise ValidationError(
                f"fusion.channelWeights[{channel_id!r}] must be a number"
            ) from exc

    return FusionSettings(
        strategy=_enum(FusionStrategy, "strategy", FusionStrategy.RRF),
        rrf_k=_int("rrfK", DEFAULT_RRF_K),
        normalization=_enum(Normalization, "normalization", Normalization.THEORETICAL_MIN_MAX),
        combination=_enum(Combination, "combination", Combination.ARITHMETIC),
        channel_weights=weights,
        depth=_int("depth", DEFAULT_FUSION_DEPTH),
        routing_mode=_enum(RoutingMode, "routingMode", RoutingMode.REPLACE),
    )


def _max_rows_per_asset_from_wire(raw: object, *, existing: SearchProfile | None = None) -> int:
    """Parse ``diversity.maxRowsPerAsset``.

    Absent on an update means unchanged, like every other block the editor does not author
    yet. Shape is a 400 here; RANGE is the publish gate's, which is what explains that a
    cap of 0 returns nothing while reporting a working policy.
    """
    if raw is None:
        return existing.max_rows_per_asset if existing is not None else DEFAULT_MAX_ROWS_PER_ASSET
    if not isinstance(raw, dict):
        raise ValidationError("diversity must be an object")
    value = raw.get("maxRowsPerAsset")
    if value is None:
        return existing.max_rows_per_asset if existing is not None else DEFAULT_MAX_ROWS_PER_ASSET
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValidationError("diversity.maxRowsPerAsset must be an integer")
    try:
        return int(value)
    except ValueError as exc:
        raise ValidationError("diversity.maxRowsPerAsset must be an integer") from exc


def _merge_float_from_wire(raw: object, field: str, default: float) -> float:
    """Parse one numeric ``momentMerge`` setting, defaulting when it is absent.

    Malformed input is a 400 here; a value that is out of range is left to the publish
    gate, which explains WHY it is wrong. Same split as the kind weights: a type error is
    the author's typo, a range error is a policy decision they must see spelled out.

    Absence and 0 are distinguished deliberately. ``adjacencyScoreEpsilon: 0`` means
    "switch adjacency merging off", so it must survive the parse — a truthiness check here
    would turn an explicit disable into the default and quietly re-enable the feature.

    NON-FINITE VALUES ARE MALFORMED, NOT OUT OF RANGE, and they have to be refused HERE
    because the publish gate structurally cannot catch them: every range check is a ``<``
    or ``>`` comparison, and both are ``False`` for ``NaN``. A ``NaN`` therefore passed the
    floor, passed the ceiling, and was stored — ``str(nan)`` round-trips through DynamoDB
    as ``'nan'`` and reads back as ``NaN`` — after which:

    - ``maxSpanSeconds`` and ``adjacencyGapSeconds`` reach ``int(value * 1000)`` in
      ``_merge_temporally``, which raises ``ValueError: cannot convert float NaN to
      integer``. Every search on that profile 500s, indefinitely, from a stored config
      value with nothing in the message naming the field.
    - ``adjacencyScoreEpsilon`` silently disables adjacency merging, because
      ``x <= NaN`` is ``False`` — precisely the "reports itself enabled and joins nothing"
      failure the gate's own wording says it exists to prevent.
    - all three are echoed into ``searchPlan.merge``, and bare ``NaN`` is not valid JSON,
      so a strict client cannot parse the response at all.

    ``Infinity`` and ``-Infinity`` are already caught by the ceiling and floor
    respectively, but they are refused here too: an infinite span is a typo, not a policy
    someone should have to read a degradation to understand. Note that
    ``json.loads`` admits all three literals by default, so this is reachable from an
    ordinary request body and not only from a hand-built float.
    """
    if raw is None:
        return default
    if isinstance(raw, bool) or not isinstance(raw, int | float | str):
        raise ValidationError(f"momentMerge.{field} must be a number")
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValidationError(f"momentMerge.{field} must be a number") from exc
    if not math.isfinite(value):
        raise ValidationError(f"momentMerge.{field} must be a finite number")
    return value


def _span_from_wire(raw: object) -> float:
    """Parse ``momentMerge.maxSpanSeconds``, defaulting when it is absent."""
    return _merge_float_from_wire(raw, "maxSpanSeconds", DEFAULT_MAX_MOMENT_SPAN_SECONDS)


def _max_clips_from_wire(raw: object) -> int:
    """Parse ``momentMerge.maxClipsPerAsset``, defaulting when it is absent.

    An INT, so a fractional value is rejected here rather than silently truncated: a
    clip budget of 7.5 is a typo, and rounding it would honour a number the author never
    wrote. Out of range stays a publish-gate concern, as with every other merge setting.
    """
    if raw is None:
        return DEFAULT_MAX_CLIPS_PER_ASSET
    if isinstance(raw, bool) or not isinstance(raw, int | float | str):
        raise ValidationError("momentMerge.maxClipsPerAsset must be an integer")
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValidationError("momentMerge.maxClipsPerAsset must be an integer") from exc
    # FINITE BEFORE int(), matching `_merge_float_from_wire`. Both `int(nan)` and
    # `int(inf)` raise — `ValueError` and `OverflowError` respectively — and neither is
    # caught above, so `"NaN"` or `"Infinity"` on the wire escaped as a 500 instead of the
    # 400 every other malformed value in this parser produces.
    if not math.isfinite(value):
        raise ValidationError("momentMerge.maxClipsPerAsset must be a finite number")
    if value != int(value):
        raise ValidationError("momentMerge.maxClipsPerAsset must be a whole number of clips")
    return int(value)


def _show_semantic_toggle_from_wire(raw: object, *, existing: SearchProfile | None = None) -> bool:
    """Parse ``retrievalPolicy.showSemanticToggle``.

    An OMITTED key means unchanged, like ``semanticDefault`` beside it. It used to default
    to False, so any PUT that did not restate the policy — an API client updating only the
    channels or the scope — silently hid the Semantic toggle and the profile stopped
    running semantic retrieval (seen on a test deployment).
    """
    if raw is None:
        return existing.show_semantic_toggle if existing is not None else False
    if not isinstance(raw, bool):
        raise ValidationError("retrievalPolicy.showSemanticToggle must be a boolean")
    return raw


def _semantic_default_from_wire(raw: object, *, existing: SearchProfile | None = None) -> bool:
    """Parse ``retrievalPolicy.semanticDefault``.

    An OMITTED key means unchanged: a PUT that carries no value must not silently move a
    profile that runs semantic-always-on back to keyword-only.
    """
    if raw is None:
        return existing.semantic_default if existing is not None else False
    if not isinstance(raw, bool):
        raise ValidationError("retrievalPolicy.semanticDefault must be a boolean")
    return raw


def _entities_from_wire(raw: object, *, existing: SearchProfile | None = None) -> EntitySettings:
    """Parse the ``entities`` block — entity FILTER behaviour only (3).

    An OMITTED block means unchanged, so a PUT that never mentions entities cannot reset a
    profile's entity filtering. Every key inside is optional too, defaulting to the existing
    value. Scope moved to ``scope``; the retired keys are REFUSED by name rather than ignored,
    so a caller still sending them learns where the setting went instead of watching it do
    nothing.
    """
    base = existing.entities if existing is not None else EntitySettings()
    if raw is None:
        return base
    if not isinstance(raw, dict):
        raise ValidationError("entities must be an object")
    retired = sorted(k for k in ("enabled", "defaultLens", "lensSelectable") if k in raw)
    if retired:
        raise ValidationError(
            f"entities.{retired[0]} was removed: use scope.defaultScope and "
            "scope.userSelectable; entity availability is derived from the channels"
        )
    if "filterAssetsByEntity" in raw:
        raise ValidationError(
            "entities.filterAssetsByEntity was removed: use entities.assetCombination "
            "('and' narrows media to the selected entities, 'none' leaves media untouched)"
        )
    scopes_raw = raw.get("scopeTypes", list(base.scope_types))
    if not isinstance(scopes_raw, list) or not all(isinstance(t, str) and t for t in scopes_raw):
        raise ValidationError("entities.scopeTypes must be a list of non-empty strings")
    combination = raw.get("assetCombination", base.asset_combination)
    if combination not in ASSET_COMBINATIONS:
        raise ValidationError(
            f"entities.assetCombination must be one of {list(ASSET_COMBINATIONS)}"
        )
    depth = raw.get("linkDepth", base.link_depth)
    if depth not in LINK_DEPTHS:
        raise ValidationError(f"entities.linkDepth must be one of {list(LINK_DEPTHS)}")
    return EntitySettings(
        scope_types=tuple(dict.fromkeys(scopes_raw)),
        asset_combination=combination,
        link_depth=depth,
    )


def _scope_from_wire(raw: object, *, existing: SearchProfile | None = None) -> ScopePolicy:
    """Parse the ``scope`` block (3), strictly.

    Omitted means unchanged, like every other policy block here. Whether the chosen default
    is SERVABLE is the publish gate's question (``defaultScopeUnavailable``), because it
    depends on the channels; this only rejects values that are not a scope at all.
    """
    base = existing.scope if existing is not None else ScopePolicy()
    if raw is None:
        return base
    if not isinstance(raw, dict):
        raise ValidationError("scope must be an object")
    default_raw = raw.get("defaultScope", base.default_scope.value)
    try:
        default = SearchScope(str(default_raw))
    except ValueError as exc:
        allowed = ", ".join(m.value for m in SearchScope)
        raise ValidationError(f"scope.defaultScope must be one of: {allowed}") from exc
    if "userSelectable" in raw and not isinstance(raw["userSelectable"], bool):
        raise ValidationError("scope.userSelectable must be a boolean")
    return ScopePolicy(
        default_scope=default,
        user_selectable=bool(raw.get("userSelectable", base.user_selectable)),
    )


def _retrieval_mode_from_wire(
    raw: object, *, existing: SearchProfile | None = None
) -> RetrievalMode:
    """Parse ``retrievalPolicy.retrievalMode``.

    An OMITTED key means unchanged, which is why ``existing`` is consulted before the
    default: a PUT that carries no ``retrievalPolicy`` block must not quietly move a
    provider-backed profile back onto its other channels.
    """
    if raw is None:
        return existing.retrieval_mode if existing is not None else RetrievalMode.CHANNELS
    if not isinstance(raw, str):
        raise ValidationError("retrievalPolicy.retrievalMode must be a string")
    try:
        return RetrievalMode(raw)
    except ValueError as exc:
        allowed = ", ".join(sorted(m.value for m in RetrievalMode))
        raise ValidationError(f"retrievalPolicy.retrievalMode must be one of: {allowed}") from exc


def _granularity_from_wire(raw: object) -> SemanticGranularity:
    """Parse ``momentMerge.semanticGranularity``.

    An unknown value is a 400 rather than a silent default: the two values produce
    visibly different result sets, so accepting a typo would hand back a profile that
    does not do what the author wrote.
    """
    if raw is None:
        return SemanticGranularity.SEGMENT
    if not isinstance(raw, str):
        raise ValidationError("momentMerge.semanticGranularity must be a string")
    try:
        return SemanticGranularity(raw)
    except ValueError as exc:
        allowed = ", ".join(sorted(g.value for g in SemanticGranularity))
        raise ValidationError(f"momentMerge.semanticGranularity must be one of: {allowed}") from exc


def _profile_from_wire(
    body: dict,
    *,
    tenant_id: str,
    profile_id: str,
    revision: int,
    existing: SearchProfile | None = None,
) -> SearchProfile:
    """Build a domain profile from a request body.

    An unknown search mode is rejected here rather than stored and then blocked at
    publish, so the author gets the error at the point of the mistake.

    ``existing`` is the stored profile on an UPDATE, and it is what lets a block the
    request omits mean "unchanged" instead of "cleared". This endpoint replaces the
    profile wholesale, so every field the editor does not yet author has to survive the
    replace some other way — and carrying forward the value that is already stored and
    already validated is the only option that neither guesses nor destroys.
    """
    display = body.get("display") or {}
    availability = body.get("availability") or {}
    policy = body.get("retrievalPolicy") or {}
    keyword = policy.get("keyword") or {}
    syntax_raw = keyword.get("syntax") or {}
    merge = body.get("momentMerge") or {}

    # `searchMode` is NOT read from the body. It is derived from the channels
    # and accepting it would create a second authority for one fact. A
    # client that still sends it is told, rather than having the value silently ignored —
    # an ignored setting reads as a setting that did nothing.
    if "searchMode" in policy:
        raise ValidationError(
            "searchMode is derived from the declared channels and cannot be set. "
            "Declare a vector channel for hybrid or embedding retrieval."
        )

    # Same rule, same reason, for the keyword field bindings. They are emitted as a
    # DERIVED flattening of `channels[].keywordFields` so a reader can ask "is any text
    # searchable" in one hop; they are not an input. Accepting them here would create a
    # second authority for a fact that has to name a projection, because a field is bound
    # in exactly one — and a flat list cannot say which channel a boost belongs to.
    #
    # This is refused rather than dropped because dropping it is precisely how the
    # settings editor's "Searchable fields" picker became a control that silently did
    # nothing: the selection was sent here, discarded, and the profile then published as
    # `blocked` for having no keyword field.
    if "fieldBindings" in keyword:
        raise ValidationError(
            "retrievalPolicy.keyword.fieldBindings is derived from the declared channels "
            "and cannot be set. Send the bindings on the channel that holds them, as "
            "channels[].keywordFields."
        )

    name = display.get("name") or body.get("name")
    if not name:
        raise ValidationError("display.name is required")

    syntax = _syntax_from_wire(syntax_raw, field="syntax")

    return SearchProfile(
        profile_id=profile_id,
        tenant_id=tenant_id,
        name=name,
        revision=revision,
        status=ProfileStatus.DRAFT,
        description=display.get("description", "") or "",
        icon=display.get("icon"),
        allow_user_selection=bool(display.get("allowUserSelection", True)),
        selection_permission=availability.get("selectionPermission"),
        allow_user_default=bool(availability.get("allowUserDefault", True)),
        targets=tuple(body.get("targets") or ("assets",)),
        merge_moments=bool(merge.get("enabled", True)),
        max_moment_span_seconds=_span_from_wire(merge.get("maxSpanSeconds")),
        moment_adjacency_score_epsilon=_merge_float_from_wire(
            merge.get("adjacencyScoreEpsilon"),
            "adjacencyScoreEpsilon",
            DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON,
        ),
        moment_adjacency_gap_seconds=_merge_float_from_wire(
            merge.get("adjacencyGapSeconds"),
            "adjacencyGapSeconds",
            DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS,
        ),
        semantic_granularity=_granularity_from_wire(merge.get("semanticGranularity")),
        retrieval_mode=_retrieval_mode_from_wire(policy.get("retrievalMode"), existing=existing),
        entities=_entities_from_wire(body.get("entities"), existing=existing),
        scope=_scope_from_wire(body.get("scope"), existing=existing),
        max_clips_per_asset=_max_clips_from_wire(merge.get("maxClipsPerAsset")),
        # Stored as sent, even with no vector channel. Silently coercing it to False
        # would lose the operator's intent the moment they add one, and the publish gate
        # names the mismatch instead.
        show_semantic_toggle=_show_semantic_toggle_from_wire(
            policy.get("showSemanticToggle"), existing=existing
        ),
        semantic_default=_semantic_default_from_wire(
            policy.get("semanticDefault"), existing=existing
        ),
        syntax=syntax,
        # `existing` is what makes an OMITTED block mean "unchanged" rather than
        # "deleted". This endpoint replaces the profile from the body, and the editor does
        # not author channels, scope filters or fusion yet — so without it, one Save
        # erases every retrieval lane, widens the profile to its whole lane, and resets
        # its fusion tuning, none of which is visible on screen.
        channels=_channels_from_wire(body, existing=existing),
        scope_filters=_scope_filters_from_wire(body.get("scopeFilters"), existing=existing),
        fusion=_fusion_from_wire(body.get("fusion"), existing=existing),
        rerank=_rerank_from_wire(body.get("rerank"), existing=existing),
        max_rows_per_asset=_max_rows_per_asset_from_wire(body.get("diversity"), existing=existing),
        facets=tuple(
            FacetBinding(
                field_id=b["fieldId"],
                control=b.get("control", "multiselect"),
                required=bool(b.get("required", False)),
                label=_facet_label(b.get("label")),
            )
            for b in body.get("facets") or []
        ),
        sorts=tuple(
            SortBinding(
                field_id=b["fieldId"],
                default_order=b.get("defaultOrder", "desc"),
                required=bool(b.get("required", False)),
            )
            for b in body.get("sorts") or []
        ),
        inline_commands=tuple(
            InlineCommand(
                command_id=c["commandId"],
                label=c.get("label", ""),
                field_ids=tuple(c.get("fieldIds") or ()),
                # Read off the wire like every other attribute. `_profile_to_wire`
                # emits it and the store round-trips it, so leaving it out meant an
                # editor save replaced the author's kind with the default — the same
                # omission the Search-side projection had.
                kind=c.get("kind", "searchFilter"),
                description=c.get("description", "") or "",
                aliases=tuple(c.get("aliases") or ()),
                icon=c.get("icon"),
                priority=int(c.get("priority", 100)),
            )
            for c in body.get("inlineCommands") or []
        ),
        ranking_rules=tuple(
            RankingRule(
                rule_id=r.get("ruleId") or f"rule-{uuid.uuid4().hex[:8]}",
                field_id=(r.get("when") or {}).get("fieldId", ""),
                operator=(r.get("when") or {}).get("operator", "equals"),
                value=(r.get("when") or {}).get("value"),
                boost=float(r.get("boost", 1.0)),
                kind=r.get("kind", "documentBoost"),
            )
            for r in body.get("rankingRules") or []
        ),
        suggest_field_ids=tuple(body.get("suggestFieldIds") or ()),
    )


def _bindings_for(tenant_id: str, targets: object = None):
    """Every projection's activated bindings, as the set the gate validates against.

    ALL of them, not the one a profile's targets "resolve to". A field is bound in exactly
    one projection, so validating a blended profile against a single projection reports
    every other channel's fields as unbound — and `executable_view` then trims them, empties
    those channels, and refuses a profile that is entirely healthy. Loading the set makes
    each channel answerable against the index it actually reads.

    ``targets`` is accepted and ignored, kept so the signature does not churn at call sites
    that still pass it. Which projections matter is decided by the profile's CHANNELS now,
    and the set covers all of them.
    """
    from domain.search_binding import BindingSet

    loaded = {}
    for projection in _PROJECTION_ORDER:
        bindings = profile_store.latest_binding_projection(tenant_id, projection)
        if bindings is not None:
            loaded[projection] = bindings
    return BindingSet(loaded)


def _capabilities_for(tenant_id: str) -> dict[str, dict]:
    """Schema's declared capability CEILING, keyed by minted field id.

    A profile may narrow what Schema declares but never elevate it, so the publish
    gate needs the ceiling as well as the physical bindings. Without this the
    capability half of the gate is inert: a profile could bind a field Schema never
    marked searchable and still publish clean.

    Read from the binding projection's own record rather than by calling the Schema
    service: a cross-domain call on the publish path would couple Config's
    availability to Schema's, and the capability facts a profile needs are already
    projected alongside the bindings. A field with no recorded capability is
    treated as UNCONSTRAINED rather than forbidden — the intrinsic asset columns
    (assetType/status/format/createdAt) are index-native, not schema-authored, so
    they have no Schema entry to consult and must not be blocked by its absence.
    """
    bindings = _bindings_for(tenant_id)
    capabilities: dict[str, dict] = {}
    # Every projection, not one. `_bindings_for` returns a `BindingSet` keyed by
    # projection. `BindingSet` has no `.bindings`; use `all_bindings()`, the one place that
    # flattens projections. A field is bound in exactly one projection, so the union across projections is
    # the field's capability, which is the same question `resolve_any` answers for facets
    # and sorts.
    for field_id, binding in bindings.all_bindings().items():
        ops = binding.operation_fields
        capabilities[field_id] = {
            # Derived from what the projection can actually serve. This is the
            # honest ceiling: a field bound for facet IS facet-capable.
            "keyword_eligible": "fullText" if Operation.KEYWORD in ops else "none",
            "facet_eligible": Operation.FACET in ops,
            "sortable": Operation.SORT in ops,
            "value_suggest_eligible": Operation.SUGGEST in ops,
            "inline_filter_eligible": Operation.FILTER in ops,
        }
    return capabilities


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/config/settings/search/fields")
@tracer.capture_method
def list_bindable_fields():
    """Every field an author MAY bind — the projection's full activated catalog.

    This is the editor's source of options, and it is deliberately NOT the
    per-profile coverage report. Coverage answers "how are THIS profile's fields
    resolving"; it enumerates the profile's own field ids, so sourcing a picker
    from it is circular: a brand-new profile has no fields and would offer an
    empty picker, and an existing profile could only ever re-pick what it already
    had. Neither lets an author reach a field the projection supports but the
    profile has not bound yet.

    Each entry carries the operations the field can actually serve, so the editor
    can scope each picker by capability and the form cannot express a profile the
    publish gate would reject.
    """
    ctx = get_current_context()
    bindings = _bindings_for(ctx.tenant_id)

    from domain.search_binding import Operation
    from infra import schema_gateway

    # Schema's DECLARED fields, resolved cross-domain at config time. This is the
    # authoring superset: the projection binds only what a revision activated (6
    # fields on a fresh tenant) while Schema declares far more (33), and an author
    # must be able to reach a declared field that is not yet bound.
    declared, schema_available = schema_gateway.declared_fields(ctx.tenant_id)
    declared_by_id = {d["fieldId"]: d for d in declared}

    # field id -> owning projection. `all_bindings()` below flattens the BindingSet and
    # drops the projection key, which is fine for eligibility but loses the one fact an
    # author needs to bind a keyword field to a channel. A field is bound in exactly one
    # projection, so this map is unambiguous; sorted for a deterministic winner if a
    # future projection ever double-binds one.
    projection_of: dict[str, str] = {
        field_id: projection
        for projection in sorted(bindings.by_projection)
        for field_id in bindings.by_projection[projection].bindings
    }

    def _entry(field_id: str, binding, declared_field: dict | None) -> dict:
        """One catalog row, merging the declared ceiling with binding state."""
        ops = binding.operation_fields if binding else {}
        # Eligibility is the INTERSECTION of what Schema declares and what the
        # projection can serve. A field Schema marks facetable but no revision
        # bound cannot aggregate yet, so offering it as immediately usable would
        # reproduce the empty-facet failure this feature exists to remove — it is
        # offered, but marked unbound so the UI can say why.
        if declared_field:
            declared_keyword = declared_field.get("keywordEligible", "none") != "none"
            declared_facet = declared_field.get("facetEligible", False)
            declared_sort = declared_field.get("sortable", False)
            declared_suggest = declared_field.get("suggestEligible", False)
            declared_filter = declared_field.get("filterEligible", False)
        else:
            # Index-native columns (assetType/status/format/createdAt) have no
            # Schema entry, so for THEM the binding is the authority — the ceiling
            # is exactly what the projection bound.
            #
            # Defaulting these to all-true instead put `Asset Type` and `Format`
            # in the KEYWORD picker, because visibility follows the declared
            # ceiling. Both are bare keywords with no keyword binding, so an author
            # could have selected a searchable field that can never match text.
            declared_keyword = Operation.KEYWORD in ops
            declared_facet = Operation.FACET in ops
            declared_sort = Operation.SORT in ops
            declared_suggest = Operation.SUGGEST in ops
            declared_filter = Operation.FILTER in ops

        return {
            "fieldId": field_id,
            # Which projection binds this field, or null when only Schema declares it.
            #
            # Load-bearing for authoring, not decoration: keyword bindings live on the
            # CHANNEL that reads the projection holding the field, so an editor writing a
            # selection back has to know the owner. The alternative available to a client
            # is sniffing the field-id prefix, which is the hardcoded-physical-name
            # coupling this catalog exists to remove.
            "projection": projection_of.get(field_id),
            # Prefer the binding's label (it reflects the projection actually in
            # use), then Schema's display name, then the raw id.
            "displayName": (
                (binding.logical_name if binding else None)
                or (declared_field or {}).get("displayName")
                or field_id
            ),
            "mappingType": binding.mapping_type if binding else None,
            "sortMappingType": binding.sort_mapping_type if binding else None,
            "sourcePath": binding.source_path if binding else None,
            "fieldType": (declared_field or {}).get("fieldType"),
            "schemaId": (declared_field or {}).get("schemaId"),
            # Whether a projection revision has activated this field. An unbound
            # field is selectable but cannot serve a clause yet.
            "bound": bool(ops),
            "declaredBySchema": declared_field is not None,
            # The operations this field may be bound for. Per-operation because one
            # logical field resolves to DIFFERENT physical fields per operation
            # (`title` for keyword, `title.keyword` for sort) — exactly what a
            # single "searchable" boolean would hide.
            "operations": sorted(op.value for op in ops),
            "physicalFields": {
                op.value: physical
                for op, physical in sorted(ops.items(), key=lambda kv: kv[0].value)
            },
            "keywordEligible": declared_keyword and Operation.KEYWORD in ops,
            "facetEligible": declared_facet and Operation.FACET in ops,
            "sortable": declared_sort and Operation.SORT in ops,
            "suggestEligible": declared_suggest and Operation.SUGGEST in ops,
            "filterEligible": declared_filter and Operation.FILTER in ops,
            # What Schema permits regardless of binding state, so the UI can show
            # "declared facetable, not bound in revision N" rather than hiding it.
            "declaredCeiling": {
                "keyword": declared_keyword,
                "facet": declared_facet,
                "sort": declared_sort,
                "suggest": declared_suggest,
                "filter": declared_filter,
            },
        }

    # Flattened across EVERY projection: `_bindings_for` returns a `BindingSet` keyed by
    # projection, and a logical field is bound in exactly one of them. Reading `.bindings`
    # off the set raised `AttributeError`, so this route 500'd on every call.
    # `all_bindings()` states that merge rule once instead of at each of the four call
    # sites that got it wrong independently.
    flat = bindings.all_bindings()
    fields = [
        _entry(field_id, binding, declared_by_id.get(field_id))
        for field_id, binding in sorted(flat.items())
    ]
    # Declared-but-unbound fields, so an author can see everything Schema offers.
    bound_ids = set(flat)
    fields.extend(
        _entry(d["fieldId"], None, d)
        for d in sorted(declared, key=lambda x: x["fieldId"])
        if d["fieldId"] not in bound_ids
    )

    # `search` narrows the catalog to fields whose id or label contains the text, case
    # insensitively. Applied after the merge so a bound field matches on the label the
    # picker shows, which can differ from Schema's display name.
    search = (app.current_event.get_query_string_value("search") or "").strip().casefold()
    if search:
        fields = [
            f
            for f in fields
            if search in f["fieldId"].casefold() or search in str(f["displayName"]).casefold()
        ]

    return json_response(
        {
            # EVERY projection validated against, not one. `_bindings_for` returns a
            # BindingSet now, and reading `.projection` off it was an AttributeError — a
            # 500 on three routes that no test covered. Reporting a single id would be
            # wrong even if it worked: whichever sorted first would be named for a
            # failure in another lane.
            "projections": bindings.as_wire(),
            # False when Schema did not answer: the catalog then holds bound fields
            # only, and the UI must say so rather than presenting a short list as
            # complete.
            "schemaAvailable": schema_available,
            "fields": fields,
        }
    )


@app.get("/config/settings/search/vector-indexes")
@tracer.capture_method
def list_authoring_vector_indexes():
    """The vector indexes a Semantic channel may read — the channel picker's options.

    Gated like the field catalog (``search:read``), not on ``platform.indexes:read``: that
    permission is platform-plane and a tenant admin never holds it, which left only
    platform admins able to add a semantic channel. The projection carries what a channel
    is built from and nothing an operator-only view exposes.

    503 when the Indexes Service cannot be read, so the editor can tell "unavailable"
    from "this tenant has no vector indexes".
    """
    from infra.indexes_gateway import IndexesUnavailable, authoring_vector_indexes

    ctx = get_current_context()
    try:
        items = authoring_vector_indexes(ctx.tenant_id)
    except IndexesUnavailable as exc:
        logger.warning("Vector index listing unavailable", extra={"error": str(exc)})
        return error_response(
            503, "VECTOR_INDEXES_UNAVAILABLE", "Vector indexes could not be loaded right now."
        )
    return json_response({"items": items})


@app.get("/config/settings/search/profiles")
@tracer.capture_method
def list_search_profiles():
    """Every profile for the tenant — the ADMIN view, unfiltered by permission."""
    ctx = get_current_context()
    status = app.current_event.get_query_string_value(name="status", default_value=None)
    profiles = profile_store.list_profiles(ctx.tenant_id, status=status)
    default_id = profile_store.get_default_profile_id(ctx.tenant_id)
    items = []
    for p in profiles:
        wire = _profile_to_wire(p)
        wire["isTenantDefault"] = p.profile_id == default_id
        items.append(wire)
    return paginated_response(items=items, next_cursor=None, has_more=False, page_size=len(items))


@app.post("/config/settings/search/profiles")
@tracer.capture_method
def create_search_profile():
    """Author a new profile. Always lands in ``draft`` — publishing is explicit."""
    ctx = get_current_context()
    body = app.current_event.json_body or {}
    profile_id = body.get("profileId") or f"sp-{uuid.uuid4().hex[:12]}"
    profile = _profile_from_wire(body, tenant_id=ctx.tenant_id, profile_id=profile_id, revision=1)
    profile_store.put_profile(profile)
    return json_response(_profile_to_wire(profile), status_code=201)


@app.get("/config/settings/search/profiles/<profile_id>")
@tracer.capture_method
def get_search_profile(profile_id: str):
    ctx = get_current_context()
    profile = profile_store.require_profile(ctx.tenant_id, profile_id)
    wire = _profile_to_wire(profile)
    # Resolved from the tenant default POINTER, exactly as the list route does. The
    # stored field is never written by `_profile_from_wire`, so serving it verbatim
    # returned the dataclass default and made this view disagree with the list view
    # about which profile is the tenant default.
    wire["isTenantDefault"] = profile_store.get_default_profile_id(ctx.tenant_id) == profile_id
    return json_response(wire)


@app.put("/config/settings/search/profiles/<profile_id>")
@tracer.capture_method
def update_search_profile(profile_id: str):
    """Replace a profile's configuration, bumping its revision.

    Editing returns the profile to ``draft``: a published profile whose bindings
    changed has not been re-validated, and serving it as published would assert a
    guarantee nobody checked.
    """
    ctx = get_current_context()
    existing = profile_store.require_profile(ctx.tenant_id, profile_id)
    if existing.status is ProfileStatus.ARCHIVED:
        raise ConflictError("An archived profile cannot be edited; clone it instead")
    body = app.current_event.json_body or {}
    updated = _profile_from_wire(
        body,
        tenant_id=ctx.tenant_id,
        profile_id=profile_id,
        revision=existing.revision + 1,
        existing=existing,
    )
    profile_store.put_profile(updated, expected_revision=existing.revision)
    return json_response(_profile_to_wire(updated))


@app.delete("/config/settings/search/profiles/<profile_id>")
@tracer.capture_method
def delete_search_profile(profile_id: str):
    """Delete a profile. The tenant default cannot be deleted out from under users."""
    ctx = get_current_context()
    profile_store.require_profile(ctx.tenant_id, profile_id)
    if profile_store.get_default_profile_id(ctx.tenant_id) == profile_id:
        raise ConflictError("This profile is the tenant default; point the default elsewhere first")
    profile_store.delete_profile(ctx.tenant_id, profile_id)
    publish_event(
        SearchProfileDeleted(
            tenant_id=ctx.tenant_id,
            profile_id=profile_id,
            performed_by=ctx.user_id or "",
        )
    )
    return no_content_response()


@app.post("/config/settings/search/profiles/<profile_id>/validate")
@tracer.capture_method
def validate_search_profile(profile_id: str):
    """Dry-run the publish gate. Never mutates.

    This is the admin's answer to "what will break?" — every unavailable binding
    is named, so a coverage gap is visible BEFORE it becomes an empty facet.
    """
    ctx = get_current_context()
    profile = profile_store.require_profile(ctx.tenant_id, profile_id)
    bindings = _bindings_for(ctx.tenant_id)
    status, degradations = validate_profile(
        profile, bindings=bindings, capabilities=_capabilities_for(ctx.tenant_id)
    )
    return json_response(
        {
            "profileId": profile_id,
            "wouldPublishAs": status.value,
            # EVERY projection validated against, not one. `_bindings_for` returns a
            # BindingSet now, and reading `.projection` off it was an AttributeError — a
            # 500 on three routes that no test covered. Reporting a single id would be
            # wrong even if it worked: whichever sorted first would be named for a
            # failure in another lane.
            "projections": bindings.as_wire(),
            "degradations": [d.as_dict() for d in degradations],
            "boundFieldCount": len(profile.bound_field_ids()),
        }
    )


@app.post("/config/settings/search/profiles/<profile_id>/publish")
@tracer.capture_method
def publish_search_profile(profile_id: str):
    """Publish a profile at whatever status its real coverage supports.

    A blocked profile is NOT published — it would be selectable and then answer
    every query with nothing.
    """
    ctx = get_current_context()
    profile = profile_store.require_profile(ctx.tenant_id, profile_id)
    bindings = _bindings_for(ctx.tenant_id)
    status, degradations = validate_profile(
        profile, bindings=bindings, capabilities=_capabilities_for(ctx.tenant_id)
    )

    published = SearchProfile(
        **{**profile.__dict__, "status": status, "degradations": degradations}
    )
    profile_store.put_profile(published, expected_revision=profile.revision)

    # Announce the outcome so Search can refresh its local read model. The
    # detail-type distinguishes the three outcomes, so a subscriber can react to
    # a blocked profile (stop offering it) differently from a degraded one.
    event_class = {
        ProfileStatus.PUBLISHED: SearchProfilePublished,
        ProfileStatus.PUBLISHED_DEGRADED: SearchProfileDegraded,
        ProfileStatus.BLOCKED: SearchProfileBlocked,
    }[status]
    publish_event(
        event_class(
            tenant_id=ctx.tenant_id,
            profile_id=profile_id,
            revision=published.revision,
            status=status.value,
            profile=_profile_to_wire(published),
            degradations=[d.as_dict() for d in degradations],
            performed_by=ctx.user_id or "",
        )
    )

    wire = _profile_to_wire(published)
    wire["published"] = status is not ProfileStatus.BLOCKED
    return json_response(wire)


@app.post("/config/settings/search/profiles/<profile_id>/archive")
@tracer.capture_method
def archive_search_profile(profile_id: str):
    ctx = get_current_context()
    profile = profile_store.require_profile(ctx.tenant_id, profile_id)
    if profile_store.get_default_profile_id(ctx.tenant_id) == profile_id:
        raise ConflictError("This profile is the tenant default; point the default elsewhere first")
    archived = SearchProfile(**{**profile.__dict__, "status": ProfileStatus.ARCHIVED})
    profile_store.put_profile(archived, expected_revision=profile.revision)
    publish_event(
        SearchProfileArchived(
            tenant_id=ctx.tenant_id,
            profile_id=profile_id,
            revision=archived.revision,
            profile=_profile_to_wire(archived),
            performed_by=ctx.user_id or "",
        )
    )
    return json_response(_profile_to_wire(archived))


@app.get("/config/settings/search/profiles/<profile_id>/dependencies")
@tracer.capture_method
def profile_dependencies(profile_id: str):
    """Per-field coverage for one profile — the admin coverage report."""
    ctx = get_current_context()
    profile = profile_store.require_profile(ctx.tenant_id, profile_id)
    bindings = _bindings_for(ctx.tenant_id)

    from domain.search_binding import Operation

    feature_ops = [
        ("keyword", Operation.KEYWORD, [b.field_id for b in profile.keyword_fields]),
        ("facet", Operation.FACET, [b.field_id for b in profile.facets]),
        ("sort", Operation.SORT, [b.field_id for b in profile.sorts]),
        ("suggest", Operation.SUGGEST, list(profile.suggest_field_ids)),
    ]
    fields = []
    for feature, operation, field_ids in feature_ops:
        for field_id in field_ids:
            # A `BindingSet` spans every projection: a field is bound in whichever lane
            # carries it. This called `.resolve`/`.get`, which only a single projection
            # has, and every expand of a profile on the admin screen was a 502.
            resolved = bindings.resolve_any(field_id, operation)
            physical = resolved[1] if resolved else None
            binding = bindings.binding_for(field_id)
            fields.append(
                {
                    "fieldId": field_id,
                    # The human label, so the UI can lead with "Asset Type" rather
                    # than a raw minted id. Falls back to the id when a binding
                    # predates logical_name so the row is never blank.
                    "displayName": (binding.logical_name if binding else None) or field_id,
                    "feature": feature,
                    "bound": physical is not None,
                    "physicalField": physical,
                    # Which lane binds it — a field is bound in exactly one projection.
                    "projection": resolved[0] if resolved else None,
                    "mappingType": binding.mapping_type if binding else None,
                }
            )
    return json_response(
        {
            "profileId": profile_id,
            # EVERY projection validated against, not one. `_bindings_for` returns a
            # BindingSet now, and reading `.projection` off it was an AttributeError — a
            # 500 on three routes that no test covered. Reporting a single id would be
            # wrong even if it worked: whichever sorted first would be named for a
            # failure in another lane.
            "projections": bindings.as_wire(),
            "fields": fields,
            "unboundCount": sum(1 for f in fields if not f["bound"]),
        }
    )


@app.get("/config/settings/search/default-profile")
@tracer.capture_method
def get_tenant_default_profile():
    ctx = get_current_context()
    return json_response({"profileId": profile_store.get_default_profile_id(ctx.tenant_id)})


@app.put("/config/settings/search/default-profile")
@tracer.capture_method
def set_tenant_default_profile():
    """Point the tenant default at an EXECUTABLE profile.

    Refusing a draft/blocked default is the guard that keeps a fresh tenant from
    resolving to a profile that cannot serve a query.
    """
    ctx = get_current_context()
    body = app.current_event.json_body or {}
    profile_id = body.get("profileId")
    if not profile_id:
        raise ValidationError("profileId is required")
    profile = profile_store.require_profile(ctx.tenant_id, profile_id)
    if not profile.is_executable:
        raise ConflictError(
            f"Profile {profile_id} is {profile.status.value}; only a published or "
            "published_degraded profile can be the tenant default"
        )
    profile_store.set_default_profile(ctx.tenant_id, profile_id)
    publish_event(
        SearchDefaultProfileChanged(
            tenant_id=ctx.tenant_id,
            profile_id=profile_id,
            performed_by=ctx.user_id or "",
        )
    )
    return json_response({"profileId": profile_id})
