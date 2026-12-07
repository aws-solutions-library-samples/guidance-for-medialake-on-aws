"""Neptune Database openCypher client layer for Media Lake 2.0.

Provides a SigV4-authenticated (``neptune-db``) openCypher client and the
openCypher query helpers the graph workers use.

Usage:
    from neptune_client import NeptuneClient, NeptuneClientError, TenantIsolationError
    from neptune_client import merge_vertex, merge_edge, delete_vertex, traverse_neighbors
    from neptune_client.queries import VALID_VERTEX_LABELS, VALID_EDGE_LABELS

    client = NeptuneClient.from_env()  # NEPTUNE_ENDPOINT / NEPTUNE_PORT
    result = await client.execute_query("MATCH (n) RETURN count(n)", tenant_id=tenant)
"""

__version__ = "2.0.0"

from neptune_client.client import (
    NeptuneClient,
    NeptuneClientError,
    TenantIsolationError,
)
from neptune_client.queries import (
    MULTIVALUE_DELIMITER,
    decode_multivalue,
    delete_edge,
    delete_vertex,
    encode_multivalue,
    is_valid_edge_label,
    merge_edge,
    merge_vertex,
    multivalue_token,
    quote_edge_label,
    traverse_neighbors,
)

__all__ = [
    "MULTIVALUE_DELIMITER",
    "NeptuneClient",
    "NeptuneClientError",
    "TenantIsolationError",
    "decode_multivalue",
    "delete_edge",
    "delete_vertex",
    "encode_multivalue",
    "is_valid_edge_label",
    "merge_edge",
    "merge_vertex",
    "multivalue_token",
    "quote_edge_label",
    "traverse_neighbors",
]
