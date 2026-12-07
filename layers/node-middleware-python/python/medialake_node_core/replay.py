"""Middleware execute-path replay.

The middleware owns the execute path's replay bookkeeping (decision C):

1. Computes the step identity via the canonical-JSON module:
   resolved config digest, declared-inputs digest (every source the step was
   handed), and the content anchor — an explicit input checksum, else the run
   subject's content hash.
2. Looks up the Step Replay Pointer before heavy work. The compiled ASL gives
   every reuse-eligible Task a ``replay`` block; this lookup IS the reuse
   decision.
3. On a hit: attaches the historical outputs **by reference** (decision E
   — no byte copies) and reports the provenance for the reused-shaped
   ``NodeRunCompleted`` event (``reused=true``).
4. On execute success: writes the **reference-form step manifest**
   and **advances the pointer conditionally** (forward-only, so a
   stale retry never clobbers a newer result). Failed steps never write
   pointers.

Everything here FAILS OPEN: any error in the re-check yields "execute";
any error in manifest/pointer writes is logged and swallowed (executing
without a pointer is sound; blocking execution is not).

DynamoDB key layout mirrors
``backend/src/pipelines/infra/replay_pointer_repository.py``:
``PK=TENANT#{t}#ENV#{env}#ASSET#{asset}``, ``SK=REPLAY#STEP#{stepReplayKey}``
in the Executions table (``EXECUTIONS_TABLE`` env var).

Lazy boto3, side-effect-free imports.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any

from medialake_node_core.canonical_json import drop_ephemeral, sha256_digest
from medialake_node_core.secrets import redact_secret_values

logger = logging.getLogger("node_middleware.replay")

__all__ = [
    "ReplayHit",
    "advance_replay_pointer",
    "build_step_identity",
    "compute_step_replay_key",
    "defensive_recheck",
    "write_step_manifest",
]

_POINTER_SK_PREFIX = "REPLAY#STEP#"

_dynamodb_table = None


def _get_table():
    """Lazy DynamoDB table handle for the Executions table."""
    global _dynamodb_table
    if _dynamodb_table is None:
        import boto3

        table_name = os.environ.get("EXECUTIONS_TABLE", "")
        if not table_name:
            return None
        _dynamodb_table = boto3.resource("dynamodb").Table(table_name)
    return _dynamodb_table


# ---------------------------------------------------------------------------
# Identity (pure)
# ---------------------------------------------------------------------------


@dataclass
class StepReplayIdentity:
    """The identity components for this invocation."""

    tenant_id: str
    environment: str
    asset_id: str
    input_checksum: str  # "CRC64NVME:{value}" — verbatim; "" → non-reusable
    step_name: str
    node_id: str
    node_version: str
    code_package_digest: str
    resolved_config_digest: str
    declared_input_set_digest: str = ""
    runtime: str = ""
    handler_identity: str = ""
    allow_reuse: bool = True


@dataclass
class ReplayHit:
    """A defensive-recheck hit — the historical output to attach by reference."""

    step_manifest_uri: str
    execution_id: str
    node_run_id: str
    artifacts: dict[str, str]
    data: dict[str, Any]
    #: Prompt/model lineage the historical output carried — restored on the
    #: reused envelope so a writer downstream of a replayed step still knows
    #: which call produced the data (the call happened in the ORIGINAL run).
    generation: list[dict[str, Any]] = field(default_factory=list)
    generation_truncated: bool = False


def subject_anchor(subject: Any) -> tuple[str, str]:
    """``(asset_id, input_checksum)`` from a resolved subject, or ``("", "")``.

    The anchor is the content hash of the representation the run resolved (for a
    connector-ingested original, the CRC64NVME the connector stored). It is read
    verbatim and only ever compared for equality, so it is labelled by where it
    came from rather than re-encoded.
    """
    if subject is None:
        return "", ""
    asset_id = str(getattr(subject, "asset_id", "") or "")
    content_hash = str(getattr(subject, "content_hash", "") or "")
    if not asset_id or not content_hash:
        return "", ""
    return asset_id, f"contentHash:{content_hash}"


def subject_refs_input(subject_inputs: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """The run's subject refs when they say more than "these assets", else ``None``.

    The content anchor is the asset's content hash. A segment subject is the same
    asset plus an extent (and provenance and lane pins), so two segments of one asset
    share the anchor: without the refs in the identity, a step over one segment would
    reuse the result computed for another. Plain ``{"kind": "asset", "assetId"}`` refs
    add nothing the anchor does not already say, so they are left out, which keeps
    every existing key (and pointer) unchanged.
    """
    refs = [ref for ref in (subject_inputs or []) if isinstance(ref, dict)]
    if all(set(ref) <= {"kind", "assetId"} and ref.get("kind", "asset") == "asset" for ref in refs):
        return None
    return refs


def declared_inputs_digest(
    inputs_data: dict[str, Any],
    extra_inputs: dict[str, Any] | None,
    subject_refs: list[dict[str, Any]] | None = None,
) -> str:
    """Digest of what the step was handed: its primary input and every other source.

    A deterministic step's output is a function of its config, its code, its subject
    AND its upstream data. Leaving the upstream data out of the key reused a result
    computed from different upstream output whenever the config and asset matched.
    Ephemeral fields (execution ids, request ids, ...) are dropped first, so the same
    upstream output from two runs digests the same.
    """
    from medialake_node_core.canonical_json import (
        declared_input_set_digest,
        normalize_inline_input,
    )

    normalized = [normalize_inline_input(role="primary", value=drop_ephemeral(inputs_data or {}))]
    for key in sorted(extra_inputs or {}):
        normalized.append(
            normalize_inline_input(
                role=f"input:{key}", value=drop_ephemeral((extra_inputs or {})[key])
            )
        )
    if subject_refs:
        normalized.append(
            normalize_inline_input(role="subject", value=drop_ephemeral(subject_refs))
        )
    return declared_input_set_digest(normalized)


def build_step_identity(
    *,
    ctx: Any,
    replay_block: dict[str, Any],
    inputs_data: dict[str, Any],
    extra_inputs: dict[str, Any] | None = None,
    subject: Any = None,
) -> StepReplayIdentity | None:
    """Build the invocation's replay identity from ctx + the ASL replay block.

    The asset anchor is, in order: an explicit ``asset_id`` + ``asset_checksum`` on
    the input (the original protocol), else the run's resolved subject (its asset id
    and the content hash of the representation it resolved). ``extra_inputs`` is the
    data of every other inbound source, keyed by its source. The run's subject refs
    (``ctx.subject_inputs``) join the declared inputs when they carry more than asset
    ids, e.g. a segment's extent (:func:`subject_refs_input`).

    Returns ``None`` when the step is structurally non-reusable: no
    ``allow_reuse`` flag, no seeded code digest, or no content anchor
    (reuse is never decided against an absent checksum).
    """
    if not replay_block or not replay_block.get("allow_reuse"):
        return None
    code_digest = str(replay_block.get("code_package_digest") or "")
    if not code_digest:
        return None

    asset_id = str(inputs_data.get("asset_id") or "")
    checksum = inputs_data.get("asset_checksum") or ""
    if isinstance(checksum, dict):
        value = checksum.get("value") or ""
        algorithm = checksum.get("algorithm") or "CRC64NVME"
        checksum = f"{algorithm}:{value}" if value else ""
    if not asset_id or not checksum:
        asset_id, checksum = subject_anchor(subject)
    if not asset_id or not checksum:
        return None

    # ENVIRONMENT is REQUIRED (no fallback): it partitions the replay-pointer
    # keyspace (ENV#{environment}). A silent "dev" default would file pointers
    # from other environments into the dev partition. Node Lambdas receive it
    # via the deploy worker's service env; a missing value fails loudly here.
    environment = os.environ.get("ENVIRONMENT")
    if not environment:
        raise RuntimeError(
            "ENVIRONMENT environment variable is required for step-replay "
            "identity (no fallback exists). Redeploy the pipeline so the "
            "deploy worker injects it into this node Lambda."
        )

    return StepReplayIdentity(
        tenant_id=ctx.tenant_id,
        environment=environment,
        asset_id=asset_id,
        input_checksum=str(checksum),
        step_name=ctx.instance_id,
        node_id=ctx.node_id,
        node_version=ctx.version,
        code_package_digest=code_digest,
        # Over the REFERENCE form (``secret://NAME``), so the digest neither encodes a
        # secret nor changes when one is rotated.
        resolved_config_digest=sha256_digest(
            drop_ephemeral(
                redact_secret_values(dict(ctx.config), getattr(ctx, "secret_redactions", {}) or {})
            )
        ),
        declared_input_set_digest=declared_inputs_digest(
            inputs_data,
            extra_inputs,
            subject_refs_input(getattr(ctx, "subject_inputs", None)),
        ),
        runtime=str(replay_block.get("runtime") or ""),
        handler_identity=str(replay_block.get("handler_identity") or ""),
    )


def compute_step_replay_key(identity: StepReplayIdentity) -> str:
    """Composite ``stepReplayKey`` — must byte-match the backend twin
    (``domain.step_reuse.compute_identity_hash``); both build the same
    canonical-JSON source, so the shared conformance vectors keep the two
    serializers in lockstep (AR-P2-4)."""
    step_digest = sha256_digest(
        {
            "stepName": identity.step_name or identity.node_id,
            "nodeId": identity.node_id,
            "nodeVersion": identity.node_version,
            "runtime": identity.runtime,
            "handlerIdentity": identity.handler_identity,
            "codePackageDigest": identity.code_package_digest,
            "replaySchemaVersion": "1",
            "outputContractVersion": "1",
        }
    )
    return sha256_digest(
        {
            "tenantId": identity.tenant_id,
            "environmentId": identity.environment,
            "assetId": identity.asset_id,
            "assetChecksum": identity.input_checksum,
            "stepName": identity.step_name or identity.node_id,
            "stepDigest": step_digest,
            "resolvedStepConfigDigest": identity.resolved_config_digest,
            "declaredInputSetDigest": identity.declared_input_set_digest,
            "allowReuse": identity.allow_reuse,
        }
    )


# ---------------------------------------------------------------------------
# Defensive re-check (decision C — the middleware-side race cover)
# ---------------------------------------------------------------------------


def defensive_recheck(identity: StepReplayIdentity, *, s3_client: Any = None) -> ReplayHit | None:
    """Point-read the pointer; honor it if sound. FAILS OPEN → ``None``.

    A hit requires: pointer exists, ``invalidated=false``,
    ``status=SUCCEEDED``, and the pointed-at manifest still loads (a
    dangling pointer is a miss — AR-P2-8).
    """
    try:
        table = _get_table()
        if table is None:
            return None
        replay_key = compute_step_replay_key(identity)
        response = table.get_item(
            Key={
                "PK": (
                    f"TENANT#{identity.tenant_id}#ENV#{identity.environment}"
                    f"#ASSET#{identity.asset_id}"
                ),
                "SK": f"{_POINTER_SK_PREFIX}{replay_key}",
            },
        )
        item = response.get("Item")
        if not item:
            return None
        if item.get("invalidated") or item.get("status") != "SUCCEEDED":
            return None
        manifest_uri = str(item.get("latestSuccessfulStepManifestUri") or "")
        if not manifest_uri.startswith("s3://"):
            return None

        manifest = _load_json_uri(manifest_uri, s3_client=s3_client)
        if not isinstance(manifest, dict):
            return None  # dangling → miss

        artifacts = {
            name: (entry.get("s3Uri") if isinstance(entry, dict) else str(entry))
            for name, entry in (manifest.get("artifacts") or {}).items()
        }
        return ReplayHit(
            step_manifest_uri=manifest_uri,
            execution_id=str(item.get("latestSuccessfulExecutionId") or ""),
            node_run_id=str(item.get("node_run_id") or ""),
            artifacts={k: v for k, v in artifacts.items() if v},
            data=dict(manifest.get("data") or {}),
            generation=[g for g in (manifest.get("generation") or []) if isinstance(g, dict)],
            generation_truncated=bool(manifest.get("generationTruncated")),
        )
    except Exception as exc:
        # FAILS OPEN — the step executes — but at WARNING, so a reuse lookup that
        # stopped working (table unreachable, permission missing) is visible.
        logger.warning(
            "Step replay lookup failed; executing instead",
            extra={"error": f"{type(exc).__name__}: {exc}"},
        )
        return None


def _load_json_uri(uri: str, *, s3_client: Any = None) -> Any:
    bucket, _, key = uri[5:].partition("/")
    if s3_client is None:
        import boto3

        s3_client = boto3.client("s3")
    response = s3_client.get_object(Bucket=bucket, Key=key)
    return json.loads(response["Body"].read())


# ---------------------------------------------------------------------------
# Success path — reference-form manifest + conditional pointer advance
# ---------------------------------------------------------------------------


def write_step_manifest(
    *,
    ctx: Any,
    identity: StepReplayIdentity,
    artifacts: dict[str, str],
    data: dict[str, Any],
    completed_at: str,
    reused: bool = False,
    reused_from_manifest_uri: str = "",
    reused_from_execution_id: str = "",
    status: str = "SUCCEEDED",
    error_uri: str = "",
    generation: list[dict[str, Any]] | None = None,
    generation_truncated: bool = False,
) -> str:
    """Write the reference-form ``step-manifest.json``.

    The ``artifacts`` map points at canonical Representation /
    managed-output URIs — **no execution-scoped copies, no
    artifacts-manifest.json** (decision E). Returns the manifest URI.

    ``status`` is ``SUCCEEDED`` on the execute/reuse path. A **failed** step
    writes the same document with ``status="FAILED"`` and an ``errorUri``, so a
    reader sees one shape for every step instead of "successful steps have a
    record, failed steps have nothing". Writing a manifest is NOT the same as
    advancing the replay pointer — only success may do that, so callers
    must not call :func:`advance_replay_pointer` for a failed step.
    """
    replay_key = compute_step_replay_key(identity)
    manifest: dict[str, Any] = {
        "tenantId": identity.tenant_id,
        "environmentId": identity.environment,
        "assetId": identity.asset_id,
        "assetChecksum": _checksum_object(identity.input_checksum),
        "executionId": ctx.execution_id,
        "stepName": identity.step_name,
        "nodeId": identity.node_id,
        "nodeVersion": identity.node_version,
        "stepReplayKey": replay_key,
        "resolvedStepConfigDigest": identity.resolved_config_digest,
        "declaredInputSetDigest": identity.declared_input_set_digest,
        "allowReuse": identity.allow_reuse,
        "artifacts": {name: {"role": name, "s3Uri": uri} for name, uri in artifacts.items()},
        "data": data,
        "status": status,
        "reused": reused,
        "completedAt": completed_at,
    }
    if error_uri:
        manifest["errorUri"] = error_uri
    # The output's prompt/model lineage, so a later run that REUSES this step can
    # put it back on its envelope (a reused output was produced by these calls).
    if generation:
        manifest["generation"] = list(generation)
    if generation_truncated:
        manifest["generationTruncated"] = True
    if reused:
        manifest["reusedFromStepManifestUri"] = reused_from_manifest_uri
        manifest["reusedFromExecutionId"] = reused_from_execution_id

    prefix = ctx.execution_prefix.rstrip("/")
    manifest_uri = f"s3://{ctx.data_bucket}/{prefix}/steps/{ctx.instance_id}/step-manifest.json"
    ctx.s3.put_json(manifest_uri, manifest)
    return manifest_uri


def _checksum_object(checksum_key: str) -> dict[str, str] | None:
    algorithm, _, value = checksum_key.partition(":")
    if not value:
        return None
    return {"algorithm": algorithm, "value": value}


def advance_replay_pointer(
    *,
    identity: StepReplayIdentity,
    ctx: Any,
    manifest_uri: str,
    completed_at: str,
    pipeline_digest: str = "",
) -> bool:
    """Conditional pointer advance — success path ONLY, best-effort.

    Forward-only (``latestCompletedAt < :c``) so retries and out-of-order
    completions never tear the pointer. Never raises: a failed advance is
    logged and dropped — the run's own outputs are already durable.
    """
    try:
        table = _get_table()
        if table is None:
            return False
        replay_key = compute_step_replay_key(identity)
        table.update_item(
            Key={
                "PK": (
                    f"TENANT#{identity.tenant_id}#ENV#{identity.environment}"
                    f"#ASSET#{identity.asset_id}"
                ),
                "SK": f"{_POINTER_SK_PREFIX}{replay_key}",
            },
            UpdateExpression=(
                "SET entityType = :et, stepReplayKey = :k, tenant_id = :t, "
                "environment = :env, asset_id = :a, node_type = :nt, "
                "node_version = :nv, stepName = :sn, assetChecksum = :chk, "
                "resolvedStepConfigDigest = :cfg, declaredInputSetDigest = :in, "
                "pipelineDigest = :pd, pipeline_id = :pid, node_run_id = :nr, "
                "latestSuccessfulExecutionId = :e, "
                "latestSuccessfulStepManifestUri = :u, latestCompletedAt = :c, "
                "#s = :ok, invalidated = :f"
            ),
            ConditionExpression=(
                "attribute_not_exists(latestCompletedAt) OR latestCompletedAt < :c"
            ),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":et": "StepReplayPointer",
                ":k": replay_key,
                ":t": identity.tenant_id,
                ":env": identity.environment,
                ":a": identity.asset_id,
                ":nt": identity.node_id,
                ":nv": identity.node_version,
                ":sn": identity.step_name,
                ":chk": identity.input_checksum,
                ":cfg": identity.resolved_config_digest,
                ":in": identity.declared_input_set_digest,
                ":pd": pipeline_digest,
                ":pid": ctx.pipeline_id,
                ":nr": ctx.node_run_id,
                ":e": ctx.execution_id,
                ":u": manifest_uri,
                ":c": completed_at,
                ":ok": "SUCCEEDED",
                ":f": False,
            },
        )
        return True
    except Exception:
        # ConditionalCheckFailed (newer pointer) or any infra error —
        # both are safe to drop on the success path.
        logger.debug("Replay pointer advance skipped", exc_info=True)
        return False
