"""Skill assignments that take effect, and an audited activation (amendment 2026-11-10).

``POST /agents/assignments`` with ``itemType: skill`` assigns a platform skill
(operators, platform scope) or a tenant skill (tenant admins, tenant scope).
A team or personal skill needs no record, and a missing, unseen or
retired skill is refused. When the model loads a skill the runtime reports
``SkillActivated``, and the stored event derives a ``skill_activated`` record.
"""

from __future__ import annotations

import pytest
from test_audit_records import _derive, _valid

TENANT = "t-acme"
ADMIN = "agents:read,agents:manage,agents:invoke,agents:create,agents:delete"
OPERATOR = ADMIN + ",platform.agents:manage"


@pytest.fixture
def skills(agents_backend):
    from domain.models import FabricSkill
    from infra.fabric_repositories import SkillRegistryRepository

    repo = SkillRegistryRepository(agents_backend.name, tenant_id=TENANT)
    for skill_id, scope, owner, status in (
        ("sk-tenant", "tenant", TENANT, "active"),
        ("sk-platform", "platform", "platform", "active"),
        ("sk-team", "team", "team-a", "active"),
        ("sk-old", "tenant", TENANT, "retired"),
    ):
        repo.put_skill(
            FabricSkill(
                skill_id=skill_id,
                owner_scope=scope,
                owner_id=owner,
                tenant_id="platform" if scope == "platform" else TENANT,
                team_id="team-a" if scope == "team" else None,
                name=skill_id,
                status=status,
                default_version="1",
            )
        )


def _assign(invoke, claims, item_id, key, **extra):
    return invoke(
        "POST",
        "/agents/assignments",
        claims=claims,
        body={"agentId": "agent-1", "itemType": "skill", "itemId": item_id, **extra},
        headers={"Idempotency-Key": key},
    )


def test_skill_assignments(invoke, agents_backend, claims, skills):
    admin = claims(tenant=TENANT, user="u-admin", permissions=ADMIN)
    operator = claims(tenant=TENANT, user="u-op", permissions=OPERATOR)
    made = _assign(invoke, admin, "sk-tenant", "key-skasg-0001")
    assert made["statusCode"] == 201, made["body"]
    assert made["body"]["data"]["scope"] == "tenant"
    platform = _assign(invoke, operator, "sk-platform", "key-skasg-0002", scope="platform")
    assert platform["statusCode"] == 201, platform["body"]
    for item, key, who, extra in (
        ("sk-platform", "key-skasg-0003", admin, {}),  # a platform skill needs platform scope
        (
            "sk-tenant",
            "key-skasg-0004",
            operator,
            {"scope": "platform"},
        ),  # and a tenant skill tenant scope
        ("sk-team", "key-skasg-0005", admin, {}),  # team and personal skills need no record
        ("sk-old", "key-skasg-0006", admin, {}),  # retired
        ("sk-ghost", "key-skasg-0007", admin, {}),  # unknown
    ):
        refused = _assign(invoke, who, item, key, **extra)
        assert refused["statusCode"] == 422, (item, refused["body"])
        assert refused["body"]["error"]["details"]["field"] == "itemId"


def test_an_activated_skill_is_audited():
    from domain.audit import AuditType

    event = {
        "record_type": "fabric_run_event",
        "run_id": "run-1",
        "tenant_id": "t-1",
        "sequence": 7,
        "type": "SkillActivated",
        "occurredAt": "2026-11-10T00:00:00Z",
        "payload": {"skillId": "sk-1", "name": "asset-discovery", "version": "2"},
    }
    (record,) = _derive(event)
    assert record.detail["audit_type"] == AuditType.SKILL_ACTIVATED.value == "skill_activated"
    assert record.detail["resource"] == "skill:sk-1@2"
    assert record.detail["run_id"] == "run-1"
    _valid([record])
    # Other run events derive nothing, and a redelivered event keeps its id.
    assert _derive({**event, "type": "MessageCompleted"}) == []
    assert _derive(event)[0].event_id == record.event_id
