"""Unit tests for ConnectorBuildStack.

Tests stack assembly, construct creation, and CloudFormation outputs.

"""

import json
import re
from pathlib import Path

import pytest
from aws_cdk import App, Environment, FileSystem, RemovalPolicy, assertions

from stacks.connector_build_stack import ConnectorBuildStack, ConnectorBuildStackProps


@pytest.fixture
def app():
    """Create CDK app for testing."""
    return App()


@pytest.fixture
def env():
    """Create CDK environment for testing."""
    return Environment(account="123456789012", region="us-east-1")


@pytest.fixture
def stack(app, env):
    """Create ConnectorBuildStack for testing."""
    props = ConnectorBuildStackProps(
        environment="dev",
        resource_prefix="ml2",
        removal_policy=RemovalPolicy.DESTROY,
        trigger_builds=False,
    )
    return ConnectorBuildStack(app, "TestConnectorBuildStack", props=props, env=env)


@pytest.fixture
def stack_with_triggers(app, env):
    """Create ConnectorBuildStack with build triggers for testing."""
    props = ConnectorBuildStackProps(
        environment="dev",
        resource_prefix="ml2",
        removal_policy=RemovalPolicy.DESTROY,
        trigger_builds=True,
        connector_versions={
            "s3": ["1.0.0"],
        },
    )
    return ConnectorBuildStack(app, "TestConnectorBuildStackTriggers", props=props, env=env)


_CONNECTOR_HASH_EXCLUDE = [
    "**/__pycache__/**",
    "**/*.pyc",
    "**/.pytest_cache/**",
    "**/.ruff_cache/**",
]


def _staged_sources(app, stack) -> dict[str, tuple[Path, dict]]:
    """Each build trigger's staged source directory (the archive input), by type."""
    assembly = app.synth()
    output = Path(assembly.directory).resolve()
    manifest = json.loads((output / "manifest.json").read_text())
    template_path = manifest["artifacts"][stack.artifact_id]["properties"]["templateFile"]
    template = json.loads((output / template_path).read_text())
    assets = {}
    for artifact in manifest["artifacts"].values():
        if artifact["type"] == "cdk:asset-manifest":
            assets.update(
                json.loads((output / artifact["properties"]["file"]).read_text())["files"]
            )
    sources = {}
    for resource in template["Resources"].values():
        properties = resource.get("Properties", {})
        if "ConnectorType" not in properties:
            continue
        # ``SourceLocation`` = "<asset bucket>/<asset hash>.zip" (the bucket is a token).
        key = re.search(r"([0-9a-f]{64})\.zip", json.dumps(properties["SourceLocation"]))
        assert key, properties["SourceLocation"]
        source = assets[key.group(1)]["source"]
        assert source["packaging"] == "zip"
        staged = (output / source["path"]).resolve()
        staged.relative_to(output)  # the staged archive input, never the repository
        assert staged.is_dir()
        sources[properties["ConnectorType"]] = (staged, properties)
    return sources


@pytest.fixture
def staged_connector_sources(app, env):
    props = ConnectorBuildStackProps(
        environment="dev",
        resource_prefix="ml2",
        removal_policy=RemovalPolicy.DESTROY,
        trigger_builds=True,
        connector_versions={"s3": ["1.0.0"], "tams": ["1.0.0"]},
    )
    stack = ConnectorBuildStack(app, "TestStagedConnectorSources", props=props, env=env)
    sources = _staged_sources(app, stack)
    assert set(sources) == {"s3", "tams"}
    return sources


