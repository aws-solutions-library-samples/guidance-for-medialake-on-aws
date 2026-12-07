"""Lambda bundler construct for building Lambda packages via CodeBuild.

This module provides the LambdaBundlerConstruct which creates CodeBuild projects
for building Lambda deployment packages with support for:
- UV-based dependency installation (default)
- Custom build scripts (e.g., Docker-based binary compilation)
- Simple builds with just Powertools layers

Builds are executed in CodeBuild (not locally) for consistency and ARM64 support.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

from aws_cdk import Duration, Stack
from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3

from .._cdk import Construct


class BundleType(StrEnum):
    """Type of Lambda bundling strategy."""

    UV = "uv"  # Standard UV-based dependency installation
    CUSTOM = "custom"  # Custom build script (e.g., Docker-based)
    SIMPLE = "simple"  # No dependencies, just copy code


@dataclass
class LambdaBundlerProps:
    """Properties for LambdaBundlerConstruct.

    Attributes:
        environment: Deployment environment
        artifact_bucket: S3 bucket for build artifacts and cache
        python_version: Python version (default: 3.14)
        architecture: Target architecture (default: arm64)
        build_timeout_minutes: Build timeout in minutes
        compute_type: CodeBuild compute type
        resource_prefix: Resource prefix from config (e.g., "ml")
    """

    environment: str
    artifact_bucket: s3.IBucket
    resource_prefix: str
    python_version: str = "3.14"
    architecture: Literal["x86_64", "arm64"] = "arm64"
    build_timeout_minutes: int = 30
    compute_type: codebuild.ComputeType = codebuild.ComputeType.MEDIUM


@dataclass
class LambdaBuildConfig:
    """Configuration for building a Lambda function.

    Attributes:
        function_name: Name of the Lambda function
        source_path: Path to Lambda source code (relative to repo root)
        bundle_type: Type of bundling strategy
        custom_buildspec: Custom buildspec for CUSTOM bundle type
        custom_commands: Additional commands to run during build
        environment_variables: Additional environment variables
        docker_image: Custom Docker image for builds (optional)
    """

    function_name: str
    source_path: str
    bundle_type: BundleType = BundleType.UV
    custom_buildspec: dict | None = None
    custom_commands: list[str] = field(default_factory=list)
    environment_variables: dict[str, str] = field(default_factory=dict)
    docker_image: str | None = None


class LambdaBundlerConstruct(Construct):
    """CodeBuild-based Lambda bundler for UV and custom builds.

    Creates a CodeBuild project configured to:
    - Use UV for fast, reliable Python dependency management
    - Support ARM64 (Graviton) builds by default
    - Cache dependencies in S3 for faster subsequent builds
    - Support custom build scripts for special cases (e.g., native binaries)

    Architecture Images:
    - x86_64: Amazon Linux 2023 Standard 5.0
    - arm64: Amazon Linux 2023 ARM64 Standard 3.0
    """

    # Architecture to CodeBuild image mapping
    ARCHITECTURE_IMAGES = {
        "x86_64": codebuild.LinuxBuildImage.AMAZON_LINUX_2023_5,
        "arm64": codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
    }

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: LambdaBundlerProps,
    ) -> None:
        """Initialize LambdaBundlerConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties
        """
        super().__init__(scope, construct_id)

        self._props = props
        self._stack = Stack.of(self)

        # Create the CodeBuild project
        self._project = self._create_build_project()

        # Grant permissions
        self._grant_permissions()

    def _create_build_project(self) -> codebuild.Project:
        """Create the CodeBuild project for Lambda bundling."""
        build_image = self.ARCHITECTURE_IMAGES[self._props.architecture]

        # Create cache configuration
        cache = codebuild.Cache.bucket(
            self._props.artifact_bucket,
            prefix=f"codebuild-cache/lambda-bundler-{self._props.environment}",
        )

        project = codebuild.Project(
            self,
            "LambdaBundlerProject",
            project_name=f"{self._props.resource_prefix}-{self._props.environment}-lambda-bundler-{self._props.architecture}",
            description=f"Lambda bundler for {self._props.architecture} ({self._props.environment})",
            environment=codebuild.BuildEnvironment(
                build_image=build_image,
                compute_type=self._props.compute_type,
                privileged=True,  # Required for Docker builds
            ),
            build_spec=self._create_default_buildspec(),
            cache=cache,
            timeout=Duration.minutes(self._props.build_timeout_minutes),
            environment_variables={
                "PYTHON_VERSION": codebuild.BuildEnvironmentVariable(
                    value=self._props.python_version,
                ),
                "ARCHITECTURE": codebuild.BuildEnvironmentVariable(
                    value=self._props.architecture,
                ),
                "ARTIFACT_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._props.artifact_bucket.bucket_name,
                ),
                "ENVIRONMENT": codebuild.BuildEnvironmentVariable(
                    value=self._props.environment,
                ),
            },
        )

        return project

    def _create_default_buildspec(self) -> codebuild.BuildSpec:
        """Create the default buildspec for UV-based builds."""
        return codebuild.BuildSpec.from_object(
            {
                "version": "0.2",
                "env": {
                    "variables": {
                        "UV_CACHE_DIR": "/root/.cache/uv",
                    },
                },
                "phases": {
                    "install": {
                        "commands": [
                            "echo '=== Installing UV ==='",
                            "curl -LsSf https://astral.sh/uv/install.sh | sh",
                            'export PATH="/root/.local/bin:$PATH"',
                            "uv --version",
                        ],
                    },
                    "pre_build": {
                        "commands": [
                            "echo '=== Pre-build setup ==='",
                            'export PATH="/root/.local/bin:$PATH"',
                            'echo "Building: $FUNCTION_NAME"',
                            'echo "Source: $SOURCE_PATH"',
                            'echo "Bundle type: $BUNDLE_TYPE"',
                        ],
                    },
                    "build": {
                        "commands": [
                            "echo '=== Building Lambda package ==='",
                            'export PATH="/root/.local/bin:$PATH"',
                            "",
                            "# Create package directory",
                            "mkdir -p $CODEBUILD_SRC_DIR/package",
                            "",
                            "# Handle different bundle types",
                            'if [ "$BUNDLE_TYPE" = "uv" ]; then',
                            "  echo 'Using UV for dependency installation'",
                            "  cd $CODEBUILD_SRC_DIR/$SOURCE_PATH",
                            "  ",
                            "  # Check for pyproject.toml or requirements.txt",
                            '  if [ -f "pyproject.toml" ]; then',
                            "    echo 'Found pyproject.toml, exporting requirements'",
                            "    uv export --frozen --no-dev -o requirements.txt 2>/dev/null || uv pip compile pyproject.toml -o requirements.txt",
                            "  fi",
                            "  ",
                            '  if [ -f "requirements.txt" ]; then',
                            "    echo 'Installing from requirements.txt'",
                            "    uv pip install --target $CODEBUILD_SRC_DIR/package -r requirements.txt",
                            "  fi",
                            "  ",
                            "  # Copy source code",
                            "  cp -r *.py $CODEBUILD_SRC_DIR/package/ 2>/dev/null || true",
                            "  cp -r src/* $CODEBUILD_SRC_DIR/package/ 2>/dev/null || true",
                            "  ",
                            'elif [ "$BUNDLE_TYPE" = "simple" ]; then',
                            "  echo 'Simple bundle - copying source only'",
                            "  cp -r $CODEBUILD_SRC_DIR/$SOURCE_PATH/* $CODEBUILD_SRC_DIR/package/",
                            "  ",
                            'elif [ "$BUNDLE_TYPE" = "custom" ]; then',
                            "  echo 'Custom bundle - running custom script'",
                            "  cd $CODEBUILD_SRC_DIR/$SOURCE_PATH",
                            '  if [ -f "build.sh" ]; then',
                            "    chmod +x build.sh",
                            "    ./build.sh $CODEBUILD_SRC_DIR/package",
                            "  fi",
                            "fi",
                            "",
                            "# Clean up package",
                            "echo '=== Optimizing package size ==='",
                            "find $CODEBUILD_SRC_DIR/package -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true",
                            "find $CODEBUILD_SRC_DIR/package -type d -name '*.dist-info' -exec rm -rf {} + 2>/dev/null || true",
                            "find $CODEBUILD_SRC_DIR/package -name '*.pyc' -delete 2>/dev/null || true",
                            "find $CODEBUILD_SRC_DIR/package -name '*.pyo' -delete 2>/dev/null || true",
                            "find $CODEBUILD_SRC_DIR/package -type d -name 'tests' -exec rm -rf {} + 2>/dev/null || true",
                            "find $CODEBUILD_SRC_DIR/package -type d -name 'test' -exec rm -rf {} + 2>/dev/null || true",
                            "",
                            "# Create ZIP",
                            "echo '=== Creating deployment package ==='",
                            "cd $CODEBUILD_SRC_DIR/package",
                            "zip -r $CODEBUILD_SRC_DIR/lambda-package.zip . -q",
                            "ls -lh $CODEBUILD_SRC_DIR/lambda-package.zip",
                        ],
                    },
                    "post_build": {
                        "commands": [
                            "echo '=== Uploading to S3 ==='",
                            "aws s3 cp $CODEBUILD_SRC_DIR/lambda-package.zip s3://$ARTIFACT_BUCKET/lambda-packages/$FUNCTION_NAME/$CODEBUILD_BUILD_ID/package.zip",
                            'echo "Package uploaded: s3://$ARTIFACT_BUCKET/lambda-packages/$FUNCTION_NAME/$CODEBUILD_BUILD_ID/package.zip"',
                            'echo "BUILD_ARTIFACT_KEY=lambda-packages/$FUNCTION_NAME/$CODEBUILD_BUILD_ID/package.zip" >> $CODEBUILD_SRC_DIR/build-output.env',
                        ],
                    },
                },
                "artifacts": {
                    "files": [
                        "lambda-package.zip",
                        "build-output.env",
                    ],
                    "discard-paths": "yes",
                },
                "cache": {
                    "paths": [
                        "/root/.cache/uv/**/*",
                        "/root/.local/bin/**/*",
                    ],
                },
            }
        )

    def _grant_permissions(self) -> None:
        """Grant necessary permissions to the CodeBuild project."""
        # S3 permissions for artifact bucket
        self._props.artifact_bucket.grant_read_write(self._project)

        # ECR permissions for Docker image pulls (if using custom images)
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "ecr:GetAuthorizationToken",
                    "ecr:BatchCheckLayerAvailability",
                    "ecr:GetDownloadUrlForLayer",
                    "ecr:BatchGetImage",
                ],
                resources=["*"],
            )
        )

    @property
    def project(self) -> codebuild.IProject:
        """Get the CodeBuild project."""
        return self._project

    @property
    def project_name(self) -> str:
        """Get the CodeBuild project name."""
        return self._project.project_name

    def create_build_environment_variables(
        self,
        config: LambdaBuildConfig,
    ) -> dict[str, codebuild.BuildEnvironmentVariable]:
        """Create build environment variables for a specific Lambda build.

        Args:
            config: Lambda build configuration

        Returns:
            Dictionary of environment variables for the build
        """
        env_vars = {
            "FUNCTION_NAME": codebuild.BuildEnvironmentVariable(
                value=config.function_name,
            ),
            "SOURCE_PATH": codebuild.BuildEnvironmentVariable(
                value=config.source_path,
            ),
            "BUNDLE_TYPE": codebuild.BuildEnvironmentVariable(
                value=config.bundle_type.value,
            ),
        }

        # Add any custom environment variables
        for key, value in config.environment_variables.items():
            env_vars[key] = codebuild.BuildEnvironmentVariable(value=value)

        return env_vars


class LayerBundlerConstruct(Construct):
    """CodeBuild-based Lambda Layer bundler.

    Creates a CodeBuild project specifically for building Lambda Layers
    with support for:
    - UV workspace-based dependencies
    - Custom build scripts (e.g., native binary compilation)
    - Docker-based builds for cross-compilation
    """

    # Architecture to CodeBuild image mapping
    ARCHITECTURE_IMAGES = {
        "x86_64": codebuild.LinuxBuildImage.AMAZON_LINUX_2023_5,
        "arm64": codebuild.LinuxArmBuildImage.AMAZON_LINUX_2023_STANDARD_3_0,
    }

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: LambdaBundlerProps,
    ) -> None:
        """Initialize LayerBundlerConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties
        """
        super().__init__(scope, construct_id)

        self._props = props

        # Create the CodeBuild project
        self._project = self._create_build_project()

        # Grant permissions
        self._grant_permissions()

    def _create_build_project(self) -> codebuild.Project:
        """Create the CodeBuild project for Layer bundling."""
        build_image = self.ARCHITECTURE_IMAGES[self._props.architecture]

        cache = codebuild.Cache.bucket(
            self._props.artifact_bucket,
            prefix=f"codebuild-cache/layer-bundler-{self._props.environment}",
        )

        project = codebuild.Project(
            self,
            "LayerBundlerProject",
            project_name=f"{self._props.resource_prefix}-{self._props.environment}-layer-bundler-{self._props.architecture}",
            description=f"Lambda Layer bundler for {self._props.architecture} ({self._props.environment})",
            environment=codebuild.BuildEnvironment(
                build_image=build_image,
                compute_type=self._props.compute_type,
                privileged=True,
            ),
            build_spec=self._create_layer_buildspec(),
            cache=cache,
            timeout=Duration.minutes(self._props.build_timeout_minutes),
            environment_variables={
                "PYTHON_VERSION": codebuild.BuildEnvironmentVariable(
                    value=self._props.python_version,
                ),
                "ARCHITECTURE": codebuild.BuildEnvironmentVariable(
                    value=self._props.architecture,
                ),
                "ARTIFACT_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._props.artifact_bucket.bucket_name,
                ),
            },
        )

        return project

    def _create_layer_buildspec(self) -> codebuild.BuildSpec:
        """Create buildspec for layer building."""
        return codebuild.BuildSpec.from_object(
            {
                "version": "0.2",
                "env": {
                    "variables": {
                        "UV_CACHE_DIR": "/root/.cache/uv",
                    },
                },
                "phases": {
                    "install": {
                        "commands": [
                            "echo '=== Installing UV ==='",
                            "curl -LsSf https://astral.sh/uv/install.sh | sh",
                            'export PATH="/root/.local/bin:$PATH"',
                            "uv --version",
                        ],
                    },
                    "pre_build": {
                        "commands": [
                            "echo '=== Layer Build Starting ==='",
                            'echo "Building layer: $LAYER_NAME for $ARCHITECTURE"',
                            'export PATH="/root/.local/bin:$PATH"',
                        ],
                    },
                    "build": {
                        "commands": [
                            'export PATH="/root/.local/bin:$PATH"',
                            "",
                            "# Check for custom build script",
                            'if [ -f "$CODEBUILD_SRC_DIR/$SOURCE_PATH/build.sh" ]; then',
                            "  echo '=== Running custom build script ==='",
                            "  cd $CODEBUILD_SRC_DIR/$SOURCE_PATH",
                            "  chmod +x build.sh",
                            "  ./build.sh $CODEBUILD_SRC_DIR/layer",
                            "else",
                            "  echo '=== Using UV for layer build ==='",
                            "  mkdir -p $CODEBUILD_SRC_DIR/layer/python",
                            "  cd $CODEBUILD_SRC_DIR/$SOURCE_PATH",
                            "  ",
                            "  # Export and install dependencies",
                            '  if [ -f "pyproject.toml" ]; then',
                            "    uv export --frozen --no-dev -o requirements.txt 2>/dev/null || uv pip compile pyproject.toml -o requirements.txt",
                            "  fi",
                            "  ",
                            '  if [ -f "requirements.txt" ]; then',
                            "    uv pip install --target $CODEBUILD_SRC_DIR/layer/python -r requirements.txt",
                            "  fi",
                            "  ",
                            "  # Copy source if it's a library layer",
                            '  if [ -d "src" ]; then',
                            "    cp -r src/* $CODEBUILD_SRC_DIR/layer/python/",
                            "  fi",
                            "fi",
                            "",
                            "# Optimize layer size",
                            "echo '=== Optimizing layer size ==='",
                            "find $CODEBUILD_SRC_DIR/layer -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true",
                            "find $CODEBUILD_SRC_DIR/layer -type d -name '*.dist-info' -exec rm -rf {} + 2>/dev/null || true",
                            "find $CODEBUILD_SRC_DIR/layer -name '*.pyc' -delete 2>/dev/null || true",
                            "find $CODEBUILD_SRC_DIR/layer -type d -name 'tests' -exec rm -rf {} + 2>/dev/null || true",
                            "",
                            "# Create ZIP",
                            "echo '=== Creating layer ZIP ==='",
                            "cd $CODEBUILD_SRC_DIR/layer",
                            "zip -r $CODEBUILD_SRC_DIR/layer.zip . -q",
                            "ls -lh $CODEBUILD_SRC_DIR/layer.zip",
                        ],
                    },
                    "post_build": {
                        "commands": [
                            "echo '=== Uploading layer to S3 ==='",
                            "aws s3 cp $CODEBUILD_SRC_DIR/layer.zip s3://$ARTIFACT_BUCKET/layer-builds/$LAYER_NAME/$ARCHITECTURE/$CODEBUILD_BUILD_ID/layer.zip",
                            'echo "Layer uploaded: s3://$ARTIFACT_BUCKET/layer-builds/$LAYER_NAME/$ARCHITECTURE/$CODEBUILD_BUILD_ID/layer.zip"',
                        ],
                    },
                },
                "artifacts": {
                    "files": ["layer.zip"],
                    "discard-paths": "yes",
                },
                "cache": {
                    "paths": [
                        "/root/.cache/uv/**/*",
                        "/root/.local/bin/**/*",
                    ],
                },
            }
        )

    def _grant_permissions(self) -> None:
        """Grant necessary permissions to the CodeBuild project."""
        self._props.artifact_bucket.grant_read_write(self._project)

        # Lambda layer publishing permissions
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:PublishLayerVersion"],
                resources=["*"],
            )
        )

        # ECR permissions for Docker builds
        self._project.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "ecr:GetAuthorizationToken",
                    "ecr:BatchCheckLayerAvailability",
                    "ecr:GetDownloadUrlForLayer",
                    "ecr:BatchGetImage",
                ],
                resources=["*"],
            )
        )

    @property
    def project(self) -> codebuild.IProject:
        """Get the CodeBuild project."""
        return self._project
