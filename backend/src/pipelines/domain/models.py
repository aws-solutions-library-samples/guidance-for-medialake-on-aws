"""Pipeline domain models — pure Python, no AWS imports."""

from __future__ import annotations

import json
from enum import StrEnum
from typing import Any

from domain.produced_ref import ProducedAssetRef
from pydantic import Field

from shared_utilities.models import InternalModel


class DeploymentStatus(StrEnum):
    """Pipeline deployment lifecycle stages."""

    DRAFT = "draft"
    INITIALIZING = "initializing"
    VALIDATING = "validating"
    PROVISIONING = "provisioning"
    CREATING_RESOURCES = "creating_resources"
    PROCESSING_NODES = "processing_nodes"
    BUILDING_ASL = "building_asl"
    CREATING_STATE_MACHINE = "creating_state_machine"
    CREATING_EVENT_RULES = "creating_event_rules"
    FINALIZING = "finalizing"
    DEPLOYED = "deployed"
    FAILED = "failed"
    DELETING = "deleting"
    DELETED = "deleted"
    PAUSED = "paused"


class ExecutionStatus(StrEnum):
    """Pipeline execution statuses."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    ABORTED = "aborted"
    CACHED = "cached"


class NodeStatus(StrEnum):
    """Canonical node/step-level status vocabulary.

    The single source of truth every producer normalizes to at its boundary
    (via :func:`normalize_node_status`) so list, detail, canvas, and realtime
    surfaces never diverge or wait forever on an unrecognized value.

    Execution-level status uses the subset without ``PENDING``/``SKIPPED``/
    ``REUSED`` (see :class:`ExecutionStatus`); ``REUSED`` is a first-class
    node status that renders read-only.
    """

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    TIMED_OUT = "timed_out"
    ABORTED = "aborted"
    REUSED = "reused"


# Normative status mapping applied at every producer boundary. Keys are
# upper-cased before lookup so SFN/legacy/WS dialects all resolve. Step Functions
# CloudWatch-Logs events use Task*/Map*/etc. state-type prefixes; the execution
# lifecycle uses Execution*; the legacy code + WS used bare UPPERCASE tokens.
_NODE_STATUS_ALIASES: dict[str, NodeStatus] = {
    # canonical (idempotent)
    "PENDING": NodeStatus.PENDING,
    "RUNNING": NodeStatus.RUNNING,
    "SUCCEEDED": NodeStatus.SUCCEEDED,
    "FAILED": NodeStatus.FAILED,
    "SKIPPED": NodeStatus.SKIPPED,
    "TIMED_OUT": NodeStatus.TIMED_OUT,
    "ABORTED": NodeStatus.ABORTED,
    "REUSED": NodeStatus.REUSED,
    # SFN state-transition event names (CloudWatch Logs / history)
    "TASKSTATEENTERED": NodeStatus.RUNNING,
    "TASKSCHEDULED": NodeStatus.RUNNING,
    "TASKSTARTED": NodeStatus.RUNNING,
    "TASKSUCCEEDED": NodeStatus.SUCCEEDED,
    "TASKSTATEEXITED": NodeStatus.SUCCEEDED,
    "TASKFAILED": NodeStatus.FAILED,
    "TASKTIMEDOUT": NodeStatus.TIMED_OUT,
    "TASKABORTED": NodeStatus.ABORTED,
    # SFN execution-level lifecycle
    "EXECUTIONSTARTED": NodeStatus.RUNNING,
    "EXECUTIONSUCCEEDED": NodeStatus.SUCCEEDED,
    "EXECUTIONFAILED": NodeStatus.FAILED,
    "EXECUTIONTIMEDOUT": NodeStatus.TIMED_OUT,
    "EXECUTIONABORTED": NodeStatus.ABORTED,
    # legacy / WebSocket dialect
    "COMPLETED": NodeStatus.SUCCEEDED,
    "COMPLETE": NodeStatus.SUCCEEDED,
    "SUCCESS": NodeStatus.SUCCEEDED,
    "ERROR": NodeStatus.FAILED,
    "CANCELLED": NodeStatus.ABORTED,
    "CANCELED": NodeStatus.ABORTED,
    "CACHED": NodeStatus.REUSED,
    "NOT_STARTED": NodeStatus.PENDING,
    "WAITING": NodeStatus.PENDING,
}


# Lifecycle rank for the advance guard: a write advances a step row only
# when its epoch is newer, or (same epoch) its lifecycle rank is strictly higher.
# pending(0) < running(1) < terminal(2). Prevents a stale/out-of-order event
# from regressing a newer state; a new epoch (Resume redrive) resets the guard.
_LIFECYCLE_RANK: dict[NodeStatus, int] = {
    NodeStatus.PENDING: 0,
    NodeStatus.RUNNING: 1,
    NodeStatus.SUCCEEDED: 2,
    NodeStatus.FAILED: 2,
    NodeStatus.SKIPPED: 2,
    NodeStatus.TIMED_OUT: 2,
    NodeStatus.ABORTED: 2,
    NodeStatus.REUSED: 2,
}


def lifecycle_rank(status: NodeStatus) -> int:
    """Return the advance-guard rank for a node status (pending<running<terminal)."""
    return _LIFECYCLE_RANK[status]


def should_advance_lifecycle(
    current_epoch: int | None,
    current_status: NodeStatus | None,
    incoming_epoch: int,
    incoming_status: NodeStatus,
) -> bool:
    """Advance guard for step-lifecycle writes.

    Advance only when the incoming write is strictly newer:
    ``incoming.epoch > current.epoch`` OR (equal epoch AND strictly-higher
    lifecycle rank). A row with no current state (fresh) always advances.

    A newer epoch wins even from a lower rank — that is what lets a Resume
    redrive reset a terminal step back to ``running``.
    """
    if current_epoch is None or current_status is None:
        return True
    if incoming_epoch != current_epoch:
        return incoming_epoch > current_epoch
    return lifecycle_rank(incoming_status) > lifecycle_rank(current_status)


# Keys whose values are masked out of a persisted trigger input: secrets
# and credentials must never land in observable step/execution I/O.
_SECRET_KEY_TOKENS = (
    "secret",
    "password",
    "passwd",
    "token",
    "credential",
    "api_key",
    "apikey",
    "access_key",
    "private_key",
    "authorization",
)

_MASK = "***"


def mask_secrets(value: Any) -> Any:
    """Recursively redact secret-looking keys from a trigger-input payload.

    Any dict key containing a secret token (case-insensitive substring) has its
    value replaced with ``***``. Lists/nested dicts are walked. Non-container
    values pass through unchanged. Used before persisting ``trigger_input`` so
    Re-run can reproduce the input without ever storing a secret.
    """
    if isinstance(value, dict):
        masked: dict[str, Any] = {}
        for key, val in value.items():
            if isinstance(key, str) and any(tok in key.lower() for tok in _SECRET_KEY_TOKENS):
                masked[key] = _MASK
            else:
                masked[key] = mask_secrets(val)
        return masked
    if isinstance(value, list):
        return [mask_secrets(v) for v in value]
    return value


def normalize_node_status(raw: str, *, reused: bool = False) -> NodeStatus:
    """Normalize any producer's status token to the canonical :class:`NodeStatus`.

    Args:
        raw: The producer's status string (SFN event name, legacy UPPERCASE,
            WS token, or an already-canonical lowercase value).
        reused: When ``True``, a terminal-success status is re-stamped to
            ``REUSED`` (the reuse track emits ``succeeded`` + a ``reused`` flag;
            ``reused`` is a first-class status).

    Returns:
        The canonical :class:`NodeStatus`.

    Raises:
        ValueError: If the token is unrecognized — callers must map at their
            boundary rather than silently store a non-canonical status.
    """
    key = (raw or "").strip().upper().replace("-", "_").replace(" ", "_")
    status = _NODE_STATUS_ALIASES.get(key)
    if status is None:
        raise ValueError(f"Unrecognized node status: {raw!r}")
    if reused and status == NodeStatus.SUCCEEDED:
        return NodeStatus.REUSED
    return status


class NodeCategory(StrEnum):
    """The 9 intent-based node categories.

     Categories describe
    *user intent* (what the node does), not execution mechanism. Step Functions
    state-type selection is keyed off ``execution_pattern`` + ``node_type``, not
    category (see ``sfn_generator``).
    """

    TRIGGER = "trigger"
    MEDIA_PROCESSING = "media_processing"
    CONTENT_ANALYSIS = "content_analysis"
    CONTENT_GENERATION = "content_generation"
    DATA_TRANSFORMATION = "data_transformation"
    REVIEW = "review"
    ENTITIES = "entities"
    """Entity lifecycle operations — create/find/link canonical entities and
    write entity-scoped versioned metadata (mirrors asset_operations for the
    entity scope owner)."""
    ASSET_OPERATIONS = "asset_operations"
    COLLECTIONS = "collections"
    """Collection operations — read, create, update and delete collections, and list,
    add, move and remove their items (assets, asset segments and entities)."""
    THIRD_PARTY_INTEGRATION = "third_party_integration"
    """Tenant-configured external services that fetch/enrich data into the pipeline.
    Egress/sink nodes wait for the parked Output category; send-email remains flow."""
    FLOW = "flow"

    # Legacy categories — accepted for backward-compat with pipelines/templates
    # authored before the taxonomy was canonicalized (e.g. the Auto-Proxy
    # pipeline / Default Video template). Category is intent metadata only — SFN
    # state-type selection keys off execution_pattern + node_type, and the only
    # behavioral branch is TRIGGER vs not — so accepting these is safe.
    TRANSFORM = "transform"
    CONDITION = "condition"


class ExecutionPattern(StrEnum):
    """How a node executes at runtime."""

    LAMBDA = "lambda"
    ECS_FARGATE = "ecs_fargate"
    # AWS Batch on EC2 GPU instances — same dispatcher + task-token state as
    # ecs_fargate, different compute (see sfn_generator._state_kind).
    AWS_BATCH = "aws_batch"
    AGENTCORE = "agentcore"
    HUMAN_APPROVAL = "human_approval"
    TASK_TOKEN = "task_token"
    # Kept in sync with nodes.domain.models.ExecutionPattern (asserted by
    # backend/tests/pipelines/test_execution_pattern_parity.py). ``eventbridge``
    # is a trigger-tier pattern; trigger nodes are provisioned via EventBridge
    # rules (not compiled into the ASL as a Task), so the sfn_generator's
    # _state_kind never needs a dedicated branch for it — but the value must
    # exist so ExecutionPattern(str) round-trips a seeded eventbridge node
    # instead of silently coercing to None (which fell through to a plain
    # Lambda Task).
    EVENTBRIDGE = "eventbridge"


class NodeRuntime(StrEnum):
    """Lambda runtime identifiers supported by pipeline node provisioning."""

    PYTHON_3_13 = "python3.13"
    NODEJS_24 = "nodejs24.x"
    # OS-only custom runtimes: Rust (priority #1) and Go both compile to a
    # native ``bootstrap`` and run on provided.al2023. The build strategy is
    # disambiguated by the manifest ``build`` hint, not the runtime id.
    PROVIDED_AL2023 = "provided.al2023"
    # Managed runtimes for the remaining languages (added incrementally).
    JAVA_21 = "java21"
    RUBY_3_3 = "ruby3.3"
    DOTNET_8 = "dotnet8"

    @property
    def is_python(self) -> bool:
        """True when this runtime is a Python variant."""
        return self.value.startswith("python")

    @property
    def is_nodejs(self) -> bool:
        """True when this runtime is a Node.js variant."""
        return self.value.startswith("nodejs")

    @property
    def is_provided(self) -> bool:
        """True for OS-only custom runtimes (Rust/Go ship their own bootstrap)."""
        return self.value.startswith("provided")


class VariableType(StrEnum):
    """Supported variable types."""

    STRING = "string"
    NUMBER = "number"
    BOOLEAN = "boolean"


# ---------------------------------------------------------------------------
# Non-retryable errors — always skip retry regardless of RetryPolicy
# ---------------------------------------------------------------------------

NON_RETRYABLE_ERRORS: frozenset[str] = frozenset(
    {
        "CircuitBreakerOpen",
        "States.Timeout",
        "ValidationError",
        # Contract error taxonomy (contracts/errors/error-classes.json):
        # these classes indicate deterministic failures — retrying cannot
        # succeed, so they route directly to the per-node failure handler.
        "NodePermanentError",
        "NodeContractError",
        "NodeCredentialError",
    }
)


# ---------------------------------------------------------------------------
# Value objects / configuration dataclasses
# ---------------------------------------------------------------------------


class RetryPolicy(InternalModel):
    """A step's own retry policy. Every field unset means inherit.

    ``max_attempts`` unset: the pipeline's ``settings.retry_attempts`` when set, else the
    node's ``max_retries``. ``interval_seconds`` unset: 30. ``backoff_rate`` unset: 2.
    Bounds are PIPE_037 (``domain.step_settings``). The time limit is not here: it is
    ``compute.timeout_seconds``, with the sizing it belongs to.
    """

    max_attempts: int | None = None
    backoff_rate: float | None = None
    interval_seconds: int | None = None


class StepCompute(InternalModel):
    """A step's compute override: only the keys its type allows are honoured."""

    type: str
    profile: str | None = None
    timeout_seconds: int | None = None
    vcpu: float | None = None
    memory_mb: int | None = None
    #: ``{count}`` for a Batch GPU step.
    gpu: dict[str, Any] | None = None

    def set_keys(self) -> list[str]:
        return [
            k
            for k in ("profile", "timeout_seconds", "vcpu", "memory_mb", "gpu")
            if getattr(self, k) is not None
        ]


