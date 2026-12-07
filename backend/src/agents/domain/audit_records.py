"""Audit records for agent work, derived from the rows agents code writes.

The design asks for an unsampled ``AgentAuditRecorded`` record for every piece of
agent work, written with its state change. :func:`derive` reads one
DynamoDB item (a state row, or an outbox row carrying a domain event) and returns
the audit records it implies; the repository layer adds them to the same
transaction as the item. Work that changes no row (a gateway call's policy
decision, a model call, a refused start, a read of another user's run) uses the
explicit builders below.

Event ids are deterministic (``uuid5`` of what the record is about), so a row
rewritten with the same meaning rewrites the same outbox key. DynamoDB Streams
reports that as MODIFY, which the stream dispatcher never publishes, so each
record is published once.

Records carry ids, codes and references only, never content.

Pure Python, zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from typing import Any

from .audit import AUDIT_DETAIL_TYPE, AuditType, build_audit_record
from .models import OutboxRecord

__all__ = [
    "PRODUCED_TYPES",
    "assignment_removed",
    "derive",
    "model_invoked",
    "policy_decided",
    "run_content_read",
    "run_start_refused",
    "tool_called",
]

_NAMESPACE = uuid.UUID("6f3c1f0e-9b7a-4e0b-8d6a-6d2a8f0a5b11")

_RUN_TERMINAL = {
    "completed": "completed",
    "failed": "failed",
    "cancelled": "cancelled",
    "partial": "partial",
    "outcome-unknown": "outcome-unknown",
}
_ACTION_TERMINAL = _RUN_TERMINAL
#: Decided 2026-11-07 (2): data_changed when a write or destructive action completes.
_CHANGES_DATA = {"write", "destructive"}
_CHANGE_DONE = {"completed", "partial"}
_INTERRUPT_RESOLVED = {"answered": "completed", "abandoned": "cancelled", "expired": "cancelled"}
_ATTEMPT_DONE = {"completed": "completed", "expired": "failed", "rejected": "denied"}
_ATTEMPT_OPEN = {"awaiting-approval", "ready"}
#: Events about lifecycles whose rows are audited directly, and audit records.
_NOT_REGISTRY = {
    AUDIT_DETAIL_TYPE,
    "AgentTaskCompleted",
    "AgentInterruptOpened",
    "AgentInterruptResolved",
    "AgentHumanReviewNeeded",
}
#: The id field that names what each domain event is about.
_EVENT_SUBJECT = ("agent_id", "server_id", "tool_id", "skill_id", "model_profile_id")


def _event_id(*parts: Any) -> str:
    return str(uuid.uuid5(_NAMESPACE, "|".join(str(p) for p in parts)))


def _text(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


def _performer(actor: Any) -> str:
    """The real actor; a pipeline is ``pipeline:{id}``."""
    if not isinstance(actor, dict):
        return "agents"
    kind, ident = str(actor.get("type") or ""), str(actor.get("id") or "")
    if not ident:
        return "agents"
    return ident if kind in ("user", "") else f"{kind}:{ident}"


def _record(
    audit_type: AuditType,
    outcome: str,
    *,
    key: tuple[Any, ...],
    tenant_id: Any,
    performed_by: str,
    correlation_id: Any,
    occurred_at: str,
    **refs: Any,
) -> OutboxRecord:
    return build_audit_record(
        audit_type=audit_type,
        outcome=outcome,
        tenant_id=_text(tenant_id),
        performed_by=performed_by,
        correlation_id=_text(correlation_id) or _event_id(audit_type.value, *key),
        event_id=_event_id(audit_type.value, *key),
        occurred_at=occurred_at,
        **{k: v for k, v in refs.items() if v not in (None, "", [])},
    )


# -- derived from rows --------------------------------------------------------


def _from_run(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    run_id = item.get("run_id")
    status = str(item.get("status") or "")
    common = {
        "tenant_id": item.get("tenant_id"),
        "performed_by": _performer(item.get("actor")),
        "correlation_id": item.get("correlation_id"),
        "run_id": _text(run_id),
        "parent_run_id": _text(item.get("parent_run_id")),
        "session_id": _text(item.get("session_id")),
        "trace_id": _text(item.get("trace_id")),
        "agent_version": _text(item.get("agent_version")),
        "registry_snapshot_id": _text(item.get("registry_snapshot_id")),
        "deployment_id": _text(item.get("deployment_id")),
        "actor_id": _text((item.get("actor") or {}).get("id")),
        "subject_id": _text(item.get("subject_id")),
        "resource": _text(item.get("agent_id")),
    }
    started_at = str(item.get("started_at") or now)
    out = [
        _record(AuditType.RUN_STARTED, "started", key=(run_id,), occurred_at=started_at, **common)
    ]
    child = bool(item.get("parent_run_id"))
    if child:
        out.append(
            _record(
                AuditType.DELEGATION_STARTED,
                "started",
                key=(run_id,),
                occurred_at=started_at,
                **common,
            )
        )
    if status in _RUN_TERMINAL:
        ended_at = str(item.get("ended_at") or now)
        outcome = _RUN_TERMINAL[status]
        out.append(
            _record(AuditType.RUN_ENDED, outcome, key=(run_id,), occurred_at=ended_at, **common)
        )
        if child:
            out.append(
                _record(
                    AuditType.DELEGATION_ENDED,
                    outcome,
                    key=(run_id,),
                    occurred_at=ended_at,
                    **common,
                )
            )
    return out


def _from_action(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    action_id = item.get("action_id")
    status = str(item.get("status") or "")
    tool_ref = _text(item.get("tool_ref"))
    common = {
        "tenant_id": item.get("tenant_id"),
        "performed_by": _performer(item.get("requested_by")),
        "correlation_id": item.get("correlation_id") or action_id,
        "run_id": _text(item.get("run_id")),
        "invocation_id": _text(item.get("invocation_id")),
        "action_id": _text(action_id),
        "idempotency_key": _text(item.get("idempotency_key")),
        "policy_decision_id": _text(item.get("policy_decision_id")),
        "actor_id": _text((item.get("requested_by") or {}).get("id")),
        "resource": tool_ref,
    }
    created = str(item.get("created_at") or now)
    out = [
        _record(
            AuditType.ACTION_STARTED, "started", key=(action_id,), occurred_at=created, **common
        )
    ]
    if status in _ACTION_TERMINAL:
        ended = str(item.get("ended_at") or now)
        out.append(
            _record(
                AuditType.ACTION_ENDED,
                _ACTION_TERMINAL[status],
                key=(action_id,),
                occurred_at=ended,
                **common,
            )
        )
        if status in _CHANGE_DONE and str(item.get("effect_class") or "") in _CHANGES_DATA:
            out.append(
                _record(
                    AuditType.DATA_CHANGED,
                    _ACTION_TERMINAL[status],
                    key=(action_id,),
                    occurred_at=ended,
                    **common,
                )
            )
    return out


def _from_approval(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    approval_id = item.get("approval_id")
    common = {
        "tenant_id": item.get("tenant_id"),
        "correlation_id": item.get("correlation_id") or item.get("action_id"),
        "action_id": _text(item.get("action_id")),
        "run_id": _text(item.get("run_id")),
    }
    out = [
        _record(
            AuditType.APPROVAL_REQUESTED,
            "requested",
            key=(approval_id,),
            performed_by=str(item.get("requested_by") or "agents"),
            occurred_at=str(item.get("requested_at") or now),
            **common,
        )
    ]
    decision = item.get("decision")
    if decision in ("approve", "reject"):
        out.append(
            _record(
                AuditType.APPROVAL_DECIDED,
                "authorized" if decision == "approve" else "denied",
                key=(approval_id,),
                performed_by=str(item.get("decided_by") or "agents"),
                occurred_at=str(item.get("decided_at") or now),
                **common,
            )
        )
    return out


def _from_interrupt(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    interrupt_id = item.get("interrupt_id")
    common = {
        "tenant_id": item.get("tenant_id"),
        "correlation_id": item.get("correlation_id") or item.get("run_id"),
        "run_id": _text(item.get("run_id")),
        "action_id": _text(item.get("action_id")),
        "resource": _text(interrupt_id),
    }
    out = [
        _record(
            AuditType.INTERRUPT_OPENED,
            "requested",
            key=(interrupt_id,),
            performed_by="agents",
            occurred_at=str(item.get("opened_at") or now),
            **common,
        )
    ]
    status = str(item.get("status") or "")
    if status in _INTERRUPT_RESOLVED:
        out.append(
            _record(
                AuditType.INTERRUPT_RESOLVED,
                _INTERRUPT_RESOLVED[status],
                key=(interrupt_id,),
                performed_by=str(item.get("answered_by") or "agents"),
                occurred_at=str(item.get("resolved_at") or now),
                **common,
            )
        )
    return out


def _from_attempt(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    attempt_id = item.get("attempt_id")
    status = str(item.get("status") or "")
    common = {
        "tenant_id": item.get("tenant_id"),
        "performed_by": str(item.get("user_id") or "agents"),
        "correlation_id": item.get("run_id") or attempt_id,
        "run_id": _text(item.get("run_id")),
        "action_id": _text(item.get("approval_action_id")),
        "actor_id": _text(item.get("user_id")),
        "resource": _text(item.get("connection_id")),
    }
    out = []
    if status in _ATTEMPT_OPEN or status in _ATTEMPT_DONE:
        out.append(
            _record(
                AuditType.OAUTH_ATTEMPT_STARTED,
                "started",
                key=(attempt_id,),
                occurred_at=str(item.get("authorization_url_issued_at") or now),
                **common,
            )
        )
    if status in _ATTEMPT_DONE:
        out.append(
            _record(
                AuditType.OAUTH_ATTEMPT_COMPLETED,
                _ATTEMPT_DONE[status],
                key=(attempt_id,),
                occurred_at=now,
                **common,
            )
        )
    return out


def _from_connection(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    if str(item.get("status") or "") != "revoked":
        return []
    connection_id = item.get("connection_id")
    return [
        _record(
            AuditType.OAUTH_CONNECTION_REVOKED,
            "completed",
            # A connection can be authorized and revoked again: one record per revocation.
            key=(connection_id, item.get("last_authorized_at") or ""),
            tenant_id=item.get("tenant_id"),
            performed_by=str(item.get("revoked_by") or item.get("owner_id") or "agents"),
            correlation_id=connection_id,
            occurred_at=now,
            actor_id=_text(item.get("owner_id")),
            resource=_text(connection_id),
        )
    ]


def _from_snapshot(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    snapshot_id = item.get("registry_snapshot_id")
    skills = [
        f"{ref.get('skillId') or ref.get('skill_id')}@{ref.get('version')}"
        for ref in item.get("skill_version_refs") or []
        if isinstance(ref, dict)
    ]
    return [
        _record(
            AuditType.SKILL_RESOLVED,
            "completed",
            key=(snapshot_id,),
            tenant_id=item.get("tenant_id"),
            performed_by="agents",
            correlation_id=item.get("run_id"),
            occurred_at=str(item.get("created_at") or now),
            run_id=_text(item.get("run_id")),
            registry_snapshot_id=_text(snapshot_id),
            deployment_id=_text(item.get("deployment_id")),
            skill_versions=skills,
        )
    ]


def _from_run_event(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    """SkillActivated: the model loaded a skill (amendment 2026-11-10)."""
    if item.get("type") != "SkillActivated":
        return []
    payload = item.get("payload") or {}
    skill_id, version = payload.get("skillId"), payload.get("version")
    run_id = item.get("run_id")
    return [
        _record(
            AuditType.SKILL_ACTIVATED,
            "completed",
            key=(run_id, item.get("sequence")),
            tenant_id=item.get("tenant_id"),
            performed_by="agents",
            correlation_id=run_id,
            occurred_at=str(item.get("occurredAt") or now),
            run_id=_text(run_id),
            resource=f"skill:{skill_id}@{version}" if skill_id else None,
        )
    ]


def _from_tool(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    tool_id = item.get("tool_id")
    digest = item.get("digest")
    if not tool_id or not digest:
        return []
    return [
        _record(
            AuditType.TOOL_DISCOVERED,
            "completed",
            key=(item.get("PK") or item.get("tenant_id"), tool_id, digest),
            tenant_id=item.get("tenant_id"),
            performed_by="agents",
            correlation_id=item.get("server_id") or tool_id,
            occurred_at=now,
            resource=_text(tool_id),
        )
    ]


def _from_outbox(item: dict[str, Any], now: str) -> list[OutboxRecord]:
    detail_type = str(item.get("detail_type") or "")
    if not detail_type or detail_type in _NOT_REGISTRY:
        return []
    detail = item.get("detail") or {}
    subject = next((detail[k] for k in _EVENT_SUBJECT if detail.get(k)), None)
    event_id = item.get("event_id")
    return [
        _record(
            AuditType.REGISTRY_CHANGED,
            "completed",
            key=(event_id,),
            tenant_id=item.get("tenant_id"),
            performed_by=str(item.get("performed_by") or detail.get("performed_by") or "agents"),
            correlation_id=detail.get("correlation_id") or event_id,
            occurred_at=str(item.get("created_at") or detail.get("occurred_at") or now),
            causation_id=_text(event_id),
            acting_service=_text(item.get("acting_service")),
            resource=f"{detail_type}:{subject}" if subject else detail_type,
            server_id=_text(detail.get("server_id")),
        )
    ]


_BY_RECORD_TYPE = {
    "fabric_run": _from_run,
    "fabric_action": _from_action,
    "fabric_approval": _from_approval,
    "fabric_interrupt": _from_interrupt,
    "fabric_oauth_attempt": _from_attempt,
    "fabric_oauth_connection": _from_connection,
    "fabric_registry_snapshot": _from_snapshot,
    "fabric_run_event": _from_run_event,
    "fabric_tool": _from_tool,
    "fabric_outbox": _from_outbox,
}


def derive(item: dict[str, Any], *, now: str) -> list[OutboxRecord]:
    """The audit records one written item implies (empty for most rows)."""
    build = _BY_RECORD_TYPE.get(str(item.get("record_type") or ""))
    return build(item, now) if build is not None else []


def derive_all(items: Iterable[dict[str, Any]], *, now: str) -> list[OutboxRecord]:
    """Every item's records, one per event id."""
    seen: dict[str, OutboxRecord] = {}
    for item in items:
        for record in derive(item, now=now):
            seen.setdefault(record.event_id, record)
    return list(seen.values())


