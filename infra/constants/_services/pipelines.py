"""Pipelines service constants.

Generated from the former monolithic ``constants.py`` (see ``constants/__init__``).
Edit the class here; it is re-exported from the ``constants`` package unchanged.
"""

from __future__ import annotations

# =============================================================================
# Pipelines Service Constants
# =============================================================================


class PipelinesService:
    """Pipelines Service constants for pipeline orchestration and execution."""

    # DynamoDB table names
    PIPELINES_TABLE = "pipelines"
    EXECUTIONS_TABLE = "pipeline-executions"
    # Compound-trigger observations, eligibility and start leases (one row per
    # pipeline x trigger x asset). Its own table rather than rows in the
    # executions table: the execution stream consumers accept EXEC# keys only,
    # and the trigger worker's role must not be able to write execution rows.
    TRIGGER_STATE_TABLE = "pipeline-trigger-state"
    #: Sparse index of trigger rows that still have a start to make (pipeline state); the trigger reconciler queries it instead of scanning a table
    #: that also holds pipeline state rows.
    TRIGGER_STATE_OPEN_INDEX = "OPEN"

    # Canonical-event queue for the journal-first Playback pipeline (Playback
    # Playback pipeline): sfn_events_ingest + execution_event_processor + the stream
    # dispatcher produce; the Event Journal Writer is the sole consumer.
    PLAYBACK_EVENTS_QUEUE = "pipe-playback-events"

    # Per-pipeline dead-letter queue for TERMINAL step failures (class-routed).
    # SELF-CONTAINED to the pipeline: the deploy worker's provisioner creates
    # {resource_prefix}-{env}-pipe-{pipelineId}-step-dlq at deploy and tears it
    # down on undeploy (recorded on the ResourceManifest). execution_event_
    # processor resolves the URL from the manifest and enqueues one record per
    # FAILED step, tagged with error_class + disposition (auto_redrive /
    # human_review). This suffix is the shared contract between the provisioner
    # (naming) and the processor's IAM grant (arn pattern *-step-dlq).
    STEP_FAILURE_DLQ_SUFFIX = "step-dlq"

    # EventBridge event source
    EVENT_SOURCE = "media-lake.pipelines"
    #: Seconds the batch settlement consumer waits (in-process, once per batch) after
    #: the LAST terminal run before it reads what the runs produced: the produced-asset
    #: ingest is eventually consistent.
    BATCH_SETTLEMENT_GRACE_SECONDS = 20

    # CloudWatch metrics namespace
    METRICS_NAMESPACE = "PostPipeline"

    # CloudWatch metrics namespace for individual NODE executions, emitted by
    # the node middleware (POWERTOOLS_METRICS_NAMESPACE default in
    # layers/node-middleware-python/.../decorator.py and its JS twin). Distinct
    # from METRICS_NAMESPACE above, which is the service's own namespace.
    #
    # Named here because it is now an IAM-relevant value: Lambda-tier nodes
    # emit EMF to stdout and need no permission, but container-tier nodes must
    # call cloudwatch:PutMetricData, and that grant is scoped by a
    # cloudwatch:namespace condition on exactly this string.
    NODE_METRICS_NAMESPACE = "MediaLake/Nodes"

    # FGAC category for OpenSearch
    FGAC_CATEGORY = "pipelines"

    # OpenSearch index names. Execution search reads the Playback STATE alias
    # (backend/src/pipelines/infra/playback_mappings.py); the legacy
    # ml-pipeline-executions index is deleted.
    OPENSEARCH_PIPELINES_INDEX = "ml-pipelines"
    OPENSEARCH_PIPELINES_ALIAS = "ml-pipelines-active"

    # CloudWatch log retention (days)
    DEFAULT_LOG_RETENTION_DAYS = 30

    # Retention for the log groups of runtime-provisioned per-pipeline node and
    # trigger Lambdas. Fallback for ``pipelines.step_log_retention_days`` in the
    # config system; 0 means never expire. This single value is applied to the
    # log groups by the Deploy Lambda AND reported by the step-logs API, so an
    # aged-out step reads as "logs expired" instead of as a step that produced
    # no output. Must stay in sync with ``_DEFAULT_RETENTION_DAYS`` in
    # ``backend/src/pipelines/api/routes/get_step_logs.py``, which is the
    # fallback used when the env var is absent.
    DEFAULT_STEP_LOG_RETENTION_DAYS = 30

    # Whether each runtime-provisioned state machine writes its execution
    # history to a per-pipeline vended CloudWatch log group, which the
    # step-lifecycle ingest subscribes to. Fallback for
    # ``pipelines.sfn_logging_enabled`` in the config system.
    #
    # This is a switch rather than a constant on purpose: attaching a
    # ``loggingConfiguration`` is the only part of pipeline provisioning that can
    # fail ``CreateStateMachine`` itself, which would block EVERY pipeline
    # deploy — not just observability. Setting it false restores the previous
    # deploy path exactly, with no code rollback. Per-step lifecycle then arrives
    # only via ``execution_event_processor`` on execution-status change.
    DEFAULT_SFN_LOGGING_ENABLED = True

    # Lambda concurrency settings
    DEFAULT_LAMBDA_CONCURRENCY = 10
    MIN_LAMBDA_CONCURRENCY = 1
    MAX_LAMBDA_CONCURRENCY = 100

    # DLQ configuration. Exhausted messages are escalated to the platform
    # failed-message store by the shared DLQ escalator, so there is no
    # pipelines-owned DLQ table, redrive schedule or backoff ladder here.
    MAX_RECEIVE_COUNT = 3
    DLQ_VISIBILITY_TIMEOUT_SECONDS = 300  # 5 minutes
    DLQ_ALARM_THRESHOLD = 10

    # Runtime-provisioned per-pipeline trigger Lambdas publish their EMF metrics to
    # ``{prefix}-{env}/<this>``, with no dimensions. Mirrors
    # backend/src/pipelines/workers/deploy_pipeline/handler.py::_trigger_metrics_namespace
    # (backend and infra cannot import each other).
    TRIGGER_METRICS_NAMESPACE_SUFFIX = "Pipelines"
    # An ordered trigger record (TAMS store events) that reached a trigger's STANDARD
    # queue while the pipeline's ordered route is an EventsV2 FIFO subscriber. The
    # trigger acks it without a run, so if it was published to the classic bus only it
    # is lost. Each occurrence alarms; the trigger's WARNING log names its
    # deduplication_id, group and connector for a republish.
    TRIGGER_ORDERED_RECORD_IGNORED_METRIC = "TriggerOrderedRecordIgnored"
    TRIGGER_ORDERED_RECORD_IGNORED_ALARM = "pipeline-trigger-ordered-record-ignored"
    # Single flight (pipeline): a start held behind its state group's
    # running execution past the hold budget (run timeout + 5 min) is rejected. A
    # pipeline that relies on a last event (an hour's completion) loses that event's
    # work unless a backstop covers it, so every occurrence alarms.
    TRIGGER_SINGLE_FLIGHT_EXPIRED_METRIC = "TriggerSingleFlightExpired"
    TRIGGER_SINGLE_FLIGHT_EXPIRED_ALARM = "pipeline-trigger-single-flight-expired"
    # The live-hour finalize backstop (pipeline). The nodes of
    # live-hour-interviews-incremental publish these as EMF in NODE_METRICS_NAMESPACE with
    # the dimension LIVE_HOUR_METRICS_DIMENSION = "{prefix}-{env}", so one alarm per metric
    # covers every installed pipeline of the deployment. Each occurrence alarms: a re-drive
    # means a lost or failing finalize, a forced close means interviews were closed with
    # what was analysed, and an abandoned hour is one no run will finish.
    LIVE_HOUR_METRICS_DIMENSION = "Deployment"
    LIVE_HOUR_FINALIZE_ALARMS: tuple[tuple[str, str, str], ...] = (
        (
            "LiveHourFinalizeRedriven",
            "live-hour-finalize-redriven",
            "The hourly finalize sweep of a live-hour interviews pipeline re-drove an hour "
            "whose completion never finalized it (a lost or failing finalize). Find "
            "'live-hour-advance-prepare: sweep' in the pipeline's classify logs.",
        ),
        (
            "LiveHourFinalizeForceClosed",
            "live-hour-finalize-force-closed",
            "A live hour was closed without a model (dimension reason: stalled source or "
            "finalize_failed after 3 attempts); its interviews are final with what was "
            "analysed. Find 'LiveHourFinalizeForceClosed' in the pipeline's ack logs.",
        ),
        (
            "LiveHourFinalizeAbandoned",
            "live-hour-finalize-abandoned",
            "A live hour failed 6 finalize attempts and is no longer re-driven; its state "
            "expires with the pipeline state TTL. Find 'LiveHourFinalizeAbandoned' in the "
            "pipeline's classify logs.",
        ),
    )
    # Step-failure DLQ auto-redrive alarms (per 5 minutes). Each execution is
    # capped at domain.step_dlq.MAX_AUTO_REDRIVES redrives, so a sustained count
    # above these means many failing executions, or a regressed cap.
    STEP_DLQ_AUTO_REDRIVE_ALARM_THRESHOLD = 30  # all pipelines
    STEP_DLQ_PIPELINE_REDRIVE_ALARM_THRESHOLD = 10  # busiest single pipeline
    # GetExecutionHistory pages read by the execution event processor per 5
    # minutes. A terminal read normally costs one page; the 2026-11 redrive loop
    # ran at about 1,000 pages a minute.
    SFN_HISTORY_PAGES_ALARM_THRESHOLD = 1500

    # Pipeline trigger artifact version
    TRIGGER_ARTIFACT_VERSION = "v1.0.0"

    # Execution TTL (seconds) — 90 days
    EXECUTION_TTL_DAYS = 90
    EXECUTION_TTL_SECONDS = EXECUTION_TTL_DAYS * 86400  # 7_776_000

    # Node preview delivery: execution-scoped
    # signed URLs are SHORT-LIVED by design — never public or long-lived.
    PREVIEW_URL_TTL_SECONDS = 300  # 5 minutes
    # Artifacts at or below this size are streamed inline (text/JSON);
    # larger payloads get a presigned URL instead.
    PREVIEW_INLINE_MAX_BYTES = 64 * 1024  # 64 KiB

    # Auth modes
    AUTH_MODE_RBAC = "RBAC"  # V1.0 — static role→permission mapping
    AUTH_MODE_AVP = "AVP"  # V1.1 — Amazon Verified Permissions / Cedar

    # Pipeline graph limits
    MAX_NODES = 100
    MAX_EDGES = 200
    MAX_PIPELINE_NAME_LENGTH = 128
    MAX_ALIAS_LENGTH = 32

    # ASL size limit (bytes)
    MAX_ASL_SIZE_BYTES = 256 * 1024  # 256 KB

    # Max concurrent executions per pipeline (default)
    DEFAULT_MAX_CONCURRENT_EXECUTIONS = 40

    # Retry policy defaults
    DEFAULT_RETRY_MAX_ATTEMPTS = 3
    DEFAULT_RETRY_BACKOFF_RATE = 2.0
    DEFAULT_RETRY_INTERVAL_SECONDS = 2
    DEFAULT_RETRY_TIMEOUT_SECONDS = 300

    # Circuit breaker defaults (V1.1)
    CIRCUIT_FAILURE_THRESHOLD = 5
    CIRCUIT_COOLDOWN_SECONDS = 30
    CIRCUIT_MAX_BACKOFF_MULTIPLIER = 16

    # Deployment stages (matches DeploymentStatus enum in domain/models.py)
    class DeploymentStages:
        """Pipeline deployment lifecycle stages."""

        DRAFT = "DRAFT"
        INITIALIZING = "INITIALIZING"
        VALIDATING = "VALIDATING"
        CREATING_RESOURCES = "CREATING_RESOURCES"
        PROCESSING_NODES = "PROCESSING_NODES"
        BUILDING_ASL = "BUILDING_ASL"
        CREATING_STATE_MACHINE = "CREATING_STATE_MACHINE"
        CREATING_EVENT_RULES = "CREATING_EVENT_RULES"
        FINALIZING = "FINALIZING"
        DEPLOYED = "DEPLOYED"
        FAILED = "FAILED"
        DELETING = "DELETING"
        PAUSED = "PAUSED"

        @classmethod
        def all_stages(cls) -> list[str]:
            """Return all deployment stages."""
            return [
                cls.DRAFT,
                cls.INITIALIZING,
                cls.VALIDATING,
                cls.CREATING_RESOURCES,
                cls.PROCESSING_NODES,
                cls.BUILDING_ASL,
                cls.CREATING_STATE_MACHINE,
                cls.CREATING_EVENT_RULES,
                cls.FINALIZING,
                cls.DEPLOYED,
                cls.FAILED,
                cls.DELETING,
                cls.PAUSED,
            ]

    # Resource naming patterns for runtime-created resources
    class ResourceNaming:
        """Naming patterns for runtime-provisioned pipeline resources.

        These MIRROR the names produced at runtime by the pipeline provisioner
        (``backend/src/pipelines/infra/provisioner.py``). The provisioner is the
        source of truth: it routes every name through
        ``shared_utilities.resource_naming`` so the result always satisfies the
        target service's character-set and length limits (e.g. EventBridge rule
        names and target IDs must be <= 64 chars, IAM roles <= 64, SQS <= 80).

        The patterns here exist so infrastructure code (IAM ``pipe-*`` resource
        scoping, docs) stays aligned with runtime. Keep them in sync with the
        provisioner. Note: because this module is CDK-side it cannot import the
        Lambda ``shared_utilities`` layer, so these return the *unbounded*
        pattern — callers that need a guaranteed-valid name at runtime must use
        the provisioner/shared helpers, not these strings.

        Friendly names: the runtime provisioner now embeds the pipeline's
        human-readable name into every per-pipeline resource for console
        identification, e.g.
        ``{prefix}-{env}-pipeline-{friendly-slug}-{uid}`` for the state machine
        and ``{prefix}-{env}-pipe-{friendly-slug}-{uid}[-{suffix}]`` for
        Lambdas/queues/rules (see
        ``shared_utilities.resource_naming.build_pipeline_resource_name``). The
        ``{prefix}-{env}-pipeline-`` / ``{prefix}-{env}-pipe-`` HEADS are
        unchanged, so the IAM globs scoped to them still match; only the
        middle/id portion differs from the id-only strings returned here.
        """

        @staticmethod
        def pipeline_sfn_name(resource_prefix: str, environment: str, pipeline_id: str) -> str:
            """Name for per-pipeline Step Functions state machine (<= 80 chars).

            Runtime (the provisioner) embeds the pipeline's friendly name for
            console identification, yielding
            ``{prefix}-{env}-pipeline-{friendly-slug}-{uid}``. This CDK-side
            mirror cannot import the Lambda layer (nor does it have the friendly
            name), so it returns the id-form the IAM glob is scoped to. The
            load-bearing ``{prefix}-{env}-pipeline-`` head is identical in both.
            """
            return f"{resource_prefix}-{environment}-pipeline-{pipeline_id}"

        @staticmethod
        def pipeline_lambda_name(
            resource_prefix: str, environment: str, pipeline_id: str, node_alias: str
        ) -> str:
            """Name for per-node Lambda function (<= 64 chars).

            Uses a short 8-char slice of the pipeline id (the full 36-char UUID
            overflows the 64-char Lambda limit once prefix/env/alias are added).
            """
            return f"{resource_prefix}-{environment}-pipe-{pipeline_id[:8]}-{node_alias}"

        @staticmethod
        def pipeline_role_name(resource_prefix: str, environment: str, pipeline_id: str) -> str:
            """Name for per-pipeline IAM execution role (<= 64 chars)."""
            return f"{resource_prefix}-{environment}-pipe-role-{pipeline_id}"

        @staticmethod
        def async_router_role_name(resource_prefix: str, environment: str) -> str:
            """Name for the AsyncJobCompletionRouter Lambda execution role (<= 64 chars).

            Unlike the other patterns in this class this role is CDK-managed
            (created in ``AsyncJobInfra``), not runtime-provisioned. It is
            explicitly named so the pipeline-data bucket policy can exempt it
            from the untagged-principal deny by EXACT ARN. A CloudFormation
            auto-generated role name gets truncated to IAM's 64-char cap,
            which silently breaks any glob written against it (the root cause
            of the ``HeartbeatTimeout`` async-callback outage).

            Raises:
                ValueError: If the composed name exceeds IAM's 64-char role
                    name limit. Failing fast at synth beats deploy-time
                    truncation — a truncated name would break the exact-ARN
                    bucket-policy exemption silently.
            """
            name = f"{resource_prefix}-{environment}-pipe-async-router-role"
            if len(name) > 64:
                raise ValueError(
                    f"Async router role name {name!r} is {len(name)} chars; IAM role "
                    "names are limited to 64. Shorten resource_prefix/environment."
                )
            return name

        @staticmethod
        def pipeline_queue_name(resource_prefix: str, environment: str, pipeline_id: str) -> str:
            """Name for per-pipeline trigger SQS queue (<= 80 chars)."""
            return f"{resource_prefix}-{environment}-pipe-{pipeline_id[:8]}-trigger"

        @staticmethod
        def pipeline_dlq_name(resource_prefix: str, environment: str, pipeline_id: str) -> str:
            """Name for per-pipeline trigger SQS dead letter queue (<= 80 chars)."""
            return f"{resource_prefix}-{environment}-pipe-{pipeline_id[:8]}-trigger-dlq"

        @staticmethod
        def pipeline_rule_name(
            resource_prefix: str,
            environment: str,
            pipeline_id: str,
            trigger_index: int,
        ) -> str:
            """Name for per-trigger EventBridge rule (<= 64 chars).

            The associated target ID is this name plus a ``-target`` suffix,
            deterministically truncated to 64 chars by
            ``shared_utilities.resource_naming.build_eventbridge_target_id``.
            """
            return f"{resource_prefix}-{environment}-pipe-rule-{pipeline_id}-{trigger_index}"

    # Event types
    class EventTypes:
        """Pipelines Service event types."""

        PIPELINE_CREATED = "PipelineCreated"
        PIPELINE_UPDATED = "PipelineUpdated"
        PIPELINE_DELETED = "PipelineDeleted"
        PIPELINE_DEPLOYED = "PipelineDeployed"
        PIPELINE_TOGGLED = "PipelineToggled"
        PIPELINE_DEPLOY_FAILED = "PipelineDeployFailed"
        PIPELINE_ACTIVATED = "PipelineActivated"
        PIPELINE_DEACTIVATED = "PipelineDeactivated"
        PIPELINE_PAUSED = "PipelinePaused"
        PIPELINE_CREATED_FROM_TEMPLATE = "PipelineCreatedFromTemplate"
        EXECUTION_STARTED = "ExecutionStarted"
        EXECUTION_COMPLETED = "ExecutionCompleted"
        EXECUTION_FAILED = "ExecutionFailed"
        EXECUTION_TIMED_OUT = "ExecutionTimedOut"
        EXECUTION_ABORTED = "ExecutionAborted"

    # Error codes
    class ErrorCodes:
        """Pipelines Service error codes."""

        PIPE_001 = "PIPE_001"  # Trigger node has incoming edges
        PIPE_003 = "PIPE_003"  # Duplicate pipeline name
        PIPE_006 = "PIPE_006"  # Graph contains cycle
        PIPE_007 = "PIPE_007"  # Incompatible connection types
        DEPLOY_001 = "DEPLOY_001"  # Cross-tenant deployment mismatch
        DEPLOY_002 = "DEPLOY_002"  # Missing S3 artifact
        VAR_001 = "VAR_001"  # Undefined variable
        VAR_002 = "VAR_002"  # Type mismatch
        VAR_003 = "VAR_003"  # prev with no upstream
        VAR_004 = "VAR_004"  # Circular reference
        VAR_005 = "VAR_005"  # Invalid namespace
        ENV_001 = "ENV_001"  # Environment not found
        ENV_002 = "ENV_002"  # Promotion not allowed

    # SSM parameter paths
    class SSMPaths:
        """SSM parameter paths for Pipelines Service resources."""

        @staticmethod
        def pipelines_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for pipelines table name."""
            return f"/{resource_prefix}/{environment}/pipelines/pipelines-table-name"

        @staticmethod
        def pipelines_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for pipelines table ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/pipelines-table-arn"

        @staticmethod
        def executions_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for pipeline executions table name."""
            return f"/{resource_prefix}/{environment}/pipelines/executions-table-name"

        @staticmethod
        def executions_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for pipeline executions table ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/executions-table-arn"

        @staticmethod
        def trigger_state_table_name(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the compound-trigger state table name."""
            return f"/{resource_prefix}/{environment}/pipelines/trigger-state-table-name"

        @staticmethod
        def trigger_state_table_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the compound-trigger state table ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/trigger-state-table-arn"

        @staticmethod
        def api_lambda_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for pipelines API Lambda ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/api-lambda-arn"

        @staticmethod
        def fleet_redeploy_arn(resource_prefix: str, environment: str) -> str:
            """The fleet-redeploy worker (redeploys every deployed pipeline)."""
            return f"/{resource_prefix}/{environment}/pipelines/fleet-redeploy-arn"

        @staticmethod
        def deploy_worker_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for deploy worker Lambda ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/deploy-worker-arn"

        @staticmethod
        def execution_processor_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for execution event processor Lambda ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/execution-processor-arn"

        @staticmethod
        def permissions_boundary_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for pipeline runtime IAM permissions boundary ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/permissions-boundary-arn"

        @staticmethod
        def stale_detector_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the stale-provisioning detector Lambda ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/stale-detector-arn"

        @staticmethod
        def test_cleanup_arn(resource_prefix: str, environment: str) -> str:
            """Get SSM path for the test-cleanup Lambda ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/test-cleanup-arn"

        @staticmethod
        def node_middleware_python_layer_arn(resource_prefix: str, environment: str) -> str:
            """SSM path for the Python node-middleware Lambda layer ARN.

            The value is written by the layer build pipeline and read by the
            Deploy Lambda when it provisions per-pipeline Python node
            Lambdas so they can pull in ``node_middleware`` via the layer
            rather than bundling it inside every ZIP.

            """
            return f"/{resource_prefix}/{environment}/pipelines/node-middleware-python-layer-arn"

        @staticmethod
        def node_middleware_js_layer_arn(resource_prefix: str, environment: str) -> str:
            """SSM path for the TypeScript node-middleware Lambda layer ARN."""
            return f"/{resource_prefix}/{environment}/pipelines/node-middleware-js-layer-arn"

        @staticmethod
        def shared_utils_layer_arn(resource_prefix: str, environment: str) -> str:
            """SSM path for the shared-utils Lambda layer ARN.

            Read by the Deploy Lambda at runtime when provisioning per-pipeline
            trigger Lambdas that need the shared_utilities layer.

            """
            return f"/{resource_prefix}/{environment}/pipelines/shared-utils-layer-arn"

        @staticmethod
        def trigger_artifact_s3_key(resource_prefix: str, environment: str, version: str) -> str:
            """SSM path for the pipeline trigger Lambda artifact S3 key.

            Written by the trigger build pipeline (buildspec-pipeline-trigger.yml).

            """
            return f"/{resource_prefix}/{environment}/pipeline-trigger/{version}/artifact-s3-key"
