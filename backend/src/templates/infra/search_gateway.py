"""OpenSearch search gateway for the Templates Service ``ml-templates`` index.

Single index with a ``doc_type`` discriminator (``package`` | ``resource`` |
``internal_template``). Provides full-text browse with facet/term filters,
``search_after`` cursor pagination, category aggregation, and idempotent
upsert/delete keyed by a per-doc-type document id. The OpenSearch read model is
rebuildable from DynamoDB + S3 (the projector worker keeps it in sync).

Uses the ``opensearch-client`` Lambda layer for a SigV4-signed client; the
client may be injected for tests.

"""

from __future__ import annotations

import base64
import json
import os
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from aws_lambda_powertools import Logger
from domain.availability import RequestEnv, compile_browse_filter
from domain.catalog_query import CatalogQuery, CatalogSort, SortOrder
from domain.errors import CursorContractError
from domain.facets import SELECTABLE_FACET_AXES, FacetAxis, doc_field_for
from domain.partitions import (
    PLATFORM_TENANT_ID,
    SYSTEM_TENANT_ID,
)
from infra.browse_docs import (  # noqa: F401 — re-exported for the projector/API
    _EXTERNAL_DOC_TYPES,
    _PROJECTABLE_ENTITIES,
    build_browse_doc,
    doc_id,
)
from infra.search_mappings import TEMPLATES_MAPPING
from opensearchpy.exceptions import NotFoundError, OpenSearchException, RequestError

logger = Logger(child=True)

DEFAULT_INDEX = "ml-templates"

#: The explicit index body — dynamic mapping is OFF.
#:
#: The schema itself lives in ``infra.search_mappings`` (dependency-free) so CDK
#: loads the SAME definition at synth: the SearchPlatform provisioner registers
#: it as a composable template and creates/converges the index with it on every
#: deploy. A second copy here is how a test deployment ended up with a provisioner-created
#: dynamic-mapped index that 400ed every facet aggregation — see the
#: ``search_mappings`` module docstring for the full incident.
#:
#: Every field the compilers aggregate, filter or sort on must be ``keyword``
#: (or ``date``): under dynamic mapping a string lands as ``text`` and the first
#: real catalog query dies with ``search_phase_execution_exception`` ("text
#: fields are not optimised for ... aggregations and sorting") — found live, not
#: by the suites, because the fakes and Moto never enforce mappings. ``dynamic:
#: false`` keeps an unmapped new doc field render-able (it stays in ``_source``)
#: while making "searchable" a deliberate, single-file change — the same closed-set
#: rule the facet axes follow.
INDEX_BODY: dict[str, Any] = TEMPLATES_MAPPING


def _default_client() -> Any:
    from opensearch_client import get_client

    return get_client()


# The browse-doc MAPPING lives in ``infra.browse_docs`` (pure — the deploy-time
# seeder's Publisher must be importable without the opensearch-client layer).
# Re-exported here so the projector and the API keep their existing imports.


def _availability_filter(tenant_id: str) -> list[dict[str, Any]]:
    """Browse visibility clauses for ``tenant_id``, **compiled** from the spec.

    Not hand-written: ``domain.availability`` owns the gate list and this is one
    of its two evaluators. A clause written here instead would be a
    second rule, and the failure mode of the two drifting is a cross-tenant
    cross-tenant disclosure — a ``deny_tenants`` gate missing from the DSL shows
    a tenant an entry it is explicitly excluded from.

    Environment gates (region, capabilities, integrations, platform version) are
    intentionally *not* in the query: those entries stay visible and flagged.
    """
    return compile_browse_filter(RequestEnv(tenant_id=tenant_id))


