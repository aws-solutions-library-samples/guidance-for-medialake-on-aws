"""OpenSearch adapter for the Agents Service.

Handles all list/search/filter reads with a mandatory FGAC ``tenant_id`` filter,
and is used by the ``index_agents`` worker to project META records.

"""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any

import boto3
from aws_lambda_powertools import Logger

if TYPE_CHECKING:
    from opensearchpy import OpenSearch

logger = Logger(child=True)

_ENDPOINT_ENV = "OPENSEARCH_ENDPOINT"
_REGION_ENV = "AWS_REGION"
_INDEX_AGENTS = "agents"
_INDEX_SKILLS = "skills"

# Lazy import opensearchpy (not available in all deployment contexts)
_OpenSearch = None
_AWSV4SignerAuth = None
_RequestsHttpConnection = None


def _load_opensearch():
    """Lazy-load OpenSearch SDK."""
    global _OpenSearch, _AWSV4SignerAuth, _RequestsHttpConnection
    if _OpenSearch is None:
        try:
            from opensearchpy import AWSV4SignerAuth, OpenSearch, RequestsHttpConnection

            _OpenSearch = OpenSearch
            _AWSV4SignerAuth = AWSV4SignerAuth
            _RequestsHttpConnection = RequestsHttpConnection
        except ImportError:
            logger.warning("opensearchpy not available; search features disabled")
    return _OpenSearch is not None


