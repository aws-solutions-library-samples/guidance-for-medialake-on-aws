"""Round-trip tests: each adapter satisfies its domain Protocol.

For every port a domain service declares, the adapter writes a domain row and
reads the same row back unchanged. The factories mirror the domain model
shapes.
"""

from __future__ import annotations

import infra.fabric_repositories as fr  # noqa: E402

FIXED = "2026-10-25T00:00:00Z"


# --- SessionService ports (sessions.py) -------------------------------------


def test_session_repository_round_trips(aws):
    from domain.models import FabricSession

    repo = fr.SessionRepository(table=aws["agents_table"])
    session = FabricSession(
        session_id="s-1",
        tenant_id="t-1",
        user_id="u-1",
        agent_id="a-1",
        title="Chat",
        created_at=FIXED,
        updated_at=FIXED,
    )
    repo.put(session)
    got = repo.get("t-1", "s-1")
    assert got == session
    repo.delete("t-1", "s-1")
    assert repo.get("t-1", "s-1") is None


def test_message_repository_round_trips_in_order(aws):
    from domain.models import FabricMessage

    repo = fr.MessageRepository(table=aws["agents_table"], tenant_id="t-1")
    for seq in (0, 1, 2):
        repo.append(
            FabricMessage(
                session_id="s-1",
                sequence=seq,
                role="user",
                parts=[{"type": "text", "payload": {"text": f"m{seq}"}}],
                created_at=FIXED,
            )
        )
    msgs = repo.list("s-1")
    assert [m.sequence for m in msgs] == [0, 1, 2]
    repo.delete_for_session("s-1")
    assert repo.list("s-1") == []


def test_preference_repository_round_trips(aws):
    from domain.models import UserAgentPreference

    repo = fr.PreferenceRepository(table=aws["agents_table"])
    pref = UserAgentPreference(
        tenant_id="t-1",
        user_id="u-1",
        agent_id="a-1",
        default_model_profile_id="mp-1",
        updated_at=FIXED,
    )
    repo.put(pref)
    assert repo.get("t-1", "u-1", "a-1") == pref
    assert repo.list_for_user("t-1", "u-1") == [pref]
    assert repo.get_default("u-1", "a-1", tenant_id="t-1") == "mp-1"
    repo.set_default("u-1", "a-1", None, tenant_id="t-1")
    assert repo.get("t-1", "u-1", "a-1") is None


# --- ActionService port (actions.py) ----------------------------------------


def test_action_repository_round_trips(aws):
    from domain.models import Action, ActionStatus, EffectClass

    repo = fr.ActionRepository(table=aws["agents_table"])
    action = Action(
        action_id="act-1",
        tenant_id="t-1",
        run_id="run-1",
        requested_by={"type": "agent", "id": "a-1"},
        tool_ref="tool-1",
        input_digest="sha256:abc",
        effect_class=EffectClass.WRITE,
        policy_decision_id="pd-1",
        idempotency_key="ik-1",
        status=ActionStatus.PROPOSED,
        created_at=FIXED,
    )
    repo.put_action(action)
    got = repo.get_action("run-1", "act-1", tenant_id="t-1")
    assert got == action
    assert repo.for_run("run-1", tenant_id="t-1") == [action]


# --- InterruptService port (interrupts.py) ----------------------------------


def test_interrupt_repository_round_trips(aws):
    from domain.models import InterruptKind, RunInterrupt

    repo = fr.InterruptRepository(table=aws["agents_table"])
    interrupt = RunInterrupt(
        interrupt_id="int-1",
        tenant_id="t-1",
        run_id="run-1",
        root_run_id="run-1",
        kind=InterruptKind.APPROVAL,
        message="approve?",
        url="https://ui/interrupts/int-1",
        approver_rule={"rule": "actor", "userId": "u-1", "teamIds": []},
        opened_at=FIXED,
        expires_at="2026-10-26T00:00:00Z",
    )
    repo.put(interrupt)
    assert repo.get("run-1", "int-1", tenant_id="t-1") == interrupt
    assert repo.for_run("run-1", tenant_id="t-1") == [interrupt]


# --- RunService snapshot port (runs.py) -------------------------------------


