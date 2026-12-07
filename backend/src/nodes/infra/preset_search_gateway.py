"""OpenSearch gateway for node presets — search, sort and cross-partition merge.

Backs the preset library (``GET /nodes/presets``) with real relevance search, sort
on any field, and the ``scope=all`` merge of a tenant's own presets with the shared
system/platform catalog. DynamoDB remains the source of truth; this index is a
projection maintained by ``workers/nodes_search_indexer`` off the nodes table stream.

WHAT THIS REPLACED, AND WHY IT MATTERS
--------------------------------------
The library read was a single DynamoDB partition query with a client-side filter.
Three consequences, all user-visible:

* search could not reach the server at all, so the page filtered one loaded page and
  confidently rendered "No results" for a library it had not looked at;
* ``Limit`` applies to items SCANNED, before the filter, so pages came back short
  while still advertising more;
* a tenant caller could not see the shipped catalog, because one query cannot span
  two partitions.

All three are properties of paging a filtered key-value scan. Moving the read to
OpenSearch removes them rather than working around them.

TENANT ISOLATION IS MANDATORY AND CENTRAL
-----------------------------------------
Presets are the first entity whose single query must span a tenant partition **and**
a shared one:

    owner_tenant_id = {caller}  OR  origin IN (system, platform)

That ``OR`` is exactly the shape that leaks cross-tenant when it drifts, so it is
built once in :meth:`_scope_filter` and applied as a mandatory ``filter`` clause on
every query. No caller-supplied parameter can widen it — ``scope`` only ever
NARROWS what the predicate already allows.

"""

from __future__ import annotations

import base64
import binascii
import json
from typing import Any

from aws_lambda_powertools import Logger
from domain.presets import NodePreset
from opensearchpy.exceptions import NotFoundError, OpenSearchException

from infra.preset_search_mappings import (
    INDEX_PRESETS,
    PRESETS_MAPPING,
    TEMPLATE_PRESETS,
    index_template_body,
)

logger = Logger(child=True)

#: Sortable field -> (OpenSearch field, unmapped_type).
#:
#: ``name`` sorts on its ``.keyword`` sub-field: it is ``text`` (it is what the
#: free-text query matches) and a ``text`` field has no doc values to sort on.
_SORT_SPEC: dict[str, tuple[str, str]] = {
    "name": ("name.keyword", "keyword"),
    "updated_at": ("updated_at", "date"),
    "created_at": ("created_at", "date"),
    "origin": ("origin", "keyword"),
    "node_id": ("node_id", "keyword"),
    "revision": ("revision", "integer"),
    # The unique key. Appended to every sort chain and excluded from the
    # caller-facing allowlist below.
    "doc_key": ("doc_key", "keyword"),
}

_UNIQUE_SORT_FIELD = "doc_key"
VALID_SORT_FIELDS = frozenset(_SORT_SPEC) - {_UNIQUE_SORT_FIELD}
VALID_SORT_ORDERS = frozenset({"asc", "desc"})

#: ``mine`` = the caller's own tenant presets; ``shared`` = the system/platform
#: catalog; ``all`` = both. Narrowing only — see :meth:`_scope_filter`.
VALID_SCOPES = frozenset({"mine", "shared", "all"})

_SHARED_ORIGINS = ("system", "platform")


class PresetSearchUnavailableError(Exception):
    """Raised when OpenSearch cannot serve a preset query.

    Callers fall back to the DynamoDB read path rather than showing an empty
    library: an outage must degrade the listing (unsorted, unsearched), never
    report "you have no presets".
    """


def _get_client() -> Any:
    from opensearch_client import get_client

    return get_client()


def _encode_cursor(sort_values: list[Any]) -> str:
    return base64.b64encode(json.dumps(sort_values).encode()).decode()


