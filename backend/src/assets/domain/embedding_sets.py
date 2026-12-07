"""EmbeddingSet — the assets-domain embedding provenance record.

An EmbeddingSet owns asset/representation/version linkage, model and sampling
provenance, readiness status, and the manifest reference for one embedding
run over a source. The **indexes domain** owns vector-store materialization
and the vector documents themselves; individual vectors are never Media Lake
assets.

Identity is DETERMINISTIC: the same (asset, representation, version, model,
sampling) always yields the same ``embedding_set_id``, so a re-run supersedes
its own record and vectors instead of minting a parallel set. Readiness is a
single transition — finalize writes ONE readiness update, and only after all
expected chunks are accounted for.

Pure Python, no AWS imports.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Literal

from shared_utilities.models import BaseRequest, InternalModel

__all__ = [
    "EMBEDDING_SET_STATUSES",
    "CreateEmbeddingSetRequest",
    "EmbeddingSet",
    "EmbeddingSetStateError",
    "FinalizeEmbeddingSetRequest",
    "compute_embedding_set_id",
    "validate_finalize",
]

_SEPARATOR = "\x1f"  # unit separator — platform-wide identity convention

#: Readiness lifecycle. ``pending`` at creation (prepare), exactly one
#: transition to ``ready`` or ``failed`` at finalize.
EMBEDDING_SET_STATUSES: frozenset[str] = frozenset({"pending", "ready", "failed"})

EmbeddingSetStatus = Literal["pending", "ready", "failed"]


class EmbeddingSetStateError(ValueError):
    """An illegal EmbeddingSet lifecycle transition — a contract failure."""


def compute_embedding_set_id(
    tenant_id: str,
    asset_id: str,
    representation_id: str,
    version: int | None,
    model_id: str,
    model_version: str,
    sampling: dict[str, Any] | None = None,
) -> str:
    """Deterministic EmbeddingSet identity.

    Derived from the source linkage + model + canonicalized sampling config,
    so re-embedding the same source with the same model/sampling supersedes
    the previous set rather than duplicating it. Any change to model version
    or sampling is a NEW set by construction — a staged model migration keeps
    both sets addressable.
    """
    if not tenant_id or not asset_id or not model_id or not model_version:
        raise ValueError("tenant_id, asset_id, model_id and model_version are required")
    sampling_canonical = json.dumps(sampling or {}, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(
        _SEPARATOR.join(
            [
                tenant_id,
                asset_id,
                representation_id or "",
                str(version if version is not None else ""),
                model_id,
                model_version,
                sampling_canonical,
            ]
        ).encode("utf-8")
    ).hexdigest()
    return f"es_{digest[:32]}"


class EmbeddingSet(InternalModel):
    """The provenance record for one embedding run over one source."""

    embedding_set_id: str
    tenant_id: str
    asset_id: str
    representation_id: str = ""
    version: int | None = None
    # Model + sampling provenance — what produced the vectors.
    model_id: str
    model_version: str
    #: Sampling descriptor (window_ms, stride_ms, kinds, …) — canonicalized
    #: into the identity, stored verbatim for audit.
    sampling: dict[str, Any] = {}
    # Readiness: one transition, written by finalize only.
    status: EmbeddingSetStatus = "pending"
    #: The map-run / segment manifest this set was produced from.
    manifest_uri: str = ""
    #: Chunks the plan expects; readiness requires all accounted.
    expected_chunk_count: int = 0
    #: Vectors actually upserted (finalize-reported).
    vector_count: int = 0
    failure_reason: str = ""
    # Execution provenance — joins the set to its Playback evidence.
    execution_id: str = ""
    map_run_id: str = ""
    created_at: str = ""
    updated_at: str = ""
    ready_at: str = ""


def validate_finalize(
    current_status: str,
    *,
    accounted_chunk_count: int,
    expected_chunk_count: int,
    outcome: EmbeddingSetStatus,
) -> None:
    """Gate the single readiness transition — fail closed.

    * Only ``pending`` may transition (readiness is written once; a repeated
      finalize of the same outcome is the caller's idempotent retry to handle
      via conditional write, not a second transition here).
    * ``ready`` requires every expected chunk accounted for — a finalize that
      cannot account for all chunks must record ``failed``, never a hopeful
      ``ready``.
    """
    if outcome not in ("ready", "failed"):
        raise EmbeddingSetStateError(f"finalize outcome must be ready|failed, got {outcome!r}")
    if current_status != "pending":
        raise EmbeddingSetStateError(
            f"EmbeddingSet is {current_status!r} — readiness is written exactly once"
        )
    if outcome == "ready" and accounted_chunk_count != expected_chunk_count:
        raise EmbeddingSetStateError(
            f"ready requires all expected chunks accounted for: "
            f"{accounted_chunk_count}/{expected_chunk_count}"
        )


class CreateEmbeddingSetRequest(BaseRequest):
    """Create (or deterministically supersede) an EmbeddingSet — the prepare
    step's registration call. The server derives ``embedding_set_id``; a
    caller-supplied id would break the determinism contract."""

    representation_id: str = ""
    version: int | None = None
    model_id: str
    model_version: str
    sampling: dict[str, Any] = {}
    manifest_uri: str = ""
    expected_chunk_count: int = 0
    execution_id: str = ""
    map_run_id: str = ""


class FinalizeEmbeddingSetRequest(BaseRequest):
    """The single readiness transition, reported by the finalize step."""

    status: Literal["ready", "failed"]
    accounted_chunk_count: int = 0
    vector_count: int = 0
    failure_reason: str = ""
    #: Run provenance ONLY (never identity): the finalizing node run and the
    #: provenance-contract contributions (the embedding model's invocations) for
    #: the set. The route verifies the run and stamps the record.
    produced_by: dict[str, Any] | None = None
