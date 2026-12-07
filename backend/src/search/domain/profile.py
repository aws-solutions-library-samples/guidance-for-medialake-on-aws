"""Search Profiles — the tenant-owned, user-selectable search experience.

**Schema declares what may participate; profiles decide what does.** A profile
may NARROW a Schema-declared capability but never elevate it, and
it binds to *logical* schema fields — never to physical index fields — so an
index change never rewrites a profile.

**A profile grants no data access.** Tenant isolation and lifecycle filtering are
enforced by the query builder from the request context, independent of any
profile setting. ``availability.selection_permission`` gates who may *select* a
profile, not what it may read.

Lifecycle:

    draft → validating → published
                       ↘ published_degraded   (optional binding unavailable)
                       ↘ blocked              (required binding unavailable)
                       → archived

The degradation contract is per-FIELD, not per-profile: an unavailable optional
binding drops that one feature and names it in the search plan; only an
unavailable REQUIRED binding blocks the profile. Fail-closed per field is what
keeps a missing facet visible instead of silently empty.

This module is pure: no AWS imports, no I/O.

"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum

from domain.field_binding import BindingSet, Operation

# ---------------------------------------------------------------------------
# Status + retrieval vocabularies
# ---------------------------------------------------------------------------


class ProfileStatus(StrEnum):
    DRAFT = "draft"
    VALIDATING = "validating"
    PUBLISHED = "published"
    PUBLISHED_DEGRADED = "published_degraded"
    BLOCKED = "blocked"
    ARCHIVED = "archived"


class SemanticGranularity(StrEnum):
    """What ONE ROW stands for when a vector channel matched.

    The distinction is not cosmetic: it decides what the user is handed. A clip vector
    carries a time span, so a semantic match is always a match at a MOMENT — the only
    question is whether the result surfaces that or hides it.

    ``SEGMENT`` is the default because hiding it is lossy in the direction that matters.
    A 90-minute programme that matched at 00:12:03 is not usefully described by its
    filename; the answer to "where?" was computed and then discarded, leaving the user to
    scrub for it.
    """

    #: One row per matching moment. Each row carries its own interval, so the player can
    #: open at it and mark it. Several moments of one asset are several rows, bounded by
    #: ``max_rows_per_asset``.
    SEGMENT = "segment"
    #: One row per asset, scored by its best clip — the older behaviour. Kept because a
    #: profile whose corpus is short assets gains nothing from intervals, and because a
    #: setting that cannot be turned back is a migration rather than a choice.
    ASSET = "asset"


#: Statuses a caller may actually execute a query with.
EXECUTABLE_STATUSES: frozenset[ProfileStatus] = frozenset(
    {ProfileStatus.PUBLISHED, ProfileStatus.PUBLISHED_DEGRADED}
)

#: The entity kind's channel id. Named here rather than imported from
#: ``infra.content_kinds`` so the domain keeps no dependency on the infra layer; the
#: parity test over the two profile mirrors keeps the spelling honest.
ENTITY_PROJECTION = "entity"


class SearchMode(StrEnum):
    """How a profile retrieves: the operator's choice of retrieval half.

    * ``keyword`` — BM25F over the profile's keyword fields. The only mode with a
      complete read path today.
    * ``hybrid`` — keyword AND semantic, blended.
    * ``embedding`` — semantic only.
    """

    KEYWORD = "keyword"
    HYBRID = "hybrid"
    EMBEDDING = "embedding"


#: Modes whose retrieval has a semantic (vector) half.
SEMANTIC_MODES: frozenset[SearchMode] = frozenset({SearchMode.HYBRID, SearchMode.EMBEDDING})


class RetrievalMode(StrEnum):
    """WHICH of a profile's channels are allowed to produce relevance.

    Unlike :class:`SearchMode` this is CONFIGURED, not derived, and the distinction is
    the point. ``SearchMode`` answers "what did these channels add up to", which is a
    fact about the channels and can only be read off them. This answers "what did the
    operator choose to trust", which no arrangement of channels can imply — a profile
    holding a provider channel and three vector channels is a legitimate expression of
    either intent, so the intent has to be stored beside them.

    * ``channels`` — every runnable channel retrieves and the results are fused. The
      behaviour that shipped, and the default, so an existing profile keeps its
      ordering after this field is added.
    * ``provider`` — the profile's provider channel is the SOLE source of relevance.
      The other channels do not contribute rows and the intent router is not consulted,
      because weighting one lane against nothing is a no-op that still costs a model
      call. The lexical lane still runs as a CONSTRAINT: it decides which documents the
      user's filters admit, and provider hits are intersected with that set. Without
      it, selecting a facet on a provider-backed profile would silently widen rather
      than narrow, since a provider lane cannot evaluate a facet clause itself.

    A provider-mode profile with no runnable provider channel retrieves NOTHING, and
    says so. Falling back to the other channels would answer a different question than
    the operator asked and look like success while doing it.
    """

    CHANNELS = "channels"
    PROVIDER = "provider"


class SearchScope(StrEnum):
    """Which result kinds a search covers (3).

    Scope, not a filter: it decides which RAILS are queried, never which documents qualify
    inside one. Entity and asset relevance are not comparable — an entity matches by name,
    an asset by content — so the two are never fused into one ranked list; ``all`` renders
    them as separate sections.

    * ``assets`` — assets and moments.
    * ``entities`` — entity cards, ranked by name and alias match.
    * ``all`` — every side the profile can serve, as separate sections: assets AND entities
      on a profile with both, just the one side on a profile with one. The default: a plain query such as a person's name finds the person and the media
      linked to them. The query grammar still narrows a search: ``#`` opens entities, ``@``
      (an asset filter) opens assets.
    """

    ASSETS = "assets"
    ENTITIES = "entities"
    ALL = "all"


@dataclass(frozen=True)
class ScopePolicy:
    """What a profile's searches cover by default, and whether the reader may change it.

    Replaced ``entities.enabled`` / ``defaultLens`` / ``lensSelectable`` (3).
    There is deliberately no "enabled" switch: whether a scope is AVAILABLE is derived from
    the profile's executable channels — entities exist when an entity channel does — so a
    stored flag could only ever disagree with the channels (``enabled: false`` hid a working
    entity channel; ``enabled: true`` advertised one that did not exist).
    """

    #: The scope a search opens on when the reader has not chosen one.
    default_scope: SearchScope = SearchScope.ALL
    #: Whether the reader may change it. Off pins every search to ``default_scope``,
    #: including over the ``#`` grammar.
    user_selectable: bool = True

    def as_dict(self) -> dict:
        return {"defaultScope": self.default_scope.value, "userSelectable": self.user_selectable}

    @classmethod
    def from_dict(cls, raw: object) -> ScopePolicy:
        """Read a stored or projected policy, TOLERANT by design.

        Readers of stored and published profiles must not fail on a value a newer writer
        produced: an unknown scope falls back to ``all``, a non-boolean to the default. The
        authoring edge is where values are validated strictly.
        """
        if not isinstance(raw, dict):
            return cls()
        try:
            default = SearchScope(str(raw.get("defaultScope") or SearchScope.ALL.value))
        except ValueError:
            default = SearchScope.ALL
        selectable = raw.get("userSelectable", True)
        return cls(
            default_scope=default,
            user_selectable=selectable if isinstance(selectable, bool) else True,
        )


#: ``entities.assetCombination`` — what an entity selection does to MEDIA results.
ASSET_COMBINATION_AND = "and"
ASSET_COMBINATION_NONE = "none"
ASSET_COMBINATIONS: tuple[str, ...] = (ASSET_COMBINATION_AND, ASSET_COMBINATION_NONE)
#: ``entities.linkDepth`` — which denormalised entity field the filter binds to.
LINK_DEPTH_DIRECT = "direct"
LINK_DEPTH_RELATED = "related"
LINK_DEPTHS: tuple[str, ...] = (LINK_DEPTH_DIRECT, LINK_DEPTH_RELATED)
#: The seeded logical fields over the four denormalised entity fields, bound on every
#: media projection (``infra/custom_resources/seed_search_profile``).
ENTITY_IDS_FIELD = "asset.entities"
ENTITY_TYPES_FIELD = "asset.entityTypes"
ENTITY_IDS_DIRECT_FIELD = "asset.entitiesDirect"
ENTITY_TYPES_DIRECT_FIELD = "asset.entityTypesDirect"


@dataclass(frozen=True)
class EntitySettings:
    """How an entity selection behaves on MEDIA results (1).

    Scope (which kinds are searched) is :class:`ScopePolicy`; this is entity FILTERING, and
    the SERVER enforces it: the route reads ``asset_combination`` and ``link_depth`` when it
    compiles ``filters.entities``. The UI only reflects them.
    """

    #: Entity type ids offered as ``#type`` scopes in the search bar, in display order.
    #: Empty means every type the tenant defines.
    scope_types: tuple[str, ...] = ()
    #: ``and``: a selected entity narrows every media lane (asset and segment, lexical and
    #: vector — they all read a media projection carrying the entity fields). ``none``: the
    #: selection affects only the entity section; media results are untouched.
    asset_combination: str = ASSET_COMBINATION_AND
    #: Which denormalised field the filter binds to. ``related`` (default): the asset's direct
    #: links plus one outgoing hop over any relationship type — what makes a topic hung off an
    #: interview findable on media. ``direct``: the asset's own links only.
    link_depth: str = LINK_DEPTH_RELATED

    def as_dict(self) -> dict:
        return {
            "scopeTypes": list(self.scope_types),
            "assetCombination": self.asset_combination,
            "linkDepth": self.link_depth,
        }

    @classmethod
    def from_dict(cls, raw: object) -> EntitySettings:
        """Read a stored or projected block, tolerant of absence (see :class:`ScopePolicy`)."""
        if not isinstance(raw, dict):
            return cls()
        combination = str(raw.get("assetCombination") or ASSET_COMBINATION_AND)
        depth = str(raw.get("linkDepth") or LINK_DEPTH_RELATED)
        return cls(
            scope_types=tuple(str(t) for t in (raw.get("scopeTypes") or []) if t),
            asset_combination=(
                combination if combination in ASSET_COMBINATIONS else ASSET_COMBINATION_AND
            ),
            link_depth=depth if depth in LINK_DEPTHS else LINK_DEPTH_RELATED,
        )

    @property
    def narrows_media(self) -> bool:
        return self.asset_combination == ASSET_COMBINATION_AND

    @property
    def entity_field_ids(self) -> tuple[str, str]:
        """The logical ``(ids field, types field)`` an entity filter resolves through."""
        if self.link_depth == LINK_DEPTH_DIRECT:
            return ENTITY_IDS_DIRECT_FIELD, ENTITY_TYPES_DIRECT_FIELD
        return ENTITY_IDS_FIELD, ENTITY_TYPES_FIELD


#: Whether a vector channel is complete enough to execute.
#:
#: This replaced a module-level ``SEMANTIC_RETRIEVAL_AVAILABLE = False``. That
#: constant was correct while the vector read path did not exist: no projection
#: mapping declared a ``knn_vector`` field, and nothing embedded query text at
#: search time. Both are now false statements — but the replacement is NOT a
#: constant flipped to ``True``, because the answer is per profile and per
#: deployment, not platform-wide.
#:
#: Vectors deliberately do NOT live on the search projections. Putting them there
#: would mean minting a new projection revision and reindexing every document,
#: since ``index.knn`` and a ``knn_vector`` field are both creation-time only.
#: They live in the vector index plane instead, and a channel reaches them through
#: a ROUTE — so "can semantic run" is answered by asking whether the profile's
#: vector channels name a route and the encoder that built it.
#:
#: A channel missing either is unrunnable rather than half-runnable: without a
#: route there is nothing to query, and without the model there is no way to embed
#: the query in the same space. Embedding a query with a different encoder does not
#: error — it produces cosine scores that are numbers without being distances, and
#: ranks confidently and wrongly.
def vector_channels_are_executable(channels: tuple[SearchChannel, ...]) -> bool:
    """Whether every declared vector channel can actually be queried.

    ALL rather than ANY: a profile that declares three families and can only reach
    two would silently return a subset of the moments it promised, which is worse
    than reporting the whole semantic half unavailable. A partial semantic result
    is indistinguishable from a complete one.
    """
    semantic_channels = [channel for channel in channels if channel.is_semantic]
    if not semantic_channels:
        return False
    return all(
        # A provider channel needs only the provider it retrieves through; whether that
        # provider is READY is a runtime fact the query path checks per request.
        bool(channel.provider_id)
        if channel.is_provider
        else bool(channel.route_alias) and bool(channel.model_id) and bool(channel.dimensions)
        for channel in semantic_channels
    )


def semantic_is_executable(profile_or_mode, channels: tuple[SearchChannel, ...] = ()) -> bool:
    """Whether the semantic half can actually run.

    Accepts a profile (preferred — it carries both halves of the answer) or a bare
    mode plus channels. The mode alone is not sufficient and never was: it is
    DERIVED from the channel set, so it says a vector channel was declared, not
    that the channel is usable.
    """
    mode = getattr(profile_or_mode, "search_mode", profile_or_mode)
    resolved_channels = getattr(profile_or_mode, "channels", channels)
    if mode not in SEMANTIC_MODES:
        return False
    return vector_channels_are_executable(tuple(resolved_channels))


class DegradationKind(StrEnum):
    #: The profile does not enable this field for this operation. A **profile
    #: decision**, so the remedy is to edit the profile — or nothing at all, because
    #: withholding a field is a legitimate thing for a profile to do. This is the
    #: user-level fact kept.
    FIELD_NOT_ENABLED = "fieldNotEnabled"
    #: The field is enabled but the index cannot serve it — no binding in this
    #: projection revision, or a physical leaf whose type the operation cannot use.
    #:
    #: Split out from the former ``fieldUnavailable`` in a later revision because **the two
    #: remedies are different in kind**: one is a profile to edit, the other is an
    #: index to provision, and an admin shown a single kind cannot tell which they are
    #: looking at. The same reasoning already separates ``rerankUnavailable`` from
    #: ``strategyUnavailable`` below.
    #:
    #: This class of degradation is what the **generated mapping** removes: once the
    #: physical mapping is derived from the field declaration, a declared
    #: field always has a physical target, so there is nothing left to fail to bind.
    #: It survives now because the projection is still hand-written — later work owns
    #: wiring the generator into per-tenant `put_mapping`. When that lands, every
    #: emission site here should become unreachable, and that is the check that tells
    #: us the generator actually replaced the reconciliation rather than joining it.
    FIELD_NOT_PROVISIONED = "fieldNotProvisioned"
    COMMAND_UNAVAILABLE = "commandUnavailable"
    STRATEGY_UNAVAILABLE = "strategyUnavailable"
    TERMS_TRUNCATED = "termsTruncated"
    PROFILE_SUBSTITUTED = "profileSubstituted"
    TARGET_UNAVAILABLE = "targetUnavailable"
    #: One retrieval channel did not contribute, so the results are partial. Only the
    #: QUERY path can emit this — a channel's availability is not knowable at publish
    #: time — which is why the Config twin's copy of this enum deliberately omits it.
    CHANNEL_UNAVAILABLE = "channelUnavailable"
    #: The rerank stage was requested and did not run: a timeout, a model error, or a
    #: depth the request could not honour. QUERY path only, on the same reasoning as
    #: ``channelUnavailable`` — publish can gate whether a model RESOLVES, never whether
    #: it will answer within the request's budget.
    #:
    #: Its own kind rather than ``strategyUnavailable`` because the remedy is different in
    #: kind: a strategy that is unavailable is a profile to edit, a rerank that timed out is
    #: a provider to look at, and the rows are correct either way.
    RERANK_UNAVAILABLE = "rerankUnavailable"


# ---------------------------------------------------------------------------
# Targets — which kinds of document a profile searches
# ---------------------------------------------------------------------------

#: Which ``document_kind`` values each declared target admits.
#:
#: ``targets`` is what decides what a profile can return at all: it compiles into a
#: ``document_kind`` filter, so without it a profile declaring ``["assets"]`` would
#: silently answer with timeline segments too.
#:
#: One target per kind now. ``segments`` used to admit two values — ``observation`` and
#: ``chunk`` — because a lane wrote both its source facts and the windows built over
#: them. A lane now emits ONE grain, declared by its GranularityPolicy, so the second
#: value described a distinction that no longer exists in the data.
#:
#: ``entities`` is here because the entity projection is read by the blended search.
TARGET_DOCUMENT_KINDS: dict[str, tuple[str, ...]] = {
    "assets": ("asset",),
    "segments": ("segment",),
    "entities": ("entity",),
}

#: The default maximum span of a merged moment, in seconds.
#:
#: A working default for the seeded corpus — utterances of a few seconds, speaker turns
#: of tens of seconds — not a derived constant. It exists so a profile that never sets a
#: span still merges under a BOUND rather than an unbounded one.
DEFAULT_MAX_MOMENT_SPAN_SECONDS = 30.0

#: The largest span a profile may configure. Past this, merging stops meaning "these
#: segments describe one instant" and becomes the asset-collapsing the design rejected, so it
#: is refused at PUBLISH rather than honoured at query time.
MAX_MOMENT_SPAN_CEILING_SECONDS = 600.0

#: How close two abutting segments' scores must be, RELATIVELY, to become one moment.
#:
#: The merge joins overlapping intervals. Abutting ones — ``start == end`` — it refuses,
#: because consecutive utterances abut and joining them chains through a whole
#: transcript. That refusal is right for transcript segments and wrong for VECTOR clips:
#: an encoder emits fixed-width windows, so every clip of one continuous relevant passage
#: abuts its neighbour, and refusing adjacency turns one 30-second moment into five rows
#: of the same asset.
#:
#: This is what makes adjacency safe. Abutting segments join only while they AGREE on
#: relevance, so a chain extends exactly as far as the model keeps saying "still this",
#: and stops where the score falls away. ``max_moment_span_seconds`` remains the backstop.
#:
#: RELATIVE (``|a - b| / max(|a|, |b|)``), not absolute, because this merge runs on each
#: channel's OWN scores before fusion: bounded cosine similarities for a vector lane and
#: unbounded, corpus-dependent BM25 for a lexical one. An absolute epsilon would be a
#: sensible number for one and an arbitrary one for the other.
#:
#: 0.05 — "within 5% of each other" — is deliberately tight. Adjacency is the aggressive
#: direction, so the default errs toward more rows rather than fewer, which is the
#: recoverable mistake: an operator seeing a moment split can widen it, where a chain that
#: swallowed a whole asset hides the moments it consumed.
DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON = 0.05

#: Ceiling on that epsilon. At 1.0 every pair of abutting segments "agrees" whatever their
#: scores, which is unbounded adjacency chaining with an extra step — the exact behaviour
#: the strict-overlap rule exists to prevent. Refused at publish.
MAX_MOMENT_ADJACENCY_SCORE_EPSILON = 0.5

#: How large a gap between two segments still counts as "back to back", in seconds.
#:
#: Not every encoder abuts to the millisecond: windows land on frame boundaries, and a
#: sub-frame gap between two clips of one continuous passage is an artifact of the
#: windowing rather than a real silence. Without a tolerance, adjacency merging would work
#: on some encoders and silently not on others.
#:
#: 0.25s is under a common shot length and well over a frame at any sane rate, so it
#: closes windowing seams without joining two genuinely separate moments.
DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS = 0.25

#: Ceiling on the gap tolerance. Past this the "gap" is longer than many shots, so joining
#: across it asserts continuity the data does not show.
MAX_MOMENT_ADJACENCY_GAP_SECONDS = 5.0

#: How many clips ONE asset may contribute to a channel's ranked list, before fusion.
#:
#: Distinct from ``max_rows_per_asset``, and not a substitute for it. That one caps the
#: rows a user SEES and runs after fusion; this one caps what fusion is ASKED to consider.
#: Without it a single heavily-clipped video can consume the whole ``fusion.depth`` budget
#: and starve the lexical lanes of the slots they needed to be fused at all — after which
#: the diversity cap trims the survivors and the page looks reasonable, while the rows that
#: lost are ones no cap ever saw.
#:
#: 15 is derived rather than picked: ``max_rows_per_asset`` (3) distinct moments, each able
#: to absorb the ~5 abutting clips that fit inside ``max_moment_span_seconds`` at a typical
#: 6-second encoder window. A bound as tight as the row cap would truncate continuous
#: moments instead of limiting them, which is the failure that looks like bad relevance.
DEFAULT_MAX_CLIPS_PER_ASSET = 15

#: Ceiling on that bound, refused at publish. Past this one asset can fill a default
#: ``fusion.depth`` of 300 on its own, which is the starvation this setting exists to stop.
MAX_CLIPS_PER_ASSET_CEILING = 100


# ---------------------------------------------------------------------------
# Fusion settings
# ---------------------------------------------------------------------------

#: The default reciprocal-rank constant.
#:
#: A DEFAULT, not a constant: RRF's behaviour depends on it more than its reputation
#: suggests, so it is profile config. Pinning 60 in code would be the same mistake as
#: inventing a per-kind weight and calling it tuned.
DEFAULT_RRF_K = 60

#: Rows materialized per query before diversity and paging. A bound, so a pathological
#: query cannot fuse an unbounded set.
DEFAULT_FUSION_DEPTH = 300

#: The largest depth a profile may configure.
#:
#: **Not in the original profile settings table; added deliberately, for the same reason the merge span has
#: a ceiling.** Under a relevance sort the fused set is MATERIALIZED, so depth
#: is not merely a latency knob — it sets how much one query writes and stores. An
#: unbounded value turns a single search into an unbounded write, and the failure would
#: appear as a timeout on one tenant's biggest query rather than as a rejected setting.
MAX_FUSION_DEPTH = 1000

#: The default per-asset row cap.
#:
#: Flat moment rows have a characteristic failure the merge does NOT prevent: page 1 is
#: twenty moments from one asset. Merge collapses segments covering *one* instant; this is
#: one asset matching at twenty *different* instants, which is not a defect in the data.
DEFAULT_MAX_ROWS_PER_ASSET = 3

#: How many of the fused, diversified rows a rerank pass reads.
#:
#: 100 is the depth the sizing argument is built on: a text cross-encoder over ~100
#: candidates costs a few hundred milliseconds, which fits inside API Gateway's ~29 s
#: synchronous envelope with room for the retrieval that precedes it.
DEFAULT_RERANK_DEPTH = 100

#: How long the whole rerank stage may take before it is abandoned, in milliseconds.
#:
#: A CEILING ON THE STAGE, not on one batch. Rerank is an ENHANCEMENT: the fused order is
#: already a good answer, so spending the request's remaining budget chasing a better one
#: trades a correct slow answer for a correct fast one — and API Gateway will close the
#: connection either way. On expiry the fused order is returned and the plan says so.
DEFAULT_RERANK_TIMEOUT_MS = 2_000

#: The Models Service capability a rerank model must declare.
#:
#: Named here rather than spelled at each use so the string that crosses the service
#: boundary has one definition. A model resolved WITHOUT this capability is refused at
#: publish: a chat model will happily answer a rerank prompt with prose, which scores
#: nothing and reorders nothing while reporting `applied: true`.
RERANK_CAPABILITY = "rerank"


class FusionStrategy(StrEnum):
    """How incomparable channel scores are combined."""

    RRF = "rrf"
    CONVEX_COMBINATION = "convex_combination"


class Normalization(StrEnum):
    """How a channel's scores are mapped onto a common range.

    Only meaningful for :attr:`FusionStrategy.CONVEX_COMBINATION`; RRF never reads a
    score's value.
    """

    L2 = "l2"
    THEORETICAL_MIN_MAX = "theoretical_min_max"


class Combination(StrEnum):
    """How normalized per-channel scores are averaged."""

    ARITHMETIC = "arithmetic"
    HARMONIC = "harmonic"
    GEOMETRIC = "geometric"


class RoutingMode(StrEnum):
    """How a per-request intent-router answer combines with ``channel_weights``.

    * ``off`` — the router is never consulted for this profile; ``channel_weights`` are the
      static weights.
    * ``replace`` — the router's weights replace ``channel_weights`` for every channel it
      weighted; ``channel_weights`` remain the fallback for the rest. The default.
    * ``multiply`` — the router's weights are multiplied by ``channel_weights`` (the
      profile's PRIOR), then rescaled to mean 1.0: the router keeps its per-query signal
      while the profile bounds how far one lane can move.

    Per profile, because a routing decision is a ranking decision and a ranking decision
    belongs to the profile that owns the channels. The deployment flag
    ``intent_router.consult_on_query`` remains only as an environment kill switch.
    """

    OFF = "off"
    REPLACE = "replace"
    MULTIPLY = "multiply"


@dataclass(frozen=True)
class FusionSettings:
    """How one profile fuses its channels' ranked lists.

    Grouped rather than spread across six profile fields because they are meaningless
    apart: ``normalization`` and ``combination`` are read by one strategy only, and
    ``rrf_k`` by the other. Six flat settings would let an editor present all of them at
    once as though each mattered under every strategy.

    ``channel_weights`` act in RANK space — they multiply a channel's reciprocal-rank
    contribution, not its scores. A weight in score space would be the
    ``document_kind_weights`` mistake one layer up: it would depend on how the two
    channels' scores happen to be scaled, which is exactly what fusion exists to stop
    mattering.
    """

    strategy: FusionStrategy = FusionStrategy.RRF
    rrf_k: int = DEFAULT_RRF_K
    normalization: Normalization = Normalization.THEORETICAL_MIN_MAX
    combination: Combination = Combination.ARITHMETIC
    #: Per-channel multipliers, keyed by ``channel_id``. A channel with no entry weighs
    #: 1.0 — absence means "unweighted", never "excluded", because a missing key must not
    #: silently drop a declared lane out of retrieval.
    channel_weights: dict[str, float] = field(default_factory=dict)
    #: Rows materialized per query, before diversity and paging.
    depth: int = DEFAULT_FUSION_DEPTH
    #: How an intent-router answer combines with ``channel_weights`` (see :class:`RoutingMode`).
    routing_mode: RoutingMode = RoutingMode.REPLACE

    def weight_for(self, channel_id: str) -> float:
        """This channel's fusion weight, defaulting to 1.0."""
        return float(self.channel_weights.get(channel_id, 1.0))

    def as_dict(self) -> dict:
        return {
            "strategy": self.strategy.value,
            "rrfK": self.rrf_k,
            "normalization": self.normalization.value,
            "combination": self.combination.value,
            "channelWeights": dict(self.channel_weights),
            "depth": self.depth,
            "routingMode": self.routing_mode.value,
        }