def _decode_cursor(cursor: str, expected_len: int) -> list[Any] | None:
    """Decode a ``search_after`` cursor, or ``None`` when it cannot be used.

    A cursor is the previous page's sort values, positionally, so it is only
    meaningful against the sort that minted it. Rejected when malformed OR when its
    length no longer matches the sort chain — which is what catches a cursor minted
    before the sort changed. Returning ``None`` degrades to re-reading page one
    instead of letting OpenSearch reject the whole search.
    """
    try:
        values = json.loads(base64.b64decode(cursor).decode())
    except (ValueError, binascii.Error, UnicodeDecodeError):
        logger.warning("Discarding unreadable preset cursor")
        return None
    if not isinstance(values, list) or len(values) != expected_len:
        logger.warning(
            "Discarding preset cursor minted against a different sort",
            extra={"cursor_len": len(values) if isinstance(values, list) else None},
        )
        return None
    return values


#: ``NodePreset`` string fields the indexer writes as ``null`` when the table item
#: carried an empty string (``item.get(...) or None``). The model wants ``str``.
_NULLABLE_STR_FIELDS = ("created_at", "updated_at", "description", "icon")


def _hit_source(hit: dict[str, Any]) -> dict[str, Any]:
    """The hit's ``_source`` with indexed ``null`` strings folded back to ``""``.

    The indexer maps an empty ``updated_at`` on the table item to ``null`` so the
    ``date`` mapping accepts it. Reading it back through ``NodePreset`` (a ``str``
    field) then failed validation — and one such document failed the WHOLE page,
    turning every shared-scope library read into a 400 (seen live on a test deployment after
    a seeder metadata refresh, which wrote the empty string in the first place).
    The write is fixed in ``PresetRepository.put_system_pointer``; this keeps a
    document already indexed that way from taking the library down.
    """
    source = dict(hit["_source"])
    for field in _NULLABLE_STR_FIELDS:
        if source.get(field) is None:
            source[field] = ""
    return source


