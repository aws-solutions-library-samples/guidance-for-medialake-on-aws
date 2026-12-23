"""Unit tests for ConnectorBuildProjectConstruct.

Tests CodeBuild project configuration, environment variables, and IAM permissions.

"""

from types import SimpleNamespace

import boto3
import pytest
from aws_cdk import App, RemovalPolicy, Stack, assertions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_s3 as s3
from botocore.exceptions import ClientError

from constructs.domain.connector_build_project import (
    ConnectorBuildProjectConstruct,
    ConnectorBuildProjectProps,
    _get_connector_buildspec,
)


def _catalog_publisher_script() -> str:
    commands = _get_connector_buildspec()["phases"]["post_build"]["commands"]
    command = next(item for item in commands if "<< 'PYEOF'" in item)
    return command.split("<< 'PYEOF'\n", 1)[1].rsplit("\nPYEOF", 1)[0]


class _ExistingCatalogTable:
    def __init__(self, existing: dict[str, str]) -> None:
        self.existing = existing
        self.put_calls: list[dict] = []

    def put_item(self, **kwargs) -> None:
        self.put_calls.append(kwargs)
        # Only a CONDITIONAL put can fail its condition. This used to raise unconditionally,
        # which was harmless while the only put was the conditional one — and became wrong the
        # moment the conflict path started doing an unconditional replacement, because the fake
        # then failed a call DynamoDB would have accepted.
        if "ConditionExpression" not in kwargs:
            return
        raise ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException", "Message": "exists"}},
            "PutItem",
        )

    def get_item(self, **_kwargs) -> dict:
        return {"Item": self.existing}


def _run_catalog_publisher(
    monkeypatch: pytest.MonkeyPatch,
    existing: dict[str, str],
) -> _ExistingCatalogTable:
    table = _ExistingCatalogTable(existing)
    monkeypatch.setattr(
        boto3,
        "resource",
        lambda service: (
            SimpleNamespace(Table=lambda _name: table) if service == "dynamodb" else None
        ),
    )
    env = {
        "VERSION_TABLE": "versions",
        "CONNECTOR_TYPE": "s3",
        "VERSION": "3.1.0",
        "BUILD_DATE": "2026-08-21T00:00:00Z",
        "ARTIFACT_BUCKET": "artifacts",
        "S3_HASH": "artifact-hash",
        "SOURCE_HASH": "current-source-hash",
        "BREAKING": "true",
        "TEMPLATE_CONTENT": '{"Resources": {"Worker": {}}}',
        "RELEASE_CONTENT": '{"api_version": "medialake.release/v1", "released_at": "2026-09-06", "change_kind": "fix", "notes": "n"}',
    }
    with monkeypatch.context() as context:
        for key, value in env.items():
            context.setenv(key, value)
        exec(compile(_catalog_publisher_script(), "<catalog-publisher>", "exec"), {})
    return table


@pytest.fixture
def app():
    """Create CDK app for testing."""
    return App()


@pytest.fixture
def stack(app):
    """Create CDK stack for testing."""
    return Stack(app, "TestStack")


@pytest.fixture
def artifact_bucket(stack):
    """Create S3 bucket for testing."""
    return s3.Bucket(
        stack,
        "ArtifactBucket",
        removal_policy=RemovalPolicy.DESTROY,
    )


@pytest.fixture
def version_table(stack):
    """Create DynamoDB table for testing."""
    return dynamodb.Table(
        stack,
        "VersionTable",
        partition_key=dynamodb.Attribute(name="PK", type=dynamodb.AttributeType.STRING),
        sort_key=dynamodb.Attribute(name="SK", type=dynamodb.AttributeType.STRING),
        removal_policy=RemovalPolicy.DESTROY,
    )


@pytest.fixture
def build_project(stack, artifact_bucket, version_table):
    """Create ConnectorBuildProjectConstruct for testing."""
    props = ConnectorBuildProjectProps(
        connector_type="s3",
        environment="dev",
        resource_prefix="ml2",
        artifact_bucket=artifact_bucket,
        version_table=version_table,
    )
    return ConnectorBuildProjectConstruct(stack, "S3BuildProject", props)


