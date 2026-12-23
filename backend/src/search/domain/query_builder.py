"""Query builder — compiles a profile + bindings + AST into OpenSearch clauses.

**The governing rule, enforced structurally.** This module's ONLY
field input is the activated :class:`BindingProjection`. It cannot see schema
names, wire types, or any ``field → physical`` naming convention, because those
are not parameters. An unbound field therefore cannot produce a clause even by
mistake — the fail-closed path is the only path.

That is the difference from the code this replaces. ``doc_field_for`` derived
``"<field>.keyword"`` from a wire type, which was wrong whenever the mapping
disagreed (a bare ``keyword`` field, a numeric mapped by a different worker), and
OpenSearch answers a query against a nonexistent field with silence — empty
buckets, null stats, zero matches — not an error. Every such mismatch looked like
"no data".

Enforced access dimensions are a single explicit constant. Everything else in the
access envelope is written to the index but never read as a filter, and this is
the module that guarantees it: an always-empty envelope cannot accidentally read
as "authorized" if nothing ever consults it.

This module is pure: no AWS imports, no I/O.

"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from domain.composite_cursor import SORT_FIELD_ABSENT
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.grammar import ParsedQuery, TermKind
from domain.plan import AppliedFilter, FilterSource, KeywordPlan, SearchPlan
from domain.profile import (
    KEYWORD_QUERY_MAPPING_TYPE,
    MIN_KEYWORD_WEIGHT,
    SEMANTIC_MODES,
    Degradation,
    DegradationKind,
    SearchProfile,
    document_kinds_for,
    semantic_is_executable,
)

__all__ = [
    "ASSET_COUNT_AGG",
    "COLLECTION_FIELD_ID",
    "ASSET_ID_FIELD",
    "DOCUMENT_KIND_FIELD",
    "ENFORCED_ACCESS_DIMENSIONS",
    "FACET_ASSET_COUNT_AGG",
    "KIND_COUNT_AGG",
    "SPINE_FIELD_ID",
    "build_query",
    "build_aggregations",
    "build_count_aggregations",
    "physical_sort_field",
    "INTRINSIC_SORT_KEYS",
    "build_sort",
    "BuiltQuery",
]

# ---------------------------------------------------------------------------
# Access enforcement
# ---------------------------------------------------------------------------

#: The ONLY access dimensions the query builder enforces in V1.
#:
#: `access.{spaceIds, projectIds, classification, policyVersion}`
#: are deliberately ABSENT. They are indexed as keyword so a future policy
#: consumer needs no mapping change, but nothing reads them, because none of the
#: underlying concepts exists yet: there is no space concept, `projects` is a
#: free-string facet tag with no ACL semantics, and
#: `classification` has no vocabulary or ordering to compare against.
#: Collection membership is not an access dimension here: `collection_ids` is a
#: top-level field behind the `collectionId` filter (:data:`COLLECTION_FIELD_ID`),
#: and who may read a collection is decided by Auth and Collections, not by this builder.
#:
#: Reading a dimension that is always empty would silently evaluate to
#: "authorized for everything". Keeping the enforced set explicit and tiny is
#: what prevents that.
ENFORCED_ACCESS_DIMENSIONS: frozenset[str] = frozenset({"tenant_id", "status"})

#: Lifecycle states excluded from every query unless explicitly requested.
#:
#: Applies uniformly to both kinds because a segment document carries the owning
#: asset's ``status`` under that exact name. It used to be ``asset_status``, and under
#: ``dynamic: false`` a ``must_not`` on an absent field excludes nothing — a trashed
#: asset would have vanished while every one of its moments stayed searchable.
#:
#: Assets use ``archived``/``trashed``/``purging``; ``deleted`` is the soft-delete state of
#: entity documents (and of asset documents projected before the asset lifecycle change).
_EXCLUDED_STATUSES: tuple[str, ...] = ("deleted", "archived", "trashed", "purging")

#: A MERGED entity identity (``lifecycle_state: merged``) is superseded by the entity it was
#: merged into; returning both shows one person twice with no way to tell which is
#: canonical. Excluded by ``must_not`` — never a positive allowlist, which would hide every
#: entity with no lifecycle value (locations, organizations, anything predating the identity
#: model). Media documents carry no ``lifecycle_state``, so the clause excludes nothing there.
_SUPERSEDED_LIFECYCLE: tuple[str, ...] = ("merged",)

#: The kind discriminator, in the ONE place the domain names it.
#:
#: A platform column like ``tenant_id`` and ``status``, not a bindable field: it is
#: written by the platform on every document and it is what makes a shared index
#: tractable. Naming it here rather than resolving it through a binding is the same
#: judgement :data:`ENFORCED_ACCESS_DIMENSIONS` makes — a profile must not be able to
#: unbind the discriminator and thereby escape its own declared universe.
DOCUMENT_KIND_FIELD = "document_kind"

#: The owning asset, on every document of every kind.
#:
#: A platform column like the two above. It is what makes a blended count honest: an
#: asset and its forty moments share one ``asset_id``, so counting DISTINCT values of
#: it answers "how many assets" without the caller having to know how many rows each
#: one contributed.
ASSET_ID_FIELD = "asset_id"

#: The scoring spine's LOGICAL field id — the only path a phrase can take.
#:
#: ``combined_fields`` has no phrase support at all (verified: ``type`` is an unknown
#: field, 400), and a per-field ``match_phrase`` would put phrase scoring back on
#: per-field statistics — the exact incomparability this projection removes. The spine
#: is one real field with one set of statistics, so a phrase scored against it is
#: comparable across kinds by construction.
#:
#: Named here, and resolved THROUGH the binding like every other field, so an
#: environment whose projection has not bound the spine degrades visibly instead of
#: querying a field that may not exist.
SPINE_FIELD_ID = "content.searchText"

#: Per-kind result counts, and the distinct-asset count they sit beside.
#:
#: Deliberately plain camelCase names with no dot or dash: every logical field id in a
#: seeded projection carries one or the other (``asset.title``, ``fld-…-label``), so
#: these cannot collide with a facet's aggregation and silently overwrite it.
KIND_COUNT_AGG = "platformDocumentKindCounts"
ASSET_COUNT_AGG = "platformMatchedAssetCount"

#: The distinct-asset sub-aggregation attached to every terms facet.
FACET_ASSET_COUNT_AGG = "platformAssetCount"

#: ``cardinality`` is exact below this many distinct values and approximate above it.
#:
#: The default (3000) is kept deliberately: the alternative to an approximate count is
#: not an exact one, it is the raw ``doc_count`` — which is GUARANTEED wrong on a
#: shared index, because it counts an asset plus every one of its moments. A bounded
#: approximation above 3000 assets per bucket beats a certain inflation at every size,
#: and the raw count travels alongside it so the difference stays visible.
_CARDINALITY_PRECISION = 3000

#: The kind vocabulary is small and closed — ``content_kinds.DOCUMENT_KINDS`` is
#: ``(asset, segment, entity)`` — so this ceiling can never truncate, and a truncated
#: terms agg would silently drop a whole kind from the counts. (It read ``asset,
#: observation, chunk, and entity when entities join``: ``observation`` and ``chunk``
#: were retired with the grain of the same name, and entities have joined.)
_KIND_COUNT_SIZE = 20

#: The two presence operators, and the whole vocabulary of ``filters.presence``.
#:
#: `exists` / `missing` rather than a boolean, because "does this field have a value" reads as a
#: *mode* at every layer it passes through — a URL param, a chip label, an agent tool argument —
#: and `presence: false` would arrive as the string `"false"` from at least one of them.
#:
#: **What `missing` means, precisely.** OpenSearch's `exists` is false for a field with no
#: indexed value, which includes an absent key and an empty array — so "untagged" works. It is
#: TRUE for a field indexed as the empty string, because `""` is a value. A corpus that writes
#: `""` for "no tag" will therefore not appear under Untagged, and no filter can fix that from
#: the query side; the indexer is where an empty string should not have been written.
PRESENCE_EXISTS = "exists"
PRESENCE_MISSING = "missing"
PRESENCE_MODES = frozenset({PRESENCE_EXISTS, PRESENCE_MISSING})


class BuiltQuery:
    """A compiled OpenSearch request body plus the plan that explains it.

    ``narrowing`` is the subset of ``body``'s filter clauses that the READER or the
    PROFILE chose — facet selections and scope filters — kept apart from the system
    clauses (tenant, lifecycle, version, kind, namespace) so a lane that retrieves by
    vector can be held to the same narrowing WITHOUT re-applying constraints it already
    owns. The kind clause in particular must not travel: a vector lane over segments
    would be emptied by an asset-kind pin that is correct for the lexical lane.
    """

    def __init__(
        self, body: dict[str, Any], plan: SearchPlan, narrowing: list[dict[str, Any]] | None = None
    ) -> None:
        self.body = body
        self.plan = plan
        self.narrowing: list[dict[str, Any]] = list(narrowing or [])


# ---------------------------------------------------------------------------
# Free-text
# ---------------------------------------------------------------------------


def _resolve_keyword_fields(
    profile: SearchProfile,
    bindings: BindingProjection,
    plan: SearchPlan,
    spine: str | None,
    keyword_fields: tuple[Any, ...] | None = None,
) -> list[tuple[str, float]]:
    """Resolve weighted term fields into ``(physical, weight)`` pairs.

    ``keyword_fields`` is the CHANNEL's when one is being compiled, and the profile's
    flattened set otherwise. Per channel is the correct unit: a field is bound in exactly
    one projection, so compiling the flattened set against one index would emit clauses
    naming fields that index does not have — and ``combined_fields`` answers that with a
    400 on the whole request rather than skipping the clause.

    Field resolution goes through the binding for :data:`Operation.KEYWORD`. A
    keyword field bound only for FACET (i.e. a ``.keyword`` sub-field) is
    correctly unusable here — matching free text against an unanalyzed keyword
    field returns only exact whole-string hits, which reads as "search is broken".

    Two of the checks below exist because ``combined_fields`` turns what
    ``multi_match`` tolerated into a **400 on the whole request**: a weight below
    1.0 and a non-``text`` field are each a hard failure, not a degraded result. The
    publish gates are the real fix, and they run first; these are the same rules
    applied one layer down so a profile stored BEFORE the gates cannot take the entire
    search offline. A named degradation and a slightly-reweighted field beat a 400.
    """
    resolved: list[tuple[str, float]] = []
    for binding in profile.keyword_fields if keyword_fields is None else keyword_fields:
        physical = bindings.resolve(binding.field_id, Operation.KEYWORD)
        if physical is None:
            # Already reported by validate_profile; recorded again here so the
            # plan for THIS query names it too.
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=binding.field_id,
                    feature="keyword",
                    detail="no keyword binding; field omitted from the text query",
                )
            )
            continue

        field = bindings.get(binding.field_id)
        mapping_type = field.mapping_type if field else None
        # The parent's mapping type is not sufficient on its own: a `text` field's
        # `.keyword` sub-field is an unanalyzed leaf, so scoring terms against THAT
        # fails identically while the mapping type above it reads as correct. Both
        # shapes are the same 400, and the publish gate rejects both — this must not
        # be the weaker of the two checks, or the backstop passes through exactly the
        # profile it exists to contain.
        unanalyzed = mapping_type is not None and mapping_type != KEYWORD_QUERY_MAPPING_TYPE
        if unanalyzed or physical.endswith(".keyword"):
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="keywordFieldNotAnalyzed",
                    field_id=binding.field_id,
                    feature="keyword",
                    detail=(
                        f"field omitted: term scoring requires an analyzed "
                        f"{KEYWORD_QUERY_MAPPING_TYPE} field, and {physical!r} is "
                        f"mapped {mapping_type!r}"
                    ),
                    user_visible=True,
                )
            )
            continue

        weight = binding.boost
        if weight < MIN_KEYWORD_WEIGHT:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_ENABLED,
                    reason="keywordWeightBelowMinimum",
                    field_id=binding.field_id,
                    feature="keyword",
                    detail=(
                        f"weight {weight} raised to {MIN_KEYWORD_WEIGHT}: scoring rejects "
                        f"anything lower and would fail the whole search"
                    ),
                    user_visible=True,
                )
            )
            weight = MIN_KEYWORD_WEIGHT

        resolved.append((physical, weight))

    # The spine is the `copy_to` target of the fields beside it, so listing it AND its
    # own sources in one clause counts every title term twice. When named fields are
    # present the spine therefore leaves the weighted list and is searched by its own
    # low-weight clause instead (see `_with_spine`). A profile that binds ONLY the spine
    # is the unweighted form of the same BM25F model and is left alone.
    others = [pair for pair in resolved if pair[0] != spine]
    if spine is not None and others:
        resolved = others
    return resolved


#: Weight of the combined text field against the named fields. Query-level, because the
#: per-field weight inside ``combined_fields`` cannot go below 1.0. A document that
#: matches a named field also matches the spine (``copy_to``), so it scores both clauses
#: and always outranks one that only the spine holds, such as a loose value.
_SPINE_BOOST = 0.2


def _term_clause(
    words: list[str], fields: list[str], operator: str, spine: str | None = None
) -> dict[str, Any]:
    """One ``combined_fields`` clause for every bare term in a group — BM25F.

    ONE clause for the whole group rather than one per term, because that is what
    BM25F is: IDF computed globally across the listed fields and term-frequency
    normalized by their combined length. Splitting the terms into separate clauses
    would sum per-clause scores again and reintroduce the per-field statistics the
    single clause exists to pool. It also keeps the clause count at ``fields`` rather
    than ``fields × terms``, which is what the cluster's ``max_clause_count`` bounds.

    Fuzziness is deliberately gone with the switch: ``combined_fields`` does not
    support it, and an AUTO-fuzzy match on a pooled transcript corpus matched far more
    than the user typed.
    """
    named = {
        "combined_fields": {
            "query": " ".join(words),
            "fields": fields,
            "operator": "or" if operator == "or" else "and",
        }
    }
    if spine is None or fields == [spine]:
        return named
    # The same words against the combined text, at a low weight: a plain word finds what
    # a quoted phrase already finds (a loose value, a tenant's own searchable field).
    return {
        "bool": {
            "should": [
                named,
                {
                    "combined_fields": {
                        "query": " ".join(words),
                        "fields": [spine],
                        "operator": "or" if operator == "or" else "and",
                        "boost": _SPINE_BOOST,
                    }
                },
            ],
            "minimum_should_match": 1,
        }
    }


#: Weight of the prefix reading against the whole-word one. Below 1 so a finished word still
#: ranks first: `kessler` should put "Kessler" above "Vancouver" once it is typed in full.
_PREFIX_BOOST = 0.5


def _typeahead_clause(
    words: list[str], fields: list[str], operator: str, spine: str | None = None
) -> dict[str, Any]:
    """The whole-word match OR the same words with the LAST one read as a prefix.

    ``bool_prefix`` analyses the text like ``match`` and turns the final term into a prefix
    query, which is what a reader mid-word expects: `rt k` finds "RT Kessler". The whole-word
    clause is kept beside it, not replaced, so BM25F still scores the words that are complete.
    """
    query = " ".join(words)
    return {
        "bool": {
            "should": [
                _term_clause(words, fields, operator, spine),
                {
                    "multi_match": {
                        "query": query,
                        "fields": fields,
                        "type": "bool_prefix",
                        "operator": "or" if operator == "or" else "and",
                        "boost": _PREFIX_BOOST,
                    }
                },
            ],
            "minimum_should_match": 1,
        }
    }


#: A word that joins letters or digits with ``-``, ``_`` or ``.``: what a reader types
#: when they copy part of a file name (``qa-version-sample`` of ``qa-version-sample.png``).
_FILENAME_FRAGMENT = re.compile(r"[\w][-_.][\w]")


def is_filename_fragment(word: str) -> bool:
    """True when ``word`` reads as part of a file name rather than a plain word."""
    return bool(_FILENAME_FRAGMENT.search(word))


def _filename_clause(word: str, fields: list[str], entity_lane_prefix: bool) -> dict[str, Any]:
    """A file-name fragment: the whole word, OR its tokens as a phrase whose last is a prefix.

    The index's standard tokenizer keeps ``sample.png`` as ONE token, so the fragment
    ``qa-version-sample`` (tokens ``qa``, ``version``, ``sample``) never matched the file
    ``qa-version-sample.png`` (``qa``, ``version``, ``sample.png``) under the whole-word
    clause alone. ``phrase_prefix`` keeps the fragment's order and adjacency, so it finds
    the file a reader is naming without widening a plain word into every token it begins
    (which is why the asset lane has no ``prefix_last_term``). The whole-word clause stays
    beside it, so an exact match still ranks first.
    """
    whole = (
        _typeahead_clause([word], fields, "and")
        if entity_lane_prefix
        else _term_clause([word], fields, "and")
    )
    return {
        "bool": {
            "should": [
                whole,
                {
                    "multi_match": {
                        "query": word,
                        "fields": fields,
                        "type": "phrase_prefix",
                        "boost": _PREFIX_BOOST,
                    }
                },
            ],
            "minimum_should_match": 1,
        }
    }


def _phrase_clause(text: str, spine: str | None, fields: list[str]) -> dict[str, Any]:
    """One phrase, matched against the spine when it is bound.

    The fallback keeps the PREDICATE — a phrase enforces adjacency and order, which is
    why ``"exact-file.png"`` matches one asset instead of everything — and loses only
    cross-kind score comparability. Dropping the phrase instead would silently WIDEN
    the query, returning more than the user asked for.
    """
    if spine is not None:
        return {"match_phrase": {spine: text}}
    return {"multi_match": {"query": text, "fields": fields, "type": "phrase"}}


def _keyword_clauses(
    parsed: ParsedQuery,
    profile: SearchProfile,
    bindings: BindingProjection,
    plan: SearchPlan,
    *,
    channel: Any = None,
) -> list[dict[str, Any]]:
    """Compile the AST into bool clauses: terms via BM25F, phrases via the spine.

    Two query shapes, because one cannot cover both. Bare terms compile to a
    single ``combined_fields`` clause over the profile's weighted fields — the weighted
    form of BM25F, which is what makes an asset's score and a moment's score
    comparable. Quoted phrases compile to ``match_phrase`` on the spine, the one field
    ``combined_fields`` cannot serve.

    They are never summed: each shape produces exactly one scoring clause, so there is
    never a second scale to reconcile.
    """
    if parsed.is_empty:
        return []

    spine = bindings.resolve(SPINE_FIELD_ID, Operation.KEYWORD)
    resolved = _resolve_keyword_fields(
        profile,
        bindings,
        plan,
        spine,
        keyword_fields=(channel.keyword_fields if channel is not None else None),
    )

    if not resolved:
        # No usable text field. Returning match_all here would answer a specific
        # query with everything, which is worse than an honest empty result. The spine
        # is deliberately NOT a fallback: searching a field the profile withheld is the
        # ad-hoc behaviour the binding model exists to remove.
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.FIELD_NOT_ENABLED,
                reason="noUsableKeywordField",
                feature="keyword",
                detail="query text could not be applied to any bound field",
                user_visible=True,
            )
        )
        return [{"match_none": {}}]

    fields = [
        f"{physical}^{weight}" if weight != 1.0 else physical for physical, weight in resolved
    ]

    # Only where the channel asks for it (the entity lane): see `SyntaxPolicy.prefix_last_term`.
    syntax = getattr(channel, "syntax", None)
    prefix_last_term = bool(syntax is not None and syntax.prefix_last_term)

    has_phrase = any(t.kind is TermKind.PHRASE for group in parsed.groups for t in group.terms)
    if has_phrase and spine is None:
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.FIELD_NOT_PROVISIONED,
                reason="projectionBindingMissing",
                field_id=SPINE_FIELD_ID,
                feature="phrase",
                detail=(
                    "the combined text field is not bound, so each phrase was matched "
                    "per field; phrase scores are not comparable across result types"
                ),
            )
        )

    group_clauses: list[dict[str, Any]] = []
    for group in parsed.groups:
        must: list[dict[str, Any]] = []
        must_not: list[dict[str, Any]] = []

        words = [t.text for t in group.terms if t.kind is TermKind.WORD and not t.negated]
        # File-name fragments get their own clause (see `_filename_clause`); every other
        # word stays in the group's one BM25F clause.
        fragments = [w for w in words if is_filename_fragment(w)]
        words = [w for w in words if not is_filename_fragment(w)]
        last_group = group is parsed.groups[-1]
        if words:
            must.append(
                _typeahead_clause(words, fields, group.operator, spine)
                if prefix_last_term and last_group
                else _term_clause(words, fields, group.operator, spine)
            )
        must.extend(_filename_clause(w, fields, prefix_last_term and last_group) for w in fragments)
        for term in group.terms:
            if term.kind is TermKind.PHRASE:
                clause = _phrase_clause(term.text, spine, fields)
            elif term.negated:
                # Each exclusion stays its own clause: `must_not` over a group of terms
                # means "not all of them", which excludes far less than intended.
                clause = _term_clause([term.text], fields, "and", spine)
            else:
                continue  # already folded into the one term clause above
            (must_not if term.negated else must).append(clause)

        inner: dict[str, Any] = {}
        if group.operator == "or" and must:
            inner["should"] = must
            inner["minimum_should_match"] = 1
        elif must:
            inner["must"] = must
        if must_not:
            inner["must_not"] = must_not
        if inner:
            group_clauses.append({"bool": inner})

    if not group_clauses:
        return []
    if len(group_clauses) == 1:
        return group_clauses
    # Comma-separated alternatives → OR across groups.
    return [{"bool": {"should": group_clauses, "minimum_should_match": 1}}]


# ---------------------------------------------------------------------------
# Filters
# ---------------------------------------------------------------------------


def _access_filters(tenant_id: str, *, include_deleted: bool, plan: SearchPlan) -> list[dict]:
    """The mandatory, non-negotiable filters. Never user-editable."""
    filters: list[dict[str, Any]] = [{"term": {"tenant_id": tenant_id}}]
    plan.add_filter(
        AppliedFilter(
            filter_id="sys-tenant",
            field_id="tenant_id",
            label="Tenant",
            operator="equals",
            value=tenant_id,
            source=FilterSource.SYSTEM,
            editable=False,
            removable=False,
        )
    )
    if not include_deleted:
        plan.add_filter(
            AppliedFilter(
                filter_id="sys-lifecycle",
                field_id="status",
                label="Lifecycle",
                operator="notIn",
                value=list(_EXCLUDED_STATUSES),
                display_value="excludes deleted and archived",
                source=FilterSource.SYSTEM,
                editable=False,
                removable=False,
            )
        )
        plan.add_filter(
            AppliedFilter(
                filter_id="sys-identity",
                field_id="lifecycle_state",
                label="Identity",
                operator="notIn",
                value=list(_SUPERSEDED_LIFECYCLE),
                display_value="excludes merged identities",
                source=FilterSource.SYSTEM,
                editable=False,
                removable=False,
            )
        )
    return filters


def _namespace_filter(channel: Any, plan: SearchPlan) -> list[dict[str, Any]]:
    """Compile a channel's ``namespaces`` scope into a ``terms`` filter.

    **Empty means ALL BOUND, never none.** If empty meant none, every newly activated
    namespace would require re-authoring every profile — the hard-coded-allowlist
    maintenance trap moved up a layer. Empty means a newly bound namespace is searchable
    under existing profiles immediately; naming namespaces is how a profile opts INTO a
    narrower scope.

    Non-empty is **always emitted**, the same unconditional treatment ``document_kind``
    gets, so a namespace a profile never declared cannot appear. Skipping it as a
    "no-op" when it happens to cover everything currently bound is the shape that breaks
    the moment a new lane is activated.
    """
    if channel is None or not getattr(channel, "namespaces", ()):
        return []
    namespaces = sorted(channel.namespaces)
    plan.add_filter(
        AppliedFilter(
            filter_id=f"sys-namespace-{channel.channel_id}",
            field_id="namespace",
            label="Namespace",
            operator="containsAny",
            value=list(namespaces),
            display_value=", ".join(namespaces),
            source=FilterSource.PROFILE,
            editable=False,
            removable=False,
        )
    )
    return [{"terms": {"namespace": namespaces}}]


def _scope_filter_clauses(
    profile: SearchProfile,
    bindings: BindingProjection,
    plan: SearchPlan,
) -> list[dict[str, Any]]:
    """Compile the profile's own, user-immutable scope filters.

    Reported with ``source: PROFILE`` and ``editable/removable: false`` — VISIBLE, so a
    narrow result set is explainable, but not adjustable. Without that a "Songs" profile
    could only offer a level facet and hope the user set it, which makes the profile's
    definition depend on user behaviour.

    An UNRESOLVABLE scope filter is a degradation and the clause is dropped, which is the
    lesser of two bad options and is why the publish gate refuses one outright. Keeping it
    would emit a clause against a field the index cannot resolve; dropping it silently
    WIDENS the profile to its whole lane. Naming it is what makes the widening visible.
    """
    clauses: list[dict[str, Any]] = []
    for scope in profile.scope_filters:
        physical = bindings.resolve(scope.field_id, Operation.FILTER)
        if physical is None:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="scopeFilterUnbound",
                    field_id=scope.field_id,
                    feature="scope",
                    detail=(
                        "the profile's own scope filter has no FILTER binding, so it "
                        "cannot be applied; the profile is therefore searching WIDER "
                        "than its author declared"
                    ),
                    user_visible=True,
                )
            )
            continue
        clause = _typed_clause(physical, scope.operator, scope.value)
        if clause is None:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_ENABLED,
                    reason="scopeFilterOperatorUnsupported",
                    field_id=scope.field_id,
                    feature="scope",
                    detail=f"operator {scope.operator!r} is not a supported scope operator",
                    user_visible=True,
                )
            )
            continue
        clauses.append(clause)
        plan.add_filter(
            AppliedFilter(
                filter_id=scope.filter_id,
                field_id=scope.field_id,
                label=scope.field_id,
                operator=scope.operator,
                value=scope.value,
                display_value=str(scope.value),
                source=FilterSource.PROFILE,
                editable=False,
                removable=False,
            )
        )
    return clauses


#: The logical field the ``collectionId`` filter resolves through. A platform column bound on
#: every projection (``content.*``), because assets, moments and entities all carry
#: ``collection_ids``. It is allowed without being a facet of the profile, like the entity
#: fields: the filter is a request capability, not a control the profile exposes.
COLLECTION_FIELD_ID = "content.collectionId"


def _collection_filter(
    collection_id: str,
    bindings: BindingProjection,
    plan: SearchPlan,
    readable: Callable[[str], bool] | None,
) -> list[dict[str, Any]]:
    """Compile the ``collectionId`` filter: an exact match on ``collection_ids``.

    The match is exact and never expands to child collections: a collection's items are the
    documents whose ``collection_ids`` hold that id.

    ``readable`` is the hook for the caller's readable-collection check. Who may read a
    collection is decided by Auth and Collections, so this module neither reads the
    Collections table nor decides it. When the hook is given and answers ``False`` for the
    id, the filter compiles to ``match_none``: a collection the caller cannot read returns
    nothing, indistinguishable from an empty collection. With no hook (the default) the filter
    is the exact match alone, and the route has no caller-specific answer to pass until the
    access wiring lands (collections redesign, T3).
    """
    applied = AppliedFilter(
        filter_id=f"col-{collection_id}",
        field_id=COLLECTION_FIELD_ID,
        label="collectionId",
        operator="eq",
        value=collection_id,
        display_value=collection_id,
        source=FilterSource.USER,
        editable=True,
        removable=True,
    )
    if readable is not None and not readable(collection_id):
        plan.add_filter(applied)
        return [dict(_UNEVALUABLE_NARROWING)]
    physical = bindings.resolve(COLLECTION_FIELD_ID, Operation.FILTER)
    if physical is None:
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.FIELD_NOT_PROVISIONED,
                reason="projectionBindingMissing",
                field_id=COLLECTION_FIELD_ID,
                feature="filter",
                detail="collection filter cannot be evaluated here, so this lane contributes nothing: field is not bound for filtering",
                user_visible=True,
            )
        )
        return [dict(_UNEVALUABLE_NARROWING)]
    plan.add_filter(applied)
    return [{"term": {physical: collection_id}}]


def _typed_clause(physical: str, operator: str, value: object) -> dict[str, Any] | None:
    """One typed clause. No scripts, no raw DSL — the same vocabulary facets compile to.

    Returns ``None`` for an unknown operator so the caller can NAME it. Raising would
    take the whole query down for one misauthored filter; guessing a clause would apply a
    constraint the author did not write.
    """
    if operator in {"equals", "is"}:
        return {"term": {physical: value}}
    if operator in {"containsAny", "in"}:
        values = list(value) if isinstance(value, list | tuple) else [value]
        return {"terms": {physical: values}}
    if operator in {"gte", "lte", "gt", "lt"}:
        return {"range": {physical: {operator: value}}}
    if operator == "between" and isinstance(value, list | tuple) and len(value) == 2:
        return {"range": {physical: {"gte": value[0], "lte": value[1]}}}
    return None


#: Mapping types whose values a ``term`` query can match without regard to case.
_CASE_FOLDABLE_TYPES = frozenset(
    {"keyword", "text", "wildcard", "constant_keyword", "match_only_text"}
)


def _values_clause(physical: str, values: list[Any], mapping_type: str | None) -> dict[str, Any]:
    """One field's selected values, OR'd — matched without regard to case on string fields.

    A reader types `@format:MP4` and the corpus holds `mp4`; a ``keyword`` field treats those as
    different terms, so the filter silently matched nothing. Case is not something a reader
    should have to know about a value they typed, so string values on a string field compile to
    ``case_insensitive`` term queries.

    Exact ``terms`` stays for everything else: numbers, booleans and dates have no case (and
    reject the option), and a value with no cased character — an id, a year — gains nothing
    from it while costing an automaton per value.
    """
    if (
        mapping_type in _CASE_FOLDABLE_TYPES
        and values
        and all(isinstance(v, str) for v in values)
        and any(v.lower() != v.upper() for v in values)
    ):
        terms = [{"term": {physical: {"value": v, "case_insensitive": True}}} for v in values]
        if len(terms) == 1:
            return terms[0]
        return {"bool": {"should": terms, "minimum_should_match": 1}}
    return {"terms": {physical: values}}


def _display_value(value: object) -> str:
    """One selected value as a chip shows it — ``true``, not Python's ``True``."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _target_kind_filter(profile: SearchProfile, plan: SearchPlan) -> list[dict[str, Any]]:
    """Compile ``profile.targets`` into a ``document_kind`` filter.

    ALWAYS emitted, even when the profile declares every target that exists today.
    The temptation is to skip the clause as a no-op when nothing would be excluded,
    and that is exactly the shape that breaks on the next kind.

    The original argument for it was that ``entity`` documents would one day land in
    the shared projection and an unfiltered profile would start returning them. Kinds
    now live in one channel each (``content_kinds.PROJECTION_FOR_KIND``), so that
    particular sentence no longer describes anything — but the conclusion survives on
    two grounds the split does not touch. A profile targeting several kinds spans
    several projections, and a per-kind restriction on a multi-index search is exactly
    this clause. And the empty case is unconditional in any topology:

    A profile whose targets resolve to no kind gets ``match_none`` rather than
    everything. ``validate_profile`` blocks publishing one, so reaching here means
    the vocabulary changed under an already-published profile; answering "no
    results, and here is why" beats answering with the whole index.
    """
    kinds, unknown = document_kinds_for(profile.targets)
    for target in unknown:
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="unknownProfileTarget",
                feature="target",
                detail=f"target {target!r} matches no document kind and was ignored",
                user_visible=True,
            )
        )
    if not kinds:
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.TARGET_UNAVAILABLE,
                reason="noTargetableDocumentKind",
                feature="target",
                detail="profile targets resolve to no document kind; no results can match",
                user_visible=True,
            )
        )
        return [{"match_none": {}}]

    plan.add_filter(
        AppliedFilter(
            filter_id="sys-document-kind",
            field_id=DOCUMENT_KIND_FIELD,
            label="Result type",
            operator="containsAny",
            value=list(kinds),
            display_value=", ".join(kinds),
            source=FilterSource.SYSTEM,
            editable=False,
            removable=False,
        )
    )
    return [{"terms": {DOCUMENT_KIND_FIELD: list(kinds)}}]


