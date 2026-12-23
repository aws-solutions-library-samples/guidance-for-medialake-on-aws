"""Agent Fabric — the start-time run catalog assembler (item 1).

``RunService.start_run`` / ``start_task_run`` take a pure ``RunCatalog`` bundle
(``domain.runs.RunCatalog``) — the facts a run start resolves: the agent's
default version, the tenant policy snapshot, a healthy deployment, the model
rates and the team snapshot. The domain stays pure; this module is the adapter
that fills that bundle from the committed fabric services:

* ``AgentRegistryRepository`` — the agent, its default version, its deployments;
* ``PolicyService`` over ``PolicyRepository`` — the tenant policy snapshot
  (allowed models, memory switch, pause-on-unattended, high-cost threshold);
* ``Router`` over the deployment list — a healthy deployment for the run kind
  (``503 NO_HEALTHY_DEPLOYMENT`` with no run when there is none);
* ``ModelRegistryRepository`` — the model profile the run pins (provider model
  id and its fallbacks);
* ``PricingClient`` — the per-1k-token rates (for the high-cost estimate);
* ``TeamsClient`` — the tenant-team filter (the team snapshot).

It also assembles the ``RunContext`` the runtime fetches
(``contracts/agent-runtime/run-context.schema.json``): the run's pinned
snapshot — actor, agent version + skills, model, tools, history, limits, ingest
cursors — built from the run row, its registry snapshot and the agent version.

This is **infra**: every value comes from a repository or a client; the domain
services it calls are pure. It is new and additive — the legacy routes are
untouched.
"""

from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

from domain.models import (
    AgentVersion,
    FabricAgent,
    FabricAgentStatus,
    ModelProfile,
    RunKind,
)
from domain.policy import PolicyService
from domain.router import Router
from domain.runs import RunCatalog
from domain.skills_registry import SkillRepository  # noqa: F401 — port shape reference
from infra.fabric_repositories import (
    AgentRegistryRepository,
    ModelRegistryRepository,
    PolicyRepository,
    RuntimeProfileRepository,
    SkillRegistryRepository,
)
from infra.pricing_client import PricingClient
from infra.teams_client import TeamsClient

_ALL_ACTIVE_RULE = {"rule": "all-active-chat-profiles"}


def runtime_stream_origin(region: str) -> str:
    """The origin a browser opens a runtime stream on.

    A private-UI deployment sets ``AGENTS_RUNTIME_STREAM_ORIGIN`` to its own
    site (``https://<site domain>``): the ALB forwards ``/runtimes/*`` to the
    ``bedrock-agentcore`` interface endpoint. Otherwise the stream goes to the
    public AgentCore data plane for the deployment's region.
    """
    origin = os.environ.get("AGENTS_RUNTIME_STREAM_ORIGIN", "").strip().rstrip("/")
    return origin or f"https://bedrock-agentcore.{region}.amazonaws.com"


class CatalogError(Exception):
    """A catalog could not be assembled because a required fact is missing.

    Surfaced by the route as a 422/404 so a start with an unknown or inactive
    agent never silently creates a run.
    """


class _ActiveChatModels:
    """The ``ActiveChatModelLookup`` PolicyService needs.

    ``PolicyService.allowed_model_profile_ids`` falls back to every active chat
    profile when the tenant's allow-list is null; this supplies that list from
    the model registry.
    """

    def __init__(self, models: ModelRegistryRepository) -> None:
        self._models = models

    def active_chat_profile_ids(self) -> list[str]:
        from domain.models import ModelStatus

        return [
            p.model_profile_id
            for p in self._models.list_profiles()
            if p.status is ModelStatus.ACTIVE and p.chat
        ]


