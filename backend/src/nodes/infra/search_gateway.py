"""OpenSearch search gateway for the Nodes Service.

Provides ``NodeSearchGateway`` for full-text search, category filtering,
deprecated node exclusion, cursor-based pagination, indexing, and deletion
of node definitions in the OpenSearch ``nodes`` index.

Uses the ``opensearch-client`` Lambda layer for a pre-configured,
SigV4-signed OpenSearch client.

All indexed document fields and query field references use snake_case,
matching the DynamoDB storage convention for the Nodes domain.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from aws_lambda_powertools import Logger
from domain.models import NodeDefinition
from opensearchpy.exceptions import NotFoundError, OpenSearchException

logger = Logger(child=True)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

INDEX_NODES = "nodes"
#: Documents per ``_bulk`` request; a node document is about 2 KB.
BULK_CHUNK_SIZE = 100
#: Per-request timeout for ``_bulk``. The client default (10 s) is sized for one
#: document, and a busy domain answered single index requests in 3-5 s.
BULK_REQUEST_TIMEOUT_S = 60


# ---------------------------------------------------------------------------
# Lazy client loader (same pattern as audit/infra/search_gateway.py)
# ---------------------------------------------------------------------------


def _get_client():
    from opensearch_client import get_client

    return get_client()


_SUMMARY_TRANSLATIONS_FIELD = "summary_translations_json"


def _document(node: NodeDefinition) -> dict[str, Any]:
    """The indexed document: snake_case fields matching DynamoDB and ``NodeDefinition``."""
    return {
        "node_id": node.node_id,
        "category": node.category,
        "title": node.title,
        "summary": node.summary,
        "description": node.description,
        # Stored as one JSON string, not an object: its keys are text paths with
        # dots (connections.inputs.media.label), which a dynamic mapping would read
        # as nested fields, one mapped field per path and locale.
        _SUMMARY_TRANSLATIONS_FIELD: json.dumps(node.summary_translations, ensure_ascii=False),
        "icon": node.icon,
        "latest_version": node.latest_version,
        "deprecated": node.deprecated,
        "deprecation_message": node.deprecation_message,
        "execution_pattern": node.execution_pattern,
        "tags": node.tags,
        "connections": node.connections,
        "updated_at": node.updated_at,
    }


# ---------------------------------------------------------------------------
# Search gateway
# ---------------------------------------------------------------------------


def _from_document(source: dict[str, Any]) -> dict[str, Any]:
    """The indexed document as ``NodeDefinition`` fields: the translations string parsed."""
    doc = dict(source)
    raw = doc.pop(_SUMMARY_TRANSLATIONS_FIELD, None)
    if isinstance(raw, str) and raw:
        try:
            doc["summary_translations"] = json.loads(raw)
        except ValueError:
            logger.warning(
                "Unreadable summary translations in the nodes index",
                extra={"node_id": doc.get("node_id")},
            )
    return doc


class NodeSearchGateway:
    """OpenSearch gateway for node definitions.

    Handles:
      - Full-text search with multi_match (title^3, description^2, tags)
      - Category filtering
      - Deprecated node filtering
      - Cursor-based pagination via search_after
      - Indexing and deletion of node documents

    All search results are returned as typed ``NodeDefinition`` domain models,
    never raw dicts.
    """

    def __init__(self, index_name: str = INDEX_NODES) -> None:
        self._index_name = index_name

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search_nodes(
        self,
        category: str | None = None,
        search: str | None = None,
        deprecated: bool = False,
        page_size: int = 50,
        next_cursor: str | None = None,
    ) -> tuple[list[NodeDefinition], str | None]:
        """Search node definitions with optional filters and pagination.

        Args:
            category: Filter by node category (exact match).
            search: Full-text search across title, description, tags.
            deprecated: If False (default), exclude deprecated nodes.
                        If True, include deprecated nodes in results.
            page_size: Number of results per page (default 50).
            next_cursor: Opaque cursor for pagination (base64-encoded
                         search_after value).

        Returns:
            Tuple of (list of NodeDefinition domain models, next cursor or None).
        """
        must: list[dict[str, Any]] = []
        filter_clauses: list[dict[str, Any]] = []

        # Full-text search with field boosting
        if search:
            must.append(
                {
                    "multi_match": {
                        "query": search,
                        "fields": ["title^3", "description^2", "tags"],
                        "type": "best_fields",
                        "fuzziness": "AUTO",
                    }
                }
            )

        # Category filter (exact match on keyword field)
        if category:
            filter_clauses.append({"term": {"category": category}})

        # Deprecated filter — exclude deprecated nodes by default
        if not deprecated:
            filter_clauses.append({"term": {"deprecated": False}})

        body: dict[str, Any] = {
            "query": {
                "bool": {
                    **({"must": must} if must else {"must": [{"match_all": {}}]}),
                    **({"filter": filter_clauses} if filter_clauses else {}),
                },
            },
            "size": page_size,
            "sort": [
                {"title.keyword": {"order": "asc", "unmapped_type": "keyword"}},
                {"node_id.keyword": {"order": "asc", "unmapped_type": "keyword"}},
            ],
        }

        if next_cursor:
            body["search_after"] = json.loads(base64.b64decode(next_cursor).decode())

        try:
            resp = _get_client().search(index=self._index_name, body=body)
        except OpenSearchException:
            logger.exception("OpenSearch search failed")
            raise

        hits = resp.get("hits", {}).get("hits", [])
        items = [NodeDefinition.model_validate(_from_document(h["_source"])) for h in hits]
        cursor = base64.b64encode(json.dumps(hits[-1]["sort"]).encode()).decode() if hits else None
        return items, cursor

    # ------------------------------------------------------------------
    # Index
    # ------------------------------------------------------------------

    def index_node(self, node: NodeDefinition) -> None:
        """Index a node definition into OpenSearch.

        Uses the node_id as the document ID for idempotent upserts.
        Writes snake_case field names matching the DynamoDB storage
        shape and the ``NodeDefinition`` model.
        """
        try:
            _get_client().index(
                index=self._index_name,
                id=node.node_id,
                body=_document(node),
            )
        except OpenSearchException:
            logger.exception("Failed to index node %s", node.node_id)
            raise

    def index_nodes(
        self, nodes: list[NodeDefinition], chunk_size: int = BULK_CHUNK_SIZE
    ) -> list[str]:
        """Index many node definitions with ``_bulk``, one request per chunk.

        The catalog seeder indexes every node on each deploy. One ``index`` request
        per node version (467 in Nov 2026) took 3-5 s each on a saturated domain and
        ran the seeder past its 900 s Lambda limit twice in one deploy; a bulk request
        costs one round trip per chunk.

        Returns the ids of the nodes that were not indexed. A failed chunk is logged
        and its ids returned rather than raised, as one failed ``index_node`` was.
        """
        failed: list[str] = []
        for start in range(0, len(nodes), chunk_size):
            chunk = nodes[start : start + chunk_size]
            body: list[dict[str, Any]] = []
            for node in chunk:
                body.append({"index": {"_index": self._index_name, "_id": node.node_id}})
                body.append(_document(node))
            try:
                resp = _get_client().bulk(body=body, request_timeout=BULK_REQUEST_TIMEOUT_S)
            except OpenSearchException:
                logger.exception("Bulk index of %d nodes failed", len(chunk))
                failed.extend(node.node_id for node in chunk)
                continue
            if resp.get("errors"):
                for item in resp.get("items", []):
                    result = item.get("index", {})
                    if result.get("error"):
                        logger.error(
                            "Failed to index node %s: %s", result.get("_id"), result["error"]
                        )
                        failed.append(result.get("_id"))
        return failed

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    def delete_node(self, node_id: str) -> None:
        """Delete a node definition from the OpenSearch index.

        Silently succeeds if the document does not exist.
        """
        try:
            _get_client().delete(index=self._index_name, id=node_id)
        except NotFoundError:
            logger.info("Node %s not found in index — nothing to delete", node_id)
        except OpenSearchException:
            logger.exception("Failed to delete node %s from index", node_id)
            raise

    def reset_index(self) -> None:
        """Delete the entire nodes index so the next indexing run rebuilds it cleanly.

        Used by the catalog seeder to ensure the index reflects the current
        document shape (snake_case fields) and mapping. No-op if the index
        doesn't exist yet.
        """
        try:
            _get_client().indices.delete(index=self._index_name)
            logger.info("Deleted OpenSearch index '%s' for clean re-seed", self._index_name)
        except NotFoundError:
            logger.info("Index '%s' did not exist — skipping delete", self._index_name)
        except OpenSearchException:
            logger.exception("Failed to delete index '%s'", self._index_name)
            raise