@dataclass(frozen=True)
class RerankSettings:
    """How one profile reranks its fused rows.

    A cross-encoder pass over the fused, DIVERSIFIED top ``depth``. It changes the ORDER of
    rows and nothing else — not which rows there are, not the counts, not the facets — which
    is why it can sit after every stage that decides membership without disturbing any of
    them.

    **Ships disabled.** The intended end state is on by default, and flipping it is a
    profile edit rather than a deploy — which is the test that putting it on the profile was
    the right call. Shipping it off is what lets the latency and the per-query cost be
    measured against real traffic before every search pays for them.

    Grouped like :class:`FusionSettings`, and for the same reason: ``model_ref``, ``depth``
    and ``timeout_ms`` are meaningless apart. A depth without a model reranks with nothing;
    a model without a timeout has no answer for a provider that hangs.
    """

    #: Whether the stage runs at all. False on every seeded profile.
    enabled: bool = False
    #: The Models Service model reference, which must declare :data:`RERANK_CAPABILITY`.
    #:
    #: A REFERENCE, never a provider id and never an endpoint. The platform centralizes
    #: model access, credentials and quotas in one service; a direct provider call from the
    #: search domain would be a second access path with its own failure modes and its own
    #: bill, discovered separately.
    model_ref: str | None = None
    #: How many of the fused, diversified rows the pass reads.
    #:
    #: Rows past this keep their fused order, and the plan reports how far the rerank
    #: reached (``rerankedThrough``) — so a page beyond the depth is honestly described as
    #: fused rather than presented as reranked.
    depth: int = DEFAULT_RERANK_DEPTH
    #: Ceiling for the whole stage, in milliseconds.
    timeout_ms: int = DEFAULT_RERANK_TIMEOUT_MS

    @property
    def is_executable(self) -> bool:
        """Whether this profile could actually rerank.

        Both conditions, because either alone is a misconfiguration that looks like a
        setting: enabled with no model would report a stage that has nothing to call, and a
        model with the stage off is a prepared-but-unused reference, which is legitimate.
        """
        return bool(self.enabled and self.model_ref)

    def as_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "modelRef": self.model_ref,
            "depth": self.depth,
            "timeoutMs": self.timeout_ms,
        }


