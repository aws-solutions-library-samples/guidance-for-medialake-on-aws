"""Infra-side guards for the three failures behind the interface-agent incident.

One environment's agent lost every backend tool while another, on the SAME COMMIT,
was fine. Three separate defects lined up, and each gets a test here because each
was individually invisible:

1. **The image tag was not a source hash.** It was documented as one, but the CDK
   asset hashed the whole directory including gitignored ``__pycache__`` and
   ``.pytest_cache``. Running the agent's tests locally changed the "source"
   hash, which triggered a rebuild, and every rebuild re-resolved the container's
   dependencies from PyPI — so the same commit shipped different libraries to
   different accounts. (:class:`TestTheImageTagIdentifiesOnlyTheSource`)

2. **Nothing alarmed when the agent lost its tools.** The runtime stayed READY and
   answered users with one local tool for a day. The container now publishes a
   metric; this asserts the alarm on it exists AND that the metric strings still
   match the container's, because the two are duplicated across a boundary that
   no import crosses. (:class:`TestTheGatewayToolsAlarmExists`)

3. **The API Lambda could never reach OpenSearch.** It was given a VPC-only
   ``vpc-…es.amazonaws.com`` endpoint and no VPC, so every ``/agents`` search
   burned a 10-second connect timeout and returned empty.
   (:class:`TestTheApiLambdaCanReachOpenSearch`)
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_ecr as ecr
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk.assertions import Template

from constructs.domain.agent_image_build import (
    _AGENT_SOURCE_EXCLUDES,
    _AGENT_SOURCE_RELPATH,
    AgentImageBuild,
    AgentImageBuildProps,
    _base_image_lock,
)
from constructs.domain.agents_langgraph_runtime import AGENT_ID as LANGGRAPH_AGENT_ID
from constructs.domain.agents_langgraph_runtime import LangGraphRuntime, LangGraphRuntimeProps
from constructs.domain.agents_service import (
    _AGENT_METRIC_NAMESPACE,
    _AGENT_TOOLS_UNAVAILABLE_METRIC,
    interface_agent_model_region_error,
)
from stacks.agents_service_stack import AgentsServiceStack, AgentsServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps

PREFIX = "mlake"
ENVIRONMENT = "dev"

_REPO_ROOT = Path(__file__).resolve().parents[3]
_AGENT_SRC = _REPO_ROOT / _AGENT_SOURCE_RELPATH

_real_from_asset = lambda_.Code.from_asset


def _absolute_from_asset(path: str, **kwargs):
    """Resolve a repo-root-relative asset path for the jsii process.

    Same reason as test_agents_cost_tiering: a Python ``chdir`` does not move the
    jsii kernel's working directory, so relative asset paths are made absolute.
    """
    if not os.path.isabs(path):
        candidate = _REPO_ROOT / path
        if candidate.exists():
            return _real_from_asset(str(candidate), **kwargs)
    return _real_from_asset(path, **kwargs)


@pytest.fixture(scope="module")
def template() -> Template:
    previous = os.getcwd()
    os.chdir(_REPO_ROOT)
    try:
        with patch.object(lambda_.Code, "from_asset", side_effect=_absolute_from_asset):
            app = App()
            env = Environment(account="123456789012", region="us-east-1")
            CoreStack(
                app,
                f"Core-{ENVIRONMENT}",
                props=CoreStackProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
                env=env,
            )
            stack = AgentsServiceStack(
                app,
                f"Agents-{ENVIRONMENT}",
                props=AgentsServiceStackProps(
                    environment=ENVIRONMENT,
                    resource_prefix=PREFIX,
                    event_bus_name=f"{PREFIX}-{ENVIRONMENT}-events",
                    cost_fact_ttl_days=7,
                ),
                env=env,
            )
            return Template.from_stack(stack)
    finally:
        os.chdir(previous)


# ---------------------------------------------------------------------------
# 1. The image tag must identify the source and nothing else
# ---------------------------------------------------------------------------


def _image_tag() -> str:
    """Instantiate the build construct in a throwaway app and read its tag."""
    app = App()
    stack = Stack(app, "T", env=Environment(account="123456789012", region="us-east-1"))
    repo = ecr.Repository(stack, "Repo", repository_name=f"{PREFIX}-{ENVIRONMENT}-interface-agent")
    build = AgentImageBuild(
        stack,
        "Build",
        AgentImageBuildProps(environment=ENVIRONMENT, resource_prefix=PREFIX, repository=repo),
    )
    return build.image_tag


def _asset_hash_of(directory: Path, exclude: list[str]) -> str:
    """Hash ``directory`` through the same mechanism the construct uses."""
    app = App()
    stack = Stack(app, "H", env=Environment(account="123456789012", region="us-east-1"))
    return s3_assets.Asset(stack, "A", path=str(directory), exclude=exclude).asset_hash


class TestTheExcludeListHidesLocalArtifacts:
    """The property, tested on a synthetic tree rather than the repo's own.

    Deliberately NOT asserted by mutating the real agent source: these tests run
    under xdist, and a sibling test that edits ``src/server.py`` on another worker
    makes a repo-based version of this fail for a reason that has nothing to do
    with the exclusions. A synthetic tree is also a stronger test — it fixes what
    the "source" is, so the assertion cannot be weakened by whatever the agent
    directory happens to contain later.
    """

    @staticmethod
    def _tree(root: Path) -> None:
        (root / "src").mkdir(parents=True, exist_ok=True)
        (root / "src" / "server.py").write_text("print('real source')\n")
        (root / "requirements.txt").write_text("mcp==1.30.0\n")

    @staticmethod
    def _plant_caches(root: Path, marker: bytes) -> None:
        for relative in (
            Path("src") / "__pycache__" / "server.cpython-313.pyc",
            Path("tests") / "__pycache__" / "conftest.cpython-313-pytest-9.1.1.pyc",
            Path(".pytest_cache") / "v" / "cache" / "lastfailed",
            Path(".ruff_cache") / "0.15.0" / "somehash",
        ):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(marker)

    def test_planting_local_caches_does_not_change_the_hash(self, tmp_path: Path):
        # This is the defect: `s3_assets.Asset` does not read .gitignore, so these
        # gitignored, machine-local files were part of the "source content hash",
        # and merely running the tests minted a new image tag — whose rebuild
        # re-resolved every dependency from PyPI.
        root = tmp_path / "agent"
        self._tree(root)
        clean = _asset_hash_of(root, _AGENT_SOURCE_EXCLUDES)

        self._plant_caches(root, b"local bytes")
        assert _asset_hash_of(root, _AGENT_SOURCE_EXCLUDES) == clean

        self._plant_caches(root, b"completely different local bytes")
        assert _asset_hash_of(root, _AGENT_SOURCE_EXCLUDES) == clean

    def test_without_the_excludes_those_same_files_do_change_it(self, tmp_path: Path):
        # Proves the test above is testing the excludes and not a CDK behaviour
        # that would hold anyway — i.e. that the bug was real.
        root = tmp_path / "agent"
        self._tree(root)
        before = _asset_hash_of(root, [])
        self._plant_caches(root, b"local bytes")
        assert _asset_hash_of(root, []) != before

    def test_a_real_source_change_still_changes_the_hash(self, tmp_path: Path):
        # The exclusions must not be so broad that a genuine edit stops rebuilding:
        # AgentCore pins the image at create time, so an unchanged tag means new
        # code is never picked up.
        root = tmp_path / "agent"
        self._tree(root)
        before = _asset_hash_of(root, _AGENT_SOURCE_EXCLUDES)
        (root / "src" / "server.py").write_text("print('edited source')\n")
        assert _asset_hash_of(root, _AGENT_SOURCE_EXCLUDES) != before

    def test_a_requirements_change_still_changes_the_hash(self, tmp_path: Path):
        # The pins ARE part of the image; a dependency bump must rebuild it.
        root = tmp_path / "agent"
        self._tree(root)
        before = _asset_hash_of(root, _AGENT_SOURCE_EXCLUDES)
        (root / "requirements.txt").write_text("mcp==2.1.1\n")
        assert _asset_hash_of(root, _AGENT_SOURCE_EXCLUDES) != before


class TestTheConstructAppliesTheExcludes:
    def test_the_source_asset_is_created_with_them(self):
        captured: dict = {}
        real_asset = s3_assets.Asset

        def _capture(scope, construct_id, **kwargs):
            captured.update(kwargs)
            return real_asset(scope, construct_id, **kwargs)

        with patch.object(s3_assets, "Asset", side_effect=_capture):
            _image_tag()

        assert captured.get("exclude") == _AGENT_SOURCE_EXCLUDES

    def test_the_exclude_list_covers_every_artifact_that_moved_the_tag(self):
        # Named individually so removing one is a deliberate act with a failing
        # test, not a quiet edit to a list.
        for pattern in ("__pycache__", "*.pyc", ".pytest_cache"):
            assert pattern in _AGENT_SOURCE_EXCLUDES

    def test_tests_are_excluded_because_the_image_does_not_contain_them(self):
        # The Dockerfile copies only requirements.txt and src/, so including
        # tests/ made a test-only edit reissue the runtime's image tag and force
        # AgentCore to replace a Runtime whose contents had not changed.
        assert "tests" in _AGENT_SOURCE_EXCLUDES
        dockerfile = (_AGENT_SRC / "Dockerfile").read_text(encoding="utf-8")
        assert "COPY src/" in dockerfile
        assert not re.search(r"^COPY\s+tests", dockerfile, re.MULTILINE)

    def test_the_tag_is_declared_as_a_source_hash(self):
        assert _image_tag().startswith("src-")


def _build() -> AgentImageBuild:
    app = App()
    stack = Stack(app, "T", env=Environment(account="123456789012", region="us-east-1"))
    repo = ecr.Repository(stack, "Repo", repository_name=f"{PREFIX}-{ENVIRONMENT}-interface-agent")
    return AgentImageBuild(
        stack,
        "Build",
        AgentImageBuildProps(environment=ENVIRONMENT, resource_prefix=PREFIX, repository=repo),
    )


class TestTheImageRebuildsWhenItsPinnedBaseMoves:
    """The tag (and the build trigger) cover the base-image lock digest of the agent's
    base as well as its source, so a lock refresh rebuilds the image and AgentCore
    picks it up. Feature: container-base-image-lock."""

    def test_the_build_pins_every_external_base_from_the_lock(self):
        lock = _base_image_lock().load_lock()
        pins = _build().base_image_pins
        assert pins, "the agent Dockerfile names an external base; it must be pinned"
        for ref, pinned in pins:
            assert pinned.endswith(f"@{lock[ref]}")

    def test_the_tag_is_stable_when_nothing_moved(self):
        assert _build().image_tag == _build().image_tag

    def test_the_tag_changes_when_the_lock_digest_changes(self, monkeypatch: pytest.MonkeyPatch):
        before = _build()
        module = _base_image_lock()
        real = module.load_lock()
        moved = dict.fromkeys(real, "sha256:" + "0" * 64)
        monkeypatch.setattr(module, "load_lock", lambda *a, **k: moved)
        after = _build()
        assert after.source_asset_hash == before.source_asset_hash
        assert after.image_tag != before.image_tag
        assert after.build_hash != before.build_hash
        assert after.image_tag == f"src-{after.build_hash}"
        assert len(after.image_tag) <= 128

    def test_the_trigger_rebuilds_on_the_build_hash(self, template: Template):
        build = _build()
        source_hashes = {
            props.get("SourceHash")
            for props in (r.get("Properties", {}) for r in template.to_json()["Resources"].values())
            if "SourceHash" in props
        }
        assert build.build_hash in source_hashes
        assert build.source_asset_hash not in source_hashes

    def test_the_project_carries_the_pins(self, template: Template):
        pins = " ".join(f"{ref}|{pinned}" for ref, pinned in _build().base_image_pins)
        envs = [
            {
                v["Name"]: v.get("Value")
                for v in p["Properties"]["Environment"].get("EnvironmentVariables", [])
            }
            for p in template.find_resources("AWS::CodeBuild::Project").values()
        ]
        agent = [e for e in envs if "BASE_IMAGE_PINS" in e]
        assert agent, "no CodeBuild project carries BASE_IMAGE_PINS"
        assert any(e["BASE_IMAGE_PINS"] == pins for e in agent)
        assert all(e["BASE_IMAGE_FINAL_REF"].split("@")[1].startswith("sha256:") for e in agent)


def _langgraph_build() -> AgentImageBuild:
    app = App()
    stack = Stack(app, "T", env=Environment(account="123456789012", region="us-east-1"))
    repo = ecr.Repository(
        stack, "Repo", repository_name=f"{PREFIX}-{ENVIRONMENT}-{LANGGRAPH_AGENT_ID}"
    )
    return AgentImageBuild(
        stack,
        "Build",
        AgentImageBuildProps(
            environment=ENVIRONMENT,
            resource_prefix=PREFIX,
            repository=repo,
            agent_id=LANGGRAPH_AGENT_ID,
        ),
    )


@pytest.fixture(scope="module")
def langgraph_template() -> Template:
    previous = os.getcwd()
    os.chdir(_REPO_ROOT)
    try:
        with patch.object(lambda_.Code, "from_asset", side_effect=_absolute_from_asset):
            app = App()
            stack = Stack(
                app, "LangGraph", env=Environment(account="123456789012", region="us-east-1")
            )
            LangGraphRuntime(
                stack,
                "LangGraph",
                LangGraphRuntimeProps(
                    environment=ENVIRONMENT,
                    resource_prefix=PREFIX,
                    api_endpoint="https://api.execute-api.us-east-1.amazonaws.com/v1",
                    runtime_name=f"{PREFIX}_{ENVIRONMENT}_langgraph_specialist",
                ),
            )
            return Template.from_stack(stack)
    finally:
        os.chdir(previous)


class TestTheLangGraphImageRebuildsOnItsBuildHash:
    """The LangGraph specialist's trigger and tag follow the same build hash as the
    interface agent's, so a base-image lock refresh rebuilds it too."""

    def test_the_trigger_rebuilds_on_the_build_hash(self, langgraph_template: Template):
        build = _langgraph_build()
        assert build.build_hash != build.source_asset_hash
        source_hashes = {
            props.get("SourceHash")
            for props in (
                r.get("Properties", {}) for r in langgraph_template.to_json()["Resources"].values()
            )
            if "SourceHash" in props
        }
        assert build.build_hash in source_hashes
        assert build.source_asset_hash not in source_hashes

    def test_the_runtime_runs_the_build_hash_tag(self, langgraph_template: Template):
        build = _langgraph_build()
        assert build.image_tag == f"src-{build.build_hash}"
        runtimes = langgraph_template.find_resources("AWS::BedrockAgentCore::Runtime")
        assert len(runtimes) == 1
        artifact = next(iter(runtimes.values()))["Properties"]["AgentRuntimeArtifact"]
        assert f":{build.image_tag}" in json.dumps(artifact)


