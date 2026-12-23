"""Connector service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Connector Service Constants
# =============================================================================


class ConnectorService:
    """Connector Service constants for storage connection management."""

    # Registered connector package types (directories under extensions/connectors/).
    CONNECTOR_TYPES = ["s3", "tams", "box", "gcs", "azure-blob"]

    #: The asynchronous provisioning worker's function name (after ``{prefix}-{env}-``).
    #: The connectors API dispatches webhook activation and deactivation to it by name.
    PROVISIONING_WORKER_FUNCTION: str = "connector-provisioning"

    @staticmethod
    def provisioning_worker_function_name(resource_prefix: str, environment: str) -> str:
        """``{prefix}-{env}-connector-provisioning``."""
        return f"{resource_prefix}-{environment}-{ConnectorService.PROVISIONING_WORKER_FUNCTION}"

    # Connector statuses
    STATUS_ACTIVE = "active"
    STATUS_INACTIVE = "inactive"
    STATUS_ERROR = "error"
    STATUS_SYNCING = "syncing"
    STATUS_DELETED = "deleted"
    VALID_STATUSES = [STATUS_ACTIVE, STATUS_INACTIVE, STATUS_ERROR, STATUS_SYNCING]

    # Prefix filter modes
    FILTER_MODE_WHITELIST = "whitelist"
    FILTER_MODE_BLACKLIST = "blacklist"

    # Deduplication strategies
    DEDUP_LINK_AUTO = "link_auto_accept"
    DEDUP_LINK_REVIEW = "link_and_review"
    DEDUP_INDEPENDENT = "independent_copy"
    DEDUP_PREVENT = "prevent"
    VALID_DEDUP_STRATEGIES = [DEDUP_LINK_AUTO, DEDUP_LINK_REVIEW, DEDUP_INDEPENDENT, DEDUP_PREVENT]

    # DLQ configuration
    MAX_RECEIVE_COUNT = 3
    DLQ_ALARM_THRESHOLD = 10

    # SQS configuration
    INGESTION_BATCH_SIZE = 10
    VISIBILITY_TIMEOUT_MULTIPLIER = 6  # 6x Lambda timeout

    # Lambda concurrency
    DEFAULT_LAMBDA_CONCURRENCY = 10
    MIN_LAMBDA_CONCURRENCY = 1
    MAX_LAMBDA_CONCURRENCY = 100

    # Sync configuration
    DEFAULT_FULL_SYNC_SCHEDULE = "0 2 * * 0"  # Weekly Sunday 2 AM

    # Health check
    HEALTH_CHECK_INTERVAL_MINUTES = 5

    # Human Review
    HUMAN_REVIEW_TTL_DAYS = 90

    # Classification
    HEADER_READ_BYTES = 524288  # 512KB
    MAX_PROBE_BYTES = 1048576  # 1MB
    FFPROBE_TIMEOUT_SECONDS = 5

    # Quota check fallback policies
    QUOTA_FALLBACK_ASSUME_OK = "assume_ok"
    QUOTA_FALLBACK_FAIL_SAFE = "fail_safe"

    # Circuit breaker
    CIRCUIT_FAILURE_THRESHOLD = 5
    CIRCUIT_RECOVERY_TIMEOUT_SECONDS = 30

    # Rate limits
    READ_RATE_LIMIT = 100  # requests/second
    WRITE_RATE_LIMIT = 20  # requests/second
    SYNC_RATE_LIMIT_PER_MINUTE = 1
    DLQ_BULK_RATE_LIMIT_PER_MINUTE = 5

    # Previous versions history
    MAX_PREVIOUS_VERSIONS = 10

    # -- Per-connector runtime roles -------------
    #: Boundary template, repo-root relative. It sits beside the provisioner that
    #: creates the roles so backend tests check every inline policy against it.
    ROLE_BOUNDARY_TEMPLATE = "backend/src/connectors/api/connector_role_boundary.json"
    #: Env var carrying the boundary ARN to the connectors API and provisioning worker.
    ROLE_BOUNDARY_ENV = "CONNECTOR_ROLE_BOUNDARY_ARN"
    #: Env vars that let the provisioner refuse to write a connector role that reaches a
    #: platform bucket: the platform bucket ARN patterns (comma-separated, the same list
    #: the boundary excludes) and the one platform bucket a connector may watch, the
    #: managed intake connector's uploads bucket. Both are required; the provisioner
    #: raises when either is missing rather than writing a role without the check.
    PLATFORM_BUCKET_PATTERNS_ENV = "PLATFORM_BUCKET_ARN_PATTERNS"
    MANAGED_INTAKE_BUCKET_ENV = "MANAGED_INTAKE_BUCKET"
    #: Names the connectors API function's environment must NOT carry. That environment is
    #: at Lambda's 4 KB limit, which Lambda enforces only when the function is created (the
    #: first live deploy with these four failed there by 32 bytes). The service reads the
    #: first two from SSM (``backend/src/connectors/infra/deployment_facts.py``): the key a
    #: landing bucket's default encryption names (the core key, ``SSMPaths.core_kms_key_arn``)
    #: and the account's AWS outbound identity federation issuer address
    #: (``SSMPaths.outbound_oidc_issuer``, written only when
    #: ``connectors.outbound_identity_federation`` is on). The last two have defaults in the
    #: API's own code (the same values as below). Each name still works as an override when
    #: someone sets it by hand, which is why they are listed.
    LANDING_BUCKET_KMS_KEY_ENV = "LANDING_BUCKET_KMS_KEY_ARN"
    OUTBOUND_OIDC_ISSUER_ENV = "OUTBOUND_OIDC_ISSUER_URL"
    TEMPLATE_REPO_ENV = "CONNECTOR_TEMPLATE_REPO"
    TEMPLATE_REF_ENV = "CONNECTOR_TEMPLATE_REF"
    #: Where a customer reads a type's template from, for the setup view
    #: (``GET /connectors/{id}/setup``): the public repository and the ref to read. The
    #: API's defaults (``routes/manage_setup.py``) are these values; a test keeps them equal.
    DEFAULT_TEMPLATE_REPO = "aws-solutions-library-samples/guidance-for-medialake-on-aws"
    DEFAULT_TEMPLATE_REF = "v2-beta"
    #: Bucket actions the provisioner calls to make (and, on a failed create, delete) a
    #: landing bucket; granted on ``{prefix}-{env}-connector-*`` only.
    LANDING_BUCKET_ACTIONS = (
        "s3:CreateBucket",
        "s3:DeleteBucket",
        "s3:PutBucketVersioning",
        "s3:PutEncryptionConfiguration",
        "s3:PutBucketPublicAccessBlock",
        "s3:PutBucketPolicy",
        "s3:PutBucketTagging",
        "s3:PutLifecycleConfiguration",
        "s3:PutBucketNotification",
    )
    #: IAM ``?`` matches exactly one character: eight of them match the connector
    #: short id (``SHORT_ID_LENGTH`` in ``backend/src/connectors/domain/naming.py``),
    #: so CDK names such as ``connector-sync-batch-role`` or
    #: ``connector-sync-engine`` stay outside the API's reach.
    SHORT_ID_PATTERN = "????????"

    @staticmethod
    def role_boundary_name(resource_prefix: str, environment: str) -> str:
        """Managed-policy name of the per-connector role boundary."""
        return f"{resource_prefix}-{environment}-connector-role-boundary"

    @classmethod
    def runtime_role_name_pattern(cls, resource_prefix: str, environment: str) -> str:
        """IAM name pattern of every per-connector role: ``…-connector-????????-role``."""
        return f"{resource_prefix}-{environment}-connector-{cls.SHORT_ID_PATTERN}-role"

    @classmethod
    def runtime_function_name_pattern(cls, resource_prefix: str, environment: str) -> str:
        """Name pattern of every per-connector ingest Lambda: ``…-connector-????????-ingest``."""
        return f"{resource_prefix}-{environment}-connector-{cls.SHORT_ID_PATTERN}-ingest"

    @classmethod
    def runtime_poll_function_name_pattern(cls, resource_prefix: str, environment: str) -> str:
        """Name pattern of every poll connector's worker Lambda (a live-source type, which
        has no queue): ``…-connector-????????-poll``."""
        return f"{resource_prefix}-{environment}-connector-{cls.SHORT_ID_PATTERN}-poll"

    @classmethod
    def runtime_worker_function_name_pattern(cls, resource_prefix: str, environment: str) -> str:
        """Name pattern of the extra worker functions a type declares (a Box connector's
        copy function): ``…-connector-????????-fn-*``."""
        return f"{resource_prefix}-{environment}-connector-{cls.SHORT_ID_PATTERN}-fn-*"

    # DynamoDB table names
    CONNECTORS_TABLE = "connectors"
    HUMAN_REVIEW_TABLE = "connector-human-review"
    SYNC_JOB_TABLE = "connector-sync-jobs"

    # Event source
    EVENT_SOURCE = "media-lake.connectors"

    # Event types
    class EventTypes:
        """Connector Service event types."""

        CONNECTOR_CREATED = "ConnectorCreated"
        CONNECTOR_UPDATED = "ConnectorUpdated"
        CONNECTOR_DELETED = "ConnectorDeleted"
        CONNECTOR_STATUS_CHANGED = "ConnectorStatusChanged"
        CONNECTOR_SYNC_STARTED = "ConnectorSyncStarted"
        CONNECTOR_SYNC_COMPLETED = "ConnectorSyncCompleted"
        CONNECTOR_SYNC_FAILED = "ConnectorSyncFailed"
        CONNECTOR_HEALTH_CHANGED = "ConnectorHealthChanged"
        # The version retention in force changed; the audit record.
        CONNECTOR_VERSION_RETENTION_CHANGED = "ConnectorVersionRetentionChanged"
        CONNECTOR_VERSION_UPGRADED = "ConnectorVersionUpgraded"
        CONNECTOR_VERSION_ROLLED_BACK = "ConnectorVersionRolledBack"
        CONNECTOR_VERSION_UPGRADE_FAILED = "ConnectorVersionUpgradeFailed"
        OBJECT_INGESTED = "ObjectIngested"
        ASSET_DELETED = "AssetDeleted"
        ASSET_FILE_DELETE_MARKER_CREATED = "AssetFileDeleteMarkerCreated"
        ASSET_STORAGE_CLASS_CHANGED = "AssetStorageClassChanged"
        ASSET_RESTORE_INITIATED = "AssetRestoreInitiated"
        ASSET_RESTORE_COMPLETED = "AssetRestoreCompleted"
        ASSET_RESTORE_EXPIRED = "AssetRestoreExpired"
        ASSET_TAGS_SYNCED = "AssetTagsSynced"
        ASSET_DATA_LOSS = "AssetDataLoss"
        HUMAN_REVIEW_REQUIRED = "HumanReviewRequired"
        HUMAN_REVIEW_RESOLVED = "HumanReviewResolved"
        DLQ_EVENT_REPLAYED = "DLQEventReplayed"
        DLQ_EVENT_DISCARDED = "DLQEventDiscarded"
        REPLICATION_FAILED = "ReplicationFailed"

    # Error codes
    class ErrorCodes:
        """Connector Service error codes."""

        CONNECTOR_NOT_FOUND = "CONNECTOR_NOT_FOUND"
        CONNECTOR_INACTIVE = "CONNECTOR_INACTIVE"
        BUCKET_ACCESS_DENIED = "BUCKET_ACCESS_DENIED"
        BUCKET_NOT_FOUND = "BUCKET_NOT_FOUND"
        PREFIX_FILTER_REJECTED = "PREFIX_FILTER_REJECTED"
        QUOTA_EXCEEDED = "QUOTA_EXCEEDED"
        RATE_LIMITED = "RATE_LIMITED"
        DUPLICATE_DETECTED = "DUPLICATE_DETECTED"
        ASSET_NOT_FOUND = "ASSET_NOT_FOUND"
        ASSET_SERVICE_ERROR = "ASSET_SERVICE_ERROR"
        STORAGE_CLASS_UNKNOWN = "STORAGE_CLASS_UNKNOWN"
        INTERNAL_ERROR = "INTERNAL_ERROR"

    # Retryable error codes
    RETRYABLE_ERRORS = {
        ErrorCodes.QUOTA_EXCEEDED,
        ErrorCodes.RATE_LIMITED,
        ErrorCodes.ASSET_SERVICE_ERROR,
        ErrorCodes.INTERNAL_ERROR,
    }

    # Storage class mapping
    STORAGE_CLASS_MAP = {
        "STANDARD": "active",
        "STANDARD_IA": "active",
        "ONEZONE_IA": "active",
        "INTELLIGENT_TIERING": "active",
        "GLACIER": "archived",
        "GLACIER_IR": "archived",
        "DEEP_ARCHIVE": "deep-archived",
    }

    # Major type enum for classification
    MAJOR_TYPES = [
        "video",
        "audio",
        "image",
        "document",
        "archive",
        "project",
        "package",
        "metadata",
        "other",
    ]

    # Severity levels for human review
    SEVERITY_CRITICAL = "CRITICAL"
    SEVERITY_HIGH = "HIGH"
    SEVERITY_MEDIUM = "MEDIUM"
    SEVERITY_LOW = "LOW"

    class SSMPaths:
        """SSM parameter paths for Connector Service resources."""

        @staticmethod
        def outbound_oidc_issuer(resource_prefix: str, environment: str) -> str:
            """The account's outbound OIDC issuer address; exists only when
            ``connectors.outbound_identity_federation`` is on. The connectors service
            derives the same path (``deployment_facts.outbound_oidc_issuer_parameter``)."""
            return f"/{resource_prefix}/{environment}/connectors/outbound-oidc-issuer"

        @staticmethod
        def connectors_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for connectors table name."""
            return f"/{resource_prefix}/{environment}/connectors/connectors-table-name"

        @staticmethod
        def connectors_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for connectors table ARN."""
            return f"/{resource_prefix}/{environment}/connectors/connectors-table-arn"

        @staticmethod
        def human_review_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for human review table name."""
            return f"/{resource_prefix}/{environment}/connectors/human-review-table-name"

        @staticmethod
        def human_review_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for human review table ARN."""
            return f"/{resource_prefix}/{environment}/connectors/human-review-table-arn"

        @staticmethod
        def api_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for connectors API Lambda ARN."""
            return f"/{resource_prefix}/{environment}/connectors/api-lambda-arn"

        @staticmethod
        def ingest_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for shared ingest Lambda ARN."""
            return f"/{resource_prefix}/{environment}/connectors/ingest-lambda-arn"

        @staticmethod
        def provisioning_worker_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the asynchronous provisioning worker Lambda ARN.

            Published so a seeder can fire provisioning without a cross-stack
            dependency on this stack for a function NAME.
            """
            return f"/{resource_prefix}/{environment}/connectors/provisioning-worker-arn"

        @staticmethod
        def sync_job_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for sync job table name."""
            return f"/{resource_prefix}/{environment}/connectors/sync-job-table-name"

        @staticmethod
        def sync_job_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for sync job table ARN."""
            return f"/{resource_prefix}/{environment}/connectors/sync-job-table-arn"

        @staticmethod
        def sync_engine_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for sync engine Lambda ARN."""
            return f"/{resource_prefix}/{environment}/connectors/sync-engine-lambda-arn"

        @staticmethod
        def sync_relay_queue_url(resource_prefix: str, environment: str) -> str:
            """Get SSM path for sync relay queue URL."""
            return f"/{resource_prefix}/{environment}/connectors/sync-relay-queue-url"

        @staticmethod
        def sync_relay_queue_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for sync relay queue ARN."""
            return f"/{resource_prefix}/{environment}/connectors/sync-relay-queue-arn"

        @staticmethod
        def health_sns_topic_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for health transition SNS topic ARN."""
            return f"/{resource_prefix}/{environment}/connectors/health-sns-topic-arn"

        @staticmethod
        def connector_layer_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for consolidated connector Lambda layer ARN."""
            return f"/{resource_prefix}/{environment}/connectors/connector-layer/arn"