def document_kinds_for(targets: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Split declared targets into ``(admitted kinds, unrecognised targets)``.

    Order is stable and follows :data:`TARGET_DOCUMENT_KINDS`, so the compiled filter
    is byte-identical between runs — an unstable clause makes two identical requests
    look like different queries in a plan diff.
    """
    declared = tuple(targets or ())
    kinds = [
        kind
        for target, target_kinds in TARGET_DOCUMENT_KINDS.items()
        if target in declared
        for kind in target_kinds
    ]
    unknown = tuple(t for t in declared if t not in TARGET_DOCUMENT_KINDS)
    return tuple(kinds), unknown


# ---------------------------------------------------------------------------
# Grammar syntax policy
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SyntaxPolicy:
    """The keyword grammar a profile permits.

    Defaults are fail-closed: negation and parentheses OFF, explicit operators
    limited to the declared set. ``comma_operator`` is fixed to OR across every
    profile as a user-language invariant — comma binds loosest, so
    ``a b, "c d"`` parses as ``(a AND b) OR "c d"``.
    """

    implicit_operator: str = "and"
    comma_operator: str = "or"
    allow_quoted_phrases: bool = True
    allow_explicit_operators: bool = True
    allowed_explicit_operators: tuple[str, ...] = ("and", "or")
    allow_negation: bool = False
    allow_parentheses: bool = False
    minimum_should_match: str | None = None
    max_terms: int = 20
    max_or_groups: int = 8
    #: Match the LAST bare word as a prefix as well as a whole word, so typing a name finds
    #: it before it is finished (`Kess` → Kessler, `rt k` → RT Kessler). Off by default: on a
    #: transcript corpus a prefix of the last word matches far more than the reader meant.
    #: The seeded profile turns it on for the entity channel, where words are names.
    prefix_last_term: bool = False

    def as_dict(self) -> dict:
        return {
            "implicitOperator": self.implicit_operator,
            "commaOperator": self.comma_operator,
            "allowQuotedPhrases": self.allow_quoted_phrases,
            "allowExplicitOperators": self.allow_explicit_operators,
            "allowedExplicitOperators": list(self.allowed_explicit_operators),
            "allowNegation": self.allow_negation,
            "allowParentheses": self.allow_parentheses,
            "minimumShouldMatch": self.minimum_should_match,
            "maxTerms": self.max_terms,
            "maxOrGroups": self.max_or_groups,
            "prefixLastTerm": self.prefix_last_term,
        }

    @classmethod
    def from_dict(cls, raw: dict | None) -> SyntaxPolicy:
        """The inverse of :meth:`as_dict`, tolerant of absent keys (defaults apply).

        One reader for every surface that stores a policy — the profile row, the published
        projection, and a channel override — so the three cannot drift on a default.
        """
        raw = raw or {}
        return cls(
            implicit_operator=raw.get("implicitOperator", "and"),
            # Fixed, not read: comma-means-OR is a user-language invariant across every
            # profile and channel (see the class docstring), so no stored value may change it.
            comma_operator="or",
            allow_quoted_phrases=bool(raw.get("allowQuotedPhrases", True)),
            allow_explicit_operators=bool(raw.get("allowExplicitOperators", True)),
            allowed_explicit_operators=tuple(raw.get("allowedExplicitOperators") or ("and", "or")),
            allow_negation=bool(raw.get("allowNegation", False)),
            allow_parentheses=bool(raw.get("allowParentheses", False)),
            minimum_should_match=raw.get("minimumShouldMatch"),
            max_terms=int(raw.get("maxTerms", 20)),
            max_or_groups=int(raw.get("maxOrGroups", 8)),
            prefix_last_term=bool(raw.get("prefixLastTerm", False)),
        )


# ---------------------------------------------------------------------------
# Bindings a profile activates
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class KeywordFieldBinding:
    """A field a profile searches free text against, with its boost.

    ``field_id`` is a minted schema id. ``required`` distinguishes the two
    degradation outcomes: a missing REQUIRED field blocks the profile, a missing
    optional one degrades it and is named in the plan.
    """

    field_id: str
    boost: float = 1.0
    highlight: bool = False
    required: bool = False


# ---------------------------------------------------------------------------
# Channels — one per index a profile retrieves from
# ---------------------------------------------------------------------------


class ChannelKind(StrEnum):
    """How a channel retrieves.

    ``lexical`` is BM25F plus phrase over the projection's own text; ``vector`` is
    approximate nearest neighbour over an embedding index. They are separate KINDS
    rather than one channel with a flag because their inputs differ entirely — a
    lexical channel needs bound text fields, a vector channel needs a pinned index and
    a query embedding — and a single shape would leave half its fields meaningless in
    either case.
    """

    LEXICAL = "lexical"
    VECTOR = "vector"
    #: Retrieval by an EXTERNAL service that owns its own embedding, index and
    #: ranking — today the tenant's Bedrock managed Knowledge Base
    #: (``domain.search_provider``). Its input is the query TEXT and its corpus is
    #: synced from S3 by the service, so it shares neither the lexical channel's bound
    #: fields nor the vector channel's pinned route and encoder; hence a third kind.
    PROVIDER = "provider"


@dataclass(frozen=True)
class SearchChannel:
    """One index a profile retrieves from.

    Retrieval spans several indexes now, so the profile declares a channel per index
    rather than a mode per profile. ``keyword_fields`` lives HERE and not on the
    profile: a field is bound in exactly one projection, so a profile-level list could
    not say which index each field belonged to — which is precisely the ambiguity that
    made a flat binding map unable to serve the projection split.

    ``namespaces`` is this channel's scope, in its own grain's vocabulary: asset-grain
    namespaces for the asset channel, segment-grain for segments, entity types for
    entities.

    **Empty ``namespaces`` means ALL BOUND, never none.** If empty meant none, every
    newly activated namespace would require re-authoring every profile — the
    hard-coded-allowlist maintenance trap moved up a layer. Empty means a newly bound
    namespace is searchable under existing profiles immediately; naming namespaces is how
    a profile opts INTO a narrower scope.
    """

    channel_id: str
    projection: str
    kind: ChannelKind = ChannelKind.LEXICAL
    keyword_fields: tuple[KeywordFieldBinding, ...] = ()
    namespaces: tuple[str, ...] = ()
    retrieve_depth: int = 100
    # -- vector channels only ------------------------------------------------
    #: The vector ROUTE this channel retrieves through, by alias.
    #:
    #: The route is the stable name in the vector plane, and it is what a channel
    #: should pin. ``index_id`` below predates that plane, when a vector index was
    #: resolved from a modality and naming the index was the only form that could
    #: not drift. With routes, pinning an index id is now the form that DOES drift
    #: in the worst way: minting a revision (``vec-osm-0001-r002``) and repointing
    #: the route is the sanctioned way to change an index's geometry, and a channel
    #: holding the old index id would keep querying the retired one — or nothing —
    #: while every other reader followed the cutover. Naming the route makes the
    #: cutover invisible here, which is the whole reason the indirection exists.
    #:
    #: ``index_id`` is kept for the retired plane's profiles and as the escape
    #: hatch for pinning one physical index deliberately (a migration comparison).
    route_alias: str | None = None
    #: The embedding index, PINNED by id and never resolved from a modality.
    #:
    #: Index resolution tie-breaks on ``(not is_default, not is_system, created_at)``, so
    #: a modality carrying more than one registered index resolves by CREATION ORDER — and
    #: a channel that silently reaches a different index than intended queries vectors of
    #: a width its query embedding does not match, returning nothing. The platform
    #: already has a non-default index sharing a modality with a baseline, so this is a
    #: live condition. Naming the index is the only form that cannot drift.
    index_id: str | None = None
    embedding_set_id: str | None = None
    model_id: str | None = None
    model_version: str | None = None
    #: WHICH PROVIDER serves `model_id` for query embedding (`bedrock`, `twelvelabs`).
    #:
    #: A model id alone does not say where to send the query: Marengo 3.0 is reached
    #: through Bedrock and Marengo 3.5 through the TwelveLabs SaaS API, and the two
    #: build incompatible spaces. `None` means Bedrock, which is what every channel
    #: written before this field existed was built with.
    model_provider_id: str | None = None
    #: Per INDEX, never assumed to be one platform-wide width.
    dimensions: int | None = None
    modalities: tuple[str, ...] = ()
    representation_ids: tuple[str, ...] = ()
    # -- provider channels only ----------------------------------------------
    #: The tenant's search provider this channel retrieves through. A provider
    #: channel with no provider id is unrunnable, the same way a vector channel
    #: with no route is. ``modalities`` doubles as the KB-side ``_file_type`` filter:
    #: empty means every modality the provider indexed.
    provider_id: str | None = None
    # -- every channel ---------------------------------------------------------
    #: This channel's own keyword grammar, or ``None`` to use the profile's (2).
    #:
    #: Exists for the entity lane: an entity matches by NAME, and the reader's words are
    #: about the media — "ellery interview" — so only some of them are a name. Under the
    #: profile's implicit AND that query matches no entity at all; the entity channel wants
    #: implicit OR, ranked by how many words matched. The client used to fake that by
    #: comma-joining the words, which split quoted phrases and overran ``max_or_groups``.
    syntax: SyntaxPolicy | None = None

    @property
    def is_lexical(self) -> bool:
        return self.kind is ChannelKind.LEXICAL

    @property
    def is_vector(self) -> bool:
        return self.kind is ChannelKind.VECTOR

    @property
    def is_provider(self) -> bool:
        return self.kind is ChannelKind.PROVIDER

    @property
    def is_semantic(self) -> bool:
        """Vector or provider: the lanes the Semantic toggle switches on, and the ones
        that cost a model call per query."""
        return self.kind in (ChannelKind.VECTOR, ChannelKind.PROVIDER)

    def bound_field_ids(self) -> set[str]:
        return {b.field_id for b in self.keyword_fields}


def resolve_semantic(profile, *, requested: bool | None) -> tuple[bool, str | None]:
    """The semantic state a search actually runs with, and why the request lost.

    Returns ``(effective, overridden_reason)``. ``overridden_reason`` is ``None`` when the
    caller got what it asked for, and names the cause otherwise — the caller sent a control
    and is owed an answer about it rather than silence.

    Three rules, in order:

    1. **Provider-backed profiles are always semantic.** The provider IS the retrieval, so
       "semantic off" would mean ranking from nothing. A request that asks for it off is
       refused rather than honoured into an empty page.
    2. **A hidden toggle forces the profile's default.** If the operator withheld the
       switch, the answer is theirs, not the caller's — otherwise the setting is decoration
       and any client can retrieve semantically from a profile that chose not to offer it.
    3. **Otherwise the request decides**, falling back to the profile's default when the
       request is silent. This is what makes ``semantic_default`` the switch's initial
       position as well as the forced value.
    """
    if profile.is_provider_exclusive:
        asked_off = requested is False
        return True, "providerRetrievalIsAlwaysSemantic" if asked_off else None
    if not profile.offers_semantic_toggle:
        differs = requested is not None and requested != profile.semantic_default
        return profile.semantic_default, "profileHidesSemanticToggle" if differs else None
    if requested is None:
        return profile.semantic_default, None
    return requested, None


def derive_search_mode(channels: tuple[SearchChannel, ...]) -> SearchMode:
    """The retrieval mode a profile's channels add up to.

    DERIVED, never configured. A stored ``search_mode`` beside the channels would let two
    things claim to decide the same fact, and when they disagreed neither would be
    obviously wrong — the profile would say ``hybrid`` while retrieving lexically only,
    or say ``keyword`` while a vector channel quietly ran.

    A profile with no channels reads as ``keyword``: it retrieves nothing, and of the
    three values that is the one whose absent half nobody is waiting on.
    """
    has_lexical = any(c.is_lexical for c in channels)
    # A provider channel is semantic retrieval too — the embedding just happens inside
    # the service rather than in the vector plane — so it derives the same mode.
    has_semantic = any(c.is_semantic for c in channels)
    if has_semantic and has_lexical:
        return SearchMode.HYBRID
    if has_semantic:
        return SearchMode.EMBEDDING
    return SearchMode.KEYWORD


@dataclass(frozen=True)
class ScopeFilter:
    """A profile-fixed, user-immutable filter.

    The third filter category, between the two that already existed:

    * **system** — the platform's, unconditional (tenant, lifecycle, version);
    * **scope** — the AUTHOR's, and the user cannot edit or remove it;
    * **facet** — the user's, per request.

    Without this a "Songs" profile could only *offer* a level facet and hope the user set
    it, which makes the profile's own definition depend on user behaviour. With it, the
    profile IS its scope.

    Compiles to the same typed clauses as a facet (``term``, ``terms``, ``range``) over a
    bound field, and is reported on the plan with ``source: PROFILE`` and
    ``editable: false, removable: false`` — visible, so a narrow result set is
    explainable, but not adjustable.

    Gated at publish exactly like a facet: the field must be bound for ``FILTER`` and
    exposed by the profile, or the profile is rejected. An unbound scope filter would
    silently widen the profile to its whole lane — the opposite of what the author asked
    for, and invisible.
    """

    filter_id: str
    field_id: str
    operator: str
    value: object

    def as_dict(self) -> dict:
        return {
            "filterId": self.filter_id,
            "fieldId": self.field_id,
            "operator": self.operator,
            "value": self.value,
        }


@dataclass(frozen=True)
class FacetBinding:
    field_id: str
    control: str = "multiselect"  # multiselect | range
    required: bool = False
    #: What the filter panel calls this facet. Optional: without it the facet is named by
    #: its binding's logical name (the schema field's wire name, e.g. ``festival``).
    label: str | None = None


@dataclass(frozen=True)
class SortBinding:
    field_id: str
    default_order: str = "desc"
    required: bool = False


@dataclass(frozen=True)
class InlineCommand:
    """A slash-menu command — FULLY GENERIC.

    A command is ``{command_id, label, aliases, icon, priority, field_ids}``
    where each field id is any ``inline_filter_eligible`` field. The editor
    widget is chosen from the Schema field TYPE, so there are zero
    domain-specific commands in code: a "rights" command is just a command whose
    field ids happen to be rights fields, on a tenant that authored them.
    """

    command_id: str
    label: str
    field_ids: tuple[str, ...]
    kind: str = "searchFilter"
    description: str = ""
    aliases: tuple[str, ...] = ()
    icon: str | None = None
    priority: int = 100

    def as_dict(self) -> dict:
        return {
            "commandId": self.command_id,
            "kind": self.kind,
            "label": self.label,
            "description": self.description,
            "aliases": list(self.aliases),
            "icon": self.icon,
            "priority": self.priority,
            "fieldIds": list(self.field_ids),
        }


@dataclass(frozen=True)
class RankingRule:
    """A typed document boost. No scripts, no raw DSL."""

    rule_id: str
    field_id: str
    operator: str
    value: object
    boost: float = 1.0
    kind: str = "documentBoost"

    def as_dict(self) -> dict:
        return {
            "ruleId": self.rule_id,
            "kind": self.kind,
            "when": {"fieldId": self.field_id, "operator": self.operator, "value": self.value},
            "boost": self.boost,
        }


@dataclass(frozen=True)
class Degradation:
    """One named, user-or-admin-visible reason a profile is not fully intact."""

    kind: DegradationKind
    reason: str
    field_id: str | None = None
    #: The retrieval channel this concerns, when it concerns one. Its own field rather
    #: than reusing ``field_id``: a channel is not a field, and a report keyed by
    #: ``fieldId`` would send a reader looking for a field binding that does not exist.
    channel_id: str | None = None
    feature: str | None = None
    detail: str = ""
    user_visible: bool = False

    def as_dict(self) -> dict:
        return {
            "kind": self.kind.value,
            "fieldId": self.field_id,
            "channelId": self.channel_id,
            "feature": self.feature,
            "reason": self.reason,
            "detail": self.detail,
            "userVisible": self.user_visible,
        }


# ---------------------------------------------------------------------------
# The profile
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SearchProfile:
    """A tenant's search experience. Binds LOGICAL fields, never physical ones."""

    profile_id: str
    tenant_id: str
    name: str
    revision: int = 1
    status: ProfileStatus = ProfileStatus.DRAFT
    description: str = ""
    icon: str | None = None
    allow_user_selection: bool = True
    #: Permission required to SELECT this profile. None ⇒ any authenticated
    #: caller who can search. Never grants data access.
    selection_permission: str | None = None
    allow_user_default: bool = True
    #: Which kinds of document this profile searches, as target names (see
    #: :data:`TARGET_DOCUMENT_KINDS`). Compiled into a ``document_kind`` filter, so
    #: this is the profile's universe: relevance then orders what it admits.
    targets: tuple[str, ...] = ("assets",)
    #: Whether several segments describing ONE instant collapse into one moment row.
    #: Off returns the raw contributors, which is what proves the merge is
    #: lossless; a caller can also defeat it per request.
    merge_moments: bool = True
    #: The maximum span a merged moment may cover, in seconds.
    #:
    #: Interval overlap is transitive — A overlaps B, B overlaps C — so unbounded
    #: merging collapses a chain of consecutive utterances into one asset-length
    #: "moment". This is the bound, and it is on the PROFILE because the right value is
    #: corpus-shaped: 3-second utterances and 5-minute scene summaries want different
    #: numbers, and an operator must be able to retune it without a deploy.
    max_moment_span_seconds: float = DEFAULT_MAX_MOMENT_SPAN_SECONDS
    #: How close two ABUTTING segments' scores must be, relatively, to become one moment.
    #:
    #: Zero disables adjacency merging entirely, leaving strict-overlap merging exactly as
    #: it was. On the profile because the right value is corpus- and encoder-shaped: fixed
    #: -width clip vectors need it, hand-authored scene summaries mostly do not.
    moment_adjacency_score_epsilon: float = DEFAULT_MOMENT_ADJACENCY_SCORE_EPSILON
    #: How large a gap still counts as "back to back", in seconds. Absorbs the sub-frame
    #: seams a windowing encoder leaves between consecutive clips.
    moment_adjacency_gap_seconds: float = DEFAULT_MOMENT_ADJACENCY_GAP_SECONDS
    #: What one row stands for when a vector channel matched — a moment, or an asset.
    #:
    #: On the profile rather than the request. A request-level switch would change what a
    #: row IS between two pages of one result set, and the materialized ordering is cached:
    #: page 2 would be rows of a different shape than page 1.
    semantic_granularity: SemanticGranularity = SemanticGranularity.SEGMENT
    #: Clips one asset may contribute per channel, bounded BEFORE fusion.
    #:
    #: Protects the fusion budget from a heavily-clipped asset. See
    #: :data:`DEFAULT_MAX_CLIPS_PER_ASSET` for why this is not the same knob as
    #: :attr:`max_rows_per_asset`.
    max_clips_per_asset: int = DEFAULT_MAX_CLIPS_PER_ASSET
    #: One channel per index this profile retrieves from.
    #:
    #: ``keyword_fields`` lives on the CHANNEL, not here, because a field is bound in
    #: exactly one projection — a profile-level list could not say which index each
    #: field belonged to.
    channels: tuple[SearchChannel, ...] = ()
    #: Which channels may produce relevance.
    #:
    #: Beside ``channels`` rather than inside ``fusion``: it decides what is RETRIEVED
    #: for ranking, and fusion only ever describes how already-retrieved lanes combine.
    #: A reader looking for "why did this lane not appear" needs to find this next to the
    #: lanes, not one level down in the settings of a stage that never ran.
    retrieval_mode: RetrievalMode = RetrievalMode.CHANNELS
    #: How entities take part, if at all. See :class:`EntitySettings`.
    entities: EntitySettings = field(default_factory=EntitySettings)
    #: Which kinds a search covers by default, and whether the reader may change it.
    scope: ScopePolicy = field(default_factory=ScopePolicy)
    #: Profile-fixed, user-immutable filters.
    scope_filters: tuple[ScopeFilter, ...] = ()
    #: How this profile's channels are fused into one ordering.
    fusion: FusionSettings = field(default_factory=FusionSettings)
    #: Cross-encoder reranking of the fused, diversified rows.
    #:
    #: On the PROFILE rather than in configuration, so enabling it is a profile edit and
    #: not a deploy. Ships disabled: the fused order is already a good answer, and the
    #: latency and cost of a per-query model call should be measured against real traffic
    #: before every search pays for them.
    rerank: RerankSettings = field(default_factory=RerankSettings)
    #: Diversity cap: how many rows one asset may contribute.
    #:
    #: Applied when the result set is MATERIALIZED, never per page — applied per page,
    #: page 2 would show exactly the rows page 1 suppressed.
    max_rows_per_asset: int = DEFAULT_MAX_ROWS_PER_ASSET
    #: Whether the search bar offers the user a **Semantic** toggle.
    #:
    #: Only meaningful when a vector channel exists: a lexical-only profile has no
    #: semantic half for the toggle to switch on, so offering one would be a control with
    #: nothing behind it. Forced off by :func:`executable_view` when
    #: :attr:`search_mode` has no semantic half, and reported as a degradation rather
    #: than silently ignored, because "the toggle vanished" and "the toggle does nothing"
    #: look identical to the operator who set it.
    show_semantic_toggle: bool = False
    #: The semantic state that applies when the request does not choose one — and the
    #: state that is FORCED when :attr:`show_semantic_toggle` is off.
    #:
    #: Exists because hiding the toggle used to mean "semantic off", silently and by
    #: omission: the effective state came from the request body alone, so a profile that
    #: withheld the switch retrieved keyword-only no matter what its channels were. For a
    #: provider-backed profile that is not a preference but a broken profile — the
    #: knowledge base is the only lane, and off retrieves nothing at all.
    #:
    #: Two settings rather than a tri-state: "is the control offered" and "what does it
    #: start as" are independent questions, and an operator answers them separately —
    #: shown-and-on, shown-and-off, hidden-and-always-on and hidden-and-always-off are all
    #: configurations someone wants.
    semantic_default: bool = False
    syntax: SyntaxPolicy = field(default_factory=SyntaxPolicy)
    facets: tuple[FacetBinding, ...] = ()
    sorts: tuple[SortBinding, ...] = ()
    inline_commands: tuple[InlineCommand, ...] = ()
    ranking_rules: tuple[RankingRule, ...] = ()
    #: Fields eligible for value suggestions.
    suggest_field_ids: tuple[str, ...] = ()
    #: Populated by validate(); non-empty implies published_degraded or blocked.
    degradations: tuple[Degradation, ...] = ()
    is_tenant_default: bool = False

    @property
    def is_executable(self) -> bool:
        return self.status in EXECUTABLE_STATUSES

    @property
    def search_mode(self) -> SearchMode:
        """DERIVED from the declared channels, never stored.

        A stored setting beside the channels would let two things claim to decide the
        same fact, and a disagreement would be invisible: the profile would say
        ``hybrid`` while retrieving lexically only, or ``keyword`` while a vector channel
        quietly ran.
        """
        return derive_search_mode(self.channels)

    @property
    def keyword_fields(self) -> tuple[KeywordFieldBinding, ...]:
        """Every lexical channel's keyword fields, flattened, in channel order.

        A convenience for the publish gates and the capability report, which ask "is any
        text searchable at all" without caring which index. Anything COMPILING a clause
        must go per channel instead — that is the whole reason these moved onto channels.
        """
        return tuple(b for c in self.channels if c.is_lexical for b in c.keyword_fields)

    @property
    def offers_semantic_toggle(self) -> bool:
        """Whether the search bar should render the Semantic toggle at all.

        Both halves matter: the profile has to HAVE a semantic half, and the operator has
        to have chosen to expose the switch for it.
        """
        return self.search_mode in SEMANTIC_MODES and self.show_semantic_toggle

    def channel(self, channel_id: str) -> SearchChannel | None:
        return next((c for c in self.channels if c.channel_id == channel_id), None)

    def syntax_for(self, channel: SearchChannel | None) -> SyntaxPolicy:
        """The grammar a channel parses its query under: its override, else the profile's."""
        return channel.syntax if channel is not None and channel.syntax is not None else self.syntax

    def lexical_channels(self) -> tuple[SearchChannel, ...]:
        return tuple(c for c in self.channels if c.is_lexical)

    def vector_channels(self) -> tuple[SearchChannel, ...]:
        return tuple(c for c in self.channels if c.is_vector)

    def provider_channels(self) -> tuple[SearchChannel, ...]:
        return tuple(c for c in self.channels if c.is_provider)

    def entity_channels(self) -> tuple[SearchChannel, ...]:
        """Channels that retrieve ENTITY documents, identified by their projection.

        Keyed on the projection rather than the channel id because the id is operator
        chosen and a tenant may name the channel anything; the projection is the contract
        (``entity`` is the entity read model).
        """
        return tuple(c for c in self.channels if c.projection == ENTITY_PROJECTION)

    def semantic_channels(self) -> tuple[SearchChannel, ...]:
        return tuple(c for c in self.channels if c.is_semantic)

    @property
    def is_provider_exclusive(self) -> bool:
        """Whether a provider channel is this profile's only source of relevance."""
        return self.retrieval_mode is RetrievalMode.PROVIDER

    def relevance_channels(self) -> tuple[SearchChannel, ...]:
        """The channels allowed to produce ranked rows for this profile.

        Everything in ``channels`` under the default mode. Under ``provider`` mode the
        provider channels PLUS the entity rail — and an empty tuple when the profile
        declares no provider, which the query path reports as retrieving nothing rather
        than quietly falling back to the lanes the operator excluded.

        The entity rail is exempt because provider exclusivity is a claim about the ASSET
        rail: a managed knowledge base embeds this tenant's viewing proxies, so it can
        rank assets and moments and cannot rank an entity document at all. Demoting the
        entity channel to a constraint lane therefore did not hand its job to the
        provider, it deleted the job — the `#` picker's name lookup returned nothing on
        every provider-backed profile while the counts still reported the entity matched,
        and the entity rail could never render. The two rails stay separate and are never
        fused, so ranking them independently is the design, not a leak.
        """
        if self.is_provider_exclusive:
            return self.provider_channels() + self.entity_channels()
        return self.channels

    def constraint_channels(self) -> tuple[SearchChannel, ...]:
        """Channels that run only to decide which documents the user's filters admit.

        Empty under the default mode, where every channel already applies the filters to
        its own retrieval. Under ``provider`` mode the LEXICAL channels, because a
        provider lane cannot evaluate a facet clause: it is asked for the nearest
        embeddings to a query and answers exactly that. Their rows are never ranked or
        returned — only the identities they admit are used, to intersect the provider's.

        The entity channel is excluded: `relevance_channels` ranks it, and a channel that
        is both would have its entity ids intersected against the provider's asset ids and
        admit nothing.
        """
        if not self.is_provider_exclusive:
            return ()
        return tuple(c for c in self.lexical_channels() if c not in self.entity_channels())

    def available_scopes(self) -> tuple[str, ...]:
        """The scopes this profile can actually serve, DERIVED from its channels (3).

        ``entities`` needs a channel on the entity projection; ``assets`` needs one on any
        other projection. ``all`` is always available: it means every side the profile has,
        so on a one-sided profile it is that side. Derived rather than stored, so it can
        never disagree with the channels the way a stored ``enabled`` flag did.
        """
        projections = {c.projection for c in self.channels}
        has_entities = "entity" in projections
        has_assets = bool(projections - {"entity"})
        scopes = ["all"]
        if has_assets:
            scopes.append("assets")
        if has_entities:
            scopes.append("entities")
        return tuple(scopes)

    def projections(self) -> tuple[str, ...]:
        """Every projection this profile retrieves from, in channel order, deduplicated."""
        seen: list[str] = []
        for channel in self.channels:
            if channel.projection not in seen:
                seen.append(channel.projection)
        return tuple(seen)

    def bound_field_ids(self) -> set[str]:
        """Every logical field this profile references, across all operations."""
        ids: set[str] = set()
        ids.update(b.field_id for b in self.keyword_fields)
        ids.update(b.field_id for b in self.facets)
        ids.update(b.field_id for b in self.sorts)
        ids.update(self.suggest_field_ids)
        ids.update(r.field_id for r in self.ranking_rules)
        ids.update(f.field_id for f in self.scope_filters)
        for command in self.inline_commands:
            ids.update(command.field_ids)
        return ids


# ---------------------------------------------------------------------------
# Validation — the publish gate
# ---------------------------------------------------------------------------

#: Which schema capability each profile binding requires. A profile may narrow a
#: capability but never elevate it, so binding a field whose capability is off is
#: an elevation attempt and is rejected.
_CAPABILITY_FOR_FEATURE: dict[str, str] = {
    "keyword": "keyword_eligible",
    "facet": "facet_eligible",
    "sort": "sortable",
    "suggest": "value_suggest_eligible",
    "inlineCommand": "inline_filter_eligible",
}

#: Features the Schema ceiling deliberately does NOT govern.
#:
#: The ceiling exists to stop a profile ELEVATING a field into a control the schema never
#: sanctioned exposing. A scope filter exposes nothing: it is invisible, non-removable, and
#: only ever NARROWS what the profile searches, so there is no elevation to refuse. It still
#: has to be bound for ``FILTER``, and that check is required — an unbound scope filter
#: WIDENS the profile to its whole lane, which is the one direction that matters here.
#:
#: Named rather than left to fall through the map's ``None`` branch, which read the absence
#: as "no capability declares this" and blocked every profile carrying a scope filter with
#: `capabilityNotDeclared` naming a capability that does not exist.
_FEATURES_WITHOUT_A_CAPABILITY_CEILING: frozenset[str] = frozenset({"scopeFilter"})


def _capability_allows(capabilities: dict, field_id: str, feature: str) -> bool:
    """Whether the Schema-declared ceiling permits a profile to use a feature."""
    if feature in _FEATURES_WITHOUT_A_CAPABILITY_CEILING:
        return True
    entry = capabilities.get(field_id)
    if entry is None:
        return False
    attr = _CAPABILITY_FOR_FEATURE.get(feature)
    if attr is None:
        return False
    value = entry.get(attr)
    if attr == "keyword_eligible":
        return value in {"exactOnly", "fullText"}
    return bool(value)


#: BM25F rejects a field weight below 1.0 outright. Verified against the live
#: cluster (OpenSearch 3.3.0): ``["label^0.5", "notes"]`` answers
#: ``400 weight must be greater or equal to 1``.
#:
#: The OpenSearch docs claim values "between 0.0 and 1.0 decrease the field's
#: relevance" — they are wrong, and Elastic's ``>= 1.0`` rule is the accurate one.
#: Pinned as a constant so the floor is not re-derived from documentation.
MIN_KEYWORD_WEIGHT = 1.0

#: The mapping type ``combined_fields`` requires of every field it scores terms against.
#:
#: A ``keyword`` field is unanalyzed, and ``combined_fields`` rejects the WHOLE request
#: rather than skipping that one clause — so a single wrongly-bound field takes every
#: search the profile serves offline. ``multi_match`` tolerated it and quietly matched
#: only exact whole-value hits, which is why this stayed reachable and unnoticed until
#: a later change altered the query shape.
KEYWORD_QUERY_MAPPING_TYPE = "text"

#: ``indices.query.bool.max_clause_count`` — OpenSearch's default.
#:
#: Restated rather than read from the cluster: this gate runs at publish, and authoring
#: must not call the search cluster to decide whether a profile is valid. A cluster tuned
#: BELOW the default would still 400, which is why a profile is checked against a budget
#: it must fit inside rather than against the exact configured number.
MAX_CLAUSE_BUDGET = 1024


def _validate_keyword_capacity(
    profile: SearchProfile, bindings: BindingSet
) -> tuple[bool, list[Degradation]]:
    """Gate what ``combined_fields`` refuses outright, PER CHANNEL.

    Returns ``(blocked, degradations)``. Neither failure produces a missing clause — both
    are a 400 on the entire search — so both BLOCK, on the same reasoning as the weight
    floor: a profile that cannot serve any query at all must not be selectable.

    **Both checks are per channel, because both are facts about one compiled clause.** Each
    lexical channel compiles its own ``combined_fields`` against its own index, so:

    * the analyzed-``text`` requirement has to be checked against the projection the clause
      will actually run against — checked against another projection the field is simply
      absent, and the check silently passes;
    * the clause budget is one channel's ``fields x maxTerms``, not the flattened total
      across every channel. Counting the flat total refuses profiles that would work,
      which is the recoverable direction but still the wrong model.

    The query builder applies the same rule again one layer down, by omitting the field and
    naming it in the plan. That is not duplication. This gate is what stops the profile
    being published; that one is what stops a profile stored BEFORE this gate existed
    from taking search offline.
    """
    degradations: list[Degradation] = []
    blocked = False

    for channel in profile.lexical_channels():
        projection = bindings.of(channel.projection)
        for kb in channel.keyword_fields:
            binding = projection.get(kb.field_id)
            if binding is None:
                # Unbound in THIS channel's projection, which the coverage check already
                # reports as `projectionBindingMissing` against this channel. Saying the
                # same thing a second way would make the real cause harder to find.
                continue
            target = binding.field_for(Operation.KEYWORD)
            # The parent's mapping type is not sufficient on its own: a ``text`` field's
            # ``.keyword`` sub-field is an unanalyzed leaf, so binding THAT for term scoring
            # fails in exactly the same way while looking entirely correct in the mapping.
            if binding.mapping_type != KEYWORD_QUERY_MAPPING_TYPE or (
                target is not None and target.endswith(".keyword")
            ):
                blocked = True
                degradations.append(
                    Degradation(
                        kind=DegradationKind.FIELD_NOT_PROVISIONED,
                        reason="keywordFieldNotAnalyzed",
                        field_id=kb.field_id,
                        channel_id=channel.channel_id,
                        feature="keyword",
                        detail=(
                            f"{kb.field_id!r} scores terms against {target!r} in "
                            f"{channel.projection!r}, mapped {binding.mapping_type!r}; term "
                            f"scoring needs an analyzed {KEYWORD_QUERY_MAPPING_TYPE!r} field "
                            "and rejects the whole query otherwise"
                        ),
                        user_visible=True,
                    )
                )

        # Clause budget. Both numbers are the profile's own, so the product is
        # knowable at publish — whereas exceeding it 400s at QUERY time, for the user, with
        # nothing in the error naming the profile that caused it.
        #
        # ``terms x fields`` is an UPPER bound and not the exact count: one `combined_fields`
        # clause covers a whole group's terms, so the number the cluster actually counts is
        # lower. Deliberately conservative — a gate that rejects a profile which would have
        # worked is recoverable by lowering ``maxTerms``, while one that lets a 400 through is
        # not. At the default 20 terms the bound still permits 51 weighted fields, which no
        # real profile comes near.
        field_count = len(channel.keyword_fields)
        # The channel's EFFECTIVE grammar: an override with a higher `maxTerms` must not slip
        # past a budget computed from the profile's.
        max_terms = profile.syntax_for(channel).max_terms
        estimate = field_count * max_terms
        if field_count and estimate > MAX_CLAUSE_BUDGET:
            blocked = True
            degradations.append(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_ENABLED,
                    reason="clauseBudgetExceeded",
                    channel_id=channel.channel_id,
                    feature="keyword",
                    detail=(
                        f"channel {channel.channel_id!r} weights {field_count} keyword "
                        f"fields x maxTerms {max_terms} = {estimate} clauses, "
                        f"past the {MAX_CLAUSE_BUDGET} the cluster accepts; lower maxTerms or "
                        "weight fewer fields"
                    ),
                    user_visible=True,
                )
            )

    return blocked, degradations