class TestStagedSourceAssets:
    def test_tams_staged_source_carries_its_version_and_the_shared_utilities_source(
        self, staged_connector_sources
    ):
        """The TAMS worker imports ``shared_utilities.tams`` (the shared LAYER at
        runtime), so its CodeBuild tests need that source staged beside the version —
        and nothing else from the repository."""
        staged, trigger = staged_connector_sources["tams"]
        repo = Path(__file__).resolve().parents[3]
        assert trigger["Version"] == "1.0.0"
        for relative in (
            "extensions/connectors/tams/1.0.0/template.yaml",
            "extensions/connectors/tams/1.0.0/tests/test_handler.py",
            "extensions/connectors/tams/1.0.0/tests/requirements.txt",
            "layers/shared-utilities/pyproject.toml",
            "layers/shared-utilities/python/shared_utilities/tams/__init__.py",
            "layers/shared-utilities/python/shared_utilities/service_signing.py",
        ):
            assert (staged / relative).read_bytes() == (repo / relative).read_bytes()
        for relative in (
            "backend",
            "contracts",
            "infra",
            "frontend",
            "extensions/connectors/s3",
            "layers/shared-utilities/tests",
        ):
            assert (repo / relative).exists()
            assert not (staged / relative).exists(), relative
        assert not list(staged.rglob("*.pyc"))
        assert not list(staged.rglob("__pycache__"))
        assert not list(staged.rglob("package"))
        assert not list(staged.rglob("test-deps"))
        assert not list(staged.rglob("handler.zip"))

    def test_published_hash_is_the_version_directory_only(self, staged_connector_sources):
        """Unrelated shared-utilities edits cannot change a connector's version identity.

        The build identity is the version directory's fingerprint plus the buildspec's
        hash (so a packaging change rebuilds every version); nothing else."""
        from constructs.domain.connector_build_project import connector_buildspec_hash

        repo = Path(__file__).resolve().parents[3]
        for connector_type, version in (("tams", "1.0.0"), ("s3", "1.0.0")):
            _staged, trigger = staged_connector_sources[connector_type]
            fingerprint = FileSystem.fingerprint(
                str(repo / "extensions/connectors" / connector_type / version),
                exclude=_CONNECTOR_HASH_EXCLUDE,
            )
            assert trigger["SourceHash"] == f"{fingerprint}-{connector_buildspec_hash()}"

    def test_s3_source_stays_version_local(self, staged_connector_sources):
        """A version whose template does not ask for shared utilities builds from its directory."""
        staged, _trigger = staged_connector_sources["s3"]
        assert (staged / "template.yaml").is_file()
        assert (staged / "src").is_dir()
        assert not (staged / "layers").exists()
        assert not (staged / "extensions").exists()

    def test_source_asset_excludes_local_build_outputs(self):
        """A local package must never contaminate the Lambda-compatible CodeBuild output."""
        stack_src = (
            Path(__file__).resolve().parents[2] / "stacks" / "connector_build_stack.py"
        ).read_text()
        assert '"**/package/"' in stack_src
        assert '"**/handler.zip"' in stack_src


class TestStackResources:
    """Tests for stack resource creation."""

    def test_creates_no_s3_bucket(self, stack):
        """Packages go under connectors/ in the shared `artifacts` bucket (CoreStack)."""
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::S3::Bucket", 0)

    def test_creates_dynamodb_table(self, stack):
        """Stack creates DynamoDB table for version catalog."""
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 1)

    def test_creates_codebuild_projects_for_all_types(self, stack):
        """Stack creates CodeBuild projects for all connector types."""
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::CodeBuild::Project", 5)

    def test_creates_ssm_parameters(self, stack):
        """Stack creates SSM parameters for cross-stack references."""
        template = assertions.Template.from_stack(stack)
        # 2 version-table params + 3 from DynamoDBTable (table-name, table-arn, gsi-names)
        template.resource_count_is("AWS::SSM::Parameter", 5)


class TestCloudFormationOutputs:
    """Tests for CloudFormation outputs."""

    def test_outputs_artifact_bucket_name(self, stack):
        """Stack outputs artifact bucket name."""
        template = assertions.Template.from_stack(stack)
        template.has_output(
            "ArtifactBucketName",
            {
                "Description": "Connector artifact bucket name",
            },
        )

    def test_outputs_version_table_name(self, stack):
        """Stack outputs version table name."""
        template = assertions.Template.from_stack(stack)
        template.has_output(
            "VersionTableName",
            {
                "Description": "Connector version catalog table name",
            },
        )

    def test_outputs_s3_project_name(self, stack):
        """Stack outputs S3 CodeBuild project name."""
        template = assertions.Template.from_stack(stack)
        template.has_output(
            "S3ProjectName",
            {
                "Description": "CodeBuild project for s3 connector",
            },
        )


