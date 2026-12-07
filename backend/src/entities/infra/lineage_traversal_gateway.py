"""Neptune graph adapter for the derivation-tree traversal.

Answers one BFS level at a time for :mod:`domain.lineage_traversal`: given a
frontier of vertex ids, return the direction-specific neighbor records
(edges + neighbor vertices with their event-derived properties). The domain
module owns cycle safety, depth/budget caps, redaction, and ordering.

Direction semantics over the projected run-graph:

Upstream ("where did this come from"):
- ``(rep)-[:PRODUCED_BY]->(run)``      — the producing NodeRun
- ``(run)-[:CONSUMED]->(input)``       — the run's input representations
- ``(pr)-[:HAS_STEP]->(run)``          — the enclosing PipelineRun
- ``(parent)-[:SPAWNED]->(pr)``        — the spawning parent NodeRun

Downstream ("what came from this"):
- ``(run)-[:CONSUMED]->(rep)``         — NodeRuns that consumed it (reversed)
- ``(run)-[:GENERATED]->(out)``        — the run's outputs
- ``(run)-[:SPAWNED]->(child)``        — child PipelineRuns
- ``(pr)-[:HAS_STEP]->(run)``          — steps of a traversed PipelineRun

All queries enforce tenant isolation on BOTH endpoints. One bounded query
batch per BFS level — never a variable-length path (the domain BFS owns
recursion; the non-recursive provenance read is untouched).

"""

from __future__ import annotations

import asyncio
from typing import Any

from aws_lambda_powertools import Logger
from domain.lineage_ids import representation_vertex_id
from domain.lineage_traversal import NeighborRecord
from neptune_client import NeptuneClient, NeptuneClientError, TenantIsolationError
from neptune_client.queries import _escape

logger = Logger(child=True)

# (from_label, edge, to_label, frontier_side) per direction. ``frontier_side``
# names which endpoint the frontier ids bind to; the OTHER endpoint is the
# neighbor returned.
_UPSTREAM_PATTERNS: tuple[tuple[str, str, str, str], ...] = (
    ("Representation", "PRODUCED_BY", "NodeRun", "from"),
    ("NodeRun", "CONSUMED", "Representation", "from"),
    ("PipelineRun", "HAS_STEP", "NodeRun", "to"),
    ("NodeRun", "SPAWNED", "PipelineRun", "to"),
)

_DOWNSTREAM_PATTERNS: tuple[tuple[str, str, str, str], ...] = (
    ("NodeRun", "CONSUMED", "Representation", "to"),
    ("NodeRun", "GENERATED", "Representation", "from"),
    ("NodeRun", "SPAWNED", "PipelineRun", "from"),
    ("PipelineRun", "HAS_STEP", "NodeRun", "from"),
)


def _get_client() -> NeptuneClient:
    """Build a Neptune client from NEPTUNE_ENDPOINT / NEPTUNE_PORT."""
    return NeptuneClient.from_env()


def _props(record_value: object) -> dict:
    """Extract a property map from a projected vertex value (see provenance_gateway)."""
    if not isinstance(record_value, dict):
        return {}
    props = record_value.get("~properties")
    if props is None:
        props = record_value.get("properties", record_value)
    return props if isinstance(props, dict) else {}


def _id_list_literal(ids: list[str]) -> str:
    return "[" + ", ".join(_escape(i) for i in ids) + "]"


class LineageTraversalGateway:
    """Level-by-level neighbor reads over the Neptune run-graph."""

    def get_seed(self, representation_id: str, tenant_id: str) -> dict[str, Any] | None:
        """Resolve the seed representation vertex; None when absent."""
        if not tenant_id:
            raise TenantIsolationError()
        rep_vid = representation_vertex_id(representation_id)
        query = (
            f"MATCH (rep:Representation {{id: {_escape(rep_vid)}, "
            f"tenantId: {_escape(tenant_id)}}})\n"
            f"RETURN rep"
        )
        result = self._run(query, tenant_id)
        if result is None:
            return None
        records = result.get("results", []) if isinstance(result, dict) else []
        if not records:
            return None
        props = _props(records[0].get("rep"))
        return props or None

    def neighbors(
        self,
        frontier_ids: list[str],
        tenant_id: str,
        direction: str,
    ) -> list[NeighborRecord]:
        """One BFS level: all direction-specific edges touching the frontier."""
        if not tenant_id:
            raise TenantIsolationError()
        if not frontier_ids:
            return []

        patterns = _UPSTREAM_PATTERNS if direction == "upstream" else _DOWNSTREAM_PATTERNS
        tenant_literal = _escape(tenant_id)
        ids_literal = _id_list_literal(frontier_ids)

        records: list[NeighborRecord] = []
        for from_label, edge_label, to_label, frontier_side in patterns:
            frontier_var, neighbor_var = ("a", "b") if frontier_side == "from" else ("b", "a")
            query = (
                f"MATCH (a:{from_label})-[:{edge_label}]->(b:{to_label})\n"
                f"WHERE {frontier_var}.id IN {ids_literal}\n"
                f"AND a.tenantId = {tenant_literal} AND b.tenantId = {tenant_literal}\n"
                f"RETURN a.id AS from_id, b.id AS to_id, {neighbor_var} AS neighbor"
            )
            result = self._run(query, tenant_id)
            if result is None:
                continue
            neighbor_label = to_label if frontier_side == "from" else from_label
            for row in result.get("results", []) if isinstance(result, dict) else []:
                neighbor_props = _props(row.get("neighbor"))
                neighbor_id = neighbor_props.get("id") or (
                    row.get("to_id") if frontier_side == "from" else row.get("from_id")
                )
                if not neighbor_id:
                    continue
                records.append(
                    NeighborRecord(
                        from_id=str(row.get("from_id", "")),
                        to_id=str(row.get("to_id", "")),
                        edge_label=edge_label,
                        neighbor_id=str(neighbor_id),
                        neighbor_label=neighbor_label,
                        neighbor_props=neighbor_props,
                    )
                )
        return records

    # ------------------------------------------------------------------

    def _run(self, query: str, tenant_id: str) -> dict | None:
        client = _get_client()
        try:
            return asyncio.run(client.execute_query(query, tenant_id=tenant_id))
        except NeptuneClientError as e:
            if e.status_code == 404:
                return None
            raise
        finally:
            asyncio.run(client.close())
