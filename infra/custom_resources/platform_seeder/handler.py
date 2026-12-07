"""PlatformSeeder: the ``Custom::AgentFabricSeed`` handler.

Seeds the platform's Agent Fabric records from the seed bundle at
``SeedBundleS3Uri``:

* the system-managed interface agent and its published version, with the two
  ``live`` deployments: JWT inbound with protocol ``agui`` for chat runs, and
  IAM inbound with protocol ``http`` for task, child and external-agent runs
  (path B);
* the two shared runtime profiles those deployments run on;
* where the stack has the LangGraph runtime, its profile ``rp-langgraph-task`` and
  the bundle's specialists, each with one deployment on it;
* the platform skills as published versions, the ``medialake-api`` tool
  catalogue, and the initial model profiles;
* deletes ``SERVICE#agents-runtime`` from the auth table (the identity is retired).

It is idempotent on ``SeedDigest``: a run whose digest matches the last
successful seed writes nothing. Records an operator may edit (the agent, skills,
tools, model profiles) are created when missing and never overwritten. A new
version moves the default only while the default is still the one the seeder
set. Published versions are immutable, so new content under an existing version
number fails the deploy. Delete removes nothing.

Runs on the ``domain-agents`` layer, so imports are ``domain.*`` and ``infra.*``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse

import boto3

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

PHYSICAL_ID = "agent-fabric-seed"
PLATFORM = "platform"
SEED_ACTOR = "platform-seeder"
SEED_STATE_KEY = {"PK": "SEED#platform", "SK": "STATE"}
CHAT_PROFILE_ID = "rp-interface-chat"
TASK_PROFILE_ID = "rp-interface-task"
LANGGRAPH_TASK_PROFILE_ID = "rp-langgraph-task"
#: A specialist's ``runtimeProfile`` in the bundle -> its runtime profile id.
RUNTIME_PROFILE_IDS = {"langgraph-task": LANGGRAPH_TASK_PROFILE_ID}


class SeedError(RuntimeError):
    """The seed cannot be applied; the deploy fails with this message."""


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SeedError(f"{name} is required")
    return value


def _now() -> str:
    return datetime.now(UTC).isoformat()


def load_bundle(uri: str, digest: str) -> dict[str, Any]:
    """Read the bundle object and check it is the one ``SeedDigest`` names."""
    parsed = urlparse(uri)
    if parsed.scheme != "s3" or not parsed.netloc or not parsed.path.strip("/"):
        raise SeedError(f"SeedBundleS3Uri is not an s3:// object URI: {uri!r}")
    body = (
        boto3.client("s3")
        .get_object(Bucket=parsed.netloc, Key=parsed.path.lstrip("/"))["Body"]
        .read()
    )
    actual = hashlib.sha256(body).hexdigest()
    if actual != digest:
        raise SeedError(f"seed bundle digest {actual} does not match SeedDigest {digest}")
    return json.loads(body)


class PlatformSeeder:
    def __init__(
        self, *, table_name: str, auth_table_name: str, agent_id: str, region: str
    ) -> None:
        from infra.fabric_repositories import (
            AgentRegistryRepository,
            ModelRegistryRepository,
            RuntimeProfileRepository,
            SkillRegistryRepository,
        )

        self._table = boto3.resource("dynamodb").Table(table_name)
        self._auth_table_name = auth_table_name
        self._agent_id = agent_id
        self._region = region
        self._agents = AgentRegistryRepository(table_name, tenant_id=PLATFORM)
        self._skills = SkillRegistryRepository(table_name, tenant_id=PLATFORM)
        self._models = ModelRegistryRepository(table_name)
        self._profiles = RuntimeProfileRepository(table_name)

    # -- entry -----------------------------------------------------------

    def seed(self, bundle: dict[str, Any], digest: str) -> dict[str, str]:
        state = self._table.get_item(Key=SEED_STATE_KEY).get("Item") or {}
        if state.get("seedDigest") == digest:
            logger.info("Seed digest unchanged; nothing to write")
            return dict(state["answer"])

        self._seed_models(bundle["modelProfiles"])
        self._seed_tools(bundle["tools"])
        skill_versions = self._seed_skills(bundle["skills"], state.get("skillVersions") or {})
        self._retire_skills(bundle.get("retiredSkills") or [])
        profiles = self._seed_runtime_profiles()
        version = self._seed_interface_agent(
            bundle["interfaceAgent"], profiles, state.get("interfaceAgentVersion")
        )
        specialist_versions = self._seed_specialists(
            bundle.get("specialists") or [], profiles, state.get("specialistVersions") or {}
        )
        self._retire_service_identity()

        answer = {
            "InterfaceAgentId": self._agent_id,
            "InterfaceAgentVersion": version,
            "SeedDigest": digest,
        }
        self._table.put_item(
            Item={
                **SEED_STATE_KEY,
                "seedDigest": digest,
                "interfaceAgentVersion": version,
                "skillVersions": skill_versions,
                "specialistVersions": specialist_versions,
                "answer": answer,
                "seededAt": _now(),
            }
        )
        return answer

    # -- model profiles, tools, skills -------------------------------------

    def _seed_models(self, profiles: list[dict[str, Any]]) -> None:
        from domain.models import ModelProfile

        for p in profiles:
            if self._models.get_profile(p["modelProfileId"]) is not None:
                continue  # operator-owned after the first seed
            self._models.put_profile(
                ModelProfile(
                    model_profile_id=p["modelProfileId"],
                    display_name=p["displayName"],
                    provider_model_id=p["providerModelId"],
                    fallback_provider_model_ids=p.get("fallbackProviderModelIds", []),
                    modalities=p.get("modalities", ["text"]),
                    chat=p.get("chat", True),
                )
            )

    def _seed_tools(self, tools: dict[str, Any]) -> None:
        from shared_utilities.tenant_keys import registry_keys

        for entry in tools["entries"]:
            pk, sk = registry_keys(PLATFORM, "tools", entry["toolId"])
            item = {
                "PK": pk,
                "SK": sk,
                "record_type": "fabric_tool",
                **{_snake(k): v for k, v in entry.items() if v is not None},
            }
            try:
                self._table.put_item(Item=item, ConditionExpression="attribute_not_exists(PK)")
            except self._table.meta.client.exceptions.ConditionalCheckFailedException:
                continue  # an operator may have reclassified it (A3); keep that

    def _retire_skills(self, skill_ids: list[str]) -> None:
        """Retire seeded platform skills the bundle no longer ships."""
        from domain.models import FabricSkillStatus

        for skill_id in skill_ids:
            skill = self._skills.get_skill(skill_id)
            if skill is None or not skill.seeded or skill.status is FabricSkillStatus.RETIRED:
                continue
            skill.status = FabricSkillStatus.RETIRED
            self._skills.put_skill(skill)

    def _seed_skills(self, skills: list[dict[str, Any]], seeded: dict[str, str]) -> dict[str, str]:
        from domain.models import FabricSkill, FabricSkillStatus, FabricSkillVersion, OwnerScope

        result: dict[str, str] = {}
        for s in skills:
            v = s["version"]
            existing = self._skills.get_version(s["skillId"], v["version"])
            if existing is None:
                skill = self._skills.get_skill(s["skillId"])
                if skill is None:
                    self._skills.put_skill(
                        FabricSkill(
                            skill_id=s["skillId"],
                            owner_scope=OwnerScope.PLATFORM,
                            owner_id=PLATFORM,
                            tenant_id=PLATFORM,
                            name=s["name"],
                            status=FabricSkillStatus.ACTIVE,
                            seeded=True,
                        )
                    )
                self._skills.put_version(
                    FabricSkillVersion(
                        skill_id=s["skillId"],
                        version=v["version"],
                        digest=v["digest"],
                        description=v["description"],
                        instructions=v["instructions"],
                        references=list(v.get("references") or []),
                        requested_tool_ids=v["requestedToolIds"],
                        license=v.get("license"),
                        compatibility=v.get("compatibility"),
                        metadata=dict(v.get("metadata") or {}),
                    )
                )
            elif existing.digest != v["digest"]:
                raise SeedError(
                    f"skill {s['skillId']} version {v['version']} is immutable and its content changed"
                )
            skill = self._skills.get_skill(s["skillId"])
            if skill.default_version in (None, seeded.get(s["skillId"])):
                skill.default_version = v["version"]
                skill.requested_tool_ids = list(v["requestedToolIds"])
                skill.description = v["description"]
                self._skills.put_skill(skill)
            result[s["skillId"]] = v["version"]
        return result

    # -- runtime profiles and the interface agent --------------------------

    def _seed_runtime_profiles(self) -> dict[str, Any]:
        """The shared runtimes. CDK owns them, so they are always rewritten."""
        from domain.models import DeploymentInbound, DeploymentProtocol, RuntimeProfile

        specs = {
            CHAT_PROFILE_ID: (
                "strands",
                DeploymentInbound.JWT,
                DeploymentProtocol.AGUI,
                _env("CHAT_RUNTIME_ARN"),
                _env("CHAT_RUNTIME_ROLE_ARN"),
            ),
            TASK_PROFILE_ID: (
                "strands",
                DeploymentInbound.IAM,
                DeploymentProtocol.HTTP,
                _env("TASK_RUNTIME_ARN"),
                _env("TASK_RUNTIME_ROLE_ARN"),
            ),
        }
        # The LangGraph specialist's runtime, where the stack has one.
        if os.environ.get("LANGGRAPH_TASK_RUNTIME_ARN"):
            specs[LANGGRAPH_TASK_PROFILE_ID] = (
                "langgraph",
                DeploymentInbound.IAM,
                DeploymentProtocol.HTTP,
                _env("LANGGRAPH_TASK_RUNTIME_ARN"),
                _env("LANGGRAPH_TASK_RUNTIME_ROLE_ARN"),
            )
        out: dict[str, Any] = {}
        for profile_id, (framework, inbound, protocol, runtime_arn, role_arn) in specs.items():
            current = self._profiles.get(profile_id)
            profile = RuntimeProfile(
                runtime_profile_id=profile_id,
                kind="agentcore",
                framework=framework,
                inbound=inbound,
                protocol=protocol,
                invocation_adapter="agentcore",
                runtime_ref=runtime_arn,
                runtime_role_ref=role_arn,
                # Written by the health worker; a re-seed keeps what it found.
                ready=current.ready if current is not None else False,
                shared=True,
            )
            if current is None or current.model_dump() != profile.model_dump():
                self._profiles.put(profile)
            out[profile_id] = profile
        return out

    def _seed_interface_agent(
        self, spec: dict[str, Any], profiles: dict[str, Any], last_seeded: str | None
    ) -> str:
        return self._seed_agent(
            self._agent_id,
            spec["displayName"],
            spec["version"],
            [("chat", profiles[CHAT_PROFILE_ID]), ("task", profiles[TASK_PROFILE_ID])],
            last_seeded,
        )

    def _seed_specialists(
        self, specs: list[dict[str, Any]], profiles: dict[str, Any], last: dict[str, str]
    ) -> dict[str, str]:
        """Platform specialists on other runtimes, when their runtime is set."""
        out: dict[str, str] = {}
        for spec in specs:
            profile = profiles.get(RUNTIME_PROFILE_IDS.get(spec["runtimeProfile"], ""))
            agent_id = os.environ.get(spec["agentIdEnv"], "")
            if profile is None or not agent_id:
                logger.info("Runtime for specialist %s not configured; skipped", spec["key"])
                continue
            suffix = spec["runtimeProfile"].split("-", 1)[0]
            out[spec["key"]] = self._seed_agent(
                agent_id,
                spec["displayName"],
                spec["version"],
                [(suffix, profile)],
                last.get(spec["key"]),
                capabilities=spec["capabilities"],
            )
        return out

    def _seed_agent(
        self,
        agent_id: str,
        display_name: str,
        v: dict[str, Any],
        deployments: list[tuple[str, Any]],
        last_seeded: str | None,
        *,
        capabilities: list[str] | None = None,
    ) -> str:
        """A system-managed platform agent, its published version and its deployments.

        The agent is created when missing and never overwritten (an operator may
        edit it); a version is immutable; a deployment is added once by its id.
        """
        from domain.models import (
            AgentDeployment,
            AgentLimits,
            AgentOwnerScope,
            AgentVersion,
            DeploymentStatus,
            FabricAgent,
            FabricAgentStatus,
        )

        agent = self._agents.get_agent(agent_id)
        if agent is None:
            agent = FabricAgent(
                agent_id=agent_id,
                owner_scope=AgentOwnerScope.PLATFORM,
                owner_tenant_id=PLATFORM,
                display_name=display_name,
                capabilities=list(capabilities or []),
                status=FabricAgentStatus.ACTIVE,
                system_managed=True,
            )
            self._agents.put_agent(agent)

        existing = self._agents.get_version(agent_id, v["version"])
        if existing is None:
            limits = v["limits"]
            self._agents.put_version(
                AgentVersion(
                    agent_id=agent_id,
                    version=v["version"],
                    digest=v["digest"],
                    instructions=v["instructions"],
                    skill_refs=v["skillRefs"],
                    direct_tool_ids=v["directToolIds"],
                    supported_models=v["supportedModels"],
                    default_model_profile_id=v["defaultModelProfileId"],
                    accepts_user_supplied_tools=v["acceptsUserSuppliedTools"],
                    limits=AgentLimits(
                        max_invocations=limits["maxInvocations"],
                        max_duration_seconds=limits["maxDurationSeconds"],
                        max_delegation_depth=limits["maxDelegationDepth"],
                    ),
                    published_by=SEED_ACTOR,
                    published_at=_now(),
                )
            )
        elif existing.digest != v["digest"]:
            raise SeedError(
                f"agent {agent_id} version {v['version']} is immutable and its content "
                "changed; give the bundle a new version"
            )

        known = {d.deployment_id for d in self._agents.list_deployments(agent_id)}
        for suffix, profile in deployments:
            dep_id = f"dep-{v['version']}-{suffix}"
            if dep_id in known:
                continue
            self._agents.put_deployment(
                AgentDeployment(
                    deployment_id=dep_id,
                    agent_id=agent_id,
                    version=v["version"],
                    runtime_profile_id=profile.runtime_profile_id,
                    framework=profile.framework,
                    inbound=profile.inbound,
                    protocol=profile.protocol,
                    qualifier="live",
                    endpoint_ref=profile.runtime_ref,
                    region=self._region,
                    status=DeploymentStatus.ACTIVE,
                    origin="seeded",
                )
            )

        agent = self._agents.get_agent(agent_id)
        if agent.default_version in (None, last_seeded):
            agent.default_version = v["version"]
            agent.status = FabricAgentStatus.ACTIVE
            self._agents.put_agent(agent)
        return v["version"]

    # -- auth ----------------------------------------------------------------

    #: The retired service identity: gateway calls use
    #: the gateway's OAuth token and the run, so nothing may act as it.
    RETIRED_SERVICE_ID = "agents-runtime"

    def _retire_service_identity(self) -> None:
        """Delete the retired service identity's record; write none."""
        if not self._auth_table_name:
            return
        boto3.resource("dynamodb").Table(self._auth_table_name).delete_item(
            Key={"PK": f"SERVICE#{self.RETIRED_SERVICE_ID}", "SK": "IDENTITY"}
        )


def _snake(key: str) -> str:
    return "".join(f"_{c.lower()}" if c.isupper() else c for c in key)


def handler(event: dict[str, Any], _context: Any) -> dict[str, Any]:
    """CloudFormation custom-resource entrypoint."""
    request_type = event.get("RequestType", "Create")
    logger.info("Platform seeder invoked: %s", request_type)
    if request_type == "Delete":
        # No data deletion: the rows go with the table.
        return {"PhysicalResourceId": PHYSICAL_ID}

    props = event.get("ResourceProperties") or {}
    digest = props.get("SeedDigest") or ""
    if not digest:
        raise SeedError("SeedDigest is required")
    bundle = load_bundle(props.get("SeedBundleS3Uri") or "", digest)
    seeder = PlatformSeeder(
        table_name=_env("AGENTS_TABLE_NAME"),
        auth_table_name=os.environ.get("AUTH_TABLE_NAME", ""),
        agent_id=_env("INTERFACE_AGENT_ID"),
        region=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION", ""),
    )
    return {"PhysicalResourceId": PHYSICAL_ID, "Data": seeder.seed(bundle, digest)}