# ---------------------------------------------------------------------------
# 2. The agent losing its tools must raise an alarm
# ---------------------------------------------------------------------------


class TestTheGatewayToolsAlarmExists:
    def test_an_alarm_watches_the_tools_unavailable_metric(self, template: Template):
        alarms = [
            resource["Properties"]
            for resource in template.find_resources("AWS::CloudWatch::Alarm").values()
            if resource["Properties"].get("MetricName") == _AGENT_TOOLS_UNAVAILABLE_METRIC
        ]
        assert len(alarms) == 1, "expected exactly one gateway-tools alarm"
        alarm = alarms[0]
        assert alarm["Namespace"] == _AGENT_METRIC_NAMESPACE
        # One datapoint is the signal: the container publishes once per process per
        # reason, so a single occurrence already means every turn that container
        # serves is degraded.
        assert alarm["Threshold"] == 1
        assert alarm["EvaluationPeriods"] == 1
        # The metric only exists while the fault does, so absent data is healthy.
        assert alarm["TreatMissingData"] == "notBreaching"

    def test_the_runtime_may_publish_that_metric(self, template: Template):
        # An alarm on a metric the runtime has no permission to publish is an
        # alarm that can never fire.
        statements = [
            statement
            for resource in template.find_resources("AWS::IAM::Policy").values()
            for statement in resource["Properties"]["PolicyDocument"]["Statement"]
            if "cloudwatch:PutMetricData" in str(statement.get("Action", ""))
        ]
        assert statements, "nothing may publish the agent health metric"
        # Scoped by namespace, since PutMetricData admits no resource ARN.
        assert any(
            _AGENT_METRIC_NAMESPACE in str(statement.get("Condition", ""))
            for statement in statements
        )

    def test_the_metric_strings_match_the_container_source(self):
        """The alarm and the publisher are duplicated across an unimportable seam.

        The container is a Docker build context, not a module on infra's path, so
        the namespace/metric name cannot be imported and are written twice. This
        is the assertion that keeps them equal — otherwise a rename in the
        container leaves this alarm watching a metric nothing emits, which is the
        same silent failure the alarm was added to end.
        """
        source = (_AGENT_SRC / "src" / "tools.py").read_text(encoding="utf-8")

        def literal(name: str) -> str:
            match = re.search(rf'^{name}\s*=\s*"([^"]+)"', source, re.MULTILINE)
            assert match, f"{name} not found in the container's tools.py"
            return match.group(1)

        assert literal("METRIC_NAMESPACE") == _AGENT_METRIC_NAMESPACE
        assert literal("METRIC_NAME") == _AGENT_TOOLS_UNAVAILABLE_METRIC