def _internal_scope_filter(tenant_id: str) -> dict[str, Any]:
    """The three-partition union, stated over the projection.

    A catalog read is ``SYSTEM ∪ PLATFORM ∪ TENANT#{caller}``. The partitions are
    named explicitly rather than inferred from derived ``scope`` so the union in
    the query is the same union the partition model specifies — and so the degraded base-table
    path can perform provably the same one.
    """
    return {
        "bool": {
            "should": [
                {"terms": {"tenant_id": [SYSTEM_TENANT_ID, PLATFORM_TENANT_ID]}},
                {"term": {"tenant_id": tenant_id}},
            ],
            "minimum_should_match": 1,
        }
    }


def _visibility_clauses(doc_types: Sequence[str], tenant_id: str) -> list[dict[str, Any]]:
    """Steps 1–2 of the fixed composition order: tenant terms, then availability.

    The two planes are gated by different mechanisms and the difference is not
    cosmetic: an external entry's *reach* is governed by per-tenant availability
    targeting, while an internal template's is governed by its partition. Applying
    either rule to the other plane is a disclosure bug — availability targeting on
    partition-scoped content lets another tenant's template through, and the
    partition union on external content hides shipped catalog entries.

    A listing spanning both planes therefore composes them as a **disjunction of
    fully-gated legs**, never as a union of terms with one shared gate.

    ``doc_types`` must be non-empty: an unconstrained listing would apply *neither*
    gate and return every tenant's content.
    """
    if not doc_types:
        raise ValueError("a catalog listing must name at least one doc_type")

    external = [d for d in doc_types if d in _EXTERNAL_DOC_TYPES]
    internal = [d for d in doc_types if d not in _EXTERNAL_DOC_TYPES]

    legs: list[dict[str, Any]] = []
    if external:
        legs.append(
            {
                "bool": {
                    "filter": [
                        {"terms": {"doc_type": sorted(external)}},
                        *compile_browse_filter(RequestEnv(tenant_id=tenant_id)),
                    ]
                }
            }
        )
    if internal:
        legs.append(
            {
                "bool": {
                    "filter": [
                        {"terms": {"doc_type": sorted(internal)}},
                        _internal_scope_filter(tenant_id),
                    ]
                }
            }
        )

    if len(legs) == 1:
        # One plane: hoist the leg's own clauses so the compiled body stays flat
        # and readable — the same clauses, one less level of nesting.
        return list(legs[0]["bool"]["filter"])
    return [{"bool": {"should": legs, "minimum_should_match": 1}}]


def _facet_clauses(
    selections: Mapping[FacetAxis, Sequence[str]],
) -> list[dict[str, Any]]:
    """Facet filters: OR within a group, AND across groups."""
    clauses: list[dict[str, Any]] = []
    for axis in sorted(selections, key=lambda a: a.value):
        values = [v for v in selections[axis] if v]
        if values:
            clauses.append({"terms": {doc_field_for(axis): list(values)}})
    return clauses