class VariableValidations(InternalModel):
    """Constraints applied to a variable value."""

    min: float | None = None
    max: float | None = None
    enum: list[str] | None = None
    pattern: str | None = None


class VariableDefinition(InternalModel):
    """A typed variable with optional default and constraints."""

    name: str
    type: VariableType
    default: str | int | float | bool | None = None
    validations: VariableValidations | None = None


class NodeConfig(InternalModel):
    """Configuration for a single pipeline node.

    The ``source_preset_*`` fields are preset provenance: pure lineage recorded when a builder applies a preset — deploy,
    validation, digest computation (``resolvedStepConfigDigest``), and
    execution ignore them entirely (AR-P2-1). Additive and optional; no
    migration of existing definitions is required.
    """

    instance_id: str  # n_{8-char-hex}, immutable
    node_type: str  # kebab-case, immutable
    alias: str  # auto-generated, user-editable, max 32 chars
    category: NodeCategory
    execution_pattern: ExecutionPattern
    position: dict[str, Any] = Field(default_factory=dict)
    configuration: dict[str, Any] = Field(default_factory=dict)
    retry_policy: RetryPolicy | None = None
    #: Facts this TRIGGER copies from its event into the run: ``param → dotted path
    #: inside the event detail``, added to the synthesized ``service-event`` envelope's
    #: ``params`` so nodes read ``{{nodes.<trigger>.output.params.<param>}}``.
    #: Validated by ``domain.event_params.validate_event_params``.
    event_params: dict[str, str] | None = None
    # --- step settings ---
    #: The step's own name; ``None`` means the canvas shows its alias.
    label: str | None = None
    #: A compute override in the node's compute type, with the step's time limit.
    compute: StepCompute | None = None
    #: Reserved: where the step runs. Only ``None`` or ``"home"`` this release.
    site: str | None = None
    note: str | None = None
    #: Parameter name → shown on the node face. Keys are parameter names, kept verbatim.
    face_overrides: dict[str, bool] | None = None
    #: The as-ran pin. Written once at create from ``version_range`` against the
    #: deployment's catalog; advanced automatically only for a patch inside the
    #: range.
    version: str | None = None
    #: The range this instance was resolved from — ``~x.y.z`` for template-imported
    #: nodes, ``~<pinned>`` by default for hand-placed ones — kept so automatic patch
    #: adoption knows what it may move to.
    version_range: str | None = None
    # --- preset provenance (optional, lineage only) ---
    source_preset_id: str | None = None
    source_preset_version: str | None = None  # system/platform SemVer
    source_preset_revision: int | None = None  # tenant revision counter
    source_preset_origin: str | None = None  # system | platform | tenant
    # --- block provenance (optional, lineage only) ---
    # Block provenance — which saved subgraph placed this node, and which
    # placement. Pure lineage, like preset provenance: deploy, validation,
    # digests and execution ignore it. The canvas groups nodes sharing a
    # `block_instance_id` into one block.
    source_block_id: str | None = None
    source_block_version: str | None = None
    block_instance_id: str | None = None
    # Which member of the block this node is, and which of the block's presets
    # was last applied to it. Lineage, like the fields above.
    block_member_id: str | None = None
    block_preset_id: str | None = None