def _validate_targets_and_weights(profile: SearchProfile) -> tuple[bool, list[Degradation]]:
    """Gate the profile's universe and its per-kind mix. Returns ``(blocked, degradations)``.

    Checked at PUBLISH rather than at query time, like every other gate here: a
    profile whose targets resolve to nothing answers every query with zero hits, which
    is indistinguishable from an empty index.
    """
    degradations: list[Degradation] = []
    blocked = False

    kinds, unknown = document_kinds_for(profile.targets)
    for target in unknown:
        degradations.append(
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="unknownProfileTarget",
                feature="target",
                detail=(
                    f"target {target!r} matches no document kind; known targets are "
                    f"{', '.join(sorted(TARGET_DOCUMENT_KINDS))}"
                ),
                user_visible=True,
            )
        )
    if not kinds:
        # No universe at all. Blocking, because the alternative is a profile that
        # returns nothing for every query while reporting itself healthy.
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="noTargetableDocumentKind",
                feature="target",
                detail="the profile declares no target that maps to a document kind",
                user_visible=True,
            )
        )

    merge_blocked, merge_degradations = _validate_moment_merge(profile)
    blocked = blocked or merge_blocked
    degradations.extend(merge_degradations)

    # Unconditional: the clip cap reaches the query path through semantic_granularity, not
    # through merge_moments. See _validate_clip_cap.
    clip_blocked, clip_degradations = _validate_clip_cap(profile)
    blocked = blocked or clip_blocked
    degradations.extend(clip_degradations)

    return blocked, degradations


