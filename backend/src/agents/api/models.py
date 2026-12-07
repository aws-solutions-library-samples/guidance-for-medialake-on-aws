"""Pydantic request models for the Agents Service API.

All request models use camelCase via BaseRequest. Validation at the boundary.

"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator, model_validator

from shared_utilities.models import BaseRequest

#: The two `usage` keys every completion route reads as numbers.
_TOKEN_COUNT_KEYS = ("input_tokens", "output_tokens")


def _validate_token_counts(value: dict[str, Any]) -> dict[str, Any]:
    """Coerce the token counts in a ``usage`` map, or fail at the boundary.

    ``usage`` is an untyped dict, and both completion routes reach into it for
    these two keys. ``invocation_completion`` wraps them in ``int()``, so a value
    of `"abc"` raised ValueError INSIDE the handler and answered 500 for what is a
    malformed request; ``task_completion`` does not, so the same value was
    persisted onto the invocation record AS A STRING, where it later reads as a
    token count that no arithmetic can use. Validated here, once, so both routes
    answer 400 and neither can store a non-number.

    Only these two keys are constrained. Typing the whole dict as
    ``dict[str, int]`` would start rejecting callers that send unrelated
    descriptive keys alongside the counts — something this route has always
    accepted and never read.

    ``bool`` is rejected explicitly because it is a subclass of ``int`` in Python,
    so ``True`` would otherwise pass and be stored as a token count of 1.
    """
    for key in _TOKEN_COUNT_KEYS:
        if key not in value or value[key] is None:
            continue
        raw = value[key]
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            raise ValueError(f"usage.{key} must be a non-negative integer, got {raw!r}")
        try:
            count = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"usage.{key} must be a non-negative integer, got {raw!r}") from exc
        if count < 0:
            raise ValueError(f"usage.{key} must not be negative, got {count}")
        value[key] = count
    return value


class CreateAgentRequest(BaseRequest):
    """Request body for creating a new agent."""

    name: str = Field(..., min_length=1, max_length=255)
    model_id: str = Field(..., min_length=1)
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=10_000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    team_id: str | None = Field(default=None)


class UpdateAgentRequest(BaseRequest):
    """Request body for updating an agent."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    model_id: str | None = Field(default=None, min_length=1)
    instructions: str | None = Field(default=None, max_length=10_000)
    tags: list[str] | None = Field(default=None)
    skill_assignments: list[SkillAssignmentRequest] | None = Field(default=None)
    direct_tool_ids: list[str] | None = Field(default=None)


class SkillAssignmentRequest(BaseRequest):
    """Skill assignment in create/update requests."""

    skill_id: str = Field(..., min_length=1)
    selector: str = Field(default="track-latest", pattern="^(pinned|track-latest)$")
    pinned_version: str | None = Field(default=None)
    assignment_config: dict = Field(default_factory=dict)


class AgentActionRequest(BaseRequest):
    """Request body for lifecycle actions."""

    action: str = Field(..., pattern="^(deploy|enable|disable|deprecate)$")
    revision: int | None = Field(default=None, description="Revision number for rollback")


class CreateSessionRequest(BaseRequest):
    """Request body for creating a session."""

    agent_id: str = Field(..., min_length=1)
    title: str = Field(default="", max_length=255)
    session_id: str | None = Field(default=None, min_length=33, max_length=100)


