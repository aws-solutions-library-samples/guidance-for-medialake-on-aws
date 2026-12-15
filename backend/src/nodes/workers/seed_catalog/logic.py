"""Catalog seeder logic — scans node manifests and upserts to DynamoDB/OpenSearch.

Reads all ``node-manifest.json`` files from either a local directory or an
S3 bucket/prefix, validates each with Pydantic ``NodeVersionDefinition``,
upserts to DynamoDB via ``NodeRepository``, indexes to OpenSearch via
``NodeSearchGateway``, and publishes domain events via ``publish_event()``.

Individual manifest failures are logged and counted but do not halt
processing of remaining manifests (continue-on-error).

S3 sync behavior:
    If ``NODES_CONTENT_BUCKET`` is set, the seeder downloads all objects
    under ``{NODES_CONTENT_PREFIX}`` (default: ``nodes-content/nodes/``) to ``/tmp/nodes/``
    and scans that directory. This lets node definitions live in S3 (uploaded
    via CDK BucketDeployment from ``extensions/nodes/``) instead of being
    bundled into the Lambda ZIP.

Artifact path resolution:
    The ``artifact_path`` field on ``NodeVersionDefinition`` is **never**
    read from the manifest JSON. Instead, the seeder looks it up at
    runtime from SSM Parameter Store under
    ``/{RESOURCE_PREFIX}-{ENVIRONMENT}/pipeline-nodes/{node_id}/{version}/artifact-s3-key``
    (the path is written by the ``buildspec-pipeline-nodes.yml`` CodeBuild
    project). When the SSM parameter is missing for a version that declares
    a ``build`` block, the run fails naming the version — a declared
    but unbuilt node must not be silently absent. Versions without a
    ``build`` block need no artifact and are indexed with an empty path.

"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.events import (
    SYSTEM_TENANT_ID,
    NodeCreated,
    NodePresetCreated,
    NodePresetUpdated,
    NodeUpdated,
)
from domain.models import (
    ExecutionPattern,
    NodeDefinition,
    NodeVersionDefinition,
    list_translations,
)
from infra.block_repository import BlockRepository
from infra.preset_repository import PresetRepository
from infra.repositories import NodeRepository
from infra.search_gateway import NodeSearchGateway

from shared_utilities.config_utils import get_env

try:  # Lambda runtime: seed_catalog/ is the handler root (bare import)
    from block_seeding import BlockSeedError, seed_blocks
    from locale_files import (
        load_readme_translations as _load_readme_translations,
    )
    from locale_files import load_translations as _load_translations
    from locale_files import version_translations as _version_translations
    from preset_seeding import PresetSeedError, seed_presets_for_node
except ImportError:  # test runtime: qualified package import
    from nodes.workers.seed_catalog.block_seeding import BlockSeedError, seed_blocks
    from nodes.workers.seed_catalog.locale_files import (
        load_readme_translations as _load_readme_translations,
    )
    from nodes.workers.seed_catalog.locale_files import load_translations as _load_translations
    from nodes.workers.seed_catalog.locale_files import (
        version_translations as _version_translations,
    )
    from nodes.workers.seed_catalog.preset_seeding import (
        PresetSeedError,
        seed_presets_for_node,
    )


class MissingArtifactError(Exception):
    """A buildable node version has no artifact to seed.

    Raised per manifest by ``_process_manifest`` and collected by ``seed_catalog``,
    which fails the run after every manifest has been tried, so one run reports
    every missing artifact rather than the first. This replaces the old silent
    skip: a version that is declared and never built does not exist at runtime,
    and nothing else would say so.
    """


logger = Logger(child=True)

_DEFAULT_DEFINITIONS_DIR = "extensions/nodes"
_DEFAULT_BLOCKS_DIR = "extensions/blocks"
_BLOCKS_CACHE_DIR = "/tmp/blocks"  # noqa: S108 — Lambda ephemeral storage
_LOCAL_CACHE_DIR = "/tmp/nodes"  # noqa: S108 — Lambda ephemeral storage


class _IndexBuffer:
    """Collects one search document per node and indexes them in one bulk pass.

    Stands in for the search gateway inside ``_process_manifest``. The index holds one
    document per ``node_id``, so the manifest processed last for a node wins, exactly
    as when each manifest indexed its node in turn.
    """

    def __init__(self) -> None:
        self._docs: dict[str, NodeDefinition] = {}

    def index_node(self, node: NodeDefinition) -> None:
        self._docs[node.node_id] = node

    def flush(self, search: NodeSearchGateway) -> list[str]:
        """Index every buffered node; returns the ids that failed to index."""
        if not self._docs:
            return []
        return search.index_nodes(list(self._docs.values()))


def seed_catalog(definitions_dir: str | None = None) -> dict:
    """Scan for node-manifest.json files, validate, and upsert.

    Resolution order for the definitions directory:

    1. Explicit ``definitions_dir`` argument (primarily for tests).
    2. ``NODES_CONTENT_BUCKET`` env var → download from S3 to
       ``/tmp/nodes/`` and use that path. ``NODES_CONTENT_PREFIX`` controls
       the S3 key prefix (default: ``nodes-content/nodes/``).
    3. ``_DEFAULT_DEFINITIONS_DIR`` (``extensions/nodes``) relative to cwd.

    Returns:
        Dict with keys ``created``, ``updated``, ``errors`` counting the
        outcomes of each manifest processed. A buildable manifest whose
        SSM artifact parameter is missing fails the run at the end
        (``MissingArtifactError``) after every manifest has been tried.
    """
    if definitions_dir is not None:
        base_dir = Path(definitions_dir)
    elif os.environ.get("NODES_CONTENT_BUCKET"):
        base_dir = _sync_from_s3(
            bucket=os.environ["NODES_CONTENT_BUCKET"],
            prefix=os.environ.get("NODES_CONTENT_PREFIX", "nodes-content/nodes/"),
            dest=Path(_LOCAL_CACHE_DIR),
        )
    else:
        base_dir = Path(_DEFAULT_DEFINITIONS_DIR)

    # Blocks ship beside the nodes under their own prefix, and are seeded AFTER
    # every node so a block can only describe node versions this catalog carries.
    if definitions_dir is not None:
        blocks_dir = Path(definitions_dir).parent / "blocks"
    elif os.environ.get("NODES_CONTENT_BUCKET"):
        blocks_dir = _sync_from_s3(
            bucket=os.environ["NODES_CONTENT_BUCKET"],
            prefix=os.environ.get("BLOCKS_CONTENT_PREFIX", "nodes-content/blocks/"),
            dest=Path(_BLOCKS_CACHE_DIR),
        )
    else:
        blocks_dir = Path(_DEFAULT_BLOCKS_DIR)

    repo = NodeRepository()
    search = NodeSearchGateway()
    preset_repo = PresetRepository()

    # Reset the OpenSearch index so mapping/fields match the current document
    # shape. Idempotent — no-op if the index doesn't exist.
    try:
        search.reset_index()
    except Exception:
        logger.exception("Failed to reset OpenSearch index — continuing anyway")

    # Build SSM client once per seeder run — reused across every manifest
    # lookup. Bound to the Lambda's default region.
    ssm_client = boto3.client("ssm")

    created = 0
    updated = 0
    errors = 0
    presets_seeded = 0
    # Preset failures are collected rather than counted, because unlike the generic
    # per-manifest error they FAIL THE DEPLOY at the end of this function. Collected
    # rather than raised on the first one so an operator sees every bad preset in a
    # single run instead of fixing them one deploy at a time.
    preset_errors: list[str] = []
    missing_artifacts: list[str] = []

    manifest_files = _find_manifests(base_dir)
    if not manifest_files:
        logger.warning("No node-manifest.json files found in %s", base_dir)
        return {
            "created": created,
            "updated": updated,
            "errors": errors,
            "presets_seeded": presets_seeded,
            "blocks_seeded": 0,
        }

    index_buffer = _IndexBuffer()
    for manifest_path in manifest_files:
        try:
            outcome, preset_count = _process_manifest(
                manifest_path, repo, index_buffer, ssm_client, preset_repo
            )
        except PresetSeedError as exc:
            # Caught BEFORE the generic handler and treated differently on purpose.
            #
            # `preset_seeding` documents itself as fail-closed, and it does raise —
            # but this loop used to swallow that into `errors += 1` and continue, so
            # the deploy went green with the node present and its presets silently
            # missing. That shipped: two presets sat broken on a live environment,
            # one of them for two days, because a `description` exceeded max_length.
            #
            # The node itself is already upserted at this point (presets are seeded
            # after the version/definition writes), so continuing costs nothing and
            # the run still reports every other node honestly. What changes is that
            # `seed_catalog` refuses to return success at the end.
            logger.error("Preset seeding failed for %s: %s", manifest_path, exc)
            preset_errors.append(f"{manifest_path}: {exc}")
            continue
        except MissingArtifactError as exc:
            logger.error("Missing artifact for %s: %s", manifest_path, exc)
            missing_artifacts.append(str(exc))
            continue
        except Exception:
            logger.exception("Failed to process manifest: %s", manifest_path)
            errors += 1
            continue

        presets_seeded += preset_count
        if outcome == "created":
            created += 1
        elif outcome == "updated":
            updated += 1
        # "skipped" is counted toward neither created nor updated; the
        # warning is already emitted inside ``_process_manifest``.

    # Index after every manifest is processed, in bulk, before any failure below is
    # raised: a manifest that seeded is searchable even when another one failed, as it
    # was when each manifest indexed itself.
    errors += len(index_buffer.flush(search))

    if missing_artifacts:
        # Fail the CustomResource, and so the deploy. A node version that is declared
        # buildable and has no artifact is silently absent from the catalog otherwise
        # (source-media-info 1.1.0 shipped that way for weeks) — a red deploy that
        # names it beats a green one that hides it.
        raise MissingArtifactError(
            f"{len(missing_artifacts)} node version(s) declare a build block but have no artifact:\n"
            + "\n".join(missing_artifacts)
        )

    if preset_errors:
        # Raising here fails the CustomResource, and therefore the deploy. That is
        # the point: a preset that does not validate against its node's configSchema
        # is a catalog defect, and a green deploy that quietly serves an incomplete
        # preset set is worse than a red one. Every shipped preset is already
        # validated by `test_shipped_presets_seed.py`, so the blast radius is a
        # newly-added or newly-edited preset — caught before it reaches an operator.
        raise PresetSeedError(
            f"{len(preset_errors)} preset(s) failed to seed:\n" + "\n".join(preset_errors)
        )

    apply_retirements(repo, base_dir, manifest_files)

    def _handles_for(node_type: str, version: str):
        nv = repo.get_version(node_type, version)
        if nv is None:
            return None
        conns = nv.connections if isinstance(nv.connections, dict) else nv.connections.model_dump()
        return (
            [
                {"name": h["name"], "kinds": h.get("kinds") or [], "label": h.get("label", "")}
                for h in (conns.get("inputs") or [])
            ],
            [
                {"name": h["name"], "kinds": h.get("kinds") or [], "label": h.get("label", "")}
                for h in (conns.get("outputs") or [])
            ],
        )

    blocks_seeded, block_errors = seed_blocks(blocks_dir, BlockRepository(), _handles_for)
    if block_errors:
        raise BlockSeedError(
            f"{len(block_errors)} block(s) failed to seed:\n" + "\n".join(block_errors)
        )

    return {
        "created": created,
        "updated": updated,
        "errors": errors,
        "presets_seeded": presets_seeded,
        "blocks_seeded": blocks_seeded,
    }


#: Staged at synth from ``extensions/nodes/retired.yaml`` (the seeder reads JSON only).
RETIRED_FILE = "retired.json"


def load_retirements(base_dir: Path) -> dict[tuple[str, str], dict[str, str]] | None:
    """``{(node_id, version): {replaced_by, message}}`` from ``retired.json``.

    ``None`` when the file is absent, which is NOT "nothing is retired": a bundle staged
    without it (an older build, a staging fault) would otherwise clear every retirement
    the previous seed applied and let ranges resolve to versions that call removed APIs.
    """
    path = base_dir / RETIRED_FILE
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8")) or {}
    retired: dict[tuple[str, str], dict[str, str]] = {}
    for node_id, entry in (data.get("nodes") or {}).items():
        replacement = str(entry.get("replacement") or "")
        reason = str(entry.get("reason") or "").strip()
        message = f"Retired: {reason} Use {replacement} or later." if reason else ""
        for version in entry.get("versions") or []:
            retired[(str(node_id), str(version))] = {"replaced_by": replacement, "message": message}
    return retired


def apply_retirements(repo: NodeRepository, base_dir: Path, manifest_files: list[Path]) -> int:
    """Mark retired versions deprecated with their replacement; clear ones no longer listed.

    A retired version calls an API this deployment no longer serves. Deprecated, it
    is never chosen for a new placement or range resolution, and pipeline validation
    names its replacement (PIPE_036). Clearing applies only to rows this pass set
    (they carry ``replaced_by``), so a version deprecated some other way is left
    alone. Without ``retired.json`` the pass changes nothing (see
    :func:`load_retirements`). One version query per node; returns how many rows changed.
    """
    retired = load_retirements(base_dir)
    if retired is None:
        logger.warning("No %s in the node bundle; retirements left as they are", RETIRED_FILE)
        return 0
    node_ids = sorted({p.parent.parent.name for p in manifest_files})
    changed = 0
    for node_id in node_ids:
        for row in repo.list_versions(node_id):
            wanted = retired.get((node_id, row.version))
            if wanted:
                if (
                    row.deprecated
                    and row.replaced_by == wanted["replaced_by"]
                    and (row.deprecation_message or "") == wanted["message"]
                ):
                    continue
                repo.update_version_governance(
                    node_id,
                    row.version,
                    deprecated=True,
                    deprecation_message=wanted["message"] or None,
                    replaced_by=wanted["replaced_by"] or None,
                )
                changed += 1
            elif row.replaced_by:
                repo.update_version_governance(node_id, row.version, deprecated=False)
                changed += 1
    if changed:
        logger.info("Applied node version retirements", extra={"changed": changed})
    return changed


def _find_manifests(base_dir: Path) -> list[Path]:
    """Recursively find all node-manifest.json files under base_dir."""
    if not base_dir.exists():
        logger.warning("Definitions directory does not exist: %s", base_dir)
        return []
    return sorted(base_dir.rglob("node-manifest.json"))


def _ssm_artifact_path_name(node_id: str, version: str) -> str:
    """Build the SSM parameter name holding a node version's artifact S3 key.

    The path mirrors ``SSMPaths.pipeline_node_artifact_s3_key`` in
    ``infra/constants.py`` — kept as a local helper so the seeder does
    not depend on infra imports.
    """
    resource_prefix = get_env("RESOURCE_PREFIX", required=True)
    environment = get_env("ENVIRONMENT", required=True)
    return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/artifact-s3-key"


def _ssm_artifact_hash_name(node_id: str, version: str) -> str:
    """Build the SSM parameter name holding a node version's artifact SHA-256.

    Mirrors ``SSMPaths.pipeline_node_artifact_hash`` in ``infra/constants.py``.
    Written by ``buildspec-pipeline-nodes.yml`` as ``sha256:<hex>`` of the
    exact ZIP uploaded to the artifact bucket.
    """
    resource_prefix = get_env("RESOURCE_PREFIX", required=True)
    environment = get_env("ENVIRONMENT", required=True)
    return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/artifact-hash"


def _ssm_image_uri_name(node_id: str, version: str) -> str:
    """Build the SSM parameter name holding a container node's image URI.

    Mirrors ``SSMPaths.pipeline_node_image_uri`` in ``infra/constants.py``.
    Container-packaged nodes (built by the pipeline-node image CodeBuild)
    publish ``image-uri`` instead of ``artifact-s3-key``.
    """
    resource_prefix = get_env("RESOURCE_PREFIX", required=True)
    environment = get_env("ENVIRONMENT", required=True)
    return f"/{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/image-uri"


def _ssm_node_attachable_layers_name() -> str:
    """SSM parameter name holding the node-attachable layer allowlist.

    Mirrors ``LambdaLayers.SSMPaths.node_attachable_layers`` in
    ``infra/constants/_layers.py``. A StringList written by the layer stack.
    """
    resource_prefix = get_env("RESOURCE_PREFIX", required=True)
    environment = get_env("ENVIRONMENT", required=True)
    return f"/{resource_prefix}/{environment}/layers/node-attachable"


def _get_ssm_value(ssm_client, name: str) -> str | None:
    """Return the SSM parameter value, or ``None`` when the parameter is missing.

    Any SSM error other than ``ParameterNotFound`` re-raises so the outer
    try/except can count it as an error rather than silently hiding it.
    """
    try:
        response = ssm_client.get_parameter(Name=name)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code == "ParameterNotFound":
            return None
        raise
    value = response.get("Parameter", {}).get("Value")
    return value or None


def _resolve_artifact_path(
    ssm_client,
    node_id: str,
    version: str,
) -> str | None:
    """Return the node's built artifact reference or ``None`` when missing.

    Resolution order (mirrors the pipeline deploy worker):

    1. ``artifact-s3-key`` — zip-packaged nodes built by the node CodeBuild.
    2. ``image-uri`` — container-packaged nodes built by the pipeline-node
       image CodeBuild (nodes with native deps: ffmpeg, pyvips, LibreOffice).

    ``None`` (neither parameter present) is the "skip-this-version" signal
    used by ``_process_manifest``.
    """
    s3_key = _get_ssm_value(ssm_client, _ssm_artifact_path_name(node_id, version))
    if s3_key:
        return s3_key
    return _get_ssm_value(ssm_client, _ssm_image_uri_name(node_id, version))


def _resolve_artifact_digest(
    ssm_client,
    node_id: str,
    version: str,
) -> str:
    """Return the SHA-256 digest of the node's built artifact, or ``""``.

    The digest is authored by the node build (CodeBuild computes
    ``sha256sum`` of the exact ZIP it uploads) and published to SSM at
    ``.../pipeline-nodes/{node_id}/{version}/artifact-hash`` alongside
    ``artifact-s3-key``. Reading it here keeps the digest byte-exact with
    the deployed package without granting the seeder S3 read access to the
    artifact bucket.

    Returns the normalized ``sha256:<hex>`` string, or ``""`` when the
    parameter is missing/empty (e.g. non-Lambda definition-only nodes).
    A missing digest is never fatal — it only disables reuse downstream.
    """
    name = _ssm_artifact_hash_name(node_id, version)
    try:
        response = ssm_client.get_parameter(Name=name)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code == "ParameterNotFound":
            return ""
        raise
    value = response.get("Parameter", {}).get("Value") or ""
    if not value:
        return ""
    if not value.startswith("sha256:"):
        value = f"sha256:{value}"
    return value


class LayerDeclarationError(ValueError):
    """A manifest's ``layers`` field is not deployable.

    Raised rather than warned so the seeder fails the manifest, matching the
    posture of every other node-manifest validation. The failure mode this
    prevents is the whole reason the mechanism exists: a name that resolves to
    nothing produces a node that deploys cleanly and fails at first invocation
    with an ``ImportError``.
    """


def _validate_layer_declarations(ssm_client, definition) -> None:
    """Validate ``layers`` membership and container compatibility.

    Two checks the domain model cannot make, for two different reasons:

    **Membership**, because the allowlist lives in ``infra/constants/`` — a CDK
    package not deployed with the seeder's Lambda. It arrives through SSM instead
    (``/{prefix}/{env}/layers/node-attachable``), the same route layer ARNs
    already take.

    **Container incompatibility**, because ``packaging`` is not a manifest field:
    it is decided by the build and published to SSM, so a manifest cannot be
    checked against it in isolation. Container Lambdas cannot attach layers at all
    — the provisioner omits ``Runtime``, ``Handler`` and ``Layers`` when creating
    from ``image_uri`` — so a manifest carrying both is an error rather than a
    warning: otherwise the manifest documents a dependency the function does not
    have, and the node fails at first invocation in exactly the way the layer was
    meant to prevent.

    Both lookups happen only when the manifest actually declares a layer, which is
    the rare case — a node that declares nothing costs no extra SSM calls.

    A **missing** allowlist parameter is fatal too, and deliberately so. Treating
    it as "allow everything" would let a typo through on precisely the deployment
    where nothing has verified the layers exist; treating it as "allow nothing"
    would fail every manifest that legitimately declares one. Both are worse than
    saying the allowlist could not be read.

    Raises:
        LayerDeclarationError: on a container node with layers, an unknown layer
            name, or an unreadable allowlist.
    """
    declared = list(definition.layers or [])
    if not declared:
        return

    # The image-uri parameter is the authoritative container signal — it is what
    # the pipeline deploy worker itself uses to decide packaging.
    image_uri = _get_ssm_value(
        ssm_client, _ssm_image_uri_name(definition.node_id, definition.version)
    )
    if image_uri:
        raise LayerDeclarationError(
            f"node {definition.node_id} {definition.version} is container-packaged "
            f"(image-uri is published) and declares layers {declared}. Container Lambdas "
            "cannot attach layers; bake the dependency into the image instead."
        )

    raw = _get_ssm_value(ssm_client, _ssm_node_attachable_layers_name())
    if raw is None:
        raise LayerDeclarationError(
            f"node {definition.node_id} {definition.version} declares layers {declared} but "
            f"the allowlist parameter {_ssm_node_attachable_layers_name()} is missing. It is "
            "published by the layer stack; deploy that first."
        )
    allowed = {name.strip() for name in raw.split(",") if name.strip()}
    unknown = sorted(set(declared) - allowed)
    if unknown:
        raise LayerDeclarationError(
            f"node {definition.node_id} {definition.version} declares unknown layer(s) "
            f"{unknown}. Allowed: {sorted(allowed)}. Add the layer to "
            "LambdaLayers.NODE_ATTACHABLE_LAYERS (and build it) before naming it."
        )
    logger.info(
        "Validated layer declarations for %s %s: %s",
        definition.node_id,
        definition.version,
        declared,
    )


# Patterns that never execute node code from an artifact (trigger definitions,
# task-token waits, human-approval pauses). No digest exists and reuse is
# meaningless — always off. ``human_approval`` blocks on a person's decision, so
# a prior outcome is never substitutable no matter what the manifest claims.
_NON_EXECUTING_PATTERNS = frozenset(
    {
        ExecutionPattern.EVENTBRIDGE,
        ExecutionPattern.TASK_TOKEN,
        ExecutionPattern.HUMAN_APPROVAL,
    }
)


def _derive_allow_reuse(
    deterministic: bool | None,
    execution_pattern: ExecutionPattern,
) -> bool:
    """Derive ``allow_reuse`` per the step-reuse rules.

    Rules — the execution pattern may only ever force reuse OFF, never on:

    - ``agentcore`` → always ``False`` (model-invoking, nondeterministic by
      construction, regardless of what the manifest claims).
    - Non-executing patterns (``eventbridge``, ``task_token``,
      ``human_approval``) → ``False``.
    - ``deterministic`` absent (``None``) → ``False`` (must be explicit).
    - ``deterministic: false`` → ``False``.
    - ``deterministic: true`` → ``True`` (the only reuse-enabling case).
    """
    if execution_pattern == ExecutionPattern.AGENTCORE:
        return False
    if execution_pattern in _NON_EXECUTING_PATTERNS:
        return False
    return bool(deterministic)


def _load_release_record(version_dir: Path):
    """Parse the version's release record. Missing or invalid is a hard error.

    Reads ``release.json`` — the synth-time conversion of ``release.yaml`` (this
    Lambda has no yaml) — and falls back to ``release.yaml`` when running from a
    checkout in tests, where yaml is available.
    """
    from shared_utilities.release import parse_release_record

    as_json = version_dir / "release.json"
    if as_json.is_file():
        return parse_release_record(
            json.loads(as_json.read_text(encoding="utf-8")), path=str(as_json)
        )
    as_yaml = version_dir / "release.yaml"
    if as_yaml.is_file():
        import yaml

        with as_yaml.open(encoding="utf-8") as fh:
            return parse_release_record(yaml.safe_load(fh), path=str(as_yaml))
    raise FileNotFoundError(
        f"{version_dir} has no release.json/release.yaml — every node version directory carries a release record (R2)"
    )


def _process_manifest(
    manifest_path: Path,
    repo: NodeRepository,
    search: NodeSearchGateway | _IndexBuffer,
    ssm_client,
    preset_repo: PresetRepository | None = None,
) -> tuple[str, int]:
    """Read, validate, resolve SSM artifact, upsert, index, and publish.

    The manifest's ``artifact_path`` field is explicitly cleared before
    validation so a stale or wrong value in the JSON cannot leak into the
    persisted record. The real value is always pulled from SSM.

    Also seeds any ``presets/*.json`` co-located with the manifest as
    ``origin=system`` presets, validated against this node
    version's ``configSchema``. An invalid preset fails this manifest
    loudly (fail closed — counted as an error by the caller).

    Returns:
        Tuple of (outcome, presets_seeded) where outcome is one of
        ``"created"`` or ``"updated"``.

    Raises:
        MissingArtifactError: the manifest declares a ``build`` block and the
        artifact SSM parameter is absent.
    """
    logger.info("Processing manifest: %s", manifest_path)

    # 1. Read and parse JSON
    raw = manifest_path.read_text(encoding="utf-8")
    data = json.loads(raw)

    # 2. Strip any manifest-provided ``artifact_path`` before validation
    # (never trust manifest JSON for the artifact path). Same for the
    # seeder-computed reuse identity fields: the manifest
    # may only declare ``deterministic``; ``code_package_digest`` and
    # ``allow_reuse`` are always computed here.
    data.pop("artifact_path", None)
    data.pop("code_package_digest", None)
    data.pop("allow_reuse", None)
    data.pop("readme_markdown", None)
    data.pop("readme_translations", None)
    data.pop("translations", None)
    for key in ("released_at", "release_notes", "change_kind", "breaking"):
        data.pop(key, None)

    # 3. Validate with Pydantic
    definition = NodeVersionDefinition.model_validate(data)

    # 4. Resolve artifact_path from SSM. A manifest with a ``build`` block declares
    #    that an artifact exists; if the build has not produced one, that is a
    #    failure with a name, not a skip. A manifest without ``build`` is buildless
    #    by declaration (triggers, agentcore hand-offs, task-token waits) and is
    #    indexed with an empty artifact path.
    resolved = _resolve_artifact_path(ssm_client, definition.node_id, definition.version)
    if resolved is None:
        if definition.build is not None:
            raise MissingArtifactError(
                f"node {definition.node_id} {definition.version} declares a build block but "
                "has no artifact-s3-key SSM parameter — the node build has not produced it "
                "(or failed); the version would be declared and absent at runtime"
            )
        logger.info(
            "Node %s version %s declares no build block — no artifact required, proceeding",
            definition.node_id,
            definition.version,
        )

    # 5. Stamp the resolved value into the definition (Pydantic model is
    # mutable; this is what gets passed to ``upsert_version``).
    definition.artifact_path = resolved or ""

    # 5c. Artifact-root README: one per node id, next to the version dirs.
    readme_path = manifest_path.parent.parent / "README.md"
    if readme_path.is_file():
        definition.readme_markdown = readme_path.read_text(encoding="utf-8")
    # ``README.<locale>.md`` beside it, stored on the NODE# record.
    definition.readme_translations = _load_readme_translations(manifest_path.parent.parent)

    # 5e. Authored text in every locale: ``locales/<locale>.json`` beside the
    # manifest, a flat object from a text path to a string.
    locale_files = _load_translations(manifest_path.parent)
    definition.translations = _version_translations(locale_files)

    # 5d. Release record: every version directory carries release.yaml; its
    # absence is a contract violation, not a default.
    release = _load_release_record(manifest_path.parent)
    definition.released_at = release.released_at_instant()
    definition.release_notes = release.notes
    definition.change_kind = release.change_kind.value
    definition.breaking = release.breaking

    # 5a. Layer declarations. Checked HERE rather than in
    # the model because both checks need something the manifest alone does not
    # carry: the allowlist (SSM) and whether the build produced a container image.
    _validate_layer_declarations(ssm_client, definition)

    # 5b. Seed-time reuse identity. ``code_package_digest``
    # is the build-computed SHA-256 of the artifact (read from SSM, written
    # by buildspec-pipeline-nodes.yml next to artifact-s3-key); empty when no
    # artifact exists. ``allow_reuse`` derives from the explicit
    # ``deterministic`` manifest field with the pattern only forcing it off.
    definition.code_package_digest = (
        _resolve_artifact_digest(ssm_client, definition.node_id, definition.version)
        if resolved
        else ""
    )
    definition.allow_reuse = _derive_allow_reuse(
        definition.deterministic, definition.execution_pattern
    )

    # 6. Check if node already exists (for event type)
    existing = repo.get_node(definition.node_id)

    # 7. Write the NodeVersion row once. An existing row is left exactly as
    #    it is — version content and provenance are immutable and created_at means
    #    "first seen here", not "last deployed".
    version_written = repo.seed_version(definition)
    if not version_written:
        logger.info(
            "Node %s version %s already present — version row left untouched",
            definition.node_id,
            definition.version,
        )

    # 8. Upsert NodeDefinition (latest pointer) to DynamoDB
    repo.upsert_definition(definition)

    # 9. Build a NodeDefinition domain model for OpenSearch indexing
    connections_dict = (
        definition.connections.model_dump()
        if hasattr(definition.connections, "model_dump")
        else definition.connections
    )
    node_def = NodeDefinition(
        node_id=definition.node_id,
        category=definition.category.value,
        title=definition.title,
        summary=definition.summary or "",
        summary_translations=list_translations(definition.translations),
        description=definition.description,
        icon=definition.icon,
        latest_version=definition.version,
        deprecated=False,
        execution_pattern=definition.execution_pattern.value,
        tags=definition.tags,
        connections=connections_dict,
    )

    # 10. Index to OpenSearch
    search.index_node(node_def)

    # 10b. Seed co-located system presets. Validated against
    # THIS node version's configSchema; an invalid preset raises
    # PresetSeedError → the outer try/except fails this manifest loudly
    # (fail closed, the error names the offending file).
    presets_seeded = 0
    preset_counts: dict[str, Any] = {}
    if preset_repo is not None:
        preset_counts = seed_presets_for_node(
            manifest_path,
            definition.node_id,
            definition.version,
            definition.config_schema,
            preset_repo,
            locale_files,
        )
        presets_seeded = preset_counts["seeded"]

    # 11. Publish domain event
    event_bus_name = os.environ.get("EVENT_BUS_NAME", "")
    if existing is None:
        _publish_event_safe(
            NodeCreated(
                node_id=definition.node_id,
                version=definition.version,
                category=definition.category.value,
                tenant_id=SYSTEM_TENANT_ID,
                version_written=version_written,
            ),
            event_bus_name,
        )
    else:
        _publish_event_safe(
            NodeUpdated(
                node_id=definition.node_id,
                version=definition.version,
                category=definition.category.value,
                tenant_id=SYSTEM_TENANT_ID,
                version_written=version_written,
            ),
            event_bus_name,
        )

    # 11b. And one per preset this seed changed — see _publish_preset_events for
    # why counts alone were not enough.
    if preset_counts:
        _publish_preset_events(preset_counts, definition.node_id, event_bus_name)

    return ("created" if existing is None else "updated", presets_seeded)


def _publish_preset_events(
    preset_counts: dict[str, Any], node_id: str, event_bus_name: str
) -> None:
    """Emit one event per preset this seed actually changed.

    The seeder wrote system presets and told nobody. Every other write path emits —
    the API's create/update/publish/deprecate/delete all do — so a consumer built on
    ``NodePresetCreated`` saw tenant activity and was blind to the entire shipped
    catalog, which is the majority of presets in any deployment. "Presets exist that
    no event ever announced" is the kind of gap that only shows up once something is
    built on the stream.

    Seeded presets emit ``NodePresetCreated``; a metadata refresh emits
    ``NodePresetUpdated``, because that is what it is — the immutable body was
    already correct and only the pointer's display fields moved. Unchanged presets
    emit nothing.

    ``tenant_id`` is ``SYSTEM``, never a real tenant. These are ``system``-origin
    presets stored in the shared partition and visible to every tenant; there is no
    request context here and no tenant to attribute them to, so naming one would be
    a lie a consumer could filter on. An EMPTY value was the earlier answer, but
    ``tenant_id`` is a required envelope field and the audit worker dead-letters an
    event without one — every deploy lost the whole seed from the audit trail.
    ``SYSTEM`` is the reserved, shipped-provenance partition, so it states the fact
    instead of omitting it. ``origin`` still identifies them too.
    """
    for preset_id in preset_counts.get("seeded_ids", ()):
        _publish_event_safe(
            NodePresetCreated(
                preset_id=preset_id,
                node_id=node_id,
                origin="system",
                name=preset_id,
                tenant_id=SYSTEM_TENANT_ID,
            ),
            event_bus_name,
        )
    for preset_id in preset_counts.get("refreshed_ids", ()):
        _publish_event_safe(
            NodePresetUpdated(
                preset_id=preset_id,
                node_id=node_id,
                origin="system",
                tenant_id=SYSTEM_TENANT_ID,
            ),
            event_bus_name,
        )


def _publish_event_safe(event, event_bus_name: str) -> None:
    """Publish a domain event, logging but not raising on failure.

    ``publish_event`` is deliberately best-effort: it returns ``None`` when the bus
    name is unset AND swallows every publish exception internally. Both of those
    are the right call for a write path that must not fail because telemetry did —
    but they mean a `try/except` here can never fire, so the previous version of
    this helper could not detect anything. The RETURN VALUE is the only signal, and
    it is now read: a suppressed event is logged with the reason, so "the seeder
    published nothing" is visible in logs instead of being indistinguishable from
    "the seeder published successfully".
    """
    try:
        from shared_utilities.events import publish_event

        event_id = publish_event(event, event_bus_name=event_bus_name)
    except Exception:
        logger.exception("Failed to publish event for %s", getattr(event, "node_id", "unknown"))
        return

    if event_id is None:
        logger.warning(
            "Domain event suppressed — no event published",
            extra={
                "detail_type": getattr(event, "detail_type", "unknown"),
                "node_id": getattr(event, "node_id", "unknown"),
                "preset_id": getattr(event, "preset_id", None),
                # The overwhelmingly likely cause, and the one worth naming: an
                # unset EVENT_BUS_NAME makes publish_event a no-op that returns
                # None without touching the network.
                "event_bus_configured": bool(event_bus_name),
            },
        )


def _sync_from_s3(bucket: str, prefix: str, dest: Path) -> Path:
    """Download all objects under ``s3://{bucket}/{prefix}`` to ``dest``.

    Preserves the relative key structure beneath ``prefix``. Skips keys
    ending in ``/`` (directory placeholders). Creates parent directories
    as needed.
    """
    if not prefix.endswith("/"):
        prefix = prefix + "/"

    dest.mkdir(parents=True, exist_ok=True)
    s3 = boto3.client("s3")
    paginator = s3.get_paginator("list_objects_v2")

    count = 0
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents") or []:
            key = obj["Key"]
            if key.endswith("/"):
                continue
            rel = key[len(prefix) :]
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            s3.download_file(bucket, key, str(target))
            count += 1

    logger.info("Synced %s objects from s3://%s/%s to %s", count, bucket, prefix, dest)
    return dest