def _validate_moment_merge(profile: SearchProfile) -> tuple[bool, list[Degradation]]:
    """Gate the moment-merge span. Returns ``(blocked, degradations)``.

    Both failures are silent at query time, which is why they are BLOCKING here rather
    than degradations: a non-positive span leaves merging switched on and merging
    nothing, and a span past the ceiling collapses a whole asset into one row. Neither
    raises anything — both just return a differently-shaped list of results.
    """
    if not profile.merge_moments:
        # An unused threshold is not a defect. Validating it anyway would block a
        # profile over a number that never reaches the query path.
        return False, []

    # NON-FINITE FIRST, because every check below is a `<` or `>` comparison and both are
    # `False` for `NaN` — so a `NaN` passes the floor AND the ceiling of whichever setting
    # holds it and reaches the query path, where `int(value * 1000)` in `_merge_temporally`
    # raises `ValueError` for a span or a gap (every search 500s, from a stored config
    # value) and `x <= NaN` silently disables adjacency merging for the epsilon.
    #
    # Mirrored from the config domain deliberately. This is the side that re-validates a
    # PROJECTED profile, and the projection is a separate door into the merge — a gate on
    # the publishing side only means an unvalidated value arrives through whichever door
    # lacks it. `str(nan)` round-trips through DynamoDB as `'nan'`, so the projection can
    # carry one.
    for field_name, value in (
        ("maxMomentSpanSeconds", profile.max_moment_span_seconds),
        ("momentAdjacencyScoreEpsilon", profile.moment_adjacency_score_epsilon),
        ("momentAdjacencyGapSeconds", profile.moment_adjacency_gap_seconds),
    ):
        if not math.isfinite(value):
            return True, [
                Degradation(
                    kind=DegradationKind.TARGET_UNAVAILABLE,
                    reason="momentMergeSettingNotFinite",
                    feature="merge",
                    detail=(
                        f"{field_name} is {value}, which is not a finite number. No range "
                        "check can reject it — every comparison against NaN is false — so "
                        "it would reach the query path and either fail every search or "
                        "disable merging while reporting it enabled"
                    ),
                    user_visible=True,
                )
            ]

    span = profile.max_moment_span_seconds
    if span <= 0:
        return True, [
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="momentSpanNotPositive",
                feature="merge",
                detail=(
                    f"maxMomentSpanSeconds {span} is not positive, so no two segments "
                    "could ever merge while merging reports itself enabled; disable "
                    "merging instead"
                ),
                user_visible=True,
            )
        ]
    if span > MAX_MOMENT_SPAN_CEILING_SECONDS:
        return True, [
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="momentSpanExceedsCeiling",
                feature="merge",
                detail=(
                    f"maxMomentSpanSeconds {span} exceeds the "
                    f"{MAX_MOMENT_SPAN_CEILING_SECONDS} second ceiling; a span this long "
                    "merges a whole asset into one moment, which is asset collapsing "
                    "under another name"
                ),
                user_visible=True,
            )
        ]

    epsilon = profile.moment_adjacency_score_epsilon
    if epsilon < 0:
        return True, [
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="momentAdjacencyEpsilonNegative",
                feature="merge",
                detail=(
                    f"momentAdjacencyScoreEpsilon {epsilon} is negative. It is a relative "
                    "distance, so a negative value can never be satisfied — adjacency "
                    "merging would report itself enabled and join nothing. Use 0 to "
                    "disable it explicitly"
                ),
                user_visible=True,
            )
        ]
    if epsilon > MAX_MOMENT_ADJACENCY_SCORE_EPSILON:
        return True, [
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="momentAdjacencyEpsilonExceedsCeiling",
                feature="merge",
                detail=(
                    f"momentAdjacencyScoreEpsilon {epsilon} exceeds the "
                    f"{MAX_MOMENT_ADJACENCY_SCORE_EPSILON} ceiling. Past it, any two "
                    "abutting segments count as agreeing however far apart their scores "
                    "are, which chains adjacent segments through a whole asset — the "
                    "runaway the strict-overlap rule exists to prevent"
                ),
                user_visible=True,
            )
        ]

    gap = profile.moment_adjacency_gap_seconds
    if gap < 0:
        return True, [
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="momentAdjacencyGapNegative",
                feature="merge",
                detail=(
                    f"momentAdjacencyGapSeconds {gap} is negative, which would require "
                    "two segments to OVERLAP before counting as adjacent — a rule already "
                    "covered by overlap merging, leaving adjacency doing nothing"
                ),
                user_visible=True,
            )
        ]
    if gap > MAX_MOMENT_ADJACENCY_GAP_SECONDS:
        return True, [
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="momentAdjacencyGapExceedsCeiling",
                feature="merge",
                detail=(
                    f"momentAdjacencyGapSeconds {gap} exceeds the "
                    f"{MAX_MOMENT_ADJACENCY_GAP_SECONDS} second ceiling; a gap longer than "
                    "a shot asserts a continuity between two moments that the data does "
                    "not show"
                ),
                user_visible=True,
            )
        ]

    return False, []