# ---------------------------------------------------------------------------
# 3. The API Lambda must be able to reach OpenSearch
# ---------------------------------------------------------------------------


def _agents_api_function(template: Template) -> dict:
    functions = [
        resource["Properties"]
        for resource in template.find_resources("AWS::Lambda::Function").values()
        if "agents-api" in str(resource["Properties"].get("FunctionName", ""))
    ]
    assert len(functions) == 1, f"expected one agents-api function, got {len(functions)}"
    return functions[0]


class TestTheApiLambdaCanReachOpenSearch:
    def test_it_is_vpc_attached(self, template: Template):
        # The endpoint it is given is VPC-only, so without a VpcConfig it cannot
        # resolve the host at all — which presented as empty search results after
        # a 10-second timeout, not as an error.
        api = _agents_api_function(template)
        vpc_config = api.get("VpcConfig")
        assert vpc_config, "agents-api has no VpcConfig but is given a vpc-only endpoint"
        assert vpc_config.get("SubnetIds"), "agents-api VpcConfig has no subnets"
        assert vpc_config.get("SecurityGroupIds"), "agents-api VpcConfig has no security group"

    def test_the_endpoint_it_is_given_is_still_the_vpc_one(self, template: Template):
        """Guards the premise, so this pair cannot silently become vacuous.

        If the domain is ever moved to a public endpoint, the VPC attachment stops
        being required and the test above would keep passing for a reason that no
        longer exists. Asserting the premise means that change fails HERE, where
        the reasoning is written down, instead of looking like an unrelated pass.
        """
        api = _agents_api_function(template)
        endpoint = str(api["Environment"]["Variables"].get("OPENSEARCH_ENDPOINT", ""))
        assert endpoint, "agents-api has no OPENSEARCH_ENDPOINT"
        assert "vpc-" in endpoint or "Ref" in endpoint or "Fn::" in endpoint

    def test_the_agentcore_runtimes_stay_on_public_networking(self, template: Template):
        """VPC-attaching the Lambda must not move the runtimes' egress path.

        `vpc` (runtimes) and `lambda_vpc` (functions) are separate props precisely
        so this fix stayed a search fix. Conflating them would reroute the agent's
        Bedrock and Gateway traffic as a side effect of making search work.
        """
        runtimes = template.find_resources("AWS::BedrockAgentCore::Runtime")
        assert runtimes, "expected the interface and workflow runtimes"
        for resource in runtimes.values():
            network = resource["Properties"].get("NetworkConfiguration", {})
            assert network.get("NetworkMode") == "PUBLIC", (
                "a runtime moved off public networking — check that the stack "
                "passes lambda_vpc rather than vpc"
            )