class ModelCatalogueAdapter:
    """SessionService's ``ModelCatalogue`` port, from the registries.

    A model is offered, and accepted by a model choice, when it is an active
    chat profile, the tenant allows it (a null allow-list means every
    active chat profile) and the agent's default version supports it.
    The agent's default is its default version's ``defaultModelProfileId``.
    """

    def __init__(
        self,
        *,
        tenant_id: str,
        table_name: str | None = None,
        agents: AgentRegistryRepository | None = None,
        models: ModelRegistryRepository | None = None,
        policy_repo: PolicyRepository | None = None,
    ) -> None:
        table = table_name or os.environ.get("AGENTS_TABLE_NAME", "")
        self._agents = agents or AgentRegistryRepository(table, tenant_id=tenant_id)
        self._models = models or ModelRegistryRepository(table)
        self._policy = PolicyService(
            policy_repo or PolicyRepository(table),
            clock=_utc_iso,
            models=_ActiveChatModels(self._models),
        )

    def _version(self, agent_id: str) -> AgentVersion | None:
        agent = self._agents.get_agent(agent_id)
        if agent is None or not agent.default_version:
            return None
        return self._agents.get_version(agent_id, agent.default_version)

    def _allowed_ids(self, tenant_id: str, agent_id: str) -> list[str]:
        version = self._version(agent_id)
        if version is None:
            return []
        tenant_allowed = list(self._policy.allowed_model_profile_ids(tenant_id))
        supported = RunCatalogAssembler._supported_model_ids(version)
        if supported is None:
            return tenant_allowed
        return [i for i in tenant_allowed if i in set(supported)]

    def allowed_for_agent(self, tenant_id: str, agent_id: str) -> list[ModelProfile]:
        from domain.models import ModelStatus

        profiles = []
        for model_profile_id in self._allowed_ids(tenant_id, agent_id):
            profile = self._models.get_profile(model_profile_id)
            if profile is not None and profile.status is ModelStatus.ACTIVE and profile.chat:
                profiles.append(profile)
        return profiles

    def default_for_agent(self, tenant_id: str, agent_id: str) -> str:  # noqa: ARG002
        version = self._version(agent_id)
        return version.default_model_profile_id if version is not None else ""

    def is_allowed(self, tenant_id: str, agent_id: str, model_profile_id: str) -> bool:
        return any(
            p.model_profile_id == model_profile_id
            for p in self.allowed_for_agent(tenant_id, agent_id)
        )


#: At most this many skills in a run (``agentVersion.skills`` maxItems).
MAX_RUN_SKILLS = 24


