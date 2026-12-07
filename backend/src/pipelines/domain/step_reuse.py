"""Step-Level Reuse decision engine — replay decision register aligned.

The backend half of step reuse: the identity hash both node middlewares must
reproduce byte for byte (``compute_identity_hash``), the pointer model, and soft
invalidation. The reuse DECISION is made inside each node invocation by the
middleware (``medialake_node_core.replay`` / ``replay.ts``), driven by the
``replay`` block the compiler puts on reuse-eligible Task states. Implements the
locked decision register:

- Identity is **content + code**: resolved config digest, declared
  input-set digest (verbatim CRC64NVME checksums + inline canonical-JSON
  SHA-256 — decision A), and ``codePackageDigest`` via ``stepDigest``.
- Replay pointers are **asset-centric** (decision 1): ``tenant ×
  environment × asset × checksum`` so the same transform on the same
  asset is reused ACROSS pipelines.
- The decision **fails OPEN** (decision C), in the middleware: any lookup
  error routes to execution — a broken check may never block real work.
- Outputs are referenced by manifest (decision E, no artifact copies);
  a pointer whose manifest no longer resolves is a **miss**, never an
  error (AR-P2-8).
- Reused steps emit same-shaped completion events flagged ``reused=true``.
- Inputs lacking a stored checksum are non-reusable until backfilled;
  ``allow_reuse=false`` nodes are never checked.

All digests use the canonical JSON serializer (``sha256:<hex>``).

**Soft invalidation, Honest reuse labeling)**
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from domain.canonical_json import canonical_json, drop_ephemeral, sha256_digest

__all__ = [
    "InvalidationScope",
    "ReplayPointer",
    "StepIdentity",
    "compute_config_digest",
    "compute_declared_input_set_digest",
    "compute_identity_hash",
    "compute_step_digest",
    "invalidate_replay",
    "normalize_inline_input",
    "normalize_s3_input",
    "read_checksum_verbatim",
]


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


@dataclass
class StepIdentity:
    """The immutable identity of a step execution for reuse matching.

    A step is reusable only when the full content + code identity matches:

    - ``resolved_config_digest`` — SHA-256 of the fully-resolved node
      config, ephemeral fields dropped.
    - ``code_package_digest`` — from the node's seeded identity;
      folded into ``stepDigest``.
    - ``input_checksum`` — the asset's ``CRC64NVME:{value}`` anchor, read
      **verbatim** from the Asset Component.
    - ``declared_input_set_digest`` — the run's actual declared inputs
      (decision A); optional when a step consumes only its source asset.
    """

    node_type: str
    node_version: str
    code_package_digest: str
    resolved_config_digest: str
    input_checksum: str  # "CRC64NVME:{value}" — verbatim, "" when absent
    environment: str = ""
    tenant_id: str = ""
    # Decision-register fields. Optional so the identity degrades
    # gracefully for callers that only know the step-reuse seed rails.
    asset_id: str = ""
    pipeline_digest: str = ""
    step_name: str = ""
    declared_input_set_digest: str = ""
    runtime: str = ""
    handler_identity: str = ""
    allow_reuse: bool = True


@dataclass
class ReplayPointer:
    """An asset-centric Step Replay Pointer.

    Persisted in the Pipeline Executions table (fold-in — no new table)
    at ``PK=TENANT#{t}#ENV#{env}#ASSET#{asset}``,
    ``SK=REPLAY#STEP#{identity_hash}``. Advanced by conditional write on
    successful completion only; failed steps never write pointers.
    """

    identity_hash: str  # the composite stepReplayKey (authoritative)
    tenant_id: str
    environment: str
    asset_id: str
    node_type: str
    node_version: str
    output_manifest_uri: str  # latestSuccessfulStepManifestUri
    created_at: str = ""
    completed_at: str = ""  # latestCompletedAt — conditional-advance guard
    pipeline_id: str = ""
    pipeline_digest: str = ""
    step_name: str = ""
    execution_id: str = ""  # latestSuccessfulExecutionId
    node_run_id: str = ""
    asset_checksum: str = ""  # "CRC64NVME:{value}"
    step_digest: str = ""
    resolved_config_digest: str = ""
    declared_input_set_digest: str = ""
    status: str = "SUCCEEDED"
    invalidated: bool = False
    invalidated_at: str | None = None
    invalidated_by: str | None = None
    invalidation_reason: str | None = None


def compute_config_digest(config: dict[str, Any]) -> str:
    """``resolvedStepConfigDigest`` — resolved config, ephemeral dropped."""
    return sha256_digest(drop_ephemeral(config))


def read_checksum_verbatim(component: dict[str, Any]) -> str:
    """Read the ``CRC64NVME:{value}`` anchor verbatim off an Asset Component.

    Returns ``""`` when the component carries no stored checksum — the
    step run is then **non-reusable**; reuse is never decided
    against an absent checksum. The value is never recomputed or
    re-encoded, so the derived key equals the Asset GSI1 ``HASH#`` form
    by construction.
    """
    checksum = component.get("checksum")
    if isinstance(checksum, dict) and checksum.get("value"):
        algorithm = checksum.get("algorithm") or "CRC64NVME"
        return f"{algorithm}:{checksum['value']}"
    flat = component.get("checksum_value") or component.get("checksumValue")
    if flat:
        return f"CRC64NVME:{flat}"
    return ""


def normalize_s3_input(
    *,
    role: str,
    s3_uri: str,
    checksum_algorithm: str,
    checksum_value: str,
    content_type: str = "",
) -> dict[str, Any]:
    """Normalize an essence/S3 artifact input."""
    return {
        "role": role,
        "s3Uri": s3_uri,
        "checksum": {"algorithm": checksum_algorithm, "value": checksum_value},
        "contentType": content_type,
    }


def normalize_inline_input(*, role: str, value: Any) -> dict[str, Any]:
    """Normalize an inline control-flow input (``text``/``json``/``any``)."""
    return {"role": role, "kind": "inline", "valueDigest": sha256_digest(value)}


def compute_declared_input_set_digest(normalized_inputs: list[dict[str, Any]]) -> str:
    """``declaredInputSetDigest`` — sorted by role (order-independent)."""
    ordered = sorted(normalized_inputs, key=lambda i: str(i.get("role", "")))
    return sha256_digest(ordered)


def compute_step_digest(identity: StepIdentity) -> str:
    """``stepDigest`` — the authoritative step identity incl. code digest."""
    return sha256_digest(
        {
            "stepName": identity.step_name or identity.node_type,
            "nodeId": identity.node_type,
            "nodeVersion": identity.node_version,
            "runtime": identity.runtime,
            "handlerIdentity": identity.handler_identity,
            "codePackageDigest": identity.code_package_digest,
            "replaySchemaVersion": "1",
            "outputContractVersion": "1",
        }
    )


def compute_identity_hash(identity: StepIdentity) -> str:
    """``stepReplayKey`` — the composite, asset-centric replay key.

    Change any one component → the key changes → reuse misses. Match all
    → reuse, **even across pipelines**: the pointer is keyed on
    ``asset × stepDigest × config × inputs`` — deliberately NOT the
    pipeline — so pipeline B reuses pipeline A's identical transform
    (the cross-pipeline reuse test rides this).
    ``identity.pipeline_digest`` is still persisted on the pointer for
    provenance/debugging, it just doesn't gate the match.
    """
    return sha256_digest(
        {
            "tenantId": identity.tenant_id,
            "environmentId": identity.environment,
            "assetId": identity.asset_id,
            "assetChecksum": identity.input_checksum,
            "stepName": identity.step_name or identity.node_type,
            "stepDigest": compute_step_digest(identity),
            "resolvedStepConfigDigest": identity.resolved_config_digest,
            "declaredInputSetDigest": identity.declared_input_set_digest,
            "allowReuse": identity.allow_reuse,
        }
    )


# ---------------------------------------------------------------------------
# The decision (fail OPEN — decision C)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Soft invalidation
# ---------------------------------------------------------------------------

#: Invalidation scopes. ``identity`` targets one replay
#: key; the others sweep matching pointers.
InvalidationScope = ("asset", "node_type", "pipeline", "identity")


def invalidate_replay(
    *,
    identity_hash: str | None = None,
    asset_id: str | None = None,
    node_type: str | None = None,
    pipeline_id: str | None = None,
    invalidated_by: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Soft invalidation metadata.

    Returns the immutable invalidation record to be written; the caller
    persists it (conditionally — records are never mutated) and flips
    ``invalidated=true`` on matching pointers. Historical evidence
    (pointer rows, S3 manifests) is never destroyed.
    """
    from datetime import UTC, datetime

    return {
        "identity_hash": identity_hash,
        "asset_id": asset_id,
        "node_type": node_type,
        "pipeline_id": pipeline_id,
        "invalidated_by": invalidated_by,
        "reason": reason,
        "invalidated_at": datetime.now(tz=UTC).isoformat(timespec="milliseconds"),
        "scope": _invalidation_scope(identity_hash, asset_id, node_type, pipeline_id),
    }


def _invalidation_scope(
    identity_hash: str | None,
    asset_id: str | None,
    node_type: str | None,
    pipeline_id: str | None,
) -> str:
    """Classify the invalidation scope for audit."""
    if identity_hash:
        return "identity"
    if asset_id and node_type:
        return "asset_node"
    if asset_id:
        return "asset"
    if node_type:
        return "node_type"
    if pipeline_id:
        return "pipeline"
    return "unknown"


def canonical_identity_source(identity: StepIdentity) -> str:
    """Debug helper — the canonical JSON the replay key is computed over."""
    return canonical_json(
        {
            "tenantId": identity.tenant_id,
            "environmentId": identity.environment,
            "assetId": identity.asset_id,
            "assetChecksum": identity.input_checksum,
            "stepName": identity.step_name or identity.node_type,
            "stepDigest": compute_step_digest(identity),
            "resolvedStepConfigDigest": identity.resolved_config_digest,
            "declaredInputSetDigest": identity.declared_input_set_digest,
            "allowReuse": identity.allow_reuse,
        }
    )
