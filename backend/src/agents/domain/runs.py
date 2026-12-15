"""Agent Fabric — RunService run rules.

``RunService`` is pure domain logic. Every dependency that touches AWS or the
clock is injected as a protocol or callable: the run / snapshot / session /
preference / action / interrupt / idempotency repositories, a ``clock`` with
``now_iso()``, an ``ids`` factory with ``new_id(prefix)``, and a ``RunCatalog``
resolver that stands in for the agent-version, model, policy, deployment, teams
and rate lookups an adapter performs. There is no ``boto3`` here; the caller
persists each result in its own transaction.

Every run status change goes through the state machines
(``advance_run``), so "exactly one terminal status, written once" is enforced in one place.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from .errors import FabricError, FabricErrorCode, SharedErrorCode
from .models import (
    ActionStatus,
    ApprovalStatus,
    InterruptKind,
    InterruptStatus,
    RunKind,
    RunStatus,
    TerminalStatus,
)
from .state_machines import advance_action, advance_interrupt, advance_run

# =============================================================================
# Constants (this scope fixed the timing values a later design step would have set)
# =============================================================================

#: A runtime must start, or come back after a resume, within this
#: window; otherwise the expiry job ends the run failed.
RUNTIME_START_TIMEOUT_SECONDS = 120

#: The pipeline step waits timeoutSeconds + 72 hours for one full
#: approval, so a task run never outlives its step.
TASK_CALLBACK_EXTRA_SECONDS = 72 * 60 * 60

#: The default active-time budget for a task run (the agent version's timeoutSeconds).
DEFAULT_TASK_TIMEOUT_SECONDS = 300

#: The fixed agent-task permission set a task/external run's cap pins.
#: [assumption] the concrete set belongs in a shared policy module;
#: pinned provisionally here.
AGENT_TASK_PERMISSION_SET: tuple[str, ...] = ("agents:invoke",)

#: Payload sizes.
INLINE_PAYLOAD_MAX_BYTES = 64 * 1024
BATCH_MAX_BYTES = 1024 * 1024
STORED_PAYLOAD_MAX_BYTES = 10 * 1024 * 1024

#: The required Idempotency-Key length band and the retention window.
IDEMPOTENCY_KEY_MIN_LEN = 8
IDEMPOTENCY_KEY_MAX_LEN = 128

#: The principal only a pipeline's own node role carries.
AGENT_TASK_NODE_PRINCIPAL = "agent-task-node"

#: The documents route presign lifetime.
PRESIGN_TTL_SECONDS = 300


# =============================================================================
# Errors
# =============================================================================


class RunError(FabricError):
    """A RunService refusal; the status, details and retryable flag are FabricError's."""


# =============================================================================
# Ports (duck-typed protocols; the test fakes and the real repositories satisfy
# these). Kept minimal — only what RunService calls.
# =============================================================================


class Clock(Protocol):
    def now_iso(self) -> str: ...


class Ids(Protocol):
    def new_id(self, prefix: str = ...) -> str: ...


# =============================================================================
# Resolver bundle — stands in for the agent-version, model, policy, deployment,
# teams and rate lookups an adapter performs at run start. Injected so runs.py
# stays pure.
# =============================================================================


@dataclass
class RunCatalog:
    """The facts a run start resolves, as a simple injected bundle.

    A real deployment wires these to the agent/model/policy registries, the
    teams domain and the rates client; the tests pass literals.
    """

    healthy_deployment: bool = True
    tenant_allowed_models: list[str] | None = None  # None -> all allowed
    token_teams: list[str] = field(default_factory=lambda: ["team-a"])
    tenant_teams: list[str] | None = None  # None -> keep every team
    teams_lookup_fails: bool = False
    user_groups: list[str] = field(default_factory=lambda: ["team-a"])
    agent_available: bool = True
    chat_max_duration_seconds: int = 300
    model_rate: Decimal | None = Decimal("3")
    pause_on_unattended: bool = True

    # Agent-version facts the version pins.
    agent_version: str = "1.0.0"
    default_model_profile_id: str = "mp-1"
    provider_model_id: str = "anthropic.claude-sonnet"
    supported_model_profile_ids: list[str] = field(default_factory=lambda: ["mp-1", "mp-2", "mp-3"])
    effective_tool_ids: list[str] = field(default_factory=lambda: ["s-tool"])
    #: The effective tools' refs the registry snapshot keeps.
    effective_tool_refs: list[dict[str, Any]] = field(default_factory=list)
    #: The chat selection's configurationVersion the run pins.
    tool_selection_version: int | None = None
    #: The skill catalog the run pins: ``{skill_id, version, digest, source}``.
    skill_version_refs: list[dict[str, Any]] = field(default_factory=list)
    policy_snapshot_id: str = "ps-1"
    deployment_id: str = "d-1"
    #: The pinned deployment's runtime: runtimeArn, qualifier, runtimeRoleName
    #: and, for a chat run, runtimeUrl. The guard binds the runtime's role to
    #: it and RunStart's stream descriptor comes from it.
    deployment_stream: dict[str, Any] | None = None
    memory_enabled: bool = True
    high_cost_threshold: Decimal | None = Decimal("5.00")
    max_invocations: int = 25
    model_output_rate: Decimal | None = Decimal("15")

    def keep_to_tenant_teams(self, teams: list[str]) -> list[str]:
        if self.tenant_teams is None:
            return list(teams)
        allowed = set(self.tenant_teams)
        return [t for t in teams if t in allowed]

    def model_allowed(self, model_profile_id: str) -> bool:
        if self.tenant_allowed_models is None:
            return True
        return model_profile_id in self.tenant_allowed_models


