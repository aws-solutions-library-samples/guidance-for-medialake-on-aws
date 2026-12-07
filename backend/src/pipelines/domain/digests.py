"""Content digests for drafts and re-execution readiness rails.

Pure functions — no AWS imports, no I/O. Every digest is a SHA-256 over a
*canonical* JSON encoding (sorted keys, compact separators) so the same
logical content always yields the same digest regardless of dict ordering.

Digest vocabulary:

* ``pipeline_digest`` — identity of a pipeline definition manifest. Used by
  ``DRAFT#`` snapshots and lineage pipeline identity
  ``{pipelineId, manifestDigest, pipelineVersion?|draftId?}``.
* ``effectivePathDigest`` — SHA-256 over the ordered list of step names the
  run actually executed; the full node list for linear pipelines.
* ``branchDecisionDigest`` — SHA-256 over the by-node-sorted map of resolved
  branch choices; ``{}`` (a deterministic constant) for linear pipelines.

The path/branch digests are **write-only rails** for now:
they are persisted on execution records by the SFN-log ingest consumer with
no reader yet, so later branch-aware reuse needs no migration.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

__all__ = [
    "canonical_digest",
    "compute_branch_decision_digest",
    "compute_effective_path_digest",
    "compute_pipeline_digest",
]


def canonical_digest(value: Any) -> str:
    """Return ``sha256:<hex>`` over the canonical JSON encoding of ``value``.

    Canonical means ``sort_keys=True`` + compact separators + ``default=str``
    so semantically-equal payloads digest identically.
    """
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def compute_pipeline_digest(configuration: dict[str, Any]) -> str:
    """Digest a pipeline configuration manifest (nodes + edges + settings).

    The digest is order-insensitive for dict keys but order-*sensitive* for
    the node/edge lists — a reordered graph is a different manifest.
    """
    return canonical_digest(configuration)


def compute_effective_path_digest(ordered_step_names: list[str]) -> str:
    """Digest the ordered list of step names a run actually executed.

    For a linear pipeline this is the full node list; for a branched run it
    is the resolved effective path (skipped branches excluded).
    """
    return canonical_digest(list(ordered_step_names))


def compute_branch_decision_digest(branch_choices: dict[str, str]) -> str:
    """Digest the resolved branch choices, keyed by choice-node step name.

    ``{}`` for linear pipelines — canonicalization makes that a deterministic
    constant, so phase-1 linear runs all share one digest (per the spec).
    """
    return canonical_digest(dict(sorted(branch_choices.items())))
