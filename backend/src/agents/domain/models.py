"""Agents domain models — entities, value objects, and enums.

Pure Python with zero AWS imports (AGENTS.md rule B1). Storage/domain entities
inherit ``InternalModel`` (snake_case); API responses inherit ``BaseResponse``.

"""

from __future__ import annotations

from enum import Enum

from shared_utilities.models import BaseResponse, InternalModel

# =============================================================================
# Enums
# =============================================================================


class AgentStatus(str, Enum):
    """Lifecycle status of an agent (D-3: DEPLOYING removed)."""

    DRAFT = "draft"
    ACTIVE = "active"
    DISABLED = "disabled"
    DEPRECATED = "deprecated"


class AgentAction(str, Enum):
    """Actions supported by ``POST /agents/{id}/actions``."""

    DEPLOY = "deploy"
    ENABLE = "enable"
    DISABLE = "disable"
    DEPRECATE = "deprecate"


class AgentType(str, Enum):
    """Whether an agent is system-provided or tenant-created."""

    SYSTEM = "system"
    TENANT = "tenant"


class RuntimeClass(str, Enum):
    """The three fixed runtime classes."""

    INTERFACE = "interface"
    WORKFLOW = "workflow"
    GENERIC = "generic"


class SkillSelector(str, Enum):
    """How a skill version is resolved at publish."""

    PINNED = "pinned"
    TRACK_LATEST = "track-latest"


class ToolExecutionMechanism(str, Enum):
    """How a tool is dispatched at runtime."""

    IN_RUNTIME = "in_runtime"
    MCP = "mcp"
    MODELS_SERVICE = "models_service"
    GATEWAY = "gateway"


class InvocationKind(str, Enum):
    """Whether an invocation is interactive or a task."""

    INTERACTIVE = "interactive"
    TASK = "task"


class InvocationStatus(str, Enum):
    """Invocation lifecycle status."""

    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELLED = "cancelled"


class SessionStatus(str, Enum):
    """Session lifecycle status."""

    ACTIVE = "active"
    CLOSED = "closed"
    EXPIRED = "expired"


class ResponseActionOutcome(str, Enum):
    """Outcome of a proposed response action."""

    PENDING = "pending"
    APPLIED = "applied"
    DISMISSED = "dismissed"
    FAILED = "failed"


# =============================================================================
# Core Entities
# =============================================================================


class Agent(InternalModel):
    """Core agent metadata entity (``AGENT#{agentId}#META``).

    Represents the working revision state. Published revisions are
    immutable snapshots stored as CompiledRevisionArtifact in S3.
    """

    agent_id: str
    tenant_id: str
    name: str
    description: str = ""
    agent_type: AgentType = AgentType.TENANT
    status: AgentStatus = AgentStatus.DRAFT
    model_id: str
    instructions: str = ""
    team_id: str | None = None
    tags: list[str] = []
    # Revision tracking
    published_revision_id: str | None = None
    published_revision_number: int = 0
    working_revision_dirty: bool = False
    # Skill assignments (working revision)
    skill_assignments: list[SkillAssignment] = []
    # Direct tool assignments (working revision)
    direct_tool_ids: list[str] = []
    # Deployment target dimension (reserved, defaults to 'live')
    deployment_target: str = "live"
    # Runtime binding (system agents only)
    runtime_class: RuntimeClass | None = None
    # Metadata
    version: int = 1
    created_at: str = ""
    updated_at: str = ""
    created_by: str = ""
    updated_by: str = ""


class SkillAssignment(InternalModel):
    """A skill assigned to an agent with version selector."""

    skill_id: str
    selector: SkillSelector = SkillSelector.TRACK_LATEST
    pinned_version: str | None = None  # Required when selector=PINNED
    resolved_version: str | None = None  # Set at last publish
    assignment_config: dict = {}


class Skill(InternalModel):
    """Skill registry entry metadata."""

    skill_id: str
    tenant_id: str  # "platform" for platform skills
    name: str
    description: str = ""
    current_version: str = ""
    published_versions: list[str] = []
    tool_bindings: list[str] = []  # Tool catalog IDs
    assignment_guard: str | None = None  # Permission needed to assign
    origin: str = "platform"  # "platform" | "tenant"
    tags: list[str] = []
    #: Skills arrive **disabled** — the starter skill pack is the single
    #: documented exception, and enabling at registration is gated on the
    #: provisioning scope ceiling. This default is that rule's resting state.
    enabled: bool = False
    #: The permission scopes the skill's instructions assume. Declared, not
    #: inferred — the ceiling check needs the ask stated before it can bound it.
    required_scopes: list[str] = []
    created_at: str = ""
    updated_at: str = ""
    created_by: str = ""


class SkillVersion(InternalModel):
    """An immutable published skill version."""

    skill_id: str
    version: str
    s3_key: str  # Immutable S3 key for the skill package
    instructions_hash: str = ""
    tool_bindings: list[str] = []
    manifest: dict = {}
    released_at: str = ""
    published_by: str = ""