class TestCodeBuildProjectConfiguration:
    """Tests for CodeBuild project configuration."""

    def test_build_tests_can_import_the_shared_utilities_layer_source(self):
        commands = _get_connector_buildspec()["phases"]["build"]["commands"]
        test_command = next(command for command in commands if "python3 -m pytest" in command)

        assert "$CODEBUILD_SRC_DIR/layers/shared-utilities/python" in test_command
        assert "CONNECTOR_DIR" in test_command

    def test_build_recreates_the_package_before_installing_dependencies(self):
        commands = _get_connector_buildspec()["phases"]["build"]["commands"]

        assert "rm -rf package test-deps handler.zip && mkdir -p package" in commands

    def test_test_only_dependencies_never_enter_the_runtime_package(self):
        """Test deps in package/ ship in handler.zip and can blow the Lambda size limit.

        Test-only installs (pytest, tests/requirements.txt, the shared-utilities
        layer's runtime deps) target test-deps/, which is outside the zipped
        package/ directory but on the PYTHONPATH for the in-build test run.
        """
        commands = _get_connector_buildspec()["phases"]["build"]["commands"]
        joined = "\n".join(commands)

        assert "pip install pytest -t test-deps/" in joined
        assert "pip install -r tests/requirements.txt -t test-deps/" in joined
        assert "layers/shared-utilities/pyproject.toml" in joined
        assert "pip install -r test-deps/.layer-requirements.txt -t test-deps/" in joined
        assert "pip install pytest -t package/" not in joined
        assert "pip install -r tests/requirements.txt -t package/" not in joined
        test_command = next(command for command in commands if "python3 -m pytest" in command)
        assert "$CONNECTOR_DIR/test-deps" in test_command
        # The runtime dependencies a version bundles stay importable by its tests.
        assert "$CONNECTOR_DIR/package" in test_command

    def test_catalog_metadata_is_exported_to_the_python_publisher(self):
        buildspec = _get_connector_buildspec()
        commands = [
            command
            for phase in buildspec["phases"].values()
            for command in phase.get("commands", [])
        ]
        joined = "\n".join(commands)

        for variable in (
            "BUILD_DATE",
            "S3_HASH",
            "TEMPLATE_CONTENT",
            "BREAKING",
            "RELEASE_CONTENT",
        ):
            assert f"export {variable}" in joined

        assert "template_content = os.environ['TEMPLATE_CONTENT']" in joined
        assert "template.yaml must contain a non-empty object" in joined
        assert "source_hash = os.environ.get('SOURCE_HASH', '')" in joined
        assert "'source_hash': source_hash" in joined
        assert "ConsistentRead=True" in joined
        assert "ConditionExpression='attribute_not_exists(PK)" in joined
        assert "existing_source_hash == source_hash" in joined
        assert "legacy immutable entry; retained without replacement" in joined
        assert "retry accepted" in joined
        # The refusal is gone; the loud overwrite that replaced it is what must be present.
        assert "different source content" not in joined, (
            "the conflicting-source REFUSAL is back. It fails the connector's CodeBuild, which "
            "fails ConnectorBuildStack, which abandons every sibling stack in the deploy."
        )
        assert "REPLACING it" in joined
        assert "/$S3_HASH/handler.zip" in joined

    def test_the_customer_template_is_published_beside_the_package_before_the_catalog_write(self):
        commands = _get_connector_buildspec()["phases"]["post_build"]["commands"]
        publish = next(c for c in commands if "customer/template.json" in c and "aws s3 cp" in c)

        assert (
            'CUSTOMER_KEY="connectors/$CONNECTOR_TYPE/$VERSION/$S3_HASH/customer/template.json"'
            in publish
        )
        assert "--content-type application/json" in publish
        assert commands.index(publish) < next(
            i for i, c in enumerate(commands) if "<< 'PYEOF'" in c
        )
        # The worker package key it sits beside.
        assert any("/$S3_HASH/handler.zip" in c for c in commands)

    @staticmethod
    def _run_publish(tmp_path, content: bytes | None):
        """Run the publish command in a directory with a stub ``aws`` that logs its arguments."""
        import os
        import subprocess

        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        log = tmp_path / "aws.log"
        stub = bin_dir / "aws"
        stub.write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
        stub.chmod(0o755)
        work = tmp_path / "work"
        work.mkdir()
        if content is not None:
            (work / "customer").mkdir()
            (work / "customer" / "template.json").write_bytes(content)
        commands = _get_connector_buildspec()["phases"]["post_build"]["commands"]
        publish = next(c for c in commands if "customer/template.json" in c and "aws s3 cp" in c)
        env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "ARTIFACT_BUCKET": "bucket",
            "CONNECTOR_TYPE": "kind",
            "VERSION": "1.0.0",
            "S3_HASH": "abc",
        }
        done = subprocess.run(
            ["bash", "-c", publish], cwd=work, env=env, capture_output=True, text=True
        )
        calls = log.read_text().splitlines() if log.exists() else []
        return done.returncode, calls

    def test_a_published_customer_template_is_uploaded_under_the_fixed_key(self, tmp_path):
        status, calls = self._run_publish(
            tmp_path, b'{"parameters": {"a": {"type": "string"}}, "resources": []}'
        )

        assert status == 0
        assert calls == [
            "s3 cp customer/template.json "
            "s3://bucket/connectors/kind/1.0.0/abc/customer/template.json "
            "--content-type application/json"
        ]

    def test_a_version_without_a_customer_template_uploads_nothing(self, tmp_path):
        status, calls = self._run_publish(tmp_path, None)

        assert status == 0
        assert calls == []

    @pytest.mark.parametrize(
        "content",
        [
            b"parameters: {}",
            b"[1, 2]",
            b'{"resources": []}',
            b'{"parameters": []}',
            b'{"parameters": {}, "pad": "' + b"a" * (256 * 1024) + b'"}',
        ],
        ids=["not-json", "not-an-object", "no-parameters", "parameters-not-an-object", "too-big"],
    )
    def test_a_customer_template_that_fails_the_check_fails_the_build_and_uploads_nothing(
        self, tmp_path, content
    ):
        status, calls = self._run_publish(tmp_path, content)

        assert status != 0
        assert calls == []

    def test_a_customer_template_of_exactly_the_cap_is_uploaded(self, tmp_path):
        head = b'{"parameters": {}, "pad": "'
        tail = b'"}'
        content = head + b"a" * (256 * 1024 - len(head) - len(tail)) + tail
        assert len(content) == 256 * 1024

        status, calls = self._run_publish(tmp_path, content)

        assert status == 0
        assert len(calls) == 1

    def test_catalog_publisher_retains_a_legacy_immutable_entry(self, monkeypatch):
        table = _run_catalog_publisher(
            monkeypatch,
            {"PK": "VERSION", "SK": "s3#3.1.0"},
        )

        assert len(table.put_calls) == 1

    def test_catalog_publisher_accepts_an_idempotent_source_retry(self, monkeypatch):
        table = _run_catalog_publisher(
            monkeypatch,
            {
                "PK": "VERSION",
                "SK": "s3#3.1.0",
                "source_hash": "current-source-hash",
            },
        )

        assert len(table.put_calls) == 1

    def test_catalog_publisher_replaces_conflicting_source_content_loudly(
        self, monkeypatch, capsys
    ):
        """**This used to REFUSE, and the refusal was removed.**

        The old behaviour raised when a version already existed with a different `source_hash`,
        protecting a published version from replacement by different content under the same
        number. Sound in principle, hostile in practice: `SOURCE_HASH` is the CDK asset hash of
        the whole connector source, so any edit inside the asset's scope shifts it — including
        changes to shared code the connector bundles. A connector whose version was not bumped
        therefore failed its CodeBuild, which failed `ConnectorBuildStack`, and CDK abandons
        sibling stacks on failure. Observed on a dev environment: TAMS 1.0.0 built, passed its 70 tests,
        rolled the stack back here, and the deploy never reached `SchemaServiceStack`.

        What replaces it is an unconditional overwrite that PRINTS both hashes, so the fact is
        still discoverable in the build log rather than silently lost — it is simply no longer a
        deploy-stopping error. Immutability, if wanted, belongs at RELEASE time where refusing is
        cheap, not at deploy time where the only outcome is a broken environment.
        """
        table = _run_catalog_publisher(
            monkeypatch,
            {
                "PK": "VERSION",
                "SK": "s3#3.1.0",
                "source_hash": "different-source-hash",
            },
        )

        # The conditional put, then the unconditional replacement.
        assert len(table.put_calls) == 2, (
            "the conflicting version was not replaced; a redeploy of an unbumped connector "
            "still fails its stack"
        )
        printed = capsys.readouterr().out
        assert "REPLACING it" in printed
        for hashed in ("different-source-hash", "current-source-hash"):
            assert hashed in printed, (
                f"the log does not name {hashed}; the overwrite has to stay discoverable or the "
                "content change is silent"
            )

    def test_project_has_a_default_source_hash_for_manual_retries(self, stack, build_project):
        """The default source remains retry-identifiable without a CR override."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": {
                    "EnvironmentVariables": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Name": "SOURCE_HASH",
                                    "Type": "PLAINTEXT",
                                }
                            )
                        ]
                    )
                }
            },
        )

    def test_project_uses_lambda_compute(self, stack, build_project):
        """CodeBuild project uses Lambda compute type."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": {
                    "ComputeType": "BUILD_LAMBDA_1GB",
                },
            },
        )

    def test_project_has_connector_type_env_var(self, stack, build_project):
        """CodeBuild project has CONNECTOR_TYPE environment variable."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": {
                    "EnvironmentVariables": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Name": "CONNECTOR_TYPE",
                                    "Value": "s3",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_project_has_artifact_bucket_env_var(self, stack, build_project):
        """CodeBuild project has ARTIFACT_BUCKET environment variable."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": {
                    "EnvironmentVariables": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Name": "ARTIFACT_BUCKET",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_project_has_version_table_env_var(self, stack, build_project):
        """CodeBuild project has VERSION_TABLE environment variable."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": {
                    "EnvironmentVariables": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Name": "VERSION_TABLE",
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_project_has_environment_env_var(self, stack, build_project):
        """CodeBuild project has ENVIRONMENT environment variable."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::CodeBuild::Project",
            {
                "Environment": {
                    "EnvironmentVariables": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Name": "ENVIRONMENT",
                                    "Value": "dev",
                                }
                            ),
                        ]
                    ),
                },
            },
        )