#: What a lane compiles a user narrowing it cannot evaluate to: nothing.
#:
#: Dropping the clause WIDENS the lane — the reader asked for images and every segment of
#: every video came back, and "a format that does not exist" returned an interview. On a test deployment
#: the segment projection binds none of the asset facets, so every asset filter was void on
#: the moments rail, and the plan could not say so: it is taken from the first channel's
#: compilation. A document cannot be shown to satisfy a constraint on a field its
#: projection does not carry, so it is excluded. Profile-owned scope filters keep their
#: separate, named widening (`scopeFilterUnbound`), which the publish gate refuses.
_UNEVALUABLE_NARROWING: dict[str, Any] = {"match_none": {}}


def _facet_filters(
    selections: dict[str, list[str]],
    ranges: dict[str, dict[str, str]],
    presence: dict[str, str],
    profile: SearchProfile,
    bindings: BindingProjection,
    plan: SearchPlan,
) -> list[dict[str, Any]]:
    """Compile user facet selections into terms/range/exists clauses.

    Semantics: multiple values within ONE field are OR; different
    fields are AND. A selection on a field the profile does not expose is
    ignored — a caller cannot filter on a field the profile withheld — but it is
    ignored LOUDLY: the drop is recorded on the plan.

    Ignoring silently is what shipped, and it read as a working filter. A range of
    ``gte: 1_000_000_000`` on a bound duration came back with every document and
    `dropped: []`, which is indistinguishable from "the filter ran and everything
    matched" — the silent facet-over-nothing outcome the binding model exists to
    remove. The two causes carry DIFFERENT reasons on purpose: `fieldNotExposedByProfile`
    is fixed by editing the profile, `projectionBindingMissing` by activating a
    revision, and collapsing them would send an administrator to the wrong place.
    """
    # The entity fields the profile filters through (2) are allowed whether or
    # not an author also exposed them as facets: `filters.entities` is a profile capability
    # the route resolves to these ids, not a facet the reader clicked.
    entity_fields = set(profile.entities.entity_field_ids)
    allowed = {b.field_id for b in profile.facets} | entity_fields
    clauses: list[dict[str, Any]] = []

    for field_id, values in sorted(selections.items()):
        # An empty selection expresses no constraint, so dropping it removes
        # nothing — reporting it would train users to ignore the plan.
        if not values:
            continue
        if field_id not in allowed:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_ENABLED,
                    reason="fieldNotExposedByProfile",
                    field_id=field_id,
                    feature="filter",
                    detail="selection ignored: the profile does not expose this field as a facet",
                    user_visible=True,
                )
            )
            continue
        physical = bindings.resolve(field_id, Operation.FILTER) or bindings.resolve(
            field_id, Operation.FACET
        )
        if physical is None:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=field_id,
                    feature="filter",
                    detail="selection cannot be evaluated here, so this lane contributes nothing: field is not bound for filtering",
                    user_visible=True,
                )
            )
            clauses.append(dict(_UNEVALUABLE_NARROWING))
            continue
        # Entity ids stay exact: they are identifiers the route resolved, not values a reader
        # typed, and an id that differs only in case is a different entity.
        binding = bindings.get(field_id)
        foldable = binding is not None and field_id not in entity_fields
        clauses.append(_values_clause(physical, values, binding.mapping_type if foldable else None))
        plan.add_filter(
            AppliedFilter(
                filter_id=f"flt-{field_id}",
                field_id=field_id,
                label=field_id,
                operator="containsAny",
                value=values,
                # `str()` per value: a JSON caller filtering a boolean or numeric field sends
                # `true` or `3`, which the `terms` clause takes as-is, and a bare join raised
                # TypeError on it — a 500 for a well-formed filter.
                display_value=", ".join(_display_value(v) for v in values),
                source=FilterSource.USER,
                editable=True,
                removable=True,
            )
        )

    for field_id, bound in sorted(ranges.items()):
        if field_id not in allowed:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_ENABLED,
                    reason="fieldNotExposedByProfile",
                    field_id=field_id,
                    feature="filter",
                    detail="range ignored: the profile does not expose this field as a facet",
                    user_visible=True,
                )
            )
            continue
        physical = bindings.resolve(field_id, Operation.FILTER) or bindings.resolve(
            field_id, Operation.FACET
        )
        if physical is None:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=field_id,
                    feature="filter",
                    detail="range cannot be evaluated here, so this lane contributes nothing: field is not bound for filtering",
                    user_visible=True,
                )
            )
            clauses.append(dict(_UNEVALUABLE_NARROWING))
            continue
        spec = {k: v for k, v in bound.items() if k in {"gte", "lte"} and v not in (None, "")}
        if not spec:
            continue
        clauses.append({"range": {physical: spec}})
        plan.add_filter(
            AppliedFilter(
                filter_id=f"rng-{field_id}",
                field_id=field_id,
                label=field_id,
                operator="between",
                value=spec,
                display_value=" to ".join(str(v) for v in spec.values()),
                source=FilterSource.USER,
                editable=True,
                removable=True,
            )
        )

    for field_id, mode in sorted(presence.items()):
        if field_id not in allowed:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_ENABLED,
                    reason="fieldNotExposedByProfile",
                    field_id=field_id,
                    feature="filter",
                    detail=(
                        "presence filter ignored: the profile does not expose this field as a facet"
                    ),
                    user_visible=True,
                )
            )
            continue
        physical = bindings.resolve(field_id, Operation.FILTER) or bindings.resolve(
            field_id, Operation.FACET
        )
        if physical is None:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=field_id,
                    feature="filter",
                    detail="presence filter cannot be evaluated here, so this lane contributes nothing: field is not bound for filtering",
                    user_visible=True,
                )
            )
            clauses.append(dict(_UNEVALUABLE_NARROWING))
            continue
        if mode not in PRESENCE_MODES:
            # The route answers 400 for this, so it is normally unreachable — but the domain
            # is also called directly by tests and by any future caller, and a mode this
            # function does not understand must not compile to "no filter" and a full page.
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_ENABLED,
                    reason="unsupportedPresenceMode",
                    field_id=field_id,
                    feature="filter",
                    detail=f"presence filter ignored: {mode!r} is not exists or missing",
                    user_visible=True,
                )
            )
            continue

        exists = {"exists": {"field": physical}}
        # `missing` is the negation, wrapped so it stays ONE filter-context clause. Returning
        # a bare `must_not` would need the caller to know these clauses are not all `filter`
        # entries, and every other clause here is.
        clauses.append(exists if mode == PRESENCE_EXISTS else {"bool": {"must_not": [exists]}})
        plan.add_filter(
            AppliedFilter(
                filter_id=f"prs-{field_id}",
                field_id=field_id,
                label=field_id,
                operator="exists" if mode == PRESENCE_EXISTS else "notExists",
                value=mode,
                display_value=mode,
                source=FilterSource.USER,
                editable=True,
                removable=True,
            )
        )

    return clauses


