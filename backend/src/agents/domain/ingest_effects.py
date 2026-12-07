"""ingest side effects (contract-summary ``side_effects``).

After RunService accepts a batch (order, status, terminal), this applies what
the batch means for the rest of the Fabric:

* every event is kept in the run's partition, for
  ``GET /agents/runs/{runId}/events`` and the run detail;
* the batch's assistant and tool messages are appended to the chat's session
  through SessionService (MessageCompleted);
* ``ApprovalRequested``, ``AuthorizationRequired`` and ``InputRequired`` open a
  RunInterrupt and move the run to ``awaiting-approval``,
  ``awaiting-authorization`` or ``awaiting-input``. An approval also opens its
  action (``awaiting-approval``) and approval request, so the decision route has
  something to decide (the reversed edge). A relayed approval opens no
  action: the child's action is the record of truth;
* ``usage`` entries become cost facts, priced through at ingest, or stored
  unpriced. Fact ids are deterministic, so a redelivered batch bills
  once.

Ports are injected, so this module stays free of AWS.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Protocol

from .models import EffectClass, InterruptKind, RunStatus
from .runs import IngestBatch
from .state_machines import advance_run

#: Interrupt event type -> (interrupt kind, the run's paused status).
_INTERRUPTS: dict[str, tuple[InterruptKind, RunStatus]] = {
    "ApprovalRequested": (InterruptKind.APPROVAL, RunStatus.AWAITING_APPROVAL),
    "AuthorizationRequired": (InterruptKind.AUTHORIZATION, RunStatus.AWAITING_AUTHORIZATION),
    "InputRequired": (InterruptKind.INPUT, RunStatus.AWAITING_INPUT),
}


class Pricing(Protocol):
    def price_call(self, **kwargs: Any) -> dict[str, Any] | None: ...


class CostSink(Protocol):
    def put_fact(self, fact: Any, *, agent_id: str = "") -> bool: ...


def _is_task(run: Any) -> bool:
    return getattr(run.kind, "value", run.kind) == "task"


def _digest(value: Any) -> str:
    return (
        "sha256:"
        + hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()
    )


class IngestEffects:
    def __init__(
        self,
        *,
        tenant_id: str,
        runs: Any,
        events: Any,
        sessions: Any,
        interrupts: Any,
        interrupt_service: Any,
        actions: Any,
        action_service: Any,
        pricing: Pricing,
        costs: CostSink,
        outputs: Any = None,
        ui_base_url: str = "",
        delegations: Any = None,
    ) -> None:
        self._delegations = delegations
        self._tenant_id = tenant_id
        self._runs = runs
        self._events = events
        self._sessions = sessions
        self._interrupts = interrupts
        self._interrupt_service = interrupt_service
        self._actions = actions
        self._action_service = action_service
        self._pricing = pricing
        self._costs = costs
        self._outputs = outputs
        self._ui_base_url = ui_base_url

    def apply(self, run_id: str, batch: IngestBatch) -> None:
        run = self._runs.get(run_id, tenant_id=self._tenant_id)
        if run is None:
            return
        if batch.events:
            self._events.put_events(tenant_id=run.tenant_id, run_id=run.run_id, events=batch.events)
        self._append_messages(run, batch.messages)
        self._record_usage(run, batch.usage)
        for event in batch.events:
            if event.get("type") in _INTERRUPTS:
                self._open_interrupt(run, event)
        if batch.terminal and _is_task(run):
            self._complete_task(run, batch)
        if batch.terminal and getattr(run.kind, "value", run.kind) == "child":
            self._complete_child(run, batch)

    # -- task completion (AgentTaskCompleted) ---------------------------

    def _complete_task(self, run: Any, batch: IngestBatch) -> None:
        """Store the task's answer and emit AgentTaskCompleted with the run row.

        The task-callback worker answers the pipeline step's token from this
        event. The event id is derived from the run, so a repeated write is the
        same outbox row (a MODIFY, which the dispatcher does not relay).
        """
        from .models import OutboxRecord

        status = str((batch.terminal or {}).get("status") or "completed")
        text = "\n".join(
            str((part.get("payload") or {}).get("text") or "")
            for message in batch.messages
            if message.get("role") == "assistant"
            for part in message.get("parts") or []
            if part.get("type") == "text"
        )
        output_ref = ""
        if self._outputs is not None:
            body = json.dumps({"runId": run.run_id, "status": status, "output": text}).encode()
            output_ref = self._outputs.put_output(
                tenant_id=run.tenant_id, run_id=run.run_id, body=body
            )
        now = datetime.now(UTC).isoformat()
        event_id = f"agent-task-completed-{run.run_id}"
        detail = {
            "tenant_id": run.tenant_id,
            "event_id": event_id,
            "correlation_id": getattr(run, "correlation_id", None) or event_id,
            "performed_by": "agents-runtime",
            "acting_service": "agents",
            "schema_version": "2",
            "occurred_at": now,
            "run_id": run.run_id,
            "status": status,
            **({"output_ref": output_ref} if output_ref else {}),
        }
        fresh = self._runs.get(run.run_id, tenant_id=run.tenant_id) or run
        self._runs.put_run_with_outbox(
            fresh,
            OutboxRecord(
                event_id=event_id,
                tenant_id=run.tenant_id,
                detail_type="AgentTaskCompleted",
                detail=detail,
                correlation_ids={"correlation_id": detail["correlation_id"]},
                performed_by="agents-runtime",
                acting_service="agents",
                created_at=now,
            ),
        )

    # -- delegated child runs -------------------------------

    def _complete_child(self, run: Any, batch: IngestBatch) -> None:
        """Keep a child's answer and usage on its grant for get_delegation_result."""
        if self._delegations is None:
            return
        from .models import RunStatus

        parts = [
            part
            for message in batch.messages
            if message.get("role") == "assistant"
            for part in message.get("parts") or []
        ]
        fresh = self._runs.get(run.run_id, tenant_id=run.tenant_id) or run
        usage = dict(getattr(fresh, "usage_summary", None) or {})
        self._delegations.record_child_end(
            run.run_id,
            tenant_id=run.tenant_id,
            status=RunStatus(str((batch.terminal or {}).get("status") or "completed")),
            parts=parts,
            usage={
                "input_tokens": int(usage.get("input_tokens") or 0),
                "output_tokens": int(usage.get("output_tokens") or 0),
                "cost": usage.get("cost"),
            },
        )

    # -- messages ------------------------------------------------------------

    def _append_messages(self, run: Any, messages: list[dict[str, Any]]) -> None:
        session_id = getattr(run, "session_id", None)
        if not session_id:
            return  # a task or child run has no chat history
        for message in messages:
            role = message.get("role")
            if role not in ("assistant", "tool"):
                continue
            self._sessions.ingest_message(
                tenant_id=run.tenant_id,
                session_id=session_id,
                run_id=run.run_id,
                role=role,
                parts=message.get("parts") or [],
                model_profile_id=message.get("modelProfileId") or run.model_profile_id,
            )

    # -- cost ----------------------------------------------------------------

    def _record_usage(self, run: Any, usage: list[dict[str, Any]]) -> None:
        from shared_utilities.cost import CostDimension, CostFact, CostStatus, make_fact_id

        if not usage:
            return
        from .audit_records import model_invoked

        tokens_in = tokens_out = 0
        priced_total: Decimal | None = None
        currency: str | None = None
        unpriced = False
        audits = []
        actor = getattr(run, "actor", None) or {}
        performer = str(actor.get("id") or "agents")
        if actor.get("type") not in (None, "", "user"):
            performer = f"{actor.get('type')}:{performer}"
        for index, entry in enumerate(usage):
            provider_model_id = str(entry.get("providerModelId") or "")
            input_tokens = int(entry.get("inputTokens") or 0)
            output_tokens = int(entry.get("outputTokens") or 0)
            occurred_at = str(entry.get("occurredAt") or datetime.now(UTC).isoformat())
            priced = self._pricing.price_call(
                provider_model_id=provider_model_id,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                tenant_id=run.tenant_id,
            )
            unit = f"{occurred_at}#{index}#{provider_model_id}"
            fact = CostFact(
                tenant_id=run.tenant_id,
                fact_id=make_fact_id(
                    tenant_id=run.tenant_id,
                    work_id=run.run_id,
                    dimension=CostDimension.MODEL_TOKENS,
                    unit_id=unit,
                ),
                occurred_at=occurred_at,
                dimension=CostDimension.MODEL_TOKENS,
                source_service="agents",
                provider="bedrock",
                resource_id=provider_model_id,
                region="",
                quantity={"input_tokens": input_tokens, "output_tokens": output_tokens},
                status=CostStatus.PRICED if priced else CostStatus.PRICING_UNAVAILABLE,
                amount=Decimal(str(priced["cost"])) if priced else None,
                currency=str((priced or {}).get("currency") or "USD"),
                caller_context={
                    "agent_id": run.agent_id or "",
                    # A Fabric run is the invocation the spend belongs to.
                    "invocation_id": run.run_id,
                    "session_id": getattr(run, "session_id", None) or "",
                },
                rate_ref={"rate_version": str(priced["rate_version"])}
                if priced and priced.get("rate_version")
                else None,
            )
            self._costs.put_fact(fact, agent_id=run.agent_id or "")
            # One model_invoked per call, keyed by the fact (a
            # redelivered batch rewrites the same record).
            audits.append(
                model_invoked(
                    tenant_id=run.tenant_id,
                    run_id=run.run_id,
                    performed_by=performer,
                    provider_model_id=provider_model_id,
                    fact_id=fact.fact_id,
                    correlation_id=getattr(run, "correlation_id", None) or run.run_id,
                    now=occurred_at,
                )
            )
            tokens_in += input_tokens
            tokens_out += output_tokens
            if priced:
                priced_total = (priced_total or Decimal(0)) + Decimal(str(priced["cost"]))
                currency = currency or str(priced.get("currency") or "USD")
            else:
                unpriced = True
        self._add_to_summary(
            run,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cost=priced_total,
            currency=currency,
            unpriced=unpriced,
        )
        record = getattr(self._runs, "record_audits", None)
        if record is not None and audits:
            record(audits)

    def _add_to_summary(
        self,
        run: Any,
        *,
        tokens_in: int,
        tokens_out: int,
        cost: Decimal | None,
        currency: str | None,
        unpriced: bool,
    ) -> None:
        """The run's usage summary grows by this batch's usage."""
        fresh = self._runs.get(run.run_id, tenant_id=run.tenant_id) or run
        summary = dict(fresh.usage_summary or {})
        summary["input_tokens"] = int(summary.get("input_tokens") or 0) + tokens_in
        summary["output_tokens"] = int(summary.get("output_tokens") or 0) + tokens_out
        if cost is not None:
            previous = summary.get("cost")
            summary["cost"] = (
                Decimal(str(previous)) if previous is not None else Decimal(0)
            ) + cost
            summary["currency"] = summary.get("currency") or currency
        summary["price_pending"] = bool(summary.get("price_pending")) or unpriced
        fresh.usage_summary = summary
        self._runs.put(fresh)

    # -- interrupts ----------------------------------------------------------

    def _open_interrupt(self, run: Any, event: dict[str, Any]) -> None:
        kind, paused = _INTERRUPTS[event["type"]]
        payload = event.get("payload") or {}
        interrupt_id = str(event.get("interruptId") or event.get("actionId") or "")
        if not interrupt_id:
            return
        if self._interrupts.get_by_id(run.tenant_id, interrupt_id) is not None:
            return  # a redelivered pause: already open
        relayed_from = event.get("relayedFrom")
        action_id = event.get("actionId") if kind is InterruptKind.APPROVAL else None

        interrupt = self._interrupt_service.open_interrupt(
            run=run,
            interrupt_id=interrupt_id,
            kind=kind,
            message=str(payload.get("message") or ""),
            action_id=action_id,
            attempt_id=interrupt_id if kind is InterruptKind.AUTHORIZATION else None,
            tool_call_id=payload.get("toolCallId"),
            response_schema=payload.get("responseSchema"),
            relayed_from=relayed_from,
            ui_base_url=self._ui_base_url,
        )
        if relayed_from:
            # A relayed copy keeps the child's expiry and the root's approver.
            below = self._interrupts.get_by_id(
                run.tenant_id, str(relayed_from.get("interruptId") or "")
            )
            if below is not None:
                interrupt = interrupt.model_copy(
                    update={"expires_at": below.expires_at, "approver_rule": below.approver_rule}
                )
                self._interrupts.put(interrupt)
        if action_id and relayed_from is None:
            self._open_action(
                run, action_id=str(action_id), payload=payload, expires_at=interrupt.expires_at
            )

        fresh = self._runs.get(run.run_id, tenant_id=run.tenant_id) or run
        if fresh.status != paused:
            fresh.status = advance_run(fresh.status, paused)
        fresh.open_interrupt_id = interrupt_id
        self._runs.put(fresh)

    def _open_action(
        self, run: Any, *, action_id: str, payload: dict[str, Any], expires_at: str
    ) -> None:
        if self._actions.get_by_id(run.tenant_id, action_id) is not None:
            return
        tool_call_id = str(payload.get("toolCallId") or "")
        try:
            effect = EffectClass(str(payload.get("effectClass") or "write"))
        except ValueError:
            effect = EffectClass.WRITE
        action = self._action_service.open_action(
            action_id=action_id,
            tenant_id=run.tenant_id,
            run_id=run.run_id,
            invocation_id=None,
            requested_by={"type": "agent", "id": run.agent_id or ""},
            tool_ref=str(payload.get("toolName") or tool_call_id or "tool"),
            input_digest=_digest(payload.get("arguments") or {}),
            effect_class=effect,
            policy_decision_id=f"pd-{action_id}",
            idempotency_key=f"{run.run_id}:{tool_call_id or action_id}",
            summary=str(payload.get("message") or "") or None,
            resources=[str(r) for r in payload.get("resources") or []],
        )
        action = self._action_service.authorize(action, needs_approval=True, expires_at=expires_at)
        self._action_service.request_approval(
            action,
            approval_id=f"apr-{action_id}",
            interrupt_id=action_id,
            reason="tool-approval",
            approver_scope={"rule": "actor"},
        )