class EdgeConfig(InternalModel):
    """A directed connection between two nodes."""

    id: str
    source: str  # source node instance_id
    source_handle: str
    target: str  # target node instance_id
    target_handle: str
    data_type: str  # video, audio, image, any, etc.
    is_primary: bool = False


class TriggerRuleSpec(InternalModel):
    """One EventBridge rule belonging to a trigger node.

    ``rule_id`` is the author-stable discriminator inside the trigger: empty for a
    single-event trigger (one rule, no suffix), the condition id for an
    ``asset-conditions-trigger`` (one rule per condition). It is part of the rule
    NAME, so a redeploy that adds or removes a condition adds or removes exactly
    that rule and never renumbers the others.
    """

    rule_id: str = ""
    event_pattern: dict[str, Any]


class TriggerConfig(InternalModel):
    """Configuration for an event-driven trigger.

    A trigger node compiles to one or more EventBridge rules (``rules``). The
    legacy single ``event_pattern`` is kept as a convenience: when ``rules`` is empty
    and ``event_pattern`` is set, the provisioner treats it as ``[TriggerRuleSpec("",
    event_pattern)]``. New code should populate ``rules``.
    """

    trigger_type: str  # e.g. "eventbridge", "schedule"
    event_pattern: dict[str, Any] | None = None
    schedule_expression: str | None = None
    #: IANA timezone for ``schedule_expression`` (EventBridge Scheduler only;
    #: classic schedule rules have no timezone). ``None`` = UTC.
    schedule_timezone: str | None = None
    #: Whether a schedule trigger fires (the node's ``enabled`` parameter).
    schedule_enabled: bool = True
    #: Extra detail a schedule fire carries (the node's ``payload_override``).
    schedule_payload: dict[str, Any] = {}
    #: The trigger node's OWN in-flight cap (``schedule-trigger`` declares it),
    #: or ``None`` when the node sets none. It can only lower the pipeline's
    #: ``settings.max_concurrent_executions``; see
    #: ``domain.run_concurrency.effective_max_concurrent``.
    max_concurrent_executions: int | None = None
    rules: list[TriggerRuleSpec] = []
    #: An ordered trigger (``connector-event-trigger`` ``ordered: true``, live-source): its ``event_types`` are forwarded from the pipeline's
    #: standard trigger queue to its FIFO queue, grouped by the event's
    #: ``event_group_id``, and started one execution at a time per group.
    ordered: bool = False
    #: Start one execution for a group's leading waiting records of the same type
    #: (step 3a). Only with ``ordered``.
    supersede_waiting: bool = False
    #: The ``detail-type`` values the trigger listens to; read only for an ordered
    #: trigger, whose records the trigger Lambda routes by them.
    event_types: list[str] = []

    def rule_specs(self) -> list[TriggerRuleSpec]:
        """The rules to provision — ``rules`` if set, else the legacy single pattern."""
        if self.rules:
            return list(self.rules)
        if self.event_pattern:
            return [TriggerRuleSpec(rule_id="", event_pattern=self.event_pattern)]
        return []