# ---------------------------------------------------------------------------
# Aggregations + sort
# ---------------------------------------------------------------------------


def build_aggregations(
    profile: SearchProfile, bindings: BindingProjection, plan: SearchPlan
) -> dict[str, Any]:
    """Build facet aggregations through the binding resolver.

    This is the path Bug 1 actually took. Aggregations are a CLAUSE for binding
    purposes: an unbound facet is omitted and named, never emitted
    against a guessed field name where OpenSearch would answer with empty buckets.

    Counts are computed on the filtered result set — the caller applies the
    authorization filters to the same request body — so bucket counts cannot leak
    the cardinality of unauthorized documents.
    """
    aggs: dict[str, Any] = {}
    for facet in profile.facets:
        physical = bindings.resolve(facet.field_id, Operation.FACET)
        if physical is None:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=facet.field_id,
                    feature="facet",
                    detail="facet omitted: no facet binding in this projection revision",
                )
            )
            continue
        if facet.control == "range":
            aggs[facet.field_id] = {"stats": {"field": physical}}
        else:
            aggs[facet.field_id] = {
                "terms": {"field": physical, "size": 50},
                # A raw `doc_count` on a shared index counts an asset AND each
                # of its moments, so "video (13)" over one video with twelve
                # transcribed moments is off by twelve. Every terms facet therefore
                # carries a distinct-asset count beside its document count, and the
                # gateway reports that as the bucket's `count`.
                #
                # Uniform rather than only on the fields that happen to span kinds: a
                # per-field rule would need kind knowledge the binding does not record,
                # and it would be wrong the first time a segment-only field gained an
                # asset-level equivalent. On an asset-only field the two counts are
                # equal, so the uniform rule costs nothing there.
                "aggs": {FACET_ASSET_COUNT_AGG: _asset_cardinality()},
            }
    return aggs


