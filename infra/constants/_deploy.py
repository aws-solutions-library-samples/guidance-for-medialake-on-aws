"""Build, pre-deployment validation, and deprovisioning constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

from constants._core import ResourceNames
from constants._infrastructure import DynamoDB
from constants._services.collections import CollectionsService
from constants._services.connectors import ConnectorService
from constants._services.integration import IntegrationService
from constants._services.neptune import NeptuneGraph
from constants._services.reviews import ReviewService
from constants._services.webhooks import WebhooksService

# =============================================================================
# Shared Build-Output Bucket
# =============================================================================


class ArtifactsBucket:
    """The one ``artifacts`` bucket (CoreStack) every build writes its output to.

    Layer packages, connector packages, Node.js Lambda bundles and the node and block
    manifests live under one prefix each, and every grant on the bucket is scoped to its
    own prefix. ``NODES_CONTENT`` is the only prefix a ``BucketDeployment`` may prune.
    """

    #: Name segment for ``ResourceNames.bucket_name``.
    NAME = "artifacts"

    LAYERS_PREFIX = "layers/"
    CONNECTORS_PREFIX = "connectors/"
    NODE_LAMBDAS_PREFIX = "node-lambdas/"
    NODES_CONTENT_PREFIX = "nodes-content/"

    #: Whole-bucket lifecycle: Intelligent-Tiering after this many days...
    INTELLIGENT_TIERING_DAYS = 30
    #: ...and noncurrent versions expire after this many.
    NONCURRENT_VERSION_DAYS = 90

    @staticmethod
    def bucket_name_for(
        environment: str, resource_prefix: str, *, account_id: str, region: str
    ) -> str:
        """Physical name of the artifacts bucket in one account and region."""
        return ResourceNames.bucket_name(
            ArtifactsBucket.NAME,
            environment,
            resource_prefix,
            account_id=account_id,
            region=region,
        )


# =============================================================================
# Node.js Lambda Build Constants
# =============================================================================


class NodeLambdaBuild:
    """Node.js Lambda build service constants."""

    # Build configuration
    BUILD_TIMEOUT_MINUTES = 15

    class SSMPaths:
        """SSM parameter paths for Node.js Lambda build artifacts."""

        @staticmethod
        def artifact_s3_key(
            resource_prefix: str, environment: str, service: str, function: str
        ) -> str:
            """Get SSM path for a Node.js Lambda artifact S3 key.

            Args:
                resource_prefix: Resource prefix from config (e.g., "ml2")
                environment: Deployment environment (dev, staging, prod)
                service: Service name (e.g., "models")
                function: Function name (e.g., "models-api")

            Returns:
                SSM parameter path for the artifact S3 key
            """
            return f"/{resource_prefix}/{environment}/node-lambdas/{service}/{function}/s3-key"

        @staticmethod
        def artifact_hash(
            resource_prefix: str, environment: str, service: str, function: str
        ) -> str:
            """Get SSM path for a Node.js Lambda artifact hash.

            Args:
                resource_prefix: Resource prefix from config (e.g., "ml2")
                environment: Deployment environment (dev, staging, prod)
                service: Service name (e.g., "models")
                function: Function name (e.g., "models-api")

            Returns:
                SSM parameter path for the artifact hash
            """
            return f"/{resource_prefix}/{environment}/node-lambdas/{service}/{function}/s3-hash"

        @staticmethod
        def source_digest(
            resource_prefix: str, environment: str, service: str, function: str
        ) -> str:
            """SSM path for the source digest the function's current artifact was built from.

            Written by the build after it uploads the artifact; read by the service stack's
            freshness Rule (``constructs.compute.node_artifact_digest``).
            """
            return (
                f"/{resource_prefix}/{environment}/node-lambdas/{service}/{function}/source-digest"
            )

        @staticmethod
        def built_at(resource_prefix: str, environment: str, service: str, function: str) -> str:
            """Get SSM path for a Node.js Lambda build timestamp.

            Args:
                resource_prefix: Resource prefix from config (e.g., "ml2")
                environment: Deployment environment (dev, staging, prod)
                service: Service name (e.g., "models")
                function: Function name (e.g., "models-api")

            Returns:
                SSM parameter path for the build timestamp
            """
            return f"/{resource_prefix}/{environment}/node-lambdas/{service}/{function}/built-at"


# =============================================================================
# Connector Build Service Constants
# =============================================================================


class ConnectorBuild:
    """Connector build service constants."""

    # Build/catalog types: one per directory under extensions/connectors/. The one
    # list lives on ConnectorService; this name is kept for the build stack's readers.
    CONNECTOR_TYPES = ConnectorService.CONNECTOR_TYPES

    # Build configuration
    BUILD_TIMEOUT_MINUTES = 20

    # Version retention: how many of the most-recent versions (per connector type) to build
    # + keep as deployable artifacts in the catalog. Older versions remain in the source tree
    # but are not built once they fall outside this window. Bump to retain more rollback targets.
    MAX_RETAINED_VERSIONS = 3

    # Version format pattern
    VERSION_PATTERN = r"^[0-9]+\.[0-9]+\.[0-9]+$"

    class SSMPaths:
        """SSM parameter paths for connector build resources."""

        @staticmethod
        def version_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for connector version table name."""
            return f"/{resource_prefix}/{environment}/connectors/version-table-name"

        @staticmethod
        def version_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for connector version table ARN."""
            return f"/{resource_prefix}/{environment}/connectors/version-table-arn"


# =============================================================================
# Pre-Deployment Validation Constants
# =============================================================================


class DeployConfig:
    """Where the CDK app reads ``deploy-config.yaml`` from.

    The file normally sits at the infra root. Setting :attr:`PATH_ENV` to an absolute
    path points the app at another file, so a test or an operator can synthesize the
    same app for a different Region without overwriting the git-ignored default.
    """

    #: Environment variable holding an absolute path to an alternative deploy config.
    PATH_ENV = "MEDIALAKE_DEPLOY_CONFIG"


class PreDeploymentValidation:
    """Pre-deployment validation constants."""

    # Timeout for cleanup operation (minutes)
    CLEANUP_TIMEOUT_MINUTES = 5

    # Timeout for the residue sweep (minutes). Runs after the log group cleanup in the
    # same state machine, and once on its own for the Delete-time sweep.
    RESIDUE_TIMEOUT_MINUTES = 10

    # Log group patterns to clean up
    # These patterns match CloudWatch Log Groups that may conflict with deployment.
    # Only well-known AWS service prefixes are included — bare prefix ("") is
    # excluded to avoid deleting CDK-generated log groups that belong to active stacks.
    LOG_GROUP_PREFIXES = [
        "/aws/lambda/",  # Lambda function logs
        "/aws/vendedlogs/states/",  # Step Function vended logs
        "/aws/states/",  # Step Function direct logs
    ]

    @staticmethod
    def get_log_group_pattern(resource_prefix: str, environment: str) -> str:
        """Get the base log group pattern for cleanup.

        Args:
            resource_prefix: Resource prefix (e.g., "mlake")
            environment: Deployment environment (dev, staging, prod)

        Returns:
            Log group pattern prefix (e.g., "mlake-dev")
        """
        return f"{resource_prefix}-{environment}"

    @staticmethod
    def get_all_log_group_patterns(resource_prefix: str, environment: str) -> list[str]:
        """Get all log group patterns to search for cleanup.

        Args:
            resource_prefix: Resource prefix (e.g., "ml2")
            environment: Deployment environment (dev, staging, prod)

        Returns:
            List of log group patterns to search
        """
        base_pattern = PreDeploymentValidation.get_log_group_pattern(resource_prefix, environment)
        return [f"{prefix}{base_pattern}" for prefix in PreDeploymentValidation.LOG_GROUP_PREFIXES]

    class SSMPaths:
        """SSM parameter paths for pre-deployment validation resources."""

        @staticmethod
        def state_machine_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for validation state machine ARN."""
            return f"/{resource_prefix}/{environment}/validation/state-machine-arn"

        @staticmethod
        def cleanup_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for cleanup Lambda ARN."""
            return f"/{resource_prefix}/{environment}/validation/cleanup-lambda-arn"

        @staticmethod
        def last_execution_time(resource_prefix: str, environment: str) -> str:
            """Get SSM path for last validation execution timestamp."""
            return f"/{resource_prefix}/{environment}/validation/last-execution-time"


# =============================================================================
# Runtime Resource Deprovision Constants
# =============================================================================


class Deprovision:
    """Runtime resource deprovision (teardown sweeper) constants.

    The DeprovisionStack deploys last and (via reverse dependency order)
    destroys first. On stack ``Delete`` its sweeper Lambda reads
    runtime-resource records from every service DynamoDB table and deletes the
    underlying AWS resources that CloudFormation does not manage.

    """

    # Timeout for the sweep operation (minutes). Generous because it may delete
    # many resources across many services.
    SWEEP_TIMEOUT_MINUTES = 14

    # Residue sweep at teardown start (async custom resource, polled until complete).
    # Seconds between completion polls.
    RESIDUE_QUERY_INTERVAL_SECONDS = 60
    # Total time (minutes) before the framework fails the Delete. Kept below
    # CloudFormation's one hour custom resource limit so the framework always answers.
    RESIDUE_TOTAL_TIMEOUT_MINUTES = 50
    # Time budget (seconds) one residue poll may spend before it reports what is left.
    RESIDUE_BUDGET_SECONDS = 720

    # Sweeper Lambda memory (MB) — enough headroom for large table scans.
    SWEEP_MEMORY_MB = 1024

    # Service DynamoDB table names that may contain runtime-resource records.
    # The sweeper resolves each to a physical table name via
    # ResourceNames.table_name(name, environment, resource_prefix).
    # Add new services here when they register runtime resources.
    #
    # A service missing from this list is silently uncovered: sweep_tables skips
    # tables it cannot read, so its rows are never scanned and its resources are
    # never deleted. Adding the table also requires the ReadDeleteServiceTables
    # grant in DeprovisionService, which is built from this same list.
    SERVICE_TABLE_NAMES = [
        DynamoDB.CONNECTOR_TABLE,  # "connectors"
        "pipelines",
        DynamoDB.AGENTS_TABLE,  # "agents"
        # Integrations registers the external-SFN invoker role, which carries a
        # CloudFormation-managed permissions boundary. Without this entry the
        # role is never swept, the boundary is never cleared, and the boundary
        # policy's own stack cannot be deleted. Also holds integration secrets.
        IntegrationService.INTEGRATIONS_TABLE,  # "integrations"
        # Per-tenant Rekognition face collections — account-level and billed for
        # stored face vectors, so an orphan is a recurring charge.
        NeptuneGraph.ENTITIES_CONTROL_TABLE_NAME,  # "entities-control"
        # Per-review timeout/SLA schedules.
        ReviewService.REVIEWS_TABLE,  # "reviews"
        # Schema archive one-shot schedules (fire up to a grace period out).
        DynamoDB.SCHEMA_TABLE,  # "schema"
        # S3 Vector indexes. These BLOCK the vector bucket's CloudFormation delete
        # rather than merely leaking, so this entry is load-bearing for teardown
        # succeeding at all, not just for tidiness.
        DynamoDB.CONFIG_TABLE,  # "config"
        # Per-tenant Bedrock managed Knowledge Bases and their data sources, registered
        # by the Search provisioning worker. Account-level, billed for vectors and every
        # ingestion job, and each holds a reference to the CDK-owned KB service role —
        # an unswept KB leaves that role undeletable.
        DynamoDB.SEARCH_CONFIG_TABLE,  # "search-config"
        # Webhook endpoint signing secrets (created by the webhooks API at runtime).
        WebhooksService.TABLE,  # "webhooks"
        # Runtime model resources (SageMaker models, endpoint configs, endpoints,
        # scaling targets, alarms) registered by the deploy_model worker as PLATFORM
        # rows. A live endpoint bills per
        # instance-hour, so an unswept one is the most expensive orphan the platform
        # can leave behind. ModelRuntime.TABLE_NAME.
        "models-runtime",
        # Reference-library provider resources (a Higgsfield custom reference, an
        # ElevenLabs voice) registered by the Models service per prepared collection.
        # They live on the provider's platform under the
        # tenant's key and bill or take quota there; the sweeper deletes them with that
        # key, which is why they are ordered before the Integration secrets.
        DynamoDB.MODELS_CATALOG_TABLE,  # "models-catalog"
        # One-shot purge schedules for deleted collection roots, created by the API at
        # runtime in the collections purge Scheduler group and registered here. An
        # unswept schedule fires into a queue that no longer exists.
        CollectionsService.COLLECTIONS_TABLE,  # "collections-v2"
    ]

    @staticmethod
    def service_table_names(environment: str, resource_prefix: str) -> list[str]:
        """Resolve the physical service table names to sweep.

        Args:
            environment: Deployment environment (dev, staging, prod).
            resource_prefix: Resource prefix (e.g., "mlake").

        Returns:
            List of physical DynamoDB table names.
        """
        return [
            ResourceNames.table_name(name, environment, resource_prefix)
            for name in Deprovision.SERVICE_TABLE_NAMES
        ]

    class SSMPaths:
        """SSM parameter paths for deprovision resources."""

        @staticmethod
        def sweeper_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the sweeper Lambda ARN."""
            return f"/{resource_prefix}/{environment}/deprovision/sweeper-lambda-arn"
