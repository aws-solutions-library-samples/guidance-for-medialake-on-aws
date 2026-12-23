"""CDK assertion tests for PipelineNodeBuildStack (instantiation).

Verifies that the stack:

* Instantiates the pipeline-node CodeBuild project (exactly one
  ``AWS::CodeBuild::Project``).
* Instantiates the ``CodeBuildTriggerConstruct`` — at least one
  ``AWS::Lambda::Function`` exists whose ``FunctionName`` ends with
  ``-cb-trigger`` or whose logical ID contains the construct path
  ``PipelineNodeBuildTrigger...Handler...``.
* Looks up the runtime-data bucket name from SSM via
  ``SSMPaths.runtime_data_bucket_name(resource_prefix, environment)``, which
  CDK renders as an ``AWS::SSM::Parameter::Value<String>`` template
  parameter whose ``Default`` is the SSM parameter name.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.pipeline_node_build_stack import (
    PipelineNodeBuildStack,
    PipelineNodeBuildStackProps,
)


@pytest.fixture
def app() -> App:
    return App()


@pytest.fixture
def env() -> Environment:
    return Environment(account="123456789012", region="us-east-1")


@pytest.fixture
def repo_fixture(tmp_path):
    """Build a minimal directory to use as the bundled repo root.

    ``PipelineNodeBuildStack`` wraps the directory in an
    ``aws_s3_assets.Asset`` during synthesis. The asset only needs the
    directory to exist — its contents are opaque for the purposes of
    template assertions.
    """
    (tmp_path / "placeholder.txt").write_text("pipeline-node-build-fixture\n")
    # An empty nodes tree: the build set derives from the per-node manifests (R5),
    # so no node directories means nothing to build and no registry file to write.
    (tmp_path / "extensions" / "nodes").mkdir(parents=True)
    return str(tmp_path)


def _create_stack(
    app: App,
    env: Environment,
    repo_root_path: str,
    *,
    environment: str = "dev",
    resource_prefix: str = "medialake-dev",
) -> PipelineNodeBuildStack:
    """Synthesize a PipelineNodeBuildStack with the task-mandated inputs."""
    return PipelineNodeBuildStack(
        app,
        f"PipelineNodeBuild-{environment}",
        props=PipelineNodeBuildStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            repo_root_path=repo_root_path,
        ),
        env=env,
    )


class TestPipelineNodeBuildStackInstantiated:
    """The stack wires all three expected pieces together."""

    def test_single_codebuild_project_created(self, app, env, repo_fixture):
        """The pipeline-node build, its image build and the trigger build exist, once each."""
        stack = _create_stack(app, env, repo_fixture)
        template = Template.from_stack(stack)

        projects = template.find_resources("AWS::CodeBuild::Project")
        assert sorted(k[:-8] for k in projects) == [
            "PipelineNodeBuildProject",
            "PipelineNodeImageBuildProject",
            "PipelineTriggerBuildProject",
        ]

    def test_codebuild_trigger_lambda_exists(self, app, env, repo_fixture):
        """A Lambda from ``CodeBuildTriggerConstruct`` is present.

        Matches either by ``FunctionName`` (``{project}-cb-trigger``, which
        keeps the ``{prefix}-{env}-`` stem leading) or by the logical-ID path
        emitted for the construct tree ``PipelineNodeBuildTrigger / Handler``.
        """
        stack = _create_stack(app, env, repo_fixture)
        template = Template.from_stack(stack)

        functions = template.find_resources("AWS::Lambda::Function")
        assert functions, "Expected at least one AWS::Lambda::Function in the stack"

        def _matches_trigger(logical_id: str, resource: dict) -> bool:
            props = resource.get("Properties", {})
            function_name = props.get("FunctionName")
            if isinstance(function_name, str) and "-cb-trigger" in function_name:
                return True
            # The trigger Lambdas are shared per stack, under the stack-root
            # construct "SharedCodeBuildTrigger{Sync,Async}<n>" with a child "Handler".
            if "SharedCodeBuildTrigger" in logical_id and "Handler" in logical_id:
                return True
            # Fall back to the common provider-framework pattern.
            return "CodeBuildTriggerProvider" in logical_id

        matched = [lid for lid, res in functions.items() if _matches_trigger(lid, res)]
        assert matched, (
            "Expected at least one Lambda function from CodeBuildTriggerConstruct "
            "(FunctionName ending with '-cb-trigger' or logical ID under "
            "'PipelineNodeBuildTrigger...Handler'). "
            f"Found Lambdas: {list(functions.keys())}"
        )

    def test_runtime_data_bucket_ssm_lookup_present(self, app, env, repo_fixture):
        """The runtime-data bucket name is resolved from SSM.

        ``ssm.StringParameter.value_for_string_parameter`` renders as a
        CloudFormation template parameter of type
        ``AWS::SSM::Parameter::Value<String>`` whose ``Default`` is the
        SSM parameter name. We assert that at least one such parameter
        references ``pipeline-data-bucket-name`` /
        ``data-bucket-name`` for the runtime-data bucket path.
        """
        stack = _create_stack(app, env, repo_fixture)
        template = Template.from_stack(stack)

        parameters = template.to_json().get("Parameters", {}) or {}

        expected_substring = "runtime-data/bucket-name"

        matches = [
            (name, spec)
            for name, spec in parameters.items()
            if spec.get("Type") == "AWS::SSM::Parameter::Value<String>"
            and expected_substring in (spec.get("Default") or "")
        ]

        assert matches, (
            "Expected at least one template parameter of type "
            "'AWS::SSM::Parameter::Value<String>' whose Default contains "
            f"'{expected_substring}'. "
            f"Template parameters: {parameters}"
        )

    def test_container_node_image_repo_created(self, app, env, repo_fixture):
        """A single shared ECR repository holds the container-node images."""
        stack = _create_stack(app, env, repo_fixture)
        template = Template.from_stack(stack)

        template.resource_count_is("AWS::ECR::Repository", 1)
        template.has_resource_properties(
            "AWS::ECR::Repository",
            {"RepositoryName": "medialake-dev-dev-pipeline-nodes"},
        )

    def test_image_repo_allows_lambda_pull(self, app, env, repo_fixture):
        """The node image repo grants the Lambda service pull permissions."""
        stack = _create_stack(app, env, repo_fixture)
        template = Template.from_stack(stack)

        repos = template.find_resources("AWS::ECR::Repository")
        (repo,) = repos.values()
        policy_text = repo["Properties"]["RepositoryPolicyText"]
        statements = policy_text["Statement"]
        assert any(
            stmt.get("Principal", {}).get("Service") == "lambda.amazonaws.com"
            and "ecr:BatchGetImage" in stmt.get("Action", [])
            for stmt in statements
        ), f"Expected a lambda.amazonaws.com pull statement; got {statements}"

    def test_image_build_role_can_describe_images(self, app, env, repo_fixture):
        """The image-build role can resolve pushed digests via ecr:DescribeImages.

        The container buildspec pins the deploy reference with
        ``aws ecr describe-images`` after pushing; ``grant_pull_push`` alone
        does not include that action (caused a live deploy failure).
        """
        stack = _create_stack(app, env, repo_fixture)
        template = Template.from_stack(stack)

        policies = template.find_resources("AWS::IAM::Policy")
        assert any(
            "ecr:DescribeImages" in stmt.get("Action", [])
            for policy in policies.values()
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]
        ), "Expected an IAM policy statement granting ecr:DescribeImages"

    def test_image_build_project_and_repo_uri_ssm_present(self, app, env, repo_fixture):
        """The image build project exists and the repo URI is published to SSM."""
        stack = _create_stack(app, env, repo_fixture)
        template = Template.from_stack(stack)

        # node zip build + pipeline-trigger build + container image build.
        projects = template.find_resources("AWS::CodeBuild::Project")
        assert len(projects) >= 3, f"Expected >=3 CodeBuild projects, got {len(projects)}"

        # At least one project must be privileged (the image build needs Docker).
        privileged = [
            p
            for p in projects.values()
            if p["Properties"]["Environment"].get("PrivilegedMode") is True
        ]
        assert privileged, "Expected a privileged CodeBuild project for docker build"

        ssm_params = template.find_resources("AWS::SSM::Parameter")
        repo_uri_params = [
            p
            for p in ssm_params.values()
            if str(p["Properties"].get("Name", "")).endswith("pipeline-nodes/image-repository-uri")
        ]
        assert repo_uri_params, "Expected the image-repository-uri SSM parameter"


class TestTheImageRepositoryLetsTheDeploymentsFunctionsPull:
    """Found on the dev deploy of the merge (2026-11-08): the ONNX and audio
    image functions (``{prefix}-{env}-onnx-*``, ``-audio-*``) pull from this
    repository, but its policy let Lambda pull only for ``{prefix}-{env}-pipe-*``.
    They worked while Lambda's own auto-added statement survived; the next
    deploy that rewrote the repository policy dropped it, and every update and
    the rollback of OnnxRuntimeStack failed "Lambda does not have permission to
    access the provided code artifact"."""

    def test_any_function_of_this_deployment_may_pull(self, app, env, repo_fixture):
        import json

        template = Template.from_stack(_create_stack(app, env, repo_fixture))
        (repo,) = template.find_resources("AWS::ECR::Repository").values()
        statements = repo["Properties"]["RepositoryPolicyText"]["Statement"]
        (lambda_pull,) = [s for s in statements if s.get("Sid") == "LambdaEcrImageRetrieval"]
        source = json.dumps(lambda_pull["Condition"]["StringLike"]["aws:sourceArn"])
        assert ":function:medialake-dev-dev-*" in source
        assert "-pipe-*" not in source
