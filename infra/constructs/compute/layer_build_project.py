"""CDK construct for Lambda Layer build projects.

This module provides the LayerBuildProjectConstruct which creates CodeBuild
projects for building Lambda layers using Lambda compute images for
guaranteed binary compatibility.

"""

from dataclasses import dataclass

from aws_cdk import Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets

from constants import ArtifactsBucket, CodeBuild
from repo_paths import repo_path

from .._cdk import Construct
from .buildspec_guards import (
    REFUSE_TO_PUBLISH_AFTER_FAILED_BUILD,
    pip_install_with_retries,
    verify_requirements_installed,
)
from .layer_build_config import LayerBuildConfig
from .python_build_environment import python_build_environment, python_build_spec

#: Construct id of the per-stack shared layer-build service role.
SHARED_LAYER_BUILD_ROLE_ID = "SharedLayerBuildRole"


def shared_layer_build_role(
    scope: Construct,
    *,
    resource_prefix: str,
    environment: str,
    artifact_bucket: s3.IBucket,
) -> iam.Role:
    """The one service role every Python layer-build project in this stack uses.

    LayerBuildStack builds ~39 Python layers (shared + domain layers, per Python
    version and architecture), and each ``codebuild.Project`` minted its own role
    holding the same statements: artifact-bucket read/write, source-asset read,
    ``lambda:PublishLayerVersion`` on ``layer:*`` and SSM on
    ``parameter/*/layers/*``. Only their CodeBuild logs and report-group grants
    differed, and those are covered here by one ``{prefix}-{env}-*`` statement.

    Projects must take this role via ``role.without_policy_updates()``: the
    CodeBuild L2 otherwise appends per-project logs/report-group statements to it,
    and 39 copies would exceed the IAM inline-policy size limit. Shared grants go on
    the role directly — identical statements collapse into one.
    """
    stack = Stack.of(scope)
    existing = stack.node.try_find_child(SHARED_LAYER_BUILD_ROLE_ID)
    if existing is not None:
        return existing  # type: ignore[return-value]

    stem = f"{resource_prefix}-{environment}-"
    region, account = stack.region, stack.account
    role = iam.Role(
        stack,
        SHARED_LAYER_BUILD_ROLE_ID,
        assumed_by=iam.ServicePrincipal("codebuild.amazonaws.com"),
        description="Shared service role for this stack's Lambda layer CodeBuild projects",
    )
    role.add_to_policy(
        iam.PolicyStatement(
            sid="CodeBuildLogs",
            actions=["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
            resources=[f"arn:aws:logs:{region}:{account}:log-group:/aws/codebuild/{stem}*"],
        )
    )
    role.add_to_policy(
        iam.PolicyStatement(
            sid="CodeBuildReports",
            actions=[
                "codebuild:CreateReportGroup",
                "codebuild:CreateReport",
                "codebuild:UpdateReport",
                "codebuild:BatchPutTestCases",
                "codebuild:BatchPutCodeCoverages",
            ],
            resources=[f"arn:aws:codebuild:{region}:{account}:report-group/{stem}*"],
        )
    )
    grant_layer_build_permissions(role, artifact_bucket)
    return role


def grant_layer_build_permissions(grantee: iam.IGrantable, artifact_bucket: s3.IBucket) -> None:
    """What a Python layer build needs beyond logs: artifacts, publish, SSM."""
    stack = Stack.of(artifact_bucket)
    artifact_bucket.grant_read_write(grantee, f"{ArtifactsBucket.LAYERS_PREFIX}*")
    iam.Grant.add_to_principal(
        grantee=grantee,
        actions=["lambda:PublishLayerVersion", "lambda:GetLayerVersion"],
        resource_arns=[f"arn:aws:lambda:{stack.region}:{stack.account}:layer:*"],
    )
    iam.Grant.add_to_principal(
        grantee=grantee,
        actions=["ssm:PutParameter", "ssm:GetParameter"],
        resource_arns=[f"arn:aws:ssm:{stack.region}:{stack.account}:parameter/*/layers/*"],
    )


def _get_layer_buildspec() -> dict:
    """Get the buildspec for building Lambda layers.

    Returns:
        Buildspec dictionary for CodeBuild
    """
    return {
        "version": "0.2",
        "phases": {
            "install": {
                "commands": [
                    "echo '=== Build Environment ==='",
                    "python --version",
                    "pip --version",
                ],
            },
            "pre_build": {
                "commands": [
                    "echo '=== Layer Build Configuration ==='",
                    'echo "Layer Name: $LAYER_NAME"',
                    'echo "Python Version: $PYTHON_VERSION"',
                    'echo "Architecture: $ARCHITECTURE"',
                    "cd $CODEBUILD_SRC_DIR",
                    "ls -la",
                    "echo '=== Layer pyproject.toml ==='",
                    "cat $LAYER_NAME/pyproject.toml || { echo 'ERROR: Layer pyproject.toml not found'; exit 1; }",
                ],
            },
            "build": {
                "commands": [
                    "echo '=== Extracting dependencies from pyproject.toml ==='",
                    "cd $CODEBUILD_SRC_DIR/$LAYER_NAME",
                    # Extract dependencies from pyproject.toml using Python
                    # Use heredoc to avoid shell escaping issues with inline Python
                    """python3 << 'PYEOF'
import tomllib
with open('pyproject.toml', 'rb') as f:
    data = tomllib.load(f)
deps = data.get('project', {}).get('dependencies', [])
with open('/tmp/requirements.txt', 'w') as out:
    out.write('\\n'.join(deps))
PYEOF""",
                    "echo '=== Requirements to install ==='",
                    "cat /tmp/requirements.txt",
                    "echo '=== Creating layer directory structure ==='",
                    "mkdir -p /tmp/python-layer/$SITE_PACKAGES_PATH",
                    "echo '=== Installing dependencies ==='",
                    # A transient PyPI failure used to fail this one command and nothing
                    # else stopped the build from publishing a layer without its
                    # dependencies; retry, fail loudly, and check every one landed.
                    pip_install_with_retries(
                        "/tmp/python-layer/$SITE_PACKAGES_PATH", "/tmp/requirements.txt"
                    ),
                    "echo '=== Verifying every requirement landed ==='",
                    verify_requirements_installed(
                        "/tmp/python-layer/$SITE_PACKAGES_PATH", "/tmp/requirements.txt"
                    ),
                    # Copy source Python modules if the layer has a python/ directory
                    # (e.g., shared-utilities has python/shared_utilities/ with source code)
                    "echo '=== Copying source modules (if present) ==='",
                    "if [ -d $CODEBUILD_SRC_DIR/$LAYER_NAME/python ]; then "
                    "cp -r $CODEBUILD_SRC_DIR/$LAYER_NAME/python/* /tmp/python-layer/python/; "
                    'echo "Copied source modules from $LAYER_NAME/python/"; '
                    "else "
                    'echo "No python/ source directory — deps-only layer"; '
                    "fi",
                    "echo '=== Optimizing layer size ==='",
                    "find /tmp/python-layer -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true",
                    "find /tmp/python-layer -type d -name '*.dist-info' -exec rm -rf {} + 2>/dev/null || true",
                    "find /tmp/python-layer -name '*.pyc' -delete 2>/dev/null || true",
                    "find /tmp/python-layer -name '*.pyo' -delete 2>/dev/null || true",
                    "find /tmp/python-layer -type d -name 'tests' -exec rm -rf {} + 2>/dev/null || true",
                    "find /tmp/python-layer -type d -name 'test' -exec rm -rf {} + 2>/dev/null || true",
                    "echo '=== Creating layer ZIP ==='",
                    "cd /tmp/python-layer && zip -r /tmp/layer.zip python -q",
                    "LAYER_SIZE=$(stat -f%z /tmp/layer.zip 2>/dev/null || stat -c%s /tmp/layer.zip)",
                    'echo "Layer ZIP size: $((LAYER_SIZE / 1024 / 1024))MB ($LAYER_SIZE bytes)"',
                    "MAX_SIZE=$((250 * 1024 * 1024))",
                    "if [ $LAYER_SIZE -gt $MAX_SIZE ]; then echo 'ERROR: Layer exceeds 250MB limit'; exit 1; fi",
                ],
            },
            "post_build": {
                "commands": [
                    REFUSE_TO_PUBLISH_AFTER_FAILED_BUILD,
                    "echo '=== Publishing layer to Lambda ==='",
                    "LAYER_SIZE=$(stat -f%z /tmp/layer.zip 2>/dev/null || stat -c%s /tmp/layer.zip)",
                    "DIRECT_LIMIT=$((50 * 1024 * 1024))",
                    "if [ $LAYER_SIZE -gt $DIRECT_LIMIT ]; then "
                    "echo 'Layer exceeds 50MB, uploading to S3...'; "
                    'S3_KEY="layers/${LAYER_NAME}/${PYTHON_VERSION}/${ARCHITECTURE}/layer-$(date +%Y%m%d%H%M%S).zip"; '
                    'aws s3 cp /tmp/layer.zip "s3://${ARTIFACT_BUCKET}/${S3_KEY}"; '
                    "LAYER_ARN=$(aws lambda publish-layer-version "
                    '--layer-name "$LAYER_FULL_NAME" '
                    '--content "S3Bucket=${ARTIFACT_BUCKET},S3Key=${S3_KEY}" '
                    '--compatible-runtimes "python${PYTHON_VERSION}" '
                    '--compatible-architectures "$ARCHITECTURE" '
                    '--description "Built from ${LAYER_NAME} - $(date -u +%Y-%m-%dT%H:%M:%SZ)" '
                    "--query 'LayerVersionArn' --output text); "
                    "else "
                    "echo 'Publishing layer directly...'; "
                    "LAYER_ARN=$(aws lambda publish-layer-version "
                    '--layer-name "$LAYER_FULL_NAME" '
                    "--zip-file fileb:///tmp/layer.zip "
                    '--compatible-runtimes "python${PYTHON_VERSION}" '
                    '--compatible-architectures "$ARCHITECTURE" '
                    '--description "Built from ${LAYER_NAME} - $(date -u +%Y-%m-%dT%H:%M:%SZ)" '
                    "--query 'LayerVersionArn' --output text); "
                    "fi",
                    'echo "Published layer ARN: $LAYER_ARN"',
                    "echo '=== Storing layer metadata in SSM ==='",
                    "LAYER_VERSION=$(echo $LAYER_ARN | rev | cut -d: -f1 | rev)",
                    "BUILD_TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)",
                    'aws ssm put-parameter --name "${SSM_PATH_PREFIX}/arn" --value "$LAYER_ARN" --type String --overwrite',
                    'aws ssm put-parameter --name "${SSM_PATH_PREFIX}/version" --value "$LAYER_VERSION" --type String --overwrite',
                    'aws ssm put-parameter --name "${SSM_PATH_PREFIX}/built-at" --value "$BUILD_TIMESTAMP" --type String --overwrite',
                    # Satellite-synced layers: the satellite manager and the
                    # layer-sync worker publish this ZIP in satellite regions. A
                    # failed copy fails the build, so the CodeBuild SUCCEEDED
                    # event that triggers the sync always has a ZIP to read.
                    'if [ -n "${LATEST_S3_KEY:-}" ]; then '
                    "echo '=== Copying layer ZIP for satellite regions ==='; "
                    'aws s3 cp /tmp/layer.zip "s3://${ARTIFACT_BUCKET}/${LATEST_S3_KEY}"; '
                    "fi",
                    "echo '=== Build Complete ==='",
                    'echo "Layer ARN: $LAYER_ARN"',
                    'echo "Layer Version: $LAYER_VERSION"',
                ],
            },
        },
    }


@dataclass
class LayerBuildProjectProps:
    """Properties for LayerBuildProjectConstruct.

    Attributes:
        config: Layer build configuration (Python version, architecture, etc.)
        artifact_bucket: S3 bucket for large layer artifacts (>50MB)
        source_asset: S3 asset containing the layer source code
        layers_source_path: Path to the layers source directory (default: layers)

    """

    config: LayerBuildConfig
    artifact_bucket: s3.IBucket
    source_asset: s3_assets.Asset | None = None
    layers_source_path: str = repo_path(
        "layers"
    )  # absolute: `"layers"` silently required cwd==repo root


class LayerBuildProjectConstruct(Construct):
    """CDK construct for Lambda Layer build projects using Lambda compute.

    Creates a CodeBuild project configured for building Lambda layers
    using Lambda compute images for guaranteed binary compatibility
    with Lambda's execution environment.

    Key features:
    - Uses Lambda compute images (not Amazon Linux)
    - Supports Python 3.12 and 3.13
    - Supports x86_64 and arm64 architectures
    - Direct publish to Lambda using publish-layer-version API
    - Stores layer ARNs in SSM Parameter Store

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: LayerBuildProjectProps,
    ) -> None:
        """Initialize LayerBuildProjectConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties
        """
        super().__init__(scope, construct_id)

        self._props = props
        self._config = props.config
        self._shared_role = shared_layer_build_role(
            self,
            resource_prefix=props.config.resource_prefix,
            environment=props.config.environment,
            artifact_bucket=props.artifact_bucket,
        )

        # Create CodeBuild project
        self._project = self._create_build_project()

        # Grant permissions
        self._grant_permissions()

    def _create_build_project(self) -> codebuild.Project:
        """Create CodeBuild project with Lambda compute.

        Uses Lambda compute images for guaranteed binary compatibility
        with Lambda's execution environment.

        """
        # Lambda compute image where CodeBuild offers it, else the EC2 fallback with
        # the Python pinned (see python_build_environment).
        environment = python_build_environment(
            self,
            python_version=self._config.python_version,
            architecture=self._config.architecture,
        )

        # Use inline buildspec
        build_spec = python_build_spec(
            self, python_version=self._config.python_version, spec=_get_layer_buildspec()
        )

        # Configure source - use S3 asset if provided
        source = None
        if self._props.source_asset:
            source = codebuild.Source.s3(
                bucket=self._props.source_asset.bucket,
                path=self._props.source_asset.s3_object_key,
            )

        project = codebuild.Project(
            self,
            "Project",
            project_name=self._config.project_name,
            description=(
                f"Build {self._config.layer_name} layer for "
                f"Python {self._config.python_version} {self._config.architecture}"
            ),
            environment=environment,
            build_spec=build_spec,
            # Note: Lambda compute does not support timeout specification
            # The default Lambda compute timeout is 15 minutes
            environment_variables={
                "LAYER_NAME": codebuild.BuildEnvironmentVariable(
                    value=self._config.layer_name,
                ),
                "PYTHON_VERSION": codebuild.BuildEnvironmentVariable(
                    value=self._config.python_version,
                ),
                "ARCHITECTURE": codebuild.BuildEnvironmentVariable(
                    value=self._config.architecture,
                ),
                "ENVIRONMENT": codebuild.BuildEnvironmentVariable(
                    value=self._config.environment,
                ),
                "ARTIFACT_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._props.artifact_bucket.bucket_name,
                ),
                "SITE_PACKAGES_PATH": codebuild.BuildEnvironmentVariable(
                    value=self._config.site_packages_path,
                ),
                "SSM_PATH_PREFIX": codebuild.BuildEnvironmentVariable(
                    value=self._config.ssm_path_prefix,
                ),
                "LAYER_FULL_NAME": codebuild.BuildEnvironmentVariable(
                    value=self._config.layer_full_name,
                ),
                # ~30 layer builds run in parallel and each ends with several
                # `aws ssm put-parameter` calls — retry throttled calls with
                # adaptive backoff instead of failing the build.
                **CodeBuild.aws_cli_retry_env_vars(),
                **(
                    {
                        "LATEST_S3_KEY": codebuild.BuildEnvironmentVariable(
                            value=self._config.latest_s3_key
                        )
                    }
                    if self._config.latest_s3_key
                    else {}
                ),
            },
            source=source,
            role=self._shared_role.without_policy_updates(),
        )
        # The project holds the role immutably, so CDK no longer orders it after the
        # role's policy. Do it explicitly: the deploy-time trigger starts a build as
        # soon as the project exists.
        project.node.add_dependency(self._shared_role)

        return project

    def _grant_permissions(self) -> None:
        """Grant least-privilege permissions to CodeBuild.

        Permissions granted:
        - S3: Read/write to artifact bucket (for large layers >50MB)
        - S3: Read from source asset bucket
        - Lambda: PublishLayerVersion, GetLayerVersion (scoped to account/region)
        - SSM: PutParameter, GetParameter (scoped to parameter/*/layers/* — any prefix)


        The statements live on the stack's shared layer-build role (see
        :func:`shared_layer_build_role`); the project holds it immutably, so only the
        source-asset read needs adding here — and every asset is in the same CDK
        assets bucket, so that grant collapses into one statement too.
        """
        if self._props.source_asset:
            self._props.source_asset.grant_read(self._shared_role)

    @property
    def project(self) -> codebuild.IProject:
        """Get the CodeBuild project."""
        return self._project

    @property
    def config(self) -> LayerBuildConfig:
        """Get the layer build configuration."""
        return self._config

    @property
    def architecture(self) -> str:
        """Get the target architecture."""
        return self._config.architecture

    @property
    def layer_name(self) -> str:
        """Get the layer name."""
        return self._config.layer_name

    @property
    def python_version(self) -> str:
        """Get the Python version."""
        return self._config.python_version