# ---------------------------------------------------------------------------
# 4. Reaching OpenSearch is not the same as being ALLOWED to query it
# ---------------------------------------------------------------------------


def _function_named(template: Template, needle: str) -> dict:
    functions = [
        resource["Properties"]
        for resource in template.find_resources("AWS::Lambda::Function").values()
        if needle in str(resource["Properties"].get("FunctionName", ""))
    ]
    assert len(functions) == 1, f"expected one {needle} function, got {len(functions)}"
    return functions[0]


class TestTheApiLambdaIsAuthorizedByOpenSearch:
    """The other half of the reachability fix above, and it outlived it.

    Once the Lambda was VPC-attached it could finally open a connection — and then
    got ``403 AuthorizationException`` on every query, because the domain runs
    fine-grained access control and authorizes on the *backend role* in its own
    ``rolesmapping``. Only the FGAC category role is mapped there, and the API
    Lambda was running as a factory-minted role that OpenSearch had never heard
    of.

    It hid for the same reason the VPC bug did: ``search_agents`` swallows the
    exception and returns ``[]``, and ``AgentsService.list_agents`` then falls back
    to a DynamoDB scan. The list still populated, so the only visible loss was
    OpenSearch ranking and ``search_after`` pagination — indistinguishable from
    "search is a bit poor". Meanwhile indexing was fine, because the index worker
    already ran as the category role, and that asymmetry is what made it look like
    a query bug rather than an authorization one.
    """

    def test_it_runs_as_the_same_role_the_indexer_uses(self, template: Template):
        # The indexer's role IS the FGAC category role (it is mapped, and its
        # writes land), so equality with it is the assertion that matters. Naming
        # the role by ARN would just restate the SSM lookup.
        api = _agents_api_function(template)
        indexer = _function_named(template, "agents-index")
        assert api.get("Role"), "agents-api has no Role"
        assert api["Role"] == indexer["Role"], (
            "agents-api is not running as the FGAC category role the indexer uses, "
            "so OpenSearch will 403 every /agents search while indexing keeps working"
        )

    def test_it_is_not_given_its_own_factory_minted_role(self, template: Template):
        """Guards the premise: a dedicated role would mean the fix was undone.

        If ``execution_role`` is ever dropped from ``_create_api_lambda`` the
        factory mints a fresh role, the equality above breaks, and this names why.
        """
        own_roles = [
            logical_id
            for logical_id in template.find_resources("AWS::IAM::Role")
            if "AgentsApiFn" in logical_id
        ]
        assert not own_roles, (
            f"agents-api was given its own IAM role ({own_roles}) — an unmapped role "
            "cannot pass OpenSearch FGAC"
        )