class IdentitySettings(InternalModel):
    """Per-pipeline identity policy.

    Present only on pipelines that do identity work; absent everywhere else, which
    is why every field is optional and the deploy-time gate treats an empty block
    as "this pipeline makes no identity claims" rather than as a default.

    ``review_mode`` and ``identity_auto_accept`` are template variables an importer
    fills in, and both are validated at pipeline DEPLOY against the deployment's
    ``faces.unattended_identities`` gate (``domain.identity_gates``). Deploy time is
    the last point where a pipeline that would name people unattended in a
    review-gated deployment is still cheap to refuse — at execution time the
    refusal comes after somebody has already been named.
    """

    #: ``required`` | ``confidence`` | ``off``. ``None`` = the pipeline declares no
    #: review policy, which is every non-identity pipeline.
    review_mode: str | None = None

    #: Rekognition similarity (0-100) at or above which a collection match resolves
    #: unattended. Floored at 95.0 at deploy; ``None`` = use the platform default.
    identity_auto_accept: float | None = None


class StateScopeSettings(InternalModel):
    """One enabled pipeline-state scope: how long a row lives, how big it may be."""

    ttl_days: int
    max_document_bytes: int


class PipelineStateSettings(InternalModel):
    """``settings.state`` — the pipeline's state store (pipeline).

    Absent means the pipeline keeps no state: no state grant on its role, no
    ``ctx.state`` for its nodes. Stored as parsed and validated by
    ``domain.state_settings.parse_state_settings`` (refusal ``PIPE_049``), which
    is also what fills the defaults; this model only carries the result.

    - ``epoch`` — namespace generation. Raising it resets pipeline and step state on
      the next deploy; it is also required to change ``partitions``.
    - ``partitions`` — state shards (1-16), so a busy pipeline is not capped by one
      partition key's throughput.
    - ``group_key`` / ``group_key_by_origin`` — the group template over the trigger
      output, and per start-origin overrides (``None`` = groupless starts).
    - ``single_flight`` — at most one execution per group at a time.
    - ``coalesce_event_types`` (JSON ``coalesce: {"eventTypes": [...]}``) — a
      streaming pipeline: a held start from one of these EventBridge
      ``detail-type`` values is coalescible, so a group keeps one waiter and a
      newer coalescible start replaces the older one
      (``domain.single_flight.waiter_decision``). Requires ``single_flight``.
    - ``scopes`` — the enabled scopes (``pipeline`` / ``step`` / ``execution``) and
      their TTL and size limits. The trigger scope needs no entry.
    """

    epoch: int = 1
    partitions: int = 1
    group_key: str | None = None
    group_key_by_origin: dict[str, str | None] = Field(default_factory=dict)
    single_flight: bool = False
    coalesce_event_types: list[str] = Field(default_factory=list)
    scopes: dict[str, StateScopeSettings] = Field(default_factory=dict)

    @property
    def grouped(self) -> bool:
        """Whether starts resolve a group: a ``group_key`` or any non-null override."""
        return bool(self.group_key) or any(t is not None for t in self.group_key_by_origin.values())


