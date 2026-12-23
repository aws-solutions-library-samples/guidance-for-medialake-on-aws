"""Connector Build Stack for Media Lake.

Creates CodeBuild infrastructure for building connector Lambda packages:
- S3 bucket for connector artifacts
- DynamoDB table for version catalog
- CodeBuild projects for each registered connector type
- Optional build triggers during deployment

"""

from dataclasses import dataclass, field
from pathlib import Path

from aws_cdk import (
    CfnOutput,
    FileSystem,
    IgnoreMode,
    RemovalPolicy,
    Stack,
)
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3_assets as s3_assets

from constants import CloudWatch, ConnectorBuild
from constructs._cdk import Construct
from constructs.compute.connector_layer import ConnectorLayerConstruct, ConnectorLayerProps
from constructs.domain.connector_build_project import (
    ConnectorBuildProjectConstruct,
    ConnectorBuildProjectProps,
    connector_buildspec_hash,
)
from constructs.domain.connector_versioning import (
    ConnectorVersioningConstruct,
    ConnectorVersioningProps,
)
from constructs.edge.codebuild_trigger import CodeBuildTriggerConstruct, CodeBuildTriggerProps

#: The shared-utilities source a connector's tests import when its version's
#: ``template.yaml`` says ``build.shared_utilities: true``. The connector's runtime
#: receives it as the shared Lambda LAYER (``_parse_lambda_layers`` in the connectors
#: API), never in handler.zip, so the CodeBuild test run needs the canonical source
#: beside the connector.
_SHARED_UTILITIES_SOURCE = [
    "!layers/",
    "!layers/shared-utilities/",
    # The layer's runtime dependencies are declared here; the buildspec installs them
    # into test-deps/ exactly as the layer build bundles them.
    "!layers/shared-utilities/pyproject.toml",
    "!layers/shared-utilities/python/",
    "!layers/shared-utilities/python/shared_utilities/",
    "!layers/shared-utilities/python/shared_utilities/**",
]

_BUILD_OUTPUT_AND_CACHES = [
    "**/__pycache__/",
    "**/*.pyc",
    "**/.pytest_cache/",
    "**/.ruff_cache/",
    "**/package/",
    "**/test-deps/",
    "**/handler.zip",
]


def _builds_with_shared_utilities(source_path: Path) -> bool:
    """Whether the version's ``template.yaml`` asks for the shared-utilities source
    (``build.shared_utilities: true``). The template is the connector's one place to
    say what it needs; the platform keeps no list of types."""
    import yaml

    template_path = source_path / "template.yaml"
    if not template_path.is_file():
        return False
    data = yaml.safe_load(template_path.read_text(encoding="utf-8")) or {}
    build = data.get("build") if isinstance(data, dict) else None
    return bool(isinstance(build, dict) and build.get("shared_utilities") is True)


def _staged_source_exclude(connector_type: str, version: str) -> list[str]:
    """The git-style filter that narrows the repository root to one connector build.

    Everything is excluded, then the connector's own version directory and the
    shared-utilities source are re-included; caches and local build output are
    excluded again last, so a developer's ``package/`` or ``__pycache__`` never
    reaches CodeBuild. The buildspec finds the version directory under
    ``extensions/connectors/<type>/<version>`` itself.
    """
    own = [
        "*",
        "!extensions/",
        "!extensions/connectors/",
        f"!extensions/connectors/{connector_type}/",
        f"!extensions/connectors/{connector_type}/{version}/",
        f"!extensions/connectors/{connector_type}/{version}/**",
    ]
    return [*own, *_SHARED_UTILITIES_SOURCE, *_BUILD_OUTPUT_AND_CACHES]


