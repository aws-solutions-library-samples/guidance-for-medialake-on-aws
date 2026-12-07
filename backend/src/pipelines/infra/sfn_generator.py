"""Step Functions ASL Generator — converts ReactFlow graph to ASL JSON.

Translates a pipeline's node/edge DAG into a valid Amazon States Language
definition for AWS Step Functions. This is the INFRA layer — it produces
the ASL dict consumed by ``PipelineProvisioner.create_sfn_state_machine()``.

Supported state types:
    Task     — Lambda invoke (action, integration, compute, ai, transform categories)
    Choice   — conditional branching (conditional-branch node type)
    Parallel — concurrent branches (synthesised per topological wave, and for
               flow-category nodes with an explicit ``flow_type=parallel``)
    Map      — iteration over a collection (flow category with map config)
    Wait     — polling delay (flow category with wait config)
    Pass     — no-op passthrough (flow category default)

Approval nodes generate ``.waitForTaskToken`` Task states for human review.

Execution model — wave-based parallel fan-out
----------------------------------------------

The generator groups nodes into topological *waves* (Kahn levels): every node
in wave *N* depends only on nodes in waves ``< N``. Waves are emitted as a
linear chain of states where:

* a **single-node** wave becomes that node's named state (Task / Choice /
  approval / task_token / flow construct); and
* a **multi-node** feed-forward wave becomes a synthetic ``Parallel`` state
  with one branch per node, so independent nodes run concurrently.

Each wave state's ``Next`` points at the following wave's entry state, so a
wave acts as a barrier — the next wave starts once every branch of the current
wave completes. The synthetic ``Parallel`` uses ``ResultPath: null`` so the
top-level ``$.context`` object survives unchanged across waves.

Pipelines that contain a ``conditional-branch`` node (XOR routing) are emitted
via the sequential + Choice path instead of wave batching, because a Choice's
alternative successors cannot be represented as an AND-parallel wave. Those
pipelines keep the same S3 input contract but do not gain wave fan-out.

S3 input-assembly protocol
-------------------------------

Node data never travels through SFN state — it is exchanged exclusively via
deterministic S3 keys. ``Parameters.Payload`` carries only a ``context``
object; the node middleware assembles inputs from ``context.input_sources``::

    {
        "context": {
            pipeline_id, execution_id, tenant_id, node_id, instance_id,
            version, config, retry_attempt, data_bucket, derived_bucket,
            execution_prefix,
            "input_sources": [{"instance_id", "alias", "handle"}, ...],
            "alias_map": {alias: instance_id, ...}
        }
    }

``input_sources`` lists the node's inbound edges (primary first, then
topological order). The middleware reads each source's output object from
``nodes/{instance_id}/output.json`` and merges them (primary is the base).
A wave-1 node has an empty ``input_sources`` and instead reads its own
``nodes/{instance_id}/input.json``, which the trigger worker seeds at
``StartExecution`` time. ``$.nodes.{id}`` ResultPath / ResultSelector slots
are retained only so a ``conditional-branch`` Choice can inspect
``$.nodes.{id}.routed_to`` — no downstream node reads output data from state.

Error handling:
    - Each Task state gets a Retry block from the node's retry_policy
      (default 3 attempts, 30s initial, 2.0 backoff rate)
    - NON_RETRYABLE_ERRORS are always excluded from retry
    - Each Task state's Catch block routes ``["NodeTimeout", "NodeExecutionError"]``
      to a per-node ``Handle_{instance_id}_Error`` Fail state. For nodes inside a
      synthetic wave ``Parallel`` the handler lives inside that branch's States.
"""

from __future__ import annotations

import json
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from domain.exclusive_outputs import (
    exclusive_handles,
    outcome_handles,
    routed_exclusive_ids,
    timeout_handles,
)
from domain.failure_routes import (
    FailurePlan,
    continue_mode_problems,
    continues_after_failure,
    end_branch_problems,
    ends_branch_on_failure,
    failure_source_id,
    is_failure_edge,
    is_plain_lambda_task,
    plan_failure_routes,
)
from domain.join_policies import JoinPlan, plan_joins
from domain.models import (
    EdgeConfig,
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    PipelineSettings,
)
from domain.native_controls import (
    INTENTIONAL_STOP_ERROR,
    NATIVE_FLOW_TYPES,
    is_native_control,
    native_control_ids,
    resolve_through_controls,
)
from domain.parameter_defaults import with_parameter_defaults
from domain.retry_taxonomy import build_taxonomy_retriers, catch_error_equals
from domain.runtime_config import runtime_configuration
from domain.sequential_plan import END as PLAN_END
from domain.sequential_plan import ParallelRegion, SequentialPlan, plan_sequential
from domain.wait_until import (
    WAIT_MODE_UNTIL,
    UntilReference,
    parse_until_reference,
    parse_wait_timestamp,
)

logger = Logger(child=True)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MAX_ASL_SIZE_BYTES = 256 * 1024  # 256 KB

# Default Lambda ARN placeholder when no real ARN is provided
_DEFAULT_LAMBDA_ARN = "arn:aws:lambda:us-east-1:000000000000:function:placeholder"

# Retry defaults (overridden by node.retry_policy when present)
_DEFAULT_RETRY_INTERVAL_SECONDS = 30
_DEFAULT_RETRY_BACKOFF_RATE = 2.0


@dataclass(frozen=True)
class ResolvedRetry:
    """A step's fallback retrier with every field decided."""

    max_attempts: int
    interval_seconds: int
    backoff_rate: float


# Catch block error list — only these routed to failure handler
#: DEPRECATED module-level alias, retained for any external reference. The
#: authoritative list is :func:`domain.retry_taxonomy.catch_error_equals`;
#: this mirrors it so the two never diverge. (The old value was
#: ``["NodeTimeout", "NodeExecutionError"]`` — ``"NodeTimeout"`` never matched
#: the emitted ``NodeTimeoutError``.)
_CATCH_ERROR_EQUALS: list[str] = catch_error_equals()

#: Error class the async-job completion router raises via ``SendTaskFailure`` when a
#: third-party provider job (MediaConvert, Transcribe, Rekognition, Bedrock, ...)
#: reaches a TERMINAL failed/canceled state.
#:
#: This is deliberately NON-RETRYABLE on an async-job wait state. A retry of
#: ``.waitForTaskToken`` re-registers a wait against the SAME provider job id — it does
#: not resubmit the provider job — so once that job is terminal no further completion
#: event can ever arrive and the execution waits until its (6h default) timeout. That is
#: the hang this constant exists to prevent: a MediaConvert ERROR produced
#: ``TaskFailed(ExternalJobFailed)``, the generic ``States.TaskFailed`` retrier matched
#: it, the state re-waited on the dead job id, and the execution never terminated.
#:
#: Scope note: only this class is forced non-retryable. The router intentionally
#: preserves a CHILD pipeline's own error taxonomy for ``media-lake.nodes`` (e.g.
#: ``NodeThrottledError`` → parent retry), and those classes stay retryable.
_EXTERNAL_JOB_FAILED_ERROR = "ExternalJobFailed"

# Default version stamped into node context when a NodeConfig omits it
_DEFAULT_NODE_VERSION = "1.0.0"

# Categories whose nodes compile to a Lambda-invoking Task state.
_TASK_CATEGORIES: frozenset[NodeCategory] = frozenset(
    {
        NodeCategory.CONTENT_ANALYSIS,
        NodeCategory.CONTENT_GENERATION,
        NodeCategory.MEDIA_PROCESSING,
        NodeCategory.DATA_TRANSFORMATION,
        NodeCategory.ASSET_OPERATIONS,
    }
)

# Node type that compiles to a Choice router (formerly the CONDITION category).
_CONDITIONAL_BRANCH_NODE_TYPE = "conditional-branch"

#: Chunk-first Map/Reduce node — compiles to a three-state
#: chain (prepare Task → Inline Map → finalize Task).
_MAP_ITEMS_NODE_TYPE = "map-items"


def _isolate_map_items(waves: list[list[NodeConfig]]) -> list[list[NodeConfig]]:
    """Split any wave containing a ``map-items`` node so each gets a wave of its own.

    A wave with two or more nodes compiles to a synthetic ``Parallel``, one branch per
    node. A ``map-items`` node cannot live in a branch: it emits a THREE-state chain
    (prepare → Map → finalize) whose ``Catch`` routes to a top-level
    ``Handle_{id}_Error``, and in ASL a Catch inside a Parallel branch may only target a
    state WITHIN that branch. So a map-items node in a shared wave produces a definition
    CreateStateMachine rejects with ``MISSING_TRANSITION_TARGET``.

    Splitting rather than refusing is what lets a Map coexist with a FAN-OUT. Before this,
    the presence of any map-items node forced whole-pipeline sequential emission, and
    sequential emission gives every state exactly one ``Next`` — so a node with three
    outbound edges kept one successor and ORPHANED the other two. Two shipped templates
    failed exactly that way (``news-persona-native-diarization-*``: ``unreachable
    state(s) ['speaker_channels', 'voice_index_prep']`` from the three-way fan-out at
    ``n_cluster``), while the same fan-out compiled fine in the template with no Map.

    **This SERIALISES what it splits, and that is a deliberate trade.** Nodes that shared a
    wave with a map-items node could have run concurrently with it and now run before or
    after it. Sequential order is always VALID where parallel was — the wave was only ever
    an optimisation over a topological order — and the alternative is the whole pipeline
    losing its fan-outs. Order within the split preserves the original wave order, so the
    result stays deterministic.

    Waves with no map-items node are returned untouched, so every pipeline without one
    compiles exactly as before.
    """
    isolated: list[list[NodeConfig]] = []
    for wave in waves:
        if len(wave) == 1 or not any(_state_kind(n) == "map_items" for n in wave):
            isolated.append(wave)
            continue
        # Map-items nodes first, one wave each, then the remainder as one wave. The
        # remainder keeps its Parallel — only the map-items nodes are pulled out.
        others = [n for n in wave if _state_kind(n) != "map_items"]
        for node in [n for n in wave if _state_kind(n) == "map_items"]:
            isolated.append([node])
        if others:
            isolated.append(others)
    return isolated


def _map_processor_ids(nodes: list[NodeConfig]) -> set[str]:
    """Instance ids referenced as map-items processors.

    These nodes execute ONLY inside their Map's ItemProcessor — the compiler
    excludes them from top-level emission, naming, and wave membership.
    """
    ids: set[str] = set()
    for node in nodes:
        if node.node_type != _MAP_ITEMS_NODE_TYPE:
            continue
        processor = node.configuration.get("processor") or {}
        instance_id = str(processor.get("node_instance_id") or "")
        if instance_id:
            ids.add(instance_id)
    return ids


# Human-review decision routing. A ``HUMAN_APPROVAL`` node's
# outbound edges may carry decision-verb handles; each maps to the canonical
# lowercase decision the Review Service returns via SendTaskSuccess (the
# UPPERCASE stub enum does not carry forward). When any such handle is
# wired, the approval node compiles to a ``.waitForTaskToken`` Task **plus** a
# downstream Choice router keyed on ``$.nodes.{id}.decision`` (mirrors the
# conditional-branch Task+Choice shape). Approval nodes with no decision
# handles keep the plain linear ``Next`` (unchanged compilation).
#
# The VALUES are the verbs the Review Service actually sends in ``decision``
# (``reviews.domain.models.DecisionVerb`` plus the timeout worker's ``timed_out``
# and the segmented aggregate ``partially_approved``): ``approve``, ``reject``,
# ``request_changes``. They used to be the STATUS words (``approved``, ...), which
# no callback ever carries, so a wired Approve route could never match. The KEYS
# accept both spellings, since an edge is named after the node's output port.
_APPROVAL_DECISION_HANDLES: dict[str, str] = {
    "approve": "approve",
    "approved": "approve",
    "reject": "reject",
    "rejected": "reject",
    "changes": "request_changes",
    "changes_requested": "request_changes",
    "request_changes": "request_changes",
    "timeout": "timed_out",
    "timed_out": "timed_out",
    "partially_approved": "partially_approved",
    "default": "default",
    # human-review 1.0.x's single ``decision`` output. Wired alone it keeps the linear
    # path (every decision continues there). human-review 1.1.0 has no such output: its
    # ``review_created`` handle is for Wait for Completion off, where no router is built.
    "decision": "default",
}

# Config keys carrying the review SLA (hours) used to derive the approval
# heartbeat safety net (heartbeat = SLA + 1h).
_APPROVAL_SLA_HOURS_KEYS: tuple[str, ...] = ("timeoutHours", "timeout_hours", "sla_hours")

# Extra hours added to the review SLA to form the SFN heartbeat timeout — the
# safety net that fires only if the Review Service's primary timeout callback
# never arrives.
_APPROVAL_HEARTBEAT_SLA_MARGIN_HOURS = 1

# Heartbeat floor for a task_token wait state. Heartbeats for pending async jobs
# come from the stale-job sweeper on a 15-minute schedule
# (async_job_infra.SweeperScheduleRule), so any window shorter than two sweeps
# plus slack expires before the next heartbeat can land. Used as the fallback
# for an unparseable explicit value — a heartbeat is never defaulted onto a wait
# that did not ask for one (see _build_task_token_state).
_TASK_TOKEN_SWEEPER_INTERVAL_SECONDS = 15 * 60
_TASK_TOKEN_MIN_HEARTBEAT_SECONDS = _TASK_TOKEN_SWEEPER_INTERVAL_SECONDS + 300

# Defaults for ecs_fargate states. Unlike a task_token wait — whose heartbeats
# come from an external system that mostly does not send any — an ecs_fargate
# node's container runs OUR runtime adapter, which pumps SendTaskHeartbeat every
# 60 s for the task's whole life. A defaulted heartbeat window is therefore pure
# safety here: it is the only mechanism that fails the state promptly when the
# container never starts (image pull failure, capacity) or dies without
# reporting — otherwise the state would sit silent until TimeoutSeconds.
# 600 s covers the worst realistic cold start (Fargate provisioning + a large
# image pull + the adapter's first 60 s interval) with several beats of slack.
_ECS_FARGATE_DEFAULT_HEARTBEAT_SECONDS = 600
# Same 6 h wall-clock default as task_token waits: container node runtime
# scales with source size, and removing the Lambda ceiling is this pattern's
# entire reason to exist. Per-node knob: configuration.timeout_seconds.
_ECS_FARGATE_DEFAULT_TIMEOUT_SECONDS = 21600
#: Retry for a missed heartbeat on an ecs_fargate state: re-dispatch twice with
#: backoff before routing to the heartbeat handler (see _build_ecs_fargate_state).
_ECS_FARGATE_HEARTBEAT_RETRY: dict[str, Any] = {
    "ErrorEquals": ["States.HeartbeatTimeout"],
    "IntervalSeconds": 30,
    "MaxAttempts": 2,
    "BackoffRate": 2.0,
}


def _coerce_positive_int(value: Any, default: int) -> int:
    """Coerce an ASL Integer field to a positive int, or fall back to default.

    ``TimeoutSeconds``/``HeartbeatSeconds`` are ASL Integer fields, but the
    canvas/preset persists numeric config as strings (``"3600"``) and DynamoDB
    Numbers round-trip as Decimal — either emits a non-integer and fails
    ``UpdateStateMachine`` with ``SCHEMA_VALIDATION_FAILED: Expected value of
    type Integer``.
    """
    try:
        result = int(float(value))
    except (TypeError, ValueError):
        return default
    return result if result > 0 else default


def execution_timeout_seconds(timeout: int | None, states: dict[str, dict]) -> int | None:
    """The run deadline compiled as the state machine's top-level ``TimeoutSeconds``.

    ``timeout`` is the pipeline's ``settings.timeout``. The deadline is that
    value, raised to the longest limit any single step declares: a run cut off
    while one of its own steps is still inside the time that step was given would
    fail a step the pipeline configured as healthy. Shipped templates did exactly
    that while the setting was inert (Default Audio: 1800 s run, 14400 s proxy
    step; the lyrics pipelines: 900 s run, 7200 s transcription wait).

    ``None`` — no deadline — when ``timeout`` is unset, or when a step declares no
    limit at all: a human approval without an SLA, or a wait until a timestamp.
    Those steps wait as long as their own configuration says, which a pipeline-wide
    number must not override (a review queue would lose every item still waiting
    when the deadline passed).
    """
    if timeout is None:
        return None
    longest = 0
    for limit in _step_limits(states):
        if limit is None:
            return None
        longest = max(longest, limit)
    return max(int(timeout), longest)


def _step_limits(states: dict[str, dict]) -> Iterator[int | None]:
    """Each state's own time limit in seconds, ``None`` for a state with none.

    Descends into Parallel branches and Map item processors. A plain Lambda
    Task yields nothing: Lambda bounds it (900 s at most per attempt).
    """
    for state in states.values():
        kind = state.get("Type")
        if kind == "Parallel":
            for branch in state.get("Branches") or []:
                yield from _step_limits(branch.get("States") or {})
        elif kind == "Map":
            processor = state.get("ItemProcessor") or state.get("Iterator") or {}
            yield from _step_limits(processor.get("States") or {})
        elif kind == "Wait":
            # A fixed wait is bounded (delay: 1–900 s); Timestamp/TimestampPath is
            # "until this time", which the step's own configuration chooses.
            yield int(state["Seconds"]) if "Seconds" in state else None
        elif kind == "Task":
            if "TimeoutSeconds" in state:
                yield int(state["TimeoutSeconds"])
            elif "HeartbeatSeconds" in state:
                # An approval with an SLA: the token must come back within it.
                yield int(state["HeartbeatSeconds"])
            elif str(state.get("Resource", "")).endswith(".waitForTaskToken"):
                # An approval with no SLA waits for a person indefinitely.
                yield None


# flow_type values that compile to native Step Functions control states
# (Parallel / Map / Wait / Pass) rather than a Lambda Task. Only an *explicit*
# flow_type selects a control state, so a FLOW-categorised Lambda node such as
# send-email (no flow_type) still compiles to a normal Task. Defined once in
# domain.native_controls, which entry-node seeding shares.
_FLOW_CONSTRUCT_TYPES: frozenset[str] = NATIVE_FLOW_TYPES

#: Task-token nodes compiled with no Retry at all. ``wait-for-callback`` mints a
#: callback URL bound to its task token and sends it out before returning; a Step
#: Functions retry would run with a new token, so the URL already sent could resume
#: nothing and a second one would be sent. The node retries delivery itself.
_SINGLE_ATTEMPT_NODE_TYPES: frozenset[str] = frozenset({"wait-for-callback"})

#: Marks a Wait whose time an earlier step's output holds; never in emitted ASL.
_UNTIL_READ = "__until_read"

#: ``StepFailureHandled`` (``contracts/events/step-failure-handled.schema.json``).
STEP_FAILURE_HANDLED_SOURCE = "media-lake.pipelines"
STEP_FAILURE_HANDLED_DETAIL_TYPE = "StepFailureHandled"

#: The ``Error`` of the Fail state a checked join reaches when no input succeeded.
JOIN_NOT_SATISFIED_ERROR = "JoinNotSatisfied"

#: Fail-state ``Cause`` cap. The manifest bounds code + message far below this;
#: the cap only keeps a hand-edited body from producing an oversize definition.
_MAX_FAIL_CAUSE = 1024


def _is_approval(node: NodeConfig) -> bool:
    """A human-approval gate → callback/approval state (formerly APPROVAL)."""
    return node.execution_pattern == ExecutionPattern.HUMAN_APPROVAL


def _approval_waits(node: NodeConfig) -> bool:
    """True when a HUMAN_APPROVAL node pauses the workflow (waitForCompletion).

    ``waitForCompletion`` (default true) selects the ``.waitForTaskToken`` shape
    that pauses on the review; ``false`` means the node creates the review and
    the workflow continues immediately, so the node compiles to a plain
    Lambda-invoke Task. Only meaningful for approval nodes.
    """
    return bool(node.configuration.get("waitForCompletion", True))


def _is_conditional_branch(node: NodeConfig) -> bool:
    """A conditional-branch node → Choice router (formerly the CONDITION category)."""
    return node.node_type == _CONDITIONAL_BRANCH_NODE_TYPE


def _is_flow_construct(node: NodeConfig) -> bool:
    """A native SFN control construct (Parallel/Map/Wait/Pass).

    Only a FLOW-categorised node carrying an *explicit* ``flow_type`` compiles
    to a control state. A FLOW-categorised Lambda node with no ``flow_type``
    (send-email, generate-items, …) is a real action and must compile to a
    Task — defaulting these to Pass silently skipped their Lambda entirely
    (found live: generate-items compiled to a Pass, so map-items prepare had
    no upstream output to resolve ``items_path`` against).

    Delegates to :func:`domain.native_controls.is_native_control`, which the
    input-source map and entry-node seeding also use.
    """
    return is_native_control(node)


_INVOKE_PIPELINE_NODE_TYPE = "invoke-pipeline"