class PublishedRevision(InternalModel):
    """Record of a published agent revision (append-only)."""

    revision_id: str
    revision_number: int
    agent_id: str
    tenant_id: str
    artifact_s3_key: str
    model_id: str
    skill_count: int = 0
    tool_count: int = 0
    deployed_at: str = ""
    deployed_by: str = ""
    # Rollback: deploy with revision=N-1 re-publishes a prior revision.
    is_rollback: bool = False
    source_revision_id: str | None = None  # If rollback, which revision it copies


class Session(InternalModel):
    """Chat session (conversation) entity."""

    session_id: str
    tenant_id: str
    user_id: str
    agent_id: str
    title: str = "New Conversation"
    status: SessionStatus = SessionStatus.ACTIVE
    message_count: int = 0
    # Reserved for sharing
    acl: dict = {}  # {owner: user_id, shared_with: []}
    created_at: str = ""
    updated_at: str = ""


class Message(InternalModel):
    """A message in a session (user or assistant)."""

    message_id: str
    session_id: str
    tenant_id: str
    role: str  # "user" | "assistant" | "system"
    content: str = ""
    # Context payload attached to user messages
    context_payload: dict | None = None
    # Turn tracking for assistant messages
    turn_id: str | None = None
    invocation_id: str | None = None
    revision_id: str | None = None
    # Response actions proposed in this message
    response_actions: list[dict] = []
    # Usage (for assistant messages)
    usage: dict | None = None
    # Status for assistant messages (in_progress -> finalized)
    is_finalized: bool = True
    created_at: str = ""


class InvocationRecord(InternalModel):
    """Queryable invocation record."""

    invocation_id: str
    tenant_id: str
    agent_id: str
    revision_id: str
    session_id: str | None = None
    correlation_id: str = ""
    principal_id: str = ""  # user_id or run identity
    kind: InvocationKind = InvocationKind.INTERACTIVE
    status: InvocationStatus = InvocationStatus.IN_PROGRESS
    # Tool policy
    tools_allowed: list[str] = []
    tools_attempted: list[str] = []
    # Usage
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0
    model_id: str = ""
    # Outcome
    outcome: str = ""  # success | error | timeout | cancelled
    error_message: str | None = None
    # Reserved for delegation
    parent_invocation_id: str | None = None
    # Timing
    started_at: str = ""
    completed_at: str | None = None
    # What this run cost, as the cost ledger priced it.
    #
    # Derived on the server from the fact ids the runtime reports, never taken as
    # a number from the runtime: money on a record that anyone can read should say
    # what the ledger says, not what a caller claimed. Cost facts remain
    # authoritative for money — this is a denormalized copy so "what did THIS run
    # cost" is answerable at all, which it was not while spend was only ever
    # aggregated by agent.
    #
    # `None` means unpriced or not yet reconciled, never free.
    cost_amount: str | None = None
    cost_currency: str = "USD"
    #: The facts this run's cost was summed from. Empty on a run with usage means
    #: the two writes did not both land — the drift is visible here rather than
    #: needing a reconciliation job to discover.
    cost_fact_ids: list[str] = []
    #: Facts that could not be priced. Counted, never folded into the amount.
    cost_unpriced_count: int = 0


class ToolCatalogEntry(InternalModel):
    """Platform tool catalog entry (domain representation)."""

    tool_id: str
    name: str
    description: str = ""
    category: str = ""
    execution_mechanism: ToolExecutionMechanism = ToolExecutionMechanism.IN_RUNTIME
    input_schema: dict = {}
    required_permissions: list[str] = []
    read_only: bool = True
    assignment_guard: str | None = None


# =============================================================================
# API Response Models
# =============================================================================


class AgentResponse(BaseResponse):
    """Agent detail in API responses."""

    agent_id: str
    name: str
    description: str = ""
    agent_type: str = "tenant"
    status: str = "draft"
    model_id: str = ""
    instructions: str = ""
    team_id: str | None = None
    tags: list[str] = []
    published_revision_id: str | None = None
    published_revision_number: int = 0
    working_revision_dirty: bool = False
    skill_assignments: list[dict] = []
    direct_tool_ids: list[str] = []
    runtime_class: str | None = None
    version: int = 1
    created_at: str = ""
    updated_at: str = ""
    created_by: str = ""
    updated_by: str = ""


class AgentListItem(BaseResponse):
    """Agent summary in list responses."""

    agent_id: str
    name: str
    description: str = ""
    agent_type: str = "tenant"
    status: str = "draft"
    model_id: str = ""
    tags: list[str] = []
    published_revision_number: int = 0
    skill_count: int = 0
    created_at: str = ""
    updated_at: str = ""


class SessionResponse(BaseResponse):
    """Session in API responses."""

    session_id: str
    agent_id: str
    title: str = ""
    status: str = "active"
    message_count: int = 0
    created_at: str = ""
    updated_at: str = ""


class MessageResponse(BaseResponse):
    """Message in API responses."""

    message_id: str
    session_id: str
    role: str
    content: str = ""
    turn_id: str | None = None
    response_actions: list[dict] = []
    usage: dict | None = None
    is_finalized: bool = True
    created_at: str = ""


