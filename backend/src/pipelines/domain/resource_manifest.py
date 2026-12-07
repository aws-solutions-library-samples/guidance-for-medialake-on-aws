"""ResourceManifest — persistent record of every AWS resource a pipeline owns.

The Deploy Lambda writes a :class:`ResourceManifest` at the end of a
successful deployment. It captures the ARN of every provisioned resource
plus the content hashes the :func:`compute_resource_diff` function uses
to decide what must change on the next redeploy:

* ``code_sha256`` — SHA-256 of the Lambda ZIP referenced by each per-node
  Lambda's S3 artifact key. When the build pipeline publishes a new ZIP,
  this hash changes and the diff picks the Lambda up for an
  ``UpdateFunctionCode`` call.
* ``config_hash`` — SHA-256 of the canonical JSON of the node's user
  configuration. When the author edits a node, this hash changes and the
  diff emits an ``UpdateFunctionConfiguration`` call.
* ``pattern_hash`` — SHA-256 of the canonical JSON of each trigger's
  EventBridge pattern or Scheduler expression. When the pattern changes
  the trigger is queued for replace (delete + recreate).
* ``graph_hash`` — SHA-256 of the sorted node instance IDs + edges.
  Diverges when topology changes even if individual configs do not.
* ``sfn_definition_hash`` — SHA-256 of the generated ASL JSON. Drives
  the ``sfn_needs_update`` flag.

The manifest is stored on the pipeline row in DynamoDB under the
``resourceManifest`` attribute as a JSON string (see
``repositories._pipeline_to_item``). The :meth:`ResourceManifest.to_dict`
and :meth:`ResourceManifest.from_dict` methods provide the serialisation
boundary so callers never hand DynamoDB the Python dataclass directly.

This module is pure domain logic: it imports no AWS SDKs and performs no
I/O.

Covers:
    * ``code_sha256`` and ``config_hash`` are the inputs
      that ``compute_resource_diff`` compares against the desired state.
    * A successful deploy produces a manifest whose
      entries represent every AWS resource created during the deployment.
    * The manifest is persisted on the pipeline row and survives
      invocation boundaries.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

__all__ = [
    "LambdaResourceEntry",
    "ResourceManifest",
    "TriggerResourceEntry",
]


@dataclass
class LambdaResourceEntry:
    """Metadata for a per-node Lambda function owned by a pipeline.

    Attributes:
        arn: Full AWS Lambda function ARN.
        node_instance_id: Opaque instance ID drawn from the pipeline graph
            (stable across redeploys).
        node_type: Kebab-case node type (e.g. ``"image-generation"``).
        version: Semantic version string from the node manifest
            (e.g. ``"2.0.0"``).
        code_sha256: SHA-256 of the Lambda ZIP at deploy time. Used by
            :func:`compute_resource_diff` to detect new builds.
        config_hash: SHA-256 of the canonical JSON of the node's user
            configuration. Drives ``UpdateFunctionConfiguration`` calls.
        layers_hash: SHA-256 of the ordered resolved Lambda layer ARNs
            attached at deploy time (node-middleware + shared-utilities +
            Powertools). Drives a full node reconcile when a platform layer
            is republished (e.g. a node-middleware SDK bump) even though the
            node's code and user config are byte-identical. Empty string for
            manifests written before this field existed — treated as "unknown"
            so the next redeploy re-attaches the current layers exactly once.
        memory_size: Lambda memory size in megabytes.
        timeout: Lambda timeout in seconds.
        runtime: Lambda runtime identifier at deploy time (e.g. ``python3.13``,
            ``provided.al2023``, ``java21``). Drives a full node reconcile when
            a node's runtime changes without its artifact SHA changing (e.g. a
            managed-runtime version bump, or a language migration that reuses a
            digest). Empty string for manifests written before this field
            existed — treated as "unknown" so the next redeploy records it.
        architecture: CPU architecture at deploy time (``arm64`` / ``x86_64``).
            Same rationale as ``runtime``: an arch flip with an unchanged SHA
            (rare, but reachable via the manifest ``architecture`` field) would
            otherwise be invisible to the diff and never applied.
    """

    arn: str
    node_instance_id: str
    node_type: str
    version: str
    code_sha256: str
    config_hash: str
    layers_hash: str = ""
    memory_size: int = 1024
    timeout: int = 300
    runtime: str = ""
    architecture: str = ""
    #: Where the step runs. Every step runs at ``home`` this release;
    #: ``""`` on an entry written before the field existed means "unknown".
    site: str = ""
    #: Lambda ephemeral storage in MB; ``0`` on an entry written before the field.
    ephemeral_storage: int = 0

    def to_dict(self) -> dict[str, Any]:
        """Return a plain ``dict`` suitable for JSON / DynamoDB storage."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LambdaResourceEntry:
        """Reconstruct a :class:`LambdaResourceEntry` from its ``to_dict`` output.

        Unknown fields are ignored so round-trips stay forward-compatible
        when the manifest schema grows over time.
        """
        return cls(
            arn=data["arn"],
            node_instance_id=data["node_instance_id"],
            node_type=data["node_type"],
            version=data["version"],
            code_sha256=data["code_sha256"],
            config_hash=data["config_hash"],
            layers_hash=data.get("layers_hash", ""),
            memory_size=int(data.get("memory_size", 1024)),
            timeout=int(data.get("timeout", 300)),
            runtime=data.get("runtime", ""),
            architecture=data.get("architecture", ""),
            site=data.get("site", ""),
            ephemeral_storage=int(data.get("ephemeral_storage", 0)),
        )


