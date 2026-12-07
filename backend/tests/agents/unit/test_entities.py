"""Agent Fabric domain entities (tests first).

Covers the phase-1 ENT rows the step owns, built on ``InternalModel`` with
snake_case business fields. New Fabric rows whose names collide with a legacy
class (Session, Message, Skill, SkillVersion, Agent, ...) are named with a
``Fabric`` prefix and the ENT id is recorded; the legacy classes stay for
today's API/services until Steps 21/22/39 remove them.

Tests first per the custom Testing Contract: a failing test, then the model
that makes it pass.

"""

from __future__ import annotations

import sys
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import models as m  # noqa: E402


# ---------------------------------------------------------------- Sessions
def test_session_and_message_defaults():
    """Session, Message, UserAgentPreference defaults."""
    session = m.FabricSession(
        session_id="s-1",
        tenant_id="t-1",
        user_id="u-1",
        agent_id="a-1",
        title="Chat",
        created_at="2026-10-25T00:00:00Z",
        updated_at="2026-10-25T00:00:00Z",
    )
    assert session.status == m.FabricSessionStatus.ACTIVE
    assert session.message_count == 0
    assert session.selected_model_profile_id is None

    message = m.FabricMessage(
        session_id="s-1",
        sequence=0,
        role="user",
        parts=[{"id": "p1", "type": "text", "version": "1.0.0", "payload": {"text": "hi"}}],
        created_at="2026-10-25T00:00:00Z",
    )
    assert message.sequence == 0
    assert message.run_id is None
    assert len(message.parts) == 1

    pref = m.UserAgentPreference(
        tenant_id="t-1",
        user_id="u-1",
        agent_id="a-1",
        default_model_profile_id="mp-1",
        updated_at="2026-10-25T00:00:00Z",
    )
    assert pref.default_model_profile_id == "mp-1"


# ---------------------------------------------------------------- Runs
def test_run_and_registry_snapshot():
    """Run and RegistrySnapshot."""
    run = m.Run(
        run_id="r-1",
        tenant_id="t-1",
        kind=m.RunKind.CHAT,
        actor={"type": "user", "id": "u-1", "on_behalf_of": None},
        root_run_id="r-1",
        root_run_kind=m.RunKind.CHAT,
        depth=0,
        remaining_delegation_depth=3,
        policy_snapshot_id="ps-1",
        cap={"permissions": None, "source": "none"},
        teams={"team_ids": [], "source": "none", "taken_at": "2026-10-25T00:00:00Z"},
        memory_enabled=True,
        trace_id="trace-1",
        correlation_id="corr-1",
        expires_at="2026-10-26T00:00:00Z",
        started_at="2026-10-25T00:00:00Z",
    )
    assert run.status == m.RunStatus.STARTING
    assert run.invocation_count == 0
    assert run.kind == m.RunKind.CHAT
    assert run.root_run_id == "r-1"

    snapshot = m.RegistrySnapshot(
        registry_snapshot_id="rs-1",
        run_id="r-1",
        agent_version_ref={"agent_id": "a-1", "version": "1.0.0", "digest": "abc"},
        model_profile_ref="mp-1",
        provider_model_id="anthropic.claude",
        deployment_id="d-1",
        digest="deadbeef",
    )
    assert snapshot.skill_version_refs == []
    assert snapshot.fallback_provider_model_ids == []


def test_invocation_run_event_artifact_cost_fact():
    """Invocation, RunEvent, Artifact, CostFact."""
    inv = m.Invocation(
        invocation_id="i-1",
        run_id="r-1",
        kind="model",
        target_ref="anthropic.claude",
        status="started",
        started_at="2026-10-25T00:00:00Z",
    )
    assert inv.kind == "model"

    event = m.RunEvent(
        run_id="r-1",
        sequence=0,
        type="RunStarted",
        occurred_at="2026-10-25T00:00:00Z",
        trace_id="trace-1",
        span_id="span-1",
    )
    assert event.type == "RunStarted"
    assert event.sequence == 0

    artifact = m.Artifact(
        artifact_id="art-1",
        run_id="r-1",
        storage_ref="runs/t-1/r-1/a",
        digest="abc",
        media_type="image/png",
        provenance={"invocation_id": "i-1", "tool_id": None},
    )
    assert artifact.media_type == "image/png"

    fact = m.CostFact(
        run_id="r-1",
        fact_id="cf-1",
        tenant_id="t-1",
        agent_id="a-1",
        model_profile_id="mp-1",
        provider_model_id="anthropic.claude",
        input_tokens=100,
        output_tokens=50,
        occurred_at="2026-10-25T00:00:00Z",
    )
    assert fact.price_status == m.PriceStatus.UNPRICED


def test_interrupt_action_approval():
    """RunInterrupt, Action, ApprovalRequest."""
    interrupt = m.RunInterrupt(
        interrupt_id="int-1",
        tenant_id="t-1",
        run_id="r-1",
        root_run_id="r-1",
        kind=m.InterruptKind.APPROVAL,
        message="Approve?",
        url="https://ui/interrupts/int-1",
        approver_rule={"rule": "actor", "user_id": "u-1", "team_ids": []},
        opened_at="2026-10-25T00:00:00Z",
        expires_at="2026-10-26T00:00:00Z",
    )
    assert interrupt.status == m.InterruptStatus.OPEN
    assert interrupt.notify_user_ids == []
    assert interrupt.notify_truncated is False

    action = m.Action(
        action_id="act-1",
        tenant_id="t-1",
        run_id="r-1",
        requested_by={"type": "agent", "id": "a-1"},
        tool_ref="s-tool",
        input_digest="abc",
        effect_class=m.EffectClass.WRITE,
        policy_decision_id="pd-1",
        idempotency_key="k-1",
        created_at="2026-10-25T00:00:00Z",
    )
    assert action.status == m.ActionStatus.PROPOSED
    assert action.approval_status == m.ApprovalStatus.NOT_REQUIRED

    approval = m.ApprovalRequest(
        approval_id="ap-1",
        action_id="act-1",
        reason="destructive",
        approver_scope={"rule": "actor", "user_id": "u-1", "team_ids": []},
        requested_at="2026-10-25T00:00:00Z",
    )
    assert approval.decision is None