class InvocationResponse(BaseResponse):
    """Invocation record in API responses."""

    invocation_id: str
    agent_id: str
    revision_id: str = ""
    session_id: str | None = None
    correlation_id: str = ""
    principal_id: str = ""
    kind: str = "interactive"
    status: str = "in_progress"
    tools_allowed: list[str] = []
    tools_attempted: list[str] = []
    input_tokens: int = 0
    output_tokens: int = 0
    duration_ms: int = 0
    model_id: str = ""
    outcome: str = ""
    started_at: str = ""
    completed_at: str | None = None
    #: What the cost ledger says this run cost. `None` is unpriced, never free.
    cost_amount: str | None = None
    cost_currency: str = "USD"
    #: Zero on a run with usage means its spend was never recorded — surfaced so
    #: the gap is visible in the list rather than only in a log.
    cost_fact_count: int = 0
    cost_unpriced_count: int = 0


class SkillResponse(BaseResponse):
    """Skill registry entry in API responses."""

    skill_id: str
    name: str
    description: str = ""
    current_version: str = ""
    published_versions: list[str] = []
    tool_bindings: list[str] = []
    origin: str = "platform"
    assignment_guard: str | None = None
    tags: list[str] = []
    enabled: bool = False
    required_scopes: list[str] = []
    created_at: str = ""
    updated_at: str = ""


class SelectableAgentResponse(BaseResponse):
    """Agent in the selectable-agents endpoint."""

    agent_id: str
    name: str
    description: str = ""
    model_id: str = ""
    status: str = "active"


class InvokeResponse(BaseResponse):
    """Response from POST /agents/{agentId}/invoke."""

    invocation_id: str
    session_id: str
    runtime_session_id: str
    runtime_url: str = ""
    qualifier: str = "DEFAULT"


# =============================================================================
# =============================================================================
# AGENT FABRIC — new domain rows on InternalModel, snake_case.
#
# The classes above are the pre-Fabric records still read by the API. Where a
# Fabric row's name collides with one of them, the Fabric row is prefixed
# ``Fabric``:
#   FabricSession / FabricSessionStatus   (legacy Session, SessionStatus)
#   FabricMessage                          (legacy Message)
#   FabricAgent / FabricAgentStatus        (legacy Agent, AgentStatus)
#   FabricSkill / FabricSkillStatus        (legacy Skill)
#   FabricSkillVersion                     (legacy SkillVersion)
# Non-colliding Fabric rows keep their plain name (Run, Action, RunInterrupt, ...).
# =============================================================================
# =============================================================================

from decimal import Decimal  # noqa: E402
from typing import Any, Literal  # noqa: E402

from pydantic import Field  # noqa: E402

from .errors import FabricErrorCode  # noqa: E402  re-export for callers

__all_fabric_errors__ = (FabricErrorCode,)


# -----------------------------------------------------------------------------
# Shared vocabularies (match contracts/agent-fabric/vocabulary.schema.json exactly)
# -----------------------------------------------------------------------------


class OwnerScope(str, Enum):
    PLATFORM = "platform"
    TENANT = "tenant"
    TEAM = "team"
    USER = "user"


class AgentOwnerScope(str, Enum):
    PLATFORM = "platform"
    TENANT = "tenant"


class ConnectionOwnerScope(str, Enum):
    PLATFORM = "platform"
    TENANT = "tenant"
    USER = "user"


class EffectClass(str, Enum):
    """One enum for tools, actions and the tenant approval list."""

    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    EXTERNAL_PUBLISH = "external-publish"
    PERMISSION_CHANGE = "permission-change"
    PROTECTED_EXPORT = "protected-export"
    EXTERNAL_MESSAGE = "external-message"
    OAUTH_SCOPE = "oauth-scope"
    HIGH_COST_RUN = "high-cost-run"


class ToolEffectClass(str, Enum):
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    EXTERNAL_PUBLISH = "external-publish"
    PERMISSION_CHANGE = "permission-change"
    PROTECTED_EXPORT = "protected-export"
    EXTERNAL_MESSAGE = "external-message"


class ApprovalNeed(str, Enum):
    NEVER = "never"
    POLICY = "policy"
    ALWAYS = "always"


class TerminalStatus(str, Enum):
    """Exactly one terminal status, for runs and actions alike."""

    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PARTIAL = "partial"
    OUTCOME_UNKNOWN = "outcome-unknown"


class RunStatus(str, Enum):
    """Open, paused (a subset of open) and terminal run statuses."""

    STARTING = "starting"
    RUNNING = "running"
    AWAITING_INPUT = "awaiting-input"
    AWAITING_APPROVAL = "awaiting-approval"
    AWAITING_AUTHORIZATION = "awaiting-authorization"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PARTIAL = "partial"
    OUTCOME_UNKNOWN = "outcome-unknown"


class RunKind(str, Enum):
    CHAT = "chat"
    TASK = "task"
    CHILD = "child"
    EXTERNAL = "external"


class ActorType(str, Enum):
    USER = "user"
    PIPELINE = "pipeline"


class RequesterType(str, Enum):
    USER = "user"
    AGENT = "agent"
    PIPELINE = "pipeline"


class InterruptKind(str, Enum):
    APPROVAL = "approval"
    INPUT = "input"
    AUTHORIZATION = "authorization"


class InterruptStatus(str, Enum):
    OPEN = "open"
    ANSWERED = "answered"
    ABANDONED = "abandoned"
    EXPIRED = "expired"