class TestBuildTriggers:
    """Tests for build trigger creation."""

    def test_no_triggers_when_disabled(self, stack):
        """No custom resources created when triggers disabled."""
        template = assertions.Template.from_stack(stack)
        # Should not have any custom resources for triggers
        template.resource_count_is("Custom::CodeBuildTrigger", 0)

    def test_triggers_created_when_enabled(self, stack_with_triggers):
        """One build trigger CustomResource per (connector_type, version).

        Each connector build trigger is an ``AWS::CloudFormation::CustomResource``
        carrying a ``ConnectorType`` property. This fixture includes one S3 and
        one TAMS version; every configured version builds and registers its own
        artifact, and a type with no configured version builds nothing.
        """
        template = assertions.Template.from_stack(stack_with_triggers)
        template.resource_properties_count_is(
            "AWS::CloudFormation::CustomResource", {"ConnectorType": "s3"}, 1
        )
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            {"ConnectorType": "s3", "Version": "1.0.0"},
        )

    def test_build_trigger_passes_source_hash_to_codebuild(self, stack_with_triggers):
        """Retry identity reaches CodeBuild for immutable catalog publication.

        The shared CodeBuild trigger turns ``EnvironmentVariables`` into StartBuild
        overrides, so each version trigger must carry SOURCE_HASH (and VERSION) there,
        matching its own ``SourceHash``.
        """
        template = assertions.Template.from_stack(stack_with_triggers)
        triggers = [
            r["Properties"]
            for r in template.find_resources("AWS::CloudFormation::CustomResource").values()
            if "Version" in r["Properties"]
        ]
        assert triggers
        for props in triggers:
            env = props["EnvironmentVariables"]
            assert env["SOURCE_HASH"] == props["SourceHash"]
            assert env["VERSION"] == props["Version"]
            assert "SourceLocation" in props

    def test_build_trigger_carries_configured_version(self, app, env):
        """The build trigger CustomResource carries the configured worker version.

        Synth-level guard that ``connector_versions`` flows into the trigger's
        ``Version`` property (so CodeBuild packages the right worker dir). Uses a
        ``trigger_builds=True`` stack with an explicit 1.0.0 mapping.

        This stack also instantiates ConnectorLayerConstruct, which bundles the
        shared layers asset. ``ConnectorLayerConstruct`` resolves that asset
        relative to its own file (repo-root ``layers``), so the synth works
        regardless of the process cwd.
        """
        props = ConnectorBuildStackProps(
            environment="dev",
            resource_prefix="ml2",
            removal_policy=RemovalPolicy.DESTROY,
            trigger_builds=True,
            connector_versions={"s3": ["1.0.0"]},
        )
        stack = ConnectorBuildStack(app, "TestConnectorBuildStackS3V37", props=props, env=env)
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            {"ConnectorType": "s3", "Version": "1.0.0"},
        )

    def test_app_wires_connector_versions_via_discovery(self):
        """infra/app.py builds the most-recent connector versions via discovery + a cap.

        Source-level guard: rather than hardcoding a single version, app.py wires
        ``connector_versions`` from ``_discover_connector_versions(ct, ConnectorBuild.
        MAX_RETAINED_VERSIONS)`` so the last N versions are built as deployable
        rollback targets. Asserting on app.py source keeps this runnable in CI without
        synthesizing the whole app (app.py calls ``app.synth()`` at import time).
        """
        from pathlib import Path

        app_src = (Path(__file__).resolve().parents[2] / "app.py").read_text()
        assert "_discover_connector_versions(" in app_src, (
            "app.py should wire connector_versions via _discover_connector_versions"
        )
        assert "ConnectorBuild.MAX_RETAINED_VERSIONS" in app_src, (
            "app.py should cap discovered versions with ConnectorBuild.MAX_RETAINED_VERSIONS"
        )
        # The old single-version hardcode must be gone.
        assert '"s3": "3.0.0"' not in app_src, (
            "app.py still hardcodes a single s3 version; expected discovery-based list"
        )


class TestStackProperties:
    """Tests for stack properties."""

    def test_versioning_property(self, stack):
        """versioning property returns construct."""
        assert stack.versioning is not None

    def test_build_projects_property(self, stack):
        """build_projects property returns dict of projects."""
        assert len(stack.build_projects) == 5
        assert "s3" in stack.build_projects
        assert "tams" in stack.build_projects
        assert "box" in stack.build_projects
        assert "gcs" in stack.build_projects
        assert "azure-blob" in stack.build_projects

    def test_get_build_project_returns_project(self, stack):
        """get_build_project returns correct project."""
        project = stack.get_build_project("s3")
        assert project is not None
        assert project.connector_type == "s3"

    def test_get_build_project_returns_none_for_invalid(self, stack):
        """get_build_project returns None for invalid type."""
        project = stack.get_build_project("invalid")
        assert project is None


class TestStackValidation:
    """Tests for stack validation."""

    def test_requires_props(self, app, env):
        """Stack requires props to be provided."""
        with pytest.raises(ValueError, match="ConnectorBuildStackProps is required"):
            ConnectorBuildStack(app, "TestStack", props=None, env=env)


def test_every_build_waits_for_its_shared_role_policy(app, env):
    """A connector build started before the shared role's policy carries its project's
    log-group grant cannot write logs, and StartBuild fails (first TAMS deploy)."""
    props = ConnectorBuildStackProps(
        environment="dev",
        resource_prefix="ml2",
        removal_policy=RemovalPolicy.DESTROY,
        trigger_builds=True,
        connector_versions={"s3": ["1.0.0"], "tams": ["1.0.0"]},
    )
    stack = ConnectorBuildStack(app, "TestConnectorBuildRolePolicyOrder", props=props, env=env)
    template = assertions.Template.from_stack(stack).to_json()
    policies = {
        rid
        for rid, r in template["Resources"].items()
        if r["Type"] == "AWS::IAM::Policy" and rid.startswith("SharedCodeBuildRole")
    }
    assert policies, "the shared CodeBuild role has no DefaultPolicy"
    triggers = {
        rid: r
        for rid, r in template["Resources"].items()
        if r["Type"] == "AWS::CloudFormation::CustomResource"
        and r.get("Properties", {}).get("ConnectorType") in ("s3", "tams")
    }
    assert len(triggers) == 2
    for rid, resource in triggers.items():
        depends = set(resource.get("DependsOn", []))
        assert depends & policies, f"{rid} does not wait for the shared role policy"
