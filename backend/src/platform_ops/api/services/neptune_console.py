"""Neptune graph console + health adapter.

Wraps the shared ``neptune-client`` layer (async, SigV4 ``neptune-db`` signing,
openCypher over HTTPS on the cluster port). The console Lambda is given the
cluster's READ endpoint, which is the reader endpoint when the deployment's
sizing routes reads to readers, so a write sent here fails at Neptune as well as
at the command guard and the read-only IAM role. The client is async; this module bridges
to the synchronous Lambda handler with ``asyncio.run`` and always closes the
HTTP client. Upstream errors are returned as structured results so the console
renders them rather than surfacing a 500.
"""

from __future__ import annotations

import asyncio
import os
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from shared_utilities.exceptions import NotFoundError
from shared_utilities.health import HealthBand, Lifecycle

from ._common import cap_result, elapsed_ms, safe_error

# ``neptune_client`` is imported lazily, inside the functions that query the graph,
# for the same reason as the OpenSearch adapter: ``handler.py`` imports
# ``routes.neptune`` at module scope, so importing the client here made every cold
# start of the platform API — including the observability reads, which never query
# Neptune — pay for the client and its async HTTP stack. Deferring it moves that
# cost to the first console query, which is an explicit operator action rather than
# a page load. ``sys.modules`` still caches it after the first use.

# Sentinel tenant marker for cross-tenant / platform-admin queries. The client
# requires a non-empty tenant_id, but for raw queries it is only a validation
# marker — scope is decided by the query text itself.
_PLATFORM_TENANT = "platform"


@dataclass
class PresetTool:
    """Metadata describing a preset diagnostic tool."""

    id: str
    name: str
    description: str
    parameters: list[dict[str, Any]] = field(default_factory=list)


NEPTUNE_PRESETS: list[PresetTool] = [
    PresetTool(
        id="graph_summary",
        name="Graph summary",
        description="Node and relationship counts within your tenant.",
    ),
    PresetTool(
        id="node_count",
        name="Node count",
        description="Total number of nodes within your tenant.",
    ),
    PresetTool(
        id="label_counts",
        name="Label counts",
        description="Node counts grouped by label within your tenant.",
    ),
]


_DEFAULT_PORT = 8182


def endpoint() -> str:
    """The configured Neptune endpoint host (without scheme or port)."""
    return os.environ.get("NEPTUNE_ENDPOINT", "")


def port() -> int:
    """The configured Neptune cluster port."""
    raw = os.environ.get("NEPTUNE_PORT", "")
    return int(raw) if raw.isdigit() else _DEFAULT_PORT


def is_configured() -> bool:
    """Whether a Neptune cluster is configured for this environment."""
    return bool(endpoint())


def list_presets() -> list[dict[str, Any]]:
    """Return the available Neptune preset tools as serializable dicts."""
    return [asdict(tool) for tool in NEPTUNE_PRESETS]


def _run_query(query: str, parameters: dict[str, Any] | None, tenant_id: str) -> dict[str, Any]:
    from neptune_client import NeptuneClient

    async def _go() -> dict[str, Any]:
        client = NeptuneClient(endpoint=endpoint(), port=port())
        try:
            return await client.execute_query(query, parameters or None, tenant_id=tenant_id)
        finally:
            await client.close()

    return asyncio.run(_go())


def execute_query(query: str, parameters: dict[str, Any] | None, tenant_id: str) -> dict[str, Any]:
    """Execute an openCypher query and return a structured result envelope."""
    # Imported before the ``try`` rather than inside it: the ``except`` clauses below
    # name these types, and an unbound name there would raise ``NameError`` while
    # handling the original error, replacing a useful message with a worse one.
    from neptune_client import NeptuneClientError, TenantIsolationError

    start = time.perf_counter()
    effective_tenant = tenant_id or _PLATFORM_TENANT
    try:
        result = _run_query(query, parameters, effective_tenant)
        return {"ok": True, "tookMs": elapsed_ms(start), "result": cap_result(result)}
    except TenantIsolationError:
        return {
            "ok": False,
            "tookMs": elapsed_ms(start),
            "error": "tenant_id is required for Neptune queries",
            "statusCode": 400,
        }
    except NeptuneClientError as error:
        return {
            "ok": False,
            "tookMs": elapsed_ms(start),
            "error": str(error)[:500],
            "statusCode": getattr(error, "status_code", None),
        }
    except Exception as error:  # noqa: BLE001 - connection/other failures
        return {
            "ok": False,
            "tookMs": elapsed_ms(start),
            "error": safe_error(error),
            "statusCode": None,
        }