def _validate_clip_cap(profile: SearchProfile) -> tuple[bool, list[Degradation]]:
    """Gate the per-asset clip cap. Returns ``(blocked, degradations)``.

    SEPARATE FROM MERGE, and unconditional, because the cap is not a merge setting.
    ``max_clips_per_asset`` is applied by ``expand_to_moments`` during vector retrieval,
    which is gated on ``semantic_granularity`` — a different field from ``merge_moments``.
    These two checks used to live inside :func:`_validate_moment_merge`, behind its
    ``if not profile.merge_moments: return False, []`` early exit, so a profile that turned
    merging off could publish ``maxClipsPerAsset: 0`` and pass validation while every
    vector channel retrieved its whole result and then sliced it to nothing — the exact
    silent failure the first degradation below describes.

    ``feature`` stays ``"merge"`` so the reasons a client already knows do not change.
    """
    clips = profile.max_clips_per_asset
    if clips < 1:
        return True, [
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="maxClipsPerAssetNotPositive",
                feature="merge",
                detail=(
                    f"maxClipsPerAsset {clips} admits no clips at all, so every vector "
                    "channel would retrieve and then discard its whole result — semantic "
                    "search would report itself available and return nothing"
                ),
                user_visible=True,
            )
        ]
    if clips > MAX_CLIPS_PER_ASSET_CEILING:
        return True, [
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="maxClipsPerAssetExceedsCeiling",
                feature="merge",
                detail=(
                    f"maxClipsPerAsset {clips} exceeds the {MAX_CLIPS_PER_ASSET_CEILING} "
                    "ceiling; one asset could then fill the whole fusion depth on its own "
                    "and starve every other channel of the slots it needed to be fused"
                ),
                user_visible=True,
            )
        ]
    return False, []


