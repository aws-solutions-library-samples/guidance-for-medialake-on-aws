"""Gap 1: agent work writes AgentAuditRecorded records.

Found while writing the traceability checks: AuditWriter was never called, so no
audit record existed for any agent work. ``domain.audit_records`` derives the
records from the rows agents code already writes, so each lands in the same
transaction as its state change:

* a run row: run_started, and run_ended when terminal; a child run also
  delegation_started / delegation_ended;
* an action row: action_started, action_ended when terminal, and data_changed
  when a write or destructive action completes, 2);
* an approval row: approval_requested, approval_decided once decided;
* an interrupt row: interrupt_opened, interrupt_resolved;
* an OAuth attempt row and a revoked OAuth connection row;
* a registry snapshot row: skill_resolved; a tool row: tool_discovered;
* any agents domain event in the outbox (a registry change): registry_changed.

Event ids are deterministic, so rewriting a row rewrites the same outbox key (a
stream MODIFY, which the dispatcher does not publish). Every record validates
against the event contract and carries ids and references only.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[4]
        / "contracts"
        / "events"
        / "agent-audit-recorded.schema.json"
    ).read_text()
)
NOW = "2026-11-07T22:00:00+00:00"


def _derive(item):
    from domain.audit_records import derive

    return derive(item, now=NOW)


def _types(records):
    return sorted((r.detail["audit_type"], r.detail["outcome"]) for r in records)


def _valid(records):
    from domain.audit import build_audit_event

    for record in records:
        jsonschema.Draft202012Validator(_SCHEMA).validate(
            json.loads(json.dumps(build_audit_event(record), default=str))
        )


def _run(**over):
    base = {
        "record_type": "fabric_run",
        "run_id": "run-1",
        "tenant_id": "t-1",
        "kind": "chat",
        "status": "running",
        "actor": {"type": "user", "id": "u-1"},
        "session_id": "s-1",
        "agent_id": "agent-1",
        "agent_version": "3",
        "registry_snapshot_id": "snap-1",
        "deployment_id": "dep-1",
        "trace_id": "trace-1",
        "correlation_id": "corr-1",
        "started_at": "2026-11-07T21:00:00+00:00",
    }
    base.update(over)
    return base


def test_a_run_starts_and_ends():
    started = _derive(_run())
    assert _types(started) == [("run_started", "started")]
    ended = _derive(_run(status="failed", ended_at="2026-11-07T21:05:00+00:00"))
    assert _types(ended) == [("run_ended", "failed"), ("run_started", "started")]
    _valid(started + ended)
    detail = ended[0].detail
    assert (detail["run_id"], detail["performed_by"], detail["trace_id"]) == (
        "run-1",
        "u-1",
        "trace-1",
    )
    assert (detail["agent_version"], detail["deployment_id"]) == ("3", "dep-1")


def test_rewriting_a_row_reuses_the_event_id():
    first = {r.detail["audit_type"]: r.event_id for r in _derive(_run())}
    again = {r.detail["audit_type"]: r.event_id for r in _derive(_run(invocation_count=4))}
    assert first == again
    other = {r.detail["audit_type"]: r.event_id for r in _derive(_run(run_id="run-2"))}
    assert other["run_started"] != first["run_started"]


def test_a_task_run_is_performed_by_its_pipeline():
    (record,) = _derive(_run(kind="task", actor={"type": "pipeline", "id": "p-1"}))
    assert record.detail["performed_by"] == "pipeline:p-1"


def test_a_child_run_is_a_delegation():
    child = _run(run_id="run-2", kind="child", parent_run_id="run-1", status="completed")
    assert _types(_derive(child)) == [
        ("delegation_ended", "completed"),
        ("delegation_started", "started"),
        ("run_ended", "completed"),
        ("run_started", "started"),
    ]
    assert all(r.detail["parent_run_id"] == "run-1" for r in _derive(child))


def _action(**over):
    base = {
        "record_type": "fabric_action",
        "action_id": "act-1",
        "tenant_id": "t-1",
        "run_id": "run-1",
        "requested_by": {"type": "user", "id": "u-1"},
        "tool_ref": "medialake-api___update_asset_details",
        "input_digest": "sha256:x",
        "effect_class": "write",
        "policy_decision_id": "pd-1",
        "idempotency_key": "idem-1",
        "status": "executing",
        "created_at": "2026-11-07T21:00:00+00:00",
    }
    base.update(over)
    return base


def test_a_write_action_that_completes_changed_data():
    assert _types(_derive(_action())) == [("action_started", "started")]
    done = _derive(_action(status="completed"))
    assert _types(done) == [
        ("action_ended", "completed"),
        ("action_started", "started"),
        ("data_changed", "completed"),
    ]
    _valid(done)
    changed = next(r for r in done if r.detail["audit_type"] == "data_changed")
    assert changed.detail["action_id"] == "act-1"
    assert changed.detail["resource"] == "medialake-api___update_asset_details"
    assert changed.detail["policy_decision_id"] == "pd-1"


@pytest.mark.parametrize(
    ("effect", "status", "changed"),
    [
        ("destructive", "completed", True),
        ("destructive", "partial", True),
        ("read", "completed", False),
        ("write", "failed", False),
    ],
)
def test_data_changed_only_for_completed_writes(effect, status, changed):
    types = {r.detail["audit_type"] for r in _derive(_action(effect_class=effect, status=status))}
    assert ("data_changed" in types) is changed


def test_an_approval_is_requested_then_decided():
    row = {
        "record_type": "fabric_approval",
        "approval_id": "ap-1",
        "action_id": "act-1",
        "tenant_id": "t-1",
        "reason": "write",
        "approver_scope": {},
        "requested_at": "2026-11-07T21:00:00+00:00",
    }
    assert _types(_derive(row)) == [("approval_requested", "requested")]
    decided = _derive({**row, "decision": "reject", "decided_by": "u-9"})
    assert _types(decided) == [("approval_decided", "denied"), ("approval_requested", "requested")]
    assert (
        next(r for r in decided if r.detail["audit_type"] == "approval_decided").detail[
            "performed_by"
        ]
        == "u-9"
    )
    _valid(decided)


def test_an_interrupt_opens_and_resolves():
    row = {
        "record_type": "fabric_interrupt",
        "interrupt_id": "int-1",
        "tenant_id": "t-1",
        "run_id": "run-1",
        "status": "open",
        "created_at": "2026-11-07T21:00:00+00:00",
    }
    assert _types(_derive(row)) == [("interrupt_opened", "requested")]
    assert ("interrupt_resolved", "completed") in _types(_derive({**row, "status": "answered"}))
    assert ("interrupt_resolved", "cancelled") in _types(_derive({**row, "status": "expired"}))


def test_oauth_attempts_and_revocations():
    attempt = {
        "record_type": "fabric_oauth_attempt",
        "attempt_id": "oa-1",
        "tenant_id": "t-1",
        "connection_id": "c-1",
        "user_id": "u-1",
        "status": "ready",
        "state_hash": "h",
        "expires_at": "2026-11-07T23:00:00+00:00",
    }
    assert _types(_derive(attempt)) == [("oauth_attempt_started", "started")]
    assert ("oauth_attempt_completed", "completed") in _types(
        _derive({**attempt, "status": "completed"})
    )
    assert ("oauth_attempt_completed", "denied") in _types(
        _derive({**attempt, "status": "rejected"})
    )
    connection = {
        "record_type": "fabric_oauth_connection",
        "connection_id": "c-1",
        "tenant_id": "t-1",
        "owner_id": "u-1",
        "status": "revoked",
    }
    assert _types(_derive(connection)) == [("oauth_connection_revoked", "completed")]
    assert _derive({**connection, "status": "authorized"}) == []
    # The state hash and token-like fields never reach the record.
    assert all("state_hash" not in r.detail for r in _derive(attempt))


def test_a_snapshot_resolves_skills_and_a_tool_row_is_discovered():
    snapshot = {
        "record_type": "fabric_registry_snapshot",
        "registry_snapshot_id": "snap-1",
        "run_id": "run-1",
        "tenant_id": "t-1",
        "skill_version_refs": [{"skillId": "sk-1", "version": "2"}],
        "deployment_id": "dep-1",
        "digest": "d",
    }
    (resolved,) = _derive(snapshot)
    assert resolved.detail["audit_type"] == "skill_resolved"
    assert resolved.detail["skill_versions"] == ["sk-1@2"]
    tool = {
        "record_type": "fabric_tool",
        "tool_id": "srv___t",
        "server_id": "srv",
        "tenant_id": "t-1",
        "digest": "sha256:a",
        "PK": "TENANT#t-1",
    }
    (found,) = _derive(tool)
    assert (found.detail["audit_type"], found.detail["resource"]) == ("tool_discovered", "srv___t")
    # A new tool version is a new discovery.
    (again,) = _derive({**tool, "digest": "sha256:b"})
    assert again.event_id != found.event_id
    _valid([resolved, found])


def test_a_domain_event_is_a_registry_change():
    outbox = {
        "record_type": "fabric_outbox",
        "event_id": "evt-9",
        "tenant_id": "t-1",
        "detail_type": "SkillDeleted",
        "performed_by": "u-1",
        "detail": {"skill_id": "sk-1", "correlation_id": "corr-9", "performed_by": "u-1"},
    }
    (record,) = _derive(outbox)
    assert (record.detail["audit_type"], record.detail["resource"]) == (
        "registry_changed",
        "SkillDeleted:sk-1",
    )
    assert record.detail["causation_id"] == "evt-9"
    # Audit records and the run/interrupt lifecycle events are not re-audited.
    assert _derive({**outbox, "detail_type": "AgentAuditRecorded"}) == []
    assert _derive({**outbox, "detail_type": "AgentTaskCompleted"}) == []
    assert _derive({**outbox, "detail_type": "AgentInterruptOpened"}) == []


def test_rows_with_no_audit_meaning_derive_nothing():
    assert _derive({"record_type": "fabric_message", "tenant_id": "t-1"}) == []
    assert _derive({"record_type": "fabric_due_pointer"}) == []


def test_explicit_records_for_work_with_no_state_row():
    from domain.audit_records import (
        model_invoked,
        policy_decided,
        run_content_read,
        run_start_refused,
        tool_called,
    )

    records = [
        policy_decided(
            tenant_id="t-1",
            run_id="run-1",
            actor_id="u-1",
            tool_ref="srv___t",
            allowed=False,
            decision_id="pd-1",
            code="POLICY_DENIED",
            correlation_id="c",
            now=NOW,
        ),
        tool_called(
            tenant_id="t-1",
            run_id="run-1",
            actor_id="u-1",
            tool_ref="srv___t",
            decision_id="pd-1",
            idempotency_key="k",
            correlation_id="c",
            now=NOW,
        ),
        model_invoked(
            tenant_id="t-1",
            run_id="run-1",
            performed_by="u-1",
            provider_model_id="m",
            fact_id="f-1",
            correlation_id="c",
            now=NOW,
        ),
        run_start_refused(
            tenant_id="t-1",
            performed_by="u-1",
            agent_id="agent-1",
            code="MODEL_NOT_ALLOWED",
            correlation_id="c",
            now=NOW,
        ),
        run_content_read(
            tenant_id="t-1",
            run_id="run-1",
            reader_id="admin-1",
            subject_id="u-1",
            correlation_id="c",
            now=NOW,
        ),
    ]
    assert _types(records) == [
        ("model_invoked", "completed"),
        ("policy_decided", "denied"),
        ("run_content_read", "completed"),
        ("run_start_refused", "denied"),
        ("tool_called", "started"),
    ]
    _valid(records)


def test_every_audit_type_has_a_producer():
    """Each of the 22 audit types is produced somewhere in the agents code."""
    from domain.audit import AuditType
    from domain.audit_records import PRODUCED_TYPES

    assert set(PRODUCED_TYPES) == set(AuditType)


# -- through the repositories, over moto ----------------------------------------


def _audits(table, tenant="t-1"):
    from boto3.dynamodb.conditions import Key

    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    return sorted(
        (r["detail"]["audit_type"], r["detail"]["outcome"])
        for r in rows
        if r["detail_type"] == "AgentAuditRecorded"
    )


def _model_run(**over):
    from domain.models import Run, RunKind, RunStatus

    fields = {
        "run_id": "run-1",
        "tenant_id": "t-1",
        "kind": RunKind.CHAT,
        "status": RunStatus.RUNNING,
        "actor": {"type": "user", "id": "u-1", "on_behalf_of": None},
        "session_id": "s-1",
        "root_run_id": "run-1",
        "root_run_kind": RunKind.CHAT,
        "remaining_delegation_depth": 3,
        "agent_id": "agent-1",
        "agent_version": "1",
        "model_profile_id": "mp-1",
        "policy_snapshot_id": "ps-1",
        "cap": {},
        "teams": {},
        "memory_enabled": False,
        "trace_id": "trace-1",
        "correlation_id": "corr-1",
        "expires_at": "2099-01-01T00:00:00Z",
        "started_at": "2026-11-07T21:00:00Z",
    }
    fields.update(over)
    return Run(**fields)


def test_a_run_write_lands_its_audit_record_in_the_tenant(agents_backend):
    from domain.models import RunStatus
    from infra.fabric_repositories import RunRepository

    repo = RunRepository(agents_backend.name)
    repo.put(_model_run())
    repo.put(_model_run(invocation_count=2))
    assert _audits(agents_backend) == [("run_started", "started")]
    repo.put(_model_run(status=RunStatus.COMPLETED, ended_at="2026-11-07T21:05:00Z"))
    assert _audits(agents_backend) == [("run_ended", "completed"), ("run_started", "started")]


def test_record_audits_writes_a_standalone_record(agents_backend):
    from domain.audit_records import run_start_refused
    from infra.fabric_repositories import RunRepository

    RunRepository(agents_backend.name).record_audits(
        [
            run_start_refused(
                tenant_id="t-1",
                performed_by="u-1",
                agent_id="a",
                code="X",
                correlation_id="c",
                now=NOW,
            )
        ]
    )
    assert _audits(agents_backend) == [("run_start_refused", "denied")]
