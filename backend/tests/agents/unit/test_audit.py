"""Unit tests for the audit outbox, event shape, actor separation and the
``run_content_read`` audit.

The transactional outbox writes a state change and its audit/outbox record in
one transaction; the relay publishes outbox records at least once and
consumers drop duplicates by ``event_id``. Every event follows one
shape — source ``media-lake.agents``, a PascalCase past-tense detail-type, and
snake_case detail fields with ``tenant_id`` (SYSTEM when none), ``event_id``,
``correlation_id``, ``performed_by``, ``schema_version`` and ``occurred_at``.
The real actor and the acting service are recorded separately, and the
service never overwrites ``performed_by``. Agent work is audited without
sampling, including ``run_content_read``.

The clock, id minting and the outbox transaction are injected; there is no boto3.
Every event the code emits is validated against its JSON Schema in
``contracts/events/``.

"""

from __future__ import annotations

import json
from pathlib import Path

from domain.audit import (
    EVENT_SOURCE,
    AuditType,
    AuditWriter,
    build_audit_event,
    relay_outbox,
)
from jsonschema import Draft202012Validator

_CONTRACTS_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
_AUDIT_SCHEMA = _CONTRACTS_EVENTS / "agent-audit-recorded.schema.json"


def _audit_validator() -> Draft202012Validator:
    schema = json.loads(_AUDIT_SCHEMA.read_text())
    return Draft202012Validator(schema)


class _FixedClock:
    def now_iso(self) -> str:
        return "2026-10-25T12:00:00Z"


class _SeqIds:
    def __init__(self) -> None:
        self._n = 0

    def new_id(self, prefix: str = "evt") -> str:
        self._n += 1
        return f"{prefix}-{self._n:04d}"


class _FakeOutbox:
    """Records the transactional writes the AuditWriter performs."""

    def __init__(self) -> None:
        self.transactions: list[dict] = []

    def write_in_transaction(self, *, state_change, outbox_record) -> None:
        # Both arms arrive together, or neither (the fake never half-writes).
        self.transactions.append({"state_change": state_change, "outbox_record": outbox_record})


def _writer(outbox: _FakeOutbox | None = None) -> AuditWriter:
    return AuditWriter(clock=_FixedClock(), ids=_SeqIds(), outbox=outbox or _FakeOutbox())


class TestOutboxAndRelay:
    def test_outbox_and_relay_rule_BR22_1(self) -> None:
        outbox = _FakeOutbox()
        writer = _writer(outbox)

        state_change = {"pk": "RUN#run-1", "status": "completed"}
        record = writer.record(
            audit_type=AuditType.RUN_ENDED,
            outcome="completed",
            tenant_id="t-1",
            performed_by="user-aria",
            correlation_id="corr-1",
            state_change=state_change,
            run_id="run-1",
        )

        # One transaction carrying BOTH the state change and the outbox record
        # (written together, nothing half-written).
        assert len(outbox.transactions) == 1
        txn = outbox.transactions[0]
        assert txn["state_change"] is state_change
        assert txn["outbox_record"] is record

        # The outbox record carries a producer-minted event_id (the consumer dedup key).
        assert record.event_id == "evt-0001"
        assert record.detail_type == "AgentAuditRecorded"

    def test_the_relay_publishes_at_least_once_and_dedups_by_event_id(self) -> None:
        writer = _writer()
        r1 = writer.record(
            audit_type=AuditType.RUN_STARTED,
            outcome="started",
            tenant_id="t-1",
            performed_by="user-aria",
            correlation_id="corr-1",
            state_change={},
            run_id="run-1",
        )
        r2 = writer.record(
            audit_type=AuditType.RUN_ENDED,
            outcome="completed",
            tenant_id="t-1",
            performed_by="user-aria",
            correlation_id="corr-1",
            state_change={},
            run_id="run-1",
        )

        published: list[str] = []
        seen: set[str] = set()

        def publish(event: dict) -> None:
            published.append(event["detail"]["event_id"])

        # At-least-once: a redelivered record (r1 twice) publishes, but the
        # consumer-side dedup set drops the duplicate by event_id.
        relay_outbox([r1, r1, r2], publish=publish, seen=seen)
        assert published == ["evt-0001", "evt-0002"]
        assert seen == {"evt-0001", "evt-0002"}

    def test_a_relayed_event_validates_against_its_schema(self) -> None:
        writer = _writer()
        record = writer.record(
            audit_type=AuditType.RUN_ENDED,
            outcome="completed",
            tenant_id="t-1",
            performed_by="user-aria",
            correlation_id="corr-1",
            state_change={},
            run_id="run-1",
        )
        event = build_audit_event(record)
        _audit_validator().validate(event)