# ---------------------------------------------------------------------------
# 5. A geo-scoped model id must be able to serve the deployment region
# ---------------------------------------------------------------------------


class TestTheModelIdMustServeTheDeploymentRegion:
    """``us.anthropic.claude-sonnet-4-6`` in eu-west-1 killed every agent turn.

    The default model id is a US-geo cross-region inference profile. It does not
    exist outside the US geo and does not fall back, so Bedrock rejects it with
    ``ValidationException: The provided model identifier is invalid`` — and the
    deployment that hit this was in eu-west-1 with no config override.

    Cheap to assert as a pure rule, so it is asserted exhaustively here rather
    than through a synth per region.
    """

    def test_a_us_profile_in_an_eu_region_is_rejected(self):
        error = interface_agent_model_region_error("us.anthropic.claude-sonnet-4-6", "eu-west-1")
        assert error, "the exact production misconfiguration must be caught"
        # The message has to name the fix, not just the fault: this failure is
        # otherwise invisible (zero tokens, no model named in any traceback).
        assert "eu.anthropic.claude-sonnet-4-6" in error
        assert "agents.interface_agent_model_id" in error

    @pytest.mark.parametrize(
        ("model_id", "region"),
        [
            ("us.anthropic.claude-sonnet-4-6", "us-east-1"),
            ("eu.anthropic.claude-sonnet-4-6", "eu-west-1"),
            ("apac.anthropic.claude-sonnet-4-6", "ap-southeast-2"),
            ("au.anthropic.claude-sonnet-4-6", "ap-southeast-2"),
            ("ca.anthropic.claude-sonnet-4-6", "ca-central-1"),
        ],
    )
    def test_a_matching_geo_is_allowed(self, model_id: str, region: str):
        assert interface_agent_model_region_error(model_id, region) is None

    @pytest.mark.parametrize(
        ("model_id", "region", "why"),
        [
            ("global.anthropic.claude-sonnet-4-6", "eu-west-1", "global routes worldwide"),
            ("anthropic.claude-sonnet-4-6", "eu-west-1", "bare id has no geo scope"),
            ("weird.anthropic.model", "eu-west-1", "unrecognised prefix is not guessed at"),
            ("us.anthropic.claude-sonnet-4-6", "", "no region to check against"),
            ("", "eu-west-1", "no model to check"),
        ],
    )
    def test_what_is_deliberately_not_policed(self, model_id: str, region: str, why: str):
        """A false synth failure is worse than a missed check, so these pass."""
        assert interface_agent_model_region_error(model_id, region) is None, why

    @pytest.mark.parametrize(
        "model_id", ["us.anthropic.claude-sonnet-5", "us.anthropic.claude-opus-5-5"]
    )
    def test_the_profile_table_serves_us_from_canada(self, model_id: str):
        """The resolver picks us. in ca-central-1 for a model with no ca. profile."""
        assert interface_agent_model_region_error(model_id, "ca-central-1") is None

    def test_the_profile_table_refuses_a_geography_the_model_lacks_in_the_region(self):
        error = interface_agent_model_region_error("us.anthropic.claude-sonnet-5-5", "eu-west-1")
        assert error and "'eu.anthropic.claude-sonnet-5-5'" in error

    def test_australia_is_not_all_of_ap(self):
        """``au.`` is Sydney + Melbourne, so a broad ``ap-`` match would be wrong."""
        assert interface_agent_model_region_error(
            "au.anthropic.claude-sonnet-4-6", "ap-southeast-1"
        )