class AgentSearchGateway:
    """OpenSearch-backed search/index adapter for agents and skills."""

    def __init__(self, endpoint: str | None = None) -> None:
        self._endpoint = endpoint or os.environ.get(_ENDPOINT_ENV, "")
        self._region = os.environ.get(_REGION_ENV, "us-east-1")
        self._client: OpenSearch | None = None

    @property
    def client(self):
        """Lazy-init OpenSearch client with SigV4 auth."""
        if self._client is None:
            if not _load_opensearch():
                return None
            credentials = boto3.Session().get_credentials()
            auth = _AWSV4SignerAuth(credentials, self._region, "es")
            self._client = _OpenSearch(
                hosts=[{"host": self._endpoint, "port": 443}],
                http_auth=auth,
                use_ssl=True,
                verify_certs=True,
                connection_class=_RequestsHttpConnection,
            )
        return self._client

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search_agents(
        self,
        tenant_id: str,
        *,
        query: str | None = None,
        status: str | None = None,
        tags: list[str] | None = None,
        model_id: str | None = None,
        cursor: str | None = None,
        page_size: int = 20,
    ) -> tuple[list, str | None]:
        """Search agents with FGAC tenant filter."""
        from domain.models import AgentListItem

        must_clauses: list[dict] = [self._tenant_filter(tenant_id)]

        if query:
            must_clauses.append(
                {
                    "multi_match": {
                        "query": query,
                        "fields": ["name^3", "description", "tags"],
                        "type": "best_fields",
                    }
                }
            )

        if status:
            must_clauses.append({"term": {"status": status}})

        if tags:
            for tag in tags:
                must_clauses.append({"term": {"tags": tag}})

        if model_id:
            must_clauses.append({"term": {"model_id": model_id}})

        body: dict[str, Any] = {
            "query": {"bool": {"must": must_clauses}},
            "size": page_size,
            "sort": [{"updated_at": {"order": "desc"}}],
        }

        if cursor:
            body["search_after"] = json.loads(cursor)

        try:
            resp = self.client.search(index=_INDEX_AGENTS, body=body)
        except Exception:
            logger.exception("OpenSearch agent search failed")
            return [], None

        hits = resp.get("hits", {}).get("hits", [])
        items = []
        for hit in hits:
            src = hit["_source"]
            items.append(
                AgentListItem(
                    agent_id=src.get("agent_id", ""),
                    name=src.get("name", ""),
                    description=src.get("description", ""),
                    agent_type=src.get("agent_type", "tenant"),
                    status=src.get("status", "draft"),
                    model_id=src.get("model_id", ""),
                    tags=src.get("tags", []),
                    published_revision_number=src.get("published_revision_number", 0),
                    skill_count=src.get("skill_count", 0),
                    created_at=src.get("created_at", ""),
                    updated_at=src.get("updated_at", ""),
                )
            )

        next_cursor = None
        if hits and len(hits) == page_size:
            next_cursor = json.dumps(hits[-1].get("sort"))

        return items, next_cursor

    def search_skills(
        self,
        tenant_id: str,
        *,
        query: str | None = None,
        origin: str | None = None,
        cursor: str | None = None,  # noqa: ARG002 — reserved for search_after pagination
        page_size: int = 20,
    ) -> tuple[list, str | None]:
        """Search skills visible to a tenant."""
        from domain.models import SkillResponse

        # Skills visible: platform + tenant-scoped
        should_clauses = [
            {"term": {"tenant_id": tenant_id}},
            {"term": {"tenant_id": "platform"}},
        ]

        must_clauses: list[dict] = [{"bool": {"should": should_clauses, "minimum_should_match": 1}}]

        if query:
            must_clauses.append(
                {
                    "multi_match": {
                        "query": query,
                        "fields": ["name^3", "description", "tags"],
                    }
                }
            )

        if origin:
            must_clauses.append({"term": {"origin": origin}})

        body: dict[str, Any] = {
            "query": {"bool": {"must": must_clauses}},
            "size": page_size,
            "sort": [{"updated_at": {"order": "desc"}}],
        }

        try:
            resp = self.client.search(index=_INDEX_SKILLS, body=body)
        except Exception:
            logger.exception("OpenSearch skill search failed")
            return [], None

        hits = resp.get("hits", {}).get("hits", [])
        items = []
        for hit in hits:
            src = hit["_source"]
            items.append(
                SkillResponse(
                    skill_id=src.get("skill_id", ""),
                    name=src.get("name", ""),
                    description=src.get("description", ""),
                    current_version=src.get("current_version", ""),
                    published_versions=src.get("published_versions", []),
                    tool_bindings=src.get("tool_bindings", []),
                    origin=src.get("origin", "platform"),
                    assignment_guard=src.get("assignment_guard"),
                    tags=src.get("tags", []),
                    created_at=src.get("created_at", ""),
                    updated_at=src.get("updated_at", ""),
                )
            )

        next_cursor = None
        if hits and len(hits) == page_size:
            next_cursor = json.dumps(hits[-1].get("sort"))

        return items, next_cursor

    # ------------------------------------------------------------------
    # Indexing (used by index_agents worker)
    # ------------------------------------------------------------------

    def index_agent(self, agent_data: dict) -> None:
        """Index an agent record into OpenSearch."""
        agent_id = agent_data.get("agent_id", "")
        try:
            self.client.index(
                index=_INDEX_AGENTS,
                id=agent_id,
                body=agent_data,
            )
        except Exception:
            logger.exception(f"Failed to index agent {agent_id}")

    def delete_agent_index(self, agent_id: str) -> None:
        """Remove an agent from the index."""
        try:
            self.client.delete(index=_INDEX_AGENTS, id=agent_id)
        except Exception:
            logger.warning(f"Failed to delete agent index entry {agent_id}")

    def index_skill(self, skill_data: dict) -> None:
        """Index a skill into OpenSearch."""
        skill_id = skill_data.get("skill_id", "")
        try:
            self.client.index(index=_INDEX_SKILLS, id=skill_id, body=skill_data)
        except Exception:
            logger.exception(f"Failed to index skill {skill_id}")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _tenant_filter(tenant_id: str) -> dict:
        """Build the mandatory FGAC tenant filter applied to every query."""
        return {"term": {"tenant_id": tenant_id}}

    # ------------------------------------------------------------------
    # Invocations — the fast tier
    # ------------------------------------------------------------------

    def search_invocations(
        self,
        *,
        tenant_id: str,
        limit: int = 50,
        since: str = "",
        agent_id: str = "",
        status: str = "",
    ) -> list[dict]:
        """Recent invocations from the fast tier, newest first.

        Reads the READ alias, not the write alias. The write alias points at exactly one
        index — the current rollover target — so querying it would silently return only
        what happened since the last rollover, and the list would appear to lose history
        on the day an index rolled.

        The tenant filter is applied unconditionally rather than assembled from the
        caller's arguments, so a bug in the optional filters cannot widen the query past
        the tenant. FGAC would still refuse cross-tenant reads, but a query that depends
        on the authorisation layer to be correct is one that fails silently the moment the
        index is read by anything else.
        """
        from .invocations_search_names import INVOCATIONS_READ_ALIAS

        filters: list[dict] = [self._tenant_filter(tenant_id)]
        if agent_id:
            filters.append({"term": {"scope_id": agent_id}})
        if status:
            filters.append({"term": {"status": status}})
        if since:
            # gte on a real date field. The mapping types started_at as a date precisely
            # so this is a range query rather than a string comparison.
            filters.append({"range": {"started_at": {"gte": since}}})

        response = self.client.search(
            index=INVOCATIONS_READ_ALIAS,
            body={
                "size": limit,
                # The index sorts nothing by default; without this the "recent" list is
                # relevance-ordered, which for a filter-only query is arbitrary.
                "sort": [{"started_at": {"order": "desc"}}],
                "query": {"bool": {"filter": filters}},
            },
        )
        return [hit["_source"] for hit in response.get("hits", {}).get("hits", [])]