def _asset_cardinality() -> dict[str, Any]:
    """A distinct-``asset_id`` count. See :data:`_CARDINALITY_PRECISION`."""
    return {
        "cardinality": {
            "field": ASSET_ID_FIELD,
            "precision_threshold": _CARDINALITY_PRECISION,
        }
    }


def build_count_aggregations() -> dict[str, Any]:
    """Per-kind counts, and the number of assets they are spread across.

    Not a facet, and not derived from one: these are the counts that replace a single
    blended ``total``. A blended total over a shared index is the one number that
    cannot be interpreted — "47 results" for a mix of assets and moments answers
    neither "how many videos" nor "how many places to look".

    Profile-independent on purpose. A profile decides what a user may FILTER on; how
    many of each kind matched is a property of the answer, so withholding it behind a
    facet binding would let a profile hide the shape of its own result set.
    """
    return {
        KIND_COUNT_AGG: {"terms": {"field": DOCUMENT_KIND_FIELD, "size": _KIND_COUNT_SIZE}},
        ASSET_COUNT_AGG: _asset_cardinality(),
    }


#: Intrinsic sort keys that exist on every projection independent of bindings.
_INTRINSIC_SORTS: dict[str, tuple[str, str]] = {
    "relevance": ("_score", "desc"),
    "updatedAt": ("updated_at", "desc"),
    "createdAt": ("created_at", "desc"),
}