class TestIAMPermissions:
    """Tests for IAM permissions."""

    def test_project_has_s3_permissions(self, stack, build_project):
        """CodeBuild project has S3 permissions for artifact bucket."""
        template = assertions.Template.from_stack(stack)
        # Check that IAM policy exists with S3 actions
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": assertions.Match.array_with(
                                        [
                                            "s3:GetObject*",
                                        ]
                                    ),
                                }
                            ),
                        ]
                    ),
                },
            },
        )

    def test_project_has_dynamodb_permissions(self, stack, build_project):
        """CodeBuild project has DynamoDB permissions for version table."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": assertions.Match.array_with(
                        [
                            assertions.Match.object_like(
                                {
                                    "Action": assertions.Match.array_with(
                                        [
                                            "dynamodb:PutItem",
                                        ]
                                    ),
                                }
                            ),
                        ]
                    ),
                },
            },
        )


class TestConstructProperties:
    """Tests for construct properties."""

    def test_project_property(self, build_project):
        """project property returns CodeBuild project."""
        assert build_project.project is not None

    def test_project_name_property(self, build_project):
        """project_name property returns project name."""
        assert build_project.project_name is not None

    def test_connector_type_property(self, build_project):
        """connector_type property returns connector type."""
        assert build_project.connector_type == "s3"


class TestConnectorTypeValidation:
    """Tests for connector type validation."""

    def test_invalid_connector_type_raises_error(self, stack, artifact_bucket, version_table):
        """Invalid connector type raises ValueError."""
        props = ConnectorBuildProjectProps(
            connector_type="invalid",
            environment="dev",
            resource_prefix="ml2",
            artifact_bucket=artifact_bucket,
            version_table=version_table,
        )
        with pytest.raises(ValueError, match="Invalid connector_type"):
            ConnectorBuildProjectConstruct(stack, "InvalidProject", props)

    def test_valid_connector_types(self, stack, artifact_bucket, version_table):
        """Valid connector types are accepted."""
        for connector_type in ["s3"]:
            props = ConnectorBuildProjectProps(
                connector_type=connector_type,
                environment="dev",
                resource_prefix="ml2",
                artifact_bucket=artifact_bucket,
                version_table=version_table,
            )
            construct = ConnectorBuildProjectConstruct(
                stack, f"{connector_type.title().replace('-', '')}Project", props
            )
            assert construct.connector_type == connector_type
