"""OpenSearch console + health adapter.

Wraps the shared ``opensearch-client`` layer (SigV4 ``es`` signing) to provide
a normalized health summary, a registry of read-only preset diagnostic tools,
and a guarded free-form request executor. All functions return plain dicts with
camelCase keys; raw OpenSearch payloads are preserved verbatim by the caller
(``json_response(..., convert_case=False)``).
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any

from shared_utilities.exceptions import NotFoundError, ValidationError
from shared_utilities.health import Lifecycle, resolve_band

from ._common import cap_result, elapsed_ms, safe_error

# ``opensearch_client`` / ``opensearchpy`` are imported lazily, inside the functions
# that talk to the cluster, rather than at module scope.
#
# This module is reachable from ``handler.py`` at import time (it imports
# ``routes.opensearch``, which imports this), so a module-scope import made every
# cold start of the platform API pay for the OpenSearch client stack — measured at a
# meaningful share of a ~2.0s init — including on the observability reads that never
# touch OpenSearch at all. Those reads are the page an operator waits on, so they
# were paying for a dependency they do not use.
#
# The import still happens exactly once per container: Python caches modules in
# ``sys.modules``, so the cost moves to the first console request instead of
# disappearing, and the console is a deliberate operator action rather than a page
# load. A test asserts the observability import path stays free of both packages.


def _client() -> Any:
    """The SigV4-signed OpenSearch client, imported on first use."""
    from opensearch_client import get_client

    return get_client()


#: Index-name pattern for OpenSearch-backed vector (k-NN) indexes.
#:
#: Every OpenSearch vector index is named ``vec-osm-*`` (see
#: ``backend/src/indexes/infra/vector_mappings.py`` — S3-Vectors indexes are
#: ``vec-s3-*`` and never live in this cluster). Scoping the k-NN listing to this
#: pattern keeps the operational (non-vector) indexes out of a view that only
#: means anything for k-NN, and matches the FGAC pattern the domain narrows to.
VECTOR_INDEX_PATTERN = "vec-osm-*"


# OpenSearch cluster colours are an upstream vocabulary, so they are resolved through
# the canonical alias table rather than re-mapped here. ``BAND_ALIASES`` sends
# ``red -> error``; this module previously sent it to ``degraded``, which under-reported
# a cluster with unassigned PRIMARY shards — reads against those shards fail outright,
# which is not a degradation. ``rawStatus`` below still carries the colour verbatim, so
# the console can show the distinction between yellow and red that the band elides.


@dataclass
class PresetTool:
    """Metadata describing a preset diagnostic tool."""

    id: str
    name: str
    description: str
    parameters: list[dict[str, Any]] = field(default_factory=list)


OPENSEARCH_PRESETS: list[PresetTool] = [
    PresetTool(
        id="cluster_health",
        name="Cluster health",
        description="Overall cluster status with node and shard counts.",
    ),
    PresetTool(
        id="list_indexes",
        name="List indexes",
        description="All indexes with health, status, document count, and store size.",
    ),
    PresetTool(
        id="document_count",
        name="Document count",
        description="Document count for a specific index or index pattern.",
        parameters=[
            {"name": "index", "label": "Index or pattern", "required": True, "type": "string"}
        ],
    ),
    PresetTool(
        id="cluster_stats",
        name="Cluster & storage stats",
        description="Cluster-wide document totals, store size, and shard statistics.",
    ),
    PresetTool(
        id="node_stats",
        name="Node stats",
        description="Per-node JVM, OS, and filesystem statistics.",
    ),
    PresetTool(
        id="index_mapping",
        name="Index mapping",
        description="Field mappings for a specific index.",
        parameters=[{"name": "index", "label": "Index", "required": True, "type": "string"}],
    ),
    PresetTool(
        id="knn_stats",
        name="k-NN plugin stats",
        description=(
            "Cluster-wide k-NN plugin statistics: native memory graph cache usage, "
            "cache hit/miss/eviction counts, graph query/index latencies, and circuit "
            "breaker state across all nodes."
        ),
    ),
    PresetTool(
        id="knn_indexes",
        name="k-NN vector indexes",
        description=(
            "Every OpenSearch-backed vector index (vec-osm-*) with health, status, "
            "document count, and store size. The KNN corpus at a glance."
        ),
    ),
    PresetTool(
        id="knn_index_stats",
        name="k-NN index stats",
        description=(
            "Detailed stats for one vector index or alias: document/segment counts, "
            "store size, k-NN settings (index.knn, ef_search), and the knn_vector "
            "field mapping (dimension, engine, HNSW parameters). Accepts a concrete "
            "index (vec-osm-0001-r001) or a read/write alias (vec-osm-0001-read)."
        ),
        parameters=[
            {
                "name": "index",
                "label": "Vector index or alias",
                "required": True,
                "type": "string",
            }
        ],
    ),
]


def list_presets() -> list[dict[str, Any]]:
    """Return the available OpenSearch preset tools as serializable dicts."""
    return [asdict(tool) for tool in OPENSEARCH_PRESETS]


def health_summary() -> dict[str, Any]:
    """Return a normalized health summary for the OpenSearch domain."""
    try:
        client = _client()
        cluster_health = client.cluster.health()
        cluster_stats = client.cluster.stats()
        raw_status = cluster_health.get("status")
        indices = cluster_stats.get("indices", {})
        return {
            "id": "opensearch",
            "name": "OpenSearch",
            "band": resolve_band(raw_status).value,
            "lifecycle": Lifecycle.ACTIVE.value,
            "rawStatus": raw_status,
            "metrics": {
                "numberOfNodes": cluster_health.get("number_of_nodes"),
                "numberOfDataNodes": cluster_health.get("number_of_data_nodes"),
                "activePrimaryShards": cluster_health.get("active_primary_shards"),
                "activeShards": cluster_health.get("active_shards"),
                "relocatingShards": cluster_health.get("relocating_shards"),
                "initializingShards": cluster_health.get("initializing_shards"),
                "unassignedShards": cluster_health.get("unassigned_shards"),
                "indexCount": indices.get("count"),
                "documentCount": indices.get("docs", {}).get("count"),
                "storeSizeBytes": indices.get("store", {}).get("size_in_bytes"),
            },
            "error": None,
        }
    except Exception as error:  # noqa: BLE001 - surface any failure as "unavailable"
        return {
            "id": "opensearch",
            "name": "OpenSearch",
            "status": "unavailable",
            "rawStatus": None,
            "metrics": {},
            "error": safe_error(error),
        }


def _require_param(params: dict[str, Any], name: str) -> str:
    value = (params or {}).get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValidationError(f"Parameter '{name}' is required", field=name)
    return str(value)


def run_preset(tool_id: str, params: dict[str, Any]) -> dict[str, Any]:
    """Execute a read-only preset tool and return its result."""
    start = time.perf_counter()
    client = _client()

    if tool_id == "cluster_health":
        result: Any = client.cluster.health()
    elif tool_id == "list_indexes":
        result = {
            "indices": client.cat.indices(
                format="json",
                bytes="b",
                h="index,health,status,docs.count,store.size,pri,rep,creation.date.string",
                s="index",
            )
        }
    elif tool_id == "document_count":
        result = client.count(index=_require_param(params, "index"))
    elif tool_id == "cluster_stats":
        result = client.cluster.stats()
    elif tool_id == "node_stats":
        result = client.nodes.stats(metric="jvm,os,fs")
    elif tool_id == "index_mapping":
        result = client.indices.get_mapping(index=_require_param(params, "index"))
    elif tool_id == "knn_stats":
        # The k-NN plugin exposes its counters at a plugin endpoint rather than
        # through a first-class client method, so this goes through the transport.
        # These are the numbers that explain a slow or failing KNN query that the
        # generic cluster/node stats cannot: graph memory pressure, cache
        # evictions, and whether the native-memory circuit breaker has tripped.
        result = client.transport.perform_request("GET", "/_plugins/_knn/stats")
    elif tool_id == "knn_indexes":
        # Scoped to the vector-index pattern so this stays a view of the KNN corpus
        # and not the whole cluster. ``expand_wildcards=open`` and a tolerant
        # missing-index setting keep it from erroring on a cluster that has no
        # vector indexes yet — an empty list is the correct answer there.
        result = {
            "indices": client.cat.indices(
                index=VECTOR_INDEX_PATTERN,
                format="json",
                bytes="b",
                h="index,health,status,docs.count,docs.deleted,store.size,pri,rep,creation.date.string",
                s="index",
                expand_wildcards="open",
            )
        }
    elif tool_id == "knn_index_stats":
        index = _require_param(params, "index")
        # Three reads for one index, returned together: index-level stats (docs,
        # segments, store), the k-NN-relevant settings (index.knn, ef_search), and
        # the mapping (the knn_vector field's dimension, engine and HNSW params).
        # Dimension/engine/HNSW are creation-time-only, so the mapping is where
        # they live — a settings dump alone would not show them.
        result = {
            "stats": client.indices.stats(index=index, metric="docs,store,segments"),
            "settings": client.indices.get_settings(index=index),
            "mappings": client.indices.get_mapping(index=index),
        }
    else:
        raise NotFoundError(f"Unknown OpenSearch tool '{tool_id}'")

    return {"ok": True, "tookMs": elapsed_ms(start), "result": cap_result(result)}


def perform_request(method: str, path: str, body: Any) -> dict[str, Any]:
    """Execute a free-form OpenSearch REST request.

    Upstream OpenSearch errors (e.g. 404 for a missing index) are returned as a
    structured result rather than raised, so the console renders them like Dev
    Tools instead of surfacing a 500.
    """
    # Imported before the ``try`` rather than inside it: the ``except`` clause below
    # names ``os_exceptions``, and an unbound name there would raise ``NameError``
    # while handling the original error, hiding it behind a worse one.
    from opensearchpy import exceptions as os_exceptions

    start = time.perf_counter()
    try:
        client = _client()
        response = client.transport.perform_request(method, "/" + path, body=body)
        return {
            "ok": True,
            "status": 200,
            "tookMs": elapsed_ms(start),
            "response": cap_result(response),
        }
    except os_exceptions.TransportError as error:
        status = error.status_code if isinstance(error.status_code, int) else None
        info = getattr(error, "info", None)
        return {
            "ok": False,
            "status": status,
            "tookMs": elapsed_ms(start),
            "response": cap_result(info) if info is not None else None,
            "error": safe_error(error),
        }
    except Exception as error:  # noqa: BLE001 - connection/other failures
        return {
            "ok": False,
            "status": None,
            "tookMs": elapsed_ms(start),
            "response": None,
            "error": safe_error(error),
        }