#: Sort keys that need no binding, exposed so the route can tell a schema-field sort (which
#: must resolve against a projection, and is refused when it resolves against none) from one
#: the projections carry unconditionally.
INTRINSIC_SORT_KEYS: frozenset[str] = frozenset(_INTRINSIC_SORTS)


def physical_sort_field(sort_key: str, *, sort_binding: FieldBinding | None = None) -> str | None:
    """The document field an IN-PROCESS ordering should read for ``sort_key``.

    Exists for the semantic + field-sort path, which cannot delegate ordering to the index.
    A vector lane is ordered by similarity and has no sort value to merge on, so a field
    sort over a semantically-selected set has to be applied to the fused rows after
    retrieval — and that needs the same physical field the index clause would have used, or
    the two orderings disagree about what "sort by duration" means.

    Resolved through the SAME two sources :func:`build_sort` uses, deliberately: the
    intrinsic table for keys every projection carries, and the cross-projection binding for
    a schema field. Duplicating the mapping here is how the in-process order would silently
    drift from the index order the moment one of them gained a key.

    Returns ``None`` when the key is relevance (no field to read) or when a schema-field
    sort resolved against no binding — the caller keeps the fused order rather than
    inventing one.
    """
    if sort_key == "relevance":
        return None
    intrinsic = _INTRINSIC_SORTS.get(sort_key)
    if intrinsic is not None:
        physical, _default = intrinsic
        return physical
    if sort_binding is None:
        return None
    return sort_binding.operation_fields.get(Operation.SORT)