def _invoke_waits(node: NodeConfig) -> bool:
    """Whether an invoke-pipeline step parks until its children finish."""
    return (node.configuration or {}).get("collection_mode") != "start_each"


def _state_kind(node: NodeConfig) -> str:
    """Classify how a node compiles into Step Functions state(s).

    Returns one of ``approval``, ``task_token``, ``ecs_fargate``,
    ``condition_lambda`` (Task evaluator + Choice router), ``choice`` (Choice
    only), ``flow`` (Parallel/Map/Wait/Pass), or ``task`` (Lambda/AgentCore
    invoke).

    Selection is based on ``execution_pattern`` + ``node_type`` rather than the
    intent category, because a single category (FLOW, REVIEW) now spans multiple
    state kinds — e.g. FLOW holds the conditional-branch router, the native
    control constructs, and Lambda actions like send-email, while REVIEW holds
    both human-approval gates and agentic Task nodes.
    """
    if _is_approval(node):
        # waitForCompletion=false → create-and-continue: a plain Lambda Task,
        # not a .waitForTaskToken pause.
        return "approval" if _approval_waits(node) else "task"
    if node.node_type == _MAP_ITEMS_NODE_TYPE:
        # Chunk-first Map/Reduce: compiles to THREE states
        # — prepare Task → Inline Map → finalize Task.
        return "map_items"
    if node.execution_pattern == ExecutionPattern.TASK_TOKEN:
        # invoke-pipeline "One per item, don't wait" starts its children and returns:
        # nothing will redeem a token, so it is a plain Task (like a non-waiting approval).
        if node.node_type == _INVOKE_PIPELINE_NODE_TYPE and not _invoke_waits(node):
            return "task"
        return "task_token"
    if node.execution_pattern == ExecutionPattern.AGENTCORE:
        return "task_token"  # Agent nodes use async task-token pattern
    if node.execution_pattern in (ExecutionPattern.ECS_FARGATE, ExecutionPattern.AWS_BATCH):
        # Container nodes park on a task token while the work runs on Fargate
        # (or, for aws_batch, on an EC2 GPU instance under AWS Batch): a shared
        # dispatcher Lambda is invoked with .waitForTaskToken, starts the
        # node's task/job, and the container's runtime adapter redeems the
        # token. Distinct from "task_token" because the heartbeat policy is
        # inverted — see _build_ecs_fargate_state. The two patterns compile to
        # the SAME state; the dispatcher reads `context.compute` to pick the
        # API (RunTask vs SubmitJob).
        return "ecs_fargate"
    if _is_conditional_branch(node):
        return "condition_lambda" if node.execution_pattern == ExecutionPattern.LAMBDA else "choice"
    if _is_flow_construct(node):
        return "flow"
    return "task"


def _is_branching(node: NodeConfig) -> bool:
    """True when a node performs XOR routing (a Choice) that breaks wave batching."""
    return _state_kind(node) in {"condition_lambda", "choice"}


def _success_edges(edges: list[EdgeConfig], handler_ids: frozenset[str]) -> list[EdgeConfig]:
    """Edges of the success graph: no failure edges, nothing touching a handler step."""
    return [
        e
        for e in edges
        if not is_failure_edge(e.source_handle)
        and e.source not in handler_ids
        and e.target not in handler_ids
    ]


def _scope_of(states: dict[str, dict], name: str) -> dict[str, dict] | None:
    """The ``States`` map (top level or a Parallel branch) that holds ``name``."""
    if name in states:
        return states
    for state in states.values():
        for branch in state.get("Branches", []) or []:
            found = _scope_of(branch.get("States", {}), name)
            if found is not None:
                return found
    return None


def _branch_of(states: dict[str, dict], name: str) -> dict[str, Any] | None:
    """The Parallel branch (``{StartAt, States}``) holding ``name``; ``None`` at top level."""
    if name in states:
        return None
    for state in states.values():
        for branch in state.get("Branches", []) or []:
            inner = branch.get("States", {})
            if name in inner:
                return branch
            found = _branch_of(inner, name)
            if found is not None:
                return found
    return None


def _retarget(scope: dict[str, dict], old: str, new: str) -> None:
    """Point every transition in ``scope`` that goes to ``old`` at ``new``."""
    for state in scope.values():
        if state.get("Next") == old:
            state["Next"] = new
        if state.get("Default") == old:
            state["Default"] = new
        for rule in state.get("Choices", []) or []:
            if rule.get("Next") == old:
                rule["Next"] = new
        for catch in state.get("Catch", []) or []:
            if catch.get("Next") == old:
                catch["Next"] = new


def _referenced(scope: dict[str, dict], target: str) -> bool:
    """True when any state in ``scope`` transitions to ``target``."""
    for state in scope.values():
        if state.get("Next") == target or state.get("Default") == target:
            return True
        if any(c.get("Next") == target for c in state.get("Choices", []) or []):
            return True
        if any(c.get("Next") == target for c in state.get("Catch", []) or []):
            return True
    return False