# -- explicit, for work that changes no row -------------------------------------


def assignment_removed(
    *,
    tenant_id: str,
    agent_id: str,
    item_type: str,
    item_id: str,
    assignment_id: str,
    performed_by: str,
    correlation_id: str | None,
    now: str,
) -> OutboxRecord:
    """An assignment removed because its skill or server was retired (2026-11-10)."""
    return _record(
        AuditType.REGISTRY_CHANGED,
        "completed",
        key=("assignment_removed", assignment_id),
        tenant_id=tenant_id,
        performed_by=performed_by or "agents",
        correlation_id=correlation_id or assignment_id,
        occurred_at=now,
        resource=f"assignment_removed:{agent_id}:{item_type}:{item_id}",
    )


def policy_decided(
    *,
    tenant_id: str,
    run_id: str | None,
    actor_id: str,
    tool_ref: str,
    allowed: bool,
    decision_id: str,
    code: str | None,
    correlation_id: str,
    server_id: str | None = None,
    now: str,
) -> OutboxRecord:
    """The interceptor's decision on one gateway call, 1a)."""
    return _record(
        AuditType.POLICY_DECIDED,
        "authorized" if allowed else "denied",
        key=(decision_id,),
        tenant_id=tenant_id,
        performed_by=actor_id or "agents",
        correlation_id=correlation_id,
        occurred_at=now,
        acting_service="agents-gateway-interceptor",
        run_id=run_id,
        actor_id=actor_id,
        policy_decision_id=decision_id,
        resource=f"{tool_ref}:{code}" if code else tool_ref,
        server_id=server_id,
    )


