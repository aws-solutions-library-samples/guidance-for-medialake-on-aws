"""CDK constructs that build & publish the node-middleware Lambda layers.

The Pipelines Deploy worker attaches the node-middleware layers to every
per-pipeline node Lambda it provisions (Python nodes get the Python layer +
shared-utilities; Node.js nodes get the JS layer). Their ARNs are resolved
from SSM at synth time by :class:`PipelinesServiceStack`.

:class:`NodeMiddlewareLayerPlaceholders` seeds those SSM params with a
placeholder ARN so fresh deploys synth. THIS module provides the missing
build half: CodeBuild projects that build, publish, and overwrite the
placeholder SSM value with the real layer ARN — exactly like every other
layer (shared-utilities, domain, connector, …).

Two layers, two structures:
* Python — pure source. Runtime deps (boto3, powertools, requests) are AWS
  provided or supplied by the separately-attached shared-utilities layer, so
  the build just copies ``python/node_middleware/`` into the layer and zips.
* JS — TypeScript importing un-vendored npm packages (@smithy/*, @aws-sdk/*),
  so the build runs ``npm install`` + esbuild to emit a self-contained
  ``nodejs/node_middleware/index.js``.

"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from aws_cdk import Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets

from constants import ArtifactsBucket, CodeBuild, PipelinesService

from .._cdk import Construct

# Excludes for the bundled ``layers/`` source asset (keep it small + stable).
_SOURCE_EXCLUDES = [
    "__pycache__",
    "*.pyc",
    ".pytest_cache",
    ".hypothesis",
    ".ruff_cache",
    ".mypy_cache",
    "*.egg-info",
    ".git",
    # Local test/dev virtualenvs must never be staged (disk + size budget).
    ".venv",
    ".venv/**",
    "**/.venv",
    "**/.venv/**",
    "node_modules",
    "*.test.mjs",
    "tests",
]


@dataclass
class NodeMiddlewareLayerBuildProps:
    """Properties for the node-middleware layer build constructs.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix (e.g., "ml2").
        artifact_bucket: S3 bucket the layer build may use for large artifacts.
        architecture: Target architecture (default: arm64 — matches the
            provisioner, which publishes node Lambdas as arm64).
        python_version: Python runtime for the Python layer (default 3.13).
        node_runtime: Node runtime for the JS layer (default nodejs24.x).
    """

    environment: str
    resource_prefix: str
    artifact_bucket: s3.IBucket
    architecture: str = "arm64"
    python_version: str = "3.13"
    node_runtime: str = "nodejs24.x"


class _NodeMiddlewareLayerBuildBase(Construct):
    """Shared scaffolding for the Python/JS node-middleware layer builds.

    Subclasses set the class attributes below and implement
    :meth:`_buildspec_path`, :meth:`_env_vars`, and :meth:`_ssm_param_name`.
    """

    #: Short layer name fragment used in the published layer name.
    LAYER_NAME: str = ""
    #: Buildspec path, relative to the bundled ``layers/`` source root.
    BUILDSPEC: str = ""
    #: Source dir under ``layers/`` that the buildspec copies/builds from.
    SOURCE_DIR: str = ""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        props: NodeMiddlewareLayerBuildProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        stack = Stack.of(self)

        # Bundle the repo-root ``layers/`` dir (this file is
        # infra/constructs/compute/<f>.py → parents[3] is the repo root).
        source_path = str(Path(__file__).resolve().parents[3] / "layers")
        self._source_asset = s3_assets.Asset(
            self, "LayerSource", path=source_path, exclude=_SOURCE_EXCLUDES
        )

        arch_short = props.architecture.replace("_", "")
        self._layer_full_name = (
            f"{props.resource_prefix}-{props.environment}-layer-{self.LAYER_NAME}-{arch_short}"
        )
        self._ssm_param = self._ssm_param_name()

        self._project = codebuild.Project(
            self,
            "Project",
            project_name=f"{props.resource_prefix}-{props.environment}-{self.LAYER_NAME}-layer",
            description=f"Build & publish the {self.LAYER_NAME} Lambda layer",
            environment=codebuild.BuildEnvironment(
                # Standard AL2023 ARM image: has cp/zip/aws (Python build) and
                # node/npm (JS build) with internet egress for npm install.
                build_image=codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
                compute_type=codebuild.ComputeType.SMALL,
            ),
            build_spec=codebuild.BuildSpec.from_source_filename(self.BUILDSPEC),
            source=codebuild.Source.s3(
                bucket=self._source_asset.bucket,
                path=self._source_asset.s3_object_key,
            ),
            environment_variables={
                **self._env_vars(),
                # Runs alongside ~30 parallel layer builds that all write SSM
                # at the same time — retry throttled AWS CLI calls with
                # adaptive backoff instead of failing the build.
                **CodeBuild.aws_cli_retry_env_vars(),
            },
        )

        self._grant_permissions(stack)

    # -- Subclass hooks -----------------------------------------------------

    def _ssm_param_name(self) -> str:  # pragma: no cover - trivial
        raise NotImplementedError

    def _env_vars(self) -> dict[str, codebuild.BuildEnvironmentVariable]:  # pragma: no cover
        raise NotImplementedError

    # -- Shared bits --------------------------------------------------------

    def _grant_permissions(self, stack: Stack) -> None:
        self._props.artifact_bucket.grant_read_write(
            self._project, f"{ArtifactsBucket.LAYERS_PREFIX}*"
        )
        self._source_asset.grant_read(self._project)
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:PublishLayerVersion", "lambda:GetLayerVersion"],
                resources=[f"arn:aws:lambda:{stack.region}:{stack.account}:layer:*"],
            )
        )
        # Scope SSM writes to exactly this layer's ARN parameter.
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                actions=["ssm:PutParameter", "ssm:GetParameter"],
                resources=[
                    f"arn:aws:ssm:{stack.region}:{stack.account}:parameter{self._ssm_param}"
                ],
            )
        )

    @property
    def project_name(self) -> str:
        return self._project.project_name

    @property
    def source_asset_hash(self) -> str:
        return self._source_asset.asset_hash

    def get_build_project(self, **_kwargs: object) -> codebuild.IProject:
        """Return the build project (signature-compatible with the trigger loop)."""
        return self._project


class NodeMiddlewarePythonLayerBuild(_NodeMiddlewareLayerBuildBase):
    """Builds & publishes the Python node-middleware layer (pure source copy)."""

    LAYER_NAME = "node-middleware-python"
    BUILDSPEC = "buildspecs/build-node-middleware-python.yml"
    SOURCE_DIR = "node-middleware-python/python"

    def _ssm_param_name(self) -> str:
        return PipelinesService.SSMPaths.node_middleware_python_layer_arn(
            self._props.resource_prefix, self._props.environment
        )

    def _env_vars(self) -> dict[str, codebuild.BuildEnvironmentVariable]:
        bev = codebuild.BuildEnvironmentVariable
        return {
            "SOURCE_DIR": bev(value=self.SOURCE_DIR),
            "PYTHON_VERSION": bev(value=self._props.python_version),
            "ARCHITECTURE": bev(value=self._props.architecture),
            "SSM_PARAM_NAME": bev(value=self._ssm_param),
            "LAYER_FULL_NAME": bev(value=self._layer_full_name),
        }


class NodeMiddlewareJsLayerBuild(_NodeMiddlewareLayerBuildBase):
    """Builds & publishes the JS node-middleware layer (esbuild bundle)."""

    LAYER_NAME = "node-middleware-js"
    BUILDSPEC = "buildspecs/build-node-middleware-js.yml"
    SOURCE_DIR = "node-middleware-js/nodejs/node_middleware"

    def _ssm_param_name(self) -> str:
        return PipelinesService.SSMPaths.node_middleware_js_layer_arn(
            self._props.resource_prefix, self._props.environment
        )

    def _env_vars(self) -> dict[str, codebuild.BuildEnvironmentVariable]:
        bev = codebuild.BuildEnvironmentVariable
        return {
            "SOURCE_DIR": bev(value=self.SOURCE_DIR),
            "NODE_RUNTIME": bev(value=self._props.node_runtime),
            "ARCHITECTURE": bev(value=self._props.architecture),
            "SSM_PARAM_NAME": bev(value=self._ssm_param),
            "LAYER_FULL_NAME": bev(value=self._layer_full_name),
        }