class TestEventShapeAndActorSeparation:
    def test_event_shape_and_actor_separation(self) -> None:
        writer = _writer()
        record = writer.record(
            audit_type=AuditType.ACTION_STARTED,
            outcome="started",
            tenant_id="t-1",
            performed_by="pipeline:pl-42",  # a task run with no user
            acting_service="agents-runtime",
            correlation_id="corr-9",
            state_change={},
            run_id="run-1",
            action_id="act-1",
        )
        event = build_audit_event(record)

        # Shape.
        assert event["source"] == EVENT_SOURCE == "media-lake.agents"
        assert event["detail-type"] == "AgentAuditRecorded"
        detail = event["detail"]
        for key in (
            "tenant_id",
            "event_id",
            "correlation_id",
            "performed_by",
            "schema_version",
            "occurred_at",
            "audit_type",
            "outcome",
        ):
            assert key in detail, f"detail missing required field {key!r}"
        assert detail["occurred_at"] == "2026-10-25T12:00:00Z"
        assert detail["audit_type"] == "action_started"

        # Actor separation: the real actor and the acting service are
        # recorded separately; the service never overwrites performed_by.
        assert detail["performed_by"] == "pipeline:pl-42"
        assert detail["acting_service"] == "agents-runtime"

        _audit_validator().validate(event)

    def test_tenant_defaults_to_SYSTEM_when_there_is_none(self) -> None:
        writer = _writer()
        record = writer.record(
            audit_type=AuditType.REGISTRY_CHANGED,
            outcome="completed",
            tenant_id=None,  # a platform change with no tenant
            performed_by="user-admin",
            correlation_id="corr-1",
            state_change={},
        )
        event = build_audit_event(record)
        assert event["detail"]["tenant_id"] == "SYSTEM"
        _audit_validator().validate(event)

    def test_the_service_never_overwrites_performed_by(self) -> None:
        writer = _writer()
        record = writer.record(
            audit_type=AuditType.MODEL_INVOKED,
            outcome="completed",
            tenant_id="t-1",
            performed_by="user-aria",
            acting_service="agents-runtime",
            correlation_id="corr-1",
            state_change={},
            run_id="run-1",
        )
        assert record.performed_by == "user-aria"
        assert record.acting_service == "agents-runtime"


class TestRunContentReadAudit:
    def test_run_content_read_audit_T12(self) -> None:
        writer = _writer()
        record = writer.record(
            audit_type=AuditType.RUN_CONTENT_READ,
            outcome="completed",
            tenant_id="t-acme",
            performed_by="user-editor",
            correlation_id="corr-read",
            state_change={},
            run_id="run-01",
            actor_id="user-editor",
            resource="run-store/t-acme/run-01",
        )
        event = build_audit_event(record)
        detail = event["detail"]
        assert detail["audit_type"] == "run_content_read"
        assert detail["run_id"] == "run-01"
        assert detail["actor_id"] == "user-editor"
        assert detail["resource"] == "run-store/t-acme/run-01"
        _audit_validator().validate(event)

    def test_run_content_read_is_a_known_audit_type(self) -> None:
        assert AuditType.RUN_CONTENT_READ.value == "run_content_read"

    def test_every_audit_type_is_in_the_contract_enum(self) -> None:
        schema = json.loads(_AUDIT_SCHEMA.read_text())
        allowed = set(schema["properties"]["detail"]["properties"]["audit_type"]["enum"])
        emitted = {member.value for member in AuditType}
        unknown = emitted - allowed
        assert not unknown, f"audit types not in the contract enum: {sorted(unknown)}"


def test_audit_payload_carries_no_content_only_ids() -> None:
    # An audit record carries ids, codes and refs, never content.
    # The record model has no free-text "payload" field; large detail goes by
    # payload_ref (a reference), never inline.
    writer = _writer()
    record = writer.record(
        audit_type=AuditType.TOOL_CALLED,
        outcome="completed",
        tenant_id="t-1",
        performed_by="user-aria",
        correlation_id="corr-1",
        state_change={},
        run_id="run-1",
    )
    detail = build_audit_event(record)["detail"]
    assert "payload" not in detail
