"""CDK construct for building per-domain Lambda Layers via CodeBuild.

Creates CodeBuild projects and placeholder SSM parameters for all domain layers
listed in ``LambdaLayers.DOMAIN_LAYER_NAMES``. Placeholder SSM params ensure
``cdk synth`` succeeds on fresh deployments before CodeBuild has run.

Each domain layer packages ``domain/`` + ``infra/`` (+ optional ``stubs/``) from
``backend/src/{domain_name}/`` into a Lambda Layer at ``/opt/python/``, alongside
pip dependencies from the layer's ``pyproject.toml``.

Uses the ``build-domain-layer.yml`` buildspec (not the shared layer inline buildspec)
because domain layers need ``uv export`` and source directory copying.

"""

from dataclasses import dataclass

from aws_cdk import aws_codebuild as codebuild
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_s3_assets as s3_assets
from aws_cdk import aws_ssm as ssm

from constants import AssetStaging, CodeBuild, LambdaLayers
from repo_paths import repo_path

from .._cdk import Construct
from .domain_layer_digest import domain_layer_source_digest
from .layer_build_config import LayerBuildConfig
from .layer_build_project import shared_layer_build_role
from .python_build_environment import python_build_environment, python_build_spec


@dataclass
class DomainLayerBuildProps:
    """Properties for DomainLayerBuildConstruct."""

    environment: str
    resource_prefix: str
    artifact_bucket: s3.IBucket
    python_versions: list[str] | None = None
    architectures: list[str] | None = None