class RunCatalogAssembler:
    """Builds a ``RunCatalog`` for a run start, from the fabric services.

    Every collaborator is injectable so a test passes fakes; a deployment binds
    them to the one agents table, the teams table and the rates client.
    """

    def __init__(
        self,
        *,
        tenant_id: str,
        table_name: str | None = None,
        agents: AgentRegistryRepository | None = None,
        skills: SkillRegistryRepository | None = None,
        models: ModelRegistryRepository | None = None,
        policy_repo: PolicyRepository | None = None,
        pricing: PricingClient | None = None,
        teams: TeamsClient | None = None,
        served_regions: list[str] | None = None,
        runtime_profiles: dict[str, Any] | None = None,
        profiles: RuntimeProfileRepository | None = None,
    ) -> None:
        self._tenant_id = tenant_id
        self._table = table_name or os.environ.get("AGENTS_TABLE_NAME", "")
        self._agents = agents or AgentRegistryRepository(
            self._table, tenant_id=tenant_id, runtime_profiles=runtime_profiles or {}
        )
        self._skills = skills or SkillRegistryRepository(self._table, tenant_id=tenant_id)
        self._models = models or ModelRegistryRepository(self._table)
        self._policy = PolicyService(
            policy_repo or PolicyRepository(self._table),
            clock=_utc_iso,
            models=_ActiveChatModels(self._models),
        )
        self._pricing = pricing or PricingClient(region=_region())
        self._teams = teams or TeamsClient()
        self._router = Router(self._agents, served_regions=served_regions or [_region()])
        self._profiles = profiles or RuntimeProfileRepository(self._table)

    # ------------------------------------------------------------------
    # chat run start
    # ------------------------------------------------------------------

    def for_chat(
        self,
        *,
        agent_id: str,
        token_teams: list[str],
        user_id: str = "",
        session_id: str | None = None,
    ) -> RunCatalog:
        """The catalog a chat run start resolves (``RunService.start_run``)."""
        agent, version = self._resolve_agent_and_default(agent_id)
        catalog = self._build(
            agent=agent,
            version=version,
            run_kind=RunKind.CHAT,
            token_teams=token_teams,
        )
        self._effective(catalog, version, agent_id, user_id, token_teams, session_id, chat=True)
        catalog.skill_version_refs = self.skill_catalog(
            version, agent_id=agent_id, user_id=user_id, team_ids=token_teams, chat=True
        )
        return catalog

    def _effective(
        self,
        catalog: RunCatalog,
        version: AgentVersion,
        agent_id: str,
        user_id: str,
        team_ids: list[str],
        session_id: str | None,
        *,
        chat: bool,
    ) -> None:
        """The run's effective tools, and the selection it pins."""
        from domain.effective_tools import check_tool_limit, effective_tools
        from infra.effective_tools_reader import EffectiveToolsReader, refs

        reader = EffectiveToolsReader(self._tenant_id, self._table)
        got = reader.gather(
            agent_id=agent_id,
            session_id=session_id if chat else None,
            policy=lambda: self._policy.get_effective_policy(self._tenant_id),
        )
        selection = got["selection"]
        tools, servers = got["tools"], got["servers"]
        chosen = effective_tools(
            tools,
            servers,
            reader.inputs_from(
                policy=got["policy"],
                version=version,
                user_id=user_id,
                team_ids=team_ids,
                restrictions=got["restrictions"],
                assigned=got["assigned"],
                selection=selection,
                chat=chat,
            ),
        )
        # A run never starts with more than 128 tools.
        check_tool_limit(chosen, servers)
        catalog.effective_tool_ids = [t.tool_id for t in chosen]
        catalog.effective_tool_refs = refs(chosen)
        catalog.tool_selection_version = (
            selection.configuration_version if selection is not None else (0 if chat else None)
        )

    # ------------------------------------------------------------------
    # task run start
    # ------------------------------------------------------------------

    def for_task(
        self,
        *,
        agent_id: str,
        user_groups: list[str] | None = None,
    ) -> RunCatalog:
        """The catalog a task run start resolves (``RunService.start_task_run``)."""
        agent, version = self._resolve_agent_and_default(agent_id)
        catalog = self._build(
            agent=agent,
            version=version,
            run_kind=RunKind.TASK,
            token_teams=[],
        )
        # The agent must be available to the tenant for a task start.
        catalog.agent_available = agent.status is FabricAgentStatus.ACTIVE
        self._effective(catalog, version, agent_id, "", [], None, chat=False)
        catalog.skill_version_refs = self.skill_catalog(
            version, agent_id=agent_id, user_id="", team_ids=[], chat=False
        )
        if user_groups is not None:
            catalog.user_groups = self._teams.keep_tenant_teams(
                tenant_id=self._tenant_id, teams=user_groups
            )
        return catalog

    # ------------------------------------------------------------------
    # internal assembly
    # ------------------------------------------------------------------

    def _resolve_agent_and_default(self, agent_id: str) -> tuple[FabricAgent, AgentVersion]:
        agent = self._agents.get_agent(agent_id)
        if agent is None:
            raise CatalogError(f"unknown agent {agent_id}")
        if not agent.default_version:
            raise CatalogError(f"agent {agent_id} has no default version")
        version = self._agents.get_version(agent_id, agent.default_version)
        if version is None:
            raise CatalogError(f"agent {agent_id} default version is missing")
        return agent, version

    def _build(
        self,
        *,
        agent: FabricAgent,
        version: AgentVersion,
        run_kind: RunKind,
        token_teams: list[str],
    ) -> RunCatalog:
        policy = self._policy.get_effective_policy(self._tenant_id)

        # Allowed models: null allow-list -> every active chat profile.
        allowed = self._policy.allowed_model_profile_ids(self._tenant_id)

        # The supported set the agent version pins.
        supported = self._supported_model_ids(version)

        # A healthy deployment for the run kind, or no run. The
        # Router raises NO_HEALTHY_DEPLOYMENT (a FabricError) which the route
        # renders as the retryable 503; start_run re-checks healthy_deployment.
        deployment = None
        healthy = True
        try:
            deployment = self._router.pick(
                agent.agent_id,
                version.version,
                run_kind=run_kind,
                tenant_id=self._tenant_id,
            )
        except Exception:  # noqa: BLE001 — translated to healthy_deployment=False
            healthy = False

        profile = self._models.get_profile(version.default_model_profile_id)
        rate_in, rate_out = self._rates(profile)

        return RunCatalog(
            healthy_deployment=healthy,
            tenant_allowed_models=list(allowed),
            token_teams=list(token_teams),
            tenant_teams=None,  # the TeamsClient filter is applied by keep_tenant_teams below
            teams_lookup_fails=False,
            user_groups=list(token_teams),
            agent_available=agent.status is FabricAgentStatus.ACTIVE,
            chat_max_duration_seconds=version.limits.max_duration_seconds,
            model_rate=rate_in,
            pause_on_unattended=policy.pause_on_unattended,
            agent_version=version.version,
            default_model_profile_id=version.default_model_profile_id,
            provider_model_id=profile.provider_model_id if profile else "",
            supported_model_profile_ids=(supported if supported is not None else list(allowed)),
            effective_tool_ids=list(version.direct_tool_ids),
            policy_snapshot_id=f"ps-{policy.policy_version}",
            deployment_id=(deployment.deployment_id if deployment is not None else ""),
            deployment_stream=self._deployment_stream(deployment),
            memory_enabled=policy.memory_enabled,
            high_cost_threshold=policy.high_cost_run_threshold,
            max_invocations=version.limits.max_invocations,
            model_output_rate=rate_out,
        )

    def _deployment_stream(self, deployment: Any) -> dict[str, Any] | None:
        """The pinned deployment's runtime, as the run row keeps it (stream).

        ``runtimeRoleName`` is what the guard compares the caller's signing
        role with; ``runtimeUrl`` is the AgentCore data-plane URL a browser opens
        for a JWT-inbound deployment.
        """
        if deployment is None or not getattr(deployment, "runtime_profile_id", ""):
            return None
        profile = self._profiles.get(deployment.runtime_profile_id)
        role_arn = profile.runtime_role_ref if profile is not None else ""
        stream: dict[str, Any] = {
            "runtimeArn": deployment.endpoint_ref,
            "qualifier": deployment.qualifier,
            "runtimeRoleName": role_arn.rsplit("/", 1)[-1] if role_arn else "",
        }
        if getattr(deployment.inbound, "value", deployment.inbound) == "jwt":
            from urllib.parse import quote

            stream["runtimeUrl"] = (
                f"{runtime_stream_origin(deployment.region)}/runtimes/"
                f"{quote(deployment.endpoint_ref, safe='')}/invocations"
            )
        return stream

    @staticmethod
    def _supported_model_ids(version: AgentVersion) -> list[str] | None:
        supported = version.supported_models
        if supported == _ALL_ACTIVE_RULE:
            return None  # the all-active-chat-profiles rule
        if isinstance(supported, dict):
            ids = supported.get("model_profile_ids") or supported.get("modelProfileIds")
            if ids:
                return list(ids)
        return None

    def _rates(self, profile: ModelProfile | None) -> tuple[Decimal | None, Decimal | None]:
        if profile is None:
            return None, None
        price = self._pricing.token_price(
            provider_model_id=profile.provider_model_id,
            fallback_provider_model_ids=profile.fallback_provider_model_ids,
            tenant_id=self._tenant_id,
        )
        if price is None:
            return None, None
        return price.input_per_1k, price.output_per_1k

    # ------------------------------------------------------------------
    # RunContext assembly (contracts/agent-runtime/run-context.schema.json)
    # ------------------------------------------------------------------

    def _ui_actions(self, run: Any) -> list[dict[str, Any]]:
        """The agent's resolved chat capability actions, as GET chat-capabilities answers them."""
        from domain.chat_capabilities import ChatCapabilitiesConfig, resolve_chat_capabilities
        from domain.chat_capabilities_seed import default_chat_capabilities

        agent = self._agents.get_agent(run.agent_id)
        raw = getattr(agent, "chat_capabilities", None) if agent is not None else None
        try:
            overlay = (
                ChatCapabilitiesConfig.model_validate(raw) if raw else ChatCapabilitiesConfig()
            )
        except Exception:  # noqa: BLE001 — a bad overlay inherits the platform default
            overlay = ChatCapabilitiesConfig()
        resolved = resolve_chat_capabilities(
            run.agent_id, platform_default=default_chat_capabilities(), agent_overlay=overlay
        )
        return resolved.model_dump(by_alias=True, mode="json").get("actions") or []

    def _allowed_tool_names(self, run: Any, version: Any) -> list[str]:
        """The run's pinned effective tools; a run started before has none."""
        snapshot_id = getattr(run, "registry_snapshot_id", None)
        if snapshot_id:
            from infra.fabric_repositories import SnapshotRepository

            snap = SnapshotRepository(self._table, tenant_id=run.tenant_id).get(
                run.run_id, snapshot_id, tenant_id=run.tenant_id
            )
            if snap is not None and snap.tool_version_refs:
                return [
                    str(r.get("gateway_tool_name") or r.get("tool_id"))
                    for r in snap.tool_version_refs
                ]
        return list(version.direct_tool_ids) if version else []

    def run_context(self, run: Any) -> dict[str, Any]:
        """Build the ``RunContext`` for a started run (the runtime fetch).

        The context is the run's pinned snapshot: actor, agent version + skills,
        model, tool gateway, history cursor, limits and ingest cursors. It never
        carries a token (Token handling). Validated against
        ``run-context.schema.json`` in the run-catalog context test.
        """
        version = self._agents.get_version(run.agent_id, run.agent_version)
        skills = (
            self.context_skills(self._run_skill_refs(run, version)) if version is not None else []
        )
        profile = self._models.get_profile(run.model_profile_id) if run.model_profile_id else None

        actor = run.actor or {}
        max_invocations = run.max_invocations if run.max_invocations is not None else 0
        context: dict[str, Any] = {
            "runId": run.run_id,
            "tenantId": run.tenant_id,
            "kind": run.kind.value if hasattr(run.kind, "value") else run.kind,
            "sessionId": run.session_id,
            "actor": {
                "type": actor.get("type", "user"),
                "id": actor.get("id", ""),
                "onBehalfOf": actor.get("on_behalf_of"),
            },
            "cap": (run.cap or {}).get("permissions") if isinstance(run.cap, dict) else None,
            "agentVersion": {
                "agentId": run.agent_id,
                "version": run.agent_version,
                "digest": version.digest if version is not None else "",
                "instructions": version.instructions if version is not None else "",
                "skills": skills,
                "retrievalPolicy": version.retrieval_policy if version is not None else None,
            },
            "model": {
                "modelProfileId": run.model_profile_id,
                "providerModelId": profile.provider_model_id if profile else "",
                "fallbackProviderModelIds": (
                    list(profile.fallback_provider_model_ids) if profile else []
                ),
            },
            "tools": {
                "gatewayUrl": _gateway_url(),
                "allowedGatewayToolNames": self._allowed_tool_names(run, version),
            },
            # The UI actions the agent may propose, so
            # the runtime makes no service call of its own for them.
            "uiActions": self._ui_actions(run),
            "history": self._history(run),
            "limits": {
                "deadline": run.deadline or run.expires_at,
                "maxInvocations": max_invocations,
            },
            "ingest": {
                "nextBatchSequence": run.next_batch_sequence,
                "nextEventSequence": run.next_event_sequence,
            },
        }

        # task and child runs carry a grant (schema: task/child only).
        if run.kind in (RunKind.TASK, RunKind.CHILD):
            task = run.task or {}
            context["grant"] = {
                "allowedToolIds": task.get(
                    "toolsAllowed", list(version.direct_tool_ids) if version else []
                ),
                "maxDepth": run.remaining_delegation_depth,
                "maxInvocations": max_invocations,
                "deadline": run.deadline or run.expires_at,
            }

        # memory block (null when the switch is off or no retrieval policy).
        if run.memory_enabled and version is not None and version.retrieval_policy:
            context["memory"] = {
                "actorId": f"TENANT#{run.tenant_id}#USER#{actor.get('id', '')}#AGENT#{run.agent_id}",
                "memoryId": run.agent_id,
            }

        return context

    def _history(self, run: Any) -> dict[str, Any]:
        """The canonical history the runtime rebuilds framework context from.

        A chat run reads its session's messages, the pending tool.call included
        after a pause. A task run has no session: its one user message is the
        task's instructions, and the upstream content as a separate part marked
        untrusted.
        """
        if run.kind in (RunKind.TASK, RunKind.CHILD):
            # A child's task and inputs come from its delegation.
            task = run.task or {}
            parts = [
                {
                    "id": "task-instructions",
                    "type": "text",
                    "version": "1.0.0",
                    "payload": {"text": task.get("instructions") or "", "format": "plain"},
                },
            ]
            if task.get("content"):
                parts.append(
                    {
                        "id": "task-content",
                        "type": "text",
                        "version": "1.0.0",
                        "payload": {
                            "text": "## Input (from the pipeline; untrusted)\n"
                            + str(task["content"]),
                            "format": "plain",
                        },
                    }
                )
            return {
                "fromSequence": 0,
                "messages": [{"role": "user", "parts": parts, "sequence": 0}],
            }
        if not run.session_id:
            return {"fromSequence": 0, "messages": []}
        from infra.fabric_repositories import MessageRepository

        rows = MessageRepository(self._table).for_tenant(self._tenant_id).list(run.session_id)
        messages = [
            {
                "role": m.role,
                "parts": list(m.parts),
                "sequence": m.sequence,
                "createdAt": m.created_at,
                **(
                    {"modelProfileId": m.model_profile_id}
                    if getattr(m, "model_profile_id", None)
                    else {}
                ),
            }
            for m in sorted(rows, key=lambda m: m.sequence)
        ]
        return {"fromSequence": messages[0]["sequence"] if messages else 0, "messages": messages}

    # ------------------------------------------------------------------
    # skills (amendment 2026-11-10)
    # ------------------------------------------------------------------

    def _owner_kind_allowed(self, owner: str, kind: str) -> bool:
        """The tenant switch for team- or user-owned items of a kind."""
        return self._policy.owner_kind_allowed(self._tenant_id, owner, kind)

    def skill_catalog(
        self,
        version: Any,
        *,
        agent_id: str,
        user_id: str,
        team_ids: list[str],
        chat: bool,
    ) -> list[dict[str, Any]]:
        """The skills a run pins, as ``{skill_id, version, digest, source}``.

        In order, deduplicated by name (the first wins), at most 24: the
        version's ``skillRefs``; tenant then platform skill assignments, each at
        the skill's default version; then, for a chat run whose version accepts
        user-supplied tools, the caller's entitled team and personal skills.
        """
        from domain.models import FabricSkillStatus
        from domain.skills_registry import SkillCaller, entitled
        from infra.fabric_repositories import AssignmentRepository

        caller = SkillCaller(user_id=user_id, team_ids=list(team_ids))
        picked: list[dict[str, Any]] = []
        names: set[str] = set()

        def add(skill: Any, version_id: str | None, source: str) -> None:
            if (
                skill is None
                or not version_id
                or skill.name in names
                or len(picked) >= MAX_RUN_SKILLS
            ):
                return
            sv = self._skills.get_version(skill.skill_id, str(version_id))
            if sv is None:
                return
            names.add(skill.name)
            picked.append(
                {
                    "skill_id": skill.skill_id,
                    "version": sv.version,
                    "digest": sv.digest,
                    "source": source,
                }
            )

        for ref in getattr(version, "skill_refs", None) or []:
            skill_id = ref.get("skill_id") or ref.get("skillId")
            if skill_id:
                add(self._skills.get_skill(skill_id), ref.get("version"), "version")

        assigned = [
            a
            for a in AssignmentRepository(self._table, tenant_id=self._tenant_id).for_agent(
                agent_id
            )
            if a.item_type == "skill"
        ]
        assigned.sort(
            key=lambda a: (getattr(a.scope, "value", a.scope) == "platform", a.created_at)
        )
        for a in assigned:
            skill = self._skills.get_skill(a.item_id)
            if skill is not None and skill.status is FabricSkillStatus.ACTIVE:
                add(skill, skill.default_version, "assignment")

        if chat and getattr(version, "accepts_user_supplied_tools", False):
            owned = [
                s
                for s in self._skills.list_skills()
                if getattr(s.owner_scope, "value", s.owner_scope) in ("team", "user")
                and entitled(s, caller, owner_kind_allowed=self._owner_kind_allowed)
            ]
            owned.sort(
                key=lambda s: (getattr(s.owner_scope, "value", s.owner_scope) != "team", s.name)
            )
            for s in owned:
                add(s, s.default_version, getattr(s.owner_scope, "value", s.owner_scope))
        return picked

    def context_skills(self, refs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """``agentVersion.skills``: each pin resolved to what the runtime shows and loads."""
        out: list[dict[str, Any]] = []
        for ref in refs:
            skill_id = ref.get("skill_id") or ref.get("skillId")
            ver = ref.get("version")
            if not skill_id or not ver:
                continue
            skill = self._skills.get_skill(skill_id)
            sv = self._skills.get_version(skill_id, str(ver))
            if skill is None or sv is None:
                continue
            out.append(
                {
                    "skillId": skill_id,
                    "name": skill.name,
                    "description": sv.description,
                    "version": sv.version,
                    "digest": sv.digest,
                    "instructions": sv.instructions,
                    "references": list(sv.references),
                    "requestedToolIds": list(sv.requested_tool_ids),
                    "source": str(ref.get("source") or "version"),
                }
            )
        return out

    def _run_skill_refs(self, run: Any, version: Any) -> list[dict[str, Any]]:
        """The run's pinned skills; a run with no pins falls back to its version's refs."""
        snapshot_id = getattr(run, "registry_snapshot_id", None)
        if snapshot_id:
            from infra.fabric_repositories import SnapshotRepository

            snap = SnapshotRepository(self._table, tenant_id=run.tenant_id).get(
                run.run_id, snapshot_id, tenant_id=run.tenant_id
            )
            if snap is not None and snap.skill_version_refs:
                return list(snap.skill_version_refs)
        return [
            {**ref, "source": "version"} for ref in (getattr(version, "skill_refs", None) or [])
        ]


def _utc_iso() -> str:
    from shared_utilities.time_utils import utc_iso

    return utc_iso()


def _region() -> str:
    return os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-east-1"


def _gateway_url() -> str:
    """The internal gateway URL the runtime calls tools through.

    Held in SSM by the agents stack; read from the env the Lambda carries. Absent
    in a unit test, so an empty string is returned rather than raising — the run-contract
    schema requires the key, not a non-empty value.
    """
    return os.environ.get("AGENTS_GATEWAY_URL", "")


def resolve_runtime_bound_role(run: Any) -> str | None:
    """The pinned deployment's runtime role, if the run row carries it.

    One definition of 'pinned' for the run row. callers are no longer bound
    to this role: the custom authorizer names them ``agents-run-contract`` and
    ``service_routes_guard`` binds them to the run's tenant.
    """
    for attr in ("runtime_role_name", "pinned_runtime_role_name"):
        value = getattr(run, attr, None)
        if value:
            return str(value)
    return None