def test_snapshot_repository_round_trips(aws):
    from domain.models import RegistrySnapshot

    repo = fr.SnapshotRepository(table=aws["agents_table"], tenant_id="t-1")
    snapshot = RegistrySnapshot(
        registry_snapshot_id="rs-1",
        run_id="run-1",
        agent_version_ref={"agent_id": "a-1", "version": "1", "digest": "d"},
        model_profile_ref="mp-1",
        provider_model_id="anthropic.claude",
        deployment_id="dep-1",
        digest="sha256:snap",
    )
    repo.put(snapshot)
    got = repo.get("run-1", "rs-1", tenant_id="t-1")
    assert got.registry_snapshot_id == "rs-1"
    assert got.model_profile_ref == "mp-1"


# --- AgentRegistry port (agents_registry.py) --------------------------------


def test_agent_registry_round_trips(aws):
    from domain.models import (
        AgentDeployment,
        AgentLimits,
        AgentOwnerScope,
        AgentVersion,
        DeploymentInbound,
        DeploymentProtocol,
        FabricAgent,
    )

    repo = fr.AgentRegistryRepository(table=aws["agents_table"], tenant_id="t-1")
    agent = FabricAgent(
        agent_id="a-1",
        owner_scope=AgentOwnerScope.TENANT,
        owner_tenant_id="t-1",
        display_name="Agent One",
    )
    repo.put_agent(agent)
    assert repo.get_agent("a-1") == agent

    version = AgentVersion(
        agent_id="a-1",
        version="1",
        digest="sha256:v",
        instructions="do things",
        supported_models={"rule": "all-active-chat-profiles"},
        default_model_profile_id="mp-1",
        limits=AgentLimits(max_invocations=5, max_duration_seconds=300, max_delegation_depth=1),
        published_by="u-1",
        published_at=FIXED,
    )
    repo.put_version(version)
    assert repo.get_version("a-1", "1") == version
    assert repo.list_versions("a-1") == [version]

    dep = AgentDeployment(
        deployment_id="dep-1",
        agent_id="a-1",
        version="1",
        runtime_profile_id="rp-1",
        framework="strands",
        inbound=DeploymentInbound.JWT,
        protocol=DeploymentProtocol.AGUI,
        qualifier="live",
        endpoint_ref="arn:...",
        region="us-east-1",
        origin="published",
    )
    repo.put_deployment(dep)
    assert repo.list_deployments("a-1") == [dep]
    # Router port.
    assert repo.list_active_for_version("a-1", "1") == [dep]


# --- SkillRegistry port (skills_registry.py) --------------------------------


def test_skill_registry_round_trips(aws):
    from domain.models import FabricSkill, FabricSkillVersion, OwnerScope

    repo = fr.SkillRegistryRepository(table=aws["agents_table"], tenant_id="t-1")
    skill = FabricSkill(
        skill_id="sk-1",
        owner_scope=OwnerScope.TENANT,
        owner_id="t-1",
        tenant_id="t-1",
        name="skill-one",
    )
    repo.put_skill(skill)
    assert repo.get_skill("sk-1") == skill
    version = FabricSkillVersion(
        skill_id="sk-1",
        version="1",
        digest="sha256:s",
        description="Behave. Use always.",
        instructions="behave",
    )
    repo.put_version(version)
    assert repo.get_version("sk-1", "1") == version
    assert repo.list_versions("sk-1") == [version]


# --- ModelRegistry port (models_registry.py) --------------------------------


def test_model_registry_round_trips(aws):
    from domain.models import ModelProfile

    repo = fr.ModelRegistryRepository(table=aws["agents_table"])
    profile = ModelProfile(
        model_profile_id="mp-1",
        display_name="Claude",
        provider_model_id="anthropic.claude",
    )
    repo.put_profile(profile)
    assert repo.get_profile("mp-1") == profile
    assert repo.list_profiles() == [profile]
    assert repo.restricted_counts() == (0, {})


# --- Policy port (policy.py) ------------------------------------------------


def test_policy_repository_round_trips(aws):
    from domain.models import TenantAgentPolicy

    repo = fr.PolicyRepository(table=aws["agents_table"])
    assert repo.get_policy("t-1") is None
    policy = TenantAgentPolicy(tenant_id="t-1", policy_version=1, user_servers_allowed=True)
    repo.put_policy(policy)
    got = repo.get_policy("t-1")
    assert got.policy_version == 1
    assert got.user_servers_allowed is True