class SessionPatchRequest(BaseRequest):
    """``SessionPatch``: rename or archive a chat."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["active", "archived"] | None = None


class SendMessageRequest(BaseRequest):
    """Request body for sending a message."""

    content: str = Field(..., min_length=1, max_length=50_000)
    context_payload: dict[str, Any] | None = Field(default=None)


class InvokeAgentRequest(BaseRequest):
    """Request body for invoke registration."""

    session_id: str = Field(..., min_length=1)


class InvocationCompletionRequest(BaseRequest):
    """Request body for the interactive invocation completion callback (internal).

    Carries only what closing out a run needs. It deliberately does NOT finalize
    the turn by writing the assistant message: AgentCore Memory owns interactive
    conversation history (the Strands session manager persists both sides of every
    turn), so a second copy here would fork history into two stores that can
    disagree. The route that did both was removed for having no caller.

    ``usage`` is trusted because this route is SigV4 service-to-service; the
    browser cannot reach it, which is why the numbers can be treated as
    authoritative for billing-adjacent reporting.
    """

    #: Optional: the path now identifies the invocation. Kept for compatibility
    #: and validated against the path when present.
    invocation_id: str | None = Field(default=None, min_length=1)
    tenant_id: str = Field(..., min_length=1)
    status: str = Field(default="completed")
    usage: dict = Field(default_factory=dict)
    duration_ms: int = Field(default=0, ge=0)
    error_message: str | None = Field(default=None)
    #: Ids of the cost facts this turn wrote, from the cost-facts response.
    #:
    #: IDs, not an amount: the server resolves them against the ledger and sums
    #: what it finds. Money on a record anyone can read should state what the
    #: ledger says, not what a caller reported next to it — and the ids make the
    #: two writes joinable, so a run with usage and no facts is visibly
    #: unreconciled instead of needing a job to notice.
    cost_fact_ids: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("usage")
    @classmethod
    def _token_counts_are_counts(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _validate_token_counts(value)


class CreateSkillRequest(BaseRequest):
    """Request body for creating a tenant skill."""

    name: str = Field(..., min_length=1, max_length=255)
    description: str = Field(default="", max_length=2000)
    tool_bindings: list[str] = Field(default_factory=list)
    instructions: str = Field(default="", max_length=50_000)
    assignment_guard: str | None = Field(default=None)
    tags: list[str] = Field(default_factory=list)
    #: Skills arrive disabled; requesting ``enabled`` at creation is the starter
    #: pack's documented exception and is gated on the provisioning scope
    #: ceiling — this service owns that check, not the caller.
    enabled: bool = False
    required_scopes: list[str] = Field(default_factory=list)


class PublishSkillVersionRequest(BaseRequest):
    """Request body for publishing a skill version."""

    instructions: str = Field(..., min_length=1, max_length=50_000)
    tool_bindings: list[str] = Field(default_factory=list)
    manifest: dict = Field(default_factory=dict)


class UpdateSkillOverlayRequest(BaseRequest):
    """Request body for updating Interface Agent skill overlay."""

    add_skill_ids: list[str] = Field(default_factory=list)
    remove_skill_ids: list[str] = Field(default_factory=list)


# ========================================================================
# Server-to-Server Task Invocation
# ========================================================================


class PrepareTaskRequest(BaseRequest):
    """Request body for preparing a task invocation.

    SigV4-authenticated. Called by the pipelines dispatcher or contract harness.
    """

    agent_id: str = Field(..., min_length=1)
    tenant_id: str = Field(..., min_length=1)
    task: dict = Field(
        default_factory=dict
    )  # {instructions, content: [{source, type, data|uri, trusted}]}
    tools_allowed: list[str] | None = Field(default=None)
    correlation_id: str | None = Field(default=None)
    timeout_seconds: int | None = Field(default=300, ge=1, le=3600)
    idempotency_key: str | None = Field(default=None)
    caller_identity: str | None = Field(default=None)
    # Step Functions task token, when the caller is a pipeline agent-task node
    # running under .waitForTaskToken. Persisted on the task registration so the
    # task-completion callback can SendTaskSuccess/Failure to resume the step.
    task_token: str | None = Field(default=None)
    # S3 output coordinates (pipeline agent-task caller). Persisted on the
    # registration so the task-completion callback can write the agent result to
    # the node's output.json and resume the step with its payload_uri — matching
    # the standard node output contract read by downstream steps.
    pipeline_id: str | None = Field(default=None)
    execution_id: str | None = Field(default=None)
    instance_id: str | None = Field(default=None)
    data_bucket: str | None = Field(default=None)


class TaskCompletionRequest(BaseRequest):
    """Request body for task completion callback.

    Internal: called by the Workflow Runtime harness on task finish.
    """

    #: Optional: the path identifies the task. Kept for compatibility and
    #: validated against the path when present.
    invocation_id: str | None = Field(default=None)
    tenant_id: str = Field(...)
    agent_id: str = Field(...)
    correlation_id: str = Field(default="")
    status: str = Field(default="completed")  # completed | failed | timeout | cancelled
    output: dict | None = Field(default=None)  # General output
    verdict: dict | None = Field(default=None)  # {decision, scores, feedback, suggestions}
    usage: dict = Field(default_factory=dict)  # {input_tokens, output_tokens, duration_ms}
    error_message: str | None = Field(default=None)

    @field_validator("usage")
    @classmethod
    def _token_counts_are_counts(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _validate_token_counts(value)


class CostFactInput(BaseRequest):
    """One dimension's consumption, unpriced.

    The runtime reports WHAT it consumed and never what it cost: rates belong to
    the Models domain, and pricing here means an agent can never disagree with
    that domain about what a model costs.

    ``quantity`` stays an open mapping rather than a per-dimension union because
    the required keys differ per dimension (tokens vs vCPU-seconds vs a unit
    count) and the authoritative list lives in ``shared_utilities.cost``. The
    route checks the keys for the declared dimension, so a wrong shape is still a
    400 — validated once, in the place that knows the contract, instead of
    duplicated into a model that would drift from it.
    """

    dimension: str = Field(..., min_length=1, max_length=64)
    quantity: dict[str, Any] = Field(default_factory=dict)


class RecordCostFactsRequest(BaseRequest):
    """Body for ``POST /agents/{agentId}/cost-facts``.

    One request per turn carrying every dimension it consumed, so the whole turn
    is priced against one rate snapshot and shares one correlation.

    ``sessionId`` is required and non-empty because it identifies the unit of
    work: ``fact_id`` is a deterministic hash over it, so without it a retry
    could not be recognised as the same charge and would double-bill.

    ``facts`` has ``min_length=1`` for the same reason a zero-fact request is not
    a no-op worth accepting — it means the caller believes it reported spend and
    did not, which should fail loudly at the boundary rather than return 200.
    """

    session_id: str = Field(..., min_length=1, max_length=256)

    @field_validator("session_id")
    @classmethod
    def _session_id_must_survive_stripping(cls, value: str) -> str:
        """Reject a whitespace-only sessionId, and hand the route the stripped form.

        ``min_length=1`` is checked against the RAW value, so `"   "` passed
        validation and the route's own ``.strip()`` then reduced it to `""` —
        after the boundary, where there is no longer a 400 to give. ``fact_id`` is
        a hash over this value, so an empty one silently collapses every turn in
        the session onto one id and deduplicates real charges away.
        """
        stripped = value.strip()
        if not stripped:
            raise ValueError("sessionId must not be blank")
        return stripped

    #: One entry per dimension the turn consumed. Capped because the route
    #: prices and writes each fact synchronously on the request thread: an
    #: unbounded list is an unbounded number of ledger writes holding the Lambda
    #: open. Eight dimensions exist, and the sibling `cost_fact_ids` caps at 32,
    #: so the two models now agree on how much one turn can carry.
    facts: list[CostFactInput] = Field(..., min_length=1, max_length=32)
    turn_id: str = Field(default="", max_length=256)
    #: The invocation this spend belongs to, so the fact carries the reverse of
    #: the record's ``cost_fact_ids``. Optional: an older runtime does not send
    #: it, and a turn whose spend is attributable to an agent and session is still
    #: worth recording without it.
    invocation_id: str = Field(default="", max_length=256)
    model_id: str = Field(default="", max_length=256)
    region: str = Field(default="", max_length=64)
    agent_version: str = Field(default="", max_length=64)
    runtime_arn: str = Field(default="", max_length=2048)
    #: Observability only — carried onto the emitted event, never priced.
    latency_ms: int = Field(default=0, ge=0)


# =============================================================================
# phase-1 request models. camelCase on the wire via BaseRequest.
# =============================================================================


class ClientTimingsRequest(BaseRequest):
    """``ClientTimings``: the browser's per-run timings."""

    first_token_ms: int = Field(ge=0, le=600000)
    stall_count: int = Field(ge=0, le=100)