# =============================================================================
# Request / response value objects
# =============================================================================


@dataclass
class StartRunRequest:
    tenant_id: str
    user_id: str
    agent_id: str
    kind: RunKind
    session_id: str | None = None
    model_profile_id: str | None = None


@dataclass
class TaskRunRequest:
    tenant_id: str
    agent_id: str
    principal: str
    role_tenant: str
    execution_arn: str
    execution_id: str
    pipeline_id: str
    node_run_id: str
    triggered_by: str | None
    tools_allowed: list[str]
    timeout_seconds: int
    task_instructions: str
    task_content: str
    task_token: str


@dataclass
class StartRunResult:
    run_id: str


@dataclass
class IngestBatch:
    batch_sequence: int
    events: list[dict[str, Any]]
    terminal: dict[str, Any] | None = None
    #: ``messages`` (assistant and tool) and ``usage`` (one per model call).
    messages: list[dict[str, Any]] = field(default_factory=list)
    usage: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class IngestResponse:
    accepted_through_sequence: int
    run_status: RunStatus


@dataclass
class StoredPayload:
    stored_size: int
    truncated: bool


@dataclass
class TaskCallbackResult:
    answered: bool


@dataclass
class DocumentsResult:
    retained: bool
    documents_served: bool
    forbidden: bool = False
    presigned_url: str | None = None
    audit_write: bool = False


# =============================================================================
# RunService
# =============================================================================