#: Stable tiebreaker so ``search_after`` cursors stay deterministic on ties.
#: The stable tiebreak, on a GLOBALLY unique field.
#:
#: Was `asset_id`, which is not unique across the documents one search returns: an
#: asset and all of its segments carry the same one. That was first noticed on the
#: unified `content-search` index, where the collision sat inside a single index; the
#: per-kind split did NOT retire it, because a blended search reads `asset` and
#: `segment` together and fuses the rows, so the duplicate `asset_id` values
#: meet in the result set instead of in the index. Ties then break arbitrarily between
#: documents sharing a sort value, so a `search_after` cursor could resume at a
#: different point than it stopped — pages repeating or skipping rows, with nothing in
#: the response to indicate it. `doc_id` is the document's own identity, written as a
#: field precisely because `_id` cannot be returned in `sort` and so cannot be carried
#: in a cursor.
_TIEBREAK = {"doc_id": {"order": "asc", "unmapped_type": "keyword"}}


def build_sort(
    sort_key: str,
    order: str,
    *,
    profile: SearchProfile,
    bindings: BindingProjection,
    plan: SearchPlan,
    has_query: bool,
    sort_binding: FieldBinding | None = None,
) -> list[dict[str, Any]]:
    """Build the sort clause, resolving schema-field sorts through bindings.

    Bug 1d lived here: a sortable-but-not-filterable field had no wire type in
    the facet surface, fell through to ``"<field>.keyword"``, and its
    ``unmapped_type`` made the sort a silent no-op — the option was advertised in
    the response and then ignored. Now the sort's physical field AND its
    ``unmapped_type`` both come from the binding's recorded mapping type, which is
    independent of whether the field is faceted.

    Args:
        sort_binding: The binding for this sort field resolved across EVERY targeted
            projection, used when this channel's own projection does not bind it. Under a
            field sort every channel MUST sort by the same clause or the merge across
            channels is meaningless (see below), so a channel missing the field sorts by it
            anyway and answers with all-missing values rather than falling back to another
            key.

    **Every channel must sort by the SAME key.** Under a composite cursor the app merges
    already-sorted lanes by comparing their sort tuples, so a channel that quietly fell
    back to `updated_at` while its neighbours sorted by `duration` makes the merged order
    garbage — and garbage that looks perfectly ordered, because each lane is internally
    sorted and the merge cannot tell that it is comparing two different quantities. That is
    why an unbound field here is NAMED and still sorted on, and why a sort no channel at all
    binds is refused upstream instead of being downgraded.
    """
    direction = "asc" if order == "asc" else "desc"

    if sort_key == "relevance":
        if has_query:
            return [
                {"_score": {"order": "desc"}},
                {"updated_at": {"order": "desc", "unmapped_type": "date"}},
                _TIEBREAK,
            ]
        return [{"updated_at": {"order": "desc", "unmapped_type": "date"}}, _TIEBREAK]

    intrinsic = _INTRINSIC_SORTS.get(sort_key)
    if intrinsic is not None:
        physical, _default = intrinsic
        return [{physical: {"order": direction, "unmapped_type": "date"}}, _TIEBREAK]

    allowed = {b.field_id for b in profile.sorts}
    if sort_key not in allowed:
        # Requesting a sort the profile does not expose falls back to the default
        # AND says so, rather than silently reordering.
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.FIELD_NOT_ENABLED,
                reason="sortNotExposedByProfile",
                field_id=sort_key,
                feature="sort",
                detail="sort not offered by this profile; using the default order",
                user_visible=True,
            )
        )
        return [{"updated_at": {"order": "desc", "unmapped_type": "date"}}, _TIEBREAK]

    binding = bindings.get(sort_key)
    physical = binding.field_for(Operation.SORT) if binding else None
    if binding is None or physical is None:
        # This channel's projection does not bind the field, but another targeted one does
        # — otherwise the request would have been refused before compiling. Sort by the
        # field regardless: `unmapped_type` makes it a no-op for this index, so every row
        # here reports a missing value and lands after every row that has one. NAMED,
        # because "all of this lane sorted last" and "this lane returned nothing" look the
        # same in a page and have opposite remedies.
        fallback = sort_binding.field_for(Operation.SORT) if sort_binding else None
        if fallback is None:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=sort_key,
                    feature="sort",
                    detail="sort omitted: no sort binding in this projection revision",
                    user_visible=True,
                )
            )
            return [{"updated_at": {"order": "desc", "unmapped_type": "date"}}, _TIEBREAK]

        plan.add_degradation(
            Degradation(
                kind=DegradationKind.FIELD_NOT_PROVISIONED,
                reason=SORT_FIELD_ABSENT,
                field_id=sort_key,
                feature="sort",
                detail=(
                    f"{bindings.projection!r} does not carry this field, so its rows sort "
                    "after every row that does. They are not excluded — an absent value is "
                    "not a non-match"
                ),
                user_visible=True,
            )
        )
        return [_sort_spec(fallback, direction, sort_binding), _TIEBREAK]

    return [_sort_spec(physical, direction, binding), _TIEBREAK]


