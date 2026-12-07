"""Incremental redeploy engine — pure ``compute_resource_diff`` logic.

Given the :class:`ResourceManifest` of a pipeline's currently-deployed
state plus the desired node graph, :func:`compute_resource_diff` returns
a :class:`ResourceDiff` describing the *minimal* set of AWS operations
the provisioner must perform. The Deploy Lambda uses that diff to:

* skip Lambdas whose code and config have not changed,
* call ``UpdateFunctionCode`` only for Lambdas whose artifact SHA
  differs,
* call ``UpdateFunctionConfiguration`` only for Lambdas whose user
  config changed,
* call ``CreateFunction`` for new nodes,
* delete Lambdas whose instance IDs no longer appear in the desired
  graph,
* replace triggers whose EventBridge pattern hashes differ, and
* skip the ``UpdateStateMachine`` call when the generated ASL hash is
  unchanged.

The module imports no AWS SDKs and performs no I/O. Hashing helpers live
here so callers share the same canonicalisation logic — diff results
must be deterministic across processes (see the property tests).

Covers:
    * Diff is computed before any AWS call.
    * Partition equality on existing / desired Lambdas.
    * Identical desired state → ``has_changes is False``.
    * Per-node config diff.
    * Pure function, deterministic.
    * Trigger pattern change routes through ``triggers_to_replace``.
    * Empty existing manifest is classified as a full provision.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from domain.models import EdgeConfig, NodeCategory, NodeConfig
from domain.resource_manifest import ResourceManifest
from domain.runtime_config import runtime_configuration

__all__ = [
    "ResourceDiff",
    "compute_config_hash",
    "compute_graph_hash",
    "compute_layers_hash",
    "compute_resource_diff",
]


# ---------------------------------------------------------------------------
# Canonicalisation helpers
# ---------------------------------------------------------------------------


def _stable_json(value: Any) -> str:
    """Return a deterministic JSON representation of ``value`` for hashing.

    Sorted keys, no whitespace, default-encoding for fallback types. Used to
    compute stable diff hashes (config, graph, ASL) that only need to be
    deterministic WITHIN a single runtime.

    NOTE: this is intentionally NOT the cross-runtime byte-exact serializer in
    ``domain.canonical_json`` (the replay-key one). It was previously also named
    ``canonical_json``, which risked a caller importing the wrong one for a
    replay-key computation and silently forking the digest. Renamed to remove
    that footgun.
    """
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _sha256_hex(payload: str) -> str:
    """Return the hex digest of SHA-256 of ``payload``."""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def compute_config_hash(configuration: dict[str, Any]) -> str:
    """Compute the ``config_hash`` for a node's user configuration.

    Two nodes with identical user configuration always hash to the same
    string regardless of key order or dict insertion order.
    """
    return _sha256_hex(_stable_json(configuration))


def compute_layers_hash(layer_arns: list[str]) -> str:
    """Compute the ``layers_hash`` for a node's resolved Lambda layer ARNs.

    Order is significant (Lambda applies layers in order), so the ARNs are
    hashed as-supplied. A change here — e.g. a node-middleware layer bump
    that republishes a new version ARN — flips the hash so the diff forces a
    full node reconcile even when the node's code and user config are
    unchanged. An empty list hashes to a stable sentinel.
    """
    return _sha256_hex(_stable_json(layer_arns))


def compute_graph_hash(nodes: list[NodeConfig], edges: list[EdgeConfig]) -> str:
    """Compute the ``graph_hash`` for a node graph (topology only).

    The hash is based on the sorted ``(instance_id, node_type)`` pairs
    and the sorted ``(source, source_handle, target, target_handle)``
    tuples — it is insensitive to the order the caller supplies nodes
    and edges in, so the hash is stable across equivalent graphs.
    """
    node_fingerprints = sorted((n.instance_id, n.node_type, n.category.value) for n in nodes)
    edge_fingerprints = sorted(
        (e.source, e.source_handle, e.target, e.target_handle, e.data_type) for e in edges
    )
    return _sha256_hex(_stable_json([node_fingerprints, edge_fingerprints]))


def _lambda_function_name(arn: str) -> str | None:
    """The function name in a Lambda ARN (qualifier dropped), else ``None``."""
    parts = (arn or "").split(":")
    if len(parts) >= 7 and parts[2] == "lambda" and parts[5] == "function":
        return parts[6]
    return None


def compute_step_settings_hash(nodes: list[NodeConfig], settings: Any = None) -> str:
    """The behavioural step settings that live outside ``configuration``.

    Per non-trigger node, sorted by ``instance_id``: its alias (it names the compiled
    state and the function), its retry policy and compute override with unset fields
    dropped, and its site; plus the pipeline's ``retry_attempts`` and ``timeout``. A
    change to any of them changes the compiled state machine or the function, so a
    deployed pipeline whose hash differs needs a deploy to apply it.
    """

    def unset_dropped(model: Any) -> dict[str, Any] | None:
        if model is None:
            return None
        data = model.model_dump(mode="json") if hasattr(model, "model_dump") else dict(model)
        return {k: v for k, v in sorted(data.items()) if v is not None} or None

    steps = [
        [n.instance_id, n.alias, unset_dropped(n.retry_policy), unset_dropped(n.compute), n.site]
        for n in sorted(nodes, key=lambda n: n.instance_id)
        if n.category != NodeCategory.TRIGGER
    ]
    pipeline = [
        getattr(settings, "retry_attempts", None),
        getattr(settings, "timeout", None),
    ]
    return _sha256_hex(_stable_json([steps, pipeline]))


# ---------------------------------------------------------------------------
# ResourceDiff
# ---------------------------------------------------------------------------


@dataclass
class ResourceDiff:
    """Computed difference between existing manifest and desired pipeline state.

    Every ``*_to_*`` collection is disjoint from the others in the same
    family:

    * Lambdas: ``to_create``, ``to_update_code``, ``to_update_config``,
      ``unchanged``, and ``to_delete`` partition the union of existing
      and desired non-trigger node instance IDs. (A single Lambda may
      appear in *both* ``to_update_code`` and ``to_update_config`` when
      both the artifact SHA and the config hash changed — they are
      categorised into independent *operation buckets*, not exclusive
      sets of Lambdas.)
    * Triggers: ``to_create``, ``to_replace``, and ``to_delete`` are
      exclusive.

    Attributes:
        lambdas_to_create: Desired nodes that do not exist yet in the
            manifest. The provisioner will issue ``CreateFunction`` for
            each. Also carries nodes whose compute tier changed (Lambda vs
            ECS task / Batch job definition); their old resource is in
            ``lambdas_to_delete``.
        lambdas_to_update_code: ``instance_id -> new s3 URI`` for
            Lambdas whose artifact SHA differs. ``UpdateFunctionCode``.
            Also carries Lambdas whose resolved layers or whose
            profile-derived memory/timeout changed: that bucket is the only
            full reconcile, and the only one that publishes a new version for
            the ASL to repoint at.
        lambdas_to_update_config: ``instance_id -> new environment
            dict`` for Lambdas whose config hash differs.
            ``UpdateFunctionConfiguration``.
        lambdas_unchanged: ``instance_id -> existing ARN`` for Lambdas
            whose artifact and config both match — no API call needed.
        lambdas_to_delete: ``instance_id -> existing ARN`` for Lambdas
            that exist in the manifest but not in the desired graph, and
            for the old-tier resource of a node re-created on a new tier.
        sfn_needs_update: ``True`` when the generated ASL hash differs
            from ``existing.sfn_definition_hash``.
        sfn_exists: ``True`` when the existing manifest has an SFN ARN
            populated (drives the ``is_full_provision`` flag).
        triggers_to_create: New trigger nodes that do not exist in the
            manifest yet.
        triggers_to_replace: Trigger nodes whose ``pattern_hash``
            changed — the provisioner deletes and recreates them.
        triggers_to_delete: ``instance_id -> existing ARN`` for triggers
            no longer desired.
        triggers_to_update: Reserved for future in-place updates (kept
            for symmetry with the task spec).
        iam_role_exists: ``True`` when the existing manifest has an IAM
            role ARN populated.
    """

    lambdas_to_create: list[NodeConfig] = field(default_factory=list)
    lambdas_to_update_code: dict[str, str] = field(default_factory=dict)
    lambdas_to_update_config: dict[str, dict[str, Any]] = field(default_factory=dict)
    lambdas_unchanged: dict[str, str] = field(default_factory=dict)
    lambdas_to_delete: dict[str, str] = field(default_factory=dict)

    sfn_needs_update: bool = False
    sfn_exists: bool = False

    triggers_to_create: list[NodeConfig] = field(default_factory=list)
    triggers_to_replace: list[NodeConfig] = field(default_factory=list)
    triggers_to_update: list[NodeConfig] = field(default_factory=list)
    triggers_to_delete: dict[str, str] = field(default_factory=dict)

    iam_role_exists: bool = False

    @property
    def has_changes(self) -> bool:
        """Return ``True`` when at least one AWS operation is required."""
        return bool(
            self.lambdas_to_create
            or self.lambdas_to_update_code
            or self.lambdas_to_update_config
            or self.lambdas_to_delete
            or self.sfn_needs_update
            or self.triggers_to_create
            or self.triggers_to_replace
            or self.triggers_to_update
            or self.triggers_to_delete
        )

    @property
    def is_full_provision(self) -> bool:
        """Return ``True`` when this is a cold-start deploy.

        A deploy is a full provision when no existing manifest exists
        (no SFN and no IAM role yet). In that case the Deploy Lambda
        walks the complete four-tier provisioning flow.
        """
        return not self.sfn_exists and not self.iam_role_exists


# ---------------------------------------------------------------------------
# compute_resource_diff
# ---------------------------------------------------------------------------


#: Execution patterns provisioned as something other than a Lambda function.
#: Every other pattern (task_token, asset_operations, ...) runs a Lambda.
_CONTAINER_TIERS: frozenset[str] = frozenset({"ecs_fargate", "aws_batch"})


def _tier_of_arn(arn: str) -> str:
    """The compute tier a manifest ARN belongs to, from its unmistakable shape."""
    if ":task-definition/" in arn:
        return "ecs_fargate"
    if ":job-definition/" in arn:
        return "aws_batch"
    return "lambda"


def _tier_of_pattern(pattern: Any) -> str:
    """The compute tier a node's execution pattern provisions."""
    value = str(getattr(pattern, "value", pattern) or "")
    return value if value in _CONTAINER_TIERS else "lambda"