def _validate_fusion(profile: SearchProfile) -> tuple[bool, list[Degradation]]:
    """Gate the fusion settings.

    Every arm here BLOCKS. That is a deliberate departure from how an unbound
    ``ranking_rules`` field is handled — that one only degrades, on the reasoning that
    it changes ordering rather than correctness — and the difference is what the operator
    can do about it:

    * a ranking rule becomes unbound because a *projection* changed, which is outside the
      authoring document and often outside the operator's control, so blocking the whole
      profile over external drift would take search offline for something they did not
      do;
    * every fault below is a value in the SAME document the author is editing, fixable
      in the edit that triggered the gate.

    Blocking an authoring typo is cheap. Blocking on external drift is not.
    """
    fusion = profile.fusion
    degradations: list[Degradation] = []
    blocked = False

    if fusion.strategy is FusionStrategy.CONVEX_COMBINATION:
        # The strategy is IMPLEMENTED (`fusion.convex_combination`) but nothing selects
        # it yet, so honouring the setting would mean running RRF while the profile says
        # convex combination. A setting that silently does something else is worse than
        # one that is refused: both orderings look plausible, so the operator has no way
        # to detect which ran. Delete this arm when the selection is wired.
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="fusionStrategyNotExecutable",
                feature="fusion",
                detail=(
                    f"fusion strategy {fusion.strategy.value!r} is not executed yet; "
                    "publishing it would run reciprocal-rank fusion while the profile "
                    "claims otherwise, and both orderings look plausible"
                ),
                user_visible=True,
            )
        )

    if fusion.strategy is FusionStrategy.RRF and fusion.rrf_k <= 0:
        # Only gated where it is READ, on the same reasoning as the merge span: blocking
        # a convex-combination profile over a number no query path consumes would refuse
        # a profile for a value that cannot affect it. Switching strategy back to `rrf`
        # goes through publish, so a bad `rrf_k` still cannot reach retrieval.
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="rrfKNotPositive",
                feature="fusion",
                detail=(
                    f"rrfK {fusion.rrf_k} is not positive; at rank 1 it divides by zero "
                    "or goes negative, which does not fail — it silently INVERTS the "
                    "ordering, so the worst matches come first and nothing looks broken"
                ),
                user_visible=True,
            )
        )

    if fusion.depth < 1:
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="fusionDepthNotPositive",
                feature="fusion",
                detail=(
                    f"fusion depth {fusion.depth} materializes no rows, so every query "
                    "returns nothing while the profile reports a retrieval bound — "
                    "indistinguishable from an empty index"
                ),
                user_visible=True,
            )
        )
    elif fusion.depth > MAX_FUSION_DEPTH:
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="fusionDepthExceedsCeiling",
                feature="fusion",
                detail=(
                    f"fusion depth {fusion.depth} exceeds the {MAX_FUSION_DEPTH} row "
                    "ceiling; under a relevance sort the fused set is materialized, so "
                    "depth bounds what one query writes and stores, not just its latency"
                ),
                user_visible=True,
            )
        )

    declared = {c.channel_id for c in profile.channels}
    for channel_id in sorted(fusion.channel_weights):
        if channel_id not in declared:
            blocked = True
            degradations.append(
                Degradation(
                    kind=DegradationKind.STRATEGY_UNAVAILABLE,
                    reason="channelWeightUnknownChannel",
                    channel_id=channel_id,
                    feature="fusion",
                    detail=(
                        f"channel weight names {channel_id!r}, which this profile does "
                        "not declare, so the weight is inert — the profile fuses evenly "
                        "while reporting a tuned value that did nothing"
                    ),
                    user_visible=True,
                )
            )

    if profile.max_rows_per_asset < 1:
        # Zero suppresses every row of every asset, so the result set is empty while the
        # plan reports a diversity policy that "worked". Negative is the same with a
        # number nobody can reason about.
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="maxRowsPerAssetNotPositive",
                feature="diversity",
                detail=(
                    f"maxRowsPerAsset {profile.max_rows_per_asset} suppresses every row, "
                    "so the search returns nothing while reporting a diversity cap that "
                    "appears to be working"
                ),
                user_visible=True,
            )
        )

    rerank = profile.rerank
    if rerank.enabled and not rerank.model_ref:
        # A stage switched on with nothing to call. It would report `requested: true` and
        # then reorder nothing — indistinguishable in the response from a model that ran and
        # happened to agree with the fused order.
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="rerankModelNotSet",
                feature="rerank",
                detail=(
                    "rerank is enabled with no modelRef, so the stage has nothing to call "
                    "and would leave the fused order untouched while reporting that it ran"
                ),
                user_visible=True,
            )
        )

    if rerank.enabled and rerank.depth < 1:
        # Zero reranks nothing while reporting a stage that ran. Gated only when ENABLED,
        # on the `rrf_k` precedent: refusing a profile over a number no query path reads
        # would block an edit for a value that cannot affect it.
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="rerankDepthNotPositive",
                feature="rerank",
                detail=(
                    f"rerank depth {rerank.depth} reads no rows, so the stage reorders "
                    "nothing while reporting that it ran"
                ),
                user_visible=True,
            )
        )

    if rerank.enabled and rerank.depth > profile.fusion.depth:
        # The fused set is the rerank's whole input, so a deeper rerank cannot reach rows
        # that do not exist. It is not merely inert: `rerankedThrough` would report a depth
        # past the end of the ordering, which reads as "the top 300 are reranked" when only
        # `fusion.depth` rows were ever ranked at all.
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="rerankDepthExceedsFusionDepth",
                feature="rerank",
                detail=(
                    f"rerank depth {rerank.depth} is deeper than the fused set it reads "
                    f"({profile.fusion.depth}); the extra depth cannot reach rows that were "
                    "never fused, and the plan would report reranking past the end of the "
                    "ordering"
                ),
                user_visible=True,
            )
        )

    if rerank.enabled and rerank.timeout_ms < 1:
        # No budget at all means the stage is abandoned before its first batch returns,
        # every time — a configuration that guarantees the degradation it exists to avoid.
        blocked = True
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="rerankTimeoutNotPositive",
                feature="rerank",
                detail=(
                    f"rerank timeoutMs {rerank.timeout_ms} abandons the stage before any "
                    "batch can return, so every query would degrade to the fused order "
                    "while the profile reports reranking as enabled"
                ),
                user_visible=True,
            )
        )

    return blocked, degradations


def _validate_scope(profile: SearchProfile) -> tuple[bool, list[Degradation]]:
    """Gate the scope policy (3). Returns ``(blocked, degradations)``.

    A default scope no channel can serve BLOCKS: the results page would open on a rail that
    can only ever be empty, for every query, and look like an empty library. A value in the
    same document the author is editing, so blocking costs one edit.
    """
    default = profile.scope.default_scope.value
    if default in profile.available_scopes():
        return False, []
    return True, [
        Degradation(
            kind=DegradationKind.TARGET_UNAVAILABLE,
            reason="defaultScopeUnavailable",
            feature="scope",
            detail=(
                f"scope.defaultScope {default!r} needs a channel this profile does not declare; "
                f"available: {', '.join(profile.available_scopes())}"
            ),
            user_visible=True,
        )
    ]


def _validate_search_mode(profile: SearchProfile) -> tuple[bool, list[Degradation]]:
    """Gate the DERIVED retrieval mode against the read paths that exist.

    The mode is no longer configured — it follows from which channels the profile
    declares — so these degradations now describe a consequence of the
    channel set rather than a setting an author picked. The remedies changed with it:
    "choose hybrid" became "declare a vector channel".

    Returns ``(blocked, degradations)``. The two semantic modes resolve DIFFERENTLY
    on purpose, because they have different valid subsets:

    * ``hybrid`` degrades. Its keyword half genuinely runs, which is exactly the
      per-feature ``published_degraded`` case the D.3 contract exists for — so the
      profile stays usable and the missing half is NAMED on every search rather
      than quietly serving keyword results under a hybrid label.
    * ``embedding`` blocks. There is no subset to fall back on, and a profile that
      answers every query with nothing is indistinguishable from an empty index.

    A toggle configured outside a semantic mode is reported too. It is not
    blocking — every search still works — but an operator who ticked it must not be
    left thinking a control they cannot see is live.
    """
    degradations: list[Degradation] = []

    if profile.search_mode in SEMANTIC_MODES and not semantic_is_executable(profile):
        if profile.search_mode is SearchMode.EMBEDDING:
            return True, [
                Degradation(
                    kind=DegradationKind.STRATEGY_UNAVAILABLE,
                    reason="embeddingRetrievalUnavailable",
                    feature="retrieval",
                    detail=(
                        "this profile declares only vector channels, and the vector read "
                        "path does not exist yet; there is no lexical half to fall back "
                        "on, so it cannot serve a query at all. Declare a lexical channel "
                        "as well, or remove the vector channels"
                    ),
                    user_visible=True,
                )
            ]
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="semanticHalfUnavailable",
                feature="retrieval",
                detail=(
                    "this profile declares a vector channel and the vector read path does "
                    "not exist yet; the lexical channels serve every search and each one "
                    "names this omission"
                ),
                user_visible=True,
            )
        )

    if profile.show_semantic_toggle and profile.search_mode not in SEMANTIC_MODES:
        degradations.append(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason="semanticToggleWithoutSemanticMode",
                feature="retrieval",
                detail=(
                    f"the declared channels derive to {profile.search_mode.value!r}, which "
                    "has no semantic half, so the Semantic toggle is not offered; declare "
                    "a vector channel to expose it"
                ),
            )
        )

    return False, degradations


def validate_profile(
    profile: SearchProfile,
    *,
    bindings: BindingSet,
    capabilities: dict[str, dict] | None = None,
) -> tuple[ProfileStatus, tuple[Degradation, ...]]:
    """Resolve a profile's publishable status against real bindings.

    Returns ``(status, degradations)``:

    * a **required** binding that is unavailable ⇒ ``BLOCKED`` — the profile is
      neither selectable nor executable;
    * an **optional** binding that is unavailable ⇒ ``PUBLISHED_DEGRADED`` — the
      profile executes with the valid subset and the plan names what was dropped;
    * everything intact ⇒ ``PUBLISHED``.

    Every degradation names the field and the reason. A profile is never
    published with an unnamed omission, because that is indistinguishable from a
    working facet that happens to be empty — Bug 1's exact signature.
    """
    caps = capabilities or {}
    degradations: list[Degradation] = []
    blocked = False

    target_blocked, target_degradations = _validate_targets_and_weights(profile)
    blocked = blocked or target_blocked
    degradations.extend(target_degradations)

    mode_blocked, mode_degradations = _validate_search_mode(profile)
    blocked = blocked or mode_blocked
    degradations.extend(mode_degradations)

    fusion_blocked, fusion_degradations = _validate_fusion(profile)
    blocked = blocked or fusion_blocked
    degradations.extend(fusion_degradations)

    scope_blocked, scope_degradations = _validate_scope(profile)
    blocked = blocked or scope_blocked
    degradations.extend(scope_degradations)

    def _capability_blocked(field_id: str, feature: str, required: bool, channel_id=None) -> bool:
        """Report a capability the schema never declared. Returns whether to stop here.

        Checked before physical coverage because binding a field Schema did not declare for
        this feature is an ELEVATION ATTEMPT, not a coverage gap, and reporting it as
        "unbound" would send an administrator to fix the wrong thing.
        """
        nonlocal blocked
        if caps and not _capability_allows(caps, field_id, feature):
            degradations.append(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_ENABLED,
                    reason="capabilityNotDeclared",
                    field_id=field_id,
                    channel_id=channel_id,
                    feature=feature,
                    detail=f"schema does not declare {field_id!r} eligible for {feature}",
                )
            )
            if required:
                blocked = True
            return True
        return False

    def _check(field_id: str, feature: str, operation: Operation, required: bool) -> None:
        """Coverage for a PROFILE-LEVEL field: bound in ANY projection is enough.

        Facets, sorts, suggestions and scope filters are dispatched per channel and their
        results merged, so a field bound in one projection works there and contributes
        nothing elsewhere. Requiring every projection to bind it would refuse legitimate
        controls; requiring none would expose controls nothing can answer.
        """
        nonlocal blocked
        if _capability_blocked(field_id, feature, required):
            return
        if bindings.resolve_any(field_id, operation) is None:
            degradations.append(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=field_id,
                    feature=feature,
                    detail=(
                        f"{field_id!r} is not bound for {operation.value} in any of "
                        f"{list(bindings.projections())}"
                    ),
                )
            )
            if required:
                blocked = True

    def _check_in_channel(channel, field_id: str, required: bool) -> bool:
        """Coverage for a CHANNEL's keyword field, in that channel's projection ONLY.

        Returns whether the field is usable there. A clause compiled against the wrong
        index either matches nothing or fails the request outright, so borrowing another
        projection's binding would be worse than reporting the field missing — which is
        exactly why this cannot use :func:`_check`.
        """
        nonlocal blocked
        if _capability_blocked(field_id, "keyword", required, channel_id=channel.channel_id):
            return False
        projection = bindings.of(channel.projection)
        if projection.resolve(field_id, Operation.KEYWORD) is None:
            degradations.append(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=field_id,
                    channel_id=channel.channel_id,
                    feature="keyword",
                    detail=(
                        f"{field_id!r} is not bound for keyword in "
                        f"{channel.projection!r} revision {projection.revision}, which "
                        f"channel {channel.channel_id!r} reads"
                    ),
                )
            )
            if required:
                blocked = True
            return False
        return True

    # A keyword weight below the BM25F floor fails the ENTIRE request, not one
    # clause, so it blocks rather than degrades — the same reasoning as
    # `noUsableKeywordField` below. Today's `multi_match` tolerates a fractional
    # boost, which is precisely why this is gated before the query shape changes.
    for channel in profile.lexical_channels():
        for kb in channel.keyword_fields:
            if kb.boost < MIN_KEYWORD_WEIGHT:
                blocked = True
                degradations.append(
                    Degradation(
                        kind=DegradationKind.FIELD_NOT_ENABLED,
                        reason="keywordWeightBelowMinimum",
                        field_id=kb.field_id,
                        channel_id=channel.channel_id,
                        feature="keyword",
                        detail=(
                            f"weight {kb.boost} is below the minimum of "
                            f"{MIN_KEYWORD_WEIGHT}; scoring rejects it and every query "
                            "would fail"
                        ),
                        user_visible=True,
                    )
                )

    capacity_blocked, capacity_degradations = _validate_keyword_capacity(profile, bindings)
    blocked = blocked or capacity_blocked
    degradations.extend(capacity_degradations)

    # Keyword coverage is per CHANNEL, against the projection that channel reads.
    #
    # `usable_by_channel` is collected here rather than derived afterwards from the
    # degradation list: a field can be healthy in one channel and missing in another, so a
    # verdict keyed only by field id cannot express the answer — which is precisely the bug
    # this replaced, where one projection's bindings condemned every other channel's fields.
    usable_by_channel: dict[str, int] = {}
    for channel in profile.lexical_channels():
        usable = 0
        for kb in channel.keyword_fields:
            if _check_in_channel(channel, kb.field_id, kb.required):
                usable += 1
        usable_by_channel[channel.channel_id] = usable
    for fb in profile.facets:
        _check(fb.field_id, "facet", Operation.FACET, fb.required)
    for sb in profile.sorts:
        _check(sb.field_id, "sort", Operation.SORT, sb.required)
    for suggest_id in profile.suggest_field_ids:
        _check(suggest_id, "suggest", Operation.SUGGEST, False)
    # A scope filter is REQUIRED, always. Every other unbound binding narrows what the
    # profile can do; an unbound scope filter WIDENS what it returns — the clause is
    # dropped and the profile silently searches its whole lane instead of the slice it
    # declared. The query path names that as a degradation (`scopeFilterUnbound`), but
    # naming it there is a last line of defence: by then the profile is published and
    # every request is already reading wider than intended.
    for scope_filter in profile.scope_filters:
        _check(scope_filter.field_id, "scopeFilter", Operation.FILTER, True)
    for command in profile.inline_commands:
        for cmd_field in command.field_ids:
            _check(cmd_field, "inlineCommand", Operation.FILTER, False)
    # Ranking rules bind a field for filtering too. An unbound boost is never
    # blocking — the query still returns the right documents, just in a
    # different order — but it must be NAMED, because "results look oddly
    # ordered" is otherwise unattributable.
    for rule in profile.ranking_rules:
        if bindings.resolve_any(rule.field_id, Operation.FILTER) is None:
            degradations.append(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=rule.field_id,
                    feature="ranking",
                    detail=f"ranking rule {rule.rule_id!r} inactive: field not bound",
                )
            )

    # A channel with no usable keyword field cannot contribute to a text query, and a
    # profile whose EVERY lexical channel is in that state cannot serve one at all.
    #
    # The two are reported differently on purpose. One dead lane out of several is a
    # DEGRADATION: the profile still answers, the fan-out reports the lane as unavailable,
    # and blocking the whole profile would take working search offline for a lane the
    # administrator may not even have noticed adding. Every lane dead is BLOCKING, because
    # then every query returns nothing — indistinguishable from an empty index.
    starved = [channel_id for channel_id, usable in usable_by_channel.items() if usable == 0]
    for channel_id in starved:
        degradations.append(
            Degradation(
                kind=DegradationKind.FIELD_NOT_ENABLED,
                reason="noUsableKeywordField",
                channel_id=channel_id,
                feature="keyword",
                detail=(
                    f"channel {channel_id!r} has no usable keyword field, so it can "
                    "contribute nothing to a text query"
                ),
                user_visible=True,
            )
        )
    if usable_by_channel and len(starved) == len(usable_by_channel):
        blocked = True

    if blocked:
        return ProfileStatus.BLOCKED, tuple(degradations)
    if degradations:
        return ProfileStatus.PUBLISHED_DEGRADED, tuple(degradations)
    return ProfileStatus.PUBLISHED, ()