def _sort_spec(physical: str, direction: str, binding: FieldBinding | None) -> dict[str, Any]:
    """One sort clause entry: field, direction, unmapped type, and nulls last.

    ``missing: "_last"`` in BOTH directions. "Last" is a third rank outside the value
    order, not "smallest" — a sentinel value would invert with the direction and put every
    row that lacks the field on page one of an ascending sort.
    """
    spec: dict[str, Any] = {"order": direction, "missing": "_last"}
    unmapped = binding.unmapped_type() if binding else None
    if unmapped:
        spec["unmapped_type"] = unmapped
    return {physical: spec}


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------


def _ranking_clauses(
    profile: SearchProfile, bindings: BindingProjection, plan: SearchPlan
) -> list[dict[str, Any]]:
    """Typed document boosts. No scripts, no raw DSL."""
    clauses: list[dict[str, Any]] = []
    for rule in profile.ranking_rules:
        physical = bindings.resolve(rule.field_id, Operation.FILTER)
        if physical is None:
            plan.add_degradation(
                Degradation(
                    kind=DegradationKind.FIELD_NOT_PROVISIONED,
                    reason="projectionBindingMissing",
                    field_id=rule.field_id,
                    feature="ranking",
                    detail=f"ranking rule {rule.rule_id!r} skipped: field not bound",
                )
            )
            continue
        if rule.operator == "equals":
            clauses.append({"term": {physical: {"value": rule.value, "boost": rule.boost}}})
    return clauses