#: Signature of the caller-supplied ASL hash function. The diff module is
#: pure — it does not import the SFN generator itself. Callers pass a
#: callable that, given the desired nodes, edges, and lambda_arns, returns
#: the SHA-256 hex of the canonical ASL JSON.
SfnHashFn = Callable[
    [list[NodeConfig], list[EdgeConfig], dict[str, str]],
    str,
]


#: Signature of the caller-supplied trigger-pattern hash function.
#: Returns the SHA-256 hex of the canonical JSON of the event pattern
#: (or schedule expression) for a given trigger node.
TriggerPatternHashFn = Callable[[NodeConfig], str]


#: Signature of the caller-supplied artifact-resolver. Given a node's
#: ``node_type``, returns ``(s3_uri, code_sha256)`` for the Lambda ZIP
#: to deploy. The returned ``code_sha256`` must match the hash
#: stored on the corresponding :class:`LambdaResourceEntry` when the
#: artifact is unchanged.
ArtifactResolverFn = Callable[[str], tuple[str, str]]


#: Signature of the caller-supplied environment builder. Given a node,
#: returns the Lambda environment dict that ``UpdateFunctionConfiguration``
#: should apply when the config hash changes.
LambdaEnvBuilderFn = Callable[[NodeConfig], dict[str, Any]]