def _facet_aggregations(
    selections: Mapping[FacetAxis, Sequence[str]],
    *,
    base_must: Sequence[Mapping[str, Any]] = (),
    base_filter: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """One aggregation per axis, computed as if that axis were **not** selected.

    A count computed under the *full* active filter set answers "how many match
    what I already picked", which for a value the user has not picked is always
    zero — so the rail can never show what adding a second value in the same group
    would yield. Each axis therefore aggregates under every *other* group's
    filters only.

    **Each aggregation must be ``global``, and that is the whole subtlety.**
    Aggregations run over the main query's result set, and the selected axis's own
    ``terms`` clause lives in that query — so a plain ``filter`` sub-aggregation
    can only narrow what it already sees, never widen it. The first version was a
    plain ``filter`` agg, and the effect was that picking one category collapsed
    the CATEGORY group to that single value: every sibling read zero and was
    dropped, so a user could never select a second value in a group they had
    already touched.

    Going ``global`` escapes the query, which means the visibility and free-text
    clauses have to be re-applied here — hence ``base_must``/``base_filter``,
    passed by the one compiler. Omitting them would count documents the caller
    cannot see (a disclosure bug) and ignore the search box.
    """
    aggs: dict[str, Any] = {}
    for axis in SELECTABLE_FACET_AXES:
        others = {a: v for a, v in selections.items() if a != axis}
        scope: list[Mapping[str, Any]] = [*base_filter, *_facet_clauses(others)]
        clause: dict[str, Any] = {"bool": {}}
        if base_must:
            clause["bool"]["must"] = list(base_must)
        if scope:
            clause["bool"]["filter"] = list(scope)
        aggs[axis.value] = {
            # `global` resets the aggregation's document set to the whole index,
            # so the filter below is the ONLY thing narrowing it.
            "global": {},
            "aggs": {
                "scoped": {
                    "filter": clause if clause["bool"] else {"match_all": {}},
                    "aggs": {"values": {"terms": {"field": doc_field_for(axis), "size": 100}}},
                }
            },
        }
    return aggs


def _read_facet_counts(response: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read facet buckets out of an aggregation response.

    Returned as an ordered **list of groups** with the axis carried as a *value*
    (``{"axis": "content_type", ...}``) rather than as a dict key. Axis names must
    be byte-identical between the query string, the projection, the i18n keys and
    the frontend query builder, and the response envelope camelCases dict
    *keys* — which would answer a ``?content_type=`` query with a ``contentType``
    group. Keeping the axis in a value puts it out of reach of case conversion,
    and gives the facet rail a stable render order for free.
    """
    aggregations = response.get("aggregations") or {}
    groups: list[dict[str, Any]] = []
    for axis in sorted(SELECTABLE_FACET_AXES, key=lambda a: a.value):
        node = aggregations.get(axis.value) or {}
        # `global` → `scoped` (the re-applied filter) → `values`. The older shape
        # put `values` directly under the axis; both are read so a response from a
        # not-yet-redeployed API is still parsed rather than silently facet-less.
        scoped = node.get("scoped") or node
        buckets = (scoped.get("values") or {}).get("buckets", [])
        groups.append(
            {
                "axis": axis.value,
                "values": [
                    {"value": b["key"], "count": b["doc_count"]}
                    for b in buckets
                    if b.get("key") != ""
                ],
            }
        )
    return groups


def _read_total(response: Mapping[str, Any]) -> int:
    """Matched-document count from a search response.

    OpenSearch returns ``hits.total`` as ``{"value": n, "relation": ...}`` on
    modern versions and as a bare int on older ones; both shapes are read so the
    count cannot silently become ``0``.
    """
    total = (response.get("hits") or {}).get("total")
    if isinstance(total, Mapping):
        return int(total.get("value") or 0)
    return int(total or 0)


#: One projection field per sort axis (the closed-set rule, for sorting).
#: Every field here must be ``keyword``/``date`` in ``TEMPLATES_MAPPING`` — a
#: ``text`` field in this table is the mapping-drift 400 all over again, which is
#: why the drift test asserts over this map too.
_SORT_FIELD_BY_AXIS: dict[str, str] = {
    CatalogSort.NAME.value: "name.keyword",
    CatalogSort.RECENT.value: "released_at",
    CatalogSort.CATEGORY.value: "category",
    CatalogSort.CONTENT_TYPE.value: "doc_type",
    CatalogSort.KIND.value: "kind",
    CatalogSort.TAGS.value: "tags",
    # The zero-padded shadow field, not the raw version — see version_sort_key.
    CatalogSort.VERSION.value: "version_sort",
}


def _sort_clause(
    sort: CatalogSort | str, order: SortOrder | str | None = None
) -> list[dict[str, Any]]:
    """Deterministic sort — ``_id`` tiebreaks so ``search_after`` cannot loop.

    ``order`` is the caller's explicit direction; ``None`` takes the axis's
    natural one (descending for ``recent``, ascending otherwise). Every clause
    declares ``unmapped_type`` so a not-yet-reprojected index answers the query
    in a degenerate order instead of 400ing it into the degraded listing, and
    ``missing: _last`` keeps docs without the field (unversioned entries, docs
    projected before ``version_sort`` existed) at the end in both directions.

    ``content_type_name`` is the one composite axis: ``doc_type`` then
    ``name.keyword``, which is packages before resources and alphabetical within
    each. It is three elements rather than two, so the cursor's arity is derived
    from this function rather than hardcoded — see :func:`_decode_catalog_cursor`.
    Note the direction applies to BOTH keys: ``desc`` gives resources before
    packages, reverse-alphabetical within each, which is the honest mirror of the
    ascending order rather than a half-reversal.

    Compared by **value**, not identity. Lambda handlers here are importable both
    as ``domain.catalog_query`` (bare, as the runtime does) and as
    ``templates.domain.catalog_query`` (packaged, as the tests do), which yields
    two distinct enum objects for the same member — an ``is`` check then silently
    falls through and the requested sort is ignored.
    """
    sort_value = str(sort)
    natural = "desc" if sort_value == CatalogSort.RECENT.value else "asc"
    direction = str(order) if order else natural

    if sort_value == CatalogSort.CONTENT_TYPE_NAME.value:
        return [
            {"doc_type": {"order": direction, "unmapped_type": "keyword", "missing": "_last"}},
            {"name.keyword": {"order": direction, "unmapped_type": "keyword", "missing": "_last"}},
            {"_id": {"order": "asc"}},
        ]

    field = _SORT_FIELD_BY_AXIS.get(sort_value, "name.keyword")
    unmapped = "date" if field == "released_at" else "keyword"
    return [
        {field: {"order": direction, "unmapped_type": unmapped, "missing": "_last"}},
        {"_id": {"order": "asc"}},
    ]


def _effective_direction(sort: CatalogSort | str, order: SortOrder | str | None) -> str:
    """The direction a listing actually runs under — explicit order, else natural.

    Cursors bind to this *resolved* direction rather than the raw ``order``
    param, so ``order=None`` and an explicit ``order`` naming the axis's natural
    direction — which produce byte-identical orderings — mint interchangeable
    cursors instead of spuriously rejecting each other.
    """
    natural = "desc" if str(sort) == CatalogSort.RECENT.value else "asc"
    return str(order) if order else natural


def _encode_catalog_cursor(
    *, sort: CatalogSort | str, order: SortOrder | str | None, search_after: list[Any]
) -> str:
    """Mint an opaque catalog cursor bound to the sort/order that produced it.

    A ``search_after`` payload is bare sort values, so one minted under one ordering
    is structurally valid under most others and a replay after a sort change would
    resume from a position that means nothing. Recording the axis and resolved
    direction is what lets the decoder refuse that replay instead of silently
    serving a wrong page.
    """
    payload = {
        "s": str(sort),
        "o": _effective_direction(sort, order),
        "a": search_after,
    }
    return base64.b64encode(json.dumps(payload).encode()).decode()


def _decode_catalog_cursor(
    cursor: str, *, sort: CatalogSort | str, order: SortOrder | str | None
) -> list[Any]:
    """Decode a catalog cursor, refusing one minted under a different ordering.

    Raises :class:`CursorContractError` (422, ``TEMPLATE-031``) when the
    recorded sort/order differs from the request's, or when the payload is not
    a shape this service mints — which covers pre-binding bare-list cursors and
    hand-built ones alike. Undecodable input (bad base64 / bad JSON) raises
    ``ValueError`` and maps to the generic 400, as before.
    """
    decoded = json.loads(base64.b64decode(cursor).decode())
    if (
        not isinstance(decoded, dict)
        or not isinstance(decoded.get("a"), list)
        or "s" not in decoded
        or "o" not in decoded
        # Arity is DERIVED from the clause the recorded axis produces, not hardcoded:
        # most axes sort on [field, _id] but `content_type_name` sorts on
        # [doc_type, name, _id]. A hardcoded 2 rejected every cursor that axis minted,
        # which is a first page that works and a second page that 422s.
        or len(decoded["a"]) != len(_sort_clause(decoded["s"], decoded["o"]))
    ):
        raise CursorContractError("cursor is not valid for this listing; restart without a cursor")
    expected_sort, expected_order = str(sort), _effective_direction(sort, order)
    if decoded["s"] != expected_sort or decoded["o"] != expected_order:
        raise CursorContractError(
            f"cursor was minted under sort={decoded['s']} order={decoded['o']} "
            f"and cannot resume sort={expected_sort} order={expected_order}; "
            "restart without a cursor"
        )
    return decoded["a"]


class TemplatesSearchGateway:
    """OpenSearch gateway over the ``ml-templates`` read model."""

    def __init__(self, index_name: str | None = None, client: Any = None) -> None:
        self._index_name = index_name or os.environ.get("TEMPLATES_SEARCH_INDEX", DEFAULT_INDEX)
        self._client = client

    def _os(self) -> Any:
        if self._client is None:
            self._client = _default_client()
        return self._client

    # -- read --------------------------------------------------------------

    def search(
        self,
        *,
        doc_type: str | None = None,
        search: str | None = None,
        filters: dict[str, Any] | None = None,
        requesting_tenant_id: str | None = None,
        page_size: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Browse/search the read model; returns ``(browse_docs, next_cursor)``.

        ``filters`` maps a field to a single value (``term``) or a list (``terms``).
        When ``requesting_tenant_id`` is set, results are additionally constrained to
        entries visible to that tenant: external entries (``package``/``resource``)
        by per-tenant availability targeting and ``internal_template``
        entries by tenant + ``platform`` scope.
        Pagination uses ``search_after`` over a deterministic ``(name, _id)`` sort.
        """
        must: list[dict[str, Any]] = []
        filter_clauses: list[dict[str, Any]] = []

        if doc_type:
            filter_clauses.append({"term": {"doc_type": doc_type}})
        if search:
            must.append(
                {
                    "multi_match": {
                        "query": search,
                        "fields": ["name^3", "description^2", "tags", "search_text"],
                        "type": "best_fields",
                        "fuzziness": "AUTO",
                    }
                }
            )
        for field, value in (filters or {}).items():
            if value is None:
                continue
            if isinstance(value, list | tuple | set):
                filter_clauses.append({"terms": {field: list(value)}})
            else:
                filter_clauses.append({"term": {field: value}})

        if requesting_tenant_id:
            if doc_type in _EXTERNAL_DOC_TYPES:
                filter_clauses.extend(_availability_filter(requesting_tenant_id))
            elif doc_type == "internal_template":
                filter_clauses.append(_internal_scope_filter(requesting_tenant_id))

        body: dict[str, Any] = {
            "size": page_size,
            "query": {
                "bool": {
                    "must": must or [{"match_all": {}}],
                    **({"filter": filter_clauses} if filter_clauses else {}),
                }
            },
            "sort": [
                {"name.keyword": {"order": "asc", "unmapped_type": "keyword"}},
                {"_id": {"order": "asc"}},
            ],
        }
        if cursor:
            body["search_after"] = json.loads(base64.b64decode(cursor).decode())

        try:
            resp = self._os().search(index=self._index_name, body=body)
        except OpenSearchException:
            logger.exception("OpenSearch search failed")
            raise

        hits = resp.get("hits", {}).get("hits", [])
        items = [hit["_source"] for hit in hits]
        next_cursor = (
            base64.b64encode(json.dumps(hits[-1]["sort"]).encode()).decode()
            if hits and len(hits) == page_size
            else None
        )
        return items, next_cursor

    def list_resources_by_kind(
        self,
        kind: str,
        *,
        requesting_tenant_id: str | None = None,
        page_size: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Standalone resources of one kind, from the projection.

        Replaces the retired ``GSI3 KIND#`` read. That index was one of only two
        platform-wide GSI reads on the catalog table, and the tenant re-key
        would have had to either break it or leave a non-tenant-partitioned index
        behind — so the access pattern moved here.
        """
        return self.search(
            doc_type="resource",
            filters={"resource_kind": kind},
            requesting_tenant_id=requesting_tenant_id,
            page_size=page_size,
            cursor=cursor,
        )

    def list_internal_templates_by_domain(
        self,
        domain: str,
        *,
        requesting_tenant_id: str | None = None,
        page_size: int = 20,
        cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Internal templates of one domain, from the projection.

        Replaces the retired ``GSI1 DOMAIN#`` read. Unlike that index this is
        visibility-filtered when ``requesting_tenant_id`` is supplied, so it cannot
        return a template the caller may not see — which the platform-wide GSI
        read could.
        """
        return self.search(
            doc_type="internal_template",
            filters={"domain": domain},
            requesting_tenant_id=requesting_tenant_id,
            page_size=page_size,
            cursor=cursor,
        )

    # -- the sole compiler -------------------------------------------------

    def compile_catalog_query(
        self, *, doc_types: Sequence[str], query: CatalogQuery, requesting_tenant_id: str
    ) -> dict[str, Any]:
        """Compile a :class:`CatalogQuery` into an OpenSearch request body.

        **Composition order is fixed** — tenant terms, then the availability
        specification, then free text, then facet filters. The order is what makes
        the result reviewable: visibility is decided before relevance, so no
        free-text or facet clause can widen what a tenant can see.

        ``doc_types`` is required and non-empty. It used to be an optional single
        ``doc_type``, and ``None`` compiled to a body with *no* visibility clause
        at all — reachable only from a caller that forgot the argument, but a
        cross-tenant listing when reached.

        This is the only place a store query is built, and the body it returns is
        never persisted.
        """
        filter_clauses: list[dict[str, Any]] = []

        # 1–2. tenant terms and the availability specification, per plane
        filter_clauses.extend(_visibility_clauses(doc_types, requesting_tenant_id))

        # 3. free text
        must: list[dict[str, Any]] = []
        if query.q:
            must.append(
                {
                    "multi_match": {
                        "query": query.q,
                        "fields": ["name^3", "description^2", "tags", "search_text"],
                        "type": "best_fields",
                        "fuzziness": "AUTO",
                    }
                }
            )

        # 4. facet filters — OR within a group, AND across groups
        filter_clauses.extend(_facet_clauses(query.facets))

        body: dict[str, Any] = {
            "size": query.page_size,
            # The listing has no page numbers, so the *matched* count is the only
            # count the surface can report — and "filtered from N" is unreadable
            # without it. Left unset OpenSearch stops counting at 10 000 and
            # answers ``relation: "gte"``, which would be reported as an exact
            # total.
            "track_total_hits": True,
            "query": {
                "bool": {
                    "must": must or [{"match_all": {}}],
                    **({"filter": filter_clauses} if filter_clauses else {}),
                }
            },
            "sort": _sort_clause(query.sort, query.order),
            # The aggregations are `global`, so they re-apply visibility and free
            # text themselves — passed in rather than rebuilt, so the counts can
            # never be scoped more loosely than the rows they describe.
            "aggs": _facet_aggregations(
                query.facets,
                base_must=must,
                base_filter=_visibility_clauses(doc_types, requesting_tenant_id),
            ),
        }
        if query.cursor:
            body["search_after"] = _decode_catalog_cursor(
                query.cursor, sort=query.sort, order=query.order
            )
        return body

    def search_catalog(
        self, *, doc_types: Sequence[str], query: CatalogQuery, requesting_tenant_id: str
    ) -> tuple[list[dict[str, Any]], str | None, list[dict[str, Any]], int]:
        """Run a compiled catalog query; return ``(items, next_cursor, facets, total)``."""
        body = self.compile_catalog_query(
            doc_types=doc_types, query=query, requesting_tenant_id=requesting_tenant_id
        )
        try:
            resp = self._os().search(index=self._index_name, body=body)
        except OpenSearchException:
            logger.exception("OpenSearch catalog search failed")
            raise

        hits = resp.get("hits", {}).get("hits", [])
        items = [hit["_source"] for hit in hits]
        next_cursor = (
            _encode_catalog_cursor(
                sort=query.sort, order=query.order, search_after=hits[-1]["sort"]
            )
            if hits and len(hits) == query.page_size
            else None
        )
        return items, next_cursor, _read_facet_counts(resp), _read_total(resp)

    def count_visible(self, *, doc_types: Sequence[str], requesting_tenant_id: str) -> int:
        """How many entries of ``doc_types`` this tenant can see **unfiltered**.

        Compiled by :meth:`compile_catalog_query` from an empty
        :class:`CatalogQuery` rather than by a second hand-built body, so the
        denominator in "2 of 2 · filtered from 8" is provably the same corpus the
        filtered numerator was drawn from. A separately written visibility clause
        here could make a narrowed listing look wider than the catalog it came
        from — or the reverse.
        """
        body = self.compile_catalog_query(
            doc_types=doc_types, query=CatalogQuery(), requesting_tenant_id=requesting_tenant_id
        )
        body["size"] = 0
        body.pop("aggs", None)
        body.pop("sort", None)
        try:
            resp = self._os().search(index=self._index_name, body=body)
        except OpenSearchException:
            logger.exception("OpenSearch catalog count failed")
            raise
        return _read_total(resp)

    def count_by_category(self, doc_types: Iterable[str] | None = None) -> dict[str, int]:
        """Aggregate browse-doc counts by ``category`` (for the categories endpoint)."""
        filter_clauses: list[dict[str, Any]] = []
        if doc_types:
            filter_clauses.append({"terms": {"doc_type": list(doc_types)}})
        body = {
            "size": 0,
            "query": {"bool": {"filter": filter_clauses}} if filter_clauses else {"match_all": {}},
            "aggs": {"categories": {"terms": {"field": "category", "size": 1000}}},
        }
        resp = self._os().search(index=self._index_name, body=body)
        buckets = resp.get("aggregations", {}).get("categories", {}).get("buckets", [])
        return {bucket["key"]: bucket["doc_count"] for bucket in buckets}

    # -- write -------------------------------------------------------------

    def upsert(self, doc: dict[str, Any]) -> None:
        """Index (upsert) a browse doc by its deterministic id."""
        try:
            self._os().index(index=self._index_name, id=doc_id(doc), body=doc)
        except OpenSearchException:
            logger.exception("Failed to index browse doc")
            raise

    def delete(self, document_id: str) -> None:
        """Delete a browse doc by id (no-op if absent)."""
        try:
            self._os().delete(index=self._index_name, id=document_id)
        except NotFoundError:
            logger.info("Browse doc %s not found — nothing to delete", document_id)
        except OpenSearchException:
            logger.exception("Failed to delete browse doc %s", document_id)
            raise

    def ensure_index(self) -> bool:
        """Create the index with its explicit body if absent; returns whether created.

        The writers call this — the projector at cold start and the reprojection
        after its drop — because they are what would otherwise auto-create the
        index by writing to it, and an auto-created index has dynamic mappings
        that 400 the first aggregation (see ``INDEX_BODY``). The API never
        creates the index: a missing index on the read path degrades the listing,
        which is that path's declared fallback.

        An index that already EXISTS is checked for mapping drift rather than
        trusted, because "absent" was never the only way to get an unusable index.
        See :meth:`drifted_aggregatable_fields`.
        """
        client = self._os()
        try:
            if client.indices.exists(index=self._index_name):
                self._warn_on_mapping_drift()
                return False
            client.indices.create(index=self._index_name, body=INDEX_BODY)
        except RequestError as error:
            # Two writers can race exists→create; the loser's failure is the
            # winner's success.
            if "resource_already_exists_exception" in str(error):
                logger.info("Index %s created concurrently — treating as present", self._index_name)
                return False
            raise
        except OpenSearchException:
            logger.exception("Failed to create index %s", self._index_name)
            raise
        logger.info("Created index %s with explicit mappings", self._index_name)
        return True

    def drifted_aggregatable_fields(self) -> list[str]:
        """Fields the live index maps as ``text`` where INDEX_BODY says ``keyword``.

        The bug this exists to catch, found live: ``ml-templates`` had
        ``required_integrations`` mapped as ``text`` while ``INDEX_BODY`` declares
        it ``keyword``. Every catalog listing runs a terms aggregation over the
        facet axes, OpenSearch refuses to aggregate a text field, and so EVERY
        request 400ed and fell into the degraded listing — permanently, in an
        environment where nothing was broken and nothing was logged but a
        message with no exception attached.

        ``ensure_index`` could not have prevented it: the index existed, so it
        returned early. A mapping is only fixed at creation, so an index created
        before a field was added — or auto-created once, before dynamic mapping
        was turned off — keeps the wrong type for as long as it lives.

        Reported rather than repaired. A mapping cannot be changed in place, so
        the repair is a drop-and-reproject, which is destructive-looking (even
        though the read model is rebuildable) and belongs to an operator or the
        reprojection entry point — not to a cold start that happens to notice.
        """
        client = self._os()
        try:
            mapping = client.indices.get_mapping(index=self._index_name)
        except OpenSearchException:
            logger.exception("Could not read the mapping for %s", self._index_name)
            return []

        live = (
            next(iter(mapping.values()), {}).get("mappings", {}).get("properties", {})
            if mapping
            else {}
        )
        expected = INDEX_BODY["mappings"]["properties"]
        drifted = [
            name
            for name, declared in expected.items()
            if declared.get("type") == "keyword"
            and live.get(name, {}).get("type") not in (None, "keyword")
        ]
        return sorted(drifted)

    def _warn_on_mapping_drift(self) -> None:
        """Log any drift loudly. Called on the write path, which runs every deploy."""
        drifted = self.drifted_aggregatable_fields()
        if not drifted:
            return
        logger.warning(
            "Index mapping has drifted from INDEX_BODY — catalog aggregations will "
            "fail and every listing will serve the degraded fallback. Repair with "
            'an on-demand {"action": "reproject"} invocation, which drops and '
            "rebuilds the index from DynamoDB.",
            extra={"index": self._index_name, "drifted_fields": drifted},
        )

    def drop_index(self) -> bool:
        """Delete the whole index if present; returns whether it existed.

        The read model is rebuildable from DynamoDB, so dropping it is a
        recoverable act rather than data loss — and it is the only way to
        guarantee no stale document survives a change to the **document id**,
        which is derived from the catalog key shape. Deleting matched documents
        instead would leave behind anything whose id no longer round-trips.

        The explicit mapping (``INDEX_BODY``) is recreated by ``ensure_index`` —
        the reprojection calls it right after this drop, before re-indexing.
        """
        client = self._os()
        try:
            if not client.indices.exists(index=self._index_name):
                logger.info("Index %s absent — nothing to drop", self._index_name)
                return False
            client.indices.delete(index=self._index_name)
        except NotFoundError:
            logger.info("Index %s vanished before the drop — treating as absent", self._index_name)
            return False
        except OpenSearchException:
            logger.exception("Failed to drop index %s", self._index_name)
            raise
        logger.info("Dropped index %s", self._index_name)
        return True