class PipelineSettings(InternalModel):
    """Pipeline-wide run settings. Each one takes effect when the pipeline is DEPLOYED.

    - ``retry_attempts`` — how many times a step retries an unclassified failure
      (``States.TaskFailed``) before the run fails: the ``MaxAttempts`` of the
      step's fallback retrier when the step carries no retry policy of its own.
      Failures a node classifies (throttled, transient, timeout, permanent) keep
      the budget ``domain.retry_taxonomy`` gives them. ``0`` = no fallback retry;
      unset, each step falls back to its node version's ``max_retries``.
    - ``timeout`` — the run's deadline in seconds, compiled to the state
      machine's top-level ``TimeoutSeconds``; a run past it ends ``timed_out``.
      It is never shorter than the longest limit one of the pipeline's own steps
      declares, and a step with no limit at all (a human approval without an
      SLA, a wait until a timestamp) lifts it — see
      ``infra.sfn_generator.execution_timeout_seconds``. ``None`` = no deadline.
    - ``max_concurrent_executions`` — the most runs in flight at once. The
      trigger re-queues a start past it, and the trigger's SQS event source
      mapping is capped to it. A trigger node's own positive
      ``max_concurrent_executions`` (``schedule-trigger``) can only lower it.
    - ``parallel_branches`` (JSON ``parallelBranches``) — a pipeline that branches
      runs independent steps of a fan-out in ``Parallel`` stages
      (``domain.sequential_plan.ParallelRegion``) instead of one after another.
      ``False`` keeps the serial order, so no deployed pipeline changes its
      concurrency until it opts in.

    There is no ``auto_start``: pipelines start taking events when deployed and
    are paused with ``POST /pipelines/{id}/disable``. Stored rows that still carry
    the key hydrate fine (``extra="ignore"``).
    """

    retry_attempts: int | None = None
    timeout: int | None = None
    max_concurrent_executions: int = 40
    parallel_branches: bool = False
    #: Identity policy, for pipelines that resolve identities. Absent on
    #: every other pipeline.
    identity: IdentitySettings | None = None
    #: Pipeline state store (spec pipeline-state-live-entities). Absent on every
    #: pipeline that keeps no state.
    state: PipelineStateSettings | None = None


class VariablesConfig(InternalModel):
    """Variable definitions and per-environment overrides."""

    definitions: list[VariableDefinition] = Field(default_factory=list)
    environments: dict[str, dict[str, Any]] = Field(default_factory=dict)


class PipelineConfiguration(InternalModel):
    """The full graph + settings for a pipeline."""

    nodes: list[NodeConfig] = Field(default_factory=list)
    edges: list[EdgeConfig] = Field(default_factory=list)
    settings: PipelineSettings = Field(default_factory=PipelineSettings)
    variables: VariablesConfig | None = None


# ---------------------------------------------------------------------------
# Deployment system value objects
# ---------------------------------------------------------------------------


class ErrorRecord(InternalModel):
    """Structured error record populated by the Deploy Lambda.

    Part of the ``error_history`` list stored on a pipeline row to
    preserve past deployment failures. The most recent failure also
    lives on the ``deployment_error`` attribute; the list captures prior
    entries for post-mortem review.
    """

    code: str
    stage: str
    message: str
    timestamp: str


# ---------------------------------------------------------------------------
# Aggregate root entities
# ---------------------------------------------------------------------------