def _has_catch_handler(node: NodeConfig) -> bool:
    """True when the node compiles to a state carrying a Catch → Fail handler.

    Task, approval, task-token and condition+lambda states have Catch blocks;
    pure Choice routers and native flow constructs do not. ``map_items``
    compiles to a three-state chain (prepare → Map → finalize) where EVERY
    state's Catch routes to the node's ``Handle_{id}_Error`` — omitting it
    here left all three Catch targets dangling and CreateStateMachine
    rejected the definition with MISSING_TRANSITION_TARGET (found live on
    the first deployed map pipeline).
    """
    return _state_kind(node) in {
        "approval",
        "task_token",
        "ecs_fargate",
        "condition_lambda",
        "task",
        "map_items",
    }


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class AslGenerationError(Exception):
    """Raised when ASL generation fails."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"[{code}] {message}")


# ---------------------------------------------------------------------------
# SfnDefinitionGenerator
# ---------------------------------------------------------------------------


def _jsonata_str(value: str) -> str:
    """``value`` as a JSONata string literal (JSON quoting is valid JSONata)."""
    return json.dumps(value)


class SfnDefinitionGenerator:
    """Converts a ReactFlow node/edge graph into Step Functions ASL.

    ``event_bus_name``: the deployment's EventBridge bus. When set, a step whose
    failure the pipeline tolerates (a join policy, or a failure output in continue
    mode) publishes ``StepFailureHandled`` to it from the state machine. Without it
    (previews, tests) the event is not emitted; nothing else changes.

    ``event_bus_arn``: the EventsV2 bus. When it is a V2 ARN the event goes there
    instead, with an event group and deduplication id like every other publisher.
    """

    def __init__(
        self, *, event_bus_name: str | None = None, event_bus_arn: str | None = None
    ) -> None:
        self._event_bus_name = event_bus_name or None
        # An EventsV2 bus ARN routes StepFailureHandled through the
        # ``aws-sdk:eventbridgev2:putEvents`` integration instead of the classic one.
        self._event_bus_arn = (
            event_bus_arn if event_bus_arn and ":event-busv2/" in event_bus_arn else None
        )
        # The pipeline's ``settings.retry_attempts`` (``None``: unset), set per
        # ``generate()`` call, and each node version's manifest ``max_retries``.
        self._pipeline_retry_attempts: int | None = None
        self._node_max_retries: dict[str, int] = {}
        # ``"{node_type}@{version}"`` -> the version's declared parameters, set per
        # ``generate()`` call (``with_parameter_defaults``).
        self._node_parameters: dict[str, list[dict[str, Any]]] = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def generate(
        self,
        nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        settings: PipelineSettings,
        lambda_arns: dict[str, str] | None = None,
        trigger_aliases: dict[str, str] | None = None,
        node_consumes: dict[str, dict] | None = None,
        node_reuse: dict[str, dict] | None = None,
        node_state: dict[str, dict] | None = None,
        state_context: dict[str, Any] | None = None,
        node_max_retries: dict[str, int] | None = None,
        node_parameters: dict[str, list[dict[str, Any]]] | None = None,
    ) -> dict:
        """Generate a complete ASL definition from a pipeline graph.

        Feed-forward pipelines are emitted with wave-based parallel fan-out
        (multi-node waves become synthetic ``Parallel`` states); pipelines
        containing a ``conditional-branch`` node fall back to sequential +
        Choice emission. Both share the S3 input-assembly protocol described
        in the module docstring.

        Args:
            nodes: All pipeline nodes (triggers are filtered out).
            edges: All pipeline edges.
            settings: The pipeline's settings. ``retry_attempts`` sets every
                      step's fallback retrier and ``timeout`` the run deadline
                      (top-level ``TimeoutSeconds``, see
                      :func:`execution_timeout_seconds`).
            lambda_arns: Mapping of node alias → Lambda function ARN.
                         If not provided, placeholder ARNs are used.
            node_max_retries: Mapping of ``"{node_type}@{version}"`` → the
                manifest's ``max_retries``: the attempts a step gets when neither it
                nor the pipeline sets them.
            node_parameters: Mapping of ``"{node_type}@{version}"`` -> the version's
                declared ``parameters``. Each node's ``context.config`` gets the
                manifest default of every parameter its settings leave out
                (``domain.parameter_defaults``). A version absent from the map gets
                its stored settings only.
            node_consumes: Mapping of ``"{node_type}@{version}"`` → the node's
                manifest ``consumes`` block, supplied by the deploy worker
                (which is what reads the node registry). Baked into each node's
                context so the middleware can resolve the run's subject before
                the handler runs. A node absent from this map declares nothing
                and gets no subject resolved.
            node_state: Mapping of ``"{node_type}@{version}"`` → the node's
                manifest ``state`` block (pipeline).
            state_context: The pipeline half of the compiled ``state`` block
                (``domain.state_settings.compile_state_context``), or ``None`` when
                the pipeline keeps no state. A node with a ``state`` declaration
                gets ``state`` and ``state_group.$`` in its context, and never a
                ``replay`` block.

        Returns:
            A valid ASL definition dict ready for ``CreateStateMachine``.

        Raises:
            AslGenerationError: If the graph is empty or ASL exceeds 256 KB.
        """
        lambda_arns = lambda_arns or {}
        self._pipeline_retry_attempts = settings.retry_attempts
        # ``"{node_type}@{version}"`` -> the manifest's ``max_retries``; a version
        # absent from the map reads as 0.
        self._node_max_retries = dict(node_max_retries or {})
        self._node_parameters = dict(node_parameters or {})
        self._node_consumes = node_consumes or {}
        # Step reuse: ``"{node_type}@{version}"`` -> the version's seeded
        # reuse identity ``{allow_reuse, code_package_digest, runtime,
        # handler_identity}`` from the Nodes catalog. Per VERSION, like
        # ``consumes``: a node can become (non-)deterministic between versions.
        self._node_reuse = node_reuse or {}
        # Pipeline state: per-version declarations and the compiled pipeline
        # context. Stamped into the definition for the reason ``consumes`` is: a
        # manifest edited after deploy must not change a deployed pipeline.
        self._node_state = node_state or {}
        self._state_context = state_context

        # Full alias → instance_id map over ALL nodes (INCLUDING triggers). The
        # per-node ``alias_map`` main bakes into context is built only from a
        # node's inbound edges (for ``node_output(alias)``), which cannot resolve
        # ``{{nodes.<alias>.output.*}}`` references to non-adjacent nodes or to
        # the trigger. The middleware's variable resolver reads this superset
        # (baked as ``aliases``) so cross-node handlebars references resolve
        # regardless of wave topology.
        self._full_alias_map = {n.alias: n.instance_id for n in nodes if n.alias}
        # ``nodes`` reaches us stripped of trigger nodes (the deploy worker passes
        # non_trigger_nodes), so trigger aliases like ``manual_trigger`` are
        # absent. Node configs still reference them
        # (``{{nodes.manual_trigger.output.asset_id}}``) and the resolver falls
        # back to the seeded trigger payload — but only if the alias→instance_id
        # entry exists. Merge caller-supplied trigger aliases so they resolve.
        if trigger_aliases:
            for _alias, _iid in trigger_aliases.items():
                self._full_alias_map.setdefault(_alias, _iid)
        # Which instances are triggers. Only a trigger may stand in its seeded
        # payload for a missing output.json; for any other node a missing output
        # means it did not run, and the reference must fail.
        self._trigger_instance_ids = sorted(
            {iid for iid in (trigger_aliases or {}).values() if iid}
            | {n.instance_id for n in nodes if n.category == NodeCategory.TRIGGER}
        )

        # Filter out trigger nodes — they don't become SFN states
        execution_nodes = [n for n in nodes if n.category != NodeCategory.TRIGGER]

        # Map processor nodes run ONLY inside their Map's ItemProcessor
        # — never as top-level states. Exclude them from
        # emission but keep their configs for chunk-task context baking.
        processor_ids = _map_processor_ids(execution_nodes)
        self._map_processor_nodes = {
            n.instance_id: n for n in execution_nodes if n.instance_id in processor_ids
        }
        execution_nodes = [n for n in execution_nodes if n.instance_id not in processor_ids]

        if not execution_nodes:
            raise AslGenerationError(
                "ASL_001",
                "No execution nodes found — pipeline must have at least one non-trigger node.",
            )

        # Topologically sort the execution nodes — establishes a deterministic
        # ordering used for state naming, wave ordering, and input-source order.
        sorted_nodes = self._topological_sort(execution_nodes, edges)
        order = {n.instance_id: i for i, n in enumerate(sorted_nodes)}

        # Exclusive nodes (send-webhook, tmdb-lookup) with a step on an outcome
        # route like a conditional-branch (domain.exclusive_outputs).
        routed_exclusive = routed_exclusive_ids(sorted_nodes, edges)

        # Build state-name mapping (shared with wave_membership so the
        # step-projection surface names states EXACTLY like the compiler).
        state_names, choice_state_names, used_names = self._state_naming(
            sorted_nodes, routed_exclusive
        )

        # Per-node input sources (inbound edges, primary first). This replaces
        # SFN-state data threading: nodes assemble inputs from S3 using these
        # references.
        alias_by_id = {n.instance_id: n.alias for n in sorted_nodes}
        input_sources_map = self._build_input_sources_map(sorted_nodes, edges, alias_by_id)

        # Human-review decision routing: approval nodes wired with
        # decision-verb handles compile to a Task + Choice router. This XOR
        # routing breaks wave batching exactly like a conditional-branch, so it
        # forces sequential emission. Approval nodes with no decision handles
        # keep their linear ``Next`` and never appear here.
        approval_choice_names = self._build_approval_choice_names(sorted_nodes, edges, used_names)

        # Failure outputs (domain.failure_routes): their handler steps run only on
        # the failing node's Catch path, so the success graph leaves them out and
        # they are emitted next to the failing node afterwards.
        failure_plan = self._failure_plan(
            sorted_nodes, edges, set(approval_choice_names) | routed_exclusive
        )
        handler_ids = failure_plan.handler_ids
        success_nodes = [n for n in sorted_nodes if n.instance_id not in handler_ids]
        success_edges = _success_edges(edges, handler_ids)
        self._rewire_failure_sources(input_sources_map, edges, failure_plan, alias_by_id)

        has_branching = (
            any(_is_branching(n) for n in success_nodes)
            or bool(approval_choice_names)
            or bool(routed_exclusive)
        )

        plan = None
        if has_branching:
            plan = self._sequential_plan(
                success_nodes,
                success_edges,
                set(approval_choice_names) | routed_exclusive,
                parallel=settings.parallel_branches,
            )
        self._check_end_branch(success_nodes, success_edges, plan.regions if plan else ())
        if plan is not None:
            states = self._generate_sequential(
                sorted_nodes=success_nodes,
                edges=success_edges,
                settings=settings,
                lambda_arns=lambda_arns,
                state_names=state_names,
                choice_state_names=choice_state_names,
                input_sources_map=input_sources_map,
                used_names=used_names,
                approval_choice_names=approval_choice_names,
                plan=plan,
                routed_exclusive=routed_exclusive,
            )
            start_at = state_names[plan.start or success_nodes[0].instance_id]
        else:
            waves = _isolate_map_items(self.detect_waves(success_nodes, success_edges))
            states, start_at = self._generate_waves(
                waves=waves,
                edges=success_edges,
                settings=settings,
                lambda_arns=lambda_arns,
                state_names=state_names,
                input_sources_map=input_sources_map,
                order=order,
                used_names=used_names,
            )

        if failure_plan.chains:
            self._attach_failure_paths(
                states,
                failure_plan,
                nodes_by_id={n.instance_id: n for n in sorted_nodes},
                edges=edges,
                state_names=state_names,
                input_sources_map=input_sources_map,
                lambda_arns=lambda_arns,
                settings=settings,
                used_names={*used_names, *choice_state_names.values()},
            )

        join_plan = plan_joins(
            [n for n in success_nodes if n.category != NodeCategory.TRIGGER],
            [(e.source, e.source_handle or "", e.target) for e in edges],
            set(approval_choice_names) | routed_exclusive,
        )
        if join_plan.unsupported:
            problem = join_plan.unsupported[0]
            raise AslGenerationError(
                "ASL_008",
                f"Join policy on '{problem.join}' cannot compile ({problem.reason}"
                + (f": {', '.join(problem.nodes)}" if problem.nodes else "")
                + ").",
            )
        if join_plan.checks or join_plan.continue_on_failure:
            self._attach_joins(
                states,
                join_plan,
                nodes_by_id={n.instance_id: n for n in sorted_nodes},
                state_names=state_names,
                used_names={*used_names, *choice_state_names.values()},
            )

        self._expand_until_reads(
            states, used_names={*used_names, *choice_state_names.values(), *state_names.values()}
        )

        # Assemble the full ASL definition
        asl: dict[str, Any] = {
            "Comment": "Pipeline generated by Media Lake Pipelines Service",
            "StartAt": start_at,
            "States": states,
        }
        timeout_seconds = execution_timeout_seconds(settings.timeout, states)
        if timeout_seconds is not None:
            asl["TimeoutSeconds"] = timeout_seconds

        # Validate size
        self._validate_size(asl)

        return asl

    # ------------------------------------------------------------------
    # State naming (shared by generate() and wave_membership())
    # ------------------------------------------------------------------

    def _state_naming(
        self,
        sorted_nodes: list[NodeConfig],
        routed_exclusive: set[str] | None = None,
    ) -> tuple[dict[str, str], dict[str, str], set[str]]:
        """Compute the deterministic state-name plan for a sorted node list.

        State names (the keys in the ASL ``States`` dict) should be
        human-readable aliases for debugging. When aliases collide we fall
        back to the node's instance_id to preserve uniqueness. Choice router
        states for condition+lambda nodes are pre-uniqued against every name
        already in use.

        Returns:
            ``(state_names, choice_state_names, used_names)`` — instance_id →
            state name, instance_id → Choice router name, and the full set of
            claimed names (the wave namer uniques ``Wave_{i}`` against it).
        """
        state_names: dict[str, str] = {}
        used_names: set[str] = set()
        for node in sorted_nodes:
            name = node.alias if node.alias not in used_names else node.instance_id
            state_names[node.instance_id] = name
            used_names.add(name)

        choice_state_names: dict[str, str] = {}
        routed_exclusive = routed_exclusive or set()
        for node in sorted_nodes:
            if _state_kind(node) == "condition_lambda" or node.instance_id in routed_exclusive:
                unique = self._unique_state_name(
                    f"{state_names[node.instance_id]}__choice", used_names
                )
                choice_state_names[node.instance_id] = unique
                used_names.add(unique)

        return state_names, choice_state_names, used_names

    def naming_plan(
        self,
        nodes: list[NodeConfig],
        edges: list[EdgeConfig],
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
        """The compiler's full state-naming plan for a pipeline definition.

        Mirrors :meth:`generate` exactly — same trigger filtering, topological
        sort, alias naming, Choice-router claims, and approval-router claims —
        so the compiler manifest names states EXACTLY like
        the shipped ASL. Any drift between this plan and the compiled
        definition is caught by ``domain.compiler_manifest`` at deploy time
        (deploy fails), never at enrichment time.

        Returns:
            ``(state_names, choice_state_names, approval_choice_names)`` —
            instance_id → state name, instance_id → condition-router name,
            and instance_id → approval-decision-router name.
        """
        execution_nodes = [n for n in nodes if n.category != NodeCategory.TRIGGER]
        processor_ids = _map_processor_ids(execution_nodes)
        execution_nodes = [n for n in execution_nodes if n.instance_id not in processor_ids]
        if not execution_nodes:
            return {}, {}, {}
        sorted_nodes = self._topological_sort(execution_nodes, edges)
        state_names, choice_state_names, used_names = self._state_naming(
            sorted_nodes, routed_exclusive_ids(sorted_nodes, edges)
        )
        approval_choice_names = self._build_approval_choice_names(sorted_nodes, edges, used_names)
        return state_names, choice_state_names, approval_choice_names

    def wave_membership(
        self,
        nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        settings: PipelineSettings | None = None,
    ) -> dict[str, list[str]]:
        """Map each synthetic wave Parallel state to its member state names.

        This is the authoritative answer to "what tells the run to do a
        wave": nothing in the authored pipeline does. :meth:`detect_waves`
        groups the DAG into topological levels (Kahn), and any level holding
        more than one independent node is compiled into a synthetic
        ``Parallel`` container named ``Wave_{i}`` so those nodes execute
        concurrently. Single-node levels compile to a plain state and never
        appear here.

        Mirrors :meth:`generate` exactly — same trigger filtering, topological
        sort, alias naming, Choice-router name claims, and ``Wave_{i}``
        uniquing — so a projected step name and a computed wave name can never
        drift. Branching (Choice) pipelines compile sequentially and return
        ``{}``, as does any pipeline with no multi-node wave.

        Returns:
            Ordered ``{wave state name: [member state names]}`` — wave order
            and in-wave order match the compiled ASL.
        """
        execution_nodes = [n for n in nodes if n.category != NodeCategory.TRIGGER]
        processor_ids = _map_processor_ids(execution_nodes)
        execution_nodes = [n for n in execution_nodes if n.instance_id not in processor_ids]
        if not execution_nodes:
            return {}
        sorted_nodes = self._topological_sort(execution_nodes, edges)
        if settings is not None and settings.parallel_branches:
            parallel = self._parallel_membership(sorted_nodes, edges)
            if parallel is not None:
                return parallel
        if any(_is_branching(n) for n in sorted_nodes):
            return {}  # sequential emission — no synthetic waves
        if routed_exclusive_ids(sorted_nodes, edges):
            return {}  # an outcome-routed node also forces sequential emission

        state_names, _choice_names, used_names = self._state_naming(sorted_nodes)
        # Failure-path steps are not wave members: mirror generate()'s success graph.
        failure_plan = plan_failure_routes(
            [n.instance_id for n in sorted_nodes],
            [(e.source, e.source_handle or "", e.target) for e in edges],
            set(),
        )
        handler_ids = failure_plan.handler_ids
        # Approval decision routing also forces sequential emission —
        # mirror generate() so a projected step name can never drift from the
        # compiled ASL.
        if self._build_approval_choice_names(sorted_nodes, edges, set(used_names)):
            return {}
        order = {n.instance_id: i for i, n in enumerate(sorted_nodes)}
        success_nodes = [n for n in sorted_nodes if n.instance_id not in handler_ids]
        waves = _isolate_map_items(
            self.detect_waves(success_nodes, _success_edges(edges, handler_ids))
        )
        ordered_waves = [sorted(wave, key=lambda n: order[n.instance_id]) for wave in waves]

        membership: dict[str, list[str]] = {}
        for i, wave in enumerate(ordered_waves):
            if len(wave) == 1:
                continue  # single-node wave → plain state, not a container
            name = self._unique_state_name(f"Wave_{i}", used_names)
            used_names.add(name)
            membership[name] = [state_names[n.instance_id] for n in wave]
        return membership

    def _parallel_membership(
        self, sorted_nodes: list[NodeConfig], edges: list[EdgeConfig]
    ) -> dict[str, list[str]] | None:
        """Wave membership of a branching ``parallelBranches`` pipeline.

        Mirrors :meth:`generate`'s sequential path (naming, routers, failure
        handlers, :meth:`_region_entry_names`). ``None`` when the pipeline does
        not branch, so the caller falls back to the wave mode answer.
        """
        routed_exclusive = routed_exclusive_ids(sorted_nodes, edges)
        state_names, choice_names, used_names = self._state_naming(sorted_nodes, routed_exclusive)
        approval = self._build_approval_choice_names(sorted_nodes, edges, used_names)
        if not (any(_is_branching(n) for n in sorted_nodes) or approval or routed_exclusive):
            return None
        failure_plan = self._failure_plan(sorted_nodes, edges, set(approval) | routed_exclusive)
        handler_ids = failure_plan.handler_ids
        success_nodes = [n for n in sorted_nodes if n.instance_id not in handler_ids]
        plan = self._sequential_plan(
            success_nodes,
            _success_edges(edges, handler_ids),
            set(approval) | routed_exclusive,
            parallel=True,
        )
        claimed = {*used_names, *state_names.values(), *choice_names.values()}
        self._region_entry_names(plan.regions, state_names, claimed)
        membership: dict[str, list[str]] = {}
        for region in plan.regions:
            for index, stage in enumerate(region.stages):
                if len(stage) > 1:
                    membership[self._stage_names[(region.fork, index)]] = [
                        state_names[nid] for branch in stage for nid in branch
                    ]
        return membership

    # ------------------------------------------------------------------
    # Emission strategies
    # ------------------------------------------------------------------

    def _generate_waves(
        self,
        waves: list[list[NodeConfig]],
        edges: list[EdgeConfig],
        settings: PipelineSettings,
        lambda_arns: dict[str, str],
        state_names: dict[str, str],
        input_sources_map: dict[str, list[dict[str, str]]],
        order: dict[str, int],
        used_names: set[str],
    ) -> tuple[dict[str, dict], str]:
        """Emit a linear chain of topological waves with Parallel fan-out.

        Single-node waves become the node's named state; multi-node
        feed-forward waves become a synthetic ``Parallel``. Each wave's
        ``Next`` targets the following wave's entry state.
        """
        # Deterministic ordering within each wave.
        ordered_waves = [sorted(wave, key=lambda n: order[n.instance_id]) for wave in waves]

        # Resolve each wave's entry state name up front so ``Next`` references
        # can point forward to the next wave.
        entry_names: list[str] = []
        for i, wave in enumerate(ordered_waves):
            if len(wave) == 1:
                entry_names.append(state_names[wave[0].instance_id])
            else:
                name = self._unique_state_name(f"Wave_{i}", used_names)
                used_names.add(name)
                entry_names.append(name)

        states: dict[str, dict] = {}
        top_level_nodes: list[NodeConfig] = []

        for i, wave in enumerate(ordered_waves):
            is_last_wave = i == len(ordered_waves) - 1
            next_entry = None if is_last_wave else entry_names[i + 1]

            if len(wave) == 1:
                node = wave[0]
                if _state_kind(node) == "map_items":
                    # THREE states, not one: prepare → Map → finalize. Emitted at the
                    # TOP LEVEL, which `_isolate_map_items` guarantees by giving every
                    # map-items node a wave of its own — a Catch inside a Parallel branch
                    # may only target a state within that branch, and this chain's
                    # handlers are top-level.
                    states.update(
                        self._build_map_items_states(
                            node=node,
                            input_sources=input_sources_map[node.instance_id],
                            state_name=state_names[node.instance_id],
                            lambda_arns=lambda_arns,
                            next_state=next_entry,
                            is_last=is_last_wave,
                            used_names={*state_names.values(), *states.keys()},
                        )
                    )
                else:
                    states[state_names[node.instance_id]] = self._build_state(
                        node=node,
                        edges=edges,
                        input_sources=input_sources_map[node.instance_id],
                        next_state=next_entry,
                        is_last=is_last_wave,
                        lambda_arns=lambda_arns,
                        settings=settings,
                    )
                top_level_nodes.append(node)
            else:
                states[entry_names[i]] = self._build_wave_parallel_state(
                    wave=wave,
                    edges=edges,
                    input_sources_map=input_sources_map,
                    lambda_arns=lambda_arns,
                    settings=settings,
                    state_names=state_names,
                    next_state=next_entry,
                    is_last=is_last_wave,
                )

        # Error handlers for single-node-wave nodes live at the top level;
        # multi-node-wave nodes carry their handlers inside their branch.
        states.update(self._build_error_handler_states(top_level_nodes, state_names))

        return states, entry_names[0]

    def _generate_sequential(
        self,
        sorted_nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        settings: PipelineSettings,
        lambda_arns: dict[str, str],
        state_names: dict[str, str],
        choice_state_names: dict[str, str],
        input_sources_map: dict[str, list[dict[str, str]]],
        used_names: set[str],
        approval_choice_names: dict[str, str] | None = None,
        plan: SequentialPlan | None = None,
        routed_exclusive: set[str] | None = None,
    ) -> dict[str, dict]:
        """Emit a sequential + Choice ASL for pipelines that branch (XOR).

        Each node becomes a top-level state with one ``Next``; ``conditional-branch``
        nodes emit a Task evaluator plus a Choice router keyed on
        ``$.nodes.{id}.routed_to``. A ``HUMAN_APPROVAL`` node wired with
        decision-verb handles emits its ``.waitForTaskToken`` Task plus a downstream
        Choice router keyed on ``$.nodes.{id}.decision``. An exclusive node
        (``domain.exclusive_outputs``) wired by outcome emits its normal Task plus a
        Choice on ``$.nodes.{id}.routed_to``; an outcome with nothing wired ends the
        run. Data still flows via S3 (``input_sources``), not SFN state.

        A non-router node with several successors cannot have several ``Next``
        targets, so ``plan`` (:func:`domain.sequential_plan.plan_sequential`)
        orders them one after another; a node it does not override keeps its
        only successor.
        """
        approval_choice_names = approval_choice_names or {}
        routed_exclusive = routed_exclusive or set()
        adjacency = self._build_adjacency(sorted_nodes, edges, state_names)
        handle_adjacency = self._build_handle_adjacency(
            sorted_nodes, edges, state_names, extra_choice_sources=routed_exclusive
        )
        next_of = plan.next_of if plan else {}
        claimed = {*used_names, *state_names.values(), *choice_state_names.values()}
        regions = plan.regions if plan else ()
        region_next = self._region_successors(regions, edges, state_names)
        fork_entry = self._region_entry_names(regions, state_names, claimed)

        states: dict[str, dict] = {}
        owned: dict[str, dict[str, dict]] = {}
        for i, node in enumerate(sorted_nodes):
            if node.instance_id in region_next:
                next_state = region_next[node.instance_id]
                is_last = False
            elif node.instance_id in fork_entry:
                next_state = fork_entry[node.instance_id]
                is_last = False
            elif node.instance_id in next_of:
                target = next_of[node.instance_id]
                next_state = state_names[target] if target else None
                is_last = next_state is None
            else:
                is_last = i == len(sorted_nodes) - 1
                next_state = adjacency.get(node.instance_id)
            input_sources = input_sources_map[node.instance_id]
            before = set(states)

            if node.instance_id in routed_exclusive:
                states.update(
                    self._build_exclusive_states(
                        node=node,
                        edges=edges,
                        input_sources=input_sources,
                        state_name=state_names[node.instance_id],
                        choice_state_name=choice_state_names[node.instance_id],
                        handle_map=handle_adjacency.get(node.instance_id, {}),
                        lambda_arns=lambda_arns,
                        settings=settings,
                        claimed=claimed,
                    )
                )
            elif _state_kind(node) == "condition_lambda":
                states.update(
                    self._build_condition_states(
                        node=node,
                        input_sources=input_sources,
                        state_name=state_names[node.instance_id],
                        choice_state_name=choice_state_names[node.instance_id],
                        handle_map=handle_adjacency.get(node.instance_id, {}),
                        lambda_arns=lambda_arns,
                    )
                )
            elif node.instance_id in approval_choice_names:
                states.update(
                    self._build_approval_decision_states(
                        node=node,
                        input_sources=input_sources,
                        state_name=state_names[node.instance_id],
                        choice_state_name=approval_choice_names[node.instance_id],
                        handle_map=handle_adjacency.get(node.instance_id, {}),
                        lambda_arns=lambda_arns,
                    )
                )
            elif _state_kind(node) == "map_items":
                states.update(
                    self._build_map_items_states(
                        node=node,
                        input_sources=input_sources,
                        state_name=state_names[node.instance_id],
                        lambda_arns=lambda_arns,
                        next_state=next_state,
                        is_last=is_last,
                        used_names={*state_names.values(), *states.keys()},
                    )
                )
            else:
                states[state_names[node.instance_id]] = self._build_state(
                    node=node,
                    edges=edges,
                    input_sources=input_sources,
                    next_state=next_state,
                    is_last=is_last,
                    lambda_arns=lambda_arns,
                    settings=settings,
                )
            if node.instance_id in region_next:
                mine = {k: states.pop(k) for k in set(states) - before}
                mine.update(
                    self._error_handler_states_for_node(node, state_names[node.instance_id])
                )
                owned[node.instance_id] = mine

        states.update(
            self._build_error_handler_states(
                [n for n in sorted_nodes if n.instance_id not in owned], state_names
            )
        )
        for region in regions:
            self._emit_region(region, owned, states, state_names, claimed)
        return states

    # ------------------------------------------------------------------
    # Parallel regions (settings.parallelBranches; domain.sequential_plan)
    # ------------------------------------------------------------------

    #: ``Next`` a branch node carries when its successor is outside its branch;
    #: :meth:`_emit_region` rewrites it to the stage exit.
    _BRANCH_EXIT = "\x00branch-exit"

    def _region_successors(
        self,
        regions: tuple[ParallelRegion, ...],
        edges: list[EdgeConfig],
        state_names: dict[str, str],
    ) -> dict[str, str]:
        """``Next`` for each node in a region: its in-branch successor, else the exit."""
        out: dict[str, str] = {}
        for region in regions:
            for stage in region.stages:
                for branch in stage:
                    position = {nid: i for i, nid in enumerate(branch)}
                    for nid in branch:
                        inside = sorted(
                            {e.target for e in edges if e.source == nid and e.target in position},
                            key=position.__getitem__,
                        )
                        out[nid] = state_names[inside[0]] if inside else self._BRANCH_EXIT
        return out

    def _region_entry_names(
        self,
        regions: tuple[ParallelRegion, ...],
        state_names: dict[str, str],
        claimed: set[str],
    ) -> dict[str, str]:
        """Name each region's stages; return fork id → first stage entry name.

        A multi-branch stage is a ``Parallel`` named ``Wave_{k}``, ``k`` counting
        such stages across regions in fork order. The names are stored on
        ``self._stage_names`` for :meth:`_emit_region`.
        """
        self._stage_names: dict[tuple[str, int], str] = {}
        forks: dict[str, str] = {}
        k = 0
        for region in regions:
            for index, stage in enumerate(region.stages):
                if len(stage) == 1:
                    name = state_names[stage[0][0]]
                else:
                    name = self._unique_state_name(f"Wave_{k}", claimed)
                    claimed.add(name)
                    k += 1
                self._stage_names[(region.fork, index)] = name
            forks[region.fork] = self._stage_names[(region.fork, 0)]
        return forks

    @staticmethod
    def _rewrite_exits(branch_states: dict[str, dict], exit_name: str | None) -> None:
        """Send every transition that leaves ``branch_states`` to ``exit_name``.

        ``None`` ends the run (the region's join is the end of the run). A Map's
        ``ItemProcessor`` is its own scope and is not descended into.
        """
        local = set(branch_states)

        def target(name: str) -> str | None:
            return name if name in local else exit_name

        for state in branch_states.values():
            if "Next" in state and state["Next"] not in local:
                nxt = target(state["Next"])
                if nxt is None:
                    del state["Next"]
                    state["End"] = True
                else:
                    state["Next"] = nxt
            for rule in state.get("Choices", []) or []:
                if rule.get("Next") not in local and exit_name is not None:
                    rule["Next"] = exit_name
            if "Default" in state and state["Default"] not in local and exit_name is not None:
                state["Default"] = exit_name
            for catch in state.get("Catch", []) or []:
                if catch.get("Next") not in local and exit_name is not None:
                    catch["Next"] = exit_name

    def _emit_region(
        self,
        region: ParallelRegion,
        owned: dict[str, dict[str, dict]],
        states: dict[str, dict],
        state_names: dict[str, str],
        claimed: set[str],
    ) -> None:
        """Place a region's stages: inline for one branch, a ``Parallel`` for several.

        Inside a ``Parallel`` branch every transition to a state outside the
        branch goes to a branch-local ``{entry}__end`` ``Pass`` (``End``), so a
        route that leaves the branch ends the branch; the Parallel then moves to
        the next stage. Catch targets stay in the branch (each node's handlers
        are emitted with it). An unwired outcome already targets the node's own
        ``Succeed`` state, which ends the branch.
        """
        join_name = None if region.join == PLAN_END else state_names[region.join]
        count = len(region.stages)
        for index, stage in enumerate(region.stages):
            following = (
                self._stage_names[(region.fork, index + 1)] if index + 1 < count else join_name
            )
            if len(stage) == 1:
                branch_states: dict[str, dict] = {}
                for nid in stage[0]:
                    branch_states.update(owned[nid])
                self._rewrite_exits(branch_states, following)
                states.update(branch_states)
                continue
            branches: list[dict[str, Any]] = []
            for branch in stage:
                entry = state_names[branch[0]]
                inner: dict[str, dict] = {}
                for nid in branch:
                    inner.update(owned[nid])
                exit_name = self._unique_state_name(f"{entry}__end", {*claimed, *inner})
                claimed.add(exit_name)
                self._rewrite_exits(inner, exit_name)
                inner[exit_name] = {"Type": "Pass", "End": True}
                for nid in branch:
                    node = getattr(self, "_nodes_by_id", {}).get(nid)
                    if node is not None and ends_branch_on_failure(node):
                        self._end_branch_on_failure(
                            inner, node, state_names[nid], exit_name, claimed
                        )
                branches.append({"StartAt": entry, "States": inner})
            parallel: dict[str, Any] = {
                "Type": "Parallel",
                "Branches": branches,
                # Discard branch results; preserve the input (incl. $.context).
                "ResultPath": None,
            }
            if following is None:
                parallel["End"] = True
            else:
                parallel["Next"] = following
            states[self._stage_names[(region.fork, index)]] = parallel

    def _check_end_branch(
        self,
        nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        regions: tuple[ParallelRegion, ...],
    ) -> None:
        """Refuse an ``on_failure: end_branch`` step outside a parallel branch (ASL_006).

        Save validation (PIPE_029) refuses the same shapes first; see
        ``domain.failure_routes.end_branch_problems``. Also records the nodes for
        :meth:`_emit_region`.
        """
        self._nodes_by_id = {n.instance_id: n for n in nodes}
        problems = end_branch_problems(
            self._nodes_by_id, [(e.source, e.target, e.is_primary) for e in edges], regions
        )
        if problems:
            alias = {n.instance_id: n.alias for n in nodes}
            detail = "; ".join(
                f"{alias.get(p.source, p.source)}: {p.reason}"
                + (f" ({', '.join(alias.get(n, n) for n in p.nodes)})" if p.nodes else "")
                for p in problems
            )
            raise AslGenerationError(
                "ASL_006", f"These steps cannot end their branch after failing: {detail}."
            )

    def _end_branch_on_failure(
        self,
        inner: dict[str, dict],
        node: NodeConfig,
        name: str,
        exit_name: str,
        claimed: set[str],
    ) -> None:
        """Make ``node``'s exhausted failure end its branch instead of failing the run.

        Its Catch (after the Retry) becomes ``States.ALL`` → ``{name}__handled``, which
        publishes ``StepFailureHandled`` (``handling: join_tolerated``: the steps after
        the stage run even though it failed) and goes to the branch's ``exit_name``.
        The rest of the branch is skipped. The now unreferenced ``Handle_*_Error``
        Fail state is dropped.
        """
        state = inner[name]
        handled = self._unique_state_name(f"{name}__handled", {*claimed, *inner})
        claimed.add(handled)
        error_path = f"$.nodes.{node.instance_id}.error"
        self._add_handled_failure(
            inner,
            handled,
            node,
            error_path,
            handling="join_tolerated",
            onward={"Next": exit_name},
            claimed={*claimed, *inner},
        )
        state["Catch"] = [
            {"ErrorEquals": ["States.ALL"], "ResultPath": error_path, "Next": handled}
        ]
        handler = f"Handle_{node.instance_id}_Error"
        if handler in inner and not _referenced(inner, handler):
            del inner[handler]

    def _build_wave_parallel_state(
        self,
        wave: list[NodeConfig],
        edges: list[EdgeConfig],
        input_sources_map: dict[str, list[dict[str, str]]],
        lambda_arns: dict[str, str],
        settings: PipelineSettings,
        state_names: dict[str, str],
        next_state: str | None,
        is_last: bool,
    ) -> dict:
        """Build a synthetic ``Parallel`` state for a multi-node wave.

        One branch per node; each branch is terminal (``End: true``) and carries
        its own error-handler Fail state(s). ``ResultPath: null`` discards the
        branch outputs so the top-level ``$.context`` survives to the next wave
        (data is exchanged via S3, never state).
        """
        branches: list[dict[str, Any]] = []
        for node in wave:
            if _is_branching(node):
                # A Choice routes to alternative successors that live outside
                # this branch — it cannot be nested in a wave Parallel.
                raise AslGenerationError(
                    "ASL_004",
                    f"Conditional-branch node '{state_names[node.instance_id]}' cannot "
                    f"share a parallel wave with sibling nodes; author it as its own "
                    f"topological level.",
                )

            node_state = self._build_state(
                node=node,
                edges=edges,
                input_sources=input_sources_map[node.instance_id],
                next_state=None,
                is_last=True,
                lambda_arns=lambda_arns,
                settings=settings,
            )
            branch_states: dict[str, dict] = {state_names[node.instance_id]: node_state}
            branch_states.update(
                self._error_handler_states_for_node(node, state_names[node.instance_id])
            )
            branches.append(
                {
                    "StartAt": state_names[node.instance_id],
                    "States": branch_states,
                }
            )

        state: dict[str, Any] = {
            "Type": "Parallel",
            "Branches": branches,
            # Discard branch results; preserve the input (incl. $.context).
            "ResultPath": None,
        }

        if is_last or next_state is None:
            state["End"] = True
        else:
            state["Next"] = next_state

        return state

    # ------------------------------------------------------------------
    # State builders
    # ------------------------------------------------------------------

    def _build_state(
        self,
        node: NodeConfig,
        edges: list[EdgeConfig],
        input_sources: list[dict[str, str]],
        next_state: str | None,
        is_last: bool,
        lambda_arns: dict[str, str],
        settings: PipelineSettings,  # noqa: ARG002
    ) -> dict:
        """Build the appropriate state dict based on how the node compiles."""
        kind = _state_kind(node)
        if kind == "approval":
            return self._build_approval_state(node, input_sources, next_state, is_last, lambda_arns)
        elif kind == "task_token":
            return self._build_task_token_state(
                node=node,
                retry_policy=self._effective_retry_policy(node),
                lambda_arn=lambda_arns.get(node.alias),
                input_sources=input_sources,
                next_state=next_state,
                is_last=is_last,
            )
        elif kind == "ecs_fargate":
            # The alias resolves to the SHARED ecs-dispatcher Lambda (the
            # deploy worker maps every ecs_fargate alias to it) — the node's
            # own code lives in the container image the dispatcher starts.
            return self._build_ecs_fargate_state(
                node=node,
                retry_policy=self._effective_retry_policy(node),
                lambda_arn=lambda_arns.get(node.alias),
                input_sources=input_sources,
                next_state=next_state,
                is_last=is_last,
            )
        elif kind in ("condition_lambda", "choice"):
            return self._build_choice_state(node, edges, next_state, is_last)
        elif kind == "flow":
            # Native SFN control construct selected by an explicit flow_type.
            flow_type = node.configuration.get("flow_type", "pass")
            if flow_type == "parallel":
                return self._build_parallel_state(node, next_state, is_last)
            elif flow_type == "map":
                return self._build_map_state(node, next_state, is_last)
            elif flow_type == "wait":
                return self._build_wait_state(node, next_state, is_last)
            elif flow_type == "fail":
                # Terminal: a Fail state has neither Next nor End.
                return self._build_fail_state(node)
            else:
                return self._build_pass_state(node, next_state, is_last)
        else:
            # Task: Lambda/AgentCore/Fargate invoke. Covers content/media/data/
            # asset-operations nodes, agentic Review nodes, send-email, and any
            # uncategorised default.
            return self._build_task_state(
                node=node,
                retry_policy=self._effective_retry_policy(node),
                lambda_arn=lambda_arns.get(node.alias),
                input_sources=input_sources,
                next_state=next_state,
                is_last=is_last,
            )

    def _build_task_state(
        self,
        node: NodeConfig,
        retry_policy: ResolvedRetry,
        lambda_arn: str | None,
        input_sources: list[dict[str, str]],
        next_state: str | None,
        is_last: bool,
    ) -> dict:
        """Build a Task state for Lambda invocation using the S3 input protocol.

        * ``Parameters.Payload`` carries only a ``context`` object whose
          ``input_sources`` reference the node's inbound edges — no inline
          payload data and no SFN-state data threading.
        * ``ResultSelector`` strips the Lambda response to
          ``{payload_uri, status, output_uri}``; ``ResultPath`` stores it at
          ``$.nodes.{instance_id}`` (used only for Choice routing, not data).
        * ``Catch`` routes ``NodeTimeout`` / ``NodeExecutionError`` to the
          per-node failure handler.
        * ``Retry`` is always present with node-configured or default values.
        """
        arn = lambda_arn or _DEFAULT_LAMBDA_ARN

        state: dict[str, Any] = {
            "Type": "Task",
            "Resource": "arn:aws:states:::lambda:invoke",
            "Parameters": self._build_task_payload_block(
                node, input_sources, function_name=arn, allow_replay=True
            ),
            "ResultSelector": self._build_task_result_selector(),
            "ResultPath": f"$.nodes.{node.instance_id}",
        }
        # Retry block (always produced for Task states unless max_attempts<=0)
        retry = self._build_retry_block(retry_policy)
        if retry:
            state["Retry"] = retry

        # Catch block — route node-level errors to a terminal handler
        state["Catch"] = self._build_catch_block(node.instance_id)

        # Terminal or chained
        if is_last or next_state is None:
            state["End"] = True
        else:
            state["Next"] = next_state

        return state

    def _build_approval_state(
        self,
        node: NodeConfig,
        input_sources: list[dict[str, str]],
        next_state: str | None,
        is_last: bool,
        lambda_arns: dict[str, str],
    ) -> dict:
        """Build a ``.waitForTaskToken`` Task state for human review nodes.

        Uses the same S3 input protocol as ``_build_task_state`` and adds
        ``taskToken.$`` plus ``input.$`` (the review worker surfaces the full
        state payload to the review UI for context).

        The ResultSelector is ``_build_approval_result_selector``, NOT the
        synchronous-Lambda one. That distinction is the whole correctness of this
        state: for ``.waitForTaskToken`` the Task result IS whatever the caller
        passed as ``SendTaskSuccess``'s ``output``, with no ``{Payload,
        StatusCode}`` envelope — that envelope only exists for a Lambda's own
        synchronous return. Reading ``$.Payload.*`` here named paths the Review
        Service never sends, and a ResultSelector JSONPath that matches nothing is
        a ``States.Runtime`` failure, so the state died the moment a reviewer
        decided. It survived unnoticed because no shipped template puts a review at
        the TOP level — the review-gated identity pipeline fans its review out
        inside a ``map-items`` Map, which compiles down a different path.
        """
        arn = lambda_arns.get(node.alias, _DEFAULT_LAMBDA_ARN)

        payload_block = self._build_task_payload_block(node, input_sources, function_name=arn)
        # ``$$.Task.Token`` is the AWS-correct lookup path — Task.Token lives on
        # the Context Object (``$$``), not the state payload.
        payload_block["Payload"]["taskToken.$"] = "$$.Task.Token"
        payload_block["Payload"]["input.$"] = "$"

        state: dict[str, Any] = {
            "Type": "Task",
            "Resource": "arn:aws:states:::lambda:invoke.waitForTaskToken",
            "Parameters": payload_block,
            "ResultSelector": self._build_approval_result_selector(),
            "ResultPath": f"$.nodes.{node.instance_id}",
        }

        # Safety net: the SFN heartbeat timeout is set to SLA + 1h. The
        # Review Service's per-review EventBridge Scheduler is the primary
        # timeout; the heartbeat only fires if that callback never arrives, and
        # then the workflow error path handles it (Handle_{id}_Error via Catch).
        # Only set when the node declares an SLA — an approval with no SLA config
        # keeps the plain wait (no heartbeat), preserving the linear golden.
        heartbeat_seconds = self._approval_heartbeat_seconds(node)
        if heartbeat_seconds is not None:
            state["HeartbeatSeconds"] = heartbeat_seconds

        # Retry block from node retry policy (with defaults)
        retry_policy = self._effective_retry_policy(node)
        retry = self._build_retry_block(retry_policy)
        if retry:
            state["Retry"] = retry

        state["Catch"] = self._build_catch_block(node.instance_id)

        if is_last or next_state is None:
            state["End"] = True
        else:
            state["Next"] = next_state

        return state

    @staticmethod
    def _approval_heartbeat_seconds(node: NodeConfig) -> int | None:
        """Heartbeat timeout for an approval state: (SLA + 1h) in seconds.

        Reads the review SLA (hours) from the node configuration (``timeoutHours``
        / ``timeout_hours`` / ``sla_hours``) and adds the 1h safety margin.
        Returns ``None`` when no SLA is configured, so the ``.waitForTaskToken``
        state waits without a heartbeat (the primary Scheduler timeout still
        applies) — this keeps SLA-less approvals byte-identical to before.
        """
        for key in _APPROVAL_SLA_HOURS_KEYS:
            raw = node.configuration.get(key)
            if raw is None:
                continue
            try:
                sla_hours = float(raw)
            except (TypeError, ValueError):
                continue
            if sla_hours <= 0:
                continue
            total_hours = sla_hours + _APPROVAL_HEARTBEAT_SLA_MARGIN_HOURS
            return int(total_hours * 3600)
        return None

    def _build_task_token_state(
        self,
        node: NodeConfig,
        retry_policy: ResolvedRetry,
        lambda_arn: str | None,
        input_sources: list[dict[str, str]],
        next_state: str | None,
        is_last: bool,
    ) -> dict:
        """Build a ``.waitForTaskToken`` Task state for async job wait nodes.

        Produces ASL for nodes with ``execution_pattern="task_token"``.
        The state pauses the SFN execution until an external callback invokes
        ``SendTaskSuccess`` or ``SendTaskFailure`` with the injected task token.

        Key differences from ``_build_task_state``:
            - Resource uses ``.waitForTaskToken`` suffix
            - Payload includes ``taskToken.$: "$$.Task.Token"``
            - ``TimeoutSeconds`` from node config, defaulting to 6h;
              ``HeartbeatSeconds`` only when the node configures it explicitly
            - Additional Catch blocks for ``States.HeartbeatTimeout`` and
              ``States.Timeout`` errors
            - ``ResultSelector`` reads fields directly off the root (not
              ``$.Payload.*``): when the state resumes via ``SendTaskSuccess``,
              the callback's ``output`` argument *is* the Task result — it is
              never wrapped in the ``{Payload, StatusCode}`` envelope that a
              synchronous ``lambda:invoke`` produces.
        """
        arn = lambda_arn or _DEFAULT_LAMBDA_ARN

        # Build payload block with taskToken injection
        payload_block = self._build_task_payload_block(node, input_sources, function_name=arn)
        payload_block["Payload"]["taskToken.$"] = "$$.Task.Token"

        # Extract timeout/heartbeat from node configuration with defaults.
        # 21600s (6h) default: transcode time scales with source duration, and
        # feature-length/high-res MediaConvert jobs regularly exceed 2h. The
        # per-pipeline knob is the wait node's `timeout_seconds` config field.
        timeout_seconds = _coerce_positive_int(node.configuration.get("timeout_seconds"), 21600)
        # HeartbeatSeconds is opt-in and deliberately NOT defaulted.
        #
        # The job is already bounded twice: by TimeoutSeconds above, and by the
        # stale-job sweeper failing anything past its `timeout_at`. A defaulted
        # heartbeat therefore adds no safety — it only adds a *second, much
        # shorter* deadline that silently overrides the first. That is exactly
        # how the default video pipeline broke: it asks for 28800s (8h), got a
        # 2100s (35 min) default heartbeat, and every execution died at 35
        # minutes with States.HeartbeatTimeout because the heartbeat window —
        # not the timeout the pipeline actually configured — governed.
        #
        # Tying liveness to a 15-minute cron also means one throttled, cold, or
        # mid-deploy sweep kills a multi-hour transcode that was perfectly
        # healthy. Waits that genuinely want early dead-callback detection set
        # `heartbeat_seconds` explicitly, and that value must stay comfortably
        # above the sweeper's cadence (_TASK_TOKEN_MIN_HEARTBEAT_SECONDS) or it
        # will expire between sweeps.
        heartbeat_seconds = node.configuration.get("heartbeat_seconds")
        if heartbeat_seconds is not None:
            heartbeat_seconds = _coerce_positive_int(
                heartbeat_seconds, _TASK_TOKEN_MIN_HEARTBEAT_SECONDS
            )
            # ASL rejects HeartbeatSeconds >= TimeoutSeconds. Keep the explicit
            # intent where it fits, and drop it entirely rather than emit an
            # invalid state machine when the timeout leaves no room.
            heartbeat_seconds = min(heartbeat_seconds, timeout_seconds - 1)
            if heartbeat_seconds < 1:
                heartbeat_seconds = None

        state: dict[str, Any] = {
            "Type": "Task",
            "Resource": "arn:aws:states:::lambda:invoke.waitForTaskToken",
            "Parameters": payload_block,
            "ResultSelector": self._build_task_token_result_selector(),
            "ResultPath": f"$.nodes.{node.instance_id}",
            "TimeoutSeconds": timeout_seconds,
        }
        if heartbeat_seconds is not None:
            state["HeartbeatSeconds"] = heartbeat_seconds

        # Retry block (consistent with other patterns).
        #
        # A terminal external-job failure must NEVER be retried here. Retrying this
        # state re-registers a wait against the SAME provider job id rather than
        # resubmitting the provider job, so a job that is already terminal can never
        # produce another completion event and the execution hangs until timeout.
        # ASL evaluates Retriers in order and ``MaxAttempts: 0`` means "do not retry",
        # so this entry carves ``ExternalJobFailed`` out of the broader
        # ``States.TaskFailed`` catch-all that the node's retry policy emits.
        #
        # Only emitted when the policy actually produces a retrier: with
        # ``max_attempts=0`` there is no catch-all to guard against, and the state
        # keeps its documented "no Retry block" shape.
        # A single-attempt node registers a wait bound to THIS task token and hands
        # the matching callback URL out before it returns; a retried attempt gets a
        # new token the registered record does not hold, so it is never retried.
        retry = (
            []
            if node.node_type in _SINGLE_ATTEMPT_NODE_TYPES
            else self._build_retry_block(retry_policy)
        )
        if retry:
            state["Retry"] = [
                {"ErrorEquals": [_EXTERNAL_JOB_FAILED_ERROR], "MaxAttempts": 0},
                *retry,
            ]

        # Catch blocks: heartbeat timeout → reconciliation, overall timeout → fail,
        # plus standard node-level error catch
        state["Catch"] = self._build_task_token_catch_block(node.instance_id)

        # Terminal or chained
        if is_last or next_state is None:
            state["End"] = True
        else:
            state["Next"] = next_state

        return state

    @staticmethod
    def _build_task_token_catch_block(instance_id: str) -> list[dict]:
        """Build Catch blocks for task_token states.

        Includes:
        - States.HeartbeatTimeout → reconciliation handler (heartbeat missed)
        - States.Timeout → timeout handler (overall timeout exceeded)
        - ExternalJobFailed → per-node error handler (terminal provider failure)
        - Standard node-level errors → per-node error handler
        """
        return [
            {
                "ErrorEquals": ["States.HeartbeatTimeout"],
                "ResultPath": f"$.nodes.{instance_id}.error",
                "Next": f"Handle_{instance_id}_Heartbeat",
            },
            {
                "ErrorEquals": ["States.Timeout"],
                "ResultPath": f"$.nodes.{instance_id}.error",
                "Next": f"Handle_{instance_id}_Error",
            },
            {
                # A terminal provider failure is a node failure: route it through the
                # node's normal error handler so the step is recorded and surfaced to
                # the UI, instead of propagating as an unhandled Task failure.
                "ErrorEquals": [_EXTERNAL_JOB_FAILED_ERROR],
                "ResultPath": f"$.nodes.{instance_id}.error",
                "Next": f"Handle_{instance_id}_Error",
            },
            {
                "ErrorEquals": catch_error_equals(),
                "ResultPath": f"$.nodes.{instance_id}.error",
                "Next": f"Handle_{instance_id}_Error",
            },
        ]

    def _build_ecs_fargate_state(
        self,
        node: NodeConfig,
        retry_policy: ResolvedRetry,
        lambda_arn: str | None,
        input_sources: list[dict[str, str]],
        next_state: str | None,
        is_last: bool,
    ) -> dict:
        """Build a ``.waitForTaskToken`` Task state for an ECS Fargate node.

        Compiles ``execution_pattern="ecs_fargate"``: the invoked Lambda is
        the SHARED ecs-dispatcher (the deploy worker maps the node's alias to
        it), which starts the node's Fargate task and returns; the state then
        parks on the token until the container's runtime adapter
        (``node_middleware.ecs_entrypoint``) redeems it. The node's wall clock
        is bounded by ``TimeoutSeconds`` — hours, not Lambda's 15 minutes —
        which is the entire point of the pattern.

        Structurally identical to ``_build_task_token_state`` (Resource
        suffix, token injection, root-level ResultSelector, three-way Catch)
        with ONE deliberate inversion: **HeartbeatSeconds is defaulted**, not
        opt-in. The task_token comment explains why defaulting a heartbeat
        onto an external job is wrong — the external system mostly never
        heartbeats, so the window silently overrides the configured timeout.
        Here the opposite holds: our own adapter pumps SendTaskHeartbeat every
        60 s for the task's whole life, so the window never governs a healthy
        run, and it is the only prompt detection for a container that never
        started (image pull failure, capacity) or died mid-run without
        reporting. Without it, such a run sits silent for the full
        TimeoutSeconds.
        """
        arn = lambda_arn or _DEFAULT_LAMBDA_ARN

        payload_block = self._build_task_payload_block(node, input_sources, function_name=arn)
        payload_block["Payload"]["taskToken.$"] = "$$.Task.Token"

        timeout_seconds = _coerce_positive_int(
            node.configuration.get("timeout_seconds"), _ECS_FARGATE_DEFAULT_TIMEOUT_SECONDS
        )
        heartbeat_seconds = _coerce_positive_int(
            node.configuration.get("heartbeat_seconds"), _ECS_FARGATE_DEFAULT_HEARTBEAT_SECONDS
        )
        # ASL rejects HeartbeatSeconds >= TimeoutSeconds; a sub-minute window
        # would race the adapter's 60 s cadence, so drop it instead.
        heartbeat: int | None = min(heartbeat_seconds, timeout_seconds - 1)
        if heartbeat < 60:
            heartbeat = None

        state: dict[str, Any] = {
            "Type": "Task",
            "Resource": "arn:aws:states:::lambda:invoke.waitForTaskToken",
            "Parameters": payload_block,
            "ResultSelector": self._build_task_token_result_selector(),
            "ResultPath": f"$.nodes.{node.instance_id}",
            "TimeoutSeconds": timeout_seconds,
        }
        if heartbeat is not None:
            state["HeartbeatSeconds"] = heartbeat

        # A missed heartbeat on a container node almost always means the task
        # never started: Fargate reports TaskFailedToStart (capacity, an image
        # pull, or CloudWatch Logs throttling CreateLogStream when an ingest burst
        # starts hundreds of tasks at once) to no one, so the token is never
        # redeemed. Re-dispatching is safe — the dispatcher's startedBy guard only
        # suppresses a task that is still PENDING/RUNNING — and is what a
        # transient start failure needs. Without it, a transient start failure fails
        # the step with no retry.
        retry = [dict(_ECS_FARGATE_HEARTBEAT_RETRY), *self._build_retry_block(retry_policy)]
        state["Retry"] = retry

        # Same three-way Catch as task_token — the heartbeat entry is what
        # routes a never-started container to Handle_{id}_Heartbeat once the
        # heartbeat retries above are spent.
        state["Catch"] = self._build_task_token_catch_block(node.instance_id)

        if is_last or next_state is None:
            state["End"] = True
        else:
            state["Next"] = next_state

        return state

    @staticmethod
    def _unique_state_name(base: str, used_names: set[str]) -> str:
        """Return *base*, or *base* with a numeric suffix that avoids collisions.

        Used to derive auxiliary state names (e.g. a Choice router or a wave
        Parallel) that must not collide with — and overwrite — an existing
        state in the States map.
        """
        if base not in used_names:
            return base
        suffix = 2
        while f"{base}_{suffix}" in used_names:
            suffix += 1
        return f"{base}_{suffix}"

    def _build_exclusive_states(
        self,
        node: NodeConfig,
        edges: list[EdgeConfig],
        input_sources: list[dict[str, str]],
        state_name: str,
        choice_state_name: str,
        handle_map: dict[str, str],
        lambda_arns: dict[str, str],
        settings: PipelineSettings,
        claimed: set[str],
    ) -> dict[str, dict]:
        """Task + Choice for an exclusive node routed by outcome.

        The Task is the node's ordinary state (same retries, timeouts and context)
        with ``routed_to`` kept in its ``ResultSelector``. The Choice has one rule
        per wired handle; an outcome with nothing wired goes to a ``Succeed``
        state, so "continue only on match" ends the run cleanly instead of failing
        with ``States.NoChoiceMatched``.
        """
        task = self._build_state(
            node=node,
            edges=edges,
            input_sources=input_sources,
            next_state=choice_state_name,
            is_last=False,
            lambda_arns=lambda_arns,
            settings=settings,
        )
        variable = f"$.nodes.{node.instance_id}.routed_to"
        choice: dict[str, Any] = {
            "Type": "Choice",
            "Choices": [
                {"Variable": variable, "StringEquals": handle, "Next": target}
                for handle, target in sorted(handle_map.items())
            ],
        }
        out: dict[str, dict] = {state_name: task, choice_state_name: choice}
        pair = timeout_handles(node.node_type)
        if pair and not exclusive_handles(node.node_type):
            self._route_timeout(node, task, out, state_name, choice_state_name, pair, claimed)
        else:
            task["ResultSelector"]["routed_to.$"] = "$.Payload.routed_to"
        if outcome_handles(node.node_type, handle_map) - set(handle_map):
            done = self._unique_state_name(f"{state_name}__done", claimed)
            claimed.add(done)
            choice["Default"] = done
            out[done] = {
                "Type": "Succeed",
                "Comment": f"'{node.alias}' took an outcome with no step connected.",
            }
        return out

    def _route_timeout(
        self,
        node: NodeConfig,
        task: dict[str, Any],
        out: dict[str, dict],
        state_name: str,
        choice_state_name: str,
        pair: tuple[str, str],
        claimed: set[str],
    ) -> None:
        """Route a waiting node's callback to ``result`` and its timeout to ``timed_out``.

        The callback resumes the Task with whatever the router sent, so ``routed_to``
        is a constant in the ``ResultSelector``. ``States.Timeout`` is caught by a Pass
        that builds the timeout's output, the node's ``output.json`` is written with it
        (the steps on ``timed_out`` read it like any input), a Pass leaves only
        ``routed_to: timed_out`` in state, and the same Choice routes it. Every other error still goes to the node's
        error handler, so a failed callback still fails the run.
        """
        result_handle, timeout_handle = pair
        iid = node.instance_id
        task["ResultSelector"]["routed_to"] = result_handle
        capture = self._unique_state_name(f"{state_name}__timed_out", claimed)
        claimed.add(capture)
        write = self._unique_state_name(f"{state_name}__timed_out_write", claimed)
        claimed.add(write)
        route = self._unique_state_name(f"{state_name}__timed_out_route", claimed)
        claimed.add(route)
        catches = task.get("Catch") or []
        for catch in catches:
            if catch.get("ErrorEquals") == ["States.Timeout"]:
                catch["Next"] = capture
                break
        else:  # pragma: no cover — task-token states always catch States.Timeout
            catches.insert(
                0,
                {
                    "ErrorEquals": ["States.Timeout"],
                    "ResultPath": f"$.nodes.{iid}.error",
                    "Next": capture,
                },
            )
            task["Catch"] = catches
        timeout_seconds = task.get("TimeoutSeconds")
        out[capture] = {
            "Type": "Pass",
            "Comment": f"'{node.alias}' timed out; route to its {timeout_handle} output.",
            "Parameters": {
                "routed_to": timeout_handle,
                "output": {
                    "data": {
                        "timed_out": True,
                        "timeout_seconds": timeout_seconds,
                        "error.$": f"$.nodes.{iid}.error.Error",
                        "cause.$": f"$.nodes.{iid}.error.Cause",
                    },
                    "source_instance_id": iid,
                    "source_handle": timeout_handle,
                    "artifacts": {},
                },
            },
            "ResultPath": f"$.nodes.{iid}",
            "Next": write,
        }
        out[write] = {
            "Type": "Task",
            "Comment": f"Write the timeout where the steps on {timeout_handle} read it.",
            "Resource": "arn:aws:states:::aws-sdk:s3:putObject",
            "Parameters": {
                "Bucket.$": "$.context.data_bucket",
                "Key.$": (
                    f"States.Format('{{}}nodes/{iid}/output.json', $.context.execution_prefix)"
                ),
                # The object itself: the SDK integration serialises it as JSON.
                # States.JsonToString would store a JSON *string* (quoted).
                "Body.$": f"$.nodes.{iid}.output",
                "ContentType": "application/json",
            },
            "ResultPath": None,
            "Retry": [
                {
                    "ErrorEquals": ["States.ALL"],
                    "IntervalSeconds": 1,
                    "MaxAttempts": 3,
                    "BackoffRate": 2.0,
                }
            ],
            # The timeout steps cannot run without their input: fail as the timeout.
            "Catch": [
                {
                    "ErrorEquals": ["States.ALL"],
                    "ResultPath": None,
                    "Next": f"Handle_{iid}_Error",
                }
            ],
            "Next": route,
        }
        # Only routed_to stays in state; the timeout itself now lives in S3.
        out[route] = {
            "Type": "Pass",
            "Result": {"routed_to": timeout_handle},
            "ResultPath": f"$.nodes.{iid}",
            "Next": choice_state_name,
        }

    def _build_condition_states(
        self,
        node: NodeConfig,
        input_sources: list[dict[str, str]],
        state_name: str,
        choice_state_name: str,
        handle_map: dict[str, str],
        lambda_arns: dict[str, str],
    ) -> dict[str, dict]:
        """Build the two ASL states for a condition+lambda node (CB-3).

        Returns a dict with two entries:

        ``{state_name}`` — Task state that invokes the evaluator Lambda.
            Its ``ResultSelector`` includes ``routed_to.$`` in addition to the
            standard S3 URI fields; its ``Next`` is ``choice_state_name``.

        ``choice_state_name`` — Choice state with one StringEquals rule per
            branch handle from *handle_map*.  The ``default`` handle becomes the
            ASL ``Default`` key; every other handle becomes a rule in ``Choices``.

        Predecessors' ``Next`` should point at ``state_name`` (the Task), not
        at the Choice state — so the entry point is the Task.
        """
        arn = lambda_arns.get(node.alias, _DEFAULT_LAMBDA_ARN)

        # ----------------------------------------------------------------
        # 1. Evaluator Task state
        # ----------------------------------------------------------------
        task_state: dict[str, Any] = {
            "Type": "Task",
            "Resource": "arn:aws:states:::lambda:invoke",
            "Parameters": self._build_task_payload_block(node, input_sources, function_name=arn),
            "ResultSelector": self._build_condition_result_selector(),
            "ResultPath": f"$.nodes.{node.instance_id}",
        }

        # Retry block — use node's retry_policy or defaults
        retry_policy = self._effective_retry_policy(node)
        retry = self._build_retry_block(retry_policy)
        if retry:
            task_state["Retry"] = retry

        # Catch block — same as regular task nodes
        task_state["Catch"] = self._build_catch_block(node.instance_id)

        # The Task always transitions to the Choice state; it is never terminal.
        task_state["Next"] = choice_state_name

        # ----------------------------------------------------------------
        # 2. Choice state — route on $.nodes.{instance_id}.routed_to
        # ----------------------------------------------------------------
        variable = f"$.nodes.{node.instance_id}.routed_to"
        choices: list[dict[str, Any]] = []
        default_target: str | None = None

        # Sort handles for deterministic ASL output
        for handle, target_state in sorted(handle_map.items()):
            if handle == "default":
                default_target = target_state
            else:
                choices.append(
                    {
                        "Variable": variable,
                        "StringEquals": handle,
                        "Next": target_state,
                    }
                )

        choice_state: dict[str, Any] = {
            "Type": "Choice",
            "Choices": choices,
        }
        if default_target is not None:
            choice_state["Default"] = default_target

        return {
            state_name: task_state,
            choice_state_name: choice_state,
        }

    # ------------------------------------------------------------------
    # Human-review decision routing
    # ------------------------------------------------------------------

    def _build_approval_choice_names(
        self,
        sorted_nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        used_names: set[str],
    ) -> dict[str, str]:
        """Map each decision-routed approval node to its Choice router name.

        A ``HUMAN_APPROVAL`` node participates only when at least one of its
        outbound edges carries a recognised decision handle
        (:data:`_APPROVAL_DECISION_HANDLES`) — otherwise it keeps the plain
        linear ``Next`` and is absent from the returned map. Router names are
        uniqued against ``used_names`` (a copy is taken so callers' sets are not
        mutated as a side effect).
        """
        state_names, _choice_names, base_used = self._state_naming(sorted_nodes)
        claimed = set(used_names) | set(base_used)

        node_ids = {n.instance_id for n in sorted_nodes}
        decision_sources: set[str] = set()
        for edge in edges:
            if edge.source not in node_ids or edge.target not in node_ids:
                continue
            handle = (edge.source_handle or "").lower()
            # A router needs at least one decision of its own to route on: a node wired
            # only through `decision` / `default` keeps the plain linear Next (a Choice
            # with an empty Choices list is invalid ASL).
            if _APPROVAL_DECISION_HANDLES.get(handle, "default") != "default":
                decision_sources.add(edge.source)

        result: dict[str, str] = {}
        for node in sorted_nodes:
            if not _is_approval(node) or not _approval_waits(node):
                continue
            if node.instance_id not in decision_sources:
                continue
            router = self._unique_state_name(f"{state_names[node.instance_id]}__decision", claimed)
            claimed.add(router)
            result[node.instance_id] = router
        return result

    def _build_approval_decision_states(
        self,
        node: NodeConfig,
        input_sources: list[dict[str, str]],
        state_name: str,
        choice_state_name: str,
        handle_map: dict[str, str],
        lambda_arns: dict[str, str],
    ) -> dict[str, dict]:
        """Build the ``.waitForTaskToken`` Task + Choice router for an approval.

        The Task resumes via ``SendTaskSuccess`` carrying ``{decision, ...}``;
        ``ResultSelector`` lifts ``decision`` into
        ``$.nodes.{id}.decision`` so the Choice can route on the canonical
        lowercase verb. The Choice maps each wired decision handle to
        its target and defaults ``partially_approved`` to the
        reject route when unmapped and every other unmapped decision to the
        ``default`` route.
        """
        # 1. Approval Task (.waitForTaskToken) — reuse the standard builder, then
        #    override its Next to the Choice router. The ResultSelector needs no
        #    override: `_build_approval_state` now emits the callback-shaped one for
        #    every approval, routed or not, so the two paths cannot drift.
        task_state = self._build_approval_state(
            node,
            input_sources,
            next_state=choice_state_name,
            is_last=False,
            lambda_arns=lambda_arns,
        )

        # 2. Choice router keyed on the aggregate decision verb.
        decision_targets = self._approval_decision_targets(handle_map)
        variable = f"$.nodes.{node.instance_id}.decision"
        choices: list[dict[str, Any]] = []
        for decision in sorted(d for d in decision_targets if d != "default"):
            choices.append(
                {
                    "Variable": variable,
                    "StringEquals": decision,
                    "Next": decision_targets[decision],
                }
            )

        choice_state: dict[str, Any] = {"Type": "Choice", "Choices": choices}
        if "default" in decision_targets:
            choice_state["Default"] = decision_targets["default"]
            return {state_name: task_state, choice_state_name: choice_state}

        # No route for every other decision: end the run, successfully. A reviewer who
        # rejects a pipeline that only wired its Approved output has decided the run should
        # stop there. Without a Default the Choice raised States.NoChoiceMatched, failing a
        # run whose outcome was an ordinary, recorded decision.
        end_state = f"{choice_state_name}__unrouted"
        choice_state["Default"] = end_state
        return {
            state_name: task_state,
            choice_state_name: choice_state,
            end_state: {
                "Type": "Succeed",
                "Comment": "Review decided with no route wired for this decision.",
            },
        }

    @staticmethod
    def _approval_decision_targets(handle_map: dict[str, str]) -> dict[str, str]:
        """Resolve wired decision handles to canonical-decision → target states.

        Applies the defaulting rule: an unmapped ``partially_approved`` falls back
        to the ``reject`` target when one exists. ``handle_map`` maps a node's
        source-handle name → target state name (from ``_build_handle_adjacency``).
        """
        targets: dict[str, str] = {}
        for handle, target_state in handle_map.items():
            decision = _APPROVAL_DECISION_HANDLES.get(handle.lower())
            if decision is not None:
                # First writer wins per canonical decision (handles are unique
                # per node in a well-formed graph; aliases collapse cleanly).
                targets.setdefault(decision, target_state)

        # Partially_approved defaults to the reject path when unmapped.
        if "partially_approved" not in targets and "reject" in targets:
            targets["partially_approved"] = targets["reject"]
        return targets

    @staticmethod
    def _build_approval_result_selector() -> dict[str, Any]:
        """ResultSelector for EVERY approval Task, routed or not.

        The value seen here is the ``SendTaskSuccess`` output — the Review
        Service decision payload, read from the root (no
        ``{Payload, StatusCode}`` envelope for ``.waitForTaskToken``). Lifts
        only the aggregate ``decision`` verb so the downstream Choice can route
        — ``decision`` is the one field guaranteed on every callback;
        selecting optional fields would fail the state when they are absent.

        "Guaranteed" is measured against all three senders, not assumed. Only
        ``reviewId``, ``decision`` and ``revisionCycle`` appear in every one:

        * ``reviews/api/routes/decisions.py`` (a reviewer decides) — sends
          ``status`` too, and ``decidedBy``/``notes``/``purpose``/
          ``identityDecision``/``segmentDecisions`` conditionally;
        * the same file's replay path — makes ``decidedBy`` and ``notes``
          conditional on a decision record existing;
        * ``reviews/workers/reviews_scheduled`` (an SLA expires and auto-decides) —
          sends NO ``status`` at all.

        That last one is why ``status`` is not selected here even though it is the
        obvious partner to ``decision`` and is what the synchronous-Lambda selector
        retains: on the auto-decide path the JSONPath would match nothing, and every
        review that timed out rather than being answered would fail its state instead
        of routing. ``decision`` alone is what all three agree on.
        """
        return {
            "decision.$": "$.decision",
        }

    @staticmethod
    def _build_condition_result_selector() -> dict[str, Any]:
        """ResultSelector for a condition evaluator Task.

        Extends the retained fields with ``routed_to`` so the downstream
        Choice state can inspect ``$.nodes.{id}.routed_to``.
        """
        return {
            "payload_uri.$": "$.Payload.payload_uri",
            "status.$": "$.Payload.status",
            "routed_to.$": "$.Payload.routed_to",
        }

    def _build_choice_state(
        self,
        node: NodeConfig,
        edges: list[EdgeConfig],  # noqa: ARG002
        next_state: str | None,
        is_last: bool,
    ) -> dict:
        """Build a Choice state for conditional branching.

        For V1.0, generates a simplified Choice with a default path.
        Condition rules come from node configuration.
        """
        state: dict[str, Any] = {
            "Type": "Choice",
            "Choices": [],
        }

        # Build choices from node configuration
        conditions = node.configuration.get("conditions", [])
        for condition in conditions:
            choice_rule: dict[str, Any] = {}
            variable = condition.get("variable", "$.status")
            operator = condition.get("operator", "StringEquals")
            value = condition.get("value", "true")
            target = condition.get("next")

            choice_rule["Variable"] = variable
            choice_rule[operator] = value
            if target:
                choice_rule["Next"] = target

            state["Choices"].append(choice_rule)

        # Default path
        if next_state:
            state["Default"] = next_state
        elif is_last:
            # Choice states cannot have End — need a default to a Pass state
            state["Default"] = f"{node.alias}_default"

        return state

    def _build_parallel_state(
        self,
        node: NodeConfig,
        next_state: str | None,
        is_last: bool,
    ) -> dict:
        """Build a Parallel state for concurrent branches.

        For V1.0, generates a simplified Parallel with branch stubs
        from node configuration.
        """
        branches = node.configuration.get("branches", [])
        asl_branches = []
        for branch in branches:
            branch_states = branch.get("states", {})
            start_at = branch.get("start_at", "")
            if branch_states and start_at:
                asl_branches.append({"StartAt": start_at, "States": branch_states})

        # If no branches configured, create a single Pass branch
        if not asl_branches:
            asl_branches = [
                {
                    "StartAt": "PassThrough",
                    "States": {"PassThrough": {"Type": "Pass", "End": True}},
                }
            ]

        state: dict[str, Any] = {
            "Type": "Parallel",
            "Branches": asl_branches,
            "ResultPath": f"$.nodes.{node.instance_id}",
        }

        if is_last or next_state is None:
            state["End"] = True
        else:
            state["Next"] = next_state

        return state

    def _build_map_state(
        self,
        node: NodeConfig,
        next_state: str | None,
        is_last: bool,
    ) -> dict:
        """Build a Map state for iteration over a collection.

        For V1.0, generates a simplified Map state stub.
        """
        items_path = node.configuration.get("items_path", "$.items")
        max_concurrency = node.configuration.get("max_concurrency", 0)

        state: dict[str, Any] = {
            "Type": "Map",
            "ItemsPath": items_path,
            "MaxConcurrency": max_concurrency,
            "ItemProcessor": {
                "ProcessorConfig": {
                    "Mode": "INLINE",
                },
                "StartAt": "ProcessItem",
                "States": {
                    "ProcessItem": {"Type": "Pass", "End": True},
                },
            },
            "ResultPath": f"$.nodes.{node.instance_id}",
        }

        if is_last or next_state is None:
            state["End"] = True
        else:
            state["Next"] = next_state

        return state

    def _build_map_items_states(
        self,
        *,
        node: NodeConfig,
        input_sources: list[dict[str, str]],
        state_name: str,
        lambda_arns: dict[str, str],
        next_state: str | None,
        is_last: bool,
        used_names: set[str],
    ) -> dict[str, dict]:
        """Compile a map-items node to its three-state chain.

        ``{name}`` (prepare Task) → ``{name}__map`` (Inline Map) →
        ``{name}__finalize`` (finalize Task) → successor.

        * Prepare chunks the resolved items ahead of the Map, persists the
          immutable manifest + chunks to S3 and the map identity onto the
          step row, and surfaces ONLY the bounded control block into SFN
          state (bare index array — item payloads never transit state).
        * The Map iterates chunk indexes with the referenced PROCESSOR node's
          Lambda; each iteration's ``ResultPath`` is discarded (outputs live
          in S3 under the map run).
        * Finalize (always executed on the fail-tolerant path) reads
          manifest/outputs/failures from S3, applies ``tolerate_percent``,
          and produces the reduce output.

        Raises :class:`AslGenerationError` on invalid configuration or an
        ineligible/unresolvable processor — a Map that cannot compile safely
        must fail the deploy, never guess (fail-closed).
        """
        from domain.map_config import MapConfigError, parse_map_items_config

        try:
            config = parse_map_items_config(node.configuration)
        except MapConfigError as exc:
            raise AslGenerationError(
                "ASL_MAP_CONFIG", f"map-items node '{state_name}': {exc}"
            ) from exc

        # Resolve the processor node's Lambda + config: the map config
        # references the authored node by instance_id; the processor node was
        # excluded from top-level emission and kept aside by generate().
        processor_node = getattr(self, "_map_processor_nodes", {}).get(config.processor_instance_id)
        processor_alias = next(
            (
                alias
                for alias, iid in getattr(self, "_full_alias_map", {}).items()
                if iid == config.processor_instance_id
            ),
            None,
        )
        if processor_alias is None and processor_node is not None:
            processor_alias = processor_node.alias
        processor_arn = lambda_arns.get(processor_alias or "")
        if not processor_arn or processor_node is None:
            raise AslGenerationError(
                "ASL_MAP_PROCESSOR",
                f"map-items node '{state_name}': processor instance "
                f"'{config.processor_instance_id}' has no provisioned Lambda",
            )

        map_state_name = self._unique_state_name(f"{state_name}__map", used_names)
        used_names.add(map_state_name)
        finalize_state_name = self._unique_state_name(f"{state_name}__finalize", used_names)
        used_names.add(finalize_state_name)
        chunk_state_name = f"{state_name}__chunk"

        map_items_arn = lambda_arns.get(node.alias)
        retry_policy = self._effective_retry_policy(node)

        # --- prepare Task ---------------------------------------------------
        prepare = self._build_task_state(
            node=node,
            retry_policy=retry_policy,
            lambda_arn=map_items_arn,
            input_sources=input_sources,
            next_state=map_state_name,
            is_last=False,
        )
        prepare["Parameters"]["Payload"]["phase"] = "prepare"
        # The bounded control block is the ONLY thing lifted into state.
        prepare["ResultSelector"] = {
            **self._build_task_result_selector(),
            "chunk_indexes.$": "$.Payload.chunk_indexes",
            "chunk_count.$": "$.Payload.chunk_count",
            "map_run_id.$": "$.Payload.map_run_id",
            "manifest_uri.$": "$.Payload.manifest_uri",
        }

        # --- Inline Map -----------------------------------------------------
        # Iteration input = {chunk_index, context, map{...}}; the processor
        # receives its FULL baked node-context (config, identity — dynamic
        # $-refs resolve against the iteration input's context) plus S3-only
        # chunk references, never item payloads.
        #
        # A HUMAN_APPROVAL processor that waits needs the callback shape, exactly
        # as it would at top level. Hard-coding `lambda:invoke` here meant a
        # review node fanned out under map-items got no task token and raised
        # "waitForCompletion is true but no Step Functions task token was
        # injected" on every iteration — the node's own guard firing because the
        # compiler had silently given it the fire-and-forget shape. That is the
        # only way the review-gated identity pipeline is authored (one review per
        # candidate cluster), so the pattern was unreachable in practice.
        #
        # A ``task_token`` processor waits the same way, and for the same reason
        # (one open token per item). This is what lets a per-item ASYNC JOB —
        # a submit node that queues work on the Models Service and parks on the
        # job's completion event — fan out under a Map with no Lambda holding
        # the clock while the job sits in a backlog. The in-process alternative
        # (submit then poll inside one Lambda, ``transcribe-window@1``) fails any
        # window whose job queues past the Lambda's own timeout.
        processor_is_task_token = processor_node.execution_pattern == ExecutionPattern.TASK_TOKEN
        processor_waits_for_callback = (
            _is_approval(processor_node) and _approval_waits(processor_node)
        ) or processor_is_task_token
        chunk_payload: dict[str, Any] = {
            "context": self._build_node_context(processor_node, input_sources=[]),
            "chunk_index.$": "$.chunk_index",
            "map.$": "$.map",
        }
        if processor_waits_for_callback:
            # `$$.Task.Token` is the Context Object, not the state payload. Inside
            # a Map it is the ITERATION's token, which is what makes one review
            # resume one iteration rather than the whole Map.
            chunk_payload["taskToken.$"] = "$$.Task.Token"
        chunk_task: dict[str, Any] = {
            "Type": "Task",
            "Resource": (
                "arn:aws:states:::lambda:invoke.waitForTaskToken"
                if processor_waits_for_callback
                else "arn:aws:states:::lambda:invoke"
            ),
            "Parameters": {
                "FunctionName": processor_arn,
                "Payload": chunk_payload,
            },
            # Ack only — iteration outputs live in S3 under the map run.
            #
            # EXCEPT for a BLOCKING processor. A Lambda processor writes its
            # output.json and then returns, so discarding the ack loses nothing.
            # A `.waitForTaskToken` processor writes output.json *before it
            # suspends* — the thing the iteration actually produced arrives later
            # as the SendTaskSuccess payload, and that payload IS the Task
            # result. Discarding it here threw every reviewer's decision away:
            # the review-gated identity pipeline ran to SUCCEEDED with
            # `skipped_count: 33, overlay_row_count: 0`, because the only
            # document `identity-apply` could find in S3 was the review handle
            # `identity-review` returned on its way into the wait. The callbacks
            # are landed in state here and folded back into the chunk outputs by
            # the finalize phase, which keeps S3 the channel every consumer
            # reads.
            **({} if processor_waits_for_callback else {"ResultPath": None}),
            # A task-token processor's callback is the router's {payload_uri, status}
            # pointer (its data is in S3): keep exactly that, as a top-level wait does.
            **(
                {"ResultSelector": self._build_task_token_result_selector()}
                if processor_is_task_token
                else {}
            ),
            "Retry": self._build_retry_block(retry_policy)
            or [
                {
                    "ErrorEquals": ["NodeThrottledError", "NodeTransientError"],
                    "IntervalSeconds": 2,
                    "MaxAttempts": 3,
                    "BackoffRate": 2.0,
                    "JitterStrategy": "FULL",
                }
            ],
            "End": True,
        }
        if processor_is_task_token:
            # Same policy as a top-level task_token state (_build_task_token_state):
            # TimeoutSeconds from ``timeout_seconds`` (6 h default), heartbeat only
            # when the node asks for one and never below the sweeper's cadence.
            chunk_task["TimeoutSeconds"] = _coerce_positive_int(
                processor_node.configuration.get("timeout_seconds"), 21600
            )
            explicit_heartbeat = processor_node.configuration.get("heartbeat_seconds")
            heartbeat_seconds = (
                None
                if explicit_heartbeat is None
                else _coerce_positive_int(explicit_heartbeat, _TASK_TOKEN_MIN_HEARTBEAT_SECONDS)
            )
            if heartbeat_seconds is not None and heartbeat_seconds >= chunk_task["TimeoutSeconds"]:
                heartbeat_seconds = None
        else:
            heartbeat_seconds = (
                self._approval_heartbeat_seconds(processor_node)
                if processor_waits_for_callback
                else None
            )
        if heartbeat_seconds is not None:
            # Same safety net as a top-level approval: the Review Service's
            # per-review Scheduler is the primary timeout and this only fires if
            # that callback never arrives. Without it a lost callback hangs the
            # iteration until the execution's own limit, which for a review-gated
            # pipeline is effectively forever.
            chunk_task["HeartbeatSeconds"] = heartbeat_seconds
        if config.failure_mode == "tolerate":
            # A failed chunk wrote its durable failure.json (middleware error
            # path); the Map continues and finalize applies tolerate_percent.
            failed_pass_name = f"{chunk_state_name}_failed"
            item_states: dict[str, Any] = {
                chunk_state_name: {
                    **chunk_task,
                    "End": True,
                    "Catch": [
                        {
                            "ErrorEquals": ["States.ALL"],
                            "ResultPath": None,
                            "Next": failed_pass_name,
                        }
                    ],
                },
                failed_pass_name: {"Type": "Pass", "ResultPath": None, "End": True},
            }
        else:
            item_states = {chunk_state_name: chunk_task}

        map_state: dict[str, Any] = {
            "Type": "Map",
            "ItemsPath": f"$.nodes.{node.instance_id}.chunk_indexes",
            "MaxConcurrency": config.max_concurrency,
            "ItemSelector": {
                "chunk_index.$": "$$.Map.Item.Value",
                "context.$": "$.context",
                "map.$": f"$.nodes.{node.instance_id}",
            },
            "ItemProcessor": {
                "ProcessorConfig": {"Mode": "INLINE"},
                "StartAt": chunk_state_name,
                "States": item_states,
            },
            # Iteration acks are discarded — S3 is the output channel. A BLOCKING
            # processor is the exception: its decisions only exist as callback
            # payloads, so they are landed here for the finalize phase to fold
            # into the chunk outputs.
            #
            # This is the one place map-items lets iteration output into state, so
            # the bound matters: `max_iterations` caps the fan-out (200 in the
            # shipped review template) and a decision is a few hundred bytes, so
            # the array stays well inside the 256KB state limit. Exceeding it
            # fails the execution with `States.DataLimitExceeded` — loud, and at
            # the extreme of an operator-set knob — rather than dropping
            # decisions, which is the failure this whole branch replaces.
            **(
                {"ResultPath": f"$.nodes.{node.instance_id}.callbacks"}
                if processor_waits_for_callback
                else {"ResultPath": None}
            ),
            "Next": finalize_state_name,
            "Catch": self._build_catch_block(node.instance_id),
        }

        # --- finalize Task ---------------------------------------------------
        finalize = self._build_task_state(
            node=node,
            retry_policy=retry_policy,
            lambda_arn=map_items_arn,
            input_sources=input_sources,
            next_state=next_state,
            is_last=is_last,
        )
        finalize["Parameters"]["Payload"]["phase"] = "finalize"
        finalize["Parameters"]["Payload"]["map.$"] = f"$.nodes.{node.instance_id}"

        return {
            state_name: prepare,
            map_state_name: map_state,
            finalize_state_name: finalize,
        }

    def _build_wait_state(
        self,
        node: NodeConfig,
        next_state: str | None,
        is_last: bool,
    ) -> dict:
        """Build a Wait state for deterministic delays (delay node).

        ``mode: until`` (delay 1.1.0) waits until a fixed RFC 3339 timestamp
        (``domain.wait_until``); otherwise the wait is a duration.

        Accepts the delay node's ``seconds`` (canonical) or the legacy
        ``wait_seconds``; clamped to the 1–900s contract so a misconfigured
        node can never park an execution for hours.
        """
        if node.configuration.get("mode") == WAIT_MODE_UNTIL:
            # delay 1.1.0: a fixed date and time. Save validation (PIPE_026) checks
            # it; a stored body that skipped validation must not compile to a
            # Wait Step Functions rejects at deploy or never finishes.
            until = str(node.configuration.get("until") or "").strip()
            reference = parse_until_reference(until)
            if reference is not None:
                # delay 1.2.0: the time comes from an earlier step's output. Marked
                # here, expanded into read → keep → Wait by _expand_until_reads once
                # every state exists (see domain.wait_until).
                source = self._full_alias_map.get(reference.alias)
                if not source:
                    raise AslGenerationError(
                        "ASL_007",
                        f"'{node.alias}' waits until a time from '{reference.alias}', "
                        "which is not a step in this pipeline.",
                    )
                state = {"Type": "Wait", _UNTIL_READ: (source, reference.path)}
                if is_last or next_state is None:
                    state["End"] = True
                else:
                    state["Next"] = next_state
                return state
            try:
                parse_wait_timestamp(until)
            except ValueError as exc:
                raise AslGenerationError("ASL_007", f"'{node.alias}': {exc}.") from None
            state: dict[str, Any] = {"Type": "Wait", "Timestamp": until}
            if is_last or next_state is None:
                state["End"] = True
            else:
                state["Next"] = next_state
            return state

        raw = node.configuration.get("seconds", node.configuration.get("wait_seconds", 10))
        try:
            seconds = int(raw)
        except (TypeError, ValueError):
            seconds = 10
        seconds = max(1, min(seconds, 900))

        state: dict[str, Any] = {
            "Type": "Wait",
            "Seconds": seconds,
        }

        if is_last or next_state is None:
            state["End"] = True
        else:
            state["Next"] = next_state

        return state

    def _build_fail_state(self, node: NodeConfig) -> dict:
        """Build the Fail state a ``fail-execution`` node compiles to.

        ``Error`` is always :data:`INTENTIONAL_STOP_ERROR`; the node's code and
        message form the ``Cause``. Both are static in version 1 (the manifest
        refuses ``{{…}}``), so nothing here reads the execution's data.
        """
        code = str(node.configuration.get("code") or "STOPPED").strip() or "STOPPED"
        message = str(node.configuration.get("message") or "").strip()
        cause = f"{code}: {message}" if message else code
        return {
            "Type": "Fail",
            "Comment": f"'{node.alias}' stopped the run on purpose.",
            "Error": INTENTIONAL_STOP_ERROR,
            "Cause": cause[:_MAX_FAIL_CAUSE],
        }

    def _build_pass_state(
        self,
        node: NodeConfig,
        next_state: str | None,
        is_last: bool,
    ) -> dict:
        """Build a Pass state (no-op passthrough)."""
        state: dict[str, Any] = {
            "Type": "Pass",
            "ResultPath": f"$.nodes.{node.instance_id}",
        }

        if is_last or next_state is None:
            state["End"] = True
        else:
            state["Next"] = next_state

        return state

    # ------------------------------------------------------------------
    # Payload block / context builders (S3 input-assembly protocol)
    # ------------------------------------------------------------------

    def _build_task_payload_block(
        self,
        node: NodeConfig,
        input_sources: list[dict[str, str]],
        function_name: str,
        *,
        allow_replay: bool = False,
    ) -> dict[str, Any]:
        """Build ``Parameters`` for a Lambda-invoke Task state.

        ``allow_replay`` is set only by plain Lambda Task states. Approval, task-token,
        ECS and condition evaluators never get a ``replay`` block: their result shapes
        (task tokens, ``routed_to``) are not something a reused output reproduces.

        The returned dict has two top-level keys:

        - ``FunctionName`` — the target Lambda ARN
        - ``Payload`` — an object carrying only a ``context`` block. Input data
          is assembled by the node middleware from ``context.input_sources``
          (deterministic S3 keys), not threaded through SFN state.
        """
        payload: dict[str, Any] = {"context": self._build_node_context(node, input_sources)}
        # A state node is never reused: state is not part of the step identity, so a
        # reused step would skip its state writes or return an output computed
        # against different state (advice PIPE_040).
        replay = (
            self._replay_block(node) if allow_replay and not self._state_declaration(node) else None
        )
        if replay is not None:
            payload["replay"] = replay
        return {"FunctionName": function_name, "Payload": payload}

    def _replay_block(self, node: NodeConfig) -> dict[str, Any] | None:
        """The ``replay`` block for a reuse-eligible node, or ``None``.

        Eligible means the pinned version's catalog record says ``allow_reuse``
        (``deterministic: true`` and an executing pattern) and carries a code
        digest. The node middleware reads it: it computes the step's identity from
        the resolved config, the declared inputs and the subject's content hash,
        looks up the asset-centric replay pointer, and on a hit completes the step
        by reference without running the handler. On a miss it runs the
        handler and advances the pointer.

        Deciding inside the node's own invocation needs no extra states, so it
        works identically at the top level, inside a wave's Parallel branch and on
        a conditional path.
        """
        meta = self._node_reuse.get(f"{node.node_type}@{node.version or _DEFAULT_NODE_VERSION}")
        if not meta or not meta.get("allow_reuse") or not meta.get("code_package_digest"):
            return None
        # A step that routes on its outcome is never reused: the reused response
        # carries no ``routed_to``, so its Choice would have nothing to route on.
        if exclusive_handles(node.node_type):
            return None
        # Nor is a map orchestrator. Its prepare Task lifts chunk_indexes and
        # manifest_uri from the LIVE response into state for the Map; a reused
        # response carries only payload_uri, so the Map would fail to start.
        # The per-item processor keeps its own reuse.
        if node.node_type == _MAP_ITEMS_NODE_TYPE:
            return None
        return {
            "allow_reuse": True,
            "code_package_digest": str(meta["code_package_digest"]),
            "runtime": str(meta.get("runtime") or ""),
            "handler_identity": str(meta.get("handler_identity") or ""),
        }

    def _state_declaration(self, node: NodeConfig) -> dict[str, Any]:
        """The node's pinned-version ``state`` declaration (``{}`` = keeps no state)."""
        node_state = getattr(self, "_node_state", {}) or {}
        return node_state.get(f"{node.node_type}@{node.version or _DEFAULT_NODE_VERSION}") or {}

    def _state_fields(self, node: NodeConfig) -> dict[str, Any]:
        """``state`` + ``state_group.$`` for a state node; ``{}`` for every other node.

        ``state_group`` is read from the execution input because it is per execution;
        every start path writes ``context.state_group`` (``""`` when the start has
        none), since a missing ``.$`` path fails the state with ``States.Runtime``.
        A node whose only slots are ``optional`` and whose pipeline does not keep the
        pipeline scope gets ``{}`` too: it runs without state.
        """
        declaration = self._state_declaration(node)
        context = getattr(self, "_state_context", None)
        if not declaration or not context:
            return {}
        from domain.state_settings import (  # noqa: PLC0415
            compile_node_state,
            node_block_keeps_state,
        )

        block = compile_node_state(
            context, declaration, (node.configuration or {}).get("state_documents")
        )
        if not node_block_keeps_state(block):
            return {}
        return {"state": block, "state_group.$": "$.context.state_group"}

    def _build_node_context(
        self,
        node: NodeConfig,
        input_sources: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Emit the shared ``context`` block for a node's Payload.

        Static fields (``node_id``, ``instance_id``, ``version``, ``config``,
        ``input_sources``, ``alias_map``) are baked into the ASL at deploy time;
        dynamic fields read from the SFN state payload (``$``) or the context
        object (``$$``). ``input_sources`` lists inbound edges (primary first);
        ``alias_map`` lets the middleware resolve ``node_output(alias)`` to a
        source instance_id.
        """
        alias_map: dict[str, str] = {}
        for source in input_sources:
            alias_map.setdefault(source["alias"], source["instance_id"])

        return {
            # The pipeline UUID from the StartExecution input's context block
            # (seeded by the trigger worker / test runner). NOT
            # ``$$.StateMachine.Name`` — that is a display name
            # (``{prefix}-pipeline-{uuid}``), and middleware that derives S3
            # keys or service calls from ``pipeline_id`` would miss the
            # execution prefix the trigger worker seeded.
            "pipeline_id.$": "$.context.pipeline_id",
            "execution_id.$": "$$.Execution.Name",
            # The execution's ARN, which is a DIFFERENT fact from its name and cannot be
            # derived from one: the ARN needs the state-machine name too, and a node knows
            # only its pipeline id (the SFN name is a display name derived separately).
            #
            # Present so a node can read its OWN execution — `pipeline-usage-tracking`
            # calls `GetExecutionHistory` to price the run per state, which is what m2cv6's
            # StateUsageTracking does with the same `$$.Execution.Id`. Emitted for every
            # task rather than special-cased for one node: the payload block is built once
            # for all of them, and a per-node exception here is a second place for the
            # payload shape to drift.
            "execution_arn.$": "$$.Execution.Id",
            "tenant_id.$": "$.context.tenant_id",
            # The SFN state name this node compiled to. Read from the context
            # object at runtime so it stays correct inside a wave ``Parallel``
            # branch (where the branch state name — not the top-level wave — is
            # what the step projection keys on). Without it the node middleware
            # cannot name its own step, so the NodeRun events it emits carry no
            # ``step_name`` and the step-I/O ingest consumer can only write the
            # node-run pointer — leaving every step row without a
            # ``node_instance_id`` / ``log_group`` and every per-step log query
            # unresolvable.
            "step_name.$": "$$.State.Name",
            # Redrive epoch (0 on a first run) — the attempt discriminator the
            # step rows are keyed by. Both the lifecycle writer and
            # the I/O writer MUST agree on this value or they land on different
            # ATTEMPT# rows and each row is half-populated.
            "redrive_epoch.$": "$$.Execution.RedriveCount",
            "node_id": node.node_type,
            "instance_id": node.instance_id,
            "version": node.version or _DEFAULT_NODE_VERSION,
            # Its parameters only: the canvas's bookkeeping keys stay out. A
            # parameter the settings leave out gets its manifest default, the value
            # the settings panel showed for it.
            "config": with_parameter_defaults(
                runtime_configuration(node.configuration),
                self._node_parameters.get(
                    f"{node.node_type}@{node.version or _DEFAULT_NODE_VERSION}"
                ),
            ),
            "input_sources": input_sources,
            "alias_map": alias_map,
            # Full alias → instance_id map over ALL nodes (incl. the trigger) so
            # the middleware's variable resolver can resolve
            # ``{{nodes.<alias>.output.*}}`` to any node, not just inbound
            # edges.
            "aliases": getattr(self, "_full_alias_map", {}),
            # Trigger instance ids: the only nodes whose missing output.json the
            # resolver may replace with the seeded trigger payload.
            "trigger_instances": getattr(self, "_trigger_instance_ids", []),
            # The node's declared asset contract, copied from its registered
            # manifest at COMPILE time. The middleware reads this to know what
            # representation to resolve for the run's subject before the handler
            # runs, so a handler never has to find bytes for itself.
            #
            # Stamped into the definition rather than looked up at runtime for
            # three reasons: the Lambda would otherwise need a nodes-service
            # round trip on every invocation; a manifest edited after deploy
            # would silently change a deployed pipeline's behaviour; and the
            # compiled definition becomes self-describing about what each step
            # required, which is what makes a failed resolve diagnosable from
            # the definition alone.
            "consumes": self._node_consumes.get(
                f"{node.node_type}@{node.version or _DEFAULT_NODE_VERSION}", {}
            ),
            # The run's SUBJECT — what the pipeline is acting on. Threaded from
            # the StartExecution input so EVERY node sees the same referent,
            # not just the entry nodes the trigger worker seeded an input.json
            # for. This is the field that replaces each node reverse-engineering
            # a subject out of whatever its upstream happened to emit.
            "subject_assets.$": "$.context.input_subjects",
            # Pipeline state: only on nodes that declare it.
            **self._state_fields(node),
            # The run's correlation id, from the StartExecution input the trigger
            # worker built. Without this every node middleware minted its OWN
            # correlation (``resolve_correlation_id`` falls back to a fresh UUID),
            # every event a node's API call caused carried that random id, and a
            # consumer pipeline started by such an event joined a story of one —
            # found live: producer and consumer of the same asset under two
            # unrelated correlation ids, every compound-trigger edge unresolved.
            "correlation_id.$": "$.context.correlation_id",
            "retry_attempt.$": "$$.State.RetryCount",
            "data_bucket.$": "$.context.data_bucket",
            "derived_bucket.$": "$.context.derived_bucket",
            "execution_prefix.$": "$.context.execution_prefix",
            # Which container tier runs this node. Only the shared dispatcher
            # reads it — it is what tells an aws_batch node's state (identical
            # to an ecs_fargate one) to SubmitJob instead of RunTask. Baked at
            # compile time from the catalog-overlaid execution pattern.
            **(
                {"compute": "aws_batch"}
                if node.execution_pattern == ExecutionPattern.AWS_BATCH
                else {}
            ),
        }

    @staticmethod
    def _build_task_result_selector() -> dict[str, Any]:
        """Strip the Lambda response to the fields retained in ``$.nodes.{id}``.

        Kept for observability only — downstream nodes read their inputs from
        S3 (``context.input_sources``), never from SFN state.
        """
        return {
            "payload_uri.$": "$.Payload.payload_uri",
            "status.$": "$.Payload.status",
        }

    @staticmethod
    def _build_task_token_result_selector() -> dict[str, Any]:
        """Strip the callback result down to the fields retained in state.

        For ``.waitForTaskToken`` states the value seen here is whatever the
        external caller passed as ``SendTaskSuccess``'s ``output`` argument —
        there is no ``{Payload, StatusCode}`` envelope, because that envelope
        only exists for a Lambda's own synchronous return value. Fields are
        therefore read from the root, not ``$.Payload.*``.
        """
        return {
            "payload_uri.$": "$.payload_uri",
            "status.$": "$.status",
        }

    # ------------------------------------------------------------------
    # Retry / Catch helpers
    # ------------------------------------------------------------------

    def _effective_retry_policy(self, node: NodeConfig) -> ResolvedRetry:
        """The retrier a step gets: its own fields, then the pipeline's, then the node's.

        Attempts: the step's ``max_attempts``, else the pipeline's ``retry_attempts``
        when set, else the node version's manifest ``max_retries`` (0 when unknown).
        The first wait: the step's, else 30 s. The multiplier: the step's, else 2.
        """
        policy = node.retry_policy
        attempts = policy.max_attempts if policy else None
        if attempts is None:
            attempts = self._pipeline_retry_attempts
        if attempts is None:
            attempts = self._node_max_retries.get(f"{node.node_type}@{node.version}", 0)
        interval = policy.interval_seconds if policy else None
        rate = policy.backoff_rate if policy else None
        return ResolvedRetry(
            max_attempts=int(attempts),
            interval_seconds=int(
                interval if interval is not None else _DEFAULT_RETRY_INTERVAL_SECONDS
            ),
            backoff_rate=float(rate if rate is not None else _DEFAULT_RETRY_BACKOFF_RATE),
        )

    def _build_retry_block(self, retry_policy: ResolvedRetry) -> list[dict]:
        """Build a Retry block from a node's retry policy.

        Emits, in order (Step Functions takes the first matching ``ErrorEquals``):

        1. the contract error-taxonomy retriers
           (:func:`domain.retry_taxonomy.build_taxonomy_retriers`) — a
           ``MaxAttempts: 0`` entry for the never-retried classes
           (permanent/contract/credential), then one entry per retryable class
           (throttled/timeout/transient) with ITS OWN backoff; and
        2. the node's generic fallback retrier (its ``retry_policy``, default
           ``States.TaskFailed``) for any unclassified failure.

        This makes each error class handled differently at the ASL level
        (throttling backs off longer with more attempts; a contract error is
        never retried) instead of collapsing everything into one generic
        retrier. Excludes NON_RETRYABLE_ERRORS (CircuitBreakerOpen,
        States.Timeout, ValidationError) from the fallback regardless of policy.

        Returns an empty list only if ``max_attempts <= 0`` AND the taxonomy
        contributes nothing — in practice the taxonomy retriers are always
        emitted so a node with ``max_attempts=0`` still gets correct per-class
        handling (its own generic retry is simply suppressed).
        """
        retriers: list[dict] = []

        # 1. Contract taxonomy retriers (per-class backoff; non-retryable first).
        retriers.extend(build_taxonomy_retriers())

        # 2. Generic fallback retrier from the node's own policy.
        if retry_policy.max_attempts > 0:
            # Clamp values to valid ranges
            max_attempts = min(max(retry_policy.max_attempts, 1), 5)
            backoff_rate = max(retry_policy.backoff_rate, 1.0)
            interval_seconds = max(retry_policy.interval_seconds, 1)

            # The fallback retrier covers what the taxonomy does not classify.
            error_equals = ["States.TaskFailed"]

            retriers.append(
                {
                    "ErrorEquals": error_equals,
                    "MaxAttempts": max_attempts,
                    "BackoffRate": backoff_rate,
                    "IntervalSeconds": interval_seconds,
                }
            )

        return retriers

    @staticmethod
    def _build_catch_block(instance_id: str) -> list[dict]:
        """Build a Catch block routing node-level errors to a terminal handler.

        Routes the contract taxonomy classes (their retriers, if any, run
        first; the Catch fires only after retries are exhausted) plus the
        unclassified ``NodeExecutionError`` catch-all to the per-node
        ``Handle_{id}_Error`` Fail state. See
        :func:`domain.retry_taxonomy.catch_error_equals`.

        This replaces the previous ``["NodeTimeout", "NodeExecutionError"]``
        list: the middleware emits ``NodeTimeoutError`` (Lambda serialises the
        exception CLASS name), so ``"NodeTimeout"`` matched nothing and a timed
        -out node propagated as a raw ``States.TaskFailed`` instead of routing
        to its handler.
        """
        return [
            {
                "ErrorEquals": catch_error_equals(),
                "ResultPath": f"$.nodes.{instance_id}.error",
                "Next": f"Handle_{instance_id}_Error",
            }
        ]

    # ------------------------------------------------------------------
    # Error handler states
    # ------------------------------------------------------------------

    def _error_handler_states_for_node(
        self,
        node: NodeConfig,
        display_name: str,
    ) -> dict[str, dict]:
        """Build the terminal Fail handler state(s) for a single node.

        Returns ``Handle_{instance_id}_Error`` for any node that carries a Catch
        block, plus ``Handle_{instance_id}_Heartbeat`` for task_token nodes.
        Empty when the node compiles to a state without a Catch handler.
        """
        handlers: dict[str, dict] = {}
        if _has_catch_handler(node):
            handlers[f"Handle_{node.instance_id}_Error"] = {
                "Type": "Fail",
                "Error": "NodeExecutionFailed",
                "Cause": f"Node '{display_name}' failed during execution.",
            }
        # Task-token AND agentcore nodes compile to a ``task_token`` state (see
        # _state_kind: AGENTCORE → "task_token"), whose Catch routes
        # States.HeartbeatTimeout → Handle_{id}_Heartbeat. Emit that handler for
        # BOTH patterns — gating only on TASK_TOKEN left agentcore nodes with a
        # dangling Catch target (MISSING_TRANSITION_TARGET at CreateStateMachine).
        # ``ecs_fargate`` states share the same three-way Catch and need the
        # same handler.
        if _state_kind(node) in {"task_token", "ecs_fargate"}:
            handlers[f"Handle_{node.instance_id}_Heartbeat"] = {
                "Type": "Fail",
                "Error": "HeartbeatTimeout",
                "Cause": (
                    f"Node '{display_name}' missed heartbeat — possible callback system failure."
                ),
            }
        return handlers

    def _build_error_handler_states(
        self,
        nodes: list[NodeConfig],
        state_names: dict[str, str],
    ) -> dict[str, dict]:
        """Build terminal error handler Fail states for the given nodes.

        Each Task state's Catch block routes to ``Handle_{instance_id}_Error``,
        a Fail state that terminates the execution with error details.
        Task-token nodes additionally get a ``Handle_{instance_id}_Heartbeat``
        Fail state for heartbeat timeout reconciliation.
        """
        handlers: dict[str, dict] = {}
        for node in nodes:
            handlers.update(
                self._error_handler_states_for_node(node, state_names[node.instance_id])
            )
        return handlers

    # ------------------------------------------------------------------
    # Graph traversal
    # ------------------------------------------------------------------

    def _topological_sort(
        self,
        nodes: list[NodeConfig],
        edges: list[EdgeConfig],
    ) -> list[NodeConfig]:
        """Topologically sort nodes using Kahn's algorithm.

        Excludes trigger nodes (they should already be filtered).
        Returns nodes in execution order. Ties (nodes that become ready at the
        same time) are broken by the input ``nodes`` order for determinism.
        """
        node_ids = {n.instance_id for n in nodes}
        node_map = {n.instance_id: n for n in nodes}
        input_order = {n.instance_id: i for i, n in enumerate(nodes)}

        # Build in-degree and adjacency (only for edges within our node set)
        in_degree: dict[str, int] = {n.instance_id: 0 for n in nodes}
        adjacency: dict[str, list[str]] = {n.instance_id: [] for n in nodes}

        for edge in edges:
            if edge.source in node_ids and edge.target in node_ids:
                adjacency[edge.source].append(edge.target)
                in_degree[edge.target] += 1

        # Kahn's algorithm — seed the queue in input order for deterministic output
        ready = sorted(
            (nid for nid, deg in in_degree.items() if deg == 0),
            key=lambda nid: input_order[nid],
        )
        queue: deque[str] = deque(ready)
        sorted_ids: list[str] = []

        while queue:
            nid = queue.popleft()
            sorted_ids.append(nid)
            newly_ready: list[str] = []
            for neighbor in adjacency[nid]:
                in_degree[neighbor] -= 1
                if in_degree[neighbor] == 0:
                    newly_ready.append(neighbor)
            # Keep deterministic ordering as nodes become ready.
            for neighbor in sorted(newly_ready, key=lambda nid: input_order[nid]):
                queue.append(neighbor)

        # Return nodes in sorted order
        return [node_map[nid] for nid in sorted_ids if nid in node_map]

    def _build_input_sources_map(
        self,
        sorted_nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        alias_by_id: dict[str, str],
    ) -> dict[str, list[dict[str, str]]]:
        """Map each node's instance_id → its ordered inbound input sources.

        Each source is ``{"instance_id", "alias", "handle"}``. Ordering is
        primary edges first, then topological order of the source node. A node
        with no inbound edges (a wave-1 root) gets an empty list — the
        middleware then reads its own seeded ``input.json``.

        Multiple edges from the same source (e.g. two output handles) collapse
        to a single source entry, since a node's output is one S3 object.

        A native control state (``delay``'s Wait) writes no output object, so a
        node after one reads the control's own sources instead
        (:func:`domain.native_controls.resolve_through_controls`). A node whose
        only sources are controls with no inputs of their own gets none and is
        seeded like an entry node (``domain.entry_nodes``).
        """
        node_ids = {n.instance_id for n in sorted_nodes}
        order = {n.instance_id: i for i, n in enumerate(sorted_nodes)}
        controls = native_control_ids(sorted_nodes)

        inbound: dict[str, list[EdgeConfig]] = {n.instance_id: [] for n in sorted_nodes}
        for edge in edges:
            if edge.source in node_ids and edge.target in node_ids:
                inbound[edge.target].append(edge)

        handle_of: dict[tuple[str, str], str] = {}
        ordered_sources: dict[str, list[str]] = {}
        for nid, edge_list in inbound.items():
            # Primary first, then topological order of the source, then handle.
            edge_list.sort(
                key=lambda e: (
                    not e.is_primary,
                    order.get(e.source, len(order)),
                    e.source_handle or "",
                )
            )
            ordered_sources[nid] = []
            for edge in edge_list:
                handle_of.setdefault((nid, edge.source), edge.source_handle or "")
                if edge.source not in ordered_sources[nid]:
                    ordered_sources[nid].append(edge.source)

        resolved = resolve_through_controls(ordered_sources, controls)

        def handle(target: str, source: str) -> str:
            """The handle ``source`` feeds ``target`` on, through any controls."""
            if (target, source) in handle_of:
                return handle_of[(target, source)]
            for via in ordered_sources.get(target, []):
                if via in controls and source in resolved.get(via, []):
                    return handle(via, source)
            return ""

        result: dict[str, list[dict[str, str]]] = {}
        for nid in inbound:
            result[nid] = [
                {
                    "instance_id": source,
                    "alias": alias_by_id.get(source, source),
                    "handle": handle(nid, source),
                }
                for source in resolved[nid]
            ]

        return result

    def _failure_plan(
        self,
        sorted_nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        extra_routers: set[str],
    ) -> FailurePlan:
        """Plan the failure paths (see ``domain.failure_routes``).

        Raises:
            AslGenerationError: ``ASL_006`` for a failure path the compiler cannot
                express. Save validation (PIPE_031) refuses these first.
        """
        routers = {n.instance_id for n in sorted_nodes if _is_branching(n)} | extra_routers
        plan = plan_failure_routes(
            [n.instance_id for n in sorted_nodes],
            [(e.source, e.source_handle or "", e.target) for e in edges],
            routers,
            unroutable={n.instance_id for n in sorted_nodes if not is_plain_lambda_task(n)},
            multi_state={n.instance_id for n in sorted_nodes if _state_kind(n) == "map_items"},
        )
        if plan.unsupported:
            alias = {n.instance_id: n.alias for n in sorted_nodes}
            detail = "; ".join(
                f"{alias.get(u.source, u.source)}: {u.reason}"
                + (f" ({', '.join(alias.get(n, n) for n in u.nodes)})" if u.nodes else "")
                for u in plan.unsupported
            )
            raise AslGenerationError(
                "ASL_006",
                f"These failure outputs cannot be compiled: {detail}.",
            )
        continuing = continue_mode_problems(
            {n.instance_id: n for n in sorted_nodes},
            [(e.source, e.source_handle or "", e.target) for e in edges],
            plan,
            routers,
        )
        if continuing:
            alias = {n.instance_id: n.alias for n in sorted_nodes}
            detail = "; ".join(
                f"{alias.get(c.source, c.source)}: {c.reason}"
                + (f" ({', '.join(alias.get(n, n) for n in c.nodes)})" if c.nodes else "")
                for c in continuing
            )
            raise AslGenerationError(
                "ASL_006", f"These steps cannot continue after failing: {detail}."
            )
        return plan

    @staticmethod
    def _rewire_failure_sources(
        input_sources_map: dict[str, list[dict[str, str]]],
        edges: list[EdgeConfig],
        plan: FailurePlan,
        alias_by_id: dict[str, str],
    ) -> None:
        """Point a handler's failure input at the failed node's error object.

        The failing node writes no ``output.json``; its Catch path writes the
        error as the output of :func:`domain.failure_routes.failure_source_id`.
        The handler reads it under the failed node's alias, so ``inputs.data``
        and ``{{nodes.<failed alias>.output.error}}`` both resolve.
        """
        failure_inputs = {(e.target, e.source) for e in edges if is_failure_edge(e.source_handle)}
        for handler in plan.handler_ids:
            for source in input_sources_map.get(handler, []):
                if (handler, source["instance_id"]) in failure_inputs:
                    failed = source["instance_id"]
                    source["instance_id"] = failure_source_id(failed)
                    source["alias"] = alias_by_id.get(failed, failed)

    def _attach_failure_paths(
        self,
        states: dict[str, dict],
        plan: FailurePlan,
        *,
        nodes_by_id: dict[str, NodeConfig],
        edges: list[EdgeConfig],
        state_names: dict[str, str],
        input_sources_map: dict[str, list[dict[str, str]]],
        lambda_arns: dict[str, str],
        settings: PipelineSettings,
        used_names: set[str],
    ) -> None:
        """Emit each failure path next to its failing node, in the same ``States`` map.

        A Catch inside a wave ``Parallel`` branch can only target that branch, so
        the path is placed wherever the failing node's state is. The path is:
        capture the error → write it to S3 as the failure source's output →
        handler steps in order → ``Fail`` with the original error and cause.
        """
        claimed = set(used_names) | set(state_names.values())
        for failed_id, chain in plan.chains.items():
            node = nodes_by_id[failed_id]
            name = state_names[failed_id]
            scope = _scope_of(states, name)
            if scope is None:  # pragma: no cover — the node's state always exists
                raise AslGenerationError("ASL_006", f"No state for failing node '{name}'.")

            capture = self._unique_state_name(f"{name}__failure", claimed)
            claimed.add(capture)
            write = self._unique_state_name(f"{name}__failure_write", claimed)
            claimed.add(write)
            failed = self._unique_state_name(f"{name}__failed", claimed)
            claimed.add(failed)

            error_path = f"$.nodes.{failed_id}.error"
            scope[name]["Catch"] = [
                {"ErrorEquals": ["States.ALL"], "ResultPath": error_path, "Next": capture}
            ]
            # The node's terminal handler is no longer a Catch target.
            handler_state = f"Handle_{failed_id}_Error"
            if handler_state in scope and not _referenced(scope, handler_state):
                del scope[handler_state]

            first = state_names[chain[0]]
            scope[capture] = {
                "Type": "Pass",
                "Comment": f"Collect '{node.alias}''s error for its failure output.",
                "Parameters": {
                    "data": {
                        "failed_step": node.alias,
                        "failed_instance_id": failed_id,
                        "error.$": f"{error_path}.Error",
                        "cause.$": f"{error_path}.Cause",
                    },
                    "source_handle": "failure",
                },
                "ResultPath": f"$.nodes.{failed_id}.failure",
                "Next": write,
            }
            scope[write] = {
                "Type": "Task",
                "Comment": "Write the error where the failure handlers read their input.",
                "Resource": "arn:aws:states:::aws-sdk:s3:putObject",
                "Parameters": {
                    "Bucket.$": "$.context.data_bucket",
                    "Key.$": (
                        "States.Format('{}nodes/"
                        f"{failure_source_id(failed_id)}"
                        "/output.json', $.context.execution_prefix)"
                    ),
                    # The object itself: the S3 SDK integration serialises a JSON
                    # object as JSON. States.JsonToString writes a JSON *string*, so
                    # the file held "{\"data\": ...}" and every handler read an empty
                    # input (seen live in a dev account).
                    "Body.$": f"$.nodes.{failed_id}.failure",
                    "ContentType": "application/json",
                },
                "ResultPath": None,
                "Retry": [
                    {
                        "ErrorEquals": ["States.ALL"],
                        "IntervalSeconds": 1,
                        "MaxAttempts": 3,
                        "BackoffRate": 2.0,
                    }
                ],
                # The handlers cannot run without their input; still fail with
                # the node's own error rather than the write's.
                "Catch": [{"ErrorEquals": ["States.ALL"], "ResultPath": None, "Next": failed}],
                "Next": first,
            }
            for i, handler_id in enumerate(chain):
                handler = nodes_by_id[handler_id]
                following = state_names[chain[i + 1]] if i + 1 < len(chain) else failed
                handler_state = self._build_state(
                    node=handler,
                    edges=edges,
                    input_sources=input_sources_map[handler_id],
                    next_state=following,
                    is_last=False,
                    lambda_arns=lambda_arns,
                    settings=settings,
                )
                # `{{nodes.<failed alias>.output.*}}` resolves through `aliases` in
                # every middleware runtime: point the failed alias at its error.
                # A copy — the generator shares one alias dict across nodes.
                # A native control (delay, fail-execution) runs no code and has no
                # payload to point.
                payload = (handler_state.get("Parameters") or {}).get("Payload")
                if isinstance(payload, dict) and isinstance(payload.get("context"), dict):
                    context = payload["context"]
                    context["aliases"] = {
                        **context.get("aliases", {}),
                        node.alias: failure_source_id(failed_id),
                    }
                scope[state_names[handler_id]] = handler_state
                scope.update(self._error_handler_states_for_node(handler, state_names[handler_id]))
            # "Handle then fail": the run ends failed with the ORIGINAL error, so
            # alarms and the class-routed step DLQ still see what happened. In
            # continue mode the handlers lead on to where the node would have gone,
            # through a StepFailureHandled event; `failed` stays as the end of the
            # path only when the error could not be written for the handlers.
            scope[failed] = {
                "Type": "Fail",
                "Comment": f"'{node.alias}' failed; its failure output ran first.",
                "ErrorPath": f"{error_path}.Error",
                "CausePath": f"{error_path}.Cause",
            }
            if continues_after_failure(node):
                handled = self._unique_state_name(f"{name}__handled", claimed)
                claimed.add(handled)
                onward = {"Next": scope[name]["Next"]} if "Next" in scope[name] else {"End": True}
                last = state_names[chain[-1]]
                scope[last].pop("End", None)
                scope[last]["Next"] = handled
                self._add_handled_failure(
                    scope,
                    handled,
                    node,
                    error_path,
                    handling="failure_output",
                    onward=onward,
                    claimed=claimed,
                )

    def _add_handled_failure(
        self,
        scope: dict[str, dict],
        name: str,
        node: NodeConfig,
        error_path: str,
        *,
        handling: str,
        onward: dict[str, Any],
        claimed: set[str],
    ) -> None:
        """Add ``name``: the state a tolerated failure passes through on its way onward.

        On EventsV2 (``event_bus_arn``) the Task calls the AWS SDK integration
        ``aws-sdk:eventbridgev2:putEvents`` (:meth:`_handled_failure_v2`). Otherwise
        it uses the optimized ``events:putEvents`` integration on the classic bus.
        State machines deployed before the V2 integration keep publishing classic
        until their pipeline is redeployed, so ``StepFailureHandled`` stays in
        ``shared_utilities.event_routing.CLASSIC_PRODUCERS`` and its consumer stays a
        classic rule fed through the bridge.

        With a bus, an ``events:putEvents`` Task publishing ``StepFailureHandled``
        (``contracts/events/step-failure-handled.schema.json``), retried and never
        failing the run: its Catch goes onward too (to a ``Succeed`` when the failure
        was the last thing in its scope). Without a bus, a Pass. ``error_path`` holds
        the caught ``{Error, Cause}``.
        """
        comment = (
            f"'{node.alias}' failed and the pipeline tolerates it ({handling}); the run continues."
        )
        if not self._event_bus_name and not self._event_bus_arn:
            scope[name] = {"Type": "Pass", "Comment": comment, "ResultPath": None, **onward}
            return
        if "Next" in onward:
            catch_next = onward["Next"]
        else:
            catch_next = self._unique_state_name(f"{name}_done", claimed)
            claimed.add(catch_next)
            scope[catch_next] = {"Type": "Succeed"}
        if self._event_bus_arn:
            scope[name] = self._handled_failure_v2(
                node, error_path, handling=handling, comment=comment, catch_next=catch_next
            )
            scope[name].update(onward)
            return
        scope[name] = {
            "Type": "Task",
            "Comment": comment,
            "Resource": "arn:aws:states:::events:putEvents",
            "Parameters": {
                "Entries": [
                    {
                        "EventBusName": self._event_bus_name,
                        "Source": STEP_FAILURE_HANDLED_SOURCE,
                        "DetailType": STEP_FAILURE_HANDLED_DETAIL_TYPE,
                        "Detail": {
                            "tenant_id.$": "$.context.tenant_id",
                            "pipeline_id.$": "$.context.pipeline_id",
                            "execution_id.$": "$$.Execution.Name",
                            "execution_arn.$": "$$.Execution.Id",
                            "correlation_id.$": "$.context.correlation_id",
                            "step": node.alias,
                            "node_instance_id": node.instance_id,
                            "node_id": node.node_type,
                            "handling": handling,
                            "error.$": f"{error_path}.Error",
                            "cause.$": f"{error_path}.Cause",
                            "occurred_at.$": "$$.State.EnteredTime",
                        },
                    }
                ]
            },
            "ResultPath": None,
            "Retry": [
                {
                    "ErrorEquals": ["States.ALL"],
                    "IntervalSeconds": 1,
                    "MaxAttempts": 2,
                    "BackoffRate": 2.0,
                }
            ],
            # Recording the failure must never be what fails the run.
            "Catch": [{"ErrorEquals": ["States.ALL"], "ResultPath": None, "Next": catch_next}],
            **onward,
        }

    def _handled_failure_v2(
        self,
        node: NodeConfig,
        error_path: str,
        *,
        handling: str,
        comment: str,
        catch_next: str,
    ) -> dict[str, Any]:
        """The EventsV2 ``StepFailureHandled`` Task (``aws-sdk:eventbridgev2:putEvents``).

        A JSONata state, so the detail is serialised with ``$string`` (the SDK
        integration takes ``Detail`` as a JSON string, unlike the optimized one) and
        the ids are computed in place, matching ``shared_utilities.event_groups``:

        * ``EventGroupId`` ``{tenant}:execution:{execution name}`` (``group_key``), so one run's
          handled failures stay in order;
        * ``DeduplicationId`` sha256(source|detail type|event id), with the event id
          ``{execution name}:{node instance}:{state entered time}``, so a Task retry
          is suppressed by the bus while a step that runs again is not.

        A JSONata state reads its input as ``$states.input``, so the JSONPath
        ``error_path`` (``$.nodes.b.error``) is rewritten to that root. The Task's
        ``Output`` is its input unchanged, matching the classic ``ResultPath: null``.

        The optimized classic integration fails the state when ``FailedEntryCount``
        is above zero; an SDK integration does not, so ``Output`` raises (``$error``,
        surfacing as ``States.QueryEvaluationError``) on any entry ``ErrorCode``
        other than ``DEDUPLICATED``, which is a success. The Retry then covers it.
        """
        if not error_path.startswith("$."):
            raise AslGenerationError(
                "ASL_009", f"StepFailureHandled error path {error_path!r} is not '$.'-rooted."
            )
        err = "$states.input." + error_path[2:]
        execution = "$states.context.Execution.Name"
        tenant = "$states.input.context.tenant_id"
        event_id = (
            f"{execution} & ':' & {_jsonata_str(node.instance_id)} & ':' & "
            "$states.context.State.EnteredTime"
        )
        source, detail_type = STEP_FAILURE_HANDLED_SOURCE, STEP_FAILURE_HANDLED_DETAIL_TYPE
        detail = (
            "{"
            f'"event_id": {event_id}, '
            f'"tenant_id": {tenant}, '
            '"pipeline_id": $states.input.context.pipeline_id, '
            f'"execution_id": {execution}, '
            '"execution_arn": $states.context.Execution.Id, '
            '"correlation_id": $states.input.context.correlation_id, '
            f'"step": {_jsonata_str(node.alias)}, '
            f'"node_instance_id": {_jsonata_str(node.instance_id)}, '
            f'"node_id": {_jsonata_str(node.node_type)}, '
            f'"handling": {_jsonata_str(handling)}, '
            f'"error": {err}.Error, '
            f'"cause": {err}.Cause, '
            '"occurred_at": $states.context.State.EnteredTime'
            "}"
        )
        return {
            "Type": "Task",
            "QueryLanguage": "JSONata",
            "Comment": comment,
            "Resource": "arn:aws:states:::aws-sdk:eventbridgev2:putEvents",
            "Arguments": {
                "EventBusArn": self._event_bus_arn,
                "Entries": [
                    {
                        "Source": source,
                        "DetailType": detail_type,
                        "Detail": "{% $string(" + detail + ") %}",
                        "SystemMetadata": {
                            "EventGroupId": "{% "
                            + f"({tenant} ? {tenant} : '_') & ':execution:' & {execution}"
                            + " %}",
                            "DeduplicationId": "{% $hash("
                            + f"{_jsonata_str(source + '|' + detail_type + '|')} & {event_id}"
                            + ", 'SHA-256') %}",
                        },
                    }
                ],
            },
            "Output": (
                "{% ($code := $states.result.Entries[0].ErrorCode; "
                "($code and $code != 'DEDUPLICATED') "
                "? $error('StepFailureHandled rejected: ' & $code) : $states.input) %}"
            ),
            "Retry": [
                {
                    "ErrorEquals": ["States.ALL"],
                    "IntervalSeconds": 1,
                    "MaxAttempts": 2,
                    "BackoffRate": 2.0,
                }
            ],
            # Recording the failure must never be what fails the run.
            "Catch": [
                {"ErrorEquals": ["States.ALL"], "Output": "{% $states.input %}", "Next": catch_next}
            ],
        }

    def _expand_until_reads(self, states: dict[str, dict], *, used_names: set[str]) -> None:
        """Turn each marked Wait into read → keep → Wait (``domain.wait_until``).

        The node's own state name becomes the ``aws-sdk:s3:getObject`` read, so every
        transition into the node, a Parallel branch's ``StartAt`` and a failure or
        join path all reach it unchanged. ``<name>__until`` keeps only the timestamp
        (so the step's output does not ride through the rest of the run), and
        ``<name>__wait`` waits on it with the Wait's original ``Next`` / ``End``.
        """
        claimed = set(used_names)

        def visit(scope: dict[str, dict]) -> None:
            for name in list(scope):
                state = scope[name]
                for branch in state.get("Branches", []) or []:
                    visit(branch.get("States", {}))
                if state.get("Type") != "Wait" or _UNTIL_READ not in state:
                    continue
                source, path = state.pop(_UNTIL_READ)
                keep = self._unique_state_name(f"{name}__until", claimed)
                claimed.add(keep)
                wait = self._unique_state_name(f"{name}__wait", claimed)
                claimed.add(wait)
                slot = f"$.until_{source}_{name}"
                reference = UntilReference("", path)
                scope[name] = {
                    "Type": "Task",
                    "Comment": "Read the step output that holds the time to wait until.",
                    "Resource": "arn:aws:states:::aws-sdk:s3:getObject",
                    "Parameters": {
                        "Bucket.$": "$.context.data_bucket",
                        "Key.$": (
                            f"States.Format('{{}}nodes/{source}/output.json', "
                            "$.context.execution_prefix)"
                        ),
                    },
                    "ResultSelector": {"doc.$": "States.StringToJson($.Body)"},
                    "ResultPath": slot,
                    "Retry": [
                        {
                            "ErrorEquals": ["States.ALL"],
                            "IntervalSeconds": 1,
                            "MaxAttempts": 3,
                            "BackoffRate": 2.0,
                        }
                    ],
                    "Next": keep,
                }
                scope[keep] = {
                    "Type": "Pass",
                    "Comment": "Keep only the timestamp.",
                    "Parameters": {"until.$": reference.json_path(f"{slot}.doc")},
                    "ResultPath": slot,
                    "Next": wait,
                }
                scope[wait] = {
                    "Type": "Wait",
                    "TimestampPath": f"{slot}.until",
                    **({"Next": state["Next"]} if "Next" in state else {"End": True}),
                }

        visit(states)

    def _attach_joins(
        self,
        states: dict[str, dict],
        plan: JoinPlan,
        *,
        nodes_by_id: dict[str, NodeConfig],
        state_names: dict[str, str],
        used_names: set[str],
    ) -> None:
        """Compile join policies (``domain.join_policies``) into the generated states.

        * An input that continues on failure gets one Catch, ``States.ALL`` →
          ``<input>__continue`` (a Pass on to wherever the input would have gone).
          Its Retry still runs first; only an exhausted failure is tolerated.
        * A checked join is entered through one ``ListObjectsV2`` per input on that
          input's ``output.json`` key, then a Choice: at least one present → the step,
          otherwise ``<join>__join_unmet`` fails with ``JoinNotSatisfied``. Every
          transition into the step, and a Parallel branch's ``StartAt``, is moved to
          the first check.
        """
        claimed = set(used_names) | set(state_names.values())

        def unique(base: str) -> str:
            name = self._unique_state_name(base, claimed)
            claimed.add(name)
            return name

        for input_id in sorted(plan.continue_on_failure):
            name = state_names[input_id]
            scope = _scope_of(states, name)
            if scope is None:  # pragma: no cover — every compiled input has a state
                raise AslGenerationError("ASL_008", f"No state for join input '{name}'.")
            state = scope[name]
            cont = unique(f"{name}__continue")
            onward: dict[str, Any] = {"Next": state["Next"]} if "Next" in state else {"End": True}
            error_path = f"$.handled_{input_id}"
            self._add_handled_failure(
                scope,
                cont,
                nodes_by_id[input_id],
                error_path,
                handling="join_tolerated",
                onward=onward,
                claimed=claimed,
            )
            state["Catch"] = [
                {"ErrorEquals": ["States.ALL"], "ResultPath": error_path, "Next": cont}
            ]
            handler = f"Handle_{input_id}_Error"
            if handler in scope and not _referenced(scope, handler):
                del scope[handler]

        for join_id, inputs in plan.checks.items():
            name = state_names[join_id]
            branch = _branch_of(states, name)
            scope = branch["States"] if branch is not None else states
            node = nodes_by_id[join_id]
            checks = [unique(f"{name}__join_{i}") for i in range(len(inputs))]
            choice = unique(f"{name}__join")
            unmet = unique(f"{name}__join_unmet")
            _retarget(scope, name, checks[0])
            if branch is not None and branch.get("StartAt") == name:
                branch["StartAt"] = checks[0]
            for i, input_id in enumerate(inputs):
                scope[checks[i]] = {
                    "Type": "Task",
                    "Comment": f"Did '{nodes_by_id[input_id].alias}' write its output?",
                    "Resource": "arn:aws:states:::aws-sdk:s3:listObjectsV2",
                    "Parameters": {
                        "Bucket.$": "$.context.data_bucket",
                        "Prefix.$": (
                            f"States.Format('{{}}nodes/{input_id}/output.json', "
                            "$.context.execution_prefix)"
                        ),
                        "MaxKeys": 1,
                    },
                    "ResultSelector": {"count.$": "$.KeyCount"},
                    "ResultPath": f"$.joins_{join_id}_{i}",
                    "Retry": [
                        {
                            "ErrorEquals": ["States.ALL"],
                            "IntervalSeconds": 1,
                            "MaxAttempts": 3,
                            "BackoffRate": 2.0,
                        }
                    ],
                    "Next": checks[i + 1] if i + 1 < len(inputs) else choice,
                }
            rules = [
                {"Variable": f"$.joins_{join_id}_{i}.count", "NumericGreaterThan": 0}
                for i in range(len(inputs))
            ]
            scope[choice] = {
                "Type": "Choice",
                "Comment": f"'{node.alias}' runs when at least one input succeeded.",
                "Choices": [
                    {**rules[0], "Next": name} if len(rules) == 1 else {"Or": rules, "Next": name}
                ],
                "Default": unmet,
            }
            scope[unmet] = {
                "Type": "Fail",
                "Comment": f"No input of '{node.alias}' succeeded.",
                "Error": JOIN_NOT_SATISFIED_ERROR,
                "Cause": f"'{node.alias}' needs at least one input to succeed; none did.",
            }

    def _sequential_plan(
        self,
        sorted_nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        extra_routers: set[str],
        *,
        parallel: bool = False,
    ) -> SequentialPlan:
        """Order a branching pipeline so every node runs (see ``domain.sequential_plan``).

        Raises:
            AslGenerationError: ``ASL_005`` for a fan-out one ``Next`` per state
                cannot express. Save validation (PIPE_032) refuses these first;
                this keeps the compiler from emitting unreachable states if a
                caller skipped validation.
        """
        routers = {n.instance_id for n in sorted_nodes if _is_branching(n)} | extra_routers
        plan = plan_sequential(
            [n.instance_id for n in sorted_nodes],
            [(e.source, e.target) for e in edges],
            routers,
            parallel=parallel,
        )
        if plan.unsupported:
            alias = {n.instance_id: n.alias for n in sorted_nodes}
            detail = "; ".join(
                f"{alias.get(u.source, 'start')} → {', '.join(alias[t] for t in u.targets)}"
                for u in plan.unsupported
            )
            raise AslGenerationError(
                "ASL_005",
                "A branching pipeline cannot run these steps in parallel: "
                f"{detail}. Each of them reaches a branch or joins the rest of the "
                "pipeline; connect them one after another.",
            )
        return plan

    def _build_adjacency(
        self,
        sorted_nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        state_names: dict[str, str],
    ) -> dict[str, str]:
        """Build a mapping of instance_id → next state name (sequential path).

        For linear chains, each node points to the next node in
        topological order. Edge topology is used to determine the
        primary successor.
        """
        node_ids = {n.instance_id for n in sorted_nodes}

        # Build edge-based successors
        successors: dict[str, list[str]] = {nid: [] for nid in node_ids}
        for edge in edges:
            if (
                edge.source in node_ids
                and edge.target in node_ids
                and edge.target not in successors[edge.source]
            ):
                successors[edge.source].append(edge.target)

        # For each node, pick the first successor in topological order
        sorted_order = {n.instance_id: i for i, n in enumerate(sorted_nodes)}
        result: dict[str, str] = {}

        for node in sorted_nodes:
            succs = successors[node.instance_id]
            if succs:
                # Sort successors by topological order and pick first
                succs.sort(key=lambda s: sorted_order.get(s, float("inf")))
                result[node.instance_id] = state_names[succs[0]]

        return result

    def _build_handle_adjacency(
        self,
        sorted_nodes: list[NodeConfig],
        edges: list[EdgeConfig],
        state_names: dict[str, str],
        extra_choice_sources: set[str] | None = None,
    ) -> dict[str, dict[str, str]]:
        """Build a per-handle routing map: instance_id → {source_handle: target_state_name}.

        Only edges that carry a non-empty ``source_handle`` value are included.
        Edges without a ``source_handle`` (or with an empty string) represent
        the linear path and are handled exclusively by ``_build_adjacency`` —
        they are intentionally excluded here.

        De-duplication: if two edges share the same ``(source, source_handle)``
        pair, the target with the lowest topological index wins (deterministic)
        for non-condition sources.  For a condition+lambda source — whose handle
        map drives a Choice router — a handle wired to more than one distinct
        target is rejected with :class:`AslGenerationError` (``ASL_003``) rather
        than silently resolved.

        Args:
            sorted_nodes: Nodes in topological order (triggers already removed).
            edges: All pipeline edges (may include trigger edges — they are
                   silently ignored because their source/target IDs are absent
                   from ``node_ids``).
            state_names: Mapping of instance_id → ASL state name.

        Returns:
            A dict of the form::

                {
                    "<instance_id>": {
                        "<handle_name>": "<target_state_name>",
                        ...
                    },
                    ...
                }

            Nodes that have no handle-bearing outgoing edges are absent from
            the outer dict (callers should treat a missing key as an empty map).
        """
        node_ids = {n.instance_id for n in sorted_nodes}
        sorted_order = {n.instance_id: i for i, n in enumerate(sorted_nodes)}

        # Accumulate candidates: (source, handle) -> list[target_instance_id]
        # We keep lists so we can apply the deterministic topo-order tie-break.
        candidates: dict[tuple[str, str], list[str]] = {}

        for edge in edges:
            # Skip edges that don't connect two execution nodes.
            if edge.source not in node_ids or edge.target not in node_ids:
                continue

            handle = edge.source_handle
            if not handle:
                # Empty / missing handle → belongs to the linear path; skip.
                continue

            key = (edge.source, handle)
            if key not in candidates:
                candidates[key] = []
            if edge.target not in candidates[key]:
                candidates[key].append(edge.target)

        # Source nodes whose handle map drives a Choice router (condition +
        # lambda).  For these, a single (source, source_handle) pair MUST
        # resolve to exactly one target, since a Choice rule routes to one Next.
        choice_source_ids = {
            n.instance_id for n in sorted_nodes if _state_kind(n) == "condition_lambda"
        } | (extra_choice_sources or set())

        # Build result, resolving ties by topological order.
        result: dict[str, dict[str, str]] = {}

        for (source_id, handle), targets in candidates.items():
            # A conditional branch handle wired to more than one target is an
            # ambiguous graph: silently keeping the lowest topo-index target
            # would drop a second, visible branch connection.  Reject it
            # explicitly instead of auto-resolving it.
            if len(targets) > 1 and source_id in choice_source_ids:
                raise AslGenerationError(
                    "ASL_003",
                    f"Routing node '{state_names.get(source_id, source_id)}' "
                    f"output handle '{handle}' connects to multiple targets "
                    f"({sorted(targets)}); a branch handle must route to exactly "
                    f"one target.",
                )

            # Pick the target with the smallest topological index.
            targets.sort(key=lambda t: sorted_order.get(t, float("inf")))
            best_target = targets[0]

            if source_id not in result:
                result[source_id] = {}
            result[source_id][handle] = state_names[best_target]

        # Sort the inner dicts by handle name for deterministic ordering.
        result = {sid: dict(sorted(hmap.items())) for sid, hmap in result.items()}

        return result

    # ------------------------------------------------------------------
    # Wave detection
    # ------------------------------------------------------------------

    def detect_waves(
        self,
        nodes: list[NodeConfig],
        edges: list[EdgeConfig],
    ) -> list[list[NodeConfig]]:
        """Group DAG nodes by topological level using Kahn's algorithm.

        Each wave contains nodes that can execute in parallel — no node
        in wave N depends on another node in wave N.

        Args:
            nodes: All pipeline nodes (triggers should be filtered out).
            edges: All pipeline edges.

        Returns:
            List of waves, where each wave is a list of nodes.
        """
        execution_nodes = [n for n in nodes if n.category != NodeCategory.TRIGGER]
        if not execution_nodes:
            return []

        node_ids = {n.instance_id for n in execution_nodes}
        node_map = {n.instance_id: n for n in execution_nodes}

        in_degree: dict[str, int] = {n.instance_id: 0 for n in execution_nodes}
        adjacency: dict[str, list[str]] = {n.instance_id: [] for n in execution_nodes}

        for edge in edges:
            if edge.source in node_ids and edge.target in node_ids:
                adjacency[edge.source].append(edge.target)
                in_degree[edge.target] += 1

        waves: list[list[NodeConfig]] = []
        current_wave = [nid for nid, deg in in_degree.items() if deg == 0]

        while current_wave:
            waves.append([node_map[nid] for nid in current_wave])
            next_wave: list[str] = []
            for nid in current_wave:
                for neighbor in adjacency[nid]:
                    in_degree[neighbor] -= 1
                    if in_degree[neighbor] == 0:
                        next_wave.append(neighbor)
            current_wave = next_wave

        return waves

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_size(asl: dict) -> None:
        """Validate that the ASL JSON is under 256 KB."""
        asl_json = json.dumps(asl)
        size = len(asl_json.encode("utf-8"))
        if size > MAX_ASL_SIZE_BYTES:
            raise AslGenerationError(
                "ASL_002",
                f"Generated ASL exceeds 256 KB limit: {size:,} bytes "
                f"(limit: {MAX_ASL_SIZE_BYTES:,} bytes).",
            )
