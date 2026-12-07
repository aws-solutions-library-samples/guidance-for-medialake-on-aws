"""CDK construct for the shared pipeline-trigger Lambda build project.

Creates a single CodeBuild project that builds the shared pipeline-trigger
Lambda handler (``backend/src/pipelines/workers/trigger``) into a
content-addressed ZIP, uploads it to
``s3://{artifact_bucket}/pipeline-trigger/{version}/{sha12}/handler.zip``, and
writes the SSM parameters consumed by the Deploy Worker at pipeline-deploy
time (see ``buildspec-pipeline-trigger.yml``)::

    /{prefix}/{env}/pipeline-trigger/v1.0.0/artifact-s3-key
    /{prefix}/{env}/pipeline-trigger/v1.0.0/artifact-hash
    /{prefix}/{env}/pipeline-trigger/v1.0.0/built-at
    /{prefix}/{env}/pipeline-trigger/v1.0.0/source-hash

Mirrors :class:`PipelineNodeBuild` (same source bundle + image), but scopes
its S3 and SSM writes to the ``pipeline-trigger/*`` prefix. Without this build
the per-pipeline trigger Lambda is never created, so deployed pipelines never
execute on their EventBridge trigger.

"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets

from constants import CodeBuild

from .._cdk import Construct
from ..compute.shared_codebuild_role import shared_codebuild_role


@dataclass
class PipelineTriggerBuildProps:
    """Properties for :class:`PipelineTriggerBuild`.

    Attributes:
        resource_prefix: Resource prefix (e.g., "ml2"). Combined with
            ``environment`` to form ``SSM_PREFIX``.
        environment: Deployment environment (``dev``, ``staging``, ``prod``).
        artifact_bucket: S3 bucket that stores the content-addressed
            ``pipeline-trigger/.../handler.zip`` artifact.
        source_asset: Pre-built S3 asset containing the repo root (must
            include ``backend/src/pipelines/workers/trigger`` and
            ``layers/build_config/buildspec-pipeline-trigger.yml``).
        build_timeout_minutes: CodeBuild project timeout in minutes.
    """

    resource_prefix: str
    environment: str
    artifact_bucket: s3.IBucket
    source_asset: s3_assets.Asset
    build_timeout_minutes: int = 15


class PipelineTriggerBuild(Construct):
    """CodeBuild project that builds the shared pipeline-trigger Lambda."""

    BUILDSPEC_PATH = "layers/build_config/buildspec-pipeline-trigger.yml"

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PipelineTriggerBuildProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._ssm_prefix = f"/{props.resource_prefix}/{props.environment}"
        self._source_asset = props.source_asset
        self._project = self._create_build_project()
        self._grant_permissions(Stack.of(self))

    def _create_build_project(self) -> codebuild.Project:
        build_spec = codebuild.BuildSpec.from_source_filename(self.BUILDSPEC_PATH)
        source = codebuild.Source.s3(
            bucket=self._source_asset.bucket,
            path=self._source_asset.s3_object_key,
        )
        return codebuild.Project(
            self,
            "Project",
            # Shared with PipelineNodeBuild (see there).
            role=shared_codebuild_role(
                self,
                "PipelineArtifactBuild",
                "Shared service role for the pipeline node and trigger zip builds",
            ),
            description=(
                "Build the shared pipeline-trigger Lambda artifact and write "
                "/<prefix>/<env>/pipeline-trigger/... SSM parameters consumed by "
                "the pipeline Deploy Worker."
            ),
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxBuildImage.AMAZON_LINUX_2023_5,
                compute_type=codebuild.ComputeType.SMALL,
                privileged=False,
            ),
            build_spec=build_spec,
            source=source,
            environment_variables={
                "ARTIFACT_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._props.artifact_bucket.bucket_name,
                ),
                "SSM_PREFIX": codebuild.BuildEnvironmentVariable(
                    value=self._ssm_prefix,
                ),
                # Runs alongside ~30 parallel deploy-time builds that all
                # write SSM at the same time — retry throttled AWS CLI calls
                # with adaptive backoff instead of failing the build.
                **CodeBuild.aws_cli_retry_env_vars(),
            },
            timeout=Duration.minutes(self._props.build_timeout_minutes),
            logging=codebuild.LoggingOptions(
                cloud_watch=codebuild.CloudWatchLoggingOptions(
                    enabled=True,
                    log_group=logs.LogGroup(
                        self,
                        "BuildLogs",
                        retention=logs.RetentionDays.ONE_MONTH,
                    ),
                ),
            ),
        )

    def _grant_permissions(self, stack: Stack) -> None:
        self._source_asset.grant_read(self._project)

        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineTriggerArtifactWrite",
                actions=[
                    "s3:PutObject",
                    "s3:PutObjectAcl",
                    "s3:AbortMultipartUpload",
                ],
                resources=[f"{self._props.artifact_bucket.bucket_arn}/pipeline-trigger/*"],
            )
        )
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineTriggerArtifactList",
                actions=["s3:ListBucket", "s3:GetBucketLocation"],
                resources=[self._props.artifact_bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": ["pipeline-trigger/*"]}},
            )
        )
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineTriggerArtifactKms",
                actions=["kms:GenerateDataKey", "kms:Decrypt"],
                resources=[f"arn:aws:kms:{stack.region}:{stack.account}:key/*"],
            )
        )

        ssm_prefix_path = self._ssm_prefix.lstrip("/")
        ssm_arn = (
            f"arn:aws:ssm:{stack.region}:{stack.account}:"
            f"parameter/{ssm_prefix_path}/pipeline-trigger/*"
        )
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineTriggerSsmReadWrite",
                actions=[
                    "ssm:PutParameter",
                    "ssm:GetParameter",
                    "ssm:GetParameters",
                ],
                resources=[ssm_arn],
            )
        )

    @property
    def project(self) -> codebuild.Project:
        return self._project

    @property
    def project_name(self) -> str:
        return self._project.project_name