class ModelChoiceRequest(BaseRequest):
    """``ModelChoice``: the model a user picks for a chat."""

    model_profile_id: str
    save_as_default: bool = False


class _RunInput(BaseRequest):
    parts: list[dict[str, Any]] = Field(min_length=1)


class RunStartRequest(BaseRequest):
    """``RunStartRequest``: start a chat run.

    ``continuation`` starts the turn that carries the browser's answer to a frontend
    tool (the open canvas's ``canvas_*`` tools): the previous run ended on that call,
    and the model continues from its result. It adds no user message, so it takes no
    ``input``; every other start must carry the user's parts.
    """

    session_id: str
    agent_ref: dict[str, Any] | None = None
    model_profile_id: str | None = None
    input: _RunInput | None = None
    continuation: bool = False

    @model_validator(mode="after")
    def _input_unless_continuation(self) -> RunStartRequest:
        if not self.continuation and self.input is None:
            raise ValueError("input is required unless continuation is true")
        if self.continuation and self.input is not None:
            raise ValueError("a continuation adds no user message; send no input")
        return self


class RunInputRequest(BaseRequest):
    """``RunInput``: resume a paused run or answer an input interrupt."""

    kind: str = Field(pattern="^(approval|authorization|message)$")
    interrupt_id: str | None = None
    parts: list[dict[str, Any]] | None = None


class ActionDecisionRequest(BaseRequest):
    """``ActionDecision``: a user's decision on an action's approval."""

    decision: str = Field(pattern="^(approve|reject)$")
    comment: str | None = Field(default=None, max_length=2000)


class TaskRunRequestModel(BaseRequest):
    """``TaskRunRequest``: start a pipeline task run (the pipeline-node service).

    The tenant is the custom authorizer's (the node's ``X-Tenant-Id``); the
    body's ``tenantId`` must equal it (service_routes_guard). The
    field set matches ``contracts/agent-runtime/task-run-request.schema.json``
    — the fields today's node already sends.
    """

    tenant_id: str
    agent_ref: dict[str, Any]
    task_token: str = Field(min_length=1)
    execution_arn: str
    pipeline_id: str
    node_run_id: str
    task_instructions: str = ""
    task_content: str = ""
    tools_allowed: list[str] = Field(default_factory=list)
    timeout_seconds: int = Field(default=300, ge=1, le=72 * 60 * 60)
    correlation_id: str = ""
    triggered_by: str | None = None
    data_bucket: str | None = None
    parent_run_id: str | None = None