#: Signature of the caller-supplied layers resolver. Given a node, returns the
#: ordered list of resolved Lambda layer ARNs (node-middleware + shared-utils +
#: Powertools) that would be attached on provision. Used to detect a
#: platform-layer bump so the diff can force a full node reconcile.
LambdaLayersResolverFn = Callable[[NodeConfig], list[str]]


#: Signature of the caller-supplied sizing resolver. Given a node, returns the
#: ``(memory_mb, timeout_s)`` the node version's ``compute`` block resolves to.
#: Used to detect a profile change so the diff can force a full node reconcile.
#: ``(memory_mb, timeout_s)`` or ``(memory_mb, timeout_s, ephemeral_storage_mb)``.
LambdaSizingResolverFn = Callable[[NodeConfig], tuple[int, ...]]


#: Signature of the caller-supplied runtime/architecture resolver. Given a node,
#: returns the ``(runtime, architecture)`` the node will be provisioned with
#: (resolved from SSM at deploy time). Used to detect a runtime/arch change that
#: does NOT change the artifact SHA — e.g. a managed-runtime version bump or a
#: manifest ``architecture`` flip — so the diff forces a full reconcile instead
#: of leaving the deployed function on the old runtime/arch. When ``None`` the
#: dimension is not compared (pre-existing behaviour).
LambdaRuntimeResolverFn = Callable[[NodeConfig], tuple[str, str]]