class ActionStatus(str, Enum):
    PROPOSED = "proposed"
    AUTHORIZED = "authorized"
    AWAITING_APPROVAL = "awaiting-approval"
    EXECUTING = "executing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    PARTIAL = "partial"
    OUTCOME_UNKNOWN = "outcome-unknown"


class ApprovalStatus(str, Enum):
    NOT_REQUIRED = "not-required"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class Health(str, Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"


class DeploymentInbound(str, Enum):
    JWT = "jwt"
    IAM = "iam"


class DeploymentProtocol(str, Enum):
    AGUI = "agui"
    HTTP = "http"
    A2A = "a2a"
    MCP = "mcp"


class DeploymentStatus(str, Enum):
    ACTIVE = "active"
    DRAINING = "draining"
    RETIRED = "retired"


class FabricAgentStatus(str, Enum):
    """Agent status (Fabric)."""

    DRAFT = "draft"
    ACTIVE = "active"
    DISABLED = "disabled"
    RETIRED = "retired"


class FabricSkillStatus(str, Enum):
    """Skill status (Fabric)."""

    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"


class ModelStatus(str, Enum):
    ACTIVE = "active"
    RETIRED = "retired"


class ApproverDefault(str, Enum):
    TENANT_ADMIN = "tenant-admin"
    NONE = "none"


class FabricSessionStatus(str, Enum):
    """Session status (Fabric)."""

    ACTIVE = "active"
    ARCHIVED = "archived"


class PriceStatus(str, Enum):
    PRICED = "priced"
    UNPRICED = "unpriced"
    PRICE_UNAVAILABLE = "price-unavailable"


# The DefaultApprovalRequired list (contracts/agent-fabric/vocabulary.schema.json), used as the
# TenantAgentPolicy default.
#: Converse's tool-name limit: 1 to 64 of [a-zA-Z0-9_-]. A gateway tool
#: name longer than this gets an alias. test_tool_name_limit.py reads the
#: installed bedrock-runtime model and fails when the two differ.
TOOL_NAME_MAX_LENGTH = 64
TOOL_NAME_PATTERN = r"[a-zA-Z0-9_-]+"

DEFAULT_APPROVAL_REQUIRED: list[EffectClass] = [
    EffectClass.DESTRUCTIVE,
    EffectClass.EXTERNAL_PUBLISH,
    EffectClass.PERMISSION_CHANGE,
    EffectClass.PROTECTED_EXPORT,
    EffectClass.EXTERNAL_MESSAGE,
    EffectClass.OAUTH_SCOPE,
    EffectClass.HIGH_COST_RUN,
]

# The known terminalReason values (including model-unavailable,
# tools-unavailable and attempts-exceeded). Matches docs/api/agents.yaml's
# Run.terminalReason examples list exactly. An open set; these are the known
# values a terminal write may use.
TERMINAL_REASONS: tuple[str, ...] = (
    "approval-rejected",
    "approval-expired",
    "input-expired",
    "authorization-expired",
    "resume-expired",
    "limit-exceeded",
    "deadline-exceeded",
    "cancelled",
    "parent-cancelled",
    "idle-timeout",
    "lifetime-cap",
    "runtime-not-started",
    "runtime-not-resumed",
    # T8:
    "model-unavailable",
    "tools-unavailable",
    "attempts-exceeded",
)


# =============================================================================
# SessionService entities
# =============================================================================


class FabricSession(InternalModel):
    """Session — one chat between one user and one logical agent."""

    session_id: str
    tenant_id: str
    user_id: str
    agent_id: str
    title: str = Field(max_length=200)
    status: FabricSessionStatus = FabricSessionStatus.ACTIVE
    message_count: int = Field(default=0, ge=0)
    selected_model_profile_id: str | None = None
    created_at: str
    updated_at: str


class FabricMessage(InternalModel):
    """Message — one message in a session's canonical history."""

    session_id: str
    sequence: int = Field(ge=0)
    role: Literal["user", "assistant", "tool"]
    parts: list[dict[str, Any]] = Field(min_length=1)
    run_id: str | None = None
    model_profile_id: str | None = None
    created_at: str


class UserAgentPreference(InternalModel):
    """A user's saved default model for one agent."""

    tenant_id: str
    user_id: str
    agent_id: str
    default_model_profile_id: str | None = None
    updated_at: str


# =============================================================================
# RunService entities
# =============================================================================


class Run(InternalModel):
    """Run — one unit of agent execution (chat, task, child, external)."""

    run_id: str
    tenant_id: str
    kind: RunKind
    status: RunStatus = RunStatus.STARTING
    actor: dict[str, Any]
    subject_id: str | None = None
    session_id: str | None = None
    parent_run_id: str | None = None
    root_run_id: str
    root_run_kind: RunKind
    delegation_id: str | None = None
    depth: int = Field(default=0, ge=0)
    remaining_delegation_depth: int = Field(ge=0)
    agent_id: str | None = None
    agent_version: str | None = None
    model_profile_id: str | None = None
    registry_snapshot_id: str | None = None
    policy_snapshot_id: str
    deployment_id: str | None = None
    tool_selection_version: int | None = None
    cap: dict[str, Any]
    teams: dict[str, Any]
    memory_enabled: bool
    grant_id: str | None = None
    trace_id: str
    correlation_id: str
    max_invocations: int | None = None
    invocation_count: int = Field(default=0, ge=0)
    active_time_budget_seconds: int | None = None
    active_seconds_used: int = Field(default=0, ge=0)
    deadline: str | None = None
    expires_at: str
    open_interrupt_id: str | None = None
    runtime_expected_by: str | None = None
    runtime_session_id: str | None = None
    stream: dict[str, Any] | None = None
    external: dict[str, Any] | None = None
    task: dict[str, Any] | None = None
    next_batch_sequence: int = Field(default=0, ge=0)
    next_event_sequence: int = Field(default=0, ge=0)
    usage_summary: dict[str, Any] = Field(
        default_factory=lambda: {
            "input_tokens": 0,
            "output_tokens": 0,
            "cost": None,
            "currency": None,
            "price_pending": False,
        }
    )
    terminal_reason: str | None = None
    started_at: str
    ended_at: str | None = None
    # Set by RunService when the run leaves starting; the run
    # repository writes it as a HealthObservation in the same transaction as
    # the run row, then the field is not stored.
    run_start_observation: dict[str, Any] | None = None


class RegistrySnapshot(InternalModel):
    """Every version a run pinned at start (the audit record)."""

    registry_snapshot_id: str
    run_id: str
    agent_version_ref: dict[str, Any]
    skill_version_refs: list[dict[str, Any]] = Field(default_factory=list)
    tool_version_refs: list[dict[str, Any]] = Field(default_factory=list)
    model_profile_ref: str
    provider_model_id: str
    fallback_provider_model_ids: list[str] = Field(default_factory=list)
    deployment_id: str
    digest: str


class RunInterrupt(InternalModel):
    """One pause record: approval, input or authorization."""

    interrupt_id: str
    tenant_id: str
    run_id: str
    root_run_id: str
    kind: InterruptKind
    tool_call_id: str | None = None
    action_id: str | None = None
    attempt_id: str | None = None
    message: str
    response_schema: dict[str, Any] | None = None
    url: str
    approver_rule: dict[str, Any]
    notify_user_ids: list[str] = Field(default_factory=list, max_length=50)
    notify_truncated: bool = False
    on_external_run: bool = False
    relayed_from: dict[str, Any] | None = None
    attempt_count: int = Field(default=0, ge=0)
    opened_at: str
    expires_at: str
    status: InterruptStatus = InterruptStatus.OPEN
    outcome: Literal["approved", "rejected", "answered", "authorized"] | None = None
    answered_by: str | None = None
    resolved_at: str | None = None


class Invocation(InternalModel):
    """One model, tool or delegation call inside a run."""

    invocation_id: str
    run_id: str
    kind: Literal["model", "tool", "delegation"]
    target_ref: str
    status: Literal["started", "completed", "failed", "cancelled", "partial", "outcome-unknown"]
    usage: dict[str, Any] | None = None
    started_at: str
    ended_at: str | None = None


class RunEvent(InternalModel):
    """One canonical run event, read back by sequence number."""

    run_id: str
    sequence: int = Field(ge=0)
    type: str
    occurred_at: str
    trace_id: str
    span_id: str
    action_id: str | None = None
    interrupt_id: str | None = None
    relayed_from: dict[str, Any] | None = None
    payload: dict[str, Any] | None = None
    payload_ref: dict[str, Any] | None = None


class Artifact(InternalModel):
    """A file a run produced or registered, with provenance."""

    artifact_id: str
    run_id: str
    storage_ref: str
    digest: str
    media_type: str
    asset_id: str | None = None
    provenance: dict[str, Any]


class CostFact(InternalModel):
    """One model call's usage, priced from the models-service rates."""

    run_id: str
    fact_id: str
    tenant_id: str
    agent_id: str
    model_profile_id: str
    provider_model_id: str
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    cost: Decimal | None = None
    currency: str | None = None
    price_status: PriceStatus = PriceStatus.UNPRICED
    occurred_at: str
    priced_at: str | None = None


class RunTombstone(InternalModel):
    """The run tombstone kept after the run is archived."""

    run_id: str
    tenant_id: str
    created_at: str
    expires_at: str


# =============================================================================
# ActionService entities
# =============================================================================


class Action(InternalModel):
    """One side effect, with its approval and one terminal outcome."""

    action_id: str
    tenant_id: str
    run_id: str | None = None
    invocation_id: str | None = None
    requested_by: dict[str, Any]
    tool_ref: str
    input_digest: str
    effect_class: EffectClass
    policy_decision_id: str
    idempotency_key: str
    summary: str | None = None
    resources: list[str] = Field(default_factory=list)
    approval_status: ApprovalStatus = ApprovalStatus.NOT_REQUIRED
    approval_used_at: str | None = None
    high_cost_estimate: dict[str, Any] | None = None
    expires_at: str | None = None
    status: ActionStatus = ActionStatus.PROPOSED
    outcome_detail: str | None = None
    created_at: str
    ended_at: str | None = None


class ApprovalRequest(InternalModel):
    """The approval asked for on one action, and the decision."""

    approval_id: str
    action_id: str
    #: The action's tenant and run, so the approval's audit records
    #: land in the right tenant. Rows written before this carry neither.
    tenant_id: str | None = None
    run_id: str | None = None
    interrupt_id: str | None = None
    reason: str
    approver_scope: dict[str, Any]
    requested_at: str
    decision: Literal["approve", "reject"] | None = None
    decision_reason: str | None = None
    decided_by: str | None = None
    decided_at: str | None = None


# =============================================================================
# PolicyService entities
# =============================================================================


class ExternalClientSettings(InternalModel):
    """The tenant's settings for external MCP clients (held in policy)."""

    enabled: bool = False
    allowed_tool_ids: list[str] = Field(default_factory=list)
    allowed_agent_ids: list[str] = Field(default_factory=list)
    permission_cap: list[str] | None = None


class TenantAgentPolicy(InternalModel):
    """The tenant's agent policy; defaults apply when none is saved."""

    tenant_id: str
    policy_version: int = 0
    user_servers_allowed: bool = False
    team_servers_allowed: bool = False
    user_skills_allowed: bool = False
    team_skills_allowed: bool = False
    server_approval_defaults: dict[str, ApproverDefault] = Field(
        default_factory=lambda: {
            "user": ApproverDefault.TENANT_ADMIN,
            "team": ApproverDefault.TENANT_ADMIN,
            "tenant": ApproverDefault.NONE,
        }
    )
    approval_required_actions: list[EffectClass] = Field(
        default_factory=lambda: list(DEFAULT_APPROVAL_REQUIRED)
    )
    allowed_model_profile_ids: list[str] | None = None
    catalogue_enablements: list[str] = Field(default_factory=list)
    tenant_denies: list[str] = Field(default_factory=list)
    ui_action_modes: dict[str, str] = Field(default_factory=dict)
    memory_enabled: bool = True
    pause_on_unattended: bool = True
    unattended_approver_team_ids: list[str] = Field(default_factory=list)
    high_cost_run_threshold: Decimal | None = Field(default=Decimal("5.00"))
    external_clients: ExternalClientSettings = Field(default_factory=ExternalClientSettings)
    updated_by: str | None = None
    updated_at: str | None = None


class ConnectionStatus(str, Enum):
    AUTHORIZED = "authorized"
    NEEDS_AUTHORIZATION = "needs-authorization"
    REVOKED = "revoked"


class AttemptStatus(str, Enum):
    AWAITING_APPROVAL = "awaiting-approval"
    READY = "ready"
    COMPLETED = "completed"
    EXPIRED = "expired"
    REJECTED = "rejected"


class OAuthConnection(InternalModel):
    """A connection to an OAuth provider; tokens live only in the vault."""

    connection_id: str
    tenant_id: str
    owner_scope: ConnectionOwnerScope = ConnectionOwnerScope.USER
    owner_id: str
    server_id: str | None = None
    credential_profile_id: str
    provider: str
    granted_scopes: list[str] = Field(default_factory=list)
    status: ConnectionStatus = ConnectionStatus.NEEDS_AUTHORIZATION
    force_authentication_next: bool = False
    last_authorized_at: str | None = None
    account_label: str | None = Field(default=None, max_length=200)


class OAuthAttempt(InternalModel):
    """One consent attempt; the nonce is kept only as its hash."""

    attempt_id: str
    tenant_id: str
    connection_id: str
    user_id: str
    state_hash: str
    session_binding_ref: str | None = None
    requested_scopes: list[str] = Field(default_factory=list)
    approval_action_id: str | None = None
    run_id: str | None = None
    status: AttemptStatus
    authorization_url: str | None = None
    authorization_url_issued_at: str | None = None
    expires_at: str


class EntitlementRestriction(InternalModel):
    """A tenant admin narrows one platform or tenant server or skill to teams."""

    tenant_id: str
    item_type: Literal["server", "skill"]
    item_id: str
    allowed_team_ids: list[str] = Field(min_length=1)
    updated_by: str
    updated_at: str


class SessionToolSelection(InternalModel):
    """The servers and tools a user switched on or off for one chat."""

    session_id: str
    tenant_id: str
    user_id: str
    agent_id: str
    configuration_version: int = Field(default=0, ge=0)
    enabled_server_ids: list[str] = Field(default_factory=list)
    disabled_server_ids: list[str] = Field(default_factory=list)
    enabled_tool_ids: list[str] = Field(default_factory=list)
    disabled_tool_ids: list[str] = Field(default_factory=list)
    policy_version: int = 0
    updated_at: str | None = None


class AgentItemAssignment(InternalModel):
    """A server, tool or skill: an item assigned to an agent."""

    assignment_id: str
    tenant_id: str
    agent_id: str
    item_type: Literal["server", "tool", "skill"]
    item_id: str
    scope: OwnerScope
    assigned_by: str
    created_at: str


# =============================================================================
# AgentRegistry entities
# =============================================================================


class FabricAgent(InternalModel):
    """Agent — a logical agent, addressed by id or capability."""

    agent_id: str
    owner_scope: AgentOwnerScope
    owner_tenant_id: str
    display_name: str = Field(max_length=120)
    capabilities: list[str] = Field(default_factory=list)
    default_version: str | None = None
    status: FabricAgentStatus = FabricAgentStatus.DRAFT
    system_managed: bool = False
    model_summary: dict[str, Any] | None = None


class AgentLimits(InternalModel):
    """The run limits a version pins (all three required at publish)."""

    max_invocations: int = Field(ge=1)
    max_duration_seconds: int = Field(ge=1)
    max_delegation_depth: int = Field(ge=0)


class AgentVersion(InternalModel):
    """An immutable, published version of an agent."""

    agent_id: str
    version: str
    digest: str
    instructions: str
    prompt_refs: list[dict[str, Any]] = Field(default_factory=list)
    prompt_snapshots: list[dict[str, Any]] = Field(default_factory=list)
    skill_refs: list[dict[str, Any]] = Field(default_factory=list)
    direct_tool_ids: list[str] = Field(default_factory=list)
    supported_models: dict[str, Any]
    default_model_profile_id: str
    accepts_user_supplied_tools: bool = False
    retrieval_policy: dict[str, Any] | None = None
    limits: AgentLimits
    input_schema: dict[str, Any] | None = None
    output_schema: dict[str, Any] | None = None
    policy_bundle: dict[str, Any] | None = None
    release_notes: str | None = Field(default=None, max_length=2000)
    published_by: str
    published_at: str


class AgentDeployment(InternalModel):
    """One physical place a version runs (hidden from callers)."""

    deployment_id: str
    agent_id: str
    version: str
    runtime_profile_id: str
    framework: str
    inbound: DeploymentInbound
    protocol: DeploymentProtocol
    qualifier: str
    endpoint_ref: str
    region: str
    weight: int = Field(default=100, ge=0, le=100)
    tenant_routing: list[str] = Field(default_factory=list)
    health: Health = Health.UNKNOWN
    health_checked_at: str | None = None
    status: DeploymentStatus = DeploymentStatus.ACTIVE
    origin: Literal["published", "seeded", "operator"]
    supported_features: list[str] = Field(default_factory=list)


class RuntimeProfile(InternalModel):
    """A runtime kind and its invocation adapter."""

    runtime_profile_id: str
    kind: str
    framework: str
    inbound: DeploymentInbound
    protocol: DeploymentProtocol
    invocation_adapter: str
    runtime_ref: str
    runtime_role_ref: str
    ready: bool = False
    shared: bool = True
    features: list[str] = Field(default_factory=list)
    # The endpoint qualifiers CDK owns for this runtime. A deployment
    # names one of them; never the runtime's default endpoint.
    qualifiers: list[str] = Field(default_factory=lambda: ["live"])


class ServerStatus(str, Enum):
    VALIDATING = "validating"
    AVAILABLE = "available"
    SUSPENDED = "suspended"
    RETIRED = "retired"
    FAILED_VALIDATION = "failed-validation"


class ServerApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class ToolStatus(str, Enum):
    ACTIVE = "active"
    QUARANTINED = "quarantined"
    RETIRED = "retired"


class RiskTier(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class CredentialKind(str, Enum):
    NONE = "none"
    USER_DELEGATED = "user-delegated"
    M2M = "m2m"
    API_KEY = "api-key"


class McpServer(InternalModel):
    """A registered MCP server and its gateway target."""

    server_id: str
    owner_scope: OwnerScope
    owner_id: str
    tenant_id: str
    team_id: str | None = None
    display_name: str = Field(max_length=120)
    endpoint: str
    transport: Literal["streamable-http"] = "streamable-http"
    credential_profile_id: str | None = None
    approval_status: ServerApprovalStatus = ServerApprovalStatus.PENDING
    trust_level: Literal["platform", "verified", "tenant-managed", "untrusted"] = "untrusted"
    risk_tier: RiskTier = RiskTier.MEDIUM
    inventory_version: int = 0
    server_key: str | None = None
    gateway_target_name: str | None = None
    gateway_target_id: str | None = None
    validation_report: dict[str, Any] | None = None
    status: ServerStatus = ServerStatus.VALIDATING
    health: Health = Health.UNKNOWN
    consecutive_probe_failures: int = Field(default=0, ge=0)
    seeded: bool = False
    suspended_reason: str | None = None
    #: A re-sync while suspended failed; resume goes to failed-validation.
    failed_while_suspended: bool = False
    validating_since: str | None = None
    #: A retire whose gateway teardown did not finish; the health cycle retries it.
    teardown_pending: bool = False
    #: When the first sign-in of a user-delegated server completed; the target
    #: takes a moment to leave CREATE_PENDING_AUTH, so validation waits for it.
    first_sign_in_at: str | None = None
    created_by: str
    created_at: str


class ToolDefinition(InternalModel):
    """One tool of a server, with its effect class and approval need."""

    tool_id: str
    version: str
    server_id: str
    tenant_id: str
    source_name: str
    alias: str | None = Field(default=None, max_length=64)
    gateway_tool_name: str
    description: str | None = None
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] | None = None
    recorded_effect_class: ToolEffectClass
    recorded_approval_need: ApprovalNeed
    effect_class: ToolEffectClass
    approval_need: ApprovalNeed
    overridden_by: str | None = None
    overridden_at: str | None = None
    digest: str
    status: ToolStatus = ToolStatus.ACTIVE


class CredentialProfile(InternalModel):
    """How a server's gateway target authenticates outbound.

    Holds no secret value: an API key or client secret exists only in the
    request that sets it and in the provider's Secrets Manager secret.
    """

    credential_profile_id: str = Field(max_length=64, pattern=r"^[a-z0-9-]+$")
    kind: CredentialKind
    provider: str | None = None
    credential_provider_name: str | None = Field(default=None, max_length=99)
    credential_secret_name: str | None = Field(default=None, max_length=108)
    credential_secret_arn: str | None = None
    scopes: list[str] = Field(default_factory=list)
    client_id: str | None = Field(default=None, max_length=256)
    discovery_url: str | None = Field(default=None, max_length=2048)
    issuer: str | None = Field(default=None, max_length=2048)
    authorization_endpoint: str | None = Field(default=None, max_length=2048)
    token_endpoint: str | None = Field(default=None, max_length=2048)
    client_secret_set_at: str | None = None
    callback_url: str | None = None
    api_key_header_name: str | None = None
    api_key_prefix: str | None = Field(default=None, max_length=32)
    api_key_set_at: str | None = None
    owner_scope: OwnerScope
    owner_id: str


class DelegationGrant(InternalModel):
    """The narrowed grant a child run gets (the Delegation resource)."""

    delegation_id: str
    tenant_id: str
    parent_run_id: str
    child_run_id: str
    child_agent_id: str
    capability: str | None = None
    task: str
    allowed_tool_ids: list[str] = Field(default_factory=list)
    resource_scopes: list[str] = Field(default_factory=list)
    max_depth: int = Field(ge=0)
    max_invocations: int = Field(ge=1)
    max_tokens: int | None = None
    max_cost: Decimal | None = None
    deadline: str
    status: RunStatus = RunStatus.STARTING
    parts: list[dict[str, Any]] = Field(default_factory=list)
    usage: dict[str, Any] = Field(
        default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "cost": None}
    )
    created_at: str


