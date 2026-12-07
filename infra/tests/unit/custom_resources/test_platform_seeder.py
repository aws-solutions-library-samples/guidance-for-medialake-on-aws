"""PlatformSeeder (``Custom::AgentFabricSeed``).

Runs the real handler against moto DynamoDB and S3, with the real agents
domain modules on ``sys.path`` (the ``domain-agents`` layer on Lambda).
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[4]
SEEDER_DIR = REPO_ROOT / "infra" / "custom_resources" / "platform_seeder"
LAYER_PATHS = [
    str(REPO_ROOT / "backend" / "src" / "agents"),
    str(REPO_ROOT / "layers" / "shared-utilities" / "python"),
]
AGENT_ID = "m2_dev_interface_agent"
BUCKET = "seed-assets"
KEY = "bundle.json"
CHAT_ARN = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/chat-abc"
TASK_ARN = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/task-abc"
CHAT_ROLE = "arn:aws:iam::123456789012:role/m2-dev-agents-chat-runtime"
TASK_ROLE = "arn:aws:iam::123456789012:role/m2-dev-agents-task-runtime"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def layer_on_path():
    """Import the agents domain as the Lambda layer does, then restore sys.modules."""
    saved = {k: v for k, v in sys.modules.items() if k.split(".")[0] in {"domain", "infra"}}
    for k in saved:
        del sys.modules[k]
    sys.path[:0] = LAYER_PATHS
    yield
    for p in LAYER_PATHS:
        sys.path.remove(p)
    for k in [k for k in sys.modules if k.split(".")[0] in {"domain", "infra"}]:
        del sys.modules[k]
    sys.modules.update(saved)


@pytest.fixture
def aws(monkeypatch, layer_on_path):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    with mock_aws():
        ddb = boto3.client("dynamodb")
        for name in ("agents", "auth"):
            ddb.create_table(
                TableName=name,
                KeySchema=[
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
                AttributeDefinitions=[
                    {"AttributeName": "PK", "AttributeType": "S"},
                    {"AttributeName": "SK", "AttributeType": "S"},
                ],
                BillingMode="PAY_PER_REQUEST",
            )
        boto3.client("s3").create_bucket(Bucket=BUCKET)
        monkeypatch.setenv("AGENTS_TABLE_NAME", "agents")
        monkeypatch.setenv("AUTH_TABLE_NAME", "auth")
        monkeypatch.setenv("INTERFACE_AGENT_ID", AGENT_ID)
        monkeypatch.setenv("CHAT_RUNTIME_ARN", CHAT_ARN)
        monkeypatch.setenv("CHAT_RUNTIME_ROLE_ARN", CHAT_ROLE)
        monkeypatch.setenv("TASK_RUNTIME_ARN", TASK_ARN)
        monkeypatch.setenv("TASK_RUNTIME_ROLE_ARN", TASK_ROLE)
        yield boto3.resource("dynamodb")


@pytest.fixture
def bundle_module():
    return _load("_platform_seed_bundle_t", SEEDER_DIR / "bundle.py")


@pytest.fixture
def handler(aws):
    return _load("_platform_seeder_handler", SEEDER_DIR / "handler.py")


def _upload(bundle: dict, bundle_module) -> str:
    data = bundle_module.bundle_bytes(bundle)
    boto3.client("s3").put_object(Bucket=BUCKET, Key=KEY, Body=data)
    return bundle_module.bundle_digest(data)


def _event(digest: str, request_type: str = "Create") -> dict:
    return {
        "RequestType": request_type,
        "ResourceProperties": {
            "ServiceToken": "arn:aws:lambda:us-east-1:123456789012:function:seed",
            "ResourcePrefix": "m2",
            "Environment": "dev",
            "SeedDigest": digest,
            "SeedBundleS3Uri": f"s3://{BUCKET}/{KEY}",
        },
    }


def _repos():
    from infra.fabric_repositories import (
        AgentRegistryRepository,
        ModelRegistryRepository,
        RuntimeProfileRepository,
        SkillRegistryRepository,
    )

    return (
        AgentRegistryRepository("agents", tenant_id="t-1"),
        SkillRegistryRepository("agents", tenant_id="t-1"),
        ModelRegistryRepository("agents"),
        RuntimeProfileRepository("agents"),
    )


def test_seed_digest(handler, bundle_module, aws) -> None:
    """Create seeds every seed record and answers the seeded ids."""
    bundle = bundle_module.build_bundle()
    digest = _upload(bundle, bundle_module)

    result = handler.handler(_event(digest), None)

    version = bundle["interfaceAgent"]["version"]["version"]
    assert result["Data"] == {
        "InterfaceAgentId": AGENT_ID,
        "InterfaceAgentVersion": version,
        "SeedDigest": digest,
    }
    agents, skills, models, profiles = _repos()
    agent = agents.get_agent(AGENT_ID)
    assert agent.system_managed is True
    assert agent.default_version == version
    assert getattr(agent.owner_scope, "value", agent.owner_scope) == "platform"
    seeded = agents.get_version(AGENT_ID, version)
    assert seeded.supported_models == {"rule": "all-active-chat-profiles"}
    assert seeded.accepts_user_supplied_tools is True

    deps = {
        (d.inbound.value, d.protocol.value): d
        for d in agents.list_active_for_version(AGENT_ID, version)
    }
    assert set(deps) == {("jwt", "agui"), ("iam", "http")}
    assert deps[("jwt", "agui")].endpoint_ref == CHAT_ARN
    assert deps[("iam", "http")].endpoint_ref == TASK_ARN
    for d in deps.values():
        assert d.qualifier == "live"
        assert d.origin == "seeded"
        assert profiles.get(d.runtime_profile_id) is not None
    assert {p.runtime_role_ref for p in profiles.list()} == {CHAT_ROLE, TASK_ROLE}

    for s in bundle["skills"]:
        skill = skills.get_skill(s["skillId"])
        assert skill.seeded is True and skill.default_version == s["version"]["version"]
        assert skills.get_version(s["skillId"], s["version"]["version"]) is not None
        assert agents.skill_version_entitled(s["skillId"], s["version"]["version"], "t-1")
    for t in bundle["tools"]["entries"]:
        assert agents.tool_known(t["toolId"])
    assert {p.model_profile_id for p in models.list_profiles()} == {
        p["modelProfileId"] for p in bundle["modelProfiles"]
    }

    # The retired identity's record is deleted, and
    # the seeder writes none.
    auth = aws.Table("auth")
    assert "Item" not in auth.get_item(Key={"PK": "SERVICE#agents-runtime", "SK": "IDENTITY"})
    assert auth.scan()["Items"] == []


def test_idempotent_on_seed_digest(handler, bundle_module, aws) -> None:
    """A second run with the same digest writes nothing and answers the same."""
    digest = _upload(bundle_module.build_bundle(), bundle_module)
    first = handler.handler(_event(digest), None)

    table = aws.Table("agents")
    before = table.scan()["Items"]
    second = handler.handler(_event(digest, "Update"), None)

    assert second == first
    assert table.scan()["Items"] == before


def test_keeps_operator_edits(handler, bundle_module, aws) -> None:
    """Operator edits after the first seed survive a new bundle."""
    from domain.models import ModelStatus

    bundle = bundle_module.build_bundle()
    handler.handler(_event(_upload(bundle, bundle_module)), None)
    agents, skills, models, _ = _repos()

    # An operator renames the agent and retires a model.
    agent = agents.get_agent(AGENT_ID)
    agent.display_name = "Media assistant"
    agents.put_agent(agent)
    profile = models.get_profile("haiku-5-5")
    profile.status = ModelStatus.RETIRED
    models.put_profile(profile)

    # A new bundle: new agent version, edited skill content.
    first = bundle["interfaceAgent"]["version"]["version"]
    changed = json.loads(json.dumps(bundle))
    changed["interfaceAgent"]["version"]["version"] = "3.0.1"
    changed["interfaceAgent"]["version"]["instructions"] += "\nBe brief."
    result = handler.handler(_event(_upload(changed, bundle_module), "Update"), None)

    assert result["Data"]["InterfaceAgentVersion"] == "3.0.1"
    agent = agents.get_agent(AGENT_ID)
    assert agent.display_name == "Media assistant"
    assert agent.default_version == "3.0.1"
    assert agents.get_version(AGENT_ID, first) is not None  # versions are kept
    assert models.get_profile("haiku-5-5").status is ModelStatus.RETIRED
    assert skills.get_skill("asset-discovery").name == "asset-discovery"


def test_a_skill_the_bundle_drops_is_retired(handler, bundle_module, aws) -> None:
    """collection-management left the bundle: a seeded copy of it is retired."""
    from domain.models import FabricSkill, FabricSkillStatus, OwnerScope

    _, skills, _, _ = _repos()
    skills.put_skill(
        FabricSkill(
            skill_id="collection-management",
            owner_scope=OwnerScope.PLATFORM,
            owner_id="platform",
            tenant_id="platform",
            name="collection-management",
            status=FabricSkillStatus.ACTIVE,
            default_version="1.0.0",
            seeded=True,
        )
    )
    bundle = bundle_module.build_bundle()
    handler.handler(_event(_upload(bundle, bundle_module)), None)
    assert skills.get_skill("collection-management").status is FabricSkillStatus.RETIRED
    # A tenant's own skill of that id would never be touched: only seeded platform rows.
    assert skills.get_skill("asset-discovery").status is FabricSkillStatus.ACTIVE


def test_keeps_an_operator_chosen_default_version(handler, bundle_module, aws) -> None:
    """An operator who pinned another default keeps it across a new seed."""
    bundle = bundle_module.build_bundle()
    handler.handler(_event(_upload(bundle, bundle_module)), None)
    agents, *_ = _repos()
    agent = agents.get_agent(AGENT_ID)
    agent.default_version = "operator-1"
    agents.put_agent(agent)

    changed = json.loads(json.dumps(bundle))
    changed["interfaceAgent"]["version"]["version"] = "3.0.1"
    handler.handler(_event(_upload(changed, bundle_module), "Update"), None)

    assert agents.get_agent(AGENT_ID).default_version == "operator-1"


def test_refuses_changed_content_under_a_published_version(handler, bundle_module, aws) -> None:
    """Versions are immutable: new content needs a new version number."""
    bundle = bundle_module.build_bundle()
    handler.handler(_event(_upload(bundle, bundle_module)), None)

    changed = json.loads(json.dumps(bundle))
    changed["interfaceAgent"]["version"]["instructions"] += "\nBe brief."
    changed["interfaceAgent"]["version"]["digest"] = "sha256:changed"
    with pytest.raises(handler.SeedError, match="immutable"):
        handler.handler(_event(_upload(changed, bundle_module), "Update"), None)


def test_refuses_a_bundle_that_does_not_match_its_digest(handler, bundle_module, aws) -> None:
    _upload(bundle_module.build_bundle(), bundle_module)
    with pytest.raises(handler.SeedError, match="digest"):
        handler.handler(_event("0" * 64), None)


def test_c10_answers(handler, bundle_module, aws) -> None:
    """Delete deletes nothing; every answer keeps one physical id."""
    digest = _upload(bundle_module.build_bundle(), bundle_module)
    created = handler.handler(_event(digest), None)
    before = aws.Table("agents").scan()["Items"]

    deleted = handler.handler(_event(digest, "Delete"), None)

    assert deleted["PhysicalResourceId"] == created["PhysicalResourceId"]
    assert "Data" not in deleted
    assert aws.Table("agents").scan()["Items"] == before


@pytest.mark.parametrize("operation", ["PutItem", "GetItem", "GetObject"])
def test_a_failed_aws_call_fails_the_resource(handler, bundle_module, aws, operation) -> None:
    """A failed write or read raises, so CloudFormation fails the resource (the
    Provider framework answers SUCCESS for any return). The shared harness in
    tests/custom_resources cannot fake the seeder's read-after-write over moto-free
    stubs, so the contract is pinned here, over moto, for the calls the seeder makes."""
    from botocore.exceptions import ClientError

    digest = _upload(bundle_module.build_bundle(), bundle_module)
    import botocore.client

    real = botocore.client.BaseClient._make_api_call

    def failing(self, name, params):
        if name == operation:
            raise ClientError({"Error": {"Code": "AccessDeniedException"}}, name)
        return real(self, name, params)

    from unittest.mock import patch

    with patch.object(botocore.client.BaseClient, "_make_api_call", failing):
        with pytest.raises(ClientError):
            handler.handler(_event(digest), None)


# ---------------------------------------------------------------------------
# The LangGraph runtime profile and its specialist agent
# ---------------------------------------------------------------------------

LG_ARN = "arn:aws:bedrock-agentcore:us-east-1:123456789012:runtime/lg-abc"
LG_ROLE = "arn:aws:iam::123456789012:role/m2-dev-agents-langgraph-runtime"
LG_AGENT = "m2_dev_langgraph_specialist"


@pytest.fixture
def langgraph_env(monkeypatch, aws):
    monkeypatch.setenv("LANGGRAPH_TASK_RUNTIME_ARN", LG_ARN)
    monkeypatch.setenv("LANGGRAPH_TASK_RUNTIME_ROLE_ARN", LG_ROLE)
    monkeypatch.setenv("LANGGRAPH_AGENT_ID", LG_AGENT)


def test_seeds_the_langgraph_profile_and_specialist(
    handler, bundle_module, aws, langgraph_env
) -> None:
    bundle = bundle_module.build_bundle()
    result = handler.handler(_event(_upload(bundle, bundle_module)), None)
    # The seeder's answer is unchanged.
    assert set(result["Data"]) == {"InterfaceAgentId", "InterfaceAgentVersion", "SeedDigest"}

    agents, _, _, profiles = _repos()
    profile = profiles.get("rp-langgraph-task")
    assert profile.framework == "langgraph"
    assert (profile.inbound.value, profile.protocol.value) == ("iam", "http")
    assert (profile.runtime_ref, profile.runtime_role_ref) == (LG_ARN, LG_ROLE)
    # The two Strands profiles are untouched.
    assert profiles.get("rp-interface-task").framework == "strands"

    agent = agents.get_agent(LG_AGENT)
    assert agent.system_managed is True
    assert agent.capabilities == ["text.summarise"]
    assert getattr(agent.status, "value", agent.status) == "active"
    assert agent.default_version == "1.0.0"
    (dep,) = agents.list_active_for_version(LG_AGENT, "1.0.0")
    assert dep.deployment_id == "dep-1.0.0-langgraph"
    assert dep.runtime_profile_id == "rp-langgraph-task"
    assert dep.framework == "langgraph"
    assert (dep.inbound.value, dep.protocol.value, dep.qualifier) == ("iam", "http", "live")
    assert dep.endpoint_ref == LG_ARN and dep.origin == "seeded"


def test_the_specialist_resolves_by_capability(handler, bundle_module, aws, langgraph_env) -> None:
    from domain.agents_registry import AgentRegistryService

    handler.handler(_event(_upload(bundle_module.build_bundle(), bundle_module)), None)
    agents, *_ = _repos()
    assert (
        AgentRegistryService(
            agents, clock=lambda: "2026-11-11T00:00:00Z", deployment_region="us-east-1"
        )
        .resolve_capability("text.summarise")
        .agent_id
        == LG_AGENT
    )


def test_an_operator_edit_to_the_specialist_is_kept(
    handler, bundle_module, aws, langgraph_env
) -> None:
    bundle = bundle_module.build_bundle()
    handler.handler(_event(_upload(bundle, bundle_module)), None)
    agents, *_ = _repos()
    agent = agents.get_agent(LG_AGENT)
    agent.capabilities = ["text.summarise", "text.title"]
    agents.put_agent(agent)
    # A later deploy with a different bundle digest re-runs the seeder.
    bundle["retiredSkills"] = [*bundle["retiredSkills"], "an-old-skill"]
    handler.handler(_event(_upload(bundle, bundle_module)), None)
    assert agents.get_agent(LG_AGENT).capabilities == ["text.summarise", "text.title"]


def test_without_the_langgraph_runtime_nothing_langgraph_is_seeded(
    handler, bundle_module, aws
) -> None:
    handler.handler(_event(_upload(bundle_module.build_bundle(), bundle_module)), None)
    agents, _, _, profiles = _repos()
    assert profiles.get("rp-langgraph-task") is None
    assert agents.get_agent(LG_AGENT) is None