def tool_called(
    *,
    tenant_id: str,
    run_id: str | None,
    actor_id: str,
    tool_ref: str,
    decision_id: str,
    idempotency_key: str | None,
    correlation_id: str,
    server_id: str | None = None,
    now: str,
) -> OutboxRecord:
    """An allowed gateway call, sent on to its target, 1a)."""
    return _record(
        AuditType.TOOL_CALLED,
        "started",
        key=(decision_id,),
        tenant_id=tenant_id,
        performed_by=actor_id or "agents",
        correlation_id=correlation_id,
        occurred_at=now,
        acting_service="agents-gateway-interceptor",
        run_id=run_id,
        actor_id=actor_id,
        policy_decision_id=decision_id,
        idempotency_key=idempotency_key,
        resource=tool_ref,
        server_id=server_id,
    )


def model_invoked(
    *,
    tenant_id: str,
    run_id: str,
    performed_by: str,
    provider_model_id: str,
    fact_id: str,
    correlation_id: str,
    now: str,
) -> OutboxRecord:
    """One model call reported in a run's usage (one per cost fact)."""
    return _record(
        AuditType.MODEL_INVOKED,
        "completed",
        key=(fact_id,),
        tenant_id=tenant_id,
        performed_by=performed_by,
        correlation_id=correlation_id,
        occurred_at=now,
        run_id=run_id,
        invocation_id=run_id,
        resource=provider_model_id,
    )