# openCypher for the health card: a single round trip that both proves
# connectivity AND returns tenant-scoped node/edge counts shown inline on the
# card. (The per-label breakdown stays in the "label_counts" preset — it's a
# distribution, not a single metric.)
_HEALTH_SUMMARY_QUERY = (
    "MATCH (n {tenantId: $tenantId}) "
    "OPTIONAL MATCH (n)-[r]->() "
    "RETURN count(DISTINCT n) AS nodeCount, count(r) AS edgeCount"
)


def _first_row(response: object) -> dict[str, Any]:
    """Return the first result row from a Neptune openCypher response.

    ``/openCypher`` responses look like ``{"results": [{...columns...}]}``.
    Returns an empty dict if absent.
    """
    if isinstance(response, dict):
        results = response.get("results")
        if isinstance(results, list) and results and isinstance(results[0], dict):
            return results[0]
    return {}


def health_summary(tenant_id: str) -> dict[str, Any]:
    """Return a normalized health summary for the Neptune graph.

    The probe doubles as a tenant-scoped node/edge count so those stats render
    inline on the health card. On a very large graph this scan is heavier than a
    pure connectivity check; if that becomes a concern, switch to Neptune's
    ``/propertygraph/statistics/summary`` endpoint (graph-wide, no scan, but needs
    DFE statistics enabled on the cluster).
    """
    if not is_configured():
        return {
            "id": "neptune",
            "name": "Neptune",
            "band": HealthBand.UNKNOWN.value,
            "lifecycle": Lifecycle.NOT_CONFIGURED.value,
            "metrics": {},
            "error": None,
        }
    started = time.perf_counter()
    tenant = tenant_id or _PLATFORM_TENANT
    try:
        row = _first_row(_run_query(_HEALTH_SUMMARY_QUERY, {"tenantId": tenant}, tenant))
        metrics: dict[str, Any] = {}
        if "nodeCount" in row:
            metrics["nodeCount"] = row.get("nodeCount")
        if "edgeCount" in row:
            metrics["edgeCount"] = row.get("edgeCount")
        metrics["endpoint"] = endpoint()
        metrics["port"] = port()
        metrics["probeMs"] = elapsed_ms(started)
        return {
            "id": "neptune",
            "name": "Neptune",
            "band": HealthBand.HEALTHY.value,
            "lifecycle": Lifecycle.ACTIVE.value,
            "metrics": metrics,
            "error": None,
        }
    except Exception as error:  # noqa: BLE001 - any failure is an error band
        return {
            "id": "neptune",
            "name": "Neptune",
            "band": HealthBand.ERROR.value,
            "lifecycle": Lifecycle.ACTIVE.value,
            "metrics": {"endpoint": endpoint(), "port": port()},
            "error": safe_error(error),
        }


def run_preset(tool_id: str, tenant_id: str) -> dict[str, Any]:
    """Execute a read-only preset tool (tenant-scoped) and return its result."""
    tenant = tenant_id or _PLATFORM_TENANT
    if tool_id == "node_count":
        return execute_query(
            "MATCH (n {tenantId: $tenantId}) RETURN count(n) AS nodeCount",
            {"tenantId": tenant},
            tenant,
        )
    if tool_id == "graph_summary":
        return execute_query(_HEALTH_SUMMARY_QUERY, {"tenantId": tenant}, tenant)
    if tool_id == "label_counts":
        return execute_query(
            "MATCH (n {tenantId: $tenantId}) "
            "RETURN labels(n) AS labels, count(*) AS count ORDER BY count DESC",
            {"tenantId": tenant},
            tenant,
        )
    raise NotFoundError(f"Unknown Neptune tool '{tool_id}'")
