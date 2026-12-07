"""DelegationService (including the upward cancel).

Every delegation is denied unless the bound parent run is open, belongs to the
caller in the caller's tenant, and the caller holds ``agents:invoke``.
The capability must resolve to an active agent. The grant is narrowed:
tools are the parent's ∩ the requested ∩ the child's, depth and
invocations shrink, and the deadline is the earliest of the
child version's duration, the requested seconds capped at 840 s and the
parent's deadline. The child copies the parent's tenant, actor, cap,
team snapshot and trace, and Router picks it an IAM-inbound deployment.
Token and cost budgets are kept and reported, never enforced.
Only the parent run reads the result.

A child's interrupt reaches the parent through the parent's own pause, under
an id the parent mints with ``relayedFrom``. ``relay_chain`` finds the
interrupt at the bottom from either id, ``resolve_chain`` answers every copy in
one pass, and ``runs_to_resume`` orders the resume bottom up. A run
that ends holding an open interrupt cancels each run above paused on a relayed
copy, with reason ``cancelled``.

Pure domain service: repositories, the agent lookup, Router, clock and ids are
injected. Zero AWS imports.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from .errors import FabricError, FabricErrorCode, NotFoundError, UnprocessableError
from .models import (
    DelegationGrant,
    InterruptStatus,
    Run,
    RunKind,
    RunStatus,
)
from .state_machines import advance_interrupt, advance_run

#: The delegation worker runs on HEAVY (15 minutes); a child may
#: run at most this long so its terminal batch lands inside the invoke.
MAX_DELEGATION_SECONDS = 840
#: A child's runtime must start within this window.
RUNTIME_START_TIMEOUT_SECONDS = 120
AGENTS_INVOKE = "agents:invoke"

_OPEN = frozenset(
    {
        RunStatus.STARTING,
        RunStatus.RUNNING,
        RunStatus.AWAITING_INPUT,
        RunStatus.AWAITING_APPROVAL,
        RunStatus.AWAITING_AUTHORIZATION,
    }
)
_TERMINAL = frozenset(
    {
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.PARTIAL,
        RunStatus.OUTCOME_UNKNOWN,
    }
)


class AgentLookup(Protocol):
    def resolve(self, capability: str) -> tuple[str, Any]: ...
    def version(self, agent_id: str, version: str) -> Any: ...


class DeploymentPicker(Protocol):
    def pick(self, agent_id: str, version: str, *, run_kind: RunKind, tenant_id: str) -> Any: ...


def _denied(message: str) -> FabricError:
    return FabricError(FabricErrorCode.DELEGATION_DENIED, message)


def _at(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


class DelegationService:
    def __init__(
        self,
        *,
        runs: Any,
        grants: Any,
        interrupts: Any,
        agents: AgentLookup,
        router: DeploymentPicker,
        clock: Any,
        ids: Any,
        stream_for: Any = None,
        external_agents: Any = None,
    ) -> None:
        #: The tenant's externalClients.allowedAgentIds, for a parent that
        #: is an external run (start_agent_run). None allows none.
        self._external_agents = external_agents or (lambda _tenant_id: [])
        # The pinned deployment's runtime, as the guard binds it.
        self._stream_for = stream_for or (lambda _deployment: None)
        self._runs = runs
        self._grants = grants
        self._interrupts = interrupts
        self._agents = agents
        self._router = router
        self._clock = clock
        self._ids = ids

    # ------------------------------------------------------------------ request

    def request(
        self,
        *,
        tenant_id: str,
        parent_run_id: str,
        actor_id: str,
        permissions: set[str],
        body: dict[str, Any],
    ) -> tuple[DelegationGrant, Run]:
        parent = self._runs.get(parent_run_id, tenant_id=tenant_id) if parent_run_id else None
        if parent is None or parent.tenant_id != tenant_id:
            raise _denied("no open parent run is bound to this call")
        if parent.status not in (RunStatus.STARTING, RunStatus.RUNNING):
            raise _denied("the parent run is not running")
        if (parent.actor or {}).get("id") != actor_id:
            raise _denied("the parent run belongs to another actor")
        if AGENTS_INVOKE not in permissions:
            raise _denied("the parent lacks agents:invoke")

        task = str(body.get("task") or "").strip()
        if not task:
            raise UnprocessableError("task is required", field="task")
        capability = str(body.get("capability") or "").strip()
        try:
            child_agent_id, child_version = self._agents.resolve(capability)
        except FabricError as exc:
            raise _denied(f"no active agent offers {capability!r}") from exc
        if parent.kind is RunKind.EXTERNAL and child_agent_id not in set(
            self._external_agents(tenant_id)
        ):
            raise _denied("the agent is not allowed for external clients")

        if parent.remaining_delegation_depth <= 0:
            raise FabricError(FabricErrorCode.LIMIT_EXCEEDED, "the parent may not delegate deeper")

        allowed = self._narrowed_tools(parent, child_version, body.get("requestedToolIds"))
        max_invocations = child_version.limits.max_invocations
        parent_grant = self._grant_of(parent)
        if parent_grant is not None:
            max_invocations = min(max_invocations, parent_grant.max_invocations)

        now = _at(self._clock.now_iso())
        deadline = self._deadline(now, parent, child_version, body.get("deadlineSeconds"))
        remaining = min(
            parent.remaining_delegation_depth - 1, child_version.limits.max_delegation_depth
        )
        # Router refuses with NO_HEALTHY_DEPLOYMENT before anything is written.
        deployment = self._router.pick(
            child_agent_id, child_version.version, run_kind=RunKind.CHILD, tenant_id=tenant_id
        )

        delegation_id = self._ids.new_id("dlg")
        child_run_id = self._ids.new_id("run")
        grant = DelegationGrant(
            delegation_id=delegation_id,
            tenant_id=tenant_id,
            parent_run_id=parent.run_id,
            child_run_id=child_run_id,
            child_agent_id=child_agent_id,
            capability=capability or None,
            task=task,
            allowed_tool_ids=allowed,
            max_depth=remaining,
            max_invocations=max_invocations,
            max_tokens=_int_or_none(body.get("maxTokens")),
            max_cost=_decimal_or_none(body.get("maxCost")),
            deadline=_iso(deadline),
            created_at=_iso(now),
        )
        child = Run(
            run_id=child_run_id,
            tenant_id=tenant_id,
            kind=RunKind.CHILD,
            status=RunStatus.STARTING,
            actor=dict(parent.actor),
            parent_run_id=parent.run_id,
            root_run_id=parent.root_run_id,
            root_run_kind=parent.root_run_kind,
            delegation_id=delegation_id,
            depth=parent.depth + 1,
            remaining_delegation_depth=remaining,
            agent_id=child_agent_id,
            agent_version=child_version.version,
            model_profile_id=child_version.default_model_profile_id,
            policy_snapshot_id=parent.policy_snapshot_id,
            deployment_id=deployment.deployment_id,
            stream=self._stream_for(deployment),
            cap={"permissions": (parent.cap or {}).get("permissions"), "source": "parent"},
            teams=dict(parent.teams),
            memory_enabled=False,  # a child has no conversation to remember
            trace_id=parent.trace_id,
            correlation_id=parent.correlation_id,
            max_invocations=max_invocations,
            deadline=_iso(deadline),
            expires_at=_iso(deadline),
            runtime_expected_by=_iso(now + timedelta(seconds=RUNTIME_START_TIMEOUT_SECONDS)),
            task={
                "instructions": task,
                "content": json.dumps(body.get("inputs") or {}, sort_keys=True),
                "toolsAllowed": allowed,
            },
            started_at=_iso(now),
        )
        self._grants.put(grant)
        self._runs.put(child)
        return grant, child

    # ------------------------------------------------------------------ result

    def result(self, *, tenant_id: str, bound_run_id: str, delegation_id: str) -> dict[str, Any]:
        grant = self._grants.get(tenant_id, delegation_id)
        if grant is None:
            raise NotFoundError(f"delegation {delegation_id} not found")
        if grant.parent_run_id != bound_run_id:
            raise FabricError(
                FabricErrorCode.DELEGATION_DENIED,
                "only the parent run reads a delegation",
                http_status=403,
            )
        child = self._runs.get(grant.child_run_id, tenant_id=tenant_id)
        status = child.status if child is not None else grant.status
        view: dict[str, Any] = {
            "delegationId": grant.delegation_id,
            "childRunId": grant.child_run_id,
            "status": "started" if status is RunStatus.STARTING else status.value,
        }
        if status in _TERMINAL:
            view["parts"] = list(grant.parts)
            usage = grant.usage or {}
            view["usage"] = {
                "inputTokens": int(usage.get("input_tokens") or 0),
                "outputTokens": int(usage.get("output_tokens") or 0),
                **({"cost": float(usage["cost"])} if usage.get("cost") is not None else {}),
            }
            return view
        view["interrupt"] = self._interrupt_view(child)
        return view

    def record_child_end(
        self,
        child_run_id: str,
        *,
        tenant_id: str,
        status: RunStatus,
        parts: list[dict[str, Any]],
        usage: dict[str, Any],
    ) -> DelegationGrant | None:
        """Keep the child's answer and usage on its grant once it ends."""
        grant = self._grants.for_child(tenant_id, child_run_id)
        if grant is None:
            return None
        ended = grant.model_copy(
            update={"status": status, "parts": list(parts), "usage": dict(usage)}
        )
        self._grants.put(ended)
        return ended

    # ------------------------------------------------------------------ relay

    def relay_chain(self, *, tenant_id: str, interrupt_id: str) -> tuple[Any, list[Any]]:
        """The interrupt at the bottom, and the chain bottom first, from either id."""
        start = self._interrupts.get_by_id(tenant_id, interrupt_id)
        if start is None:
            raise NotFoundError(f"interrupt {interrupt_id} not found")
        bottom = start
        seen = {bottom.interrupt_id}
        while bottom.relayed_from:
            below = self._interrupts.get_by_id(
                tenant_id, bottom.relayed_from.get("interruptId", "")
            )
            if below is None or below.interrupt_id in seen:
                break
            seen.add(below.interrupt_id)
            bottom = below
        chain = [bottom]
        current = bottom
        while True:
            above = self._copy_above(tenant_id, current)
            if above is None or above.interrupt_id in {i.interrupt_id for i in chain}:
                break
            chain.append(above)
            current = above
        return bottom, chain

    def resolve_chain(
        self, *, tenant_id: str, interrupt_id: str, outcome: str, answered_by: str
    ) -> list[Any]:
        _, chain = self.relay_chain(tenant_id=tenant_id, interrupt_id=interrupt_id)
        now = self._clock.now_iso()
        resolved = []
        for interrupt in chain:
            if interrupt.status is not InterruptStatus.OPEN:
                continue
            interrupt.status = advance_interrupt(interrupt.status, InterruptStatus.ANSWERED)
            interrupt.outcome = outcome
            interrupt.answered_by = answered_by
            interrupt.resolved_at = now
            self._interrupts.put(interrupt)
            resolved.append(interrupt)
        return resolved

    def runs_to_resume(self, *, tenant_id: str, interrupt_id: str) -> list[Run]:
        _, chain = self.relay_chain(tenant_id=tenant_id, interrupt_id=interrupt_id)
        runs = [self._runs.get(i.run_id, tenant_id=tenant_id) for i in chain]
        return [r for r in runs if r is not None]

    # ------------------------------------------------------------------ upward cancel

    def cancel_upward(self, *, tenant_id: str, run_id: str) -> list[Run]:
        """Cancel the runs above that are paused on a relayed copy of this run's
        open interrupt, abandoning the chain's interrupts."""
        run = self._runs.get(run_id, tenant_id=tenant_id)
        if run is None or not run.open_interrupt_id:
            return []
        interrupt = self._interrupts.get_by_id(tenant_id, run.open_interrupt_id)
        if interrupt is None:
            return []
        _, chain = self.relay_chain(tenant_id=tenant_id, interrupt_id=interrupt.interrupt_id)
        if len(chain) < 2:
            return []
        now = self._clock.now_iso()
        for copy in chain:
            if copy.status is InterruptStatus.OPEN:
                copy.status = advance_interrupt(copy.status, InterruptStatus.ABANDONED)
                copy.resolved_at = now
                self._interrupts.put(copy)
        cancelled: list[Run] = []
        for copy in chain[1:]:
            above = self._runs.get(copy.run_id, tenant_id=tenant_id)
            if above is None or above.status in _TERMINAL:
                continue
            above.status = advance_run(above.status, RunStatus.CANCELLED, kind=above.kind)
            if above.terminal_reason is None:
                above.terminal_reason = "cancelled"
            above.ended_at = now
            above.open_interrupt_id = None
            self._runs.put(above)
            cancelled.append(above)
        return cancelled

    # ------------------------------------------------------------------ internal

    def _copy_above(self, tenant_id: str, interrupt: Any) -> Any:
        run = self._runs.get(interrupt.run_id, tenant_id=tenant_id)
        if run is None or not run.parent_run_id:
            return None
        parent = self._runs.get(run.parent_run_id, tenant_id=tenant_id)
        if parent is None or not parent.open_interrupt_id:
            return None
        copy = self._interrupts.get_by_id(tenant_id, parent.open_interrupt_id)
        if copy is None or (copy.relayed_from or {}).get("interruptId") != interrupt.interrupt_id:
            return None
        return copy

    def _grant_of(self, run: Run) -> DelegationGrant | None:
        if run.kind is not RunKind.CHILD or not run.delegation_id:
            return None
        return self._grants.get(run.tenant_id, run.delegation_id)

    def _narrowed_tools(self, parent: Run, child_version: Any, requested: Any) -> list[str]:
        parent_grant = self._grant_of(parent)
        if parent_grant is not None:
            parent_tools = list(parent_grant.allowed_tool_ids)
        else:
            parent_version = self._agents.version(parent.agent_id or "", parent.agent_version or "")
            parent_tools = list(parent_version.direct_tool_ids) if parent_version else []
        child_tools = set(child_version.direct_tool_ids)
        narrowed = [t for t in parent_tools if t in child_tools]
        if requested is not None:
            asked = {str(t) for t in requested}
            narrowed = [t for t in narrowed if t in asked]
        return list(dict.fromkeys(narrowed))

    @staticmethod
    def _deadline(now: datetime, parent: Run, child_version: Any, seconds: Any) -> datetime:
        candidates = [now + timedelta(seconds=child_version.limits.max_duration_seconds)]
        cap = MAX_DELEGATION_SECONDS
        if seconds is not None:
            try:
                cap = min(int(seconds), MAX_DELEGATION_SECONDS)
            except (TypeError, ValueError) as exc:
                raise UnprocessableError(
                    "deadlineSeconds must be an integer", field="deadlineSeconds"
                ) from exc
            if cap < 1:
                raise UnprocessableError(
                    "deadlineSeconds must be positive", field="deadlineSeconds"
                )
        candidates.append(now + timedelta(seconds=cap))
        parent_end = parent.deadline or parent.expires_at
        if parent_end:
            candidates.append(_at(parent_end))
        return min(candidates)

    def _interrupt_view(self, child: Run | None) -> dict[str, Any] | None:
        if child is None or not child.open_interrupt_id:
            return None
        interrupt = self._interrupts.get_by_id(child.tenant_id, child.open_interrupt_id)
        if interrupt is None or interrupt.status is not InterruptStatus.OPEN:
            return None
        view: dict[str, Any] = {
            "interruptId": interrupt.interrupt_id,
            "kind": interrupt.kind.value,
            "message": interrupt.message,
            "responseSchema": interrupt.response_schema,
            "url": interrupt.url,
            "expiresAt": interrupt.expires_at,
        }
        if interrupt.action_id:
            view["actionId"] = interrupt.action_id
        if interrupt.attempt_id:
            view["attemptId"] = interrupt.attempt_id
        return view


def _int_or_none(raw: Any) -> int | None:
    if raw is None:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise UnprocessableError("maxTokens must be an integer", field="maxTokens") from exc


def _decimal_or_none(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError) as exc:
        raise UnprocessableError("maxCost must be a number", field="maxCost") from exc