def compute_resource_diff(
    existing: ResourceManifest | None,
    nodes: list[NodeConfig],
    edges: list[EdgeConfig],
    *,
    artifact_resolver: ArtifactResolverFn,
    env_builder: LambdaEnvBuilderFn,
    sfn_hash: SfnHashFn,
    trigger_pattern_hash: TriggerPatternHashFn,
    layers_resolver: LambdaLayersResolverFn | None = None,
    sizing_resolver: LambdaSizingResolverFn | None = None,
    runtime_resolver: LambdaRuntimeResolverFn | None = None,
    name_resolver: Callable[[NodeConfig], str] | None = None,
) -> ResourceDiff:
    """Compute the minimum operations needed to reach the desired state.

    The function is pure: given the same inputs it always returns the
    same :class:`ResourceDiff` (a property test checks this). All AWS-specific logic is
    injected via the ``artifact_resolver``, ``env_builder``,
    ``sfn_hash``, and ``trigger_pattern_hash`` callables so the module
    remains free of AWS SDK imports.

    Args:
        existing: The currently-deployed :class:`ResourceManifest`, or
            ``None`` when the pipeline has never been deployed
            successfully.
        nodes: Desired list of :class:`NodeConfig` for the pipeline.
        edges: Desired list of :class:`EdgeConfig` for the pipeline.
        artifact_resolver: Callable returning
            ``(s3_uri, code_sha256)`` for a given node type.
        env_builder: Callable returning the Lambda environment dict for
            a given node; used to populate
            ``lambdas_to_update_config`` values.
        sfn_hash: Callable returning the SHA-256 hex of the generated
            ASL JSON for the desired graph.
        trigger_pattern_hash: Callable returning the SHA-256 hex of the
            canonical event pattern / schedule expression for a trigger
            node.
        layers_resolver: Callable returning the ordered resolved layer ARNs
            for a node. When ``None`` the layer dimension is not compared.
        sizing_resolver: Callable returning ``(memory_mb, timeout_s)`` for a
            node, as resolved from its version's ``compute`` block. When
            ``None`` the sizing dimension is not compared, which is the
            pre-existing behaviour: ``memory_size`` and ``timeout`` were
            written to every manifest entry and read back nowhere, so
            re-profiling a node was invisible to the diff and silently never
            applied.
        name_resolver: Callable returning the function name a node's Lambda
            should have. A recorded Lambda ARN whose name differs (the step's
            alias was renamed) is replaced: created under the new name, the
            old one deleted. ``None`` skips the check.

    Returns:
        A fully-populated :class:`ResourceDiff`.

    Raises:
        ValueError: If ``nodes`` is empty.
    """
    if not nodes:
        raise ValueError("nodes must be a non-empty list")

    diff = ResourceDiff()

    # Split desired nodes by category up-front.
    desired_triggers: list[NodeConfig] = [n for n in nodes if n.category == NodeCategory.TRIGGER]
    desired_lambdas: list[NodeConfig] = [n for n in nodes if n.category != NodeCategory.TRIGGER]
    desired_lambda_ids: set[str] = {n.instance_id for n in desired_lambdas}
    desired_trigger_ids: set[str] = {n.instance_id for n in desired_triggers}

    # Cold-start path: no existing manifest means every desired node is
    # new and every trigger is new. SFN still needs provisioning.
    # Note: empty or defaulted (all-zero) manifest is treated as a cold
    # start — ``is_full_provision`` keys off sfn/iam role
    # presence rather than the manifest object identity.
    if existing is None or not existing.has_resources:
        diff.sfn_exists = False
        diff.iam_role_exists = False
        diff.sfn_needs_update = True
        diff.lambdas_to_create = list(desired_lambdas)
        diff.triggers_to_create = list(desired_triggers)
        return diff

    diff.sfn_exists = bool(existing.sfn_arn)
    diff.iam_role_exists = bool(existing.iam_role_arn)

    # ------------------------------------------------------------------
    # Lambda diff
    # ------------------------------------------------------------------
    existing_lambda_ids: set[str] = set(existing.lambdas.keys())

    # Deletes: tracked in existing but not desired.
    for instance_id in existing_lambda_ids - desired_lambda_ids:
        diff.lambdas_to_delete[instance_id] = existing.lambdas[instance_id].arn

    # Creates / updates / unchanged.
    for node in desired_lambdas:
        if node.instance_id not in existing_lambda_ids:
            diff.lambdas_to_create.append(node)
            continue

        existing_entry = existing.lambdas[node.instance_id]

        # Tier drift: the node's compute tier no longer matches what the
        # manifest holds — a Lambda function vs an ECS task definition or a
        # Batch job definition (e.g. the pinned version sits on another tier,
        # or an earlier deploy bound it to the wrong one). None of the update
        # buckets can cross a tier, and with the same image digest and config
        # the node would otherwise be "unchanged": the ASL would then invoke a
        # task-definition ARN as a Lambda (or the reverse). Replace it instead:
        # create on the desired tier, then delete the old resource.
        if existing_entry.arn and _tier_of_arn(existing_entry.arn) != _tier_of_pattern(
            node.execution_pattern
        ):
            diff.lambdas_to_create.append(node)
            diff.lambdas_to_delete[node.instance_id] = existing_entry.arn
            continue

        # Site drift: a step moved to another site is a new resource
        # there. An empty recorded site is unknown, not a move.
        if existing_entry.site and existing_entry.site != (node.site or "home"):
            diff.lambdas_to_create.append(node)
            diff.lambdas_to_delete[node.instance_id] = existing_entry.arn
            continue

        # Name drift: a renamed step's function is named after its old alias. Left in
        # place it would be kept until an unrelated change created a second one.
        recorded_name = _lambda_function_name(existing_entry.arn)
        if name_resolver is not None and recorded_name and recorded_name != name_resolver(node):
            diff.lambdas_to_create.append(node)
            diff.lambdas_to_delete[node.instance_id] = existing_entry.arn
            continue

        _s3_uri, new_code_sha = artifact_resolver(node.node_type)
        new_config_hash = compute_config_hash(runtime_configuration(node.configuration))

        code_changed = existing_entry.code_sha256 != new_code_sha
        config_changed = existing_entry.config_hash != new_config_hash

        # Layer drift: a platform layer bump (e.g. a node-middleware SDK
        # republish) changes the resolved ARNs even though code/config are
        # byte-identical. Route such nodes through the code-update bucket
        # because only that path performs a FULL reconcile (code + runtime +
        # layers + env); the config bucket pushes env vars alone and would
        # never re-attach the new layer. A manifest written before this field
        # existed carries an empty layers_hash — treat that as "unknown" and
        # reconcile once so the current layers are recorded going forward.
        layers_changed = False
        if layers_resolver is not None:
            new_layers_hash = compute_layers_hash(layers_resolver(node))
            layers_changed = existing_entry.layers_hash != new_layers_hash

        # Sizing drift: the node version's ``compute`` block now resolves to a
        # different memory/timeout than the manifest recorded. Routed through the
        # code-update bucket for the SAME reason as a layer bump, and the reason is
        # not tidiness:
        #
        # 1. Only that bucket calls `create_node_lambda`, which is the FULL
        #    reconcile — it is the only path that passes memory_mb / timeout_s /
        #    ephemeral_storage_mb at all. The config bucket pushes env vars alone.
        # 2. A published Lambda version is an immutable snapshot of code AND
        #    configuration, memory and timeout included, and the ASL pins the
        #    QUALIFIED ARN. Resizing $LATEST without publishing would leave the
        #    state machine invoking the old version at the old memory forever —
        #    the deploy would report success and change nothing observable. Only
        #    `create_node_lambda` publishes a new version, and only the
        #    code-update bucket's PLACEHOLDER ARN dirties the ASL hash so
        #    UpdateStateMachine actually repoints at it.
        #
        # This is the third instance of that same trap (see the container-image
        # note below, and `layers_changed` above).
        sizing_changed = False
        if sizing_resolver is not None:
            resolved = tuple(sizing_resolver(node))
            sizing_changed = (existing_entry.memory_size, existing_entry.timeout) != resolved[:2]
            # Ephemeral storage: compared only once recorded (0 is "unknown"), so a
            # manifest written before the field does not rebuild every step.
            if len(resolved) > 2 and existing_entry.ephemeral_storage:
                sizing_changed = sizing_changed or existing_entry.ephemeral_storage != resolved[2]

        # Runtime / architecture drift: a node's provisioned runtime or CPU
        # architecture changed without its artifact SHA changing — e.g. a
        # managed-runtime version bump (python3.12 → python3.13), a language
        # migration that reuses a digest, or a manifest `architecture` flip.
        # Routed through the code-update bucket for the SAME reason as layers/
        # sizing: only `create_node_lambda` re-sends Runtime/Architectures and
        # publishes a new version the ASL repoints at. An empty recorded value
        # is "unknown" (manifest predates the field) — reconcile once to record
        # it, but ONLY when the resolver reports a concrete difference, so a
        # first upgrade doesn't needlessly rebuild every unchanged node.
        runtime_changed = False
        if runtime_resolver is not None:
            desired_runtime, desired_arch = runtime_resolver(node)
            # arm64 is the historical default; treat an empty recorded arch as
            # arm64 so pre-field manifests don't spuriously diff to arm64 nodes.
            recorded_arch = existing_entry.architecture or "arm64"
            desired_arch_norm = desired_arch or "arm64"
            runtime_changed = (
                bool(desired_runtime)
                and bool(existing_entry.runtime)
                and existing_entry.runtime != desired_runtime
            ) or (recorded_arch != desired_arch_norm)

        if code_changed or layers_changed or sizing_changed or runtime_changed:
            diff.lambdas_to_update_code[node.instance_id] = _s3_uri
        if config_changed:
            diff.lambdas_to_update_config[node.instance_id] = env_builder(node)
        if not (
            code_changed or config_changed or layers_changed or sizing_changed or runtime_changed
        ):
            diff.lambdas_unchanged[node.instance_id] = existing_entry.arn

    # ------------------------------------------------------------------
    # SFN diff — hash-compare canonical ASL.
    # ------------------------------------------------------------------
    # Build a symbol-table of desired Lambda ARNs for the hash function.
    # Unchanged Lambdas keep their existing ARN; new Lambdas use a stable
    # placeholder token derived from their instance_id so the ASL hash
    # depends only on *topology* and *config*, not on ARNs that will only
    # exist after provisioning. The placeholder is deterministic so the
    # property-test determinism invariant holds.
    #
    # Keyed by ALIAS, because that is what the generator looks a node's ARN up
    # by (`lambda_arns.get(node.alias)`) — the same shape `provision_lambdas_
    # parallel` returns. Keyed by instance_id, every lookup missed: an ordinary
    # Task silently fell back to the generator's default ARN, so the "has the
    # ASL changed" question was answered against an ASL in which no node had its
    # real Lambda; and a `map-items` node, which refuses to compile a processor
    # with no ARN rather than defaulting, raised ASL_MAP_PROCESSOR. That aborted
    # the deploy worker mid-lock, so every redeploy of a pipeline containing a
    # Map — which is every person/face pipeline — left the pipeline pinned in
    # `provisioning` until the stale detector reaped it 20 minutes later.
    desired_lambda_arns: dict[str, str] = {}
    for node in desired_lambdas:
        if node.instance_id in diff.lambdas_unchanged:
            arn = diff.lambdas_unchanged[node.instance_id]
        elif node.instance_id in diff.lambdas_to_update_code:
            # A code change means `create_node_lambda` will PUBLISH A NEW VERSION
            # and the ASL will reference a new qualified ARN. Hashing this node
            # with its old qualified ARN predicts a definition that provisioning
            # is guaranteed not to produce — and when the code change is the ONLY
            # change, the prediction comes out byte-identical to the stored hash,
            # `sfn_needs_update` is False, UpdateStateMachine is skipped, and the
            # state machine keeps invoking the OLD immutable version forever.
            #
            # That is not a hypothetical: rebuilding a container node's image
            # changes nothing but `code_sha256`, so every container-only fix hit
            # exactly this path. A node published version 2 with the corrected
            # image while the deployed ASL still pointed at `:1`, and the deploy
            # reported success. The same placeholder the create path uses makes a
            # republish always dirty the hash.
            arn = f"PLACEHOLDER#{node.instance_id}"
        elif node.instance_id in existing.lambdas:
            arn = existing.lambdas[node.instance_id].arn
        else:
            arn = f"PLACEHOLDER#{node.instance_id}"
        desired_lambda_arns[node.alias] = arn

    new_sfn_hash = sfn_hash(desired_lambdas, edges, desired_lambda_arns)
    diff.sfn_needs_update = new_sfn_hash != existing.sfn_definition_hash

    # ------------------------------------------------------------------
    # Trigger diff
    # ------------------------------------------------------------------
    existing_trigger_ids: set[str] = set(existing.triggers.keys())

    for trigger_node in desired_triggers:
        if trigger_node.instance_id not in existing_trigger_ids:
            diff.triggers_to_create.append(trigger_node)
            continue
        new_pattern_hash = trigger_pattern_hash(trigger_node)
        existing_pattern_hash = existing.triggers[trigger_node.instance_id].pattern_hash
        if new_pattern_hash != existing_pattern_hash:
            diff.triggers_to_replace.append(trigger_node)

    for instance_id in existing_trigger_ids - desired_trigger_ids:
        diff.triggers_to_delete[instance_id] = existing.triggers[instance_id].arn

    return diff