def _synth_agents(region: str, **props) -> Template:
    """The agents stack synthesized in ``region`` with extra stack props."""
    previous = os.getcwd()
    os.chdir(_REPO_ROOT)
    try:
        with patch.object(lambda_.Code, "from_asset", side_effect=_absolute_from_asset):
            app = App()
            env = Environment(account="123456789012", region=region)
            CoreStack(
                app,
                f"Core-{ENVIRONMENT}",
                props=CoreStackProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
                env=env,
            )
            stack = AgentsServiceStack(
                app,
                f"Agents-{ENVIRONMENT}",
                props=AgentsServiceStackProps(
                    environment=ENVIRONMENT,
                    resource_prefix=PREFIX,
                    event_bus_name=f"{PREFIX}-{ENVIRONMENT}-events",
                    cost_fact_ttl_days=7,
                    **props,
                ),
                env=env,
            )
            return Template.from_stack(stack)
    finally:
        os.chdir(previous)


def _bedrock_model_ids(template: Template) -> set[str]:
    """Every BEDROCK_MODEL_ID value in the template (both agent runtimes)."""
    found: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "BEDROCK_MODEL_ID" and isinstance(value, str):
                    found.add(value)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(template.to_json())
    return found


def test_the_default_model_in_us_east_1_is_the_us_sonnet_5_5_profile(template: Template):
    assert _bedrock_model_ids(template) == {"us.anthropic.claude-sonnet-5-5"}