class PromptTemplateRef(InternalModel):
    """One published prompt version, projected from events.

    ``deprecated`` and ``archived`` are kept apart so that a restore brings
    back what the archive hid without undoing a deprecation.
    """

    prompt_id: str
    version: int = Field(ge=1)
    tenant_id: str
    team_id: str | None = None
    name: str = ""
    content_digest: str
    category: str | None = None
    published_at: str = ""
    deprecated: bool = False
    archived: bool = False

    @property
    def status(self) -> str:
        if self.archived:
            return "archived"
        return "deprecated" if self.deprecated else "selectable"


class HealthObservation(InternalModel):
    """One health signal for a deployment or an MCP server."""

    subject_type: Literal["deployment", "server"]
    subject_id: str
    source: Literal["runtime-status", "run-start", "tools-list-probe"]
    outcome: Literal["success", "failure"]
    detail: str | None = None
    observed_at: str


# =============================================================================
# SkillRegistry entities
# =============================================================================


class FabricSkill(InternalModel):
    """Skill — owned by the platform, a tenant, a team or a user.

    On the Agent Skills standard (amendment 2026-11-10): ``name`` is a SkillName,
    fixed at create and unique per owner; ``description`` and
    ``requested_tool_ids`` mirror the default version.
    """

    skill_id: str
    owner_scope: OwnerScope
    owner_id: str
    tenant_id: str
    team_id: str | None = None
    name: str = Field(min_length=1, max_length=64)
    status: FabricSkillStatus = FabricSkillStatus.DRAFT
    default_version: str | None = None
    description: str | None = None
    seeded: bool = False
    requested_tool_ids: list[str] = Field(default_factory=list)