@dataclass
class TriggerResourceEntry:
    """Metadata for a provisioned trigger (EventBridge rule or Scheduler schedule).

    Attributes:
        node_instance_id: Opaque instance ID of the trigger node.
        trigger_type: ``"eventbridge"`` for event-pattern rules, or
            ``"scheduler"`` for EventBridge Scheduler schedules.
        arn: ARN of the rule or schedule. For a trigger that compiles to several
            rules (``asset-conditions-trigger``: one per condition) this is the
            FIRST rule's ARN, kept so readers written before ``rule_arns`` existed
            still see something; ``rule_arns`` is authoritative.
        rule_arns: Every EventBridge rule ARN this trigger owns. Teardown iterates
            this (falling back to ``arn`` for manifests written before it existed)
            so a multi-rule trigger cannot leave its second and later rules live
            on the bus after undeploy.
        pattern_hash: SHA-256 of the canonical JSON of the event pattern
            or schedule expression. A change here means the trigger must
            be replaced (delete + recreate) rather than updated in place.
    """

    node_instance_id: str
    trigger_type: str
    arn: str
    pattern_hash: str
    rule_arns: list[str] = field(default_factory=list)

    def all_rule_arns(self) -> list[str]:
        """``rule_arns`` when recorded, else the legacy single ``arn``."""
        if self.rule_arns:
            return list(self.rule_arns)
        return [self.arn] if self.arn else []

    def to_dict(self) -> dict[str, Any]:
        """Return a plain ``dict`` suitable for JSON / DynamoDB storage."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TriggerResourceEntry:
        """Reconstruct a :class:`TriggerResourceEntry` from its ``to_dict`` output."""
        return cls(
            node_instance_id=data["node_instance_id"],
            trigger_type=data["trigger_type"],
            arn=data["arn"],
            pattern_hash=data["pattern_hash"],
            rule_arns=list(data.get("rule_arns") or []),
        )


@dataclass
class ResourceManifest:
    """Complete record of every AWS resource owned by a pipeline.

    The manifest is the single source of truth for incremental redeploys:
    :func:`compute_resource_diff` diffs it against the desired state and
    returns a :class:`ResourceDiff` containing the minimal operations the
    provisioner must execute.

    Attributes:
        iam_role_arn: Pipeline execution role ARN (empty string when the
            pipeline has no provisioned role yet).
        iam_role_id: Stable IAM RoleId (``AROA…``) of the execution role at
            deploy time. Lambda's env-var KMS grant on the managed
            ``aws/lambda`` key is minted per-function against this RoleId and
            re-minted only on ``create_function``. If the role is later deleted
            and recreated (same name, new RoleId — e.g. undeploy→deploy), the
            grant is orphaned and update-only redeploys leave node Lambdas
            unable to decrypt their env vars. The deploy worker compares this
            against the live RoleId to detect the change and force-recreate the
            node Lambdas so the grant is re-minted. Empty string for
            manifests written before this field existed.
        sfn_arn: Step Functions state machine ARN.
        sfn_definition_hash: SHA-256 of the canonical ASL JSON. Drives
            ``sfn_needs_update`` in the diff.
        sfn_log_group: Name of the per-pipeline vended CloudWatch log group
            receiving the state machine's execution history. Persisted so
            undeploy can delete the group (and with it its subscription filter)
            and deregister it from the runtime-resource registry. Empty when
            execution logging is switched off or the group could not be created
            — which must be read as "no logging was configured", not as
            "logging is configured but produced nothing".
        lambdas: Mapping ``instance_id -> LambdaResourceEntry`` for every
            non-trigger node in the pipeline.
        sqs_queue_arn: Per-pipeline SQS trigger queue ARN.
        sqs_dlq_arn: Matching dead-letter queue ARN.
        trigger_lambda_arn: Shared trigger-worker Lambda ARN (the tiny
            Lambda that pulls from the SQS queue and starts the SFN).
        trigger_role_arn: The trigger Lambda's OWN execution role.
            Distinct from ``iam_role_arn`` (the node role) so the trigger's
            DynamoDB bookkeeping grants are never handed to node Lambdas.
            Persisted so undeploy deletes it. Empty for manifests written
            before this field existed — those pipelines' trigger Lambdas still
            run as the node role until redeployed.
        esm_uuid: UUID of the SQS-to-trigger-Lambda event source mapping.
            Persisted so undeploy/teardown can deregister the mapping.
            Empty string for manifests written before this field existed.
        fifo_queue_arn / fifo_dlq_arn / fifo_esm_uuid: The ordered stage of a
            pipeline with an ``ordered`` trigger (live-source): the FIFO trigger queue, its FIFO dead-letter queue and the
            gate's event source mapping. Empty for every other pipeline.
        triggers: Mapping ``instance_id -> TriggerResourceEntry`` for
            every trigger node in the pipeline.
        graph_hash: SHA-256 of the sorted ``(nodes, edges)`` payload.
            Used to detect structural changes even when individual node
            configs are byte-identical.
        deployed_at: ISO-8601 timestamp of the deployment that produced
            this manifest.
        deployed_by: User ID (or service principal) that triggered the
            deployment.
        pipeline_version: Monotonically-increasing pipeline version at
            the time of deployment.
        state_epoch / state_partitions: The deployed ``settings.state`` epoch and
            shard count, i.e. the state grant on the pipeline role (pipeline state). ``0`` when the deployed version keeps no state, so the
            role holds no state grant. Read by validation (an epoch may only rise;
            ``partitions`` changes only with it), by the post-deploy sweep (the
            previous epoch's namespace) and by the test path, which refuses a draft
            with state on a deployed role that lacks the matching grant.
        state_hash: SHA-256 of the deployed ``settings.state`` (canonical JSON),
            empty when none. A settings-only change (a group key, single flight)
            reaches the trigger Lambda's environment and the role, not the ASL, so
            a redeploy is a no-op only when this matches too.
    """

    iam_role_arn: str = ""
    iam_role_id: str = ""
    sfn_arn: str = ""
    sfn_version_arn: str = ""
    sfn_alias_arn: str = ""
    sfn_definition_hash: str = ""
    sfn_log_group: str = ""
    lambdas: dict[str, LambdaResourceEntry] = field(default_factory=dict)
    sqs_queue_arn: str = ""
    sqs_dlq_arn: str = ""
    #: Per-pipeline step-failure DLQ (class-routed terminal step failures).
    #: Self-contained: created at deploy, torn down on undeploy. The
    #: execution_event_processor resolves this URL to enqueue failed steps.
    step_dlq_arn: str = ""
    step_dlq_url: str = ""
    trigger_lambda_arn: str = ""
    trigger_role_arn: str = ""
    esm_uuid: str = ""
    fifo_queue_arn: str = ""
    fifo_dlq_arn: str = ""
    fifo_esm_uuid: str = ""
    triggers: dict[str, TriggerResourceEntry] = field(default_factory=dict)
    graph_hash: str = ""
    #: :func:`domain.incremental.compute_step_settings_hash` of the deployed steps;
    #: ``""`` on a manifest written before the field existed means "unknown".
    step_settings_hash: str = ""
    deployed_at: str = ""
    deployed_by: str = ""
    pipeline_version: int = 0
    state_epoch: int = 0
    state_partitions: int = 0
    state_hash: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize the manifest to a plain ``dict``.

        Nested entries (``lambdas``, ``triggers``) are recursively
        converted via their own ``to_dict`` methods so the result is
        safely JSON-encodable and therefore safe to store as a
        DynamoDB ``String`` attribute.
        """
        return {
            "iam_role_arn": self.iam_role_arn,
            "iam_role_id": self.iam_role_id,
            "sfn_arn": self.sfn_arn,
            "sfn_version_arn": self.sfn_version_arn,
            "sfn_alias_arn": self.sfn_alias_arn,
            "sfn_definition_hash": self.sfn_definition_hash,
            "sfn_log_group": self.sfn_log_group,
            "lambdas": {k: v.to_dict() for k, v in self.lambdas.items()},
            "sqs_queue_arn": self.sqs_queue_arn,
            "sqs_dlq_arn": self.sqs_dlq_arn,
            "step_dlq_arn": self.step_dlq_arn,
            "step_dlq_url": self.step_dlq_url,
            "trigger_lambda_arn": self.trigger_lambda_arn,
            "trigger_role_arn": self.trigger_role_arn,
            "esm_uuid": self.esm_uuid,
            "fifo_queue_arn": self.fifo_queue_arn,
            "fifo_dlq_arn": self.fifo_dlq_arn,
            "fifo_esm_uuid": self.fifo_esm_uuid,
            "triggers": {k: v.to_dict() for k, v in self.triggers.items()},
            "graph_hash": self.graph_hash,
            "step_settings_hash": self.step_settings_hash,
            "deployed_at": self.deployed_at,
            "deployed_by": self.deployed_by,
            "pipeline_version": self.pipeline_version,
            "state_epoch": self.state_epoch,
            "state_partitions": self.state_partitions,
            "state_hash": self.state_hash,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ResourceManifest:
        """Reconstruct a :class:`ResourceManifest` from its ``to_dict`` output.

        Missing top-level fields fall back to the defaults so manifests
        written by older versions of the Deploy Lambda remain readable.
        """
        raw_lambdas = data.get("lambdas", {}) or {}
        raw_triggers = data.get("triggers", {}) or {}

        return cls(
            iam_role_arn=data.get("iam_role_arn", ""),
            iam_role_id=data.get("iam_role_id", ""),
            sfn_arn=data.get("sfn_arn", ""),
            sfn_version_arn=data.get("sfn_version_arn", ""),
            sfn_alias_arn=data.get("sfn_alias_arn", ""),
            sfn_definition_hash=data.get("sfn_definition_hash", ""),
            sfn_log_group=data.get("sfn_log_group", ""),
            lambdas={k: LambdaResourceEntry.from_dict(v) for k, v in raw_lambdas.items()},
            sqs_queue_arn=data.get("sqs_queue_arn", ""),
            sqs_dlq_arn=data.get("sqs_dlq_arn", ""),
            step_dlq_arn=data.get("step_dlq_arn", ""),
            step_dlq_url=data.get("step_dlq_url", ""),
            trigger_lambda_arn=data.get("trigger_lambda_arn", ""),
            trigger_role_arn=data.get("trigger_role_arn", ""),
            esm_uuid=data.get("esm_uuid", ""),
            fifo_queue_arn=data.get("fifo_queue_arn", ""),
            fifo_dlq_arn=data.get("fifo_dlq_arn", ""),
            fifo_esm_uuid=data.get("fifo_esm_uuid", ""),
            triggers={k: TriggerResourceEntry.from_dict(v) for k, v in raw_triggers.items()},
            graph_hash=data.get("graph_hash", ""),
            step_settings_hash=data.get("step_settings_hash", ""),
            deployed_at=data.get("deployed_at", ""),
            deployed_by=data.get("deployed_by", ""),
            pipeline_version=int(data.get("pipeline_version", 0)),
            state_epoch=int(data.get("state_epoch", 0) or 0),
            state_partitions=int(data.get("state_partitions", 0) or 0),
            state_hash=str(data.get("state_hash", "") or ""),
        )

    @property
    def deployed_state(self) -> tuple[int, int]:
        """``(epoch, partitions)`` of the deployed state grant; ``(0, 0)`` = none."""
        return self.state_epoch, self.state_partitions

    @property
    def has_resources(self) -> bool:
        """Return ``True`` when the manifest represents any deployed resource."""
        return bool(
            self.iam_role_arn or self.sfn_arn or self.lambdas or self.triggers or self.sqs_queue_arn
        )