def test_the_bare_default_resolves_to_the_eu_profile_in_eu_west_1():
    """The incident's shape (eu-west-1, no override) now synthesizes, with eu."""
    assert _bedrock_model_ids(_synth_agents("eu-west-1")) == {"eu.anthropic.claude-sonnet-5-5"}


def test_an_explicit_us_pin_in_eu_west_1_still_fails_synth():
    """A prefixed id is a pin, so the region guard still refuses it before deploy."""
    with pytest.raises(ValueError, match="does not exist in eu-west-1"):
        _synth_agents("eu-west-1", interface_agent_model_id="us.anthropic.claude-sonnet-5-5")


def test_global_geography_serves_sonnet_5_5_in_tokyo():
    """Sonnet 5.5 has no jp. profile; global. is used only when the deployer opts in."""
    with pytest.raises(ValueError, match="bedrock_geography: global"):
        _synth_agents("ap-northeast-1")
    assert _bedrock_model_ids(_synth_agents("ap-northeast-1", bedrock_geography="global")) == {
        "global.anthropic.claude-sonnet-5-5"
    }


def test_the_default_claude_model_name_selects_the_model():
    assert _bedrock_model_ids(_synth_agents("eu-west-1", default_claude_model="haiku")) == {
        "eu.anthropic.claude-haiku-5-5"
    }