class FabricSkillVersion(InternalModel):
    """An immutable skill version (behaviour only, never code).

    The SKILL.md fields: ``description`` (what and when, shown to the model
    before activation), ``instructions`` (the body), ``references`` (text files
    under ``references/``), ``requested_tool_ids`` (``allowed-tools``, a request,
    never a grant) and the optional ``license``, ``compatibility`` and
    ``metadata``.
    """

    skill_id: str
    version: str
    digest: str
    description: str = Field(min_length=1, max_length=1024)
    instructions: str
    references: list[dict[str, str]] = Field(default_factory=list)
    requested_tool_ids: list[str] = Field(default_factory=list)
    license: str | None = None
    compatibility: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)


# =============================================================================
# ModelRegistry entity
# =============================================================================


class ModelProfile(InternalModel):
    """An operator-curated model a user can pick."""

    model_profile_id: str
    display_name: str = Field(max_length=120)
    provider_model_id: str
    fallback_provider_model_ids: list[str] = Field(default_factory=list)
    modalities: list[str] = Field(default_factory=list)
    chat: bool = True
    status: ModelStatus = ModelStatus.ACTIVE
    version: int = 1


# =============================================================================
# AuditClient / IdempotencyLedger entities
# =============================================================================


class OutboxRecord(InternalModel):
    """An event written in the same transaction as its state change."""

    event_id: str
    tenant_id: str
    detail_type: str
    detail: dict[str, Any]
    correlation_ids: dict[str, Any]
    performed_by: str
    acting_service: str | None = None
    created_at: str
    published_at: str | None = None


class IdempotencyRecord(InternalModel):
    """One idempotency key and the result it replays."""

    scope: str
    idempotency_key: str = Field(min_length=8, max_length=128)
    tenant_id: str
    request_hash: str
    status: Literal["in-progress", "completed"]
    response_status: int | None = None
    response_ref: str | None = None
    expires_at: str
