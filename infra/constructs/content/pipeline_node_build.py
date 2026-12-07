"""CDK construct for the pipeline-node Lambda build project.

Creates a single CodeBuild project that:

- Derives the build set from every ``node-manifest.json`` that declares a ``build``
  block (``layers/build_config/node_registry.py --emit``); there is no registry file.
- Builds each entry with ``pip install`` (Python runtimes) or
  ``pnpm install --frozen-lockfile`` + ``esbuild`` (Node.js runtimes).
- Uploads the resulting ZIP to a content-addressed key under
  ``s3://{artifact_bucket}/pipeline-nodes/{node_id}/{version}/{sha12}/handler.zip``.
- Writes five SSM parameters per node version (see
  :class:`infra.constants.SSMPaths.pipeline_node_*` helpers).

The construct defines the build project only — wiring it into a stack or
triggering it from CI/CD is the responsibility of task 14.
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets

from constants import AssetStaging, CodeBuild

from .._cdk import Construct
from ..compute.shared_codebuild_role import shared_codebuild_role


@dataclass
class PipelineNodeBuildProps:
    """Properties for :class:`PipelineNodeBuild`.

    Attributes:
        resource_prefix: Resource prefix (e.g., "ml2").
            Combined with ``environment`` to form ``SSM_PREFIX``.
        environment: Deployment environment (``dev``, ``staging``, ``prod``).
        artifact_bucket: S3 bucket that stores the content-addressed
            ``pipeline-nodes/.../handler.zip`` artifacts.
        source_asset: Optional pre-built S3 asset containing the repo root
            (must include ``extensions/nodes/<id>/<version>/node-manifest.json``,
            ``layers/build_config/buildspec-pipeline-nodes.yml``, and the
            ``extensions/nodes/<id>/<version>/src/`` directories). When
            ``None`` the construct bundles the repository root at
            synth-time.
        repo_root_path: Path (relative to ``cdk.json``) used when the
            construct bundles its own source asset. Ignored when
            ``source_asset`` is provided.
        build_timeout_minutes: CodeBuild project timeout in minutes.
    """

    resource_prefix: str
    environment: str
    artifact_bucket: s3.IBucket
    source_asset: s3_assets.Asset | None = None
    repo_root_path: str = "."
    build_timeout_minutes: int = 30


class PipelineNodeBuild(Construct):
    """CodeBuild project that builds all pipeline-node Lambdas.

    Produces content-addressed ZIPs at
    ``s3://{artifact_bucket}/pipeline-nodes/{node_id}/{version}/{sha12}/handler.zip``
    and writes five SSM parameters per node version (see
    :class:`infra.constants.SSMPaths.pipeline_node_*` helpers).

    The buildspec is resolved from the source bundle at
    ``layers/build_config/buildspec-pipeline-nodes.yml`` (matching the
    pattern used by :class:`ConnectorLayerConstruct`).
    """

    BUILDSPEC_PATH = "layers/build_config/buildspec-pipeline-nodes.yml"

    # Exclude heavy directories from the bundled asset to keep synth fast.
    # Shared repo-staging excludes (synth outputs, virtualenvs, agent state —
    # see constants.AssetStaging for why re-staging synth output is fatal).
    _DEFAULT_ASSET_EXCLUDES = AssetStaging.REPO_EXCLUDES

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PipelineNodeBuildProps,
    ) -> None:
        """Initialise the pipeline-node build project.

        Args:
            scope: Parent construct.
            construct_id: Unique construct ID within the parent scope.
            props: Build project configuration.
        """
        super().__init__(scope, construct_id)

        self._props = props
        self._ssm_prefix = f"/{props.resource_prefix}/{props.environment}"

        # Resolve the source asset (bundle the repo root unless one was
        # provided). The asset must contain the manifest, the buildspec,
        # and the source directories listed in the manifest.
        if props.source_asset is not None:
            self._source_asset = props.source_asset
        else:
            self._source_asset = s3_assets.Asset(
                self,
                "SourceAsset",
                path=props.repo_root_path,
                exclude=list(self._DEFAULT_ASSET_EXCLUDES),
            )

        self._project = self._create_build_project()
        self._grant_permissions(Stack.of(self))

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------
    def _create_build_project(self) -> codebuild.Project:
        """Create the CodeBuild project.

        Uses the Amazon Linux 2 standard image so both Python and
        Node.js runtimes are available at build time. The buildspec is
        read from the source bundle (matching ``ConnectorLayerConstruct``).
        """
        build_spec = codebuild.BuildSpec.from_source_filename(self.BUILDSPEC_PATH)

        source = codebuild.Source.s3(
            bucket=self._source_asset.bucket,
            path=self._source_asset.s3_object_key,
        )

        return codebuild.Project(
            self,
            "Project",
            # Shared with PipelineTriggerBuild: the union adds the other build's
            # pipeline-data prefix and SSM path, both this deployment's own artifacts.
            role=shared_codebuild_role(
                self,
                "PipelineArtifactBuild",
                "Shared service role for the pipeline node and trigger zip builds",
            ),
            description=(
                "Build pipeline node Lambdas derived from the node manifests' build blocks. "
                "Produces content-addressed S3 artifacts and writes per-node "
                "SSM parameters under /<prefix>/pipeline-nodes/..."
            ),
            environment=codebuild.BuildEnvironment(
                build_image=codebuild.LinuxBuildImage.AMAZON_LINUX_2023_5,
                compute_type=codebuild.ComputeType.MEDIUM,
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
        """Grant the CodeBuild role the minimum required permissions.

        * S3 read on the bundled source asset (implicitly granted by
          CodeBuild, but we add an explicit ``grant_read`` for clarity).
        * S3 ``PutObject`` / ``PutObjectAcl`` scoped to the
          ``pipeline-nodes/*`` prefix of the artifact bucket.
        * SSM ``PutParameter`` / ``GetParameter`` scoped to the pipeline-node
          parameter prefix.
        """
        # Grant read on the source asset so CodeBuild can fetch the bundle.
        self._source_asset.grant_read(self._project)

        # S3 writes limited to the pipeline-nodes prefix.
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineNodeArtifactWrite",
                actions=[
                    "s3:PutObject",
                    "s3:PutObjectAcl",
                    "s3:AbortMultipartUpload",
                ],
                resources=[f"{self._props.artifact_bucket.bucket_arn}/pipeline-nodes/*"],
            )
        )
        # GetObject, read-only, on the same prefix — needed by the buildspec's
        # artifact-PRESENCE check, which HeadObjects the key SSM recorded before
        # deciding it may skip an unchanged node.
        #
        # Its absence did not look like a permissions problem. `head-object` returns 403
        # rather than 404 to a caller without GetObject, the check treats any failure as
        # "artifact missing", and so EVERY node rebuilt on EVERY deploy while reporting the
        # entirely plausible "Source unchanged but artifact MISSING ... — rebuilding". The
        # skip path never once executed.
        #
        # That was a ~14-minute build for work that should take seconds, and it stayed
        # merely wasteful until the node count reached 101 — at which point it crossed the
        # 15-minute ceiling of the deploy trigger's Lambda and became a hard deploy failure
        # ("Timed out waiting for build ...; last known status IN_PROGRESS") on a stack that
        # had changed nothing but one node.
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineNodeArtifactRead",
                actions=["s3:GetObject"],
                resources=[f"{self._props.artifact_bucket.bucket_arn}/pipeline-nodes/*"],
            )
        )
        # ListBucket for the prefix (some uploaders call HeadBucket/ListBucket).
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineNodeArtifactList",
                actions=["s3:ListBucket", "s3:GetBucketLocation"],
                resources=[self._props.artifact_bucket.bucket_arn],
                conditions={"StringLike": {"s3:prefix": ["pipeline-nodes/*"]}},
            )
        )

        # The artifact bucket uses SSE-KMS. When the bucket is imported via
        # ``from_bucket_name`` CDK cannot resolve the encryption key, so
        # ``grant_write`` would not add KMS permissions automatically. We
        # grant the minimum KMS actions required for S3 PutObject with
        # SSE-KMS, scoped to the account's KMS keys.
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineNodeArtifactKms",
                actions=[
                    "kms:GenerateDataKey",
                    "kms:Decrypt",
                ],
                resources=[
                    f"arn:aws:kms:{stack.region}:{stack.account}:key/*",
                ],
            )
        )

        # SSM scoped to /{prefix}{env}/pipeline-nodes/*
        ssm_prefix_path = self._ssm_prefix.lstrip("/")
        ssm_arn = (
            f"arn:aws:ssm:{stack.region}:{stack.account}:"
            f"parameter/{ssm_prefix_path}/pipeline-nodes/*"
        )
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                sid="PipelineNodeSsmReadWrite",
                actions=[
                    "ssm:PutParameter",
                    "ssm:GetParameter",
                    "ssm:GetParameters",
                ],
                resources=[ssm_arn],
            )
        )

    # ------------------------------------------------------------------
    # Public accessors
    # ------------------------------------------------------------------
    @property
    def project(self) -> codebuild.Project:
        """Return the underlying CodeBuild project."""
        return self._project

    @property
    def project_name(self) -> str:
        """Return the CodeBuild project name (convenience)."""
        return self._project.project_name

    @property
    def source_asset(self) -> s3_assets.Asset:
        """Return the S3 asset holding the repo bundle used by the build."""
        return self._source_asset