@pytest.mark.parametrize(
    ("region", "name", "expected"),
    [
        ("ca-central-1", "sonnet-5", "us.anthropic.claude-sonnet-5"),
        ("ca-central-1", "opus-5.5", "us.anthropic.claude-opus-5-5"),
        ("ap-northeast-1", "haiku", "jp.anthropic.claude-haiku-5-5"),
    ],
)
def test_the_default_claude_model_synthesizes_where_its_profile_serves(
    region: str, name: str, expected: str
):
    """The Region guard and the seeded default both follow default_claude_model."""
    template = _synth_agents(region, default_claude_model=name)
    assert _bedrock_model_ids(template) == {expected}


class TestThePlatformSeederIsTheOnlySeeder:
    """Exactly one ``Custom::AgentFabricSeed`` and no old seeder."""

    def test_one_agent_fabric_seed(self, template: Template) -> None:
        seeds = template.find_resources("Custom::AgentFabricSeed")
        assert len(seeds) == 1
        props = next(iter(seeds.values()))["Properties"]
        assert {"ResourcePrefix", "Environment", "SeedDigest", "SeedBundleS3Uri"} <= set(props)
        assert re.fullmatch(r"[0-9a-f]{64}", props["SeedDigest"])

    def test_no_interface_agent_seeder(self, template: Template) -> None:
        resources = template.to_json()["Resources"]
        assert not [k for k in resources if "SeedInterfaceAgent" in k]

    def test_the_seeder_role_is_scoped(self, template: Template) -> None:
        policies = template.find_resources("AWS::IAM::Policy")
        seeder = [
            s
            for p in policies.values()
            for s in p["Properties"]["PolicyDocument"]["Statement"]
            if s.get("Sid") in {"SeedAgentsTable", "SeedBundleRead", "SeedServiceIdentity"}
        ]
        sids = {s["Sid"] for s in seeder}
        assert {"SeedAgentsTable", "SeedBundleRead"} <= sids
        for s in seeder:
            actions = s["Action"] if isinstance(s["Action"], list) else [s["Action"]]
            assert "dynamodb:DeleteItem" not in actions
            assert "s3:PutObject" not in actions
        identity = [s for s in seeder if s["Sid"] == "SeedServiceIdentity"]
        for s in identity:
            assert s["Condition"]["ForAllValues:StringEquals"]["dynamodb:LeadingKeys"] == [
                "SERVICE#agents-runtime"
            ]


def _token_size(value: dict, parameters: dict) -> int:
    """What a CloudFormation token may resolve to, at most.

    An SSM value or a join is unknown at synth: 256 bytes, more than any this stack
    resolves. A single ``Ref`` or ``Fn::GetAtt`` of a resource in the stack is a name,
    an ARN or a queue URL: 128 bytes (the largest deployed on dev is 117, measured
    2026-11-11 on the agents API function, whose deployed environment is 1,803 bytes).
    """
    if "Ref" in value and value["Ref"] in parameters:
        return 256
    if "Ref" in value or "Fn::GetAtt" in value:
        return 128
    return 256


def _env_size(env: dict, parameters: dict | None = None) -> int:
    """Lambda's measure: keys plus values, a token charged by :func:`_token_size`."""
    parameters = parameters or {}
    return sum(
        len(k) + (len(v) if isinstance(v, str) else _token_size(v, parameters))
        for k, v in env.items()
    )


def test_every_lambda_environment_fits_the_4kb_limit(template: Template):
    """Lambda rejects a function whose environment variables exceed 4 KB together, at
    deploy time only: the interceptor's annotation map grew past it when tool titles
    were added, and the stack rolled back (the long form measured 4,137 bytes)."""
    parameters = template.to_json().get("Parameters") or {}
    for logical_id, fn in template.find_resources("AWS::Lambda::Function").items():
        env = ((fn.get("Properties") or {}).get("Environment") or {}).get("Variables") or {}
        # 128 bytes of headroom below the limit for the next tool or two. This
        # estimate charges every token at its worst case (the agents API function
        # measures 3,903 here but 1,803 deployed). It was 256 until the factory's
        # two X-Ray capture defaults (~110 bytes on every function) were added.
        size = _env_size(env, parameters)
        assert size <= 4096 - 128, (logical_id, size)