def test_outbox_idempotency_tombstone_ENT060():
    """OutboxRecord, IdempotencyRecord, run tombstone."""
    outbox = m.OutboxRecord(
        event_id="e-1",
        tenant_id="t-1",
        detail_type="AgentTaskCompleted",
        detail={"audit_type": "run_ended"},
        correlation_ids={"run_id": "r-1"},
        performed_by="u-1",
        created_at="2026-10-25T00:00:00Z",
    )
    assert outbox.published_at is None

    idem = m.IdempotencyRecord(
        scope="t-1|u-1|POST /agents/runs",
        idempotency_key="idem-key-123",
        tenant_id="t-1",
        request_hash="abc",
        status="in-progress",
        expires_at="2026-10-26T00:00:00Z",
    )
    assert idem.status == "in-progress"

    # The run tombstone kept after archive.
    tombstone = m.RunTombstone(
        run_id="r-1",
        tenant_id="t-1",
        created_at="2026-10-25T00:00:00Z",
        expires_at="2026-11-25T00:00:00Z",
    )
    assert tombstone.run_id == "r-1"


def test_agent_version_deployment_runtime_profile():
    """Agent, AgentVersion, AgentDeployment, RuntimeProfile."""
    agent = m.FabricAgent(
        agent_id="a-1",
        owner_scope=m.AgentOwnerScope.TENANT,
        owner_tenant_id="t-1",
        display_name="My Agent",
    )
    assert agent.status == m.FabricAgentStatus.DRAFT
    assert agent.system_managed is False
    assert agent.capabilities == []

    version = m.AgentVersion(
        agent_id="a-1",
        version="1.0.0",
        digest="abc",
        instructions="do things",
        supported_models={"rule": "all-active-chat-profiles"},
        default_model_profile_id="mp-1",
        limits={"max_invocations": 10, "max_duration_seconds": 300, "max_delegation_depth": 2},
        published_by="u-1",
        published_at="2026-10-25T00:00:00Z",
    )
    assert version.accepts_user_supplied_tools is False
    assert version.limits.max_invocations == 10

    deployment = m.AgentDeployment(
        deployment_id="d-1",
        agent_id="a-1",
        version="1.0.0",
        runtime_profile_id="rp-1",
        framework="strands",
        inbound=m.DeploymentInbound.JWT,
        protocol=m.DeploymentProtocol.AGUI,
        qualifier="live",
        endpoint_ref="arn:...:endpoint/live",
        region="us-east-1",
        origin="published",
    )
    assert deployment.status == m.DeploymentStatus.ACTIVE
    assert deployment.weight == 100
    assert deployment.health == m.Health.UNKNOWN

    profile = m.RuntimeProfile(
        runtime_profile_id="rp-1",
        kind="interface",
        framework="strands",
        inbound=m.DeploymentInbound.JWT,
        protocol=m.DeploymentProtocol.AGUI,
        invocation_adapter="agui",
        runtime_ref="arn:...:runtime",
        runtime_role_ref="arn:...:role",
    )
    assert profile.ready is False
    assert profile.shared is True


def test_skill_model_profile_tenant_policy_defaults():
    """Skill, SkillVersion, ModelProfile, TenantAgentPolicy."""
    skill = m.FabricSkill(
        skill_id="sk-1",
        owner_scope=m.OwnerScope.PLATFORM,
        owner_id="PLATFORM",
        tenant_id="PLATFORM",
        name="summarize",
    )
    assert skill.status == m.FabricSkillStatus.DRAFT
    assert skill.seeded is False
    assert skill.requested_tool_ids == []

    version = m.FabricSkillVersion(
        skill_id="sk-1",
        version="1.0.0",
        digest="abc",
        description="Summarize text. Use when asked to summarize.",
        instructions="summarize text",
    )
    assert version.references == []
    assert version.metadata == {}

    profile = m.ModelProfile(
        model_profile_id="mp-1",
        display_name="Claude",
        provider_model_id="anthropic.claude",
    )
    assert profile.status == m.ModelStatus.ACTIVE
    assert profile.chat is True
    assert profile.version == 1

    policy = m.TenantAgentPolicy(tenant_id="t-1")
    assert policy.policy_version == 0
    assert policy.user_servers_allowed is False
    assert policy.team_servers_allowed is False
    assert policy.user_skills_allowed is False
    assert policy.team_skills_allowed is False
    assert policy.memory_enabled is True
    assert policy.pause_on_unattended is True
    assert policy.high_cost_run_threshold == 5.00
    # Defaults match the vocabulary DefaultApprovalRequired list.
    assert policy.approval_required_actions == [
        m.EffectClass.DESTRUCTIVE,
        m.EffectClass.EXTERNAL_PUBLISH,
        m.EffectClass.PERMISSION_CHANGE,
        m.EffectClass.PROTECTED_EXPORT,
        m.EffectClass.EXTERNAL_MESSAGE,
        m.EffectClass.OAUTH_SCOPE,
        m.EffectClass.HIGH_COST_RUN,
    ]
    assert policy.allowed_model_profile_ids is None
    assert policy.external_clients.enabled is False