def executable_view(
    profile: SearchProfile, bindings: BindingSet
) -> tuple[SearchProfile, tuple[Degradation, ...]]:
    """Drop unavailable optional bindings, returning what will actually run.

    This is the runtime half of the D.3 contract: a degraded profile executes
    with the valid subset, and the caller carries the returned degradations into
    the search plan so the omission is visible rather than inferred.
    """
    status, degradations = validate_profile(profile, bindings=bindings)
    if status is ProfileStatus.BLOCKED:
        return profile, degradations

    # Only a FIELD degradation drops a field. Scoped by kind rather than by "has a
    # field_id", because a degradation may legitimately name something that is not a
    # field — a `document_kind` weight names a kind — and trimming on that would
    # remove a healthy binding whose id happened to match.
    # Two drop sets, because a field can be healthy in one channel and missing in another.
    #
    # `dropped_in` is keyed ``(channel_id, field_id)`` and `dropped` holds the
    # profile-LEVEL ones (facets, sorts, suggestions, scope filters — reported with no
    # channel). A single field-id set cannot express the per-channel answer: it would drop a
    # field from every channel because one channel could not bind it, which is exactly the
    # failure that made a healthy blended profile unpublishable.
    # Channel execution split ``fieldUnavailable`` into ``fieldNotEnabled`` (profile decision)
    # and ``fieldNotProvisioned`` (index cannot serve it). The trim must react to
    # **both**: a field the query path cannot use has to leave the executable view
    # whichever reason it failed for. Matching only one kind would silently stop
    # trimming half of them, leaving a profile advertising a field its queries drop.
    _DROPPED_KINDS = (
        DegradationKind.FIELD_NOT_ENABLED,
        DegradationKind.FIELD_NOT_PROVISIONED,
    )
    dropped_in = {
        (d.channel_id, d.field_id)
        for d in degradations
        if d.field_id and d.channel_id and d.kind in _DROPPED_KINDS
    }
    dropped = {
        d.field_id
        for d in degradations
        if d.field_id and not d.channel_id and d.kind in _DROPPED_KINDS
    }
    trimmed = SearchProfile(
        profile_id=profile.profile_id,
        tenant_id=profile.tenant_id,
        name=profile.name,
        revision=profile.revision,
        status=status,
        description=profile.description,
        icon=profile.icon,
        allow_user_selection=profile.allow_user_selection,
        selection_permission=profile.selection_permission,
        allow_user_default=profile.allow_user_default,
        targets=profile.targets,
        merge_moments=profile.merge_moments,
        max_moment_span_seconds=profile.max_moment_span_seconds,
        moment_adjacency_score_epsilon=profile.moment_adjacency_score_epsilon,
        moment_adjacency_gap_seconds=profile.moment_adjacency_gap_seconds,
        semantic_granularity=profile.semantic_granularity,
        retrieval_mode=profile.retrieval_mode,
        semantic_default=profile.semantic_default,
        entities=profile.entities,
        scope=profile.scope,
        max_clips_per_asset=profile.max_clips_per_asset,
        # Trimmed WITHIN each channel, not across a flat list: a dropped field belongs to
        # one projection, and removing it from the wrong channel would leave a clause
        # compiled against a field the index does not have while silently disarming
        # another channel that was fine.
        #
        # A channel whose every keyword field was dropped is KEPT, not removed. It still
        # declares its projection and namespaces, so the mode derivation and the fan-out
        # stay honest — and `_validate_keyword_capacity` reports "no usable keyword field"
        # against a channel that exists. Dropping the channel would turn a named
        # degradation into a silently narrower search.
        channels=tuple(
            SearchChannel(
                channel_id=c.channel_id,
                projection=c.projection,
                kind=c.kind,
                keyword_fields=tuple(
                    b for b in c.keyword_fields if (c.channel_id, b.field_id) not in dropped_in
                ),
                namespaces=c.namespaces,
                retrieve_depth=c.retrieve_depth,
                # Carried explicitly, like every other field, because this rebuild is
                # exhaustive by hand: a field omitted here is silently NULLED on the
                # executable profile while the stored one still has it. For a vector
                # channel that means the trimmed profile loses its ADDRESS, so
                # `semantic_is_executable` says no and the plan reports
                # `semantic.applied: false` — even as the retrieval, which reads the
                # UNtrimmed profile's channels, runs and returns rows. The two halves
                # then disagree about whether semantic happened, which is exactly what
                # was observed live: three channels `ok` with documents, and a plan
                # claiming semantic was not applied.
                route_alias=c.route_alias,
                index_id=c.index_id,
                embedding_set_id=c.embedding_set_id,
                model_id=c.model_id,
                model_version=c.model_version,
                model_provider_id=c.model_provider_id,
                dimensions=c.dimensions,
                modalities=c.modalities,
                representation_ids=c.representation_ids,
                # A provider channel's address — the exact omission the note above
                # warns about, and it happened: the KB lane ran and returned rows while
                # the plan said `semantic.applied: false` (seen live on a test deployment).
                provider_id=c.provider_id,
                # The channel's grammar override. Omitting it here would silently revert the
                # entity lane to the profile's implicit AND at query time.
                syntax=c.syntax,
            )
            for c in profile.channels
        ),
        # A scope filter whose field was dropped is REMOVED, and that is the opposite
        # treatment from a facet on purpose. A dropped facet is a control the user no
        # longer sees; a dropped scope filter is the profile's own definition, so keeping
        # it would emit a clause against an unresolvable field and fail the request, while
        # dropping it silently WIDENS the profile to its whole lane. Neither is acceptable,
        # which is why the publish gate refuses an unbound scope filter outright — this
        # line only handles the case where a binding disappeared after publish.
        scope_filters=tuple(f for f in profile.scope_filters if f.field_id not in dropped),
        # Forced off without a semantic half. The runnable view is what the capabilities
        # route reports, so leaving a stored `true` in place here would put a Semantic
        # switch in the search bar for a lexical-only profile — a control that changes
        # nothing, which is the exact failure this degradation contract exists to prevent.
        show_semantic_toggle=profile.show_semantic_toggle and profile.search_mode in SEMANTIC_MODES,
        # Carried through UNCHANGED. Fusion settings describe how channels combine, not
        # which fields resolve, so a dropped binding cannot invalidate them — and
        # omitting them here would silently reset every profile to the DEFAULTS at query
        # time while the stored document still showed the operator's tuned values.
        fusion=profile.fusion,
        rerank=profile.rerank,
        # Carried through UNCHANGED, like fusion: a diversity cap describes how many rows
        # one asset may contribute, not which fields resolve, so no dropped binding can
        # invalidate it.
        max_rows_per_asset=profile.max_rows_per_asset,
        syntax=profile.syntax,
        facets=tuple(b for b in profile.facets if b.field_id not in dropped),
        sorts=tuple(b for b in profile.sorts if b.field_id not in dropped),
        inline_commands=tuple(
            InlineCommand(
                command_id=c.command_id,
                label=c.label,
                field_ids=tuple(f for f in c.field_ids if f not in dropped),
                kind=c.kind,
                description=c.description,
                aliases=c.aliases,
                icon=c.icon,
                priority=c.priority,
            )
            for c in profile.inline_commands
        ),
        ranking_rules=tuple(r for r in profile.ranking_rules if r.field_id not in dropped),
        suggest_field_ids=tuple(f for f in profile.suggest_field_ids if f not in dropped),
        degradations=degradations,
        is_tenant_default=profile.is_tenant_default,
    )
    # A command whose every field was dropped is itself unavailable — surface it
    # rather than rendering an empty slash-menu entry.
    extra = [
        Degradation(
            kind=DegradationKind.COMMAND_UNAVAILABLE,
            reason="allCommandFieldsUnavailable",
            feature="inlineCommand",
            detail=f"command {c.command_id!r} has no available fields",
            user_visible=True,
        )
        for c in trimmed.inline_commands
        if not c.field_ids
    ]
    if extra:
        degradations = degradations + tuple(extra)
    trimmed = SearchProfile(
        **{
            **trimmed.__dict__,
            "inline_commands": tuple(c for c in trimmed.inline_commands if c.field_ids),
            "degradations": degradations,
        }
    )
    return trimmed, degradations


def selectable_profiles(profiles: list[SearchProfile], *, has_permission) -> list[SearchProfile]:
    """Filter to profiles the caller may select — ABSENT, not disabled.

    Mirrors the dashboard widget-definition pattern: each item declares its own
    required permission and a caller failing it never sees the item. An
    unauthorized profile must not appear in a disabled state, because that
    discloses which profiles exist.
    """
    visible: list[SearchProfile] = []
    for profile in profiles:
        if not profile.is_executable or not profile.allow_user_selection:
            continue
        if profile.selection_permission and not has_permission(profile.selection_permission):
            continue
        visible.append(profile)
    return visible


def resolve_profile(
    *,
    requested_id: str | None,
    last_used_id: str | None,
    user_default_id: str | None,
    tenant_default_id: str | None,
    available: list[SearchProfile],
) -> tuple[SearchProfile | None, tuple[Degradation, ...]]:
    """Resolve which profile serves a request.

    Order: explicit → last-used → user default → tenant default → none. Each
    candidate must be present in ``available`` (already permission-filtered and
    executable), so an unauthorized or blocked id falls through rather than
    erroring.

    When the resolved profile is NOT the one requested, a
    ``PROFILE_SUBSTITUTED`` degradation says so. Substituting silently is what
    makes a user's profile appear to change underneath them.
    """
    by_id = {p.profile_id: p for p in available}
    for candidate in (requested_id, last_used_id, user_default_id, tenant_default_id):
        if candidate and candidate in by_id:
            chosen = by_id[candidate]
            if requested_id and candidate != requested_id:
                return chosen, (
                    Degradation(
                        kind=DegradationKind.PROFILE_SUBSTITUTED,
                        reason="requestedProfileUnavailable",
                        detail=(f"requested {requested_id!r} is unavailable; using {candidate!r}"),
                        user_visible=True,
                    ),
                )
            return chosen, ()
    # Nothing resolved. The caller returns 503 PROFILE_UNAVAILABLE — there is
    # deliberately no title-only fallback: with no profile there are
    # no bindings, and searching a guessed default field is exactly the
    # unvalidated ad-hoc behaviour the binding model exists to remove.
    return None, ()