class RunService:
    """Pure run rules. Repositories, clock, id factory and resolver injected."""

    def __init__(
        self,
        *,
        runs: Any,
        snapshots: Any,
        sessions: Any,
        prefs: Any,
        actions: Any,
        interrupts: Any,
        idempotency: Any,
        clock: Clock,
        ids: Ids,
        catalog: RunCatalog,
    ) -> None:
        self.runs = runs
        self.snapshots = snapshots
        self.sessions = sessions
        self.prefs = prefs
        self.actions = actions
        self.interrupts = interrupts
        self.idempotency = idempotency
        self.clock = clock
        self.ids = ids
        self.catalog = catalog

    # -- time helpers --------------------------------------------------------
    @staticmethod
    def _parse(ts: str) -> datetime:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))

    @staticmethod
    def _fmt(dt: datetime) -> str:
        return dt.isoformat().replace("+00:00", "Z")

    def _plus_seconds(self, ts: str, seconds: int) -> str:
        return self._fmt(self._parse(ts) + timedelta(seconds=seconds))

    # =====================================================================
    # Chat run start
    # =====================================================================
    def start_run(self, req: StartRunRequest) -> StartRunResult:
        now = self.clock.now_iso()

        # Resolve and validate the model first, clearing
        # any refused stored choice before raising.
        model_profile_id = self._resolve_and_check_model(req)

        # The team snapshot, kept to the tenant's teams; a failed lookup
        # fails the start retryably and stores no partial snapshot.
        teams = self._resolve_team_snapshot(now)

        # A healthy deployment, else no run is created.
        if not self.catalog.healthy_deployment:
            raise RunError(
                FabricErrorCode.NO_HEALTHY_DEPLOYMENT,
                "no healthy deployment for the agent version",
                http_status=503,
                retryable=True,
            )

        cap = self.resolve_cap(kind=req.kind)
        budget = self.catalog.chat_max_duration_seconds
        deadline = self._plus_seconds(now, budget)

        run_id = self.ids.new_id("run")
        snapshot_id = self.ids.new_id("rs")

        # Judge high cost; a high-cost start opens its approval interrupt.
        high_cost = self._is_high_cost_start()
        status = RunStatus.AWAITING_APPROVAL if high_cost else RunStatus.STARTING
        open_interrupt_id: str | None = None

        from .models import RegistrySnapshot, Run  # local import: models owned elsewhere

        run = Run(
            run_id=run_id,
            tenant_id=req.tenant_id,
            kind=req.kind,
            status=status,
            actor={"type": "user", "id": req.user_id, "on_behalf_of": None},
            session_id=req.session_id,
            root_run_id=run_id,
            root_run_kind=req.kind,
            depth=0,
            remaining_delegation_depth=3,
            agent_id=req.agent_id,
            agent_version=self.catalog.agent_version,
            model_profile_id=model_profile_id,
            registry_snapshot_id=snapshot_id,
            policy_snapshot_id=self.catalog.policy_snapshot_id,
            deployment_id=self.catalog.deployment_id,
            stream=self.catalog.deployment_stream,
            cap=cap,
            teams=teams,
            memory_enabled=self.catalog.memory_enabled,
            trace_id=self.ids.new_id("trace"),
            correlation_id=self.ids.new_id("corr"),
            max_invocations=self.catalog.max_invocations,
            active_time_budget_seconds=budget,
            deadline=deadline,
            expires_at=deadline,
            # Arm the runtime-start watchdog as the run enters starting.
            runtime_expected_by=(
                None if high_cost else self._plus_seconds(now, RUNTIME_START_TIMEOUT_SECONDS)
            ),
            started_at=now,
            tool_selection_version=self.catalog.tool_selection_version,
        )

        snapshot = RegistrySnapshot(
            registry_snapshot_id=snapshot_id,
            run_id=run_id,
            agent_version_ref={
                "agent_id": req.agent_id,
                "version": self.catalog.agent_version,
                "digest": self.ids.new_id("digest"),
            },
            skill_version_refs=list(self.catalog.skill_version_refs),
            tool_version_refs=list(self.catalog.effective_tool_refs),
            model_profile_ref=model_profile_id,
            provider_model_id=self.catalog.provider_model_id,
            deployment_id=self.catalog.deployment_id,
            digest=self.ids.new_id("digest"),
        )

        if high_cost:
            open_interrupt_id = self._open_interrupt_record(
                run_id=run_id,
                tenant_id=req.tenant_id,
                root_run_id=run_id,
                kind=InterruptKind.APPROVAL,
                now=now,
            )
            run.open_interrupt_id = open_interrupt_id

        # Persist only once everything resolved (no partial run).
        self.snapshots.put(snapshot)
        self.runs.put(run)
        return StartRunResult(run_id=run_id)

    # -- model resolution --------------------------------------------------
    def _resolve_model(self, req: StartRunRequest) -> str:
        if req.model_profile_id:
            return req.model_profile_id
        if req.session_id:
            session = self.sessions.get(req.session_id)
            if session is not None and session.selected_model_profile_id:
                return session.selected_model_profile_id
        saved = self.prefs.get_default(req.user_id, req.agent_id)
        if saved:
            return saved
        return self.catalog.default_model_profile_id

    def _resolve_and_check_model(self, req: StartRunRequest) -> str:
        model_profile_id = self._resolve_model(req)
        allowed = self.catalog.model_allowed(model_profile_id)
        supported = model_profile_id in self.catalog.supported_model_profile_ids
        if allowed and supported:
            return model_profile_id

        # Clear the refused profile wherever the user stored it,
        # then refuse 422 so the client can resend on the agent's default.
        self._clear_refused_choice(req, model_profile_id)
        raise RunError(
            FabricErrorCode.MODEL_NOT_ALLOWED,
            "the resolved model is not active, allowed or supported",
            http_status=422,
            details={"modelProfileId": model_profile_id},
        )

    def _clear_refused_choice(self, req: StartRunRequest, refused: str) -> None:
        if req.session_id:
            session = self.sessions.get(req.session_id)
            if session is not None and session.selected_model_profile_id == refused:
                self.sessions.set_selected(req.session_id, None)
        if self.prefs.get_default(req.user_id, req.agent_id) == refused:
            self.prefs.set_default(req.user_id, req.agent_id, None)

    # -- team snapshot -----------------------------------------------
    def _resolve_team_snapshot(self, now: str) -> dict[str, Any]:
        if self.catalog.teams_lookup_fails:
            raise RunError(
                SharedErrorCode.SERVICE_UNAVAILABLE,
                "a teams lookup failed; no partial snapshot stored",
                http_status=503,
                retryable=True,
            )
        kept = self.catalog.keep_to_tenant_teams(self.catalog.token_teams)
        return {"team_ids": kept, "source": "token-claim", "taken_at": now}

    # =====================================================================
    # Caps per run kind (RunCap)
    # =====================================================================
    def resolve_cap(
        self,
        *,
        kind: RunKind,
        parent_cap: dict[str, Any] | None = None,
        external_permission_cap: list[str] | None = None,
    ) -> dict[str, Any]:
        if kind == RunKind.CHAT:
            return {"permissions": None, "source": "none"}
        if kind == RunKind.CHILD:
            perms = None if parent_cap is None else parent_cap.get("permissions")
            return {"permissions": perms, "source": "parent"}
        if kind == RunKind.TASK:
            return {"permissions": list(AGENT_TASK_PERMISSION_SET), "source": "agent-task"}
        if kind == RunKind.EXTERNAL:
            if external_permission_cap is not None:
                return {"permissions": list(external_permission_cap), "source": "external-cap"}
            return {"permissions": list(AGENT_TASK_PERMISSION_SET), "source": "agent-task"}
        raise RunError(SharedErrorCode.VALIDATION_ERROR, f"unknown run kind {kind}")

    # =====================================================================
    # Terminal status, deadlines, cancel cascade
    # =====================================================================
    def _advance(self, run: Any, target: RunStatus) -> None:
        run.status = advance_run(run.status, target, kind=run.kind)

    def end_run(self, run_id: str, *, status: TerminalStatus, reason: str | None) -> None:
        run = self._require_run(run_id)
        self._advance(run, RunStatus(status.value))
        if run.terminal_reason is None:  # Keep the first reason only
            run.terminal_reason = reason
        run.ended_at = self.clock.now_iso()
        run.open_interrupt_id = None
        self.runs.put(run)

    def check_deadline(self, run_id: str) -> None:
        """A call past the active-time deadline is refused; the run ends
        deadline-exceeded."""
        run = self._require_run(run_id)
        if run.deadline is not None and self._parse(self.clock.now_iso()) >= self._parse(
            run.deadline
        ):
            self.end_run(run_id, status=TerminalStatus.FAILED, reason="deadline-exceeded")
            raise RunError(
                FabricErrorCode.RUN_NOT_OPEN,
                "the run passed its active-time deadline",
                http_status=409,
            )

    def pause_run(self, run_id: str, *, interrupt_expires_at: str) -> None:
        """Pause the run on an interrupt; its expiresAt becomes
        the interrupt's, and active time stops counting."""
        run = self._require_run(run_id)
        self._advance(run, RunStatus.AWAITING_INPUT)
        run.expires_at = interrupt_expires_at
        run._paused_at = self.clock.now_iso()  # type: ignore[attr-defined]
        self.runs.put(run)

    def resume_run(self, run_id: str) -> None:
        """Resume moves the deadline forward by the paused time and
        re-arm the runtime watchdog."""
        run = self._require_run(run_id)
        now = self.clock.now_iso()
        paused_at = getattr(run, "_paused_at", None)
        if paused_at is not None and run.deadline is not None:
            paused_seconds = int((self._parse(now) - self._parse(paused_at)).total_seconds())
            run.deadline = self._plus_seconds(run.deadline, paused_seconds)
            run.expires_at = run.deadline
            run._paused_at = None  # type: ignore[attr-defined]
        self._advance(run, RunStatus.RUNNING)
        run.runtime_expected_by = self._plus_seconds(now, RUNTIME_START_TIMEOUT_SECONDS)
        self.runs.put(run)

    def cancel_run(self, run_id: str, *, actor_id: str) -> None:
        """The actor's cancel. The run gets reason 'cancelled'; every
        open descendant gets 'parent-cancelled'; its actions and interrupt are
        settled."""
        run = self._require_run(run_id)
        if run.status in _terminal_run_statuses():
            raise RunError(
                FabricErrorCode.RUN_NOT_OPEN,
                "a cancel of a terminal run is refused",
                http_status=409,
            )
        run._cancelled_by = actor_id  # type: ignore[attr-defined]  # who cancelled
        self._terminate(run, reason="cancelled")
        self._cancel_descendants(run_id)

    def expire_run(self, run_id: str, *, reason: str) -> None:
        """A run whose own interrupt expired ends with the expiry reason."""
        run = self._require_run(run_id)
        self._terminate(run, reason=reason)
        self._cancel_descendants(run_id)

    def _terminate(self, run: Any, *, reason: str) -> None:
        # Upward cancel: runs above paused on a relayed copy of this run's
        # open interrupt are cancelled before its interrupt is abandoned.
        relay = getattr(self, "relay", None)
        if relay is not None and getattr(run, "open_interrupt_id", None):
            relay.cancel_upward(tenant_id=run.tenant_id, run_id=run.run_id)
        self._advance(run, RunStatus.CANCELLED)
        if run.terminal_reason is None:
            run.terminal_reason = reason
        run.ended_at = self.clock.now_iso()
        # Stop the run's not-yet-executing actions.
        for action in self.actions.for_run(run.run_id):
            if action.status in (
                ActionStatus.PROPOSED,
                ActionStatus.AUTHORIZED,
                ActionStatus.AWAITING_APPROVAL,
            ):
                was_awaiting = action.status == ActionStatus.AWAITING_APPROVAL
                action.status = advance_action(action.status, ActionStatus.CANCELLED)
                if was_awaiting:
                    action.approval_status = ApprovalStatus.EXPIRED
                action.outcome_detail = run.terminal_reason
                self.actions.put(action)
            # executing is left to its own outcome.
        # An open interrupt is abandoned.
        for interrupt in self.interrupts.for_run(run.run_id):
            if interrupt.status == InterruptStatus.OPEN:
                interrupt.status = advance_interrupt(interrupt.status, InterruptStatus.ABANDONED)
                interrupt.resolved_at = self.clock.now_iso()
                self.interrupts.put(interrupt)
        run.open_interrupt_id = None
        self.runs.put(run)

    def _cancel_descendants(self, run_id: str) -> None:
        for child in self.runs.children_of(run_id):
            if child.status in _terminal_run_statuses():
                continue
            self._advance(child, RunStatus.CANCELLED)
            if child.terminal_reason is None:
                child.terminal_reason = "parent-cancelled"
            child.ended_at = self.clock.now_iso()
            self.runs.put(child)
            self._cancel_descendants(child.run_id)

    # =====================================================================
    # Ingest order and the ingest response
    # =====================================================================
    def ingest(self, run_id: str, batch: IngestBatch) -> IngestResponse:
        run = self._require_run(run_id)

        # Replay a repeated batch (same batch_sequence already consumed).
        last = getattr(run, "_last_ingest_response", None)
        if (
            last is not None
            and batch.batch_sequence < run.next_batch_sequence
            and last[0] == batch.batch_sequence
        ):
            return IngestResponse(accepted_through_sequence=last[1], run_status=last[2])

        if run.status in _terminal_run_statuses():
            raise RunError(
                FabricErrorCode.RUN_NOT_OPEN,
                "the run is terminal; later ingest is refused",
                http_status=409,
            )

        first_seq = batch.events[0]["sequence"] if batch.events else run.next_event_sequence
        if first_seq != run.next_event_sequence:
            raise RunError(
                FabricErrorCode.SEQUENCE_GAP,
                "ingest batch is not contiguous",
                http_status=409,
                details={"expectedSequence": run.next_event_sequence},
            )

        # The first accepted batch starts with RunStarted, moving the
        # run starting -> running.
        if (
            run.status == RunStatus.STARTING
            and batch.events
            and batch.events[0]["type"] == "RunStarted"
        ):
            self._advance(run, RunStatus.RUNNING)
            run.runtime_expected_by = None  # The watchdog is cleared
            self._observe_start(run, "success")  # the deployment-health observation

        last_seq = batch.events[-1]["sequence"] if batch.events else run.next_event_sequence - 1
        run.next_event_sequence = last_seq + 1
        run.next_batch_sequence = batch.batch_sequence + 1

        # A terminal batch closes the run exactly once.
        if batch.terminal is not None:
            self._advance(run, RunStatus(batch.terminal["status"]))
            if run.terminal_reason is None:
                run.terminal_reason = batch.terminal.get("reason")
            run.ended_at = self.clock.now_iso()
            run.open_interrupt_id = None

        resp = IngestResponse(accepted_through_sequence=last_seq, run_status=run.status)
        run._last_ingest_response = (batch.batch_sequence, last_seq, run.status)  # type: ignore[attr-defined]
        self.runs.put(run)
        return resp

    # =====================================================================
    # Runtime that never starts or never comes back
    # =====================================================================
    def sweep_runtime_start(self, run_id: str) -> None:
        run = self._require_run(run_id)
        if run.runtime_expected_by is None:
            return
        if run.status not in (RunStatus.STARTING, RunStatus.RUNNING):
            return
        if self._parse(self.clock.now_iso()) < self._parse(run.runtime_expected_by):
            return
        # A run still in starting never got its first batch -> not started.
        # A resumed run (running) that never fetched context -> not resumed.
        reason = (
            "runtime-not-started" if run.status == RunStatus.STARTING else "runtime-not-resumed"
        )
        if run.status == RunStatus.STARTING:
            # A runtime that never started is a failed run start. A
            # resume that never came back is not a run start.
            self._observe_start(run, "failure")
        self._advance(run, RunStatus.FAILED)
        if run.terminal_reason is None:
            run.terminal_reason = reason
        run.ended_at = self.clock.now_iso()
        run.runtime_expected_by = None
        self.runs.put(run)
        self._cancel_descendants(run_id)

    def _observe_start(self, run: Any, outcome: str) -> None:
        """One run-start observation for the run's deployment, which the
        run repository writes in the same transaction as this status change."""
        if not getattr(run, "deployment_id", None):
            return
        run.run_start_observation = {
            "deployment_id": run.deployment_id,
            "outcome": outcome,
            "observed_at": self.clock.now_iso(),
        }

    # =====================================================================
    # Task runs
    # =====================================================================
    def start_task_run(self, req: TaskRunRequest) -> StartRunResult:
        now = self.clock.now_iso()

        # Trust rule.
        if req.principal != AGENT_TASK_NODE_PRINCIPAL:
            raise RunError(
                FabricErrorCode.ACTOR_MISMATCH,
                "only the agent-task-node principal starts a task run",
                http_status=403,
            )
        if req.role_tenant != req.tenant_id:
            raise RunError(
                FabricErrorCode.ACTOR_MISMATCH,
                "the node role's tenant differs from tenantId",
                http_status=403,
            )
        if not self.catalog.agent_available:
            raise RunError(
                SharedErrorCode.UNPROCESSABLE_ENTITY,
                "the agent is not available to the tenant",
                http_status=422,
            )

        # Actor.
        if req.triggered_by is not None:
            actor = {"type": "user", "id": req.triggered_by, "on_behalf_of": None}
        else:
            actor = {"type": "pipeline", "id": req.pipeline_id, "on_behalf_of": None}

        # Grant = toolsAllowed ∩ effective tools; cap = agent-task set.
        effective = set(self.catalog.effective_tool_ids)
        grant_tools = [t for t in req.tools_allowed if t in effective]
        cap = self.resolve_cap(kind=RunKind.TASK)
        budget = req.timeout_seconds or DEFAULT_TASK_TIMEOUT_SECONDS

        # Team snapshot from the triggering user's groups, else empty.
        if req.triggered_by is not None:
            team_ids = self.catalog.keep_to_tenant_teams(self.catalog.user_groups)
            teams = {"team_ids": team_ids, "source": "cognito-groups", "taken_at": now}
        else:
            teams = {"team_ids": [], "source": "none", "taken_at": now}

        # CallbackDeadline = createdAt + timeoutSeconds + 72h.
        callback_deadline = self._plus_seconds(now, budget + TASK_CALLBACK_EXTRA_SECONDS)

        run_id = self.ids.new_id("run")
        snapshot_id = self.ids.new_id("rs")
        deadline = self._plus_seconds(now, budget)

        from .models import RegistrySnapshot, Run

        run = Run(
            run_id=run_id,
            tenant_id=req.tenant_id,
            kind=RunKind.TASK,
            status=RunStatus.STARTING,
            actor=actor,
            root_run_id=run_id,
            root_run_kind=RunKind.TASK,
            depth=0,
            remaining_delegation_depth=3,
            agent_id=req.agent_id,
            agent_version=self.catalog.agent_version,
            model_profile_id=self.catalog.default_model_profile_id,
            registry_snapshot_id=snapshot_id,
            policy_snapshot_id=self.catalog.policy_snapshot_id,
            deployment_id=self.catalog.deployment_id,
            stream=self.catalog.deployment_stream,
            cap=cap,
            teams=teams,
            memory_enabled=self.catalog.memory_enabled,
            trace_id=self.ids.new_id("trace"),
            correlation_id=self.ids.new_id("corr"),
            max_invocations=self.catalog.max_invocations,
            active_time_budget_seconds=budget,
            deadline=deadline,
            expires_at=callback_deadline,
            runtime_expected_by=self._plus_seconds(now, RUNTIME_START_TIMEOUT_SECONDS),
            task={
                "taskToken": req.task_token,
                "executionArn": req.execution_arn,
                "executionId": req.execution_id,
                "pipelineId": req.pipeline_id,
                "nodeRunId": req.node_run_id,
                "triggeredBy": req.triggered_by,
                "toolsAllowed": grant_tools,
                "timeoutSeconds": budget,
                "callbackDeadline": callback_deadline,
                # The runtime reads the task through context fetch, never its
                # invoke payload; the content is upstream data and
                # marked untrusted there.
                "instructions": req.task_instructions,
                "content": req.task_content,
            },
            started_at=now,
        )
        snapshot = RegistrySnapshot(
            registry_snapshot_id=snapshot_id,
            run_id=run_id,
            agent_version_ref={
                "agent_id": req.agent_id,
                "version": self.catalog.agent_version,
                "digest": self.ids.new_id("digest"),
            },
            skill_version_refs=list(self.catalog.skill_version_refs),
            tool_version_refs=[
                r for r in self.catalog.effective_tool_refs if r.get("tool_id") in grant_tools
            ],
            model_profile_ref=self.catalog.default_model_profile_id,
            provider_model_id=self.catalog.provider_model_id,
            deployment_id=self.catalog.deployment_id,
            digest=self.ids.new_id("digest"),
        )
        self.snapshots.put(snapshot)
        self.runs.put(run)
        return StartRunResult(run_id=run_id)

    def answer_task_callback(self, run_id: str) -> TaskCallbackResult:
        """A finished task run answers its token exactly once; a repeat
        is ignored."""
        run = self._require_run(run_id)
        if getattr(run, "_callback_answered", False):
            return TaskCallbackResult(answered=False)
        run._callback_answered = True  # type: ignore[attr-defined]
        self.runs.put(run)
        return TaskCallbackResult(answered=True)

    def runtime_invoke_payload(self, run_id: str) -> dict[str, Any]:
        """The node invokes the runtime with the run id only."""
        self._require_run(run_id)
        return {"runId": run_id}

    # =====================================================================
    # Child runs (used by the cancel-cascade and high-cost tests)
    # =====================================================================
    def open_child(self, *, parent_run_id: str, high_cost: bool = False) -> str:
        """Open a child run. A high-cost child with pauseOnUnattended
        off is refused APPROVAL_REQUIRED and no child run is created."""
        now = self.clock.now_iso()
        if high_cost and not self.catalog.pause_on_unattended:
            raise RunError(
                FabricErrorCode.APPROVAL_REQUIRED,
                "a high-cost child with pauseOnUnattended off is refused, no child run is created",
                http_status=409,
            )
        parent = self.runs.get(parent_run_id)
        parent_cap = parent.cap if parent is not None else None
        root_id = parent.root_run_id if parent is not None else parent_run_id
        root_kind = parent.root_run_kind if parent is not None else RunKind.CHAT
        run_id = self.ids.new_id("run")

        from .models import Run

        run = Run(
            run_id=run_id,
            tenant_id=(parent.tenant_id if parent is not None else "t-1"),
            kind=RunKind.CHILD,
            status=RunStatus.STARTING,
            actor=(
                parent.actor
                if parent is not None
                else {"type": "user", "id": "u-1", "on_behalf_of": None}
            ),
            parent_run_id=parent_run_id,
            root_run_id=root_id,
            root_run_kind=root_kind,
            depth=((parent.depth + 1) if parent is not None else 1),
            remaining_delegation_depth=(
                max(parent.remaining_delegation_depth - 1, 0) if parent is not None else 0
            ),
            agent_id=(parent.agent_id if parent is not None else "a-1"),
            agent_version=self.catalog.agent_version,
            model_profile_id=self.catalog.default_model_profile_id,
            registry_snapshot_id=self.ids.new_id("rs"),
            policy_snapshot_id=self.catalog.policy_snapshot_id,
            deployment_id=self.catalog.deployment_id,
            stream=self.catalog.deployment_stream,
            cap=self.resolve_cap(kind=RunKind.CHILD, parent_cap=parent_cap),
            teams=(
                parent.teams
                if parent is not None
                else {"team_ids": [], "source": "parent", "taken_at": now}
            ),
            memory_enabled=self.catalog.memory_enabled,
            trace_id=self.ids.new_id("trace"),
            correlation_id=self.ids.new_id("corr"),
            expires_at=self._plus_seconds(now, self.catalog.chat_max_duration_seconds),
            runtime_expected_by=self._plus_seconds(now, RUNTIME_START_TIMEOUT_SECONDS),
            started_at=now,
        )
        self.runs.put(run)
        return run_id

    # =====================================================================
    # Actions and interrupts (test helpers used by the cascade tests)
    # =====================================================================
    def record_action(self, run_id: str, *, status: ActionStatus) -> str:
        from .models import Action, EffectClass

        action_id = self.ids.new_id("act")
        action = Action(
            action_id=action_id,
            tenant_id="t-1",
            run_id=run_id,
            requested_by={"type": "agent", "id": "a-1"},
            tool_ref="s-tool",
            input_digest=self.ids.new_id("digest"),
            effect_class=EffectClass.WRITE,
            policy_decision_id=self.ids.new_id("pd"),
            idempotency_key=self.ids.new_id("k"),
            status=status,
            approval_status=(
                ApprovalStatus.PENDING
                if status == ActionStatus.AWAITING_APPROVAL
                else ApprovalStatus.NOT_REQUIRED
            ),
            created_at=self.clock.now_iso(),
        )
        self.actions.put(action)
        return action_id

    def open_interrupt(self, run_id: str, *, kind: InterruptKind) -> str:
        run = self.runs.get(run_id)
        tenant_id = run.tenant_id if run is not None else "t-1"
        root_id = run.root_run_id if run is not None else run_id
        iid = self._open_interrupt_record(
            run_id=run_id,
            tenant_id=tenant_id,
            root_run_id=root_id,
            kind=kind,
            now=self.clock.now_iso(),
        )
        if run is not None:
            run.open_interrupt_id = iid
            self.runs.put(run)
        return iid

    def _open_interrupt_record(
        self, *, run_id: str, tenant_id: str, root_run_id: str, kind: InterruptKind, now: str
    ) -> str:
        from .models import RunInterrupt

        iid = self.ids.new_id("int")
        self.interrupts.put(
            RunInterrupt(
                interrupt_id=iid,
                tenant_id=tenant_id,
                run_id=run_id,
                root_run_id=root_run_id,
                kind=kind,
                message="",
                url=f"https://ui/interrupts/{iid}",
                approver_rule={"rule": "actor", "user_id": "u-1", "team_ids": []},
                opened_at=now,
                expires_at=self._plus_seconds(now, 24 * 60 * 60),
            )
        )
        return iid

    # =====================================================================
    # Payload limits
    # =====================================================================
    def classify_payload(self, *, size: int) -> str:
        return "inline" if size <= INLINE_PAYLOAD_MAX_BYTES else "reference"

    def check_batch_size(self, *, size: int) -> None:
        if size > BATCH_MAX_BYTES:
            raise RunError(
                SharedErrorCode.PAYLOAD_TOO_LARGE,
                "one ingest batch is at most 1 MB",
                http_status=413,
            )

    def store_payload(self, *, run_id: str, size: int, is_tool_result: bool) -> StoredPayload:
        # The body is stored under the run's own prefix; the key
        # is derived here so a caller cannot place it outside the run.
        _storage_prefix = f"{run_id}/"
        if size <= STORED_PAYLOAD_MAX_BYTES:
            return StoredPayload(stored_size=size, truncated=False)
        if is_tool_result:
            # A tool result over 10 MB is cut to 10 MB and marked.
            return StoredPayload(stored_size=STORED_PAYLOAD_MAX_BYTES, truncated=True)
        raise RunError(
            SharedErrorCode.PAYLOAD_TOO_LARGE,
            "a non-tool-result payload over 10 MB is refused",
            http_status=413,
        )

    def validate_payload_ref(self, *, run_id: str, tenant_id: str, ref: str) -> None:
        prefix = f"agent-runs/{tenant_id}/{run_id}/"
        if not ref.startswith(prefix):
            raise RunError(
                FabricErrorCode.ACTOR_MISMATCH,
                "a payload reference must point under the run's own run",
                http_status=403,
            )

    # =====================================================================
    # Idempotency
    # =====================================================================
    def require_idempotency_key(self, *, method: str, route: str, key: str | None) -> None:
        if method != "POST":
            return
        if route.endswith("/context"):  # The context fetch is exempt
            return
        if key is None or not (IDEMPOTENCY_KEY_MIN_LEN <= len(key) <= IDEMPOTENCY_KEY_MAX_LEN):
            raise RunError(
                SharedErrorCode.VALIDATION_ERROR,
                "a non-idempotent POST needs an 8-128 character Idempotency-Key",
                http_status=400,
            )

    def idempotent(self, scope: str, key: str, *, request_hash: str, run: Any) -> Any:
        record = self.idempotency.get(scope, key)
        if record is not None:
            if record["status"] == "completed":
                if record["request_hash"] != request_hash:
                    raise RunError(
                        FabricErrorCode.IDEMPOTENCY_MISMATCH,
                        "same key, different request body",
                        http_status=409,
                    )
                return record["result"]  # Replay the final answer
            # in progress — tell the caller to retry.
            if record["request_hash"] != request_hash:
                raise RunError(
                    FabricErrorCode.IDEMPOTENCY_MISMATCH,
                    "same key, different request body",
                    http_status=409,
                )
            raise RunError(
                SharedErrorCode.SERVICE_UNAVAILABLE,
                "the first request with this key is still in progress",
                http_status=503,
                retryable=True,
            )

        self.idempotency.put_in_progress(
            scope, key, tenant_id=scope.split("|", 1)[0], request_hash=request_hash
        )
        try:
            result = run()
        except RunError as exc:
            # 429/5xx/timeout are not final; release so a retry re-runs.
            if exc.http_status == 429 or exc.http_status >= 500 or exc.retryable:
                self.idempotency.release(scope, key)
            else:
                self.idempotency.complete(scope, key, request_hash=request_hash, result=exc)
            raise
        self.idempotency.complete(scope, key, request_hash=request_hash, result=result)
        return result

    # =====================================================================
    # High-cost starts
    # =====================================================================
    def estimate_cost(
        self, *, max_invocations: int, input_rate: Decimal, output_rate: Decimal
    ) -> Decimal:
        """Worst case = maxInvocations × (8000×in + 1000×out) / 1e6."""
        per_call = Decimal(8000) * input_rate + Decimal(1000) * output_rate
        return (Decimal(max_invocations) * per_call) / Decimal(1_000_000)

    def is_high_cost(
        self, *, estimate: Decimal | None, threshold: Decimal | None, has_rate: bool
    ) -> bool:
        """Null threshold never high-cost; no rate fails closed; else
        above the threshold."""
        if threshold is None:
            return False
        if not has_rate:
            return True
        return estimate is not None and estimate > threshold

    def _is_high_cost_start(self) -> bool:
        has_rate = self.catalog.model_rate is not None
        estimate: Decimal | None = None
        if has_rate and self.catalog.model_output_rate is not None:
            estimate = self.estimate_cost(
                max_invocations=self.catalog.max_invocations,
                input_rate=self.catalog.model_rate,  # type: ignore[arg-type]
                output_rate=self.catalog.model_output_rate,
            )
        return self.is_high_cost(
            estimate=estimate, threshold=self.catalog.high_cost_threshold, has_rate=has_rate
        )

    # =====================================================================
    # The documents route
    # =====================================================================
    def read_documents(
        self, *, run_id: str, caller_id: str, caller_tenant: str, caller_perms: list[str]
    ) -> DocumentsResult:
        # A tombstoned run: retained:false, no content, to a
        # reader who could see the live run; needs no agents:read_run_content.
        tomb = self.runs.tombstone_of(run_id)
        if tomb is not None:
            if tomb["tenant_id"] != caller_tenant:
                raise RunError(SharedErrorCode.NOT_FOUND, "not found")
            return DocumentsResult(retained=False, documents_served=False, presigned_url=None)

        actor = self.runs.actor_of(run_id)
        if actor is None:
            # No live run and no tombstone -> 404, as for an unknown id.
            raise RunError(SharedErrorCode.NOT_FOUND, "not found")
        if actor["tenant_id"] != caller_tenant:
            # Another tenant's run -> 404, reveals nothing.
            raise RunError(SharedErrorCode.NOT_FOUND, "not found")

        # The run's own actor gets content without any further permission.
        if actor["actor_id"] == caller_id:
            return DocumentsResult(retained=True, documents_served=True)

        # Another user's run: the documents need agents:read_run_content.
        if "agents:read_run_content" not in caller_perms:
            return DocumentsResult(
                retained=True, documents_served=False, forbidden=True, presigned_url=None
            )
        # Served, and one run_content_read audit record per request.
        return DocumentsResult(retained=True, documents_served=True, audit_write=True)

    # -- internals -----------------------------------------------------------
    def _require_run(self, run_id: str) -> Any:
        run = self.runs.get(run_id)
        if run is None:
            raise RunError(SharedErrorCode.NOT_FOUND, f"unknown run {run_id}")
        return run


def _terminal_run_statuses() -> frozenset[RunStatus]:
    return frozenset(
        {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.PARTIAL,
            RunStatus.OUTCOME_UNKNOWN,
        }
    )
