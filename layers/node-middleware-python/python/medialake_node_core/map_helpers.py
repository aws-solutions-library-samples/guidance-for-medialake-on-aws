"""Map run + chunk identity helpers for node handlers.

The runtime mirror of ``backend/src/pipelines/domain/map_identity.py`` — the
two implementations MUST produce byte-identical digests (the platform's SFN
ingest derives ``chunk_id`` from the ``map_run_id`` a node computed here). A
conformance vector is pinned in both test suites.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

__all__ = ["compute_chunk_id", "compute_map_run_id", "input_manifest_hash"]

_SEPARATOR = "\x1f"  # unit separator — cannot appear in any component


def compute_map_run_id(
    execution_id: str,
    node_instance_id: str,
    redrive_epoch: int,
    input_manifest_hash: str,
) -> str:
    """Deterministic map-run identity."""
    if not execution_id or not node_instance_id or not input_manifest_hash:
        raise ValueError("map run identity requires execution, node instance, manifest hash")
    material = _SEPARATOR.join(
        (execution_id, node_instance_id, str(int(redrive_epoch)), input_manifest_hash)
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def compute_chunk_id(map_run_id: str, chunk_index: int) -> str:
    """Deterministic chunk identity: ``SHA256(map_run_id + chunk_index)``."""
    if not map_run_id:
        raise ValueError("chunk identity requires a map_run_id")
    material = _SEPARATOR.join((map_run_id, str(int(chunk_index))))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def input_manifest_hash(items: list[Any]) -> str:
    """Canonical hash of the resolved item set — the input-identity component.

    Sorted-key compact JSON so cosmetic dict ordering can never mint a new
    map run for the same input set.
    """
    encoded = json.dumps(items, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