@dataclass
class ConnectorBuildStackProps:
    """Properties for ConnectorBuildStack.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        removal_policy: Removal policy for resources (default: RETAIN)
        trigger_builds: Whether to trigger CodeBuild during deployment (default: False)
        connector_versions: Dict mapping connector type to the LIST of versions to build
            (most-recent-first). Each version is built + registered as its own deployable
            artifact so rollback targets remain available. See app.py for discovery + the
            ConnectorBuild.MAX_RETAINED_VERSIONS cap.
        connectors_path: Path to connectors source directory (default: extensions/connectors — runtime-deployed per-version connector type workers)

    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    trigger_builds: bool = False
    connector_versions: dict[str, list[str]] = field(default_factory=dict)
    connectors_path: str = "extensions/connectors"
    log_retention: logs.RetentionDays | None = None


class ConnectorBuildStack(Stack):
    """CDK Stack for Connector build infrastructure.

    Creates CodeBuild projects for building and publishing connector Lambda
    packages. Artifacts are stored in S3 and metadata in DynamoDB.

    Includes:
    - ConnectorVersioningConstruct: S3 bucket + DynamoDB table + SSM params
    - ConnectorBuildProjectConstruct: One CodeBuild project per connector type

    When trigger_builds=True, CodeBuild projects are automatically triggered
    during deployment for the specified connector_versions.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ConnectorBuildStackProps | None = None,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        if props is None:
            raise ValueError("ConnectorBuildStackProps is required")
        self._props = props

        # Resolve log retention from config or use default
        self._log_retention = props.log_retention or CloudWatch.days_to_retention(
            CloudWatch.DEFAULT_RETENTION_DAYS
        )

        # Create versioning infrastructure (S3 + DynamoDB + SSM)
        self._versioning = ConnectorVersioningConstruct(
            self,
            "Versioning",
            props=ConnectorVersioningProps(
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                removal_policy=props.removal_policy,
            ),
        )

        # Create source assets per (connector_type, version) so each version builds from its own source
        self._source_assets: dict[tuple[str, str], s3_assets.Asset] = {}
        # Published version identity per (connector_type, version) — hashed over the
        # connector's own content, independent of the wider build context.
        self._source_hashes: dict[tuple[str, str], str] = {}
        if props.trigger_builds and props.connector_versions:
            self._create_source_assets()

        # Create one CodeBuild project per connector type. The project default-sources the
        # newest version's asset; per-version builds override the source (see _trigger_connector_builds)
        # and the project is granted read on every version's asset.
        self._build_projects: dict[str, ConnectorBuildProjectConstruct] = {}
        for connector_type in ConnectorBuild.CONNECTOR_TYPES:
            versions = props.connector_versions.get(connector_type, [])
            default_asset = (
                self._source_assets.get((connector_type, versions[0])) if versions else None
            )
            project = ConnectorBuildProjectConstruct(
                self,
                f"{connector_type.title().replace('-', '')}BuildProject",
                props=ConnectorBuildProjectProps(
                    connector_type=connector_type,
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    artifact_bucket=self._versioning.artifact_bucket,
                    version_table=self._versioning.version_table,
                    source_asset=default_asset,
                ),
            )
            self._build_projects[connector_type] = project
            # Grant the project read on EVERY version's source asset (builds override the source per version).
            for (a_type, _a_ver), asset in self._source_assets.items():
                if a_type == connector_type:
                    asset.grant_read(project.project)

        # Trigger builds if requested
        self._build_triggers: dict[str, CodeBuildTriggerConstruct] = {}
        if props.trigger_builds and props.connector_versions:
            self._trigger_connector_builds()

        # Create connector native layer build (ffprobe, libmagic, etc.)
        self._connector_layer: ConnectorLayerConstruct | None = None
        self._connector_layer_trigger: CodeBuildTriggerConstruct | None = None
        if props.trigger_builds:
            self._connector_layer = ConnectorLayerConstruct(
                self,
                "ConnectorLayer",
                props=ConnectorLayerProps(
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    artifact_bucket=self._versioning.artifact_bucket,
                ),
            )
            self._connector_layer_trigger = CodeBuildTriggerConstruct(
                self,
                "ConnectorLayerBuildTrigger",
                props=CodeBuildTriggerProps(
                    project_name=self._connector_layer.project_name,
                    environment=props.environment,
                    resource_prefix=props.resource_prefix,
                    timeout_minutes=15,
                    source_hash=self._connector_layer.source_asset_hash,
                ),
            )

        # Create outputs
        self._create_outputs()

    def _create_source_assets(self) -> None:
        """Create one S3 source asset per (connector_type, version)."""
        base_path = Path(__file__).parent.parent.parent / self._props.connectors_path

        for connector_type, versions in self._props.connector_versions.items():
            for version in versions:
                source_path = base_path / connector_type / version
                if not source_path.is_dir():
                    # connector_versions is the build contract: every configured
                    # version must produce a rollback artifact. A missing source
                    # dir is a misconfiguration and must fail synth/deploy loudly
                    # rather than silently dropping the version.
                    raise FileNotFoundError(
                        f"Configured connector version source not found: "
                        f"{connector_type}@{version} at {source_path}"
                    )
                safe = version.replace(".", "-")
                asset_id = f"{connector_type.title().replace('-', '')}{safe}Source"
                if _builds_with_shared_utilities(source_path):
                    # The build context is the repository root, filtered to the
                    # version directory and the shared-utilities source its tests
                    # import (see _staged_source_exclude).
                    self._source_assets[(connector_type, version)] = s3_assets.Asset(
                        self,
                        asset_id,
                        path=str(base_path.parents[1]),
                        ignore_mode=IgnoreMode.GIT,
                        exclude=_staged_source_exclude(connector_type, version),
                    )
                else:
                    self._source_assets[(connector_type, version)] = s3_assets.Asset(
                        self,
                        asset_id,
                        path=str(source_path),
                    )
                # The PUBLISHED version identity is hashed over the connector's OWN
                # content only, so the POST_BUILD immutability guard refuses a
                # republish of a version whose source changed and nothing else.
                self._source_hashes[(connector_type, version)] = FileSystem.fingerprint(
                    str(source_path),
                    exclude=[
                        "**/__pycache__/**",
                        "**/*.pyc",
                        "**/.pytest_cache/**",
                        "**/.ruff_cache/**",
                    ],
                )

    def _trigger_connector_builds(self) -> None:
        """Trigger CodeBuild projects to build connectors during deployment.

        One custom resource per (connector type, version), passing VERSION as a
        build environment variable and that version's source as an S3 override.

        """
        props = self._props

        # The Lambda behind these triggers is the stack's shared CodeBuild trigger
        # (CodeBuildTriggerConstruct): one handler and role for every build here,
        # including the connector-layer build. VERSION / SOURCE_HASH and the
        # per-version S3 source travel as StartBuild overrides on each resource.
        for connector_type, versions in self._props.connector_versions.items():
            if connector_type not in self._build_projects:
                continue

            project = self._build_projects[connector_type]
            # Build triggers for the same CodeBuild project must run serially:
            # each trigger Lambda waits up to 15 min for its build, and CloudFormation
            # would otherwise invoke these independent custom resources concurrently,
            # queuing multiple builds on one project and risking deploy timeouts.
            # Different connector types use different projects, so they can still
            # run in parallel.
            previous_trigger: CodeBuildTriggerConstruct | None = None
            for version in versions:
                source_asset = self._source_assets.get((connector_type, version))
                if source_asset is None:
                    continue
                safe = version.replace(".", "-")
                build_hash = (
                    f"{self._source_hashes[(connector_type, version)]}-{connector_buildspec_hash()}"
                )
                # Lambda compute caps these builds at 15 minutes, so the synchronous
                # waiter's ceiling is the build's own.
                trigger = CodeBuildTriggerConstruct(
                    self,
                    f"{connector_type.title().replace('-', '')}{safe}BuildTrigger",
                    props=CodeBuildTriggerProps(
                        project_name=project.project_name,
                        environment=props.environment,
                        resource_prefix=props.resource_prefix,
                        timeout_minutes=15,
                        # Include source hash to trigger rebuild when that version's
                        # source changes.
                        # Build identity = source asset hash + buildspec hash, so a change
                        # to HOW connectors are packaged rebuilds every version too. The
                        # same value is the published SOURCE_HASH (retry idempotence).
                        source_hash=build_hash,
                        environment_variables={
                            "VERSION": version,
                            "SOURCE_HASH": build_hash,
                        },
                        # Per-version S3 source override so one project builds every
                        # version.
                        extra_properties={"Version": version, "ConnectorType": connector_type},
                        source_location=(
                            f"{source_asset.s3_bucket_name}/{source_asset.s3_object_key}"
                        ),
                    ),
                )
                if previous_trigger is not None:
                    trigger.node.add_dependency(previous_trigger)
                # The project's service role is shared between connector types and
                # each project's log-group grant lands in its DefaultPolicy. A build
                # started before that policy is updated cannot write its logs and
                # StartBuild fails (seen deploying the first TAMS version beside S3),
                # so every build waits for the role's policy.
                project_role = project.project.role
                role_policy = (
                    project_role.node.try_find_child("DefaultPolicy")
                    if project_role is not None
                    else None
                )
                if role_policy is not None:
                    trigger.node.add_dependency(role_policy)
                previous_trigger = trigger
                self._build_triggers[f"{connector_type}#{version}"] = trigger

    def _create_outputs(self) -> None:
        """Create CloudFormation outputs."""
        # Output artifact bucket name
        CfnOutput(
            self,
            "ArtifactBucketName",
            value=self._versioning.artifact_bucket.bucket_name,
            description="Connector artifact bucket name",
        )

        # Output version table name
        CfnOutput(
            self,
            "VersionTableName",
            value=self._versioning.version_table.table_name,
            description="Connector version catalog table name",
        )

        # Output CodeBuild project names
        for connector_type, project in self._build_projects.items():
            safe_name = connector_type.title().replace("-", "")
            CfnOutput(
                self,
                f"{safe_name}ProjectName",
                value=project.project_name,
                description=f"CodeBuild project for {connector_type} connector",
            )

    @property
    def versioning(self) -> ConnectorVersioningConstruct:
        """Get the versioning construct."""
        return self._versioning

    @property
    def build_projects(self) -> dict[str, ConnectorBuildProjectConstruct]:
        """Get the build projects by connector type."""
        return self._build_projects

    def get_build_project(self, connector_type: str) -> ConnectorBuildProjectConstruct | None:
        """Get a specific build project by connector type."""
        return self._build_projects.get(connector_type)