class Pipeline(InternalModel):
    """Core pipeline entity (aggregate root)."""

    pipeline_id: str
    tenant_id: str
    name: str
    #: Resource-name-safe slug embedded in every per-pipeline AWS resource name
    #: (state machine, Lambdas, roles, queues, rules) so operators can recognise
    #: them in the console. Frozen at first deploy and never recomputed from
    #: ``name``: resource updates address resources by rebuilding their names, so
    #: a slug that followed renames would point a redeploy at resources that do
    #: not exist. ``None`` = not yet deployed under the frozen-slug scheme.
    resource_slug: str | None = None
    description: str
    active: bool
    status: DeploymentStatus
    configuration: PipelineConfiguration | None = None
    current_version: int = 1
    #: Bumped on every save that changes the definition OR its presentation (a step's
    #: name, note or pins), never by a layout-only save. The templates
    #: service reads it as "a tenant edited this": ``current_version`` no longer moves
    #: for a rename, and a renamed pipeline must not read as untouched.
    edit_revision: int = 1
    # The pipeline version (``current_version`` snapshot) that is actually
    # deployed/running. Set to ``current_version`` when a deploy succeeds, so
    # the UI can distinguish "editing version N" from "version M is live" (they
    # diverge once the canvas is edited after a deploy). ``None`` = never
    # deployed.
    deployed_version: int | None = None
    state_machine_arn: str | None = None
    lambda_arns: dict[str, str] = Field(default_factory=dict)
    lambda_role_arns: dict[str, str] = Field(default_factory=dict)
    eventbridge_rule_arns: dict[str, str] = Field(default_factory=dict)
    sqs_queue_arns: dict[str, str] = Field(default_factory=dict)
    scheduler_arns: dict[str, str] = Field(default_factory=dict)
    sfn_role_arn: str | None = None
    source_template_id: str | None = None
    source_template_version: str | None = None
    team_id: str | None = None
    project_id: str | None = None
    #: Patches of a pinned node are adopted automatically and redeployed.
    #: The only knob; there is no global switch. False leaves patches as an
    #: available update the user applies.
    auto_adopt_patches: bool = True
    owner_id: str | None = None
    #: The user or team this pipeline's collections nodes act as when nobody started the
    #: run (``domain.run_as``): ``run_as_kind`` is ``user`` or ``team`` and ``run_as_id``
    #: names it. Both ``None`` for a pipeline that acts as itself. ``run_as_set_by`` is the
    #: person who set it, for the record. The custom authorizer reads the pair from this
    #: row on every collections call a node makes, so a change applies at once.
    run_as_kind: str | None = None
    run_as_id: str | None = None
    run_as_set_by: str | None = None
    # Tenant-scoped governance tags. Bounded (<=20),
    # normalized lowercase (see domain.pipeline_tags.normalize_tags). Permission
    # sets may grant per-action rights against a tag value; removing
    # a tag from a pipeline never mutates any permission set — the grant simply
    # stops matching this pipeline.
    tags: list[str] = Field(default_factory=list)
    #: Current revision of the display-name timeline (``NAMEREV#`` rows,
    #: shared_utilities.name_history). 1 at creation; a rename conditions on it.
    name_revision: int = 1
    #: Every display name this pipeline has had before the current one, oldest
    #: first — denormalised from the timeline so list/search can match a past name.
    previous_names: list[str] = Field(default_factory=list)
    created_by: str | None = None
    # Authorizer principal type (``user`` / ``api_key`` / ``service``) of the
    # caller that created this pipeline. Persisted so the notifications
    # bridge can route lifecycle notifications correctly: human creators get
    # a direct DM; API-key / service creations only fan out to subscribers
    # of the relevant pipeline.* topic.
    creator_principal_type: str | None = None
    created_at: str | None = None
    updated_by: str | None = None
    updated_at: str | None = None
    # Satellite deployment fields (Region-Aware Pipelines)
    execution_region: str | None = None
    execution_account_id: str | None = None
    satellite_id: str | None = None
    # Deployment system fields
    #
    # version_token: UUIDv4 used as an optimistic lock guarding concurrent
    #     mutations through DynamoDB conditional writes. The API mints a fresh
    #     token when transitioning a pipeline into ``INITIALIZING`` and the
    #     Deploy Lambda rotates it on every successful status transition so
    #     stale invocations are rejected with ``PIPE_LOCK_CONFLICT``.
    # deployment_error: Structured error record populated by the Deploy Lambda
    #     whenever a deploy, redeploy, test, or undeploy action fails. Shape is
    #     ``{"code": str, "stage": str, "message": str, "timestamp": str}``.
    # resource_manifest: Serialized :class:`ResourceManifest` describing every
    #     AWS resource owned by the pipeline. Read by ``compute_resource_diff``
    #     during redeploys and cleared on undeploy.
    version_token: str | None = None
    deployment_error: dict[str, Any] | None = None
    resource_manifest: dict[str, Any] | None = None
    error_history: list[ErrorRecord] = Field(default_factory=list)

    @classmethod
    def from_dynamo_item(cls, item: dict[str, Any]) -> Pipeline:
        """Hydrate a Pipeline from a DynamoDB item using snake_case keys.

        Handles the two complex transformations that keep Pipelines a
        Complex_Domain: Pipelines
        ``resource_manifest`` and ``error_history``:

        1. ``resource_manifest`` is stored as a JSON string (DynamoDB's
           nesting limits made a native Map unsuitable) — parse it back
           into a dict that downstream callers can further decode into
           :class:`~pipelines.domain.resource_manifest.ResourceManifest`.
        2. ``error_history`` is a list of structured error records —
           coerce each entry into an :class:`ErrorRecord` so downstream
           consumers see validated fields.
        3. ``configuration`` is stored as a JSON string in this
           codebase — parse it back before ``model_validate`` runs.

        All other fields use plain snake_case dict lookups and flow
        through the Pydantic ``InternalModel`` validator (which drops
        ``PK`` / ``SK`` / GSI attributes via ``extra="ignore"``).
        """
        # Parse configuration JSON string → dict if needed. The caller
        # may already have decoded it (e.g. during snapshot
        # hydration); accept both shapes.
        raw_configuration: Any = item.get("configuration", {})
        if isinstance(raw_configuration, str):
            raw_configuration = json.loads(raw_configuration) if raw_configuration else {}

        # Parse resource_manifest JSON string → dict (legacy items may
        # also hold a raw dict). The downstream Deploy Lambda re-hydrates
        # this into a full ResourceManifest via ResourceManifest.from_dict.
        raw_manifest: Any = item.get("resource_manifest")
        if isinstance(raw_manifest, str):
            raw_manifest = json.loads(raw_manifest) if raw_manifest else None

        # Parse deployment_error JSON string → dict (legacy items may
        # hold a raw dict already).
        raw_deployment_error: Any = item.get("deployment_error")
        if isinstance(raw_deployment_error, str):
            raw_deployment_error = (
                json.loads(raw_deployment_error) if raw_deployment_error else None
            )

        # Coerce error_history list entries into ErrorRecord instances.
        raw_history = item.get("error_history") or []
        error_history: list[ErrorRecord] = [
            entry if isinstance(entry, ErrorRecord) else ErrorRecord.model_validate(entry)
            for entry in raw_history
            if isinstance(entry, dict | ErrorRecord)
        ]

        data: dict[str, Any] = dict(item)
        data["configuration"] = raw_configuration
        data["resource_manifest"] = raw_manifest
        data["deployment_error"] = raw_deployment_error
        data["error_history"] = error_history
        return cls.model_validate(data)