class PresetSearchGateway:
    """Search gateway for the node-preset index."""

    def __init__(self, index_name: str = INDEX_PRESETS, client: Any = None) -> None:
        self._index_name = index_name
        self._client = client

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = _get_client()
        return self._client

    # ------------------------------------------------------------------
    # Schema convergence
    # ------------------------------------------------------------------

    def ensure_index(self) -> None:
        """Converge the index onto the explicit mapping. Never raises.

        Two layers, each independently sufficient:

        1. an index TEMPLATE, so any creation path picks up the schema — including
           OpenSearch auto-create from a plain document write, which is how a warm
           container writing right after an index delete silently dynamic-maps
           every field;
        2. create-if-missing with the mapping body.

        Failures are logged, never raised: the indexer must keep draining its stream
        even with degraded schema convergence, and every cold start retries.
        """
        client = self.client
        try:
            client.indices.put_index_template(
                name=TEMPLATE_PRESETS, body=index_template_body(self._index_name)
            )
        except OpenSearchException:
            logger.exception(
                "Failed to put preset index template — auto-created indexes will be "
                "dynamic-mapped until this succeeds",
                extra={"index": self._index_name},
            )
        try:
            if not client.indices.exists(index=self._index_name):
                client.indices.create(index=self._index_name, body=PRESETS_MAPPING)
                logger.info("Created preset index", extra={"index": self._index_name})
        except OpenSearchException as exc:
            if "resource_already_exists_exception" in str(getattr(exc, "error", "") or str(exc)):
                logger.debug("Preset index created concurrently")
            else:
                logger.exception(
                    "Preset index convergence failed", extra={"index": self._index_name}
                )

    # ------------------------------------------------------------------
    # Mandatory scope predicate
    # ------------------------------------------------------------------

    @staticmethod
    def _scope_filter(tenant_id: str, scope: str) -> list[dict[str, Any]]:
        """The visibility predicate, as mandatory ``filter`` clauses.

        ``mine`` and ``shared`` each narrow to one half; ``all`` is the union. Every
        branch is a CLOSED set — there is no code path that omits the predicate, and
        ``scope`` can only pick among subsets of what the caller may already read.

        An empty ``tenant_id`` (a platform-plane caller with no tenant context)
        collapses to ``shared``: it must never fall through to "no tenant filter",
        which would return every tenant's presets.
        """
        mine = {"term": {"owner_tenant_id": tenant_id}}
        shared = {"terms": {"origin": list(_SHARED_ORIGINS)}}

        if not tenant_id or scope == "shared":
            return [shared]
        if scope == "mine":
            return [mine]
        return [{"bool": {"should": [mine, shared], "minimum_should_match": 1}}]

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search_presets(
        self,
        *,
        tenant_id: str,
        scope: str = "mine",
        search: str | None = None,
        origin: list[str] | None = None,
        node_id: list[str] | None = None,
        tags: list[str] | None = None,
        include_deprecated: bool = False,
        sort_by: str = "name",
        sort_order: str = "asc",
        page_size: int = 50,
        next_cursor: str | None = None,
    ) -> tuple[list[NodePreset], str | None]:
        """Search presets the caller may see. Returns ``(presets, next_cursor)``.

        ``sort_by``/``sort_order``/``scope`` are clamped to their allowlists and fall
        back to defaults rather than 400 — an unknown value degrades to the default
        order instead of failing the page.

        Tombstones are excluded unconditionally: there is no read that should offer a
        deleted preset for use, matching the DynamoDB repository's own rule.
        """
        scope = scope if scope in VALID_SCOPES else "mine"
        sort_by = sort_by if sort_by in VALID_SORT_FIELDS else "name"
        sort_order = sort_order if sort_order in VALID_SORT_ORDERS else "asc"

        filters: list[dict[str, Any]] = self._scope_filter(tenant_id, scope)
        # Deleted is a hard exclusion, not a caller choice.
        filters.append({"term": {"deleted": False}})
        if not include_deprecated:
            filters.append({"term": {"deprecated": False}})
        if node_id:
            # `terms`, not `term`: the node axis is a real multi-select in the UI, so
            # "presets for mediaconvert-submit OR audio-proxy" has to be expressible.
            # A bare string would still work here (OpenSearch accepts a scalar for
            # `terms`) but the route always hands over a list.
            filters.append({"terms": {"node_id": list(node_id)}})
        if origin:
            filters.append({"terms": {"origin": list(origin)}})
        if tags:
            # AND across tags: "tagged proxy AND web" is the useful reading of two
            # selected tags on one axis.
            filters.extend({"term": {"tags": tag}} for tag in tags)

        must: list[dict[str, Any]] = []
        if search:
            must.append(
                {
                    "multi_match": {
                        "query": search,
                        # A preset is found by its NAME first; description and tags
                        # are secondary. `node_id` is included so typing a node type
                        # narrows the library, which is what the by-node tab did.
                        "fields": ["name^3", "description", "tags^2", "node_id"],
                        "type": "best_fields",
                        "fuzziness": "AUTO",
                    }
                }
            )

        sort = self._build_sort(sort_by, sort_order)
        body: dict[str, Any] = {
            "query": {
                "bool": {
                    "must": must or [{"match_all": {}}],
                    "filter": filters,
                }
            },
            "size": page_size,
            "sort": sort,
        }
        if next_cursor:
            search_after = _decode_cursor(next_cursor, len(sort))
            if search_after is not None:
                body["search_after"] = search_after

        try:
            resp = self.client.search(index=self._index_name, body=body)
        except NotFoundError:
            # The index has not been created yet (fresh environment, or a rebuild in
            # flight). An empty library is the honest answer, and the next indexer
            # cold start converges the schema.
            logger.warning("Preset index missing — returning an empty page")
            return [], None
        except OpenSearchException as exc:
            logger.exception("Preset search failed", extra={"body": body})
            raise PresetSearchUnavailableError() from exc

        hits = resp.get("hits", {}).get("hits", [])
        presets = [NodePreset.model_validate(_hit_source(h)) for h in hits]
        # Only mint a cursor for a FULL page. Minting one for any non-empty page
        # tells the client another page exists on the very last page, so every
        # caller makes one extra request that returns nothing.
        cursor = _encode_cursor(hits[-1]["sort"]) if hits and len(hits) >= page_size else None
        return presets, cursor

    @staticmethod
    def _build_sort(sort_by: str, sort_order: str) -> list[dict[str, Any]]:
        """Requested sort, then the unique key — never just the requested sort.

        ``search_after`` walks the sort values of the previous page's last row, so
        rows that TIE on every clause have no defined relative order between two
        requests: a tied row at a page boundary is returned twice or never. Low
        cardinality makes that routine rather than theoretical — sorting by
        ``origin`` puts thousands of rows in three buckets.
        """
        field, unmapped = _SORT_SPEC[sort_by]
        clauses = [{field: {"order": sort_order, "unmapped_type": unmapped}}]
        if sort_by != _UNIQUE_SORT_FIELD:
            unique_field, unique_unmapped = _SORT_SPEC[_UNIQUE_SORT_FIELD]
            clauses.append({unique_field: {"order": "asc", "unmapped_type": unique_unmapped}})
        return clauses

    # ------------------------------------------------------------------
    # Facets
    # ------------------------------------------------------------------

    def preset_facets(self, *, tenant_id: str, scope: str = "mine") -> dict[str, list[dict]]:
        """Distinct nodes / origins / tags in the caller's visible presets.

        Powers the library's filter controls with real values instead of whatever
        happened to be on the loaded page. Same mandatory scope predicate as
        :meth:`search_presets` — a facet list computed over a wider scope would
        disclose the existence of presets the caller cannot read.
        """
        filters = self._scope_filter(tenant_id, scope if scope in VALID_SCOPES else "mine")
        filters.append({"term": {"deleted": False}})
        body = {
            "query": {"bool": {"must": [{"match_all": {}}], "filter": filters}},
            "size": 0,
            "aggs": {
                "nodes": {"terms": {"field": "node_id", "size": 200}},
                "origins": {"terms": {"field": "origin", "size": 10}},
                "tags": {"terms": {"field": "tags", "size": 200}},
            },
        }
        try:
            resp = self.client.search(index=self._index_name, body=body)
        except NotFoundError:
            return {"nodes": [], "origins": [], "tags": []}
        except OpenSearchException as exc:
            logger.exception("Preset facet query failed")
            raise PresetSearchUnavailableError() from exc

        aggs = resp.get("aggregations") or {}

        def buckets(axis: str) -> list[dict]:
            raw = (aggs.get(axis) or {}).get("buckets") or []
            return [
                {"value": str(b["key"]), "count": int(b.get("doc_count", 0))}
                for b in raw
                if str(b.get("key", "")).strip()
            ]

        return {axis: buckets(axis) for axis in ("nodes", "origins", "tags")}

    # ------------------------------------------------------------------
    # Writes (indexer only)
    # ------------------------------------------------------------------

    def index_preset(self, doc: dict[str, Any]) -> None:
        """Upsert one preset document, keyed on ``doc_key``."""
        self.client.index(index=self._index_name, id=doc["doc_key"], body=doc)

    def delete_preset(self, doc_key: str) -> None:
        """Remove a preset document. A missing document is not an error."""
        self.client.delete(index=self._index_name, id=doc_key, ignore=[404])

    def drop_index(self) -> None:
        """Delete the index so the next convergence rebuilds it with the mapping.

        Mapping types are immutable once set, so a drifted field can only be healed
        by delete + recreate. Reindex-only — never on the stream path.
        """
        try:
            self.client.indices.delete(index=self._index_name)
            logger.info("Dropped preset index", extra={"index": self._index_name})
        except NotFoundError:
            logger.info("Preset index did not exist — nothing to drop")
