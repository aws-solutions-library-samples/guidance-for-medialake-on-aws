"""AgentRegistry domain service (tests first).

Pure domain service: ownership, immutable versions, publish validation with the
three required limits and reference checks, release notes, the default version,
the two automatic deployments on the shared runtimes and system-managed agents.
No boto3: repositories, the clock and the caller's permission set are injected.

Tests first per the custom Testing Contract: a failing test, then the service
that makes it pass.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[3]
for _p in (str(_BACKEND / "src" / "agents"),):
    if _p not in sys.path:
        sys.path.insert(0, _p)
_LAYER = _BACKEND.parent / "layers" / "shared-utilities" / "python"
if str(_LAYER) not in sys.path:
    sys.path.insert(0, str(_LAYER))

from domain import agents_registry as ar  # noqa: E402
from domain import models as m  # noqa: E402

FIXED_NOW = "2026-10-25T00:00:00+00:00"


def _clock() -> str:
    return FIXED_NOW


class FakeAgentRepo:
    """In-memory AgentRegistry store (agents, versions, deployments)."""

    def __init__(self) -> None:
        self.agents: dict[str, m.FabricAgent] = {}
        self.versions: dict[tuple[str, str], m.AgentVersion] = {}
        self.deployments: dict[str, m.AgentDeployment] = {}
        self.runtime_profiles: dict[str, m.RuntimeProfile] = {}
        # reference tables for publish validation
        self.skill_versions: set[tuple[str, str]] = set()
        self.skill_owner: dict[str, m.OwnerScope] = {}
        self.known_tool_ids: set[str] = set()
        self.model_profiles: dict[str, m.ModelProfile] = {}

    # agents
    def get_agent(self, agent_id: str) -> m.FabricAgent | None:
        return self.agents.get(agent_id)

    def put_agent(self, agent: m.FabricAgent) -> None:
        self.agents[agent.agent_id] = agent

    # versions
    def get_version(self, agent_id: str, version: str) -> m.AgentVersion | None:
        return self.versions.get((agent_id, version))

    def list_versions(self, agent_id: str) -> list[m.AgentVersion]:
        return [v for (a, _), v in self.versions.items() if a == agent_id]

    def put_version(self, version: m.AgentVersion) -> None:
        self.versions[(version.agent_id, version.version)] = version

    # deployments
    def put_deployment(self, dep: m.AgentDeployment) -> None:
        self.deployments[dep.deployment_id] = dep

    def list_deployments(self, agent_id: str) -> list[m.AgentDeployment]:
        return [d for d in self.deployments.values() if d.agent_id == agent_id]

    # reference lookups for BR4.3
    def skill_version_entitled(self, skill_id: str, version: str, owner: str) -> bool:
        if (skill_id, version) not in self.skill_versions:
            return False
        scope = self.skill_owner.get(skill_id)
        return scope in (m.OwnerScope.PLATFORM, owner_scope_for(owner))

    def tool_known(self, tool_id: str) -> bool:
        return tool_id in self.known_tool_ids

    def model_profile(self, model_profile_id: str) -> m.ModelProfile | None:
        return self.model_profiles.get(model_profile_id)


def owner_scope_for(owner: str) -> m.OwnerScope:
    return m.OwnerScope.PLATFORM if owner == "platform" else m.OwnerScope.TENANT


def _repo_with_refs() -> FakeAgentRepo:
    repo = FakeAgentRepo()
    repo.model_profiles["mp-claude"] = m.ModelProfile(
        model_profile_id="mp-claude",
        display_name="Claude",
        provider_model_id="anthropic.claude",
        chat=True,
        status=m.ModelStatus.ACTIVE,
    )
    repo.model_profiles["mp-retired"] = m.ModelProfile(
        model_profile_id="mp-retired",
        display_name="Old",
        provider_model_id="old",
        chat=True,
        status=m.ModelStatus.RETIRED,
    )
    repo.known_tool_ids.add("tool-search")
    repo.runtime_profiles["rt-jwt"] = m.RuntimeProfile(
        runtime_profile_id="rt-jwt",
        kind="interface",
        framework="strands",
        inbound=m.DeploymentInbound.JWT,
        protocol=m.DeploymentProtocol.AGUI,
        invocation_adapter="agui",
        runtime_ref="rt://jwt",
        runtime_role_ref="role://jwt",
        ready=True,
        shared=True,
    )
    repo.runtime_profiles["rt-iam"] = m.RuntimeProfile(
        runtime_profile_id="rt-iam",
        kind="workflow",
        framework="strands",
        inbound=m.DeploymentInbound.IAM,
        protocol=m.DeploymentProtocol.HTTP,
        invocation_adapter="http",
        runtime_ref="rt://iam",
        runtime_role_ref="role://iam",
        ready=True,
        shared=True,
    )
    return repo


def _service(repo: FakeAgentRepo) -> ar.AgentRegistryService:
    return ar.AgentRegistryService(repo, clock=_clock, deployment_region="us-east-1")


def _draft_agent(
    repo: FakeAgentRepo, *, owner="tenant", tenant="t-1", system=False
) -> m.FabricAgent:
    agent = m.FabricAgent(
        agent_id="agent-1",
        owner_scope=m.AgentOwnerScope(owner),
        owner_tenant_id=tenant,
        display_name="Helper",
        system_managed=system,
    )
    repo.put_agent(agent)
    return agent


def _version_input(**overrides) -> dict:
    base = {
        "instructions": "Be helpful.",
        "supported_models": {"rule": "all-active-chat-profiles"},
        "default_model_profile_id": "mp-claude",
        "limits": {"max_invocations": 10, "max_duration_seconds": 60, "max_delegation_depth": 1},
        "skill_refs": [],
        "direct_tool_ids": [],
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# test_ownership_BR4_1 — owner scope governs create / edit / retire
# ---------------------------------------------------------------------------


def test_ownership_BR4_1() -> None:
    repo = _repo_with_refs()
    svc = _service(repo)

    # A tenant-owned agent: create needs agents:manage.
    agent = svc.create_agent(
        owner_scope=m.AgentOwnerScope.TENANT,
        owner_tenant_id="t-1",
        display_name="Helper",
        permissions={"agents:manage"},
    )
    assert agent.owner_scope is m.AgentOwnerScope.TENANT
    assert agent.status is m.FabricAgentStatus.DRAFT

    # Without agents:manage, the same create is refused 403.
    with pytest.raises(ar.OwnerCheckFailed):
        svc.create_agent(
            owner_scope=m.AgentOwnerScope.TENANT,
            owner_tenant_id="t-1",
            display_name="Nope",
            permissions={"agents:read"},
        )

    # A platform-owned agent needs platform.agents:manage, and a tenant *:* wildcard
    # does not satisfy it.
    with pytest.raises(ar.OwnerCheckFailed):
        svc.create_agent(
            owner_scope=m.AgentOwnerScope.PLATFORM,
            owner_tenant_id="platform",
            display_name="Platform helper",
            permissions={"agents:manage"},
        )
    plat = svc.create_agent(
        owner_scope=m.AgentOwnerScope.PLATFORM,
        owner_tenant_id="platform",
        display_name="Platform helper",
        permissions={"platform.agents:manage"},
    )
    assert plat.owner_scope is m.AgentOwnerScope.PLATFORM

    # User- and team-owned agents are refused.
    with pytest.raises(ar.AgentValidationError):
        svc.create_agent(
            owner_scope="user",  # type: ignore[arg-type]
            owner_tenant_id="t-1",
            display_name="Mine",
            permissions={"agents:manage"},
        )


# ---------------------------------------------------------------------------
# test_immutable_versions — a published version is never changed
# ---------------------------------------------------------------------------


def test_immutable_versions() -> None:
    repo = _repo_with_refs()
    _draft_agent(repo)
    svc = _service(repo)

    v1 = svc.publish_version(
        "agent-1", _version_input(), published_by="op", permissions={"agents:manage"}
    )
    assert v1.version == "1"
    assert v1.digest  # a content digest is assigned

    v2 = svc.publish_version(
        "agent-1",
        _version_input(instructions="Be very helpful."),
        published_by="op",
        permissions={"agents:manage"},
    )
    # The next version string, not an edit of v1.
    assert v2.version == "2"
    assert repo.get_version("agent-1", "1").instructions == "Be helpful."
    assert v1.digest != v2.digest

    # There is no edit path: the service exposes no mutate-version method.
    assert not hasattr(svc, "edit_version")


# ---------------------------------------------------------------------------
# test_publish_validation_limits — all three limits + reference checks
# ---------------------------------------------------------------------------


def test_publish_validation_limits() -> None:
    repo = _repo_with_refs()
    _draft_agent(repo)
    svc = _service(repo)

    # A missing limit is refused with the failing field named.
    bad = _version_input(limits={"max_invocations": 10, "max_duration_seconds": 60})
    with pytest.raises(ar.AgentValidationError) as ei:
        svc.publish_version("agent-1", bad, published_by="op", permissions={"agents:manage"})
    assert "max_delegation_depth" in str(ei.value)

    # An unknown direct tool id is refused.
    with pytest.raises(ar.AgentValidationError):
        svc.publish_version(
            "agent-1",
            _version_input(direct_tool_ids=["tool-unknown"]),
            published_by="op",
            permissions={"agents:manage"},
        )

    # supportedModels naming a retired profile is refused.
    with pytest.raises(ar.AgentValidationError):
        svc.publish_version(
            "agent-1",
            _version_input(supported_models={"model_profile_ids": ["mp-retired"]}),
            published_by="op",
            permissions={"agents:manage"},
        )

    # defaultModelProfileId not in the version's supported set is refused.
    with pytest.raises(ar.AgentValidationError):
        svc.publish_version(
            "agent-1",
            _version_input(
                supported_models={"model_profile_ids": ["mp-claude"]},
                default_model_profile_id="mp-other",
            ),
            published_by="op",
            permissions={"agents:manage"},
        )

    # A skill ref that is not a published, entitled skill version is refused.
    with pytest.raises(ar.AgentValidationError):
        svc.publish_version(
            "agent-1",
            _version_input(skill_refs=[{"skill_id": "sk-x", "version": "1"}]),
            published_by="op",
            permissions={"agents:manage"},
        )

    # releaseNotes over 2000 chars is refused naming releaseNotes.
    with pytest.raises(ar.AgentValidationError) as ei2:
        svc.publish_version(
            "agent-1",
            _version_input(release_notes="x" * 2001),
            published_by="op",
            permissions={"agents:manage"},
        )
    assert "release_notes" in str(ei2.value) or "releaseNotes" in str(ei2.value)

    # A valid publish with an entitled skill ref and a known tool succeeds.
    repo.skill_versions.add(("sk-ok", "1"))
    repo.skill_owner["sk-ok"] = m.OwnerScope.PLATFORM
    good = svc.publish_version(
        "agent-1",
        _version_input(
            skill_refs=[{"skill_id": "sk-ok", "version": "1"}],
            direct_tool_ids=["tool-search"],
            release_notes="First cut.",
        ),
        published_by="op",
        permissions={"agents:manage"},
    )
    assert good.release_notes == "First cut."


# ---------------------------------------------------------------------------
# test_default_version_and_auto_deploy
# ---------------------------------------------------------------------------


def test_default_version_and_auto_deploy() -> None:
    repo = _repo_with_refs()
    _draft_agent(repo)
    svc = _service(repo)

    # Publishing creates the two deployments on the shared runtimes:
    # JWT+agui and IAM+http, each weight 100, active, health unknown, origin published.
    svc.publish_version(
        "agent-1", _version_input(), published_by="op", permissions={"agents:manage"}
    )
    deps = repo.list_deployments("agent-1")
    assert len(deps) == 2
    kinds = {(d.inbound, d.protocol) for d in deps}
    assert (m.DeploymentInbound.JWT, m.DeploymentProtocol.AGUI) in kinds
    assert (m.DeploymentInbound.IAM, m.DeploymentProtocol.HTTP) in kinds
    for d in deps:
        assert d.weight == 100
        assert d.status is m.DeploymentStatus.ACTIVE
        assert d.health is m.Health.UNKNOWN
        assert d.origin == "published"

    # Setting a non-existent version as default is refused.
    with pytest.raises(ar.AgentValidationError):
        svc.set_default_version("agent-1", "99", permissions={"agents:manage"})

    # Setting a published version makes a draft agent active, and rewrites the
    # read-only modelSummary from the default version.
    agent = svc.set_default_version("agent-1", "1", permissions={"agents:manage"})
    assert agent.status is m.FabricAgentStatus.ACTIVE
    assert agent.default_version == "1"
    assert agent.model_summary == {"allActiveChatProfiles": True, "modelProfileCount": None}


# ---------------------------------------------------------------------------
# test_system_managed_BR2_5 — only the seeder changes a system-managed agent
# ---------------------------------------------------------------------------


def test_system_managed_BR2_5() -> None:
    repo = _repo_with_refs()
    _draft_agent(repo, system=True)
    svc = _service(repo)

    # Every API caller — even a platform operator — is refused on a publish,
    # default-version change or retire of a system-managed agent.
    with pytest.raises(ar.OwnerCheckFailed):
        svc.publish_version(
            "agent-1", _version_input(), published_by="op", permissions={"platform.agents:manage"}
        )
    with pytest.raises(ar.OwnerCheckFailed):
        svc.retire_agent("agent-1", permissions={"platform.agents:manage"})

    # A dotted sub-capability is not implied by its parent: agents:*
    # does not satisfy platform.agents:manage.
    repo2 = _repo_with_refs()
    _draft_agent(repo2, owner="platform", tenant="platform")
    svc2 = _service(repo2)
    with pytest.raises(ar.OwnerCheckFailed):
        svc2.publish_version(
            "agent-1", _version_input(), published_by="op", permissions={"agents:*"}
        )