class Execution(InternalModel):
    """A single pipeline execution record."""

    execution_id: str
    tenant_id: str
    pipeline_id: str
    pipeline_name: str
    # What the run's pipeline is across re-installs (``domain.pipeline_lineage``):
    # the template for an installed pipeline, the pipeline id otherwise. Runs are
    # grouped and filtered by it, because a default pipeline that is installed again
    # gets a new ``pipeline_id``. Empty on a row written before the run was first
    # seen; readers fall back to ``pipeline_id``.
    pipeline_lineage_id: str = ""
    pipeline_version: int | None = None
    status: ExecutionStatus = ExecutionStatus.RUNNING
    state_machine_arn: str = ""
    execution_arn: str = ""
    # As-ran identity. Captured at execution
    # start so Visual Replay / Re-run can reproduce the exact definition + code
    # that ran, even after the pipeline is edited. ``sfn_version_arn`` is the
    # immutable published version the alias resolved to at StartExecution time;
    # ``sfn_alias_arn`` is the environment alias that routed the run.
    sfn_version_arn: str = ""
    sfn_alias_arn: str = ""
    start_time: str = ""
    end_time: str | None = None
    duration_seconds: int | None = None
    error_type: str | None = None
    error_message: str | None = None
    failed_state_name: str | None = None
    trigger_source: str | None = None
    environment_slug: str | None = None
    environment_id: str | None = None
    ttl: int | None = None
    # Subject-asset + trigger-input persistence. ``input_subjects``
    # is the subject asset(s) the run processes; ``produced_assets`` is populated
    # asynchronously. ``involved_assets`` is the deduped union used by
    # the per-asset history projection. ``trigger_input`` is the
    # secret-free trigger payload (inline when small, else an S3 reference) so
    # Re-run can reproduce it.
    #
    # ``input_subjects`` are platform REFS: ``{"kind": "asset"}``,
    # ``{"kind": "asset_segment", "extent", "provenance"?, "metadata"?}`` or
    # ``{"kind": "entity"}``, stored whole so Re-run replays the same subjects.
    # ``produced_assets`` is TYPED (``ProducedAssetRef``) because produced refs are
    # enriched by several events and rendered as labelled chips. ``involved_assets``
    # is derived from the OWNING asset of each input subject plus produced assets.
    input_subjects: list[dict[str, Any]] = Field(default_factory=list)
    produced_assets: list[ProducedAssetRef] = Field(default_factory=list)
    involved_assets: list[str] = Field(default_factory=list)
    trigger_input: dict[str, Any] | None = None
    trigger_input_uri: str | None = None
    # Re-drive linkage: a Re-run points to its immediate parent
    # execution (traversable to the root); None for an original run.
    re_driven_from: str | None = None
    # Run-group membership: the RUNGROUP# this start belongs
    # to. Written exactly once by the trigger worker (conditional
    # create-or-merge, if_not_exists) — ingestion merges around it and never
    # writes it. Powers the run-group status-bucket aggregation + run-group filter.
    run_group_id: str | None = None
    # Fan-out group: the Publish Event per Item step whose announcement started this
    # run (shared_utilities.fan_out_events). Written once by the trigger worker, like
    # run_group_id; powers ``?fanOutGroupId=``.
    fan_out_group_id: str | None = None
    # Name of the file the run worked on: the base name of the object a connector
    # event announced (``detail.storage_location.key``). Written once by the trigger
    # worker, like run_group_id. It is what lets a list of one pipeline's runs be told
    # apart, and searched, by file; a run nothing file-shaped started has none.
    subject_name: str | None = None
    # SPAWNED lineage: a child execution started
    # by an invoke-pipeline node carries its parent linkage — written exactly
    # once by the trigger worker (if_not_exists); ingestion merges around it.
    parent_execution_id: str | None = None
    parent_node_run_id: str | None = None
    parent_pipeline_id: str | None = None
    # "parent" for spawned children (machine-initiated starts).
    initiated_by: str | None = None
    # Satellite execution monitoring fields
    source_region: str | None = None
    source_account_id: str | None = None
    # Ephemeral test-run marker.
    # ``True`` when the execution was started by the Deploy Lambda's ``test``
    # action; the test-cleanup Lambda uses it together with ``ttl`` to sweep
    # expired ephemeral SFN state machines, Lambdas, and execution records.
    is_test: bool = False
    # Draft-test identity. When the test ran
    # from a DRAFT# snapshot, ``draft_id`` records which one; lineage pipeline
    # identity is then {pipelineId, manifestDigest, draftId} (never a version).
    draft_id: str | None = None
    # Past-input provenance. References the source
    # execution whose secret-free trigger_input was copied into this test run.
    # Always an execution-id reference — never the input blob itself.
    test_input_source: str | None = None
    # Iteration baseline. ``test_started_at`` is
    # stamped when the test starts; the interval closes at the first
    # NodeRunCompleted on this execution (``first_node_result_at``), making
    # edit-to-first-node-result queryable from launch day (no backfill).
    test_started_at: str | None = None
    first_node_result_at: str | None = None
    # Re-execution readiness rails. Written by
    # the SFN-log ingest consumer; write-only for now (no reader) so later
    # branch-aware reuse needs no migration.
    effective_path_digest: str | None = None
    branch_decision_digest: str | None = None
    # Playback causation evidence. Stamped exactly once
    # by the trigger worker on EVERY execution creation (if_not_exists):
    # ``correlation_id`` is the durable causation fact that
    # workflow.event_chain_observed derives from (previously in-flight only);
    # ``trigger_recorded_at`` is the exact UTC moment the trigger worker
    # recorded the run — the precise-provenance anchor for the projection-level
    # ``queued`` interval before the RUNNING observation.
    correlation_id: str | None = None
    trigger_recorded_at: str | None = None
    # Correlation + cause (news-persona decomposition, story E-1). Stamped once by the
    # trigger worker (``_resolve_correlation`` / ``_resolve_cause``); the causal edge is
    # distinct from the correlation: the id says which story a run belongs to, the
    # cause says which event / node run / execution started it.
    correlation_quality: str | None = None  # explicit | event | transport | minted
    trigger_event_id: str | None = None
    trigger_detail_type: str | None = None
    cause_node_run_id: str | None = None
    cause_execution_id: str | None = None
    trigger_depth: int | None = None

    @property
    def cause_resolution(self) -> str:
        """``resolved`` | ``unresolved`` | ``none`` — never an inferred edge.

        ``resolved`` when the causing execution is named; ``unresolved`` when the
        run was event-started but the event named no execution (a connector ingest,
        a manual start carries nothing and is ``none``); ``none`` for rows stamped
        before the cause vocabulary existed. A view must draw an edge only for
        ``resolved`` — guessing one from correlation adjacency is how a graph lies.
        """
        return derive_cause_resolution(self.cause_execution_id, self.trigger_event_id)


def derive_cause_resolution(cause_execution_id: str | None, trigger_event_id: str | None) -> str:
    """The one place the three-valued cause status is derived (see ``Execution``)."""
    if cause_execution_id:
        return "resolved"
    if trigger_event_id:
        return "unresolved"
    return "none"