# ---------------------------------------------------------------------------
# Top-level
# ---------------------------------------------------------------------------


def build_query(
    *,
    tenant_id: str,
    parsed: ParsedQuery,
    profile: SearchProfile,
    bindings: BindingProjection,
    facet_selections: dict[str, list[str]] | None = None,
    facet_ranges: dict[str, dict[str, str]] | None = None,
    facet_presence: dict[str, str] | None = None,
    sort_key: str = "relevance",
    order: str = "desc",
    page_size: int = 24,
    search_after: list | None = None,
    include_deleted: bool = False,
    semantic_requested: bool = False,
    degradations: tuple[Degradation, ...] = (),
    channel: Any = None,
    sort_binding: FieldBinding | None = None,
    collection_id: str | None = None,
    collection_readable: Callable[[str], bool] | None = None,
) -> BuiltQuery:
    """Compile a complete OpenSearch request body plus its explanatory plan.

    ``channel`` compiles for ONE channel: its keyword fields, its namespace scope, and
    the projection its bindings belong to. That is the only correct unit once each kind
    has its own index — a field is bound in exactly one projection, so a body built from
    the profile's flattened field set would name fields the target index does not have,
    and ``combined_fields`` answers that with a 400 on the whole request rather than
    skipping the clause.

    ``channel=None`` compiles from the flattened set, which is what a single-projection
    caller wants and what the tests for clause SHAPE use.

    ``collection_id`` narrows to the members of one collection (exact match on
    ``collection_ids``). ``collection_readable`` is the hook for the caller's
    readable-collection check: see :func:`_collection_filter`.
    """
    semantic_applied = semantic_requested and semantic_is_executable(profile)
    plan = SearchPlan(
        profile_id=profile.profile_id,
        profile_revision=profile.revision,
        profile_status=profile.status.value,
        search_mode=profile.search_mode.value,
        semantic_requested=semantic_requested,
        semantic_applied=semantic_applied,
        original_text=parsed.original_text,
        projection=bindings.projection,
        projection_revision=bindings.revision,
    )
    plan.extend_degradations(degradations)

    # A semantic request that cannot run is NAMED rather than quietly answered with
    # keyword hits. The toggle is a user-visible control, so the omission is
    # user-visible too: "Semantic is on and nothing changed" otherwise has no
    # evidence anywhere in the response.
    if semantic_requested and not semantic_applied:
        in_semantic_mode = profile.search_mode in SEMANTIC_MODES
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.STRATEGY_UNAVAILABLE,
                reason=(
                    "semanticRetrievalUnavailable"
                    if in_semantic_mode
                    else "semanticNotSupportedByProfile"
                ),
                feature="retrieval",
                detail=(
                    "semantic retrieval requested but no vector read path is active: "
                    "keyword results only"
                    if in_semantic_mode
                    else f"profile search mode {profile.search_mode.value!r} has no "
                    "semantic half: keyword results only"
                ),
                user_visible=True,
            )
        )

    # Truncation is reported with the specific text dropped, not as a
    # bare boolean — otherwise the user sees fewer OR-groups than they typed with
    # no visible cause.
    if parsed.dropped_terms:
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.TERMS_TRUNCATED,
                reason="maxTermsExceeded",
                feature="keyword",
                detail=f"dropped terms: {', '.join(parsed.dropped_terms)}",
                user_visible=True,
            )
        )
    if parsed.dropped_groups:
        plan.add_degradation(
            Degradation(
                kind=DegradationKind.TERMS_TRUNCATED,
                reason="maxOrGroupsExceeded",
                feature="keyword",
                detail=f"dropped alternatives: {', '.join(parsed.dropped_groups)}",
                user_visible=True,
            )
        )

    must = _keyword_clauses(parsed, profile, bindings, plan, channel=channel)
    filters = _access_filters(tenant_id, include_deleted=include_deleted, plan=plan)
    filters.extend(_target_kind_filter(profile, plan))
    # The channel's own namespace scope, and the profile's own scope filters. Both are
    # always emitted when present: a scope a profile declared must not depend on which
    # facets the user happened to set.
    filters.extend(_namespace_filter(channel, plan))
    # The reader's and the profile's OWN narrowing, recorded separately (see `BuiltQuery`).
    narrowing = _scope_filter_clauses(profile, bindings, plan)
    narrowing.extend(
        _facet_filters(
            facet_selections or {},
            facet_ranges or {},
            facet_presence or {},
            profile,
            bindings,
            plan,
        )
    )
    if collection_id:
        narrowing.extend(_collection_filter(collection_id, bindings, plan, collection_readable))
    filters.extend(narrowing)
    should = _ranking_clauses(profile, bindings, plan)

    bool_query: dict[str, Any] = {"filter": filters}
    if must:
        bool_query["must"] = must
    else:
        bool_query["must"] = [{"match_all": {}}]
    if not include_deleted:
        bool_query["must_not"] = [
            {"terms": {"status": list(_EXCLUDED_STATUSES)}},
            {"terms": {"lifecycle_state": list(_SUPERSEDED_LIFECYCLE)}},
        ]
    if should:
        bool_query["should"] = should

    plan.keyword_plan = KeywordPlan(
        parsed_query=parsed,
        field_boosts=tuple((b.field_id, b.boost) for b in profile.keyword_fields),
    )

    body: dict[str, Any] = {
        "size": page_size,
        "query": {"bool": bool_query},
        "sort": build_sort(
            sort_key,
            order,
            profile=profile,
            bindings=bindings,
            plan=plan,
            has_query=not parsed.is_empty,
            sort_binding=sort_binding,
        ),
        # Exact document totals, so every count derived from them is trustworthy;
        # computed against the filtered set, so it cannot disclose unauthorized
        # document counts.
        "track_total_hits": True,
    }

    # The two agg namespaces cannot collide: a facet is named by its logical field id,
    # and every one of those carries a dot or a dash, which the count names deliberately
    # do not (see `KIND_COUNT_AGG`). `aggs` is therefore always non-empty, so the
    # response always carries counts even when a profile exposes no facets at all.
    aggs = build_count_aggregations()
    aggs.update(build_aggregations(profile, bindings, plan))
    body["aggs"] = aggs
    if search_after:
        body["search_after"] = search_after

    return BuiltQuery(body=body, plan=plan, narrowing=narrowing)