def run_start_refused(
    *,
    tenant_id: str,
    performed_by: str,
    agent_id: str,
    code: str,
    correlation_id: str,
    now: str,
) -> OutboxRecord:
    """A start the run service refused; no run row exists for it."""
    return _record(
        AuditType.RUN_START_REFUSED,
        "denied",
        key=(correlation_id, agent_id, code, now),
        tenant_id=tenant_id,
        performed_by=performed_by,
        correlation_id=correlation_id,
        occurred_at=now,
        actor_id=performed_by,
        resource=f"{agent_id}:{code}",
    )


def run_content_read(
    *,
    tenant_id: str,
    run_id: str,
    reader_id: str,
    subject_id: str,
    correlation_id: str,
    now: str,
) -> OutboxRecord:
    """A read of ANOTHER user's recorded run content."""
    return _record(
        AuditType.RUN_CONTENT_READ,
        "completed",
        key=(run_id, reader_id, correlation_id),
        tenant_id=tenant_id,
        performed_by=reader_id,
        correlation_id=correlation_id,
        occurred_at=now,
        run_id=run_id,
        actor_id=reader_id,
        subject_id=subject_id,
    )


#: Every audit type and the code above that produces it.
PRODUCED_TYPES = (
    AuditType.RUN_STARTED,
    AuditType.RUN_START_REFUSED,
    AuditType.RUN_ENDED,
    AuditType.DELEGATION_STARTED,
    AuditType.DELEGATION_ENDED,
    AuditType.MODEL_INVOKED,
    AuditType.TOOL_DISCOVERED,
    AuditType.TOOL_CALLED,
    AuditType.SKILL_RESOLVED,
    AuditType.SKILL_ACTIVATED,
    AuditType.POLICY_DECIDED,
    AuditType.APPROVAL_REQUESTED,
    AuditType.APPROVAL_DECIDED,
    AuditType.INTERRUPT_OPENED,
    AuditType.INTERRUPT_RESOLVED,
    AuditType.ACTION_STARTED,
    AuditType.ACTION_ENDED,
    AuditType.DATA_CHANGED,
    AuditType.REGISTRY_CHANGED,
    AuditType.OAUTH_ATTEMPT_STARTED,
    AuditType.OAUTH_ATTEMPT_COMPLETED,
    AuditType.OAUTH_CONNECTION_REVOKED,
    AuditType.RUN_CONTENT_READ,
)
