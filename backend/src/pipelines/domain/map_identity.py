"""Map run + chunk identity — pure rules.

Chunk-first Map model: the prepare phase splits work into chunks ahead of the
Map state and persists the run's identity + manifest reference on the map
step row; everything downstream derives from those persisted facts.

Identity is deterministic end-to-end:

* ``map_run_id = SHA256(execution_id + node_instance_id + redrive_epoch +
  input_manifest_hash)`` — one identity per (run, node, epoch, input set); a
  redrive or changed input set is a NEW map run.
* ``chunk_id = SHA256(map_run_id + chunk_index)`` — derived, never looked up:
  the SFN ingest can mint a chunk's identity from the step row's
  ``map_run_id`` plus the iteration index alone.

``chunk_key`` (which items a chunk holds) resolves ONLY from the immutable
map-run manifest — never reconstructed from mutable upstream input.
"""

from __future__ import annotations

import hashlib

__all__ = ["compute_chunk_id", "compute_map_run_id"]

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