class StepExecution(InternalModel):
    """A single Node's execution within an Execution.

    Persisted per-attempt so a re-entered or retried state (Review loop-back,
    Resume redrive) records one row per attempt rather than colliding on one
    key; the timeline aggregates attempts for display. Stored in the
    executions table at ``SK=EXEC#{execution_id}#STEP#{step_name}#ATTEMPT#{epoch}``.

    Lifecycle attributes (``status``/timing/``branch_taken``/``item_count``/
    ``error``) are owned by the SFN-log ingest consumer; I/O
    attributes (``step_manifest_uri`` + produced refs) by the node-middleware
    ingest consumer. The schema is additively extensible (cost,
    resource usage) with no migration.
    """

    execution_id: str
    tenant_id: str
    step_name: str  # the SFN state name
    attempt: int  # redrive/retry epoch discriminator
    status: NodeStatus = NodeStatus.PENDING
    node_instance_id: str | None = None
    node_version: str | None = None
    node_run_id: str | None = None  # == lineage NodeRun id (one per attempt)
    start_time: str | None = None
    end_time: str | None = None
    duration_ms: int | None = None
    error_type: str | None = None
    error_message: str | None = None
    branch_taken: str | None = None  # Choice node: the branch actually taken
    item_count: int | None = None  # Map/fan-out node: iteration count
    # Chunk-first Map identity: persisted by the map
    # prepare phase so SFN MapIteration events can be enriched
    # deterministically (chunk_id derives from map_run_id + index;
    # chunk_key resolves only from the immutable manifest).
    map_run_id: str | None = None
    map_manifest_uri: str | None = None
    chunk_count: int | None = None
    # Playback ordering evidence: the SFN history event id
    # (and its predecessor) of the lifecycle transition that most recently
    # ADVANCED this row under the advance guard. Rank-guarded like status, so for
    # a completed step these identify the terminal observation — the canonical
    # execution_sequence anchor for step-row-derived playback facts.
    source_event_id: str | None = None
    previous_source_event_id: str | None = None
    step_manifest_uri: str | None = None  # I/O by reference
    reused: bool = False
    # Exact middleware timestamps: the precise UTC moment the
    # middleware recorded this run's step effects, and (reused completions
    # only) the moment the reuse decision was taken. middleware_recorded
    # provenance — never reconstructed from stream-approximate time.
    step_effects_recorded_at: str | None = None
    reused_at: str | None = None
    # Honest labeling — "reused from" provenance: the
    # producing execution + its manifest, so the UI can link the original run.
    reused_from_execution_id: str | None = None
    reused_from_step_manifest_uri: str | None = None
    # Sub-pipeline step: the spawned child execution reference
    # so the parent's step detail links into the child run (drill-through).
    child_execution_id: str | None = None
    child_pipeline_id: str | None = None
    # The pipeline tolerated this step's failure (``on_failure: continue`` or a
    # failure route) and the run went on: ``{handling, error, cause, occurred_at}``
    # from the run's ``StepFailureHandled`` event. The row keeps its FAILED status;
    # this says the failure did not fail the run.
    failure_handled: dict[str, Any] | None = None
    # ------------------------------------------------------------------
    # Observability coordinates — WHERE this step's evidence lives.
    #
    # Reported by the node middleware on its NodeRun events so the row is
    # self-describing. Previously a log query had to reverse-engineer the log
    # group from the pipeline's ``resource_manifest``, which only ever covered
    # Lambda-backed nodes and required a row already joined to a node instance
    # id — so container, agentcore and external-SFN steps could never resolve
    # one, and neither could any step whose I/O event was never matched.
    # ------------------------------------------------------------------
    log_group: str | None = None
    log_stream: str | None = None
    lambda_request_id: str | None = None
    # In-state SFN retry counter for this attempt. Distinct from ``attempt``,
    # which is the redrive epoch this row is keyed by.
    retry_count: int | None = None
    # Documents this run persisted, keyed by role (``input`` / ``output`` /
    # ``metadata`` / ``config`` / ``error`` / ``step_manifest``) → S3 URI. Only
    # roles actually written appear, so a reader offers exactly the views that
    # resolve instead of probing for every possible key.
    document_uris: dict[str, str] | None = None
    # Billable UNITS this step consumed, as
    # ``{service, unit, quantity, source, resource?}``. Units, never dollars:
    # a quantity is a fact that belongs on an immutable row, while a price is
    # versioned policy applied on the read path (``domain/price_book.py``). That
    # split is what lets a rate correction reprice history visibly instead of a
    # stale estimate being frozen here forever.
    metered_units: list[dict[str, Any]] | None = None
    # Prompt/model attribution the step's node recorded (``ctx.record_model_invocation``)
    # — one entry per Models Service call: ``{prompt_id?, prompt_version?,
    # prompt_alias?, provider_id?, model_id?, enforcement_mode?, invocation_id?}``.
    # The ingest has persisted this on the row since the attribution work, but the
    # read model never carried it, so no API could answer "which prompt did this
    # step run" — and so nothing could resolve a prompt more than one hop upstream
    # of the node that wrote a value.
    model_invocations: list[dict[str, Any]] | None = None
    # Pipeline-state writes the step's node made through ``ctx.state`` (spec
    # pipeline-state-live-entities): ``{scope, name, group, revision,
    # size_bytes, overflow}``, at most 20, then ``state_writes_truncated``. Addresses
    # and sizes only, never a document's value; revision 0 records a delete.
    state_writes: list[dict[str, Any]] | None = None
    state_writes_truncated: bool | None = None
    # Output artifacts as ``{name, role, s3_uri, content_type?, size_bytes?}``.
    # ``content_type`` is what lets a viewer be chosen by what the artifact IS
    # rather than guessed from a filename extension.
    artifacts: list[dict[str, Any]] | None = None
