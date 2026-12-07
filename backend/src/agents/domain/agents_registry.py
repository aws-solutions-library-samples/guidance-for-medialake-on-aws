"""AgentRegistry domain service.

Ownership: agents are platform- or tenant-owned only;
user- and team-owned agents are refused. A platform agent needs
``platform.agents:manage`` and a tenant agent needs ``agents:manage``; a dotted
sub-capability is not implied by its parent, and only the platform
seeder changes a system-managed agent. Published versions are immutable;
publishing validates every reference and requires all three limits,
and release notes are at most 2,000 characters. Publishing a
version creates the two deployments on the shared runtimes. An agent
becomes active when it gets a default version, which rewrites the
read-only ``modelSummary``.

Resolution by capability, operator deployment changes
 and the operators' runtime-profile list. A capability is
offered by an agent while that agent is active on a default version; the
capability list is agent metadata, so a change applies to the default version
the agent already has.

Pure domain service — a repository and a clock are injected, and the caller's
permission set is passed per call. Zero AWS imports (AGENTS.md domain rule).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any, Protocol

from shared_utilities import new_prefixed_id

from .errors import ForbiddenError, NotFoundError, UnprocessableError
from .models import (
    AgentDeployment,
    AgentLimits,
    AgentOwnerScope,
    AgentVersion,
    DeploymentInbound,
    DeploymentProtocol,
    DeploymentStatus,
    FabricAgent,
    FabricAgentStatus,
    Health,
    ModelProfile,
    ModelStatus,
    RuntimeProfile,
)
from .prompt_projection import copy_prompts

# Permission names.
PLATFORM_AGENTS_MANAGE = "platform.agents:manage"
AGENTS_MANAGE = "agents:manage"

# Release notes cap.
_RELEASE_NOTES_MAX = 2000

# The all-active-chat-profiles supportedModels rule.
_ALL_ACTIVE_RULE = {"rule": "all-active-chat-profiles"}

# The two seeded deployment wires a publish creates.
_AUTO_DEPLOYMENTS: tuple[tuple[DeploymentInbound, DeploymentProtocol], ...] = (
    (DeploymentInbound.JWT, DeploymentProtocol.AGUI),
    (DeploymentInbound.IAM, DeploymentProtocol.HTTP),
)


class AgentValidationError(UnprocessableError):
    """422 with the failing field: a bad agent or version body."""


class CapabilityNotResolved(UnprocessableError):
    """422: no active agent available to the tenant offers the capability."""


class OwnerCheckFailed(ForbiddenError):
    """403 FORBIDDEN: the caller fails the owner check."""

    def __init__(self, message: str = "owner check failed") -> None:
        super().__init__(message)


class AgentRepository(Protocol):
    """The slice of persistence AgentRegistryService needs."""

    def get_agent(self, agent_id: str) -> FabricAgent | None: ...
    def put_agent(self, agent: FabricAgent) -> None: ...
    def get_version(self, agent_id: str, version: str) -> AgentVersion | None: ...
    def list_versions(self, agent_id: str) -> list[AgentVersion]: ...
    def put_version(self, version: AgentVersion) -> None: ...
    def put_deployment(self, dep: AgentDeployment) -> None: ...
    def list_deployments(self, agent_id: str) -> list[AgentDeployment]: ...
    # The tenant's agents, then the platform's.
    def list_agents(self) -> list[FabricAgent]: ...
    # publish-validation reference lookups
    def skill_version_entitled(self, skill_id: str, version: str, owner: str) -> bool: ...
    def tool_known(self, tool_id: str) -> bool: ...
    def model_profile(self, model_profile_id: str) -> ModelProfile | None: ...

    runtime_profiles: dict[str, RuntimeProfile]


class AgentRegistryService:
    """AgentRegistry domain service."""

    def __init__(
        self,
        repository: AgentRepository,
        *,
        clock: Callable[[], str],
        deployment_region: str,
        prompts: Any = None,
    ) -> None:
        self._repo = repository
        self._clock = clock
        # The Region this deployment runs in; the caller reads it from the
        # Lambda environment so the domain layer stays free of os/AWS.
        self._deployment_region = deployment_region
        # The PromptResolver that copies referenced prompt versions.
        self._prompts = prompts

    # ------------------------------------------------------------------
    # create
    # ------------------------------------------------------------------

    def create_agent(
        self,
        *,
        owner_scope: AgentOwnerScope | str,
        owner_tenant_id: str,
        display_name: str,
        permissions: set[str],
        capabilities: list[str] | None = None,
    ) -> FabricAgent:
        # User- and team-owned agents are refused.
        try:
            scope = AgentOwnerScope(owner_scope)
        except ValueError as exc:
            raise AgentValidationError(
                f"ownerScope must be platform or tenant, not {owner_scope!r}"
            ) from exc

        self._require_owner(scope, permissions)

        agent = FabricAgent(
            agent_id=new_prefixed_id("agent"),
            owner_scope=scope,
            owner_tenant_id=owner_tenant_id,
            display_name=display_name,
            capabilities=capabilities or [],
            status=FabricAgentStatus.DRAFT,
            system_managed=False,
        )
        self._repo.put_agent(agent)
        return agent

    # ------------------------------------------------------------------
    # publish a version — immutable, validated, with auto-deployments
    # ------------------------------------------------------------------

    def publish_version(
        self,
        agent_id: str,
        body: dict[str, Any],
        *,
        published_by: str,
        permissions: set[str],
    ) -> AgentVersion:
        agent = self._get(agent_id)
        self._require_manage(agent, permissions)

        limits = self._validate_limits(body.get("limits"))
        supported = self._validate_supported_models(body)
        self._validate_default_model(body, supported)
        self._validate_skill_refs(body, agent)
        self._validate_direct_tools(body)
        release_notes = self._validate_release_notes(body)

        next_version = str(len(self._repo.list_versions(agent_id)) + 1)
        version = AgentVersion(
            agent_id=agent_id,
            version=next_version,
            digest=_digest(body),
            instructions=body.get("instructions", ""),
            prompt_refs=list(body.get("prompt_refs", [])),
            # Only the service makes the copy; one in the body is ignored.
            prompt_snapshots=copy_prompts(self._prompts, list(body.get("prompt_refs", []))),
            skill_refs=list(body.get("skill_refs", [])),
            direct_tool_ids=list(body.get("direct_tool_ids", [])),
            supported_models=body["supported_models"],
            default_model_profile_id=body["default_model_profile_id"],
            accepts_user_supplied_tools=bool(body.get("accepts_user_supplied_tools", False)),
            retrieval_policy=body.get("retrieval_policy"),
            limits=limits,
            input_schema=body.get("input_schema"),
            output_schema=body.get("output_schema"),
            policy_bundle=body.get("policy_bundle"),
            release_notes=release_notes,
            published_by=published_by,
            published_at=self._clock(),
        )
        self._repo.put_version(version)
        self._create_auto_deployments(agent, version)
        return version

    # ------------------------------------------------------------------
    # default version
    # ------------------------------------------------------------------

    def set_default_version(
        self, agent_id: str, version: str, *, permissions: set[str]
    ) -> FabricAgent:
        agent = self._get(agent_id)
        self._require_manage(agent, permissions)
        v = self._repo.get_version(agent_id, version)
        if v is None:
            raise AgentValidationError(f"version {version} is not a published version")
        updated = agent.model_copy(
            update={
                "default_version": version,
                "status": FabricAgentStatus.ACTIVE,
                "model_summary": _model_summary(v),
            }
        )
        self._repo.put_agent(updated)
        return updated

    # ------------------------------------------------------------------
    # retire
    # ------------------------------------------------------------------

    def update_agent(
        self,
        agent_id: str,
        *,
        permissions: set[str],
        display_name: str | None = None,
        capabilities: list[str] | None = None,
        status: FabricAgentStatus | str | None = None,
    ) -> FabricAgent:
        """AgentPatch: rename, set capabilities, or switch active and disabled.

        A system-managed agent is refused to every caller. Only an agent
        with a default version can be active, and a retired agent stays retired.
        """
        agent = self._get(agent_id)
        self._require_manage(agent, permissions)
        if agent.status is FabricAgentStatus.RETIRED:
            raise AgentValidationError("a retired agent cannot be changed")
        changes: dict[str, Any] = {}
        if display_name is not None:
            if not display_name.strip() or len(display_name) > 120:
                raise AgentValidationError("displayName must be 1 to 120 characters")
            changes["display_name"] = display_name
        if capabilities is not None:
            changes["capabilities"] = list(capabilities)
        if status is not None:
            target = FabricAgentStatus(status)
            if target not in (FabricAgentStatus.ACTIVE, FabricAgentStatus.DISABLED):
                raise AgentValidationError("status may be set to active or disabled only")
            if target is FabricAgentStatus.ACTIVE and not agent.default_version:
                raise AgentValidationError("an agent without a default version cannot be active")
            changes["status"] = target
        updated = agent.model_copy(update=changes)
        self._repo.put_agent(updated)
        return updated

    def retire_agent(self, agent_id: str, *, permissions: set[str]) -> FabricAgent:
        agent = self._get(agent_id)
        self._require_manage(agent, permissions)
        retired = agent.model_copy(update={"status": FabricAgentStatus.RETIRED})
        self._repo.put_agent(retired)
        return retired

    # ------------------------------------------------------------------
    # resolution by capability
    # ------------------------------------------------------------------

    def resolve_capability(self, capability: str) -> FabricAgent:
        """One active agent offering ``capability``: tenant-owned before
        platform-owned, then the one whose default version was published first.

        A dotted capability matches exactly; ``tag`` does not match ``tag.faces``.
        """
        offered: list[tuple[int, str, str, FabricAgent]] = []
        for agent in self._repo.list_agents():
            if agent.status is not FabricAgentStatus.ACTIVE or not agent.default_version:
                continue
            if capability not in agent.capabilities:
                continue
            version = self._repo.get_version(agent.agent_id, agent.default_version)
            if version is None:
                continue
            owner_rank = 0 if agent.owner_scope is AgentOwnerScope.TENANT else 1
            offered.append((owner_rank, version.published_at, agent.agent_id, agent))
        if not offered:
            raise CapabilityNotResolved(
                f"no active agent offers capability {capability}", field="capability"
            )
        return min(offered, key=lambda row: row[:3])[3]

    # ------------------------------------------------------------------
    # operator deployment changes and runtime profiles
    # ------------------------------------------------------------------

    def add_deployment(
        self, agent_id: str, body: dict[str, Any], *, permissions: set[str]
    ) -> tuple[AgentDeployment, str]:
        """An operator adds a deployment that names a profile CDK already owns."""
        self._require_operator(permissions)
        agent = self._get(agent_id)
        version = str(body.get("version") or "")
        if not version or self._repo.get_version(agent.agent_id, version) is None:
            raise AgentValidationError(
                f"agent {agent_id} has no version {version}", field="version"
            )
        profile_id = str(body.get("runtime_profile_id") or "")
        profile = self._repo.runtime_profiles.get(profile_id) if profile_id else None
        if profile is None:
            raise AgentValidationError(
                f"unknown runtime profile {profile_id}", field="runtimeProfileId"
            )
        qualifier = str(
            body.get("qualifier") or (profile.qualifiers[0] if profile.qualifiers else "")
        )
        self._validate_qualifier(qualifier, profile)
        weight = self._validate_weight(body.get("weight", 100))
        dep = AgentDeployment(
            deployment_id=new_prefixed_id("dep"),
            agent_id=agent.agent_id,
            version=version,
            runtime_profile_id=profile.runtime_profile_id,
            framework=profile.framework,
            inbound=profile.inbound,
            protocol=profile.protocol,
            qualifier=qualifier,
            endpoint_ref=profile.runtime_ref,
            region=str(body.get("region") or self._default_region()),
            weight=weight,
            tenant_routing=list(body.get("tenant_routing") or []),
            health=Health.UNKNOWN,
            status=DeploymentStatus.ACTIVE,
            origin="operator",
            supported_features=list(profile.features),
        )
        self._repo.put_deployment(dep)
        return dep, "created"

    def change_deployment(
        self, agent_id: str, deployment_id: str, patch: dict[str, Any], *, permissions: set[str]
    ) -> tuple[AgentDeployment, list[str]]:
        """Weight, tenant routing, region or status; returns the changes made,
        one AgentDeploymentChanged each. A retired deployment is final."""
        self._require_operator(permissions)
        self._get(agent_id)
        dep = next(
            (d for d in self._repo.list_deployments(agent_id) if d.deployment_id == deployment_id),
            None,
        )
        if dep is None:
            raise AgentValidationError(f"unknown deployment {deployment_id}", field="deploymentId")
        if dep.status is DeploymentStatus.RETIRED:
            raise AgentValidationError("a retired deployment cannot change", field="status")
        update: dict[str, Any] = {}
        if "weight" in patch:
            update["weight"] = self._validate_weight(patch["weight"])
        if "tenant_routing" in patch:
            update["tenant_routing"] = list(patch["tenant_routing"] or [])
        if patch.get("region"):
            update["region"] = str(patch["region"])
        if "status" in patch:
            try:
                update["status"] = DeploymentStatus(patch["status"])
            except ValueError as exc:
                raise AgentValidationError(
                    f"unknown status {patch['status']}", field="status"
                ) from exc
        changed = dep.model_copy(update=update)
        changes = deployment_changes(dep, changed)
        if not changes:
            return dep, []
        self._repo.put_deployment(changed)
        return changed, changes

    def list_runtime_profiles(self, *, permissions: set[str]) -> list[dict[str, Any]]:
        """Operators only, and never the AWS resource references."""
        self._require_operator(permissions)
        return [
            {
                "runtimeProfileId": p.runtime_profile_id,
                "kind": p.kind,
                "framework": p.framework,
                "inbound": p.inbound.value,
                "protocol": p.protocol.value,
                "ready": p.ready,
                "features": list(p.features),
            }
            for p in sorted(
                self._repo.runtime_profiles.values(), key=lambda p: p.runtime_profile_id
            )
        ]

    @staticmethod
    def _require_operator(permissions: set[str]) -> None:
        if PLATFORM_AGENTS_MANAGE not in permissions:
            raise OwnerCheckFailed("deployments need platform.agents:manage")

    @staticmethod
    def _validate_weight(raw: Any) -> int:
        if isinstance(raw, bool) or not isinstance(raw, int) or not 0 <= raw <= 100:
            raise AgentValidationError("weight must be an integer from 0 to 100", field="weight")
        return raw

    @staticmethod
    def _validate_qualifier(qualifier: str, profile: RuntimeProfile) -> None:
        # The runtime's default endpoint is never pinned.
        if not qualifier or qualifier.upper() == "DEFAULT" or qualifier not in profile.qualifiers:
            raise AgentValidationError(
                f"qualifier {qualifier!r} is not an endpoint of {profile.runtime_profile_id}",
                field="qualifier",
            )

    # ------------------------------------------------------------------
    # auto-deployments
    # ------------------------------------------------------------------

    def _create_auto_deployments(self, agent: FabricAgent, version: AgentVersion) -> None:
        profiles = {(p.inbound, p.protocol): p for p in self._repo.runtime_profiles.values()}
        for inbound, protocol in _AUTO_DEPLOYMENTS:
            profile = profiles.get((inbound, protocol))
            self._repo.put_deployment(
                AgentDeployment(
                    deployment_id=new_prefixed_id("dep"),
                    agent_id=agent.agent_id,
                    version=version.version,
                    runtime_profile_id=profile.runtime_profile_id if profile else "",
                    framework=profile.framework if profile else "",
                    inbound=inbound,
                    protocol=protocol,
                    # The runtimes' endpoint name (seeded deployments use it too).
                    qualifier="live",
                    endpoint_ref=profile.runtime_ref if profile else "",
                    region=self._default_region(),
                    weight=100,
                    tenant_routing=[],
                    health=Health.UNKNOWN,
                    status=DeploymentStatus.ACTIVE,
                    origin="published",
                )
            )

    def _default_region(self) -> str:
        # Deployments record the Region the platform runs in, because the Router
        # only serves deployments in its own Region; a fixed us-east-1 left every
        # deployment outside us-east-1 unroutable.
        return self._deployment_region

    # ------------------------------------------------------------------
    # publish validation
    # ------------------------------------------------------------------

    @staticmethod
    def _validate_limits(raw: Any) -> AgentLimits:
        if not isinstance(raw, dict):
            raise AgentValidationError("limits are required")
        for field in ("max_invocations", "max_duration_seconds", "max_delegation_depth"):
            if field not in raw:
                raise AgentValidationError(f"limits.{field} is required")
        return AgentLimits(**raw)

    def _validate_supported_models(self, body: dict[str, Any]) -> list[str] | None:
        supported = body.get("supported_models")
        if supported == _ALL_ACTIVE_RULE:
            return None  # the all-active-chat-profiles rule
        if isinstance(supported, dict) and "model_profile_ids" in supported:
            ids = supported["model_profile_ids"]
            if not ids:
                raise AgentValidationError("supportedModels list must name at least one profile")
            for mp_id in ids:
                profile = self._repo.model_profile(mp_id)
                if profile is None or profile.status is ModelStatus.RETIRED:
                    raise AgentValidationError(
                        f"supportedModels names an unknown or retired profile {mp_id}"
                    )
            return list(ids)
        raise AgentValidationError("supportedModels must be the rule or a non-empty list")

    @staticmethod
    def _validate_default_model(body: dict[str, Any], supported: list[str] | None) -> None:
        default = body.get("default_model_profile_id")
        if not default:
            raise AgentValidationError("defaultModelProfileId is required")
        if supported is not None and default not in supported:
            raise AgentValidationError(f"defaultModelProfileId {default} is not in supportedModels")

    def _validate_skill_refs(self, body: dict[str, Any], agent: FabricAgent) -> None:
        owner = (
            "platform" if agent.owner_scope is AgentOwnerScope.PLATFORM else agent.owner_tenant_id
        )
        for ref in body.get("skill_refs", []):
            skill_id = ref.get("skill_id")
            version = ref.get("version")
            if not self._repo.skill_version_entitled(skill_id, version, owner):
                raise AgentValidationError(
                    f"skill ref {skill_id}@{version} is not a published, entitled skill"
                )

    def _validate_direct_tools(self, body: dict[str, Any]) -> None:
        for tool_id in body.get("direct_tool_ids", []):
            if not self._repo.tool_known(tool_id):
                raise AgentValidationError(f"unknown direct tool id {tool_id}")

    @staticmethod
    def _validate_release_notes(body: dict[str, Any]) -> str | None:
        notes = body.get("release_notes")
        if notes is None:
            return None
        if len(notes) > _RELEASE_NOTES_MAX:
            raise AgentValidationError(f"release_notes is at most {_RELEASE_NOTES_MAX} characters")
        return notes

    # ------------------------------------------------------------------
    # owner checks
    # ------------------------------------------------------------------

    @staticmethod
    def _require_owner(scope: AgentOwnerScope, permissions: set[str]) -> None:
        # A dotted sub-capability is not implied by its parent, so these
        # exact permission strings are required, and a tenant wildcard never
        # grants platform work.
        if scope is AgentOwnerScope.PLATFORM:
            if PLATFORM_AGENTS_MANAGE not in permissions:
                raise OwnerCheckFailed("platform agent needs platform.agents:manage")
        elif AGENTS_MANAGE not in permissions:
            raise OwnerCheckFailed("tenant agent needs agents:manage")

    def _require_manage(self, agent: FabricAgent, permissions: set[str]) -> None:
        # Only the platform seeder changes a system-managed agent: every
        # API caller is refused, operators included.
        if agent.system_managed:
            raise OwnerCheckFailed("a system-managed agent is changed only by the seeder")
        self._require_owner(agent.owner_scope, permissions)

    # ------------------------------------------------------------------
    # internal
    # ------------------------------------------------------------------

    def _get(self, agent_id: str) -> FabricAgent:
        agent = self._repo.get_agent(agent_id)
        if agent is None:
            raise NotFoundError(f"unknown agent {agent_id}")
        return agent


def deployment_changes(before: AgentDeployment, after: AgentDeployment) -> list[str]:
    """The AgentDeploymentChanged values between two rows, in a fixed order.

    Tenant routing and region are routing; draining and reactivation are status.
    """
    changes: list[str] = []
    if after.weight != before.weight:
        changes.append("weight-changed")
    if after.tenant_routing != before.tenant_routing or after.region != before.region:
        changes.append("routing-changed")
    if after.status is not before.status:
        changes.append("retired" if after.status is DeploymentStatus.RETIRED else "status-changed")
    if after.health is not before.health:
        changes.append("health-changed")
    return changes


def _model_summary(version: AgentVersion) -> dict[str, Any]:
    """The read-only modelSummary from a version's supportedModels."""
    supported = version.supported_models
    if supported == _ALL_ACTIVE_RULE:
        return {"allActiveChatProfiles": True, "modelProfileCount": None}
    ids = supported.get("model_profile_ids", []) if isinstance(supported, dict) else []
    return {"allActiveChatProfiles": False, "modelProfileCount": len(ids)}


def _digest(body: dict[str, Any]) -> str:
    """A content digest over the version body."""
    serialised = json.dumps(body, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(serialised.encode("utf-8")).hexdigest()