class DomainLayerBuildConstruct(Construct):
    """CDK construct for all per-domain Lambda Layer builds.

    For each domain in ``DOMAIN_LAYER_NAMES``:
    1. Creates placeholder SSM parameters (so ``cdk synth`` works on fresh deploy)
    2. Creates CodeBuild projects using ``build-domain-layer.yml`` buildspec

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: DomainLayerBuildProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._python_versions = props.python_versions or LambdaLayers.PYTHON_VERSIONS
        self._architectures = props.architectures or LambdaLayers.ARCHITECTURES
        self._projects: dict[str, codebuild.IProject] = {}

        # Domain layers need the full repo (backend/src/ + layers/) as CodeBuild
        # source. The shared exclude list keeps synth outputs, virtualenvs, and
        # agent/editor state out of the bundle — re-staging a synth-output dir
        # recursively snapshots the repo into itself until ENAMETOOLONG kills
        # the synth (see constants.AssetStaging).
        #
        # Anchored with `repo_path()` rather than `"."`: a relative path is
        # resolved against the PROCESS working directory, so `"."` silently
        # staged whatever directory `cdk` happened to be invoked from. Under the
        # sanctioned invocation that is the repo root and the two are identical;
        # from anywhere else `"."` bundled the wrong tree. The buildspec below
        # stays relative — that path is resolved INSIDE the archive, not on disk.
        self._source_asset = s3_assets.Asset(
            self,
            "DomainLayerSourceAsset",
            path=repo_path(),
            exclude=[
                *AssetStaging.REPO_EXCLUDES,
                # Frontend sources are irrelevant to domain-layer builds.
                "frontend",
                "frontend/**",
                "cdk.out.deploy",
                "cdk.out.deploy/**",
            ],
        )

        # Create placeholder SSM params + CodeBuild projects for each domain layer
        self._placeholder_params: dict[str, list[ssm.StringParameter]] = {}
        for layer_name in LambdaLayers.DOMAIN_LAYER_NAMES:
            domain_name = layer_name.removeprefix("domain-")
            self._create_layer_infrastructure(layer_name, domain_name)

    def _create_layer_infrastructure(self, layer_name: str, domain_name: str) -> None:
        """Create SSM placeholders and CodeBuild projects for one domain layer."""
        safe_name = domain_name.replace("-", "").title()

        # Placeholder SSM parameters — ensures cdk synth works before CodeBuild runs.
        # CodeBuildTriggerConstruct in LayerBuildStack triggers the build during
        # deployment, which overwrites these with real layer ARNs before service
        # stacks deploy. They are collected per layer so the stack can order the
        # trigger AFTER the seed — see `placeholder_parameters_for`.
        params = self._placeholder_params.setdefault(layer_name, [])
        for py_ver in self._python_versions:
            py_short = py_ver.replace(".", "")
            for arch in self._architectures:
                arch_safe = arch.replace("_", "")
                params.append(
                    ssm.StringParameter(
                        self,
                        f"{safe_name}ArnParam-py{py_short}-{arch_safe}",
                        parameter_name=LambdaLayers.SSMPaths.layer_arn(
                            resource_prefix=self._props.resource_prefix,
                            layer_name=layer_name,
                            python_version=py_ver,
                            architecture=arch,
                            environment=self._props.environment,
                        ),
                        string_value="arn:aws:lambda:REGION:PLACEHOLDER:layer:pending:1",
                        description=f"Domain layer {layer_name} ARN (Python {py_ver}, {arch})",
                    )
                )
                # What the published layer was built from; the build overwrites it after
                # publishing. Consumers' CloudFormation Rules read it (see
                # `domain_layer_digest`), so it must exist before any of them deploy.
                params.append(
                    ssm.StringParameter(
                        self,
                        f"{safe_name}SourceDigestParam-py{py_short}-{arch_safe}",
                        parameter_name=LambdaLayers.SSMPaths.layer_source_digest(
                            resource_prefix=self._props.resource_prefix,
                            layer_name=layer_name,
                            python_version=py_ver,
                            architecture=arch,
                            environment=self._props.environment,
                        ),
                        string_value="pending",
                        description=(
                            f"Source digest of the published {layer_name} layer "
                            f"(Python {py_ver}, {arch})"
                        ),
                    )
                )

        # CodeBuild projects — one per python_version × architecture
        for py_ver in self._python_versions:
            for arch in self._architectures:
                config = LayerBuildConfig(
                    layer_name=layer_name,
                    python_version=py_ver,
                    architecture=arch,
                    environment=self._props.environment,
                    resource_prefix=self._props.resource_prefix,
                )
                project = self._create_codebuild_project(config, domain_name)
                key = f"{layer_name}-py{py_ver.replace('.', '')}-{arch}"
                self._projects[key] = project

    def _create_codebuild_project(
        self, config: LayerBuildConfig, domain_name: str
    ) -> codebuild.Project:
        """Create a CodeBuild project for a domain layer variant."""
        build_spec = python_build_spec(
            self,
            python_version=config.python_version,
            source_filename="layers/buildspecs/build-domain-layer.yml",
        )

        source = codebuild.Source.s3(
            bucket=self._source_asset.bucket,
            path=self._source_asset.s3_object_key,
        )

        safe_id = (
            f"{domain_name.replace('-', '').title()}"
            f"Py{config.python_version.replace('.', '')}"
            f"{config.architecture.replace('_', '').title()}"
        )

        role = shared_layer_build_role(
            self,
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            artifact_bucket=self._props.artifact_bucket,
        )
        project = codebuild.Project(
            self,
            f"Build{safe_id}",
            project_name=config.project_name,
            description=(
                f"Build {config.layer_name} layer for "
                f"Python {config.python_version} {config.architecture}"
            ),
            environment=python_build_environment(
                self, python_version=config.python_version, architecture=config.architecture
            ),
            build_spec=build_spec,
            environment_variables={
                "LAYER_NAME": codebuild.BuildEnvironmentVariable(value=config.layer_name),
                "DOMAIN_NAME": codebuild.BuildEnvironmentVariable(value=domain_name),
                "PYTHON_VERSION": codebuild.BuildEnvironmentVariable(value=config.python_version),
                "ARCHITECTURE": codebuild.BuildEnvironmentVariable(value=config.architecture),
                "ENVIRONMENT": codebuild.BuildEnvironmentVariable(value=config.environment),
                "ARTIFACT_BUCKET": codebuild.BuildEnvironmentVariable(
                    value=self._props.artifact_bucket.bucket_name
                ),
                "SITE_PACKAGES_PATH": codebuild.BuildEnvironmentVariable(
                    value=config.site_packages_path
                ),
                "SSM_PATH_PREFIX": codebuild.BuildEnvironmentVariable(value=config.ssm_path_prefix),
                "LAYER_FULL_NAME": codebuild.BuildEnvironmentVariable(value=config.layer_full_name),
                # ~30 layer builds run in parallel and each ends with several
                # `aws ssm put-parameter` calls — retry throttled calls with
                # adaptive backoff instead of failing the build.
                **CodeBuild.aws_cli_retry_env_vars(),
            },
            source=source,
            role=role.without_policy_updates(),
        )
        # Ordered after the role's policy: the trigger builds as soon as this exists.
        project.node.add_dependency(role)

        # Permissions live on the stack's shared layer-build role (held immutably
        # by the project); only the source asset needs granting.
        self._source_asset.grant_read(role)

        return project

    @property
    def build_projects(self) -> dict[str, codebuild.IProject]:
        """All CodeBuild projects keyed by {layer_name}-py{ver}-{arch}."""
        return self._projects

    @property
    def source_asset_hash(self) -> str:
        """Hash of the source asset — used by triggers to detect changes."""
        return self._source_asset.asset_hash

    @staticmethod
    def source_digest_for(layer_name: str) -> str:
        """The digest of what ``layer_name`` packages (see ``domain_layer_digest``)."""
        return domain_layer_source_digest(layer_name.removeprefix("domain-"))

    def placeholder_parameters_for(self, layer_name: str) -> list[ssm.StringParameter]:
        """The seeded placeholder SSM parameters for one domain layer.

        Exposed so the build trigger can be ordered after them. Without that
        edge CloudFormation is free to write the placeholder AFTER CodeBuild has
        published the real ARN, which strands the parameter on
        ``…:layer:pending:1`` — an ARN Lambda rejects at ``CreateFunction``.
        """
        return list(self._placeholder_params.get(layer_name, []))

    def get_project(
        self, layer_name: str, python_version: str = "3.13", architecture: str = "arm64"
    ) -> codebuild.IProject | None:
        """Get a specific CodeBuild project."""
        key = f"{layer_name}-py{python_version.replace('.', '')}-{architecture}"
        return self._projects.get(key)
