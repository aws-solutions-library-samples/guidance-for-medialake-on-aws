"""Pipeline Provisioner — runtime provisioner for per-pipeline AWS resources.

Creates Lambda functions, Step Functions state machines, IAM roles, SQS queues,
and EventBridge rules at pipeline deployment time. Modeled on the ConnectorProvisioner
pattern from the Connector Service.

This is the INFRA layer — AWS imports (boto3) are allowed.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import time
import uuid
from collections.abc import Collection
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import BotoCoreError, ClientError
from domain import runtime_facts
from domain.models import NodeConfig, NodeRuntime, PipelineConfiguration, TriggerConfig
from domain.run_concurrency import esm_maximum_concurrency, trigger_node_cap

if TYPE_CHECKING:
    from collections.abc import Callable

from infra.event_source_toggle import set_event_source_enabled

from shared_utilities import queue_tags
from shared_utilities.custom_tags import merge_custom_tags
from shared_utilities.event_routing import may_match_classic_produced
from shared_utilities.identity_features import (
    REKOGNITION_DETECTION_ACTIONS,
    REKOGNITION_TRANSIENT_COLLECTION_ACTIONS,
    TRANSIENT_HOUR_INFIX,
    TRANSIENT_RUN_INFIX,
    pipeline_needs_rekognition,
    tenant_hash8,
)
from shared_utilities.resource_naming import (
    EVENTBRIDGE_RULE_NAME_MAX_LENGTH,
    IAM_ROLE_NAME_MAX_LENGTH,
    LAMBDA_FUNCTION_NAME_MAX_LENGTH,
    SQS_QUEUE_NAME_MAX_LENGTH,
    STEP_FUNCTIONS_NAME_MAX_LENGTH,
    build_ecs_task_family_name,
    build_pipeline_resource_name,
    build_sfn_log_group_name,
    infer_pipeline_resource_slug,
)
from shared_utilities.runtime_network import vpc_access_statements, with_runtime_network
from shared_utilities.runtime_registry import split_event_rule_arn
from shared_utilities.sdk_retry import with_background_sdk_retry_env, with_sdk_retry_env
from shared_utilities.trigger_envelope import OriginKind, build_envelope
from shared_utilities.web_search_features import (
    WEB_SEARCH_ACTIONS,
    pipeline_needs_web_search,
    web_search_tool_arn,
)

logger = Logger(child=True)

#: Timeout of the per-pipeline trigger Lambda.
_TRIGGER_TIMEOUT_SECONDS = 60

#: How many times a configuration update may re-wait and retry past a
#: ``ResourceConflictException``. Four is enough for a version publish (seconds) to
#: finish; bounded so a genuinely stuck function fails loudly rather than looping.
_CONFIG_UPDATE_CONFLICT_ATTEMPTS = 4

#: IAM error codes that mean "another writer touched this role, or IAM is
#: throttling": the shared tenant trigger role is written by every pipeline of a
#: tenant, and hydration deploys several pipelines of one tenant at once.
_IAM_RETRYABLE_CODES = frozenset(
    {
        "ConcurrentModificationException",
        "ConcurrentModification",
        "Throttling",
        "ThrottlingException",
    }
)
#: Attempts per IAM write before the last error is re-raised.
_IAM_ATTEMPTS = 6
#: Jittered exponential back-off between IAM attempts, in seconds.
_IAM_BACKOFF_BASE = 0.5
_IAM_BACKOFF_CAP = 8.0


# ---------------------------------------------------------------------------
# Error codes
# ---------------------------------------------------------------------------

DEPLOY_001 = "DEPLOY_001"  # Cross-tenant deployment mismatch
DEPLOY_002 = "DEPLOY_002"  # Missing S3 artifact
DEPLOY_003 = "DEPLOY_003"  # Pipeline role S3 scope inputs missing


# ---------------------------------------------------------------------------
# Runtime-data bucket key prefixes (mirrors RuntimeDataBucket construct)
# ---------------------------------------------------------------------------

#: Root prefix for tenant-scoped execution payloads.
EXECUTIONS_PREFIX = "executions/"
#: Root prefix for tenant-scoped RUN ARTIFACTS. Separate
#: from ``executions/`` deliberately: artifacts have their own 30-day retention
#: clock and their own lifecycle owner (the identity retention sweeper), and
#: erasure enumerates a person's evidence by walking
#: ``tenants/{tenant}/runs/{run}/`` as ONE prefix delete. Nesting them under
#: ``executions/`` would put a privacy-sensitive prefix (it holds face crops) on
#: the execution payload's lifecycle instead of its own.
TENANTS_PREFIX = "tenants/"
#: Root prefix for the async-job early-arrival buffer. The completion router
#: writes ``completion-buffer/{tenant}/{event_source}/{job_id}.json`` when a
#: terminal event arrives before the wait node has registered its task token;
#: the wait node reads (and then deletes) it at registration time. Must match
#: ``node_middleware.async_wait`` and ``async_job_router.persistence``.
COMPLETION_BUFFER_PREFIX = "completion-buffer/"
#: System artifact prefix for node Lambda packages (CodeBuild-written).
PIPELINE_NODES_PREFIX = "pipeline-nodes/"
#: System artifact prefix for the shared trigger Lambda package.
PIPELINE_TRIGGER_PREFIX = "pipeline-trigger/"
# Async model I/O on the runtime-data bucket. In-account SageMaker models stage their
# request and write their result here (see constructs.compute.SageMakerModel), and the
# collect nodes downstream of a `wait-for-async-job` READ that result — so without this
# prefix a pipeline parks on the job, the model succeeds, the execution resumes, and the
# collect step dies on AccessDenied for the answer it waited for.
#
# NOT tenant-scoped, unlike the prefixes above, because the endpoint is shared and its
# I/O path is keyed by model rather than by tenant. The objects are per-job and named by
# a job id, so this is not an enumeration channel, but it IS the one prefix here a
# pipeline role can read across tenants — narrowing it means tenant-keying the model's
# async output path, which is an endpoint-config change (SageMakerModel), not a policy
# one.
AUDIO_MODELS_PREFIX = "audio-models/"
#: Tenant root of managed derived media in the derived bucket
#: (``DerivedBucket.TENANT_PREFIX``); face crops sit under ``TENANTS_PREFIX`` there.
DERIVED_TENANT_PREFIX = "tenant/"
#: Roots of asset originals in the uploads bucket (``UploadsBucket.SHARED_PREFIX`` and
#: ``USER_PREFIX``), each followed by the tenant id. ``scratch/`` never becomes an asset.
UPLOADS_ASSET_PREFIXES = ("shared/", "user/")
#: ``arn:aws:s3:::{prefix}-{env}-{name}-{account7}-*``, set by PipelinesServiceStack from
#: ``PlatformBuckets``. ``{name}`` filled with a bucket's segment names that bucket in any
#: region; filled with ``*`` it matches every platform bucket, which is what the general
#: grant excludes (one pattern, because the role's inline policies share 10,240 characters).
PLATFORM_BUCKET_TEMPLATE_ENV = "PLATFORM_BUCKET_ARN_TEMPLATE"
#: The CDK bootstrap staging bucket (``PlatformBuckets.BOOTSTRAP_ARN_PATTERN``).
PLATFORM_BOOTSTRAP_ARN_PATTERN = "arn:aws:s3:::cdk-*"
#: Platform buckets a per-pipeline role reaches by name.
PIPELINE_BUCKETS = ("runtime-data", "derived", "uploads")

# ---------------------------------------------------------------------------
# Step Functions execution-log subscription
# ---------------------------------------------------------------------------
#: Filter name on every per-pipeline log group. A single stable name makes
#: ``put_subscription_filter`` an upsert, so redeploys never accumulate filters
#: (CloudWatch allows at most two per log group).
SFN_LOG_SUBSCRIPTION_FILTER_NAME = "step-lifecycle-ingest"

#: Keeps only the history event types ``sfn_events_ingest`` maps. State-level
#: events (``TaskStateEntered``, ``ParallelStateExited``, ``ChoiceStateExited``,
#: ``PassStateExited``, ``FailStateEntered``, ...) plus the execution types are
#: matched. It must cover every state type ``infra/sfn_history.py`` writes a
#: step row for: a row whose evidence event never arrives scores the run's
#: Playback coverage ``partial`` for good. The per-invocation
#: ``LambdaFunction*`` chatter that level ALL also emits is dropped at the
#: source, because the consumer discards it and CloudWatch bills subscription
#: delivery by the byte.
SFN_LOG_SUBSCRIPTION_FILTER_PATTERN = (
    '{ $.type = "Task*" || $.type = "Map*" || $.type = "Choice*" '
    '|| $.type = "Wait*" || $.type = "Parallel*" || $.type = "Pass*" '
    '|| $.type = "Succeed*" || $.type = "Fail*" || $.type = "Execution*" }'
)

#: CloudWatch namespace the node middleware publishes per-invocation metrics to
#: (its ``POWERTOOLS_METRICS_NAMESPACE`` default). Mirrors
#: ``constants.PipelinesService.NODE_METRICS_NAMESPACE`` on the infra side —
#: backend and infra are separate codebases and cannot import each other, so the
#: string is duplicated deliberately. It must stay in step with BOTH, because
#: the per-pipeline role grant here and the permissions boundary there are each
#: scoped by a ``cloudwatch:namespace`` condition on this exact value; a
#: mismatch silently denies every container-tier node's metric publish.
NODE_METRICS_NAMESPACE = "MediaLake/Nodes"


# ---------------------------------------------------------------------------
# Provisioner exceptions
# ---------------------------------------------------------------------------


class ProvisionerError(Exception):
    """Base exception for provisioner errors."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"[{code}] {message}")


class CrossTenantDeploymentError(ProvisionerError):
    """Raised when caller_tenant_id does not match pipeline tenant_id."""

    def __init__(self, caller_tenant_id: str, pipeline_tenant_id: str) -> None:
        super().__init__(
            DEPLOY_001,
            f"Cross-tenant deployment denied: caller tenant '{caller_tenant_id}' "
            f"does not match pipeline tenant '{pipeline_tenant_id}'",
        )


class PipelineRoleScopeError(ProvisionerError):
    """The provisioner lacks what it needs to scope a pipeline role's S3 access.

    Raised instead of granting a wildcard: a role that cannot be confined is not created.
    """


class MissingArtifactError(ProvisionerError):
    """Raised when an S3 artifact is missing or inaccessible."""

    def __init__(self, node_type: str, s3_uri: str, reason: str = "") -> None:
        detail = f" ({reason})" if reason else ""
        super().__init__(
            DEPLOY_002,
            f"Missing S3 artifact for node type '{node_type}': {s3_uri}{detail}",
        )


# ---------------------------------------------------------------------------
# Data classes for provisioned resources
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StateGrant:
    """The pipeline-state grant a pipeline role gets (pipeline).

    Built from ``settings.state`` by every caller of :meth:`PipelineProvisioner.create_iam_role`;
    ``None`` there means the pipeline keeps no state and its role holds no grant.
    """

    tenant_id: str
    pipeline_id: str
    partitions: int

    @classmethod
    def for_pipeline(
        cls, tenant_id: str | None, pipeline_id: str, settings: Any
    ) -> StateGrant | None:
        """The grant for a pipeline's settings, or ``None`` without ``settings.state``."""
        state = getattr(settings, "state", None)
        if state is None or not tenant_id:
            return None
        return cls(tenant_id=tenant_id, pipeline_id=pipeline_id, partitions=int(state.partitions))


@dataclass
class TriggerResources:
    """Resources created for pipeline triggers."""

    queue_arn: str = ""
    dlq_arn: str = ""
    trigger_lambda_arn: str = ""
    esm_uuid: str = ""
    #: The ordered stage: set only for a pipeline with an ``ordered``
    #: trigger. The FIFO queue the trigger Lambda forwards ordered records to, its
    #: FIFO dead-letter queue, and the second event source mapping (gate mode).
    fifo_queue_arn: str = ""
    fifo_dlq_arn: str = ""
    fifo_esm_uuid: str = ""
    #: Every rule ARN created, flat, in creation order (kept for callers that
    #: only need the set — the queue policy, the runtime registry).
    rule_arns: list[str] = field(default_factory=list)
    #: The same ARNs grouped by the index of the TriggerConfig that owns them.
    #: A single-event trigger owns one; an asset-conditions-trigger owns one per
    #: condition. The manifest records the group so teardown deletes them all.
    rule_arns_by_trigger: list[list[str]] = field(default_factory=list)


@dataclass
class ProvisionedResources:
    """All resources provisioned for a pipeline."""

    lambda_arns: dict[str, str] = field(default_factory=dict)  # node_alias → Lambda ARN
    sfn_arn: str = ""
    #: Vended CloudWatch log group receiving the state machine's execution
    #: history. Empty when SFN logging is disabled or the group could not be
    #: created — an empty value means "no logging was configured", which the
    #: caller must not mistake for "logging is configured but silent".
    sfn_log_group: str = ""
    iam_role_arns: dict[str, str] = field(default_factory=dict)  # role_name → Role ARN
    sqs_queue_arns: dict[str, str] = field(default_factory=dict)  # queue_name → Queue ARN
    eventbridge_rule_arns: dict[str, str] = field(default_factory=dict)  # rule_name → Rule ARN
    trigger_resources: TriggerResources | None = None


# ---------------------------------------------------------------------------
# S3 URI parser
# ---------------------------------------------------------------------------


def scheduled_trigger_message(
    *, pipeline_id: str, tenant_id: str, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The body a Scheduler fire puts on the trigger queue.

    The classic ``Scheduled Event`` envelope a schedule rule would have delivered,
    so the trigger worker needs no new case. ``id`` and ``time`` are Scheduler
    context attributes, substituted per fire: the trigger derives the execution name
    from a hash of the whole body, so a body without a per-fire value would make
    every fire after the first collide with it.
    """
    detail: dict[str, Any] = {
        "tenant_id": tenant_id,
        "pipeline_id": pipeline_id,
        # A schedule names no subject; its payload is the run's parameters. The
        # trigger worker refuses a message without a trigger-output/3 envelope, so a
        # fire without one never started a run.
        "envelope": build_envelope(origin=OriginKind.SCHEDULE, params=payload or {}),
    }
    if payload:
        detail["payload_override"] = payload
    return {
        "version": "0",
        "id": "<aws.scheduler.execution-id>",
        "source": "aws.events",
        "detail-type": "Scheduled Event",
        "time": "<aws.scheduler.scheduled-time>",
        "detail": detail,
    }


def platform_bucket_template_is_valid(template: str) -> bool:
    """True for an S3 ARN pattern with exactly one ``{name}`` slot.

    A pattern that is too broad only excludes more, which is safe. One that is too
    narrow is caught where it is used: the buckets the role is granted by name must
    match it, or the policy is refused.
    """
    return template.count("{name}") == 1 and template.startswith("arn:aws:s3:::")


def _parse_s3_uri(s3_uri: str) -> tuple[str, str]:
    """Parse an s3://bucket/key URI into (bucket, key)."""
    parsed = urlparse(s3_uri)
    if parsed.scheme != "s3":
        raise ValueError(f"Invalid S3 URI scheme: {s3_uri}")
    bucket = parsed.netloc
    key = parsed.path.lstrip("/")
    return bucket, key


def _unqualified_function_ref(function_ref: str) -> str:
    """Strip a version/alias qualifier from a Lambda ARN; leave a bare name alone.

    ``arn:…:function:name:12`` → ``arn:…:function:name``. A full ARN has exactly
    seven colon-separated fields; an eighth is the qualifier. A bare function
    name (what some callers and tests pass) carries no colons and is returned
    as-is, as is a ``name:qualifier`` pair — only an ARN is known to be
    qualified by shape.
    """
    parts = function_ref.split(":")
    if len(parts) == 8 and parts[5] == "function":
        return ":".join(parts[:7])
    return function_ref


# ---------------------------------------------------------------------------
# PipelineProvisioner
# ---------------------------------------------------------------------------


#: The trigger Lambda calls the platform as ``pipeline-trigger`` (its signed
#: identity, ``workers/trigger/handler.py``); ``pipelines-api`` stays for a
#: trigger still on older code. The custom authorizer accepts either identity
#: from a tenant trigger role only when its ``MediaLakeServiceCaller`` tag names
#: it, and only for the role's ``TenantId`` (service-caller-proof design,
#: section 9). Without ``pipeline-trigger`` every condition read was refused.
TRIGGER_SERVICE_CALLER_TAG = {"MediaLakeServiceCaller": "pipelines-api pipeline-trigger"}


class PipelineProvisioner:
    """Provisions per-pipeline AWS resources at runtime.

    All boto3 clients are injectable for testing.
    """

    def __init__(
        self,
        *,
        region: str | None = None,
        account_id: str | None = None,
        sfn_client: Any = None,
        lambda_client: Any = None,
        iam_client: Any = None,
        sqs_client: Any = None,
        events_client: Any = None,
        s3_client: Any = None,
        logs_client: Any = None,
        ecs_client: Any = None,
        batch_client: Any = None,
        permissions_boundary_arn: str | None = None,
        resource_prefix: str,
        environment: str,
        runtime_data_bucket: str | None = None,
        derived_bucket: str | None = None,
        platform_bucket_template: str | None = None,
        step_log_retention_days: int = 0,
        sfn_logging_enabled: bool = True,
        sfn_events_ingest_arn: str | None = None,
        ecs_execution_role_arn: str | None = None,
        ecs_node_log_group: str | None = None,
        batch_job_queue_arn: str | None = None,
        trigger_routes: Any = None,
        mediaconvert_execution_role_arn: str | None = None,
    ) -> None:
        self._region = region or os.environ.get("AWS_REGION", "us-east-1")
        # EventsV2 subscribers / Scheduler schedules for trigger routes
        # (infra.trigger_routes.TriggerRoutes). None, or a config with neither
        # enabled, keeps every route a classic EventBridge rule.
        self._routes = trigger_routes
        self._account_id = account_id or ""
        self._sfn = sfn_client or boto3.client("stepfunctions", region_name=self._region)
        self._lambda = lambda_client or boto3.client("lambda", region_name=self._region)
        self._iam = iam_client or boto3.client("iam", region_name=self._region)
        self._sqs = sqs_client or boto3.client("sqs", region_name=self._region)
        self._events = events_client or boto3.client("events", region_name=self._region)
        self._s3 = s3_client or boto3.client("s3", region_name=self._region)
        self._logs = logs_client or boto3.client("logs", region_name=self._region)
        # ECS client is LAZY: it exists only for ecs_fargate nodes, which most
        # deploys never touch, and eager construction would tax every deploy's
        # cold start for a client it never uses.
        self._ecs_override = ecs_client
        self._ecs_lazy: Any = None
        # Same laziness for AWS Batch: only aws_batch nodes (GPU tier) need it.
        self._batch_override = batch_client
        self._batch_lazy: Any = None
        # Presence of the queue ARN is what says "this environment has the GPU
        # tier deployed"; create_node_job_definition refuses without it so a
        # pipeline cannot be provisioned against compute that does not exist.
        self._batch_job_queue_arn = batch_job_queue_arn or ""
        # ECS Fargate node wiring (CDK-owned, resolved from the deploy worker's
        # env). Empty when the environment has no ECS node tier deployed —
        # create_node_task_definition raises a clear error in that case.
        self._ecs_execution_role_arn = ecs_execution_role_arn or ""
        self._ecs_node_log_group = ecs_node_log_group or ""
        # The MediaConvert execution role MediaConvert nodes pass on CreateJob.
        # When set, iam:PassRole is granted on exactly this role; when empty,
        # the per-pipeline role keeps the ``role/*MediaConvert*`` pattern.
        self._mediaconvert_execution_role_arn = mediaconvert_execution_role_arn or ""
        # Retention applied to every node/trigger Lambda log group this
        # provisioner creates. Lambda auto-creates log groups with NO retention
        # policy (never expire), so unless this is applied the step-logs API
        # would report a retention nothing had actually set. 0 = leave the log
        # group at "never expire" (the platform default).
        self._step_log_retention_days = max(0, step_log_retention_days)
        # Kill switch for Step Functions execution logging. Attaching a
        # ``loggingConfiguration`` is the only part of provisioning that can
        # fail CreateStateMachine itself, so it stays switchable from config:
        # turning it off restores the previous deploy path exactly, without a
        # code rollback. Everything downstream degrades honestly when off —
        # step lifecycle still lands via execution_event_processor.
        self._sfn_logging_enabled = bool(sfn_logging_enabled)
        # Destination for the per-pipeline log-group subscription filter. When
        # empty, the log group is still created and retained (so the logs exist
        # and are readable in the console) but nothing is subscribed to it.
        self._sfn_events_ingest_arn = sfn_events_ingest_arn or ""
        self._permissions_boundary_arn = permissions_boundary_arn
        self._resource_prefix = resource_prefix
        self._environment = environment
        # Runtime-data bucket name. When set (together with a tenant_id at
        # role-creation time) the per-pipeline role's S3 access to this bucket
        # is scoped to the tenant's ``executions/`` path — this is where
        # per-tenant isolation for pipeline execution data is enforced (the
        # bucket policy only confines TenantId-tagged principals).
        self._runtime_data_bucket = runtime_data_bucket or os.environ.get("RUNTIME_DATA_BUCKET", "")
        # The other platform buckets a pipeline role reaches by name and tenant prefix,
        # and the patterns of every platform bucket, which the general grant excludes.
        # Read from the deploy worker's environment when not passed; when absent the
        # role policy is refused (PipelineRoleScopeError), never widened.
        # The uploads bucket is addressed through its pattern (any region of this
        # account's name), so it needs no environment variable of its own.
        self._derived_bucket = derived_bucket or os.environ.get("DERIVED_BUCKET", "")
        self._platform_bucket_template = (
            platform_bucket_template
            if platform_bucket_template is not None
            else os.environ.get(PLATFORM_BUCKET_TEMPLATE_ENV, "")
        )

    # ------------------------------------------------------------------
    # Friendly-name context for resource naming
    # ------------------------------------------------------------------
    #: Human-readable pipeline name embedded (slugified, truncated to fit) into
    #: every per-pipeline resource name so operators can identify a pipeline's
    #: state machine, Lambdas, role, queues, and rules in the AWS console. Set
    #: per deploy via :meth:`set_pipeline_name`; empty by default, in which case
    #: names degrade to the id-only form (backward compatible).
    _pipeline_name: str = ""

    def set_pipeline_name(self, pipeline_name: str | None) -> None:
        """Set the friendly pipeline name used when building resource names.

        Call this at the start of a deploy, before any resource is created, so
        every per-pipeline resource for that pipeline carries the same friendly
        segment. Passing ``None``/empty clears it (id-only naming).

        The name only affects the human-readable middle segment of a resource
        name; the load-bearing ``{prefix}-{env}-{infix}`` head and the trailing
        pipeline-id uid are unaffected. It MUST be the pipeline's frozen
        ``resource_slug`` rather than its live display name: update paths
        address existing resources by rebuilding their names, so a value that
        changes between deploys points them at resources that do not exist.
        """
        self._pipeline_name = pipeline_name or ""

    def infer_resource_slug(self, pipeline_id: str, state_machine_arn: str | None) -> str | None:
        """Recover the slug a deployed pipeline's resources were named with.

        Reads it back out of the state machine's name — the widest slug budget
        of any per-pipeline resource, so every other resource's (shorter) slug
        is a prefix of it and rebuilding names from it reproduces them exactly.
        Returns ``None`` when there is no state machine or its name does not
        follow this deployment's naming scheme.
        """
        if not state_machine_arn:
            return None
        # arn:aws:states:{region}:{account}:stateMachine:{name}[:{version|alias}]
        parts = state_machine_arn.split(":")
        if len(parts) < 7 or parts[5] != "stateMachine":
            return None
        return infer_pipeline_resource_slug(
            parts[6],
            self._resource_prefix,
            self._environment,
            "pipeline",
            pipeline_id,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def provision_pipeline(
        self,
        pipeline_id: str,
        tenant_id: str,
        caller_tenant_id: str,
        configuration: PipelineConfiguration,
        event_bus_name: str,
        node_packages: dict[str, str],
        node_runtimes: dict[str, str] | None = None,
        layer_arns_resolver: Callable[[str], list[str]] | None = None,
        service_env: dict[str, str] | None = None,
    ) -> ProvisionedResources:
        """Provision all per-pipeline resources.

        1. Cross-tenant guard: raises DEPLOY_001 if caller_tenant_id != tenant_id
        2. S3 pre-flight: HeadObject on all node_packages S3 URIs
        3. Create IAM roles
        4. Create node Lambdas
        5. Create SFN state machine (placeholder ASL; the real ASL is generated later)
        6. Create trigger resources (SQS, EventBridge rules)

        Args:
            pipeline_id: Pipeline identifier.
            tenant_id: Tenant the pipeline belongs to.
            caller_tenant_id: Tenant making the call — must match ``tenant_id``.
            configuration: Full pipeline graph + settings.
            event_bus_name: EventBridge bus for trigger rules.
            node_packages: ``node_type → s3://bucket/key`` map for Lambda ZIPs.
            node_runtimes: Optional ``node_type → runtime`` map. When a node
                type is absent the default :data:`NodeRuntime.PYTHON_3_13` is
                used.  Mirrors the parallel-path parameter.
            layer_arns_resolver: Optional callable ``(runtime) → list[str]``
                that returns the middleware layer ARNs for a given runtime.
                When ``None`` no layers are attached (backward-compatible
                default).
            service_env: Optional dict of service-level environment variables
                (e.g. the platform API base URL) to inject
                into every node Lambda.  When ``None`` only identity vars are
                set.
        """
        # Cross-tenant deployment guard
        if caller_tenant_id != tenant_id:
            raise CrossTenantDeploymentError(caller_tenant_id, tenant_id)

        # Embed the pipeline's friendly name into every resource created below
        # so operators can identify the pipeline in the console. Safe to call
        # unconditionally — an empty/None name degrades to id-only naming.
        self.set_pipeline_name(getattr(configuration, "name", "") or "")

        # S3 artifact pre-flight validation
        self._validate_artifact_uris(node_packages)

        resources = ProvisionedResources()

        # Create IAM execution role for the pipeline
        role_name = self._pipeline_role_name(pipeline_id)
        role_arn = self.create_iam_role(
            pipeline_id,
            role_name,
            tenant_id=tenant_id,
            # The role is per pipeline, so telling it which nodes the pipeline
            # contains is what lets capability statements be omitted rather than
            # granted uniformly.
            node_types={node.node_type for node in configuration.nodes},
            state=StateGrant.for_pipeline(tenant_id, pipeline_id, configuration.settings),
        )
        resources.iam_role_arns[role_name] = role_arn

        # Create node Lambda functions
        for node in configuration.nodes:
            # Skip trigger nodes — they don't get Lambda functions
            if node.category == "trigger":
                continue
            s3_uri = node_packages.get(node.node_type)
            if not s3_uri:
                continue
            runtime = (node_runtimes or {}).get(node.node_type, NodeRuntime.PYTHON_3_13.value)
            layer_arns = layer_arns_resolver(runtime) if layer_arns_resolver else None
            lambda_arn = self.create_node_lambda(
                pipeline_id,
                node,
                role_arn,
                s3_uri,
                runtime=runtime,
                layer_arns=layer_arns,
                extra_env=service_env,
                # Full provision — a function that already exists is an orphan
                # whose env-decrypt grant may be dead; recreate it.
                recreate_on_conflict=True,
            )
            resources.lambda_arns[node.alias] = lambda_arn

        # Create SFN state machine (placeholder; the real ASL is generated later)
        placeholder_asl = {
            "Comment": f"Pipeline {pipeline_id}",
            "StartAt": "Placeholder",
            "States": {
                "Placeholder": {"Type": "Pass", "End": True},
            },
        }
        log_group_arn = self.ensure_sfn_log_group(tenant_id, pipeline_id)
        sfn_arn = self.create_sfn_state_machine(
            pipeline_id, placeholder_asl, role_arn, log_group_arn=log_group_arn
        )
        resources.sfn_arn = sfn_arn
        if log_group_arn:
            log_group = self.sfn_log_group_name(tenant_id, pipeline_id)
            resources.sfn_log_group = log_group
            self.ensure_sfn_log_subscription(log_group)

        # Create trigger resources
        triggers = [node for node in configuration.nodes if node.category == "trigger"]
        trigger_configs = self._extract_trigger_configs(triggers)
        if trigger_configs:
            trigger_res = self.create_trigger_resources(
                pipeline_id, trigger_configs, event_bus_name, sfn_arn, tenant_id=tenant_id
            )
            resources.trigger_resources = trigger_res
            if trigger_res.queue_arn:
                queue_name = self._pipeline_queue_name(pipeline_id)
                resources.sqs_queue_arns[queue_name] = trigger_res.queue_arn
            if trigger_res.dlq_arn:
                dlq_name = self._pipeline_dlq_name(pipeline_id)
                resources.sqs_queue_arns[dlq_name] = trigger_res.dlq_arn
            for i, rule_arn in enumerate(trigger_res.rule_arns):
                rule_name = self._pipeline_rule_name(pipeline_id, i)
                resources.eventbridge_rule_arns[rule_name] = rule_arn

        logger.info(
            "Pipeline provisioned",
            extra={"pipeline_id": pipeline_id, "tenant_id": tenant_id},
        )
        return resources

    def deprovision_pipeline(
        self,
        pipeline_id: str,
        resources: ProvisionedResources,
    ) -> None:
        """Delete all resources for a pipeline idempotently.

        Ignores 404/ResourceNotFoundException errors so that partial
        cleanups or repeated calls succeed without error.
        """
        # Delete EventBridge rules. The bus comes from the recorded ARN — these
        # rules are on the deployment's custom bus, and a bus-less DeleteRule
        # silently misses them (see _delete_eventbridge_rule).
        for rule_name, rule_arn in resources.eventbridge_rule_arns.items():
            if rule_arn and ":rule/" not in rule_arn:
                self.delete_trigger_route(rule_arn)  # subscriber or schedule
                continue
            bus_name, _ = split_event_rule_arn(rule_arn or "")
            self._delete_eventbridge_rule(rule_name, bus_name)

        # Delete SQS queues
        for queue_arn in resources.sqs_queue_arns.values():
            self._delete_sqs_queue(queue_arn)

        # Delete trigger Lambda if present
        if resources.trigger_resources and resources.trigger_resources.trigger_lambda_arn:
            self._delete_lambda(resources.trigger_resources.trigger_lambda_arn)

        # Delete SFN state machine
        if resources.sfn_arn:
            self._delete_state_machine(resources.sfn_arn)

        # Delete the vended log group (this also removes its subscription
        # filter). Done after the state machine so nothing is still writing.
        if resources.sfn_log_group:
            self.delete_sfn_log_group(resources.sfn_log_group)

        # Delete node Lambdas
        for lambda_arn in resources.lambda_arns.values():
            self._delete_lambda(lambda_arn)

        # Delete IAM roles
        for role_name in resources.iam_role_arns:
            self._delete_iam_role(role_name)

        logger.info(
            "Pipeline deprovisioned",
            extra={"pipeline_id": pipeline_id},
        )

    # ------------------------------------------------------------------
    # S3 artifact validation
    # ------------------------------------------------------------------

    def _validate_artifact_uris(self, node_packages: dict[str, str]) -> None:
        """HeadObject all S3 artifact URIs before provisioning.

        Raises DEPLOY_002 if any artifact is missing or inaccessible.
        """
        for node_type, s3_uri in node_packages.items():
            try:
                bucket, key = _parse_s3_uri(s3_uri)
                self._s3.head_object(Bucket=bucket, Key=key)
            except ClientError as exc:
                error_code = exc.response.get("Error", {}).get("Code", "")
                if error_code in ("404", "NoSuchKey", "NotFound"):
                    raise MissingArtifactError(node_type, s3_uri, "not found") from exc
                if error_code in ("403", "AccessDenied"):
                    raise MissingArtifactError(node_type, s3_uri, "access denied") from exc
                raise MissingArtifactError(node_type, s3_uri, str(exc)) from exc
            except ValueError as exc:
                raise MissingArtifactError(node_type, s3_uri, str(exc)) from exc

    # ------------------------------------------------------------------
    # Resource creation methods
    # ------------------------------------------------------------------

    def create_node_lambda(
        self,
        pipeline_id: str,
        node: NodeConfig,
        role_arn: str,
        s3_package_uri: str = "",
        *,
        runtime: str = "python3.13",
        handler: str | None = None,
        architecture: str | None = None,
        layer_arns: list[str] | None = None,
        extra_env: dict[str, str] | None = None,
        packaging: str = "zip",
        image_uri: str | None = None,
        memory_mb: int | None = None,
        timeout_s: int | None = None,
        ephemeral_storage_mb: int | None = None,
        recreate_on_conflict: bool = False,
    ) -> str:
        """Create a Lambda function for a pipeline node.

        Args:
            pipeline_id: Owning pipeline ID.
            node: Node configuration (provides alias, instance_id, node_type).
            role_arn: IAM execution role ARN.
            s3_package_uri: ``s3://bucket/key`` URI for the Lambda ZIP. Required
                for ``packaging="zip"``; ignored for container nodes.
            runtime: Lambda runtime identifier (e.g. ``"python3.13"``,
                ``"nodejs24.x"``, or ``"provided.al2023"`` for Rust/Go custom
                runtimes). Defaults to ``"python3.13"`` for backward
                compatibility. Ignored for container nodes.
            handler: Lambda ``Handler``. When ``None``, derived from the
                runtime via :mod:`domain.runtime_facts` — ``handler.handler``
                for Python/Node/Ruby, ``bootstrap`` for ``provided.*`` custom
                runtimes (Rust/Go), and the language convention for Java/.NET.
                Ignored for container nodes.
            architecture: CPU architecture — ``"arm64"`` (default) or
                ``"x86_64"``. Applies to both zip and container nodes; the
                built artifact/image must match. ``None`` -> ``arm64`` so every
                pre-existing node is unchanged.
            layer_arns: Optional list of Lambda Layer ARNs to attach (e.g.
                node_middleware layer). Omitted from the API call when empty
                or ``None`` — mirrors the pattern in
                :meth:`_create_trigger_lambda`. Ignored for container nodes.
            extra_env: Optional additional environment variables to merge into
                the Lambda's ``Environment.Variables``. Identity keys
                (``PIPELINE_ID``, ``NODE_INSTANCE_ID``, ``NODE_TYPE``,
                ``NODE_ALIAS``) always win; ``extra_env`` cannot override
                them.
            packaging: ``"zip"`` (default) or ``"container"``. Container nodes
                are provisioned as image functions (``PackageType=Image``) from
                ``image_uri`` — no Runtime/Handler/Layers are sent.
            image_uri: Digest-pinned ECR image reference
                (``<repo>@sha256:...``) — required when ``packaging="container"``.
            memory_mb: Lambda memory size from the node definition's
                ``compute`` block (e.g. HEAVY → 4096). Defaults to 1024 when
                omitted (backward-compatible).
            timeout_s: Lambda timeout from the node definition's
                ``compute`` block (e.g. HEAVY → 900). The step's own
                ``compute.timeout_seconds`` always wins; this is the
                fallback before the legacy 300s default.
            recreate_on_conflict: When ``True``, a ``ResourceConflictException``
                from ``create_function`` deletes the existing function and
                recreates it instead of falling back to an in-place update.
                Set this for CREATE-routed provisioning (the diff says the
                function should not exist): a function that exists anyway is
                an orphan from a previously failed/rolled-back deploy, and
                Lambda re-mints the managed-key env-var decrypt grant ONLY on
                ``create_function`` — an in-place update would leave the
                orphan's grant bound to a dead RoleId, and every cold start
                would then fail with ``KMSAccessDeniedException``.
                Leave ``False`` for update-routed reconciles, where the
                existing function (and its published versions) must survive.

        Returns:
            The Lambda function ARN.
        """
        function_name = self._pipeline_lambda_name(pipeline_id, node.alias)
        # Applied before the function is created so a single call covers the
        # create, in-place update and delete-and-recreate paths below (each of
        # which returns separately). Deleting a function does not delete its log
        # group, and a group left behind by a failed create is simply reused on
        # the next attempt — so pre-creating is safe in every case.
        self.apply_log_retention(function_name)
        is_container = packaging == "container"
        if is_container and not image_uri:
            raise ValueError(f"container-packaged node {node.node_type!r} requires an image_uri")
        bucket, key = ("", "")
        if not is_container:
            bucket, key = _parse_s3_uri(s3_package_uri)

        # The step's own time limit (``compute.timeout_seconds``) wins; then the node's
        # sizing; then the legacy default. Lambda's own ceiling is 900 s.
        step_timeout = node.compute.timeout_seconds if node.compute else None
        timeout = min(int(step_timeout or timeout_s or 300), 900)
        memory_size = memory_mb or 1024
        ephemeral_size = ephemeral_storage_mb or 512

        # Identity keys are always authoritative — extra_env cannot override them.
        identity_vars = {
            "PIPELINE_ID": pipeline_id,
            "NODE_INSTANCE_ID": node.instance_id,
            "NODE_TYPE": node.node_type,
            "NODE_ALIAS": node.alias,
        }
        env_vars = {**(extra_env or {}), **identity_vars}
        # The same SDK retry policy as the CDK-managed functions (SdkRetryDefaults).
        env_vars = with_sdk_retry_env(env_vars, timeout)

        # Derive the handler + architecture (backward-compatible defaults:
        # handler.handler / arm64). A manifest override wins; otherwise the
        # runtime dictates the handler shape (bootstrap for provided.* custom
        # runtimes). normalize_architecture rejects anything but arm64/x86_64.
        resolved_handler = handler or runtime_facts.default_handler(runtime)
        architectures = runtime_facts.lambda_architectures(architecture)

        create_kwargs: dict[str, Any] = {
            "FunctionName": function_name,
            "Role": role_arn,
            "Timeout": timeout,
            "MemorySize": memory_size,
            "EphemeralStorage": {"Size": ephemeral_size},
            "Architectures": architectures,
            "Environment": {"Variables": env_vars},
            "Tags": merge_custom_tags(
                {
                    "PipelineId": pipeline_id,
                    "NodeType": node.node_type,
                    "ManagedBy": "PipelineProvisioner",
                }
            ),
        }
        if is_container:
            # Image functions carry their runtime, handler (entrypoint) and
            # dependencies inside the image, so Runtime/Handler/Layers must be
            # omitted; the image is pulled from ECR by digest.
            create_kwargs["PackageType"] = "Image"
            create_kwargs["Code"] = {"ImageUri": image_uri}
        else:
            create_kwargs["Runtime"] = runtime
            create_kwargs["Handler"] = resolved_handler
            create_kwargs["Code"] = {"S3Bucket": bucket, "S3Key": key}
            if layer_arns:
                create_kwargs["Layers"] = layer_arns

        try:
            self._create_function_when_role_assumable(create_kwargs)
            logger.info(
                "Created node Lambda",
                extra={"function_name": function_name, "packaging": packaging},
            )
            return self._publish_lambda_version(function_name)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceConflictException":
                if recreate_on_conflict:
                    # The diff routed this node to CREATE, so an existing
                    # function is an orphan from a failed/rolled-back deploy.
                    # Its managed-key env-decrypt grant may be bound to a
                    # RoleId that no longer exists, so an in-place
                    # update would deploy a function that cannot decrypt its
                    # env vars. Delete + recreate so the grant is re-minted
                    # against the current role.
                    logger.warning(
                        "Node Lambda already exists on a CREATE route — "
                        "deleting and recreating to re-mint the KMS "
                        "env-decrypt grant",
                        extra={"function_name": function_name, "packaging": packaging},
                    )
                    self._delete_lambda(function_name)
                    self._create_function_after_delete(create_kwargs)
                    logger.info(
                        "Recreated node Lambda",
                        extra={"function_name": function_name, "packaging": packaging},
                    )
                    return self._publish_lambda_version(function_name)
                # Function already exists — update code + configuration for idempotency.
                # The code update goes through the same wait-and-retry as the
                # configuration update: tier 2 may be pushing this node's environment
                # (`lambdas_to_update_config`) on another thread at this moment.
                if is_container:
                    self._update_code_when_settled(
                        {"FunctionName": function_name, "ImageUri": image_uri}
                    )
                    # Lambda rejects the config update while the code update is
                    # still in progress (ResourceConflictException), so wait.
                    self._wait_for_function_updated(function_name)
                    # with_runtime_network: a node made before network.private_deployment was
                    # turned on joins the VPC on its next deploy.
                    self._lambda.update_function_configuration(
                        **with_runtime_network(
                            {
                                "FunctionName": function_name,
                                "Environment": {"Variables": env_vars},
                                "MemorySize": memory_size,
                                "Timeout": timeout,
                                "EphemeralStorage": {"Size": ephemeral_size},
                            }
                        )
                    )
                else:
                    self._update_code_when_settled(
                        {"FunctionName": function_name, "S3Bucket": bucket, "S3Key": key}
                    )
                    # Lambda rejects the config update while the code update is
                    # still in progress (ResourceConflictException), so wait.
                    self._wait_for_function_updated(function_name)
                    self._lambda.update_function_configuration(
                        **with_runtime_network(
                            {
                                "FunctionName": function_name,
                                "Runtime": runtime,
                                "Handler": resolved_handler,
                                "Environment": {"Variables": env_vars},
                                "Layers": layer_arns if layer_arns else [],
                                "MemorySize": memory_size,
                                "Timeout": timeout,
                                "EphemeralStorage": {"Size": ephemeral_size},
                            }
                        )
                    )
                logger.info(
                    "Updated existing node Lambda",
                    extra={"function_name": function_name, "packaging": packaging},
                )
                return self._publish_lambda_version(function_name)
            raise

    def apply_log_retention(self, function_name: str) -> None:
        """Set the configured retention on a provisioned function's log group.

        Lambda creates ``/aws/lambda/{function_name}`` implicitly on first
        invocation with no retention policy, i.e. never expire. That makes the
        step-logs API's ``retentionDays`` a claim about a policy nothing set. So
        the group is created up front (idempotent) and the policy applied to it.

        Best-effort by design: retention is an operational property, not a
        correctness one, so a failure here is logged and the deploy proceeds. A
        pipeline that works with unbounded log retention beats a deploy that
        fails because a retention call was throttled.
        """
        if self._step_log_retention_days <= 0:
            return
        log_group = f"/aws/lambda/{function_name}"
        try:
            self._logs.create_log_group(logGroupName=log_group)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code != "ResourceAlreadyExistsException":
                logger.warning(
                    "Could not create node log group; skipping retention",
                    extra={"log_group": log_group, "error_code": code},
                )
                return
        try:
            self._logs.put_retention_policy(
                logGroupName=log_group,
                retentionInDays=self._step_log_retention_days,
            )
        except ClientError as exc:
            logger.warning(
                "Could not set node log retention",
                extra={
                    "log_group": log_group,
                    "error_code": exc.response["Error"]["Code"],
                },
            )

    def _create_function_after_delete(self, create_kwargs: dict[str, Any]) -> None:
        """``create_function`` immediately after a delete, absorbing propagation lag.

        ``delete_function`` returns before the name is always free for reuse;
        an immediate ``create_function`` can briefly throw
        ``ResourceConflictException``. Retry a few times with a short
        back-off, then re-raise.
        """
        attempts = 5
        for attempt in range(1, attempts + 1):
            try:
                self._create_function_when_role_assumable(create_kwargs)
                return
            except ClientError as exc:
                code = exc.response["Error"]["Code"]
                if code != "ResourceConflictException" or attempt == attempts:
                    raise
                sleep_seconds = min(2**attempt, 10)
                logger.info(
                    "create_function still conflicting after delete; retrying",
                    extra={
                        "function_name": create_kwargs.get("FunctionName", ""),
                        "attempt": attempt,
                        "sleep_seconds": sleep_seconds,
                    },
                )
                time.sleep(sleep_seconds)

    #: IAM is eventually consistent: a role created moments ago is not yet visible
    #: to Lambda's control plane, and ``create_function`` rejects it with this text.
    _ROLE_NOT_ASSUMABLE = "cannot be assumed by Lambda"
    #: The same propagation window, surfacing one step later: Lambda creates a KMS
    #: grant for the function's environment variables on behalf of the execution
    #: role, and KMS rejects a principal IAM has not propagated yet. Seen on a fresh
    #: environment's hydration (``Default-Document-Pipeline``): "…the KMS key is
    #: invalid for CreateGrant … ARN does not refer to a valid principal".
    _ROLE_NOT_PROPAGATED_FOR_KMS = "does not refer to a valid principal"
    #: The same propagation window, surfacing one step later still: ``create_event_source_mapping``
    #: validates that the trigger function's execution role trusts ``lambda.amazonaws.com``, and for
    #: the first few seconds of a just-created role's life answers
    #: ``InvalidParameterValueException: Please add Lambda as a Trusted Entity for arn:…:role/…``.
    #: Seen on a fresh environment's hydration (``Default-Office-Pipeline``, 123456789012): the
    #: trigger role was created a few calls earlier, its trust policy had not propagated when the
    #: SQS→trigger ESM was created, the deploy rolled back and deleted the role, and the pipeline
    #: was left ``failed`` — intermittently, since it is a timing window. Same class as the two
    #: signatures above, one API later; the trust IS ``lambda.amazonaws.com`` (see
    #: ``_create_trigger_role``), so this is never a genuinely wrong policy, only an unpropagated one.
    _ROLE_NOT_TRUSTED_FOR_ESM = "add Lambda as a Trusted Entity"
    #: And for the role's PERMISSIONS rather than its trust: ``create_event_source_mapping``
    #: also checks the execution role can read the queue, and the role and its inline
    #: grant were created a few calls earlier. On fresh installs one or two seeded pipelines
    #: failed this way: "The function execution role does not have permissions to call
    #: ReceiveMessage on SQS". In the failing case the shared ``…-tenant-trigger`` role was created 10s before the call, and
    #: its ``TriggerQueue`` statement grants sqs:ReceiveMessage on ``{prefix}-{env}-pipe-*``
    #: — propagation, not a missing permission.
    _ROLE_NOT_PERMITTED_FOR_ESM = "does not have permissions to call ReceiveMessage on SQS"

    def _create_function_when_role_assumable(self, create_kwargs: dict[str, Any]) -> dict[str, Any]:
        """``create_function``, waiting out IAM propagation of a just-created role.

        The trigger role (and, on a cold start, the node role) is created a few
        calls before the function that uses it. Lambda validates the role at
        ``create_function`` time and, for the first several seconds of a role's
        life, answers ``InvalidParameterValueException: The role defined for the
        function cannot be assumed by Lambda`` — indistinguishable from a wrong
        trust policy except that it stops happening. Reproduced on a fresh
        environment: every hydrated pipeline failed here, and because the
        rollback deletes the role, every redeploy recreated it and hit the same
        window. Any other error, or the same error past the window, is re-raised.

        Every pipeline function (node and trigger) is created here, so this is where
        ``network.private_deployment`` puts them in the VPC: they call the API, which then
        answers only through the endpoint there (``shared_utilities.runtime_network``).
        """
        return self._call_when_role_assumable(
            self._lambda.create_function, with_runtime_network(create_kwargs), operation="create"
        )

    def _update_configuration_when_role_assumable(self, update_kwargs: dict[str, Any]) -> Any:
        """``update_function_configuration`` with a ``Role``, through the same window.

        The UPDATE path meets the propagation window too, whenever the call moves an
        existing function onto a role created moments earlier. That is every redeploy of
        a pipeline whose trigger Lambda predates the dedicated trigger role: the role is
        created, the function is repointed at it in the next call, and Lambda answers
        "cannot be assumed by Lambda". Seen when redeploying such a pipeline; the
        rollback then deleted the new role, so every retry of the redeploy recreated it
        and failed identically — the pipeline could not be redeployed at all.
        """
        # with_runtime_network: a function made before network.private_deployment was turned
        # on joins the VPC on its next deploy (found 2026-12-17: a node made while the
        # API was public could no longer resolve the private API's name).
        return self._call_when_role_assumable(
            self._lambda.update_function_configuration,
            with_runtime_network(update_kwargs),
            operation="update",
        )

    def _call_when_role_assumable(
        self, call: Any, kwargs: dict[str, Any], *, operation: str
    ) -> Any:
        """Run a Lambda control-plane ``call``, retrying only the IAM propagation errors."""
        attempts = 8
        for attempt in range(1, attempts + 1):
            try:
                return call(**kwargs)
            except ClientError as exc:
                error = exc.response["Error"]
                message = str(error.get("Message", ""))
                if (
                    error["Code"] != "InvalidParameterValueException"
                    or not (
                        self._ROLE_NOT_ASSUMABLE in message
                        or self._ROLE_NOT_PROPAGATED_FOR_KMS in message
                        or self._ROLE_NOT_TRUSTED_FOR_ESM in message
                        or self._ROLE_NOT_PERMITTED_FOR_ESM in message
                    )
                    or attempt == attempts
                ):
                    raise
                sleep_seconds = min(2**attempt, 10)
                logger.info(
                    "Function role not yet assumable by Lambda (IAM propagation); retrying",
                    extra={
                        "function_name": kwargs.get("FunctionName", ""),
                        "operation": operation,
                        "attempt": attempt,
                        "sleep_seconds": sleep_seconds,
                    },
                )
                time.sleep(sleep_seconds)
        raise AssertionError("unreachable")  # pragma: no cover

    def _publish_lambda_version(self, function_name: str) -> str:
        """Publish an immutable Lambda version and return its qualified ARN.

        Pinning the qualified ARN (``…:function:{name}:{version}``) into the
        generated ASL means an as-ran re-run invokes the exact code that ran,
        never today's ``$LATEST``. Waits for
        the function to settle before publishing so the version captures the
        just-written code.

        Returns:
            The qualified function ARN (``{unqualified_arn}:{version}``).
        """
        self._wait_for_function_updated(function_name)
        resp = self._lambda.publish_version(FunctionName=function_name)
        qualified_arn: str = resp["FunctionArn"]
        logger.info(
            "Published node Lambda version",
            extra={
                "function_name": function_name,
                "version": resp.get("Version"),
                "qualified_arn": qualified_arn,
            },
        )
        return qualified_arn

    # ------------------------------------------------------------------
    # Step Functions execution logging (per-pipeline vended log group)
    # ------------------------------------------------------------------

    def sfn_log_group_name(self, tenant_id: str, pipeline_id: str) -> str:
        """Return the vended log-group name for this pipeline's state machine."""
        return build_sfn_log_group_name(
            self._resource_prefix, self._environment, tenant_id, pipeline_id
        )

    def _sfn_log_group_arn(self, log_group_name: str) -> str:
        """Return the ``:*``-suffixed ARN Step Functions requires for a destination.

        Step Functions rejects a bare log-group ARN; the destination must be the
        all-streams form ending in ``:*``.
        """
        return f"arn:aws:logs:{self._region}:{self._account_id}:log-group:{log_group_name}:*"

    def ensure_sfn_log_group(self, tenant_id: str, pipeline_id: str) -> str:
        """Create (idempotently) the pipeline's vended log group and return its ARN.

        Returns the ``:*`` destination ARN on success, or ``""`` when logging is
        disabled or the group could not be created.

        BEST-EFFORT ON PURPOSE. Step Functions validates the destination during
        ``CreateStateMachine``, so pointing at a group that does not exist fails
        the whole deploy. Returning ``""`` here makes the caller create the state
        machine with no logging configuration at all — observability degrades,
        the pipeline still deploys. A logging problem must never be able to take
        down the deploy path.
        """
        if not self._sfn_logging_enabled:
            return ""

        log_group = self.sfn_log_group_name(tenant_id, pipeline_id)
        try:
            self._logs.create_log_group(logGroupName=log_group)
            logger.info("Created SFN vended log group", extra={"log_group": log_group})
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code != "ResourceAlreadyExistsException":
                logger.warning(
                    "Could not create SFN log group; deploying without execution logging",
                    extra={"log_group": log_group, "error_code": code},
                )
                return ""

        if self._step_log_retention_days > 0:
            try:
                self._logs.put_retention_policy(
                    logGroupName=log_group,
                    retentionInDays=self._step_log_retention_days,
                )
            except ClientError as exc:
                # Retention is operational, not correctness — the group exists
                # and is usable, so keep logging enabled.
                logger.warning(
                    "Could not set SFN log group retention",
                    extra={
                        "log_group": log_group,
                        "error_code": exc.response.get("Error", {}).get("Code", ""),
                    },
                )

        return self._sfn_log_group_arn(log_group)

    def ensure_sfn_log_subscription(self, log_group_name: str) -> bool:
        """Subscribe the step-lifecycle ingest Lambda to a pipeline's log group.

        Idempotent: ``put_subscription_filter`` overwrites a filter of the same
        name. Returns True when a filter is in place.

        The filter pattern keeps only the history event types the ingest
        actually maps. Level ``ALL`` emits several events per task
        (``LambdaFunctionScheduled`` / ``Started`` / ``Succeeded`` ...) that the
        consumer discards anyway, and CloudWatch bills subscription delivery per
        byte — filtering at the source is the difference between paying for the
        events we use and paying for all of them.

        Best-effort: a failure here means step lifecycle arrives only via
        ``execution_event_processor`` (on execution-status change) instead of
        per-step. That is a latency regression, not a data loss, so it must not
        fail the deploy.
        """
        if not (self._sfn_logging_enabled and log_group_name and self._sfn_events_ingest_arn):
            return False
        try:
            self._logs.put_subscription_filter(
                logGroupName=log_group_name,
                filterName=SFN_LOG_SUBSCRIPTION_FILTER_NAME,
                filterPattern=SFN_LOG_SUBSCRIPTION_FILTER_PATTERN,
                destinationArn=self._sfn_events_ingest_arn,
            )
        except (ClientError, BotoCoreError) as exc:
            # BotoCoreError too (endpoint/connection/parsing failures): the
            # docstring's "must not fail the deploy" has to hold for every way
            # the call can fail, not only a service-side rejection.
            error_code = (
                exc.response.get("Error", {}).get("Code", "")
                if isinstance(exc, ClientError)
                else type(exc).__name__
            )
            logger.warning(
                "Could not subscribe step-lifecycle ingest to SFN log group",
                extra={"log_group": log_group_name, "error_code": error_code},
            )
            return False
        logger.info(
            "Subscribed step-lifecycle ingest to SFN log group",
            extra={"log_group": log_group_name, "destination": self._sfn_events_ingest_arn},
        )
        return True

    def ensure_state_machine_logging(self, state_machine_arn: str, log_group_arn: str) -> bool:
        """Attach the logging configuration to an existing state machine.

        Used on the redeploy path when the ASL is byte-identical: without this
        an already-deployed state machine would never gain logging, because the
        definition-unchanged branch skips ``UpdateStateMachine`` entirely.

        Best-effort for the same reason as :meth:`ensure_sfn_log_group`.
        """
        if not log_group_arn:
            return False
        try:
            self._sfn.update_state_machine(
                stateMachineArn=state_machine_arn,
                loggingConfiguration=self._logging_configuration(log_group_arn),
            )
        except ClientError as exc:
            logger.warning(
                "Could not attach logging configuration to state machine",
                extra={
                    "state_machine_arn": state_machine_arn,
                    "error_code": exc.response.get("Error", {}).get("Code", ""),
                },
            )
            return False
        return True

    def delete_sfn_log_group(self, log_group_name: str) -> None:
        """Delete a pipeline's vended log group (idempotent).

        Deleting the group also removes its subscription filter, so there is no
        separate filter teardown.
        """
        if not log_group_name:
            return
        try:
            self._logs.delete_log_group(logGroupName=log_group_name)
            logger.info("Deleted SFN vended log group", extra={"log_group": log_group_name})
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code not in ("ResourceNotFoundException", "ResourceNotFound"):
                logger.warning(
                    "Could not delete SFN log group",
                    extra={"log_group": log_group_name, "error_code": code},
                )

    @staticmethod
    def _logging_configuration(log_group_arn: str) -> dict[str, Any]:
        """Build the SFN ``loggingConfiguration`` for a vended log group.

        ``level=ALL`` is required: the step-lifecycle consumer needs per-state
        entered/exited/failed events, and any narrower level omits them.

        ``includeExecutionData=False`` is deliberate. Execution data is the
        state input/output payloads, which for this platform contain asset
        metadata and resolved node configuration — the node middleware already
        persists those to S3 under a tenant-scoped prefix with secrets replaced
        by references. Including them here would duplicate that payload into
        CloudWatch with no redaction and no tenant scoping on the read path.
        """
        return {
            "level": "ALL",
            "includeExecutionData": False,
            "destinations": [{"cloudWatchLogsLogGroup": {"logGroupArn": log_group_arn}}],
        }

    def create_sfn_state_machine(
        self,
        pipeline_id: str,
        asl_definition: dict,
        role_arn: str,
        log_group_arn: str = "",
    ) -> str:
        """Create a Step Functions state machine from an ASL definition.

        Args:
            pipeline_id: Pipeline identifier (drives the state machine name).
            asl_definition: The ASL document.
            role_arn: Execution role ARN.
            log_group_arn: Optional vended log-group destination ARN from
                :meth:`ensure_sfn_log_group`. When empty the state machine is
                created with NO logging configuration.

        Returns the state machine ARN.
        """
        sfn_name = self._pipeline_sfn_name(pipeline_id)
        definition_str = json.dumps(asl_definition)
        logging_kwargs: dict[str, Any] = (
            {"loggingConfiguration": self._logging_configuration(log_group_arn)}
            if log_group_arn
            else {}
        )

        try:
            resp = self._sfn.create_state_machine(
                name=sfn_name,
                definition=definition_str,
                roleArn=role_arn,
                type="STANDARD",
                **logging_kwargs,
                tags=[
                    {"key": key, "value": value}
                    for key, value in merge_custom_tags(
                        {
                            "PipelineId": pipeline_id,
                            "ManagedBy": "PipelineProvisioner",
                        }
                    ).items()
                ],
            )
            arn = resp["stateMachineArn"]
            logger.info(
                "Created SFN state machine",
                extra={"sfn_name": sfn_name, "arn": arn},
            )
            return arn
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "StateMachineAlreadyExists":
                # Update existing for idempotency
                existing_arn = (
                    f"arn:aws:states:{self._region}:{self._account_id}:stateMachine:{sfn_name}"
                )
                self._sfn.update_state_machine(
                    stateMachineArn=existing_arn,
                    definition=definition_str,
                    roleArn=role_arn,
                    **logging_kwargs,
                )
                logger.info(
                    "Updated existing SFN state machine",
                    extra={"sfn_name": sfn_name, "arn": existing_arn},
                )
                return existing_arn
            raise

    def update_lambda_code(
        self,
        pipeline_id: str,
        node: NodeConfig,
        s3_package_uri: str,
    ) -> str:
        """Point an existing node Lambda at a new S3 artifact.

        Calls ``UpdateFunctionCode`` for the Lambda named after
        ``(pipeline_id, node.alias)`` and returns the function ARN.
        Used by the incremental redeploy path when
        ``compute_resource_diff`` classifies the Lambda into
        ``lambdas_to_update_code`` because the artifact SHA changed.

        Args:
            pipeline_id: Owning pipeline ID — used to derive the
                function name via :meth:`_pipeline_lambda_name`.
            node: Node whose Lambda is being updated. ``node.alias``
                selects the Lambda.
            s3_package_uri: ``s3://bucket/key`` of the new handler ZIP.

        Returns:
            The Lambda function ARN.
        """
        function_name = self._pipeline_lambda_name(pipeline_id, node.alias)
        bucket, key = _parse_s3_uri(s3_package_uri)

        self._lambda.update_function_code(
            FunctionName=function_name,
            S3Bucket=bucket,
            S3Key=key,
        )
        resp = self._lambda.get_function(FunctionName=function_name)
        arn: str = resp["Configuration"]["FunctionArn"]
        logger.info(
            "Updated Lambda code",
            extra={"function_name": function_name, "arn": arn, "s3_uri": s3_package_uri},
        )
        return arn

    def update_lambda_configuration(
        self,
        pipeline_id: str,
        node: NodeConfig,
        environment: dict[str, str] | None = None,
        memory_size: int | None = None,
        timeout: int | None = None,
    ) -> str:
        """Update environment / memory / timeout on an existing node Lambda.

        Calls ``UpdateFunctionConfiguration`` for the Lambda named
        after ``(pipeline_id, node.alias)`` and returns the function
        ARN. Used by the incremental redeploy path when
        ``compute_resource_diff`` classifies the Lambda into
        ``lambdas_to_update_config`` because the config hash changed.

        Only the fields whose parameters are provided are included in
        the API call, so callers can update a single dimension (env,
        memory, or timeout) without disturbing the others.

        Args:
            pipeline_id: Owning pipeline ID.
            node: Node whose Lambda is being updated.
            environment: New environment variables map. When ``None``
                the call leaves the existing environment untouched.
            memory_size: New Lambda memory size in MB, or ``None`` to
                leave unchanged.
            timeout: New Lambda timeout in seconds, or ``None`` to
                leave unchanged.

        Returns:
            The Lambda function ARN.

        Raises:
            ValueError: If no field is provided (all three ``None``).
        """
        if environment is None and memory_size is None and timeout is None:
            raise ValueError(
                "update_lambda_configuration requires at least one of"
                " environment, memory_size, or timeout"
            )

        function_name = self._pipeline_lambda_name(pipeline_id, node.alias)
        kwargs: dict[str, Any] = {"FunctionName": function_name}
        if environment is not None:
            # The env replaces the function's whole environment, so the retry policy
            # goes back in. Its budget depends on the timeout: the one being set, or
            # the function's current one.
            effective_timeout = (
                timeout
                if timeout is not None
                # get_function, not get_function_configuration: the provisioner
                # role holds lambda:GetFunction only.
                else self._lambda.get_function(FunctionName=function_name)["Configuration"].get(
                    "Timeout"
                )
            )
            kwargs["Environment"] = {
                "Variables": with_sdk_retry_env(environment, effective_timeout)
            }
        if memory_size is not None:
            kwargs["MemorySize"] = memory_size
        if timeout is not None:
            kwargs["Timeout"] = timeout

        # WAIT FIRST, THEN RETRY ON CONFLICT. Two mutators can target one function during
        # a deploy: `_provision_lambdas_parallel` submits `lambdas_to_update_code` and
        # `lambdas_to_update_config` to the same executor, and tier 2 also publishes a
        # version per node. Lambda rejects any second mutating call with
        # `ResourceConflictException` while `LastUpdateStatus` is `InProgress`.
        #
        # The pre-wait alone is not sufficient and that was measured, not assumed: after
        # adding it, deploys still failed because the waiter returned while the function
        # was settled and a version publish began in the gap before this call. The
        # function's version list showed a new version published within seconds of each
        # failure. The caller's retry wrapper does not rescue it either — it backs off
        # ~1.5 s per attempt for three attempts, and a publish outlives that.
        #
        # So the conflict is absorbed HERE, where the waiter can be re-entered: on each
        # conflict, wait for whatever is in flight to finish and try again. Bounded, so a
        # genuinely stuck function fails rather than looping.
        self._wait_for_function_updated(function_name)
        for attempt in range(_CONFIG_UPDATE_CONFLICT_ATTEMPTS):
            try:
                self._lambda.update_function_configuration(**kwargs)
                break
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ResourceConflictException":
                    raise
                if attempt == _CONFIG_UPDATE_CONFLICT_ATTEMPTS - 1:
                    raise
                logger.info(
                    "Configuration update conflicted with an in-flight update; waiting",
                    extra={
                        "function_name": function_name,
                        "attempt": attempt + 1,
                        "max_attempts": _CONFIG_UPDATE_CONFLICT_ATTEMPTS,
                    },
                )
                self._wait_for_function_updated(function_name)
        resp = self._lambda.get_function(FunctionName=function_name)
        arn: str = resp["Configuration"]["FunctionArn"]
        logger.info(
            "Updated Lambda configuration",
            extra={
                "function_name": function_name,
                "arn": arn,
                "updated_fields": [
                    k for k in ("environment", "memory_size", "timeout") if locals()[k] is not None
                ],
            },
        )
        return arn

    def update_state_machine(
        self,
        state_machine_arn: str,
        asl_definition: dict[str, Any],
        role_arn: str | None = None,
        log_group_arn: str = "",
    ) -> None:
        """Point an existing SFN state machine at a new ASL definition.

        Calls ``UpdateStateMachine`` to replace the ASL in place.
        Optionally rotates the ``roleArn`` in the same call — leave
        ``role_arn=None`` to preserve the existing role binding, which
        is the common case for incremental redeploys where only the
        definition changed.

        Args:
            state_machine_arn: Full SFN state machine ARN.
            asl_definition: The new ASL document as a Python dict (will
                be JSON-serialised).
            role_arn: Optional replacement execution role ARN. When
                ``None`` the existing role binding is preserved.
            log_group_arn: Optional vended log-group destination ARN. When
                empty the existing logging configuration is left untouched
                (omitting the key is a no-op, not a disable).
        """
        kwargs: dict[str, Any] = {
            "stateMachineArn": state_machine_arn,
            "definition": json.dumps(asl_definition),
        }
        if role_arn is not None:
            kwargs["roleArn"] = role_arn
        if log_group_arn:
            kwargs["loggingConfiguration"] = self._logging_configuration(log_group_arn)

        self._sfn.update_state_machine(**kwargs)
        logger.info(
            "Updated SFN state machine",
            extra={"state_machine_arn": state_machine_arn},
        )

    def publish_state_machine_version(
        self,
        state_machine_arn: str,
        description: str | None = None,
    ) -> str:
        """Publish an immutable version of a state machine and return its ARN.

        Wraps ``PublishStateMachineVersion``. The returned ARN
        (``{state_machine_arn}:{version}``) is an immutable snapshot of the
        current ASL that ``StartExecution`` can target directly (see
        :meth:`create_or_update_state_machine_alias`), so a past execution can
        always be replayed against the exact definition that ran even after the
        pipeline is edited.

        Args:
            state_machine_arn: The base (unqualified) state machine ARN.
            description: Optional human-readable description recorded on the
                published version.

        Returns:
            The published version ARN (``{state_machine_arn}:{N}``).
        """
        kwargs: dict[str, Any] = {"stateMachineArn": state_machine_arn}
        if description is not None:
            kwargs["description"] = description
        resp = self._sfn.publish_state_machine_version(**kwargs)
        version_arn: str = resp["stateMachineVersionArn"]
        logger.info(
            "Published SFN state machine version",
            extra={"state_machine_arn": state_machine_arn, "version_arn": version_arn},
        )
        return version_arn

    def create_or_update_state_machine_alias(
        self,
        alias_name: str,
        version_arn: str,
    ) -> str:
        """Point an environment alias at a published state-machine version.

        Creates the alias on first use, then moves it (100% routing) on every
        subsequent definition change. ``StartExecution`` targets the alias ARN
        so new runs bind to the current version while in-flight runs keep the
        version they started on.

        The base state-machine ARN is derived from ``version_arn`` by stripping
        the trailing ``:{version}`` qualifier; the alias ARN replaces the
        ``stateMachine`` resource segment with ``stateMachine/{alias_name}``
        equivalently via ``CreateStateMachineAlias``.

        Args:
            alias_name: Environment alias (e.g. ``"production"``/``"staging"``).
            version_arn: Published version ARN to route 100% of traffic to.

        Returns:
            The alias ARN.
        """
        routing = [{"stateMachineVersionArn": version_arn, "weight": 100}]
        try:
            resp = self._sfn.create_state_machine_alias(
                name=alias_name,
                routingConfiguration=routing,
            )
            alias_arn: str = resp["stateMachineAliasArn"]
            logger.info(
                "Created SFN state machine alias",
                extra={"alias": alias_name, "version_arn": version_arn, "alias_arn": alias_arn},
            )
            return alias_arn
        except ClientError as exc:
            # Alias already exists — move it to the new version (idempotent).
            if exc.response["Error"]["Code"] not in (
                "ConflictException",
                "StateMachineAliasAlreadyExists",
            ):
                raise
            base_arn = version_arn.rsplit(":", 1)[0]
            alias_arn = f"{base_arn}:{alias_name}"
            self._sfn.update_state_machine_alias(
                stateMachineAliasArn=alias_arn,
                routingConfiguration=routing,
            )
            logger.info(
                "Moved SFN state machine alias",
                extra={"alias": alias_name, "version_arn": version_arn, "alias_arn": alias_arn},
            )
            return alias_arn

    def redrive_execution(self, execution_arn: str) -> None:
        """Resume a failed execution from its failed step.

        Native Step Functions ``RedriveExecution`` — re-runs only the unsuccessful
        states of the SAME execution (no new execution). Eligible only within the
        14-day redrive window (caller validates via domain.redrive).
        """
        self._sfn.redrive_execution(executionArn=execution_arn)
        logger.info("Resumed (redrove) execution", extra={"execution_arn": execution_arn})

    def stop_execution(self, execution_arn: str, cause: str = "Aborted by user") -> None:
        """Abort a running execution — native StopExecution."""
        self._sfn.stop_execution(executionArn=execution_arn, cause=cause)
        logger.info("Aborted execution", extra={"execution_arn": execution_arn})

    def prune_state_machine_versions(
        self,
        state_machine_arn: str,
        keep_version_arns: set[str],
        keep_recent: int = 5,
    ) -> list[str]:
        """Delete unreferenced published SFN versions, respecting the quota.

        Keeps every version in ``keep_version_arns`` (e.g. the current alias
        target plus any version still referenced by a hot-window execution) and
        the ``keep_recent`` most-recent versions as a safety window; deletes the
        rest. This bounds version accretion against the Step Functions
        state-machine version quota.

        Returns the list of deleted version ARNs. Delete failures are logged and
        skipped (best-effort hygiene, never fails a deploy).

        NOTE: the caller supplies ``keep_version_arns``. Cross-referencing
        against live hot-window executions is wired later once the execution
        index exists; until then callers pass the alias target + manifest ARNs.
        """
        try:
            versions = self._list_state_machine_version_arns(state_machine_arn)
        except ClientError:
            logger.exception(
                "Failed to list SFN versions; skipping prune",
                extra={"state_machine_arn": state_machine_arn},
            )
            return []

        # versions are returned newest-first; protect the recent safety window.
        protected = set(keep_version_arns) | set(versions[:keep_recent])
        deleted: list[str] = []
        for version_arn in versions[keep_recent:]:
            if version_arn in protected:
                continue
            try:
                self._sfn.delete_state_machine_version(stateMachineVersionArn=version_arn)
                deleted.append(version_arn)
            except ClientError:
                logger.exception(
                    "Failed to delete SFN version (skipping)",
                    extra={"version_arn": version_arn},
                )
        logger.info(
            "Pruned SFN state machine versions",
            extra={
                "state_machine_arn": state_machine_arn,
                "deleted_count": len(deleted),
                "kept_count": len(versions) - len(deleted),
            },
        )
        return deleted

    def _list_state_machine_version_arns(self, state_machine_arn: str) -> list[str]:
        """Return published version ARNs for a state machine, newest-first."""
        arns: list[str] = []
        kwargs: dict[str, Any] = {"stateMachineArn": state_machine_arn, "maxResults": 100}
        while True:
            resp = self._sfn.list_state_machine_versions(**kwargs)
            arns.extend(v["stateMachineVersionArn"] for v in resp.get("stateMachineVersions", []))
            next_token = resp.get("nextToken")
            if not next_token:
                break
            kwargs["nextToken"] = next_token
        return arns

    def prune_lambda_versions(
        self,
        function_name: str,
        keep_recent: int = 5,
    ) -> list[str]:
        """Delete old published Lambda versions beyond a recent safety window.

        Keeps ``$LATEST`` and the ``keep_recent`` most-recent numbered versions
        (which cover any hot-window execution's pinned code, since a new version
        is published on every deploy), deleting older ones to stay within the
        Lambda code-storage quota.

        Returns the list of deleted version numbers. Best-effort: delete
        failures are logged and skipped.
        """
        try:
            resp = self._lambda.list_versions_by_function(FunctionName=function_name)
        except ClientError:
            logger.exception(
                "Failed to list Lambda versions; skipping prune",
                extra={"function_name": function_name},
            )
            return []

        numbered = sorted(
            (v["Version"] for v in resp.get("Versions", []) if v["Version"] != "$LATEST"),
            key=int,
        )
        to_delete = numbered[:-keep_recent] if keep_recent > 0 else numbered
        deleted: list[str] = []
        for version in to_delete:
            try:
                self._lambda.delete_function(FunctionName=function_name, Qualifier=version)
                deleted.append(version)
            except ClientError:
                logger.exception(
                    "Failed to delete Lambda version (skipping)",
                    extra={"function_name": function_name, "version": version},
                )
        if deleted:
            logger.info(
                "Pruned Lambda versions",
                extra={"function_name": function_name, "deleted": deleted},
            )
        return deleted

    def create_iam_role(
        self,
        pipeline_id: str,
        role_name: str | None = None,
        *,
        tenant_id: str | None = None,
        node_types: Collection[str] | None = None,
        live_source: bool = False,
        state: StateGrant | None,
    ) -> str:
        """Create an IAM execution role for a pipeline.

        The role trusts Lambda and Step Functions services.
        Returns the role ARN.

        Args:
            pipeline_id: Pipeline identifier.
            role_name: Optional explicit role name (defaults to the
                deterministic per-pipeline name).
            tenant_id: Tenant that owns the pipeline. When provided together
                with the provisioner's ``runtime_data_bucket``, the role's
                S3 access to the runtime-data bucket is confined to
                ``executions/{tenant_id}/*`` plus the read-only system
                artifact prefixes (enforced at the identity layer).
            node_types: The pipeline's node types. Used to attach only the
                capability statements the pipeline actually needs — currently the
                Rekognition set, which is added only when the pipeline contains a
                face node, and the AgentCore Web Search
                statement, which is added only when the pipeline contains the
                node types in ``WEB_SEARCH_NODE_TYPES`` (``web-search``,
                ``classify-entities-web``). ``None`` means
                "unknown", and the statements are omitted: a caller that cannot
                say what the pipeline contains should not be granted face APIs
                or web search on the strength of not knowing.
            live_source: The pipeline holds a node whose manifest declares
                ``service_identity: live-source-node``. The role is
                tagged ``ResourceType=live-source-pipeline-role``, which the custom
                authorizer binds to ``live-source-node`` beside ``pipeline-node``;
                ``False`` removes the tag from a role that had it, so a pipeline
                that drops those nodes loses the binding on its next deploy.
            state: The pipeline-state grant, or ``None`` for a pipeline
                without ``settings.state``. REQUIRED and keyword-only on purpose:
                a caller that forgets it fails at the call site instead of silently
                deploying a role without the grant (or keeping a stale one, since
                the inline policy is rewritten on every call).
        """
        # Refuse before anything exists: a role whose S3 access cannot be scoped is
        # never created (PipelineRoleScopeError), rather than created and left unscoped.
        self._build_s3_data_statements(tenant_id)
        if role_name is None:
            role_name = self._pipeline_role_name(pipeline_id)

        trust_policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {
                        "Service": [
                            "lambda.amazonaws.com",
                            "states.amazonaws.com",
                            # ecs_fargate nodes run their container AS THIS ROLE
                            # (the task definition's taskRoleArn), not as a
                            # shared cluster role. That is a tenant-isolation
                            # requirement, not a convenience: the derived
                            # bucket policy denies every writer that neither
                            # carries a TenantId principal tag nor is named
                            # `{prefix}-{env}-pipe-role-*`, so a shared task
                            # role cannot write a tenant's proxy at all
                            # (verified live: "explicit deny in a
                            # resource-based policy"). Reusing the per-pipeline
                            # role also means a container node gets exactly the
                            # permissions its Lambda equivalent has — one
                            # identity per pipeline, already tenant-scoped.
                            "ecs-tasks.amazonaws.com",
                        ]
                    },
                    "Action": "sts:AssumeRole",
                }
            ],
        }

        create_kwargs: dict[str, Any] = {
            "RoleName": role_name,
            "AssumeRolePolicyDocument": json.dumps(trust_policy),
            "Tags": [
                {"Key": key, "Value": value}
                for key, value in merge_custom_tags(
                    {
                        "PipelineId": pipeline_id,
                        "ManagedBy": "PipelineProvisioner",
                        # Set at birth so the boundary's tenant condition holds from
                        # the first deploy; re-applied on every deploy as well.
                        **({self.INTEGRATION_TENANT_TAG: tenant_id} if tenant_id else {}),
                        **self._caller_identity_tags(tenant_id),
                        **(
                            {self.RESOURCE_TYPE_TAG: self.LIVE_SOURCE_ROLE_TYPE}
                            if live_source and tenant_id
                            else {}
                        ),
                    }
                ).items()
            ],
        }
        if self._permissions_boundary_arn:
            create_kwargs["PermissionsBoundary"] = self._permissions_boundary_arn

        try:
            resp = self._iam.create_role(**create_kwargs)
            arn = resp["Role"]["Arn"]
            logger.info("Created IAM role", extra={"role_name": role_name, "arn": arn})
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "EntityAlreadyExists":
                raise
            # Role already exists — keep its ARN and refresh policies below so
            # redeploys pick up permission changes on the existing role.
            arn = self._iam.get_role(RoleName=role_name)["Role"]["Arn"]
            logger.info(
                "IAM role already exists; refreshing policies",
                extra={"role_name": role_name, "arn": arn},
            )
            # Boundary FIRST: IAM lets the provisioner write a policy onto a
            # pipeline role only when the role already carries the boundary.
            self._ensure_permissions_boundary(role_name)
            # The TRUST policy has to be refreshed too, not just the inline
            # permissions. CreateRole is the only call that would have applied
            # it, so an existing role keeps whatever principals it was born
            # with — which meant adding `ecs-tasks.amazonaws.com` above did
            # nothing for any pipeline that already existed, and RunTask failed
            # with "ECS was unable to assume the role ... verify that the role
            # being passed has the proper trust relationship". Reproduced live:
            # the task definition was correct and the role was correct, and the
            # launch still failed on the one document nothing updated.
            self._iam.update_assume_role_policy(
                RoleName=role_name,
                PolicyDocument=json.dumps(trust_policy),
            )
            # CreateRole is the only other place tags are written, so a role born
            # before the identity tags existed would never bind (see
            # _caller_identity_tags). Idempotent: TagRole overwrites.
            self._converge_caller_identity_tags(role_name, tenant_id)
            self._converge_live_source_tag(role_name, live_source=live_source and bool(tenant_id))

        self._apply_pipeline_role_policies(
            role_name, tenant_id=tenant_id, node_types=node_types, state=state
        )
        return arn

    #: ``ResourceType`` value marking a pipeline role that also acts as
    #: ``live-source-node`` (custom authorizer ``caller_binding``).
    RESOURCE_TYPE_TAG = "ResourceType"
    LIVE_SOURCE_ROLE_TYPE = "live-source-pipeline-role"

    def _converge_live_source_tag(self, role_name: str, *, live_source: bool) -> None:
        """Add or remove the live-source role tag on an EXISTING pipeline role.

        Read first so the common case (a pipeline that never held a live-source
        node) writes nothing. Removing matters as much as adding: an edited pipeline
        that drops the live-source nodes must stop acting as ``live-source-node``.
        """
        current = {
            t["Key"]: t["Value"]
            for page in self._iam.get_paginator("list_role_tags").paginate(RoleName=role_name)
            for t in page.get("Tags", [])
        }
        tagged = current.get(self.RESOURCE_TYPE_TAG) == self.LIVE_SOURCE_ROLE_TYPE
        if live_source and not tagged:
            self._iam.tag_role(
                RoleName=role_name,
                Tags=[{"Key": self.RESOURCE_TYPE_TAG, "Value": self.LIVE_SOURCE_ROLE_TYPE}],
            )
        elif not live_source and tagged:
            self._iam.untag_role(RoleName=role_name, TagKeys=[self.RESOURCE_TYPE_TAG])

    def live_source_secrets_statement(
        self, pipeline_id: str, *, tenant_id: str, node_aliases: Collection[str]
    ) -> dict[str, Any]:
        """The secret grant of a pipeline's live-source nodes.

        One TAMS pipeline serves every TAMS connector of the tenant, so the grant
        cannot name integration ids the way a bound ``integration_reference`` does.
        It is narrowed instead to the tenant's integration secret path, to secrets
        tagged ``integration_type=storage_connector`` and
        ``integration_provider=tams`` in the tenant, and to the live-source nodes'
        own functions (``lambda:SourceFunctionArn``). The permissions boundary's
        ``AllowBoundIntegrationSecretRead`` caps it again on the tenant tag.
        """
        if not tenant_id:
            raise ValueError("a live-source secret grant needs the pipeline's tenant")
        aliases = sorted(set(node_aliases))
        if not aliases:
            raise ValueError("a live-source secret grant needs at least one node")
        return {
            "Sid": "LiveSourceTamsIntegrationSecrets",
            "Effect": "Allow",
            "Action": "secretsmanager:GetSecretValue",
            "Resource": (
                f"arn:aws:secretsmanager:{self._region}:{self._account_id}:secret:"
                f"{self._resource_prefix}-{self._environment}/{tenant_id}/integration/*"
            ),
            "Condition": {
                "ArnEquals": {
                    "lambda:SourceFunctionArn": [
                        self.node_function_arn(pipeline_id, alias) for alias in aliases
                    ]
                },
                "StringEquals": {
                    "secretsmanager:ResourceTag/tenant_id": tenant_id,
                    "secretsmanager:ResourceTag/integration_type": "storage_connector",
                    "secretsmanager:ResourceTag/integration_provider": "tams",
                },
            },
        }

    def _ensure_permissions_boundary(self, role_name: str) -> None:
        """Set the pipeline boundary on an EXISTING role before any policy write.

                IAM accepts the provisioner's PutRolePolicy/AttachRolePolicy on a pipeline
                role only when the role already carries the stack-owned boundary
        . Re-setting the same boundary is a no-op in
                IAM, so this is safe on every redeploy; a role that predates the boundary
                converges here.
        """
        if self._permissions_boundary_arn:
            self._iam_call(
                "put_role_permissions_boundary",
                RoleName=role_name,
                PermissionsBoundary=self._permissions_boundary_arn,
            )

    def _iam_call(self, method_name: str, **kwargs: Any) -> Any:
        """Call ``self._iam.<method_name>(**kwargs)``, retrying concurrent changes.

        The tenant trigger role is shared by every pipeline of a tenant, so
        hydration deploying several of them at once makes IAM refuse overlapping
        writes with ``ConcurrentModificationException``. Retries that and IAM
        throttling up to ``_IAM_ATTEMPTS`` times with jittered exponential
        back-off; any other error is re-raised at once.
        """
        method = getattr(self._iam, method_name)
        role_name = kwargs.get("RoleName", "")
        for attempt in range(_IAM_ATTEMPTS):
            try:
                return method(**kwargs)
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                if code not in _IAM_RETRYABLE_CODES or attempt == _IAM_ATTEMPTS - 1:
                    raise
                sleep_seconds = min(_IAM_BACKOFF_CAP, _IAM_BACKOFF_BASE * 2**attempt) * (
                    random.uniform(0.5, 1.0)
                )
                logger.info(
                    "IAM write conflicted; retrying",
                    extra={
                        "operation": method_name,
                        "role_name": role_name,
                        "error_code": code,
                        "attempt": attempt + 1,
                        "sleep_seconds": round(sleep_seconds, 3),
                    },
                )
                time.sleep(sleep_seconds)
        raise AssertionError("unreachable")  # pragma: no cover

    def get_role_id(self, pipeline_id: str, role_name: str | None = None) -> str:
        """Return the stable IAM ``RoleId`` (``AROA…``) of a pipeline's role.

        The RoleId changes whenever the role is deleted and recreated (even
        under the same name). Lambda's managed-key env-var decrypt grant is
        bound to it, so the deploy worker records it in the manifest to detect
        role churn. Returns an empty string if the role is absent.
        """
        if role_name is None:
            role_name = self._pipeline_role_name(pipeline_id)
        try:
            return self._iam.get_role(RoleName=role_name)["Role"]["RoleId"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchEntity", "NoSuchEntityException"):
                return ""
            raise

    @property
    def resource_prefix(self) -> str:
        """The deployment's resource prefix — also the head of its secret paths."""
        return self._resource_prefix

    @property
    def environment(self) -> str:
        return self._environment

    #: Inline policy holding every node's integration-secret grant (node-credentials).
    INTEGRATION_SECRETS_POLICY_NAME = "PipelineIntegrationSecrets"
    #: Role tag the permissions boundary compares against a secret's ``tenant_id`` tag.
    INTEGRATION_TENANT_TAG = "IntegrationTenantId"
    #: Role tags the custom authorizer reads to bind a role's SIGNED identity (the
    #: ``X-ML-Identity-Proof`` the node middleware sends). With
    #: ``ManagedBy=PipelineProvisioner`` they make a node role its tenant's
    #: ``pipeline-node`` and the tenant trigger role its tenant's
    #: ``pipeline-trigger``, and nothing else; the deployment pair stops another
    #: deployment in the same account from binding them.
    CALLER_TENANT_TAG = "TenantId"
    DEPLOYMENT_PREFIX_TAG = "media_lake_resource_prefix"
    DEPLOYMENT_ENV_TAG = "media_lake_env"

    def _caller_identity_tags(self, tenant_id: str | None) -> dict[str, str]:
        """The authorizer's binding tags for a runtime role (empty without a tenant)."""
        if not tenant_id:
            return {}
        tags = {self.CALLER_TENANT_TAG: tenant_id}
        if self._resource_prefix and self._environment:
            tags[self.DEPLOYMENT_PREFIX_TAG] = self._resource_prefix
            tags[self.DEPLOYMENT_ENV_TAG] = self._environment
        return tags

    def _converge_caller_identity_tags(self, role_name: str, tenant_id: str | None) -> None:
        """Write the binding tags onto an EXISTING role (CreateRole covers new ones).

        The tenant trigger role is one role shared by every pipeline of the tenant, so
        concurrent deploys (deploying every pipeline of the tenant at once) converge the same
        role: skip the write when the tags are already there, and retry IAM's
        ``ConcurrentModification`` instead of failing the deploy on it.
        """
        tags = self._caller_identity_tags(tenant_id)
        if not tags:
            return
        attempts = 6
        for attempt in range(attempts):
            try:
                current = {
                    t["Key"]: t["Value"]
                    for page in self._iam.get_paginator("list_role_tags").paginate(
                        RoleName=role_name
                    )
                    for t in page.get("Tags", [])
                }
                if all(current.get(key) == value for key, value in tags.items()):
                    return
                self._iam.tag_role(
                    RoleName=role_name,
                    Tags=[{"Key": key, "Value": value} for key, value in tags.items()],
                )
                return
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code", "")
                if code != "ConcurrentModification" or attempt == attempts - 1:
                    raise
                time.sleep(min(0.5 * 2**attempt, 5.0))

    def node_function_arn(self, pipeline_id: str, node_alias: str) -> str:
        """The UNQUALIFIED ARN of a node's function — what ``lambda:SourceFunctionArn`` carries."""
        name = self._pipeline_lambda_name(pipeline_id, node_alias)
        return f"arn:aws:lambda:{self._region}:{self._account_id}:function:{name}"

    def apply_integration_secrets_policy(
        self,
        pipeline_id: str,
        *,
        tenant_id: str,
        policy: dict[str, Any] | None,
        role_name: str | None = None,
    ) -> None:
        """Converge the role's integration-secret grant on ``policy`` (``None`` = none).

        Called on EVERY deploy, including a no-op one, so a binding removed in the
        canvas loses its grant on the next deploy and a policy deleted out of band is
        restored. The role is tagged ``IntegrationTenantId`` first: the permissions
        boundary allows ``GetSecretValue`` only on secrets whose ``tenant_id`` tag
        equals it, so the tag is what makes a grant usable at all — and what makes a
        wrong grant for another tenant's secret unusable.
        """
        if role_name is None:
            role_name = self._pipeline_role_name(pipeline_id)
        if tenant_id:
            self._iam_call(
                "tag_role",
                RoleName=role_name,
                Tags=[{"Key": self.INTEGRATION_TENANT_TAG, "Value": tenant_id}],
            )
        if policy is None:
            try:
                self._iam.delete_role_policy(
                    RoleName=role_name, PolicyName=self.INTEGRATION_SECRETS_POLICY_NAME
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] not in ("NoSuchEntity", "NoSuchEntityException"):
                    raise
            return
        # A no-op redeploy reaches here without create_iam_role, so set the boundary
        # here too: IAM refuses the write on a role that does not carry it.
        self._ensure_permissions_boundary(role_name)
        self._iam.put_role_policy(
            RoleName=role_name,
            PolicyName=self.INTEGRATION_SECRETS_POLICY_NAME,
            PolicyDocument=json.dumps(policy),
        )
        logger.info(
            "Applied integration secrets policy",
            extra={
                "role_name": role_name,
                "statement_count": len(policy.get("Statement") or []),
            },
        )

    def create_trigger_role(
        self,
        pipeline_id: str,
        *,
        tenant_id: str,
        executions_table: str,
        pipelines_table: str,
        trigger_state_table: str,
        event_bus_name: str = "",
    ) -> str:
        """Create (or refresh) the TENANT's trigger execution role. Returns its ARN.

        One role per tenant, shared by every trigger Lambda of that tenant's
        pipelines. Its policy (:meth:`_build_trigger_role_policy`) has no
        pipeline-specific input — queue, state-machine and table grants are scoped
        to this deployment's ``{prefix}-{env}-pipe-*`` / ``pipeline-*`` namespace,
        and the only variable is ``tenant_id`` (the S3 ``executions/{tenant}/``
        prefixes). A role per pipeline was therefore one more IAM role per pipeline
        holding a byte-identical copy of its tenant's policy. ``pipeline_id`` is kept
        for the call signature and log context only.

        Because the role outlives any one pipeline, pipeline teardown and deploy
        rollback leave it in place (see :meth:`is_tenant_trigger_role`). It is still
        registered with the runtime resource registry, so the deprovision sweeper
        removes it (and releases the permissions boundary) on stack teardown.

        Until this existed the trigger Lambda ran as the per-pipeline NODE role — the
        same identity every node Lambda and the state machine use. That role could
        not stamp the execution row or gate a run group (no DynamoDB grant on those
        tables), and granting it those writes would have handed them to every node
        in the pipeline. The trigger's job is narrow — read its queue, write the
        execution prefix, start the state machine, keep its own bookkeeping — so it
        gets a role that says exactly that and nothing a node needs.

        Idempotent like :meth:`create_iam_role`: creates the role or refreshes its
        inline policy, so a permission change reaches existing pipelines on redeploy.

        Args:
            executions_table / pipelines_table / trigger_state_table: full table
                names. Run-group rows live in the PIPELINES table (``RUNGROUP#``),
                execution stamps in the executions table (``EXEC#``), and compound-
                trigger state in its own table — three tables, three grants.
        """
        # Refuse before anything exists (see create_iam_role).
        self._build_s3_data_statements(tenant_id)
        role_name = self.tenant_trigger_role_name(tenant_id)
        trust_policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    # Lambda only. Nothing else ever assumes the trigger role.
                    "Principal": {"Service": ["lambda.amazonaws.com"]},
                    "Action": "sts:AssumeRole",
                }
            ],
        }
        create_kwargs: dict[str, Any] = {
            "RoleName": role_name,
            "AssumeRolePolicyDocument": json.dumps(trust_policy),
            "Tags": [
                {"Key": key, "Value": value}
                for key, value in merge_custom_tags(
                    {
                        "TenantId": tenant_id,
                        "ManagedBy": "PipelineProvisioner",
                        "ResourceType": "tenant-trigger-role",
                        **self._caller_identity_tags(tenant_id),
                        **TRIGGER_SERVICE_CALLER_TAG,
                    }
                ).items()
            ],
        }
        if self._permissions_boundary_arn:
            create_kwargs["PermissionsBoundary"] = self._permissions_boundary_arn

        try:
            arn = self._iam.create_role(**create_kwargs)["Role"]["Arn"]
            logger.info(
                "Created tenant trigger IAM role",
                extra={"role_name": role_name, "arn": arn, "pipeline_id": pipeline_id},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "EntityAlreadyExists":
                raise
            arn = self._iam.get_role(RoleName=role_name)["Role"]["Arn"]
            # Boundary FIRST, as for the node role (create_iam_role).
            self._ensure_permissions_boundary(role_name)
            # The role is shared by the tenant's pipelines, so concurrent deploys
            # (hydration) collide on it: these writes go through _iam_call.
            self._iam_call(
                "update_assume_role_policy",
                RoleName=role_name,
                PolicyDocument=json.dumps(trust_policy),
            )
            # A role made before the tag existed gains it on its next deploy.
            self._iam_call(
                "tag_role",
                RoleName=role_name,
                Tags=[{"Key": k, "Value": v} for k, v in TRIGGER_SERVICE_CALLER_TAG.items()],
            )
            self._converge_caller_identity_tags(role_name, tenant_id)

        # Without this the trigger Lambda RUNS but cannot write a single log line
        # (no logs:CreateLogGroup / PutLogEvents), so a condition it evaluates wrong
        # is invisible — found live: four invocations, zero errors, no log group,
        # and three messages cycling through the queue's visibility timeout.
        # Same managed policy every other Lambda role here carries; idempotent.
        self._iam_call(
            "attach_role_policy",
            RoleName=role_name,
            PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
        )
        self._iam_call(
            "put_role_policy",
            RoleName=role_name,
            PolicyName="PipelineTriggerPolicy",
            PolicyDocument=json.dumps(
                self._build_trigger_role_policy(
                    tenant_id=tenant_id,
                    executions_table=executions_table,
                    pipelines_table=pipelines_table,
                    trigger_state_table=trigger_state_table,
                    event_bus_name=event_bus_name,
                )
            ),
        )
        return arn

    def _build_trigger_role_policy(
        self,
        *,
        tenant_id: str,
        executions_table: str,
        pipelines_table: str,
        trigger_state_table: str,
        event_bus_name: str = "",
    ) -> dict[str, Any]:
        """The trigger worker's inline policy — least privilege, by statement."""
        region, account = self._region, self._account_id
        prefix = f"{self._resource_prefix}-{self._environment}"

        def table_arn(name: str) -> str:
            return f"arn:aws:dynamodb:{region}:{account}:table/{name}"

        statements: list[dict[str, Any]] = [
            {
                # Its own queue (and DLQ for back-pressure re-queue). Covers the
                # ordered stage's FIFO queue too: the forwarding SendMessage and the
                # gate's mapping (ReceiveMessage, DeleteMessage, GetQueueAttributes).
                "Sid": "TriggerQueue",
                "Effect": "Allow",
                "Action": [
                    "sqs:ReceiveMessage",
                    "sqs:DeleteMessage",
                    "sqs:GetQueueAttributes",
                    "sqs:SendMessage",
                ],
                "Resource": f"arn:aws:sqs:{region}:{account}:{prefix}-pipe-*",
            },
            {
                # The gate's progressive hold (step 3): it sets a held
                # record's visibility to the next hold boundary. FIFO queues only;
                # a standard trigger queue re-queues instead and never needs it.
                "Sid": "OrderedTriggerHold",
                "Effect": "Allow",
                "Action": ["sqs:ChangeMessageVisibility"],
                "Resource": f"arn:aws:sqs:{region}:{account}:{prefix}-pipe-*.fifo",
            },
            {
                # Start + the concurrency ceiling's ListExecutions. No Stop, no
                # SendTask*, no GetExecutionHistory — those are node concerns.
                "Sid": "StartPipelineExecutions",
                "Effect": "Allow",
                "Action": [
                    "states:StartExecution",
                    "states:ListExecutions",
                    "states:DescribeExecution",
                ],
                "Resource": [
                    f"arn:aws:states:{region}:{account}:stateMachine:{prefix}-pipeline-*",
                    f"arn:aws:states:{region}:{account}:execution:{prefix}-pipeline-*:*",
                ],
            },
            {
                # Execution stamp (EXEC#) — if_not_exists writes, plus the GetItem
                # the hop guard uses to read the causing execution's trigger_depth.
                "Sid": "StampExecutionRow",
                "Effect": "Allow",
                "Action": ["dynamodb:GetItem", "dynamodb:UpdateItem"],
                "Resource": table_arn(executions_table),
            },
            {
                # Run-group gate (RUNGROUP#) lives in the pipelines table.
                "Sid": "RunGroupGate",
                "Effect": "Allow",
                "Action": ["dynamodb:GetItem", "dynamodb:UpdateItem"],
                "Resource": table_arn(pipelines_table),
            },
            {
                # Compound-trigger observations / leases (story A1-5) and the
                # single-flight gate rows, in the TRIGGER partitions of this
                # tenant's pipelines only (pipeline): never another
                # tenant's rows, and never a #STATE partition a node writes.
                # Plus the tenant's own partition, exactly (no wildcard): the
                # start-admission ledger lives there (``PK=TENANT#{t}``,
                # ``SK=CONC#{pipeline}``, trigger ``_concurrency_key``). Without
                # it every start is refused with AccessDenied on the GetItem.
                "Sid": "TriggerState",
                "Effect": "Allow",
                "Action": [
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:Query",
                ],
                "Resource": [table_arn(trigger_state_table)],
                "Condition": {
                    "ForAllValues:StringLike": {
                        "dynamodb:LeadingKeys": [
                            f"TENANT#{tenant_id}#PIPE#*#TRIG",
                            f"TENANT#{tenant_id}",
                        ]
                    }
                },
            },
            {
                "Sid": "KMSForPipelineData",
                "Effect": "Allow",
                "Action": ["kms:Decrypt", "kms:GenerateDataKey", "kms:DescribeKey"],
                "Resource": "*",
            },
            {
                # Condition evaluation reads asset state over the platform API
                # (SigV4). GET only is enforced by the routes; IAM scopes the API.
                "Sid": "ReadAssetState",
                "Effect": "Allow",
                "Action": ["execute-api:Invoke"],
                "Resource": f"arn:aws:execute-api:{region}:{account}:*/*/GET/*",
            },
            {
                "Sid": "TriggerMetrics",
                "Effect": "Allow",
                "Action": ["cloudwatch:PutMetricData"],
                "Resource": "*",
                "Condition": {"StringEquals": {"cloudwatch:namespace": NODE_METRICS_NAMESPACE}},
            },
        ]
        if event_bus_name:
            statements.append(
                {
                    # TriggerRejected: a refused start is announced so a webhook
                    # delivery (or any caller holding an execution name) learns it.
                    "Sid": "PublishTriggerOutcomes",
                    "Effect": "Allow",
                    "Action": ["events:PutEvents"],
                    "Resource": f"arn:aws:events:{region}:{account}:event-bus/{event_bus_name}",
                }
            )
            # The same right on the EventsV2 bus of the same name (any generated
            # suffix): the trigger publishes there when EVENT_BUS_ARN is set. A
            # runtime role, so the CDK grant mirror never sees it.
            statements.append(
                {
                    "Sid": "PublishTriggerOutcomesV2",
                    "Effect": "Allow",
                    "Action": ["events:PutEvents"],
                    "Resource": (
                        f"arn:aws:events:{region}:{account}:event-busv2/{event_bus_name}/*"
                    ),
                }
            )
        # Execution-prefix S3 writes: reuse the tenant-scoped data statements so the
        # trigger can write under executions/{tenant}/ and read the trigger artifact
        # prefixes, and nothing else.
        statements.extend(self._build_s3_data_statements(tenant_id))
        # network.private_deployment: the trigger function is created in the VPC too.
        statements.extend(vpc_access_statements())
        return {"Version": "2012-10-17", "Statement": statements}

    # Node-type prefix that marks a face-recognition node is
    # ``shared_utilities.identity_features.FACE_NODE_PREFIX`` — see
    # :func:`pipeline_needs_rekognition`.

    def _build_rekognition_statements(
        self, node_types: Collection[str] | None, tenant_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Rekognition statements for a pipeline that contains face nodes.

        Returns ``[]`` when the pipeline has no face node, or when the caller did
        not say what the pipeline contains. Withholding on "unknown" is the point:
        a caller that cannot name the pipeline's nodes has not established that it
        needs face APIs, and defaulting to granting them would make the gate
        decorative.

        The role is per pipeline, so this is a real absence of permission rather
        than an unexercised code path.

        **The resource scoping is what carries the isolation, not the gate.**
        Two statements, because the two groups have genuinely different scopes;
        the action lists themselves live in
        :mod:`shared_utilities.identity_features` because the permissions boundary
        (CDK, ``infra/stacks/pipelines_service_stack``) must declare exactly the
        same union — a ceiling missing an action silently caps this grant and the
        resulting AccessDenied points at neither file.

        1. ``DetectFaces`` / ``RecognizeCelebrities`` take **no collection
           resource** — there is nothing to scope them to, and inventing an ARN
           would produce a policy that denies everything.
        2. The transient-collection lifecycle is scoped to
           ``collection/{prefix}-{env}-transient-*``. This is where ``IndexFaces``
           lives, and it must never reach a tenant collection: a transient
           collection is created and destroyed inside one execution, so vectors
           written there are not persistent biometrics.

        **No pipeline role touches a TENANT collection at all**. There used to be a third statement — ``SearchFacesByImage`` on
        ``collection/{prefix}-{env}-t-*`` — with a promise that a per-call session
        policy would narrow it to the caller's own tenant. That narrowing was never
        built, so the grant reached every tenant's collection. ``face-suggest`` 1.1.0
        asks the Entity Service instead (``POST /entities/identify``), which owns the
        tenant's indexes and searches them under its own role, keyed on the caller's
        tenant. Tenant isolation is now a property of that service's registry read.
        Persistent biometric writes were already reachable only through the Entity
        Service's face-attach route, and erasure only through the erasure worker's;
        the read now follows the same rule. The ``t-`` infix still matters: it is what
        keeps the transient pattern below from matching a tenant collection.

        3. Entities-owned transient collections (person-faces) are scoped to the
           pipeline's OWN tenant: ``…-ft-hour-{tenant_hash8}-*`` and
           ``…-ft-run-{tenant_hash8}-*``. The entities domain creates, registers and
           deletes them; a node only indexes into and searches them, so a pipeline of
           tenant A cannot reach tenant B's hour collection. Added only when the
           tenant is known.
        """
        if not pipeline_needs_rekognition(node_types):
            return []

        collection_arn = f"arn:aws:rekognition:{self._region}:{self._account_id}:collection"
        deployment = f"{self._resource_prefix}-{self._environment}"
        return [
            {
                "Sid": "RekognitionDetection",
                "Effect": "Allow",
                "Action": list(REKOGNITION_DETECTION_ACTIONS),
                "Resource": "*",
            },
            {
                "Sid": "RekognitionTransientCollections",
                "Effect": "Allow",
                "Action": list(REKOGNITION_TRANSIENT_COLLECTION_ACTIONS),
                "Resource": f"{collection_arn}/{deployment}-transient-*",
            },
            *self._build_scoped_transient_statements(tenant_id),
        ]

    def _build_scoped_transient_statements(self, tenant_id: str | None) -> list[dict[str, Any]]:
        """The tenant-scoped statement on entities-owned transient collections.

        Index and search only: the entities domain owns create and delete. ``[]`` when
        the tenant is unknown, so no statement can name every tenant's collections.
        """
        if not tenant_id or not tenant_id.strip():
            return []
        collection_arn = f"arn:aws:rekognition:{self._region}:{self._account_id}:collection"
        deployment = f"{self._resource_prefix}-{self._environment}"
        hashed = tenant_hash8(tenant_id)
        return [
            {
                "Sid": "RekognitionTenantTransientCollections",
                "Effect": "Allow",
                "Action": [
                    "rekognition:DescribeCollection",
                    "rekognition:IndexFaces",
                    "rekognition:SearchFaces",
                    "rekognition:SearchFacesByImage",
                ],
                "Resource": [
                    f"{collection_arn}/{deployment}-{TRANSIENT_HOUR_INFIX}{hashed}-*",
                    f"{collection_arn}/{deployment}-{TRANSIENT_RUN_INFIX}{hashed}-*",
                ],
            }
        ]

    def _build_web_search_statements(
        self, node_types: Collection[str] | None
    ) -> list[dict[str, Any]]:
        """AgentCore Web Search statement for a pipeline that classifies entities on the web.

        Returns ``[]`` unless the pipeline contains a node type in
        ``WEB_SEARCH_NODE_TYPES`` (exact match); ``None`` (unknown) withholds, as
        :meth:`_build_rekognition_statements` does. One action on one ARN: the
        AWS-managed ``tool/web-search.v1`` in this provisioner's Region. The
        names live in :mod:`shared_utilities.web_search_features` because the
        permissions boundary (``AllowAgentCoreWebSearch`` in
        ``infra/stacks/pipelines_service_stack``) must permit exactly this grant.
        """
        if not pipeline_needs_web_search(node_types):
            return []
        return [
            {
                "Sid": "AgentCoreWebSearch",
                "Effect": "Allow",
                "Action": list(WEB_SEARCH_ACTIONS),
                "Resource": web_search_tool_arn(self._region),
            }
        ]

    def _build_s3_data_statements(self, tenant_id: str | None) -> list[dict[str, Any]]:
        """Build the S3 statements for the per-pipeline inline policy.

        The rule (``infra/constants/_services/platform_buckets.py``): a wildcard S3
        grant excludes every platform bucket, and whatever the role needs inside one it
        gets from a statement that names the bucket and the key prefix. Tenant
        isolation in the platform buckets is enforced HERE, at the identity layer: the
        bucket policies only confine principals carrying a ``TenantId`` principal tag,
        and per-pipeline roles are untagged Lambda/SFN principals.

        * ``S3DataAccessGeneral`` — connector and customer buckets, whose names are
          unknown at deploy time and whose media sits at arbitrary keys. Every bucket
          except the platform's own (``NotResource`` = the platform bucket patterns).
        * ``RuntimeDataTenantObjects`` / ``RuntimeDataSystemRead`` /
          ``RuntimeDataCompletionBuffer`` / ``RuntimeDataTenantList`` — the working
          bucket: this tenant's ``executions/``, ``tenants/`` and ``audio-models/``
          read-write, the node and trigger package prefixes read only, the
          completion buffer read and delete, and listing under the same prefixes.
        * ``DerivedTenantObjects`` / ``DerivedTenantList`` — managed derived media
          under this tenant's ``tenant/`` (representations) and ``tenants/`` (face
          crops) prefixes.
        * ``UploadsTenantRead`` / ``UploadsTenantList`` — originals the managed intake
          connector registered from the uploads bucket (``shared/{t}/``,
          ``user/{t}/``). Read only: a pipeline never writes intake.

        Fails closed: a missing tenant or a missing bucket name or pattern list raises
        :class:`PipelineRoleScopeError` rather than falling back to a wildcard.
        """
        template = self._platform_bucket_template
        missing = [
            name
            for name, value in (
                ("tenant_id", tenant_id),
                ("runtime_data_bucket", self._runtime_data_bucket),
                ("derived_bucket", self._derived_bucket),
                (PLATFORM_BUCKET_TEMPLATE_ENV, platform_bucket_template_is_valid(template)),
            )
            if not value
        ]
        if missing:
            raise PipelineRoleScopeError(
                DEPLOY_003,
                "Cannot scope the pipeline role's S3 access without "
                f"{', '.join(missing)}. Refusing to grant a wildcard instead; check the "
                "deploy worker's RUNTIME_DATA_BUCKET, DERIVED_BUCKET and "
                f"{PLATFORM_BUCKET_TEMPLATE_ENV} environment.",
            )
        patterns = {name: template.replace("{name}", name) for name in PIPELINE_BUCKETS}
        every_platform_bucket = template.replace("{name}", "*")
        # The buckets named below must be among the excluded ones. If one is not, the
        # patterns are not this deployment's, and the general grant would reach the
        # platform buckets it was meant to exclude.
        from fnmatch import fnmatchcase  # noqa: PLC0415

        unmatched = [
            bucket
            for bucket, name in (
                (self._runtime_data_bucket, "runtime-data"),
                (self._derived_bucket, "derived"),
            )
            if not fnmatchcase(f"arn:aws:s3:::{bucket}", patterns[name])
        ]
        if unmatched:
            raise PipelineRoleScopeError(
                DEPLOY_003,
                f"the platform bucket patterns do not cover {', '.join(unmatched)}; refusing "
                "to build a general S3 grant that could reach a platform bucket.",
            )
        # "s3:HeadObject" is not an IAM action (GetObject authorizes HEAD), so none of
        # these lists carries it.
        object_actions = [
            "s3:GetObject",
            "s3:PutObject",
            # Managed-file lifecycle (story B-8): publish tags the copy
            # `medialake:pending`, registration clears it. Tagging on CopyObject
            # needs PutObjectTagging; the clear reads, then rewrites or deletes.
            "s3:GetObjectTagging",
            "s3:PutObjectTagging",
            "s3:DeleteObjectTagging",
            # S3 GetPart: read the arrived parts of an upload still in progress.
            # Source Media Info probes a `receiving` asset from its first
            # part (S3 connector partIngest). Harmless where unused.
            "s3:GetIncompleteUpload",
            # streaming-transcode lists an in-progress upload's parts (sizes, ETags) to
            # place each part in the object and verify the completed one.
            "s3:ListMultipartUploadParts",
        ]
        # No GetObjectTagging: only the derived copy's pending tag is ever read
        # (medialake_node_core.s3_helpers.clear_pending_tag).
        read_actions = [
            "s3:GetObject",
            "s3:GetIncompleteUpload",
            "s3:ListMultipartUploadParts",
        ]

        # Each bucket by its pattern (this account's name, any region): shorter than the
        # full name, and the role's inline policies share 10,240 characters.
        data_bucket_arn = patterns["runtime-data"]
        derived_arn = patterns["derived"]
        uploads_arn = patterns["uploads"]
        # Read-write, per bucket. Every tenant prefix is THIS tenant's subtree: the run
        # artifacts and face crops under tenants/{t}/ are biometric, so a cross-tenant
        # read there would be a biometric leak rather than a metadata one.
        read_write = {
            data_bucket_arn: [
                f"{EXECUTIONS_PREFIX}{tenant_id}/*",
                f"{TENANTS_PREFIX}{tenant_id}/*",
                # Async model I/O (staged requests, results), keyed by model, not tenant.
                f"{AUDIO_MODELS_PREFIX}*",
            ],
            # Derived media: representations under tenant/{t}/, face crops under tenants/{t}/.
            derived_arn: [
                f"{DERIVED_TENANT_PREFIX}{tenant_id}/*",
                f"{TENANTS_PREFIX}{tenant_id}/*",
            ],
        }
        # Read only. The node and trigger packages are deployable code: a node that could
        # put there could replace the handler other pipelines deploy from. The uploads
        # originals are the managed intake connector's: a pipeline reads, never writes.
        read_only = {
            data_bucket_arn: [f"{PIPELINE_NODES_PREFIX}*", f"{PIPELINE_TRIGGER_PREFIX}*"],
            uploads_arn: [f"{prefix}{tenant_id}/*" for prefix in UPLOADS_ASSET_PREFIXES],
        }
        buffer_prefix = f"{COMPLETION_BUFFER_PREFIX}{tenant_id}/*"
        list_prefixes = list(
            dict.fromkeys(
                [
                    *(p for prefixes in read_write.values() for p in prefixes),
                    *(p for prefixes in read_only.values() for p in prefixes),
                    buffer_prefix,
                ]
            )
        )
        return [
            {
                # Media/data access for node handlers on every bucket that is NOT the
                # platform's own: connector and customer buckets hold user media at
                # arbitrary keys, so the grant cannot be path-scoped. ListBucket is
                # required by node handlers that probe for object existence — a
                # GetObject on a missing key returns 403 (not 404) without it.
                "Sid": "S3DataAccessGeneral",
                "Effect": "Allow",
                "Action": [*object_actions, "s3:ListBucket"],
                "NotResource": [every_platform_bucket, PLATFORM_BOOTSTRAP_ARN_PATTERN],
            },
            {
                "Sid": "PlatformTenantObjects",
                "Effect": "Allow",
                "Action": object_actions,
                "Resource": [f"{b}/{p}" for b, prefixes in read_write.items() for p in prefixes],
            },
            {
                "Sid": "PlatformReadOnly",
                "Effect": "Allow",
                "Action": read_actions,
                "Resource": [f"{b}/{p}" for b, prefixes in read_only.items() for p in prefixes],
            },
            {
                # Early-arrival completion buffer (async_wait). The
                # router buffers a terminal event that lands before the wait
                # node registers its task token (its own retry window is only
                # ~14s); the wait node reads the buffered event at registration
                # and deletes it once processed. Without this grant the check
                # dies on AccessDenied and logs "will rely on router" — but the
                # router has already given up, so the execution parks on a job
                # that is ALREADY FINISHED until the state's multi-hour timeout.
                # Read+delete only — the router writes the buffer, the wait node
                # never does.
                "Sid": "RuntimeDataCompletionBuffer",
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:DeleteObject"],
                "Resource": f"{data_bucket_arn}/{buffer_prefix}",
            },
            {
                # Listing only under the same prefixes (s3:prefix is the only valid way
                # to scope s3:ListBucket). One statement for the three buckets: a prefix
                # of one bucket listed in another finds nothing, and it saves the room
                # the role's 10,240-character inline budget does not have. The buffer
                # prefix is included so a GetObject on an absent buffer file returns
                # NoSuchKey (the no-early-arrival case the wait node handles) instead of
                # AccessDenied (the warning path).
                "Sid": "PlatformTenantList",
                "Effect": "Allow",
                "Action": ["s3:ListBucket"],
                "Resource": [data_bucket_arn, derived_arn, uploads_arn],
                "Condition": {"StringLike": {"s3:prefix": list_prefixes}},
            },
        ]

    def _build_state_statements(self, state: StateGrant | None) -> list[dict[str, Any]]:
        """Pipeline-state statements for a pipeline that declares ``settings.state``.

        - ``PipelineStateReadWrite``: the pipeline's own state shards, one EXACT
          ``LeadingKeys`` value per shard (``StringEquals``, no wildcard).
        - ``PipelineTriggerStateRead``: a read of its own trigger partition; trigger
          rows stay writable only by the trigger worker, an IAM fact rather than a
          middleware convention.
        - ``PipelineStateOverflow`` / ``PipelineStateOverflowList``: its own
          ``pipeline-state/{t}/{p}/`` prefix of the runtime-data bucket; the list
          grant makes a missing overflow object a ``NoSuchKey``, not a 403.

        No ``Scan``: a ``ForAllValues`` condition is true for a request that carries
        no key values at all, so a Scan under this statement would read the whole
        table. No batch, PartiQL or transaction actions (``ConditionCheckItem``
        works only inside ``TransactWriteItems``) for the same reason.
        """
        if state is None:
            return []
        from domain.state_keys import overflow_prefix, state_pks, trigger_pk  # noqa: PLC0415

        table = (
            f"arn:aws:dynamodb:{self._region}:{self._account_id}:table/"
            f"{self._resource_prefix}-{self._environment}-pipeline-trigger-state"
        )
        statements: list[dict[str, Any]] = [
            {
                "Sid": "PipelineStateReadWrite",
                "Effect": "Allow",
                "Action": [
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:DeleteItem",
                    "dynamodb:Query",
                ],
                "Resource": table,
                "Condition": {
                    "ForAllValues:StringEquals": {
                        "dynamodb:LeadingKeys": state_pks(
                            state.tenant_id, state.pipeline_id, state.partitions
                        )
                    }
                },
            },
            {
                "Sid": "PipelineTriggerStateRead",
                "Effect": "Allow",
                "Action": ["dynamodb:GetItem", "dynamodb:Query"],
                "Resource": table,
                "Condition": {
                    "ForAllValues:StringEquals": {
                        "dynamodb:LeadingKeys": [trigger_pk(state.tenant_id, state.pipeline_id)]
                    }
                },
            },
        ]
        if self._runtime_data_bucket:
            prefix = overflow_prefix(state.tenant_id, state.pipeline_id)
            statements += [
                {
                    "Sid": "PipelineStateOverflow",
                    "Effect": "Allow",
                    "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
                    "Resource": f"arn:aws:s3:::{self._runtime_data_bucket}/{prefix}*",
                },
                {
                    "Sid": "PipelineStateOverflowList",
                    "Effect": "Allow",
                    "Action": ["s3:ListBucket"],
                    "Resource": f"arn:aws:s3:::{self._runtime_data_bucket}",
                    "Condition": {"StringLike": {"s3:prefix": [f"{prefix}*"]}},
                },
            ]
        return statements

    def _replay_pointer_statements(self, tenant_id: str | None) -> list[dict[str, Any]]:
        """Step reuse: read and advance this tenant's replay pointers.

        Pointers live in the executions table under
        ``PK = TENANT#{tenant}#ENV#{env}#ASSET#{asset}`` (asset-centric, so a pipeline
        reuses another pipeline's identical step). The grant is GetItem + UpdateItem
        on exactly those partitions: the node can neither read other tenants'
        pointers nor touch the table's execution rows. No tenant, no grant — the
        middleware then fails open and executes.
        """
        if not tenant_id:
            return []
        table = f"{self._resource_prefix}-{self._environment}-pipeline-executions"
        return [
            {
                "Sid": "StepReplayPointers",
                "Effect": "Allow",
                "Action": ["dynamodb:GetItem", "dynamodb:UpdateItem"],
                "Resource": f"arn:aws:dynamodb:{self._region}:{self._account_id}:table/{table}",
                "Condition": {
                    "ForAllValues:StringLike": {
                        "dynamodb:LeadingKeys": [
                            f"TENANT#{tenant_id}#ENV#{self._environment}#ASSET#*"
                        ]
                    }
                },
            }
        ]

    def _apply_pipeline_role_policies(
        self,
        role_name: str,
        tenant_id: str | None = None,
        *,
        node_types: Collection[str] | None = None,
        state: StateGrant | None,
    ) -> None:
        """Attach the basic-execution managed policy + inline execution policy.

        Idempotent: ``attach_role_policy`` no-ops when already attached and
        ``put_role_policy`` overwrites, so this is safe to call on both initial
        creation and redeploy (so permission changes reach existing roles).

        When ``tenant_id`` and the provisioner's ``runtime_data_bucket`` are
        both set, S3 access to the runtime-data bucket is confined to the
        tenant's ``executions/`` path (see :meth:`_build_s3_data_statements`).

        ``node_types`` gates the capability statements a pipeline does not need.
        The role is PER PIPELINE (its name carries the pipeline id), so an ingest
        pipeline with no face nodes genuinely does not hold Rekognition — this is
        not a code path that could be defeated, it is an absent grant.

        ``state`` gates the pipeline-state statements the same way
        (:meth:`_build_state_statements`).
        """
        self._iam.attach_role_policy(
            RoleName=role_name,
            PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
        )

        # Inline policy for SQS, SFN, Lambda, S3, KMS, API, and EventBridge access
        pipeline_policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "SQSAccess",
                    "Effect": "Allow",
                    "Action": [
                        "sqs:ReceiveMessage",
                        "sqs:DeleteMessage",
                        "sqs:GetQueueAttributes",
                        "sqs:SendMessage",
                        # invoke-pipeline needs this to address the CHILD pipeline's trigger
                        # queue once it knows the name.
                        "sqs:GetQueueUrl",
                    ],
                    "Resource": f"arn:aws:sqs:{self._region}:{self._account_id}:{self._resource_prefix}-{self._environment}-pipe-*",
                },
                {
                    "Sid": "SFNAccess",
                    "Effect": "Allow",
                    "Action": [
                        "states:StartExecution",
                        "states:StartSyncExecution",
                        "states:StopExecution",
                        "states:ListExecutions",
                        "states:DescribeExecution",
                        "states:DescribeStateMachine",
                        "states:SendTaskSuccess",
                        "states:SendTaskFailure",
                        "states:SendTaskHeartbeat",
                        # `pipeline-usage-tracking` reads its OWN execution to price the
                        # run per state (m2cv6's StateUsageTracking). Scoped by the
                        # execution ARNs below, so a pipeline can read its own history and
                        # nothing else — a pipeline-* execution is already within this
                        # role's blast radius via DescribeExecution.
                        "states:GetExecutionHistory",
                    ],
                    "Resource": [
                        f"arn:aws:states:{self._region}:{self._account_id}:stateMachine:{self._resource_prefix}-{self._environment}-pipeline-*",
                        f"arn:aws:states:{self._region}:{self._account_id}:execution:{self._resource_prefix}-{self._environment}-pipeline-*:*",
                    ],
                },
                {
                    "Sid": "InvokeNodeLambdas",
                    "Effect": "Allow",
                    "Action": ["lambda:InvokeFunction"],
                    "Resource": f"arn:aws:lambda:{self._region}:{self._account_id}:function:{self._resource_prefix}-{self._environment}-pipe-*",
                },
                {
                    # `pipeline-usage-tracking` resolves each invoked function's memory and
                    # ARCHITECTURE, which is what decides the price (arm64 is ~20% cheaper
                    # per GB-second than x86_64). Read-only and scoped to the same pipe-*
                    # namespace this role may already invoke, so it grants no reach the
                    # role did not have — it only lets it describe what it can already run.
                    "Sid": "ReadNodeLambdaConfig",
                    "Effect": "Allow",
                    "Action": ["lambda:GetFunctionConfiguration"],
                    "Resource": f"arn:aws:lambda:{self._region}:{self._account_id}:function:{self._resource_prefix}-{self._environment}-pipe-*",
                },
                {
                    # ecs_fargate nodes compile to a .waitForTaskToken invoke of
                    # the SHARED CDK-owned dispatcher, which is named outside
                    # the pipe-* runtime namespace on purpose (the cleanup
                    # backstop tears that namespace down by prefix). Both the
                    # unqualified and version-qualified forms, matching
                    # InvokeNodeLambdas' behavior for pinned ARNs.
                    "Sid": "InvokeEcsDispatcher",
                    "Effect": "Allow",
                    "Action": ["lambda:InvokeFunction"],
                    "Resource": [
                        f"arn:aws:lambda:{self._region}:{self._account_id}:function:{self._resource_prefix}-{self._environment}-pipeline-ecs-dispatcher",
                        f"arn:aws:lambda:{self._region}:{self._account_id}:function:{self._resource_prefix}-{self._environment}-pipeline-ecs-dispatcher:*",
                    ],
                },
                {
                    # Step Functions execution logging. This role is the state
                    # machine's execution role, and SFN delivers history to
                    # CloudWatch through the Logs *delivery* API on behalf of
                    # the role. Every one of these actions is documented by AWS
                    # as not supporting resource-level permissions, so "*" is
                    # not laziness here — a resource-scoped version of this
                    # statement is rejected and logging silently never starts.
                    # Kept in its own statement so the "*" cannot drift onto
                    # anything scopable.
                    "Sid": "StateMachineLogDelivery",
                    "Effect": "Allow",
                    "Action": [
                        "logs:CreateLogDelivery",
                        "logs:GetLogDelivery",
                        "logs:UpdateLogDelivery",
                        "logs:DeleteLogDelivery",
                        "logs:ListLogDeliveries",
                        "logs:PutResourcePolicy",
                        "logs:DescribeResourcePolicies",
                        "logs:DescribeLogGroups",
                    ],
                    "Resource": "*",
                },
                {
                    # agentcore (agent-task) nodes invoke the AgentCore workflow
                    # runtime data-plane to dispatch the agent. Runtime ARNs are
                    # not known at deploy time (created by AgentsServiceStack),
                    # so scope to the account's agentcore runtimes.
                    "Sid": "InvokeAgentCoreRuntime",
                    "Effect": "Allow",
                    "Action": ["bedrock-agentcore:InvokeAgentRuntime"],
                    # InvokeAgentRuntime authorizes on the runtime ARN AND its
                    # qualifier/endpoint sub-resource (runtime/{id}/*), so grant
                    # both forms; runtime ARNs are created by AgentsServiceStack
                    # and not known at deploy time.
                    "Resource": [
                        f"arn:aws:bedrock-agentcore:{self._region}:{self._account_id}:runtime/*",
                        f"arn:aws:bedrock-agentcore:{self._region}:{self._account_id}:runtime/*/*",
                    ],
                },
                # S3 statements — tenant-scoped for the runtime-data bucket
                # when tenant context is available (see
                # _build_s3_data_statements).
                *self._build_s3_data_statements(tenant_id),
                {
                    # MediaConvert nodes call CreateJob with a Role= the MediaConvert
                    # execution role, which requires iam:PassRole on it. Scoped to
                    # that role (or MediaConvert roles when it is not configured)
                    # + the mediaconvert service.
                    "Sid": "PassMediaConvertRole",
                    "Effect": "Allow",
                    "Action": ["iam:PassRole"],
                    "Resource": self._mediaconvert_execution_role_arn
                    or f"arn:aws:iam::{self._account_id}:role/*MediaConvert*",
                    "Condition": {
                        "StringEquals": {"iam:PassedToService": "mediaconvert.amazonaws.com"}
                    },
                },
                {
                    # MediaConvert submit node: CreateJob fires the transcode;
                    # Get/List/DescribeEndpoints support status polling + the
                    # account-specific endpoint discovery. Job ARNs are not known
                    # ahead of time and DescribeEndpoints requires "*".
                    "Sid": "MediaConvertJobs",
                    "Effect": "Allow",
                    "Action": [
                        "mediaconvert:CreateJob",
                        "mediaconvert:GetJob",
                        "mediaconvert:ListJobs",
                        "mediaconvert:CancelJob",
                        "mediaconvert:TagResource",
                        "mediaconvert:UntagResource",
                        "mediaconvert:ListTagsForResource",
                        "mediaconvert:DescribeEndpoints",
                        "mediaconvert:GetQueue",
                        "mediaconvert:ListQueues",
                    ],
                    "Resource": "*",
                },
                {
                    # smart-crop-analyze reads the region-of-interest track from the
                    # Elemental Inference feed MediaConvert creates for its analysis job
                    # (GetFeed for the data endpoint, GetMetadata for the centres). Read
                    # only: the feed is created, fed and deleted by MediaConvert under its
                    # own execution role. Feed ARNs exist only while a job runs.
                    "Sid": "ElementalInferenceFeedRead",
                    "Effect": "Allow",
                    "Action": ["elemental-inference:GetFeed", "elemental-inference:GetMetadata"],
                    "Resource": f"arn:aws:elemental-inference:{self._region}:{self._account_id}:feed/*",
                },
                *self._replay_pointer_statements(tenant_id),
                {
                    # Async-wait nodes (e.g. wait-for-async-job) register a
                    # pending_jobs record holding the SFN task token so the
                    # completion router can resume the paused execution. The node
                    # writes/updates/deletes its own record and queries the GSI.
                    "Sid": "PendingJobsTable",
                    "Effect": "Allow",
                    "Action": [
                        "dynamodb:PutItem",
                        "dynamodb:GetItem",
                        "dynamodb:UpdateItem",
                        "dynamodb:DeleteItem",
                        "dynamodb:Query",
                    ],
                    "Resource": [
                        f"arn:aws:dynamodb:{self._region}:{self._account_id}:table/{self._resource_prefix}-{self._environment}-pending-jobs",
                        f"arn:aws:dynamodb:{self._region}:{self._account_id}:table/{self._resource_prefix}-{self._environment}-pending-jobs/index/*",
                    ],
                },
                {
                    "Sid": "KMSForPipelineData",
                    "Effect": "Allow",
                    "Action": [
                        "kms:Decrypt",
                        "kms:GenerateDataKey",
                        "kms:DescribeKey",
                    ],
                    "Resource": "*",
                },
                {
                    "Sid": "InvokeServiceApis",
                    "Effect": "Allow",
                    "Action": ["execute-api:Invoke"],
                    "Resource": f"arn:aws:execute-api:{self._region}:{self._account_id}:*",
                },
                {
                    # Nodes publish domain events via publish_event(), which
                    # always targets this deployment's bus (EVENT_BUS_NAME).
                    # Scoped to the deployment's own buses so a pipeline in one
                    # deployment cannot inject events into another deployment's
                    # bus when several share an AWS account.
                    "Sid": "EventBridgePublish",
                    "Effect": "Allow",
                    "Action": ["events:PutEvents"],
                    "Resource": [
                        f"arn:aws:events:{self._region}:{self._account_id}:event-bus/"
                        f"{self._resource_prefix}-{self._environment}-*",
                        # The EventsV2 bus of the same name (any generated suffix):
                        # nodes publish there when EVENT_BUS_ARN is set, and so does
                        # a state machine's StepFailureHandled step. The permissions
                        # boundary allows the same ARN.
                        f"arn:aws:events:{self._region}:{self._account_id}:event-busv2/"
                        f"{self._resource_prefix}-{self._environment}-*",
                    ],
                },
                {
                    # External Step Functions node (external-sfn-step):
                    # the node assumes the admin-created invocation role before
                    # StartExecution on a customer-owned state machine. Scoped to
                    # this deployment's ext-sfn-invoker* roles; the permissions
                    # boundary (pipelines_service_stack) allows the same ARN.
                    "Sid": "AssumeExternalSfnInvoker",
                    "Effect": "Allow",
                    "Action": ["sts:AssumeRole"],
                    "Resource": (
                        f"arn:aws:iam::{self._account_id}:role/"
                        f"{self._resource_prefix}-{self._environment}-ext-sfn-invoker*"
                    ),
                },
                {
                    # Node execution metrics (NodeExecutionDuration /
                    # NodeExecutionCount). Only container-tier nodes actually
                    # need this: on Lambda the middleware writes EMF to stdout
                    # and the platform extracts the metrics with no API call and
                    # no permission. Under the ECS awslogs driver that same EMF
                    # line is just a log line, so the middleware falls back to
                    # cloudwatch:PutMetricData — and this role is the ECS task
                    # role. Granted unconditionally rather than only for
                    # ecs_fargate pipelines because it is namespace-scoped and
                    # harmless to a Lambda-only pipeline, and because a node can
                    # move between tiers on a version bump without the role
                    # being recomputed.
                    #
                    # PutMetricData accepts no resource ARN; the namespace
                    # condition is the only scope IAM offers, and it must match
                    # the middleware's POWERTOOLS_METRICS_NAMESPACE default. The
                    # permissions boundary allows the identical statement — both
                    # are required, since the boundary caps this one.
                    "Sid": "PublishNodeMetrics",
                    "Effect": "Allow",
                    "Action": ["cloudwatch:PutMetricData"],
                    "Resource": "*",
                    "Condition": {"StringEquals": {"cloudwatch:namespace": NODE_METRICS_NAMESPACE}},
                },
                # Rekognition — attached ONLY when the pipeline contains a face
                # node. See _build_rekognition_statements.
                *self._build_rekognition_statements(node_types, tenant_id),
                # Pipeline state — attached ONLY when the pipeline declares
                # settings.state. See _build_state_statements.
                *self._build_state_statements(state),
                # AgentCore Web Search — attached ONLY for the web search node types.
                *self._build_web_search_statements(node_types),
                # network.private_deployment: the pipeline's functions are created in the VPC
                # (_create_function_when_role_assumable), so the role makes their
                # network interfaces. Nothing while the API is public.
                *vpc_access_statements(),
            ],
        }
        self._iam.put_role_policy(
            RoleName=role_name,
            PolicyName="PipelineExecutionPolicy",
            PolicyDocument=json.dumps(pipeline_policy),
        )

    def build_pipeline_execution_policy(
        self,
        tenant_id: str | None,
        *,
        node_types: Collection[str] | None,
        state: StateGrant | None,
    ) -> dict[str, Any]:
        """The inline ``PipelineExecutionPolicy`` document, without writing it.

        Exists so the policy can be measured: IAM caps a role's aggregate inline
        policy size at 10,240 characters (whitespace excluded), and the state
        statements with 16 partitions add about 1,700.
        """
        captured: dict[str, Any] = {}

        class _Capture:
            def attach_role_policy(self, **_kwargs: Any) -> None:
                return None

            def put_role_policy(self, *, PolicyDocument: str, **_kwargs: Any) -> None:  # noqa: N803
                captured["policy"] = json.loads(PolicyDocument)

        real = self._iam
        self._iam = _Capture()
        try:
            self._apply_pipeline_role_policies(
                "measure", tenant_id=tenant_id, node_types=node_types, state=state
            )
        finally:
            self._iam = real
        return captured["policy"]

    def create_trigger_resources(
        self,
        pipeline_id: str,
        triggers: list[TriggerConfig],
        event_bus_name: str,
        sfn_arn: str,  # noqa: ARG002 — kept for API compatibility
        *,
        trigger_lambda_code_bucket: str = "",
        trigger_lambda_code_key: str = "",
        trigger_lambda_role_arn: str = "",
        trigger_lambda_layer_arns: list[str] | None = None,
        trigger_lambda_env: dict[str, str] | None = None,
        max_concurrent_executions: int = 40,
        enabled: bool = True,
        tenant_id: str = "",
        replay_from: Any = None,
    ) -> TriggerResources:
        """Create SQS queues, trigger routes, trigger Lambda, and event source mapping.

        Returns a TriggerResources with all created resource ARNs.

        Args:
            enabled: Controls the initial/aligned ESM state. Pass ``False`` to
                     create (or align an existing) ESM in disabled/buffering mode,
                     e.g. when redeploying a user-disabled pipeline. A Scheduler
                     schedule is created disabled too.
            tenant_id: Owning tenant, carried in a schedule fire's detail.
            replay_from: Deploy start time. A subscriber that has to be replaced
                     starts here, so the delete/create gap loses no events.
        """
        result = TriggerResources()

        if not triggers:
            return result

        # Create DLQ first. It is tagged with the main queue's name as its replay
        # target even though that queue does not exist yet — the name is
        # deterministic, so there is nothing to wait for.
        dlq_name = self._pipeline_dlq_name(pipeline_id)
        queue_name = self._pipeline_queue_name(pipeline_id)
        dlq_url, dlq_arn = self._create_sqs_queue(
            dlq_name,
            discovery_tags=queue_tags.dlq_tags(domain="pipelines", replay_target=queue_name),
        )
        result.dlq_arn = dlq_arn

        # Create main queue with DLQ redrive policy
        queue_url, queue_arn = self._create_sqs_queue(
            queue_name,
            redrive_policy={
                "deadLetterTargetArn": dlq_arn,
                # This budget is for BROKEN messages; a burst does not spend it,
                # because back-pressure and single-flight holds re-queue as a new
                # message (the trigger's _requeue_with_backoff and
                # _requeue_single_flight_hold), which resets the receive count. It is
                # 5, not 3, because not every receive is a processing attempt: the
                # Lambda event source mapping also receives messages it never hands
                # to the function (measured on a test deployment: 434 receives against 423
                # invocations in 45 minutes, with no throttle or error), and at 3 held
                # single-flight starts reached the DLQ unprocessed. AWS recommends at
                # least 5 for a Lambda event source.
                "maxReceiveCount": self.TRIGGER_MAX_RECEIVE_COUNT,
            },
            discovery_tags=queue_tags.main_queue_tags(domain="pipelines"),
        )
        result.queue_arn = queue_arn

        # Each route is an EventsV2 subscriber when the environment runs EventsV2
        # (infra.trigger_routes), a Scheduler schedule for a schedule trigger, and a
        # classic rule otherwise.
        routes = self._routes
        use_subscribers = bool(routes is not None and routes.config.subscribers_enabled)
        use_scheduler = bool(routes is not None and routes.config.scheduler_enabled)

        def via_v2(spec: Any) -> bool:
            # A pattern that can match an event only published to the classic bus
            # (connector functions, pipeline nodes, satellites; see
            # shared_utilities.event_routing) keeps a classic rule: the bridge
            # forwards V2 to classic only, so a subscriber would never fire.
            return use_subscribers and not may_match_classic_produced(spec.event_pattern)

        # The ordered stage. On EventsV2 an ordered trigger's route is
        # a FIFO subscriber that delivers straight to this FIFO queue, grouped by the
        # event's EventGroupId. Only a classic route (a Region without EventsV2, or a
        # pattern a classic producer may match) still delivers to the standard queue
        # above, and the trigger Lambda forwards its records here, grouped by the
        # event's event_group_id: a classic rule cannot give an SQS FIFO target a
        # per-event MessageGroupId. The Lambda learns the forward queue (classic only)
        # and the ordered types from its environment, so both are set before it is
        # created.
        environment = dict(trigger_lambda_env or {})
        ordered_types = self.ordered_trigger_types(triggers)
        ordered_classic = any(
            not via_v2(spec)
            for trigger in triggers
            if getattr(trigger, "ordered", False)
            for spec in trigger.rule_specs()
        )
        if ordered_types:
            fifo_queue_name = self._pipeline_fifo_queue_name(pipeline_id)
            _fifo_dlq_url, fifo_dlq_arn = self._create_sqs_queue(
                self._pipeline_fifo_dlq_name(pipeline_id),
                # With a classic route, replay goes to the STANDARD trigger queue: the
                # dead-lettered body is the original EventBridge event and the trigger
                # Lambda forwards it to the FIFO queue again with its event_group_id.
                # With only FIFO subscribers there is no forwarder, so replay goes to
                # the FIFO queue itself (the DLQ inbox sends a MessageGroupId for a
                # .fifo target).
                discovery_tags=queue_tags.dlq_tags(
                    domain="pipelines",
                    replay_target=queue_name if ordered_classic else fifo_queue_name,
                ),
                fifo=True,
            )
            result.fifo_dlq_arn = fifo_dlq_arn
            fifo_queue_url, fifo_queue_arn = self._create_sqs_queue(
                fifo_queue_name,
                redrive_policy={
                    "deadLetterTargetArn": fifo_dlq_arn,
                    # The SQS maximum. The gate HOLDS a group's records (a batch item
                    # failure with a visibility of 2, 5, 10, then 20 s) while the
                    # group's execution runs, and every hold spends one receive of
                    # the head and of each record held behind it: 1,000 receives
                    # are about 5.5 hours of continuous holding, well past the
                    # longest run the TAMS pipelines retry (about 2 hours).
                    "maxReceiveCount": self.ORDERED_MAX_RECEIVE_COUNT,
                },
                discovery_tags=queue_tags.main_queue_tags(domain="pipelines"),
                fifo=True,
            )
            result.fifo_queue_arn = fifo_queue_arn
            if ordered_classic:
                environment[self.ORDERED_QUEUE_URL_ENV] = fifo_queue_url
            environment[self.ORDERED_TYPES_ENV] = json.dumps(
                ordered_types, sort_keys=True, separators=(",", ":")
            )

        # Create trigger Lambda if artifact info is provided
        if trigger_lambda_code_bucket and trigger_lambda_code_key and trigger_lambda_role_arn:
            trigger_fn_name = self._pipeline_trigger_lambda_name(pipeline_id)
            trigger_lambda_arn = self._create_trigger_lambda(
                function_name=trigger_fn_name,
                role_arn=trigger_lambda_role_arn,
                code_bucket=trigger_lambda_code_bucket,
                code_key=trigger_lambda_code_key,
                layer_arns=trigger_lambda_layer_arns or [],
                environment=environment,
                pipeline_id=pipeline_id,
            )
            result.trigger_lambda_arn = trigger_lambda_arn

            # Create SQS event source mapping (main queue → trigger Lambda)
            result.esm_uuid = self._create_event_source_mapping(
                function_name=trigger_fn_name,
                queue_arn=queue_arn,
                batch_size=1,
                maximum_concurrency=max_concurrent_executions,
                enabled=enabled,
                # The trigger returns a partial-batch response so a record it could
                # not start is redelivered rather than deleted. Load-bearing: without
                # this Lambda ignores that response entirely.
                report_batch_item_failures=True,
            )
            if result.fifo_queue_arn:
                # The gate (step 3): the same Lambda, reading the FIFO
                # queue in batches of up to 10, a group's records in order. It
                # reports a held record (and the group's later ones) as batch item
                # failures, so the partial-batch response is load-bearing here too.
                result.fifo_esm_uuid = self._create_event_source_mapping(
                    function_name=trigger_fn_name,
                    queue_arn=result.fifo_queue_arn,
                    batch_size=self.ORDERED_BATCH_SIZE,
                    maximum_concurrency=max_concurrent_executions,
                    enabled=enabled,
                    report_batch_item_failures=True,
                )

        # Create EventBridge rules — one per RULE SPEC, not per trigger. A
        # single-event trigger has exactly one; an asset-conditions-trigger has
        # one per condition, each named with the condition id so a redeploy
        # that changes the condition set adds/removes exactly those rules.
        #
        # ``rule_arns`` holds whichever ARN was created; the ARN's kind
        # (trigger_routes.route_kind) is what teardown dispatches on. An ordered
        # trigger's subscriber is FIFO and targets the FIFO queue; every other
        # subscriber is UNORDERED to the standard queue (decision P-).
        tags = merge_custom_tags({"ManagedBy": "PipelineProvisioner", "PipelineId": pipeline_id})
        classic_rule_arns: list[str] = []
        for i, trigger in enumerate(triggers):
            group: list[str] = []
            for spec in trigger.rule_specs():
                rule_name = self._pipeline_rule_name(pipeline_id, i, spec.rule_id)
                if via_v2(spec):
                    ordered = bool(getattr(trigger, "ordered", False) and result.fifo_queue_arn)
                    arn = routes.ensure_subscriber(
                        name=rule_name,
                        event_pattern=spec.event_pattern,
                        queue_arn=result.fifo_queue_arn if ordered else queue_arn,
                        tags=tags,
                        replay_from=replay_from,
                        fifo=ordered,
                    )
                else:
                    arn = self._create_eventbridge_rule(
                        rule_name=rule_name,
                        event_bus_name=event_bus_name,
                        event_pattern=spec.event_pattern,
                        schedule_expression=None,
                        target_arn=queue_arn,
                        target_id=self._pipeline_target_id(),
                    )
                    classic_rule_arns.append(arn)
                group.append(arn)
                result.rule_arns.append(arn)
            if not group and trigger.schedule_expression:
                rule_name = self._pipeline_rule_name(pipeline_id, i)
                if use_scheduler:
                    arn = routes.ensure_schedule(
                        name=rule_name,
                        expression=trigger.schedule_expression,
                        timezone=trigger.schedule_timezone,
                        queue_arn=queue_arn,
                        message=scheduled_trigger_message(
                            pipeline_id=pipeline_id,
                            tenant_id=tenant_id,
                            payload=trigger.schedule_payload,
                        ),
                        enabled=trigger.schedule_enabled and enabled,
                    )
                else:
                    arn = self._create_eventbridge_rule(
                        rule_name=rule_name,
                        event_bus_name=event_bus_name,
                        event_pattern=None,
                        schedule_expression=trigger.schedule_expression,
                        target_arn=queue_arn,
                        target_id=self._pipeline_target_id(),
                    )
                    classic_rule_arns.append(arn)
                group.append(arn)
                result.rule_arns.append(arn)
            result.rule_arns_by_trigger.append(group)

        # Grant the classic rules permission to deliver to the queue. Without this
        # resource policy the rule matches but EventBridge cannot SendMessage, so
        # the trigger Lambda never fires. Subscribers and schedules need none: they
        # send as the CDK delivery role, whose identity policy grants the queue.
        if classic_rule_arns:
            self._allow_eventbridge_to_queue(queue_url, queue_arn, classic_rule_arns)

        return result

    def delete_trigger_route(self, arn: str) -> bool:
        """Delete one recorded trigger route of any kind; ``False`` when already gone.

        A subscriber or schedule needs :attr:`_routes`; a route of that kind with no
        route client configured is reported, not silently skipped.
        """
        from infra.trigger_routes import TriggerRouteError, route_kind  # noqa: PLC0415

        kind = route_kind(arn)
        if kind == "rule":
            bus_name, rule_name = split_event_rule_arn(arn)
            self._delete_eventbridge_rule(rule_name, bus_name)
            return True
        if self._routes is None:
            raise TriggerRouteError(
                "PIPE_ROUTE_CLIENT", f"Cannot delete {kind} {arn}: no trigger-route client"
            )
        if kind == "subscriber":
            return bool(self._routes.delete_subscriber(arn))
        return bool(self._routes.delete_schedule(arn))

    # ------------------------------------------------------------------
    # Private helpers — resource creation
    # ------------------------------------------------------------------

    def _allow_eventbridge_to_queue(
        self,
        queue_url: str,
        queue_arn: str,
        rule_arns: list[str],
    ) -> None:
        """Attach a resource policy letting the given EventBridge rules SendMessage.

        EventBridge → SQS delivery requires the queue to authorize the
        ``events.amazonaws.com`` principal. The policy is scoped to the
        specific rule ARNs via an ``aws:SourceArn`` condition so only this
        pipeline's rules can enqueue. ``set_queue_attributes`` replaces the
        whole policy, so all rule ARNs are granted in a single statement.
        """
        policy = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "AllowEventBridgeRuleSendMessage",
                    "Effect": "Allow",
                    "Principal": {"Service": "events.amazonaws.com"},
                    "Action": "sqs:SendMessage",
                    "Resource": queue_arn,
                    "Condition": {"ArnEquals": {"aws:SourceArn": rule_arns}},
                }
            ],
        }
        self._sqs.set_queue_attributes(
            QueueUrl=queue_url,
            Attributes={"Policy": json.dumps(policy)},
        )

    #: The ordered stage. The trigger Lambda reads these two variables:
    #: the FIFO queue it forwards ordered records to (set only when an ordered
    #: trigger has a classic route), and ``{detail-type: supersede_waiting}`` for
    #: every ordered trigger's event types.
    ORDERED_QUEUE_URL_ENV = "TRIGGER_ORDERED_QUEUE_URL"
    ORDERED_TYPES_ENV = "TRIGGER_ORDERED_TYPES"
    #: ``maxReceiveCount`` of the standard trigger queue (see ``create_trigger_resources``).
    TRIGGER_MAX_RECEIVE_COUNT = 5
    #: ``maxReceiveCount`` of the FIFO queue: the SQS maximum (a redrive policy
    #: accepts 1 to 1,000).
    ORDERED_MAX_RECEIVE_COUNT = 1000
    #: Records per gate invocation: the SQS FIFO batch maximum.
    ORDERED_BATCH_SIZE = 10
    #: SQS requires a FIFO queue's name to end with this suffix.
    FIFO_SUFFIX = ".fifo"

    @staticmethod
    def ordered_trigger_types(triggers: list[TriggerConfig]) -> dict[str, bool]:
        """``{detail-type: supersede_waiting}`` over the pipeline's ordered triggers.

        A type two ordered triggers both list supersedes only when both say so: a
        trigger that did not ask for coalescing must not have its records dropped
        into another's run.
        """
        types: dict[str, bool] = {}
        for trigger in triggers:
            if not getattr(trigger, "ordered", False):
                continue
            for detail_type in getattr(trigger, "event_types", None) or []:
                supersede = bool(getattr(trigger, "supersede_waiting", False))
                types[detail_type] = types.get(detail_type, supersede) and supersede
        return types

    def _create_sqs_queue(
        self,
        queue_name: str,
        redrive_policy: dict[str, Any] | None = None,
        discovery_tags: dict[str, str] | None = None,
        *,
        fifo: bool = False,
    ) -> tuple[str, str]:
        """Create an SQS queue. Returns (queue_url, queue_arn).

        ``discovery_tags`` comes from :mod:`shared_utilities.queue_tags` and is what
        puts a runtime-provisioned pipeline queue into the platform observability
        read path. Without it the queue exists, can fill up and can dead-letter with
        nothing watching — the same gap the ManagedQueue construct closed for
        CDK-declared queues.
        """
        attributes: dict[str, str] = {
            "VisibilityTimeout": "300",
            "MessageRetentionPeriod": "1209600",  # 14 days
        }
        if fifo:
            if not queue_name.endswith(self.FIFO_SUFFIX):
                raise ValueError(
                    f"a FIFO queue name must end with {self.FIFO_SUFFIX}: {queue_name}"
                )
            # Deduplication comes from the sender, never from the body: two deliveries
            # of one event differ in their EventBridge id and time, and two different
            # events could share a body. The sender's id depends on the route. An
            # EventsV2 FIFO subscriber sends the bus's `aws:EventId`
            # (trigger_routes.SQS_DEDUP_FROM_EVENT), so SQS drops only a redelivery
            # of the same bus event. The classic route's trigger Lambda forwards with
            # the envelope's deduplication_id. On both routes the gate names the
            # execution from the envelope's deduplication_id, which is what makes
            # a republished event a no-op.
            attributes["FifoQueue"] = "true"
            attributes["ContentBasedDeduplication"] = "false"
        if redrive_policy:
            attributes["RedrivePolicy"] = json.dumps(redrive_policy)

        tags = merge_custom_tags({"ManagedBy": "PipelineProvisioner"})
        if discovery_tags:
            tags = {**discovery_tags, **tags}

        try:
            resp = self._sqs.create_queue(
                QueueName=queue_name,
                Attributes=attributes,
                tags=tags,
            )
            queue_url = resp["QueueUrl"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "QueueAlreadyExists":
                resp = self._sqs.get_queue_url(QueueName=queue_name)
                queue_url = resp["QueueUrl"]
                if redrive_policy:
                    # CreateQueue keeps an existing queue's attributes (it refuses a
                    # differing set), so a changed redrive policy reaches a queue made
                    # by an earlier deploy only through SetQueueAttributes.
                    self._sqs.set_queue_attributes(
                        QueueUrl=queue_url,
                        Attributes={"RedrivePolicy": attributes["RedrivePolicy"]},
                    )
            else:
                raise

        # Get queue ARN
        attrs = self._sqs.get_queue_attributes(
            QueueUrl=queue_url,
            AttributeNames=["QueueArn"],
        )
        queue_arn = attrs["Attributes"]["QueueArn"]
        return queue_url, queue_arn

    def ensure_step_failure_dlq(
        self, pipeline_id: str, *, redrive_function_arn: str = ""
    ) -> tuple[str, str]:
        """Create (idempotent) the pipeline's step-failure DLQ; return (url, arn).

        A per-pipeline Standard SQS queue holding TERMINAL step failures,
        class-routed by the consumer. Self-contained to the pipeline: created at
        deploy, torn down on undeploy with the other per-pipeline queues (its ARN
        is recorded on the ResourceManifest and in ``sqs_queue_arns`` so the
        existing teardown loop deletes it). Tagged into the observability read
        path exactly like the trigger queue, so its depth is monitored per
        pipeline with no extra wiring.

        When ``redrive_function_arn`` is supplied, also wires an event-source
        mapping (this queue → the shared step-DLQ redrive Lambda) so the queue is
        drained event-driven. Best-effort — an ESM failure is
        logged and the queue still exists (a scheduled backstop / manual redrive
        remains possible), so it never fails the deploy.
        """
        name = self._pipeline_step_dlq_name(pipeline_id)
        url, arn = self._create_sqs_queue(
            name,
            discovery_tags=queue_tags.dlq_tags(domain="pipelines", replay_target=name),
        )
        if redrive_function_arn:
            try:
                self._create_event_source_mapping(
                    function_name=redrive_function_arn,
                    queue_arn=arn,
                    batch_size=10,
                    # The redrive worker returns batchItemFailures for a message
                    # still in its cooldown or hit by a transient error. Without
                    # this, Lambda ignores that list and deletes the whole batch,
                    # so no auto_redrive message survived to be redriven.
                    report_batch_item_failures=True,
                )
            except Exception:  # noqa: BLE001 — consumer wiring is additive
                logger.warning(
                    "Could not wire step-DLQ redrive consumer ESM",
                    extra={"pipeline_id": pipeline_id, "queue_arn": arn},
                )
        return url, arn

    def _create_eventbridge_rule(
        self,
        rule_name: str,
        event_bus_name: str,
        target_arn: str,
        target_id: str,
        event_pattern: dict[str, Any] | None = None,
        schedule_expression: str | None = None,
        trigger: TriggerConfig | None = None,
    ) -> str:
        """Create an EventBridge rule targeting an SQS queue. Returns rule ARN.

        Takes the pattern directly. ``trigger`` is accepted for older callers and
        unpacked to its legacy single pattern / schedule when the explicit
        arguments are absent.

        ``target_id`` is a short, stable identifier (see
        :meth:`_pipeline_target_id`) that is always well under EventBridge's
        64-char PutTargets limit regardless of resource-prefix length.
        """
        put_kwargs: dict[str, Any] = {
            "Name": rule_name,
            "EventBusName": event_bus_name,
            "State": "ENABLED",
            "Tags": [
                {"Key": key, "Value": value}
                for key, value in merge_custom_tags({"ManagedBy": "PipelineProvisioner"}).items()
            ],
        }

        if event_pattern is None and schedule_expression is None and trigger is not None:
            event_pattern = trigger.event_pattern
            schedule_expression = trigger.schedule_expression
        if event_pattern:
            put_kwargs["EventPattern"] = json.dumps(event_pattern)
        elif schedule_expression:
            put_kwargs["ScheduleExpression"] = schedule_expression

        resp = self._events.put_rule(**put_kwargs)
        rule_arn = resp["RuleArn"]

        # PutTargets is additive per target Id, so drop any pre-existing targets
        # before (re)attaching. This keeps a redeploy idempotent even when the
        # target-Id scheme changed since the last deploy — otherwise a stale
        # target (built under the old scheme) would linger and the rule would
        # deliver every event twice.
        existing = self._events.list_targets_by_rule(Rule=rule_name, EventBusName=event_bus_name)
        existing_ids = [t["Id"] for t in existing.get("Targets", [])]
        if existing_ids:
            self._events.remove_targets(
                Rule=rule_name, EventBusName=event_bus_name, Ids=existing_ids
            )

        # Attach the SQS target with the short, stable target Id.
        self._events.put_targets(
            Rule=rule_name,
            EventBusName=event_bus_name,
            Targets=[
                {
                    "Id": target_id,
                    "Arn": target_arn,
                }
            ],
        )

        return rule_arn

    def _create_trigger_lambda(
        self,
        function_name: str,
        role_arn: str,
        code_bucket: str,
        code_key: str,
        layer_arns: list[str],
        environment: dict[str, str],
        pipeline_id: str,
    ) -> str:
        """Create the per-pipeline trigger Lambda function. Returns function ARN."""
        # The trigger Lambda writes the entry node's input.json and runs the
        # middleware, so its logs are step logs too — same retention.
        self.apply_log_retention(function_name)
        create_kwargs: dict[str, Any] = {
            "FunctionName": function_name,
            "Runtime": "python3.13",
            "Role": role_arn,
            "Handler": "handler.handler",
            "Code": {"S3Bucket": code_bucket, "S3Key": code_key},
            "Timeout": _TRIGGER_TIMEOUT_SECONDS,
            "MemorySize": 256,
            "Architectures": ["arm64"],
            "Environment": {"Variables": with_sdk_retry_env(environment, _TRIGGER_TIMEOUT_SECONDS)},
            "Tags": merge_custom_tags(
                {
                    "PipelineId": pipeline_id,
                    "ManagedBy": "PipelineProvisioner",
                    "ResourceType": "trigger-lambda",
                    # Which artifact this function was deployed from. The only
                    # durable record of it: GetFunction exposes CodeSha256 but not
                    # the S3 key, and the redeploy-drift script needs the key to
                    # tell a stale trigger from a current one.
                    "ArtifactKey": code_key,
                }
            ),
        }
        if layer_arns:
            create_kwargs["Layers"] = layer_arns

        try:
            resp = self._create_function_when_role_assumable(create_kwargs)
            arn = resp["FunctionArn"]
            logger.info(
                "Created trigger Lambda",
                extra={"function_name": function_name, "arn": arn},
            )
            self._allow_trigger_recursive_loop(function_name)
            return arn
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceConflictException":
                # Function already exists — update it for idempotency
                self._lambda.update_function_code(
                    FunctionName=function_name,
                    S3Bucket=code_bucket,
                    S3Key=code_key,
                )
                # Lambda rejects the config update while the code update is
                # still in progress (ResourceConflictException), so wait.
                self._wait_for_function_updated(function_name)
                self._update_configuration_when_role_assumable(
                    {
                        "FunctionName": function_name,
                        # Role is refreshed on purpose: an existing trigger Lambda was
                        # born with the shared node role, and only a Role update on
                        # redeploy moves it onto the dedicated trigger role — which was
                        # created moments ago, hence the propagation-aware call.
                        "Role": role_arn,
                        "Environment": {
                            "Variables": with_sdk_retry_env(environment, _TRIGGER_TIMEOUT_SECONDS)
                        },
                        "Layers": layer_arns if layer_arns else [],
                    }
                )
                resp = self._lambda.get_function(FunctionName=function_name)
                arn = resp["Configuration"]["FunctionArn"]
                # Keep the artifact tag truthful on the update path too.
                self._lambda.tag_resource(Resource=arn, Tags={"ArtifactKey": code_key})
                logger.info(
                    "Updated existing trigger Lambda",
                    extra={"function_name": function_name, "arn": arn},
                )
                # On the update path too: a trigger created before this setting
                # existed is repaired by its next deploy.
                self._allow_trigger_recursive_loop(function_name)
                return arn
            raise

    def _allow_trigger_recursive_loop(self, function_name: str) -> None:
        """Let the trigger Lambda re-queue a start to its own queue more than 16 times.

        A held single-flight start and a throttled start are re-queued as a NEW message
        on the trigger's own queue (``_requeue_single_flight_hold``,
        ``_requeue_with_backoff``): Lambda -> SQS -> the same Lambda. Lambda's
        recursive-loop detection counts those hops through the X-Ray trace header the
        SDK copies onto the message and, after 16, stops invoking: the copy is received,
        never handed to the function, and dead-lettered after ``maxReceiveCount``
        (``RecursiveInvocationsDropped``). Measured on a test deployment: every held
        live-hour start whose group stayed held for 16 re-polls (~80 s at 4-6 s) was
        dropped at the 17th, 18 chains in 3 h, among them 3 of 6 hour-complete starts.
        Each chain is bounded by its own hold deadline (``hold_budget_seconds``) and
        the throttle attempt cap, so allowing it is safe; the Models async worker and
        the search KB provisioner allow it for the same reason.

        Best effort, like the ESM alignments: the deploy is what repairs it, so a
        refusal is logged loudly rather than failing the deploy.
        """
        try:
            self._lambda.put_function_recursion_config(
                FunctionName=function_name, RecursiveLoop="Allow"
            )
        except ClientError as exc:
            logger.error(
                "Could not allow the trigger Lambda's re-queue loop; held starts past "
                "16 re-polls will be dropped by Lambda recursive-loop detection",
                extra={
                    "function_name": function_name,
                    "error_code": exc.response.get("Error", {}).get("Code"),
                },
            )

    def _wait_for_function_updated(self, function_name: str) -> None:
        """Block until a Lambda's in-flight update settles.

        Lambda rejects a second mutating call (e.g.
        ``update_function_configuration`` right after
        ``update_function_code``) with ``ResourceConflictException`` while
        ``LastUpdateStatus`` is ``InProgress``. The ``function_updated_v2``
        waiter polls ``get_function`` until the update reports success.
        """
        self._lambda.get_waiter("function_updated_v2").wait(FunctionName=function_name)

    def _update_code_when_settled(self, kwargs: dict[str, Any]) -> None:
        """``update_function_code`` that waits out another in-flight update.

        A node in both ``lambdas_to_update_code`` and ``lambdas_to_update_config`` is
        updated by two tier-2 threads at once. On a test deployment the configuration
        thread's update was still ``InProgress`` when the code thread called
        ``update_function_code``; the caller's retry gave up after about 4 s and the
        deploy failed with ``ResourceConflictException``. Same bounded rule as the
        configuration update: wait first, and on each conflict wait again and retry.
        """
        function_name = kwargs["FunctionName"]
        self._wait_for_function_updated(function_name)
        for attempt in range(_CONFIG_UPDATE_CONFLICT_ATTEMPTS):
            try:
                self._lambda.update_function_code(**kwargs)
                return
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ResourceConflictException":
                    raise
                if attempt == _CONFIG_UPDATE_CONFLICT_ATTEMPTS - 1:
                    raise
                logger.info(
                    "Code update conflicted with an in-flight update; waiting",
                    extra={
                        "function_name": function_name,
                        "attempt": attempt + 1,
                        "max_attempts": _CONFIG_UPDATE_CONFLICT_ATTEMPTS,
                    },
                )
                self._wait_for_function_updated(function_name)

    def _align_batch_item_failure_reporting(
        self, mapping: dict[str, Any], function_name: str
    ) -> None:
        """Ensure an existing ESM reports partial batch failures.

        Best-effort by design. Without this the trigger's ``batchItemFailures`` are
        ignored and a genuinely failed record is deleted — today's bug — but the
        THROTTLE path does not depend on it: a throttled record is re-queued as a new
        message and the original is acked either way. So a pipeline whose alignment
        could not be applied still stops losing bursts; it only misses the retry on
        unexpected errors. That is worth a loud warning, not a failed deploy, because
        the deploy is what repairs it and aborting would leave the pipeline worse off.
        """
        if "ReportBatchItemFailures" in (mapping.get("FunctionResponseTypes") or []):
            return
        uuid = mapping.get("UUID")
        if not uuid:
            return
        try:
            self._lambda.update_event_source_mapping(
                UUID=uuid,
                FunctionResponseTypes=["ReportBatchItemFailures"],
            )
            logger.info(
                "Enabled partial-batch failure reporting on existing ESM",
                extra={"uuid": uuid, "function_name": function_name},
            )
        except ClientError:
            logger.warning(
                "Could not enable partial-batch failure reporting; failed trigger "
                "records will be dropped instead of retried until this is aligned",
                extra={"uuid": uuid, "function_name": function_name},
                exc_info=True,
            )

    #: How long to wait for an event source mapping that is mid-transition (the
    #: enable/disable toggle just ran) before updating its poller cap.
    _ESM_IN_USE_RETRIES = 6
    _ESM_IN_USE_SLEEP_SECONDS = 5

    def _align_maximum_concurrency(
        self, mapping: dict[str, Any], function_name: str, maximum_concurrency: int
    ) -> None:
        """Set an existing ESM's ``ScalingConfig.MaximumConcurrency`` to the deployed limit.

        Retries while the mapping is still applying the enable/disable toggle
        (``ResourceInUseException``). A failure after that is logged loudly and
        does not fail the deploy: the trigger Lambda's own in-flight count — whose
        environment this deploy has already updated — still holds the limit, and
        the next deploy repairs the cap.
        """
        desired = esm_maximum_concurrency(maximum_concurrency)
        current = (mapping.get("ScalingConfig") or {}).get("MaximumConcurrency")
        uuid = mapping.get("UUID")
        if current == desired or not uuid:
            return
        for attempt in range(self._ESM_IN_USE_RETRIES):
            try:
                self._lambda.update_event_source_mapping(
                    UUID=uuid, ScalingConfig={"MaximumConcurrency": desired}
                )
                logger.info(
                    "Aligned ESM maximum concurrency",
                    extra={
                        "uuid": uuid,
                        "function_name": function_name,
                        "from": current,
                        "to": desired,
                    },
                )
                return
            except ClientError as exc:
                in_use = exc.response.get("Error", {}).get("Code") == "ResourceInUseException"
                if in_use and attempt < self._ESM_IN_USE_RETRIES - 1:
                    time.sleep(self._ESM_IN_USE_SLEEP_SECONDS)
                    continue
                logger.warning(
                    "Could not align ESM maximum concurrency; the trigger's in-flight "
                    "count still enforces the limit, the next deploy retries the cap",
                    extra={"uuid": uuid, "function_name": function_name, "desired": desired},
                    exc_info=True,
                )
                return

    def _create_event_source_mapping(
        self,
        function_name: str,
        queue_arn: str,
        batch_size: int = 1,
        maximum_concurrency: int = 40,
        enabled: bool = True,
        report_batch_item_failures: bool = False,
    ) -> str:
        """Create an SQS event source mapping for the trigger Lambda.

        Returns the event source mapping UUID.

        Args:
            enabled: Whether the ESM should be enabled after creation/alignment.
                     Pass ``False`` to create a disabled (buffering) mapping.
            report_batch_item_failures: Opt in to partial-batch responses. Only for
                     consumers that actually RETURN ``{"batchItemFailures": [...]}``
                     — the trigger Lambda and the step-DLQ redrive worker do. Setting
                     it on a consumer that returns ``None`` would make Lambda read
                     "no failures" as "all failed" and redeliver the whole batch
                     forever, so it is off by default.
        """
        # Check if mapping already exists
        try:
            existing = self._lambda.list_event_source_mappings(
                EventSourceArn=queue_arn,
                FunctionName=function_name,
            )
            mappings = existing.get("EventSourceMappings", [])
            if mappings:
                # Align existing ESM to the desired enabled state before returning.
                result = set_event_source_enabled(
                    self._lambda, queue_arn=queue_arn, function_name=function_name, enabled=enabled
                )
                # Response types need their own alignment pass: the toggle above
                # short-circuits with NO_OP when the enabled state already matches,
                # which is the common case on redeploy, so it would never carry this
                # across for a pipeline provisioned before partial batching existed.
                if report_batch_item_failures:
                    self._align_batch_item_failure_reporting(mappings[0], function_name)
                # And the poller cap: an ESM keeps the MaximumConcurrency it was
                # CREATED with otherwise, so a changed in-flight limit would reach
                # the trigger's own count but never the mapping.
                self._align_maximum_concurrency(mappings[0], function_name, maximum_concurrency)
                logger.info(
                    "Aligned existing ESM",
                    extra={
                        "function_name": function_name,
                        "enabled": enabled,
                        "esm_status": result.status.value,
                    },
                )
                return result.uuid or mappings[0]["UUID"]
        except ClientError:
            pass  # Proceed to create

        create_kwargs: dict[str, Any] = {
            "EventSourceArn": queue_arn,
            "FunctionName": function_name,
            "BatchSize": batch_size,
            "Enabled": enabled,
        }
        if report_batch_item_failures:
            create_kwargs["FunctionResponseTypes"] = ["ReportBatchItemFailures"]
        # The poller cap. Always set: an unset ScalingConfig means no cap at all,
        # which is what an in-flight limit of 1 used to produce.
        create_kwargs["ScalingConfig"] = {
            "MaximumConcurrency": esm_maximum_concurrency(maximum_concurrency),
        }

        try:
            # Through the IAM-propagation retry wrapper: Lambda validates that the
            # trigger function's execution role trusts lambda.amazonaws.com at ESM
            # creation, and a role created a few calls earlier may not have
            # propagated yet (InvalidParameterValueException: "…add Lambda as a
            # Trusted Entity…"). The wrapper retries ONLY that transient signature
            # and re-raises everything else — including ResourceConflictException,
            # which the surrounding handler still absorbs below.
            resp = self._call_when_role_assumable(
                self._lambda.create_event_source_mapping, create_kwargs, operation="create"
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceConflictException":
                # The mapping already exists. The pre-create list can miss it
                # under eventual consistency (e.g. right after the function was
                # updated), so re-list and return the existing UUID.
                existing = self._lambda.list_event_source_mappings(
                    EventSourceArn=queue_arn,
                    FunctionName=function_name,
                )
                mappings = existing.get("EventSourceMappings", [])
                if mappings:
                    uuid = mappings[0]["UUID"]
                    logger.info(
                        "Event source mapping already exists (create conflict)",
                        extra={"uuid": uuid, "function_name": function_name},
                    )
                    return uuid
            raise
        uuid = resp["UUID"]
        logger.info(
            "Created event source mapping",
            extra={
                "uuid": uuid,
                "function_name": function_name,
                "queue_arn": queue_arn,
                "batch_size": batch_size,
            },
        )
        return uuid

    def delete_event_source_mapping(
        self,
        function_name: str,
        queue_arn: str,
    ) -> None:
        """Delete event source mapping(s) for a function + queue pair."""
        try:
            existing = self._lambda.list_event_source_mappings(
                EventSourceArn=queue_arn,
                FunctionName=function_name,
            )
            for mapping in existing.get("EventSourceMappings", []):
                try:
                    self._lambda.delete_event_source_mapping(UUID=mapping["UUID"])
                    logger.info(
                        "Deleted event source mapping",
                        extra={"uuid": mapping["UUID"]},
                    )
                except ClientError as exc:
                    if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                        raise
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise

    # ------------------------------------------------------------------
    # ECS Fargate node task definitions
    # ------------------------------------------------------------------

    #: Valid Fargate CPU tiers with (min, max) memory in MiB. Fargate rejects
    #: any (cpu, memory) pair outside these bands, so sizing must snap to them.
    _FARGATE_CPU_TIERS: tuple[tuple[int, int, int], ...] = (
        (512, 1024, 4096),
        (1024, 2048, 8192),
        (2048, 4096, 16384),
        (4096, 8192, 30720),
        (8192, 16384, 61440),
        (16384, 32768, 122880),
    )

    @property
    def _ecs(self) -> Any:
        if self._ecs_override is not None:
            return self._ecs_override
        if self._ecs_lazy is None:
            self._ecs_lazy = boto3.client("ecs", region_name=self._region)
        return self._ecs_lazy

    @property
    def _batch(self) -> Any:
        if self._batch_override is not None:
            return self._batch_override
        if self._batch_lazy is None:
            self._batch_lazy = boto3.client("batch", region_name=self._region)
        return self._batch_lazy

    #: AWS Batch (EC2) container sizing bounds. Memory is what the node's
    #: catalog profile asked for (MiB); vCPUs follow Lambda's ~1769 MB-per-vCPU
    #: rule so the intent behind a profile carries across tiers, floored at 2
    #: because a GPU instance is never smaller than that and REDline wants
    #: threads to feed the GPU.
    _BATCH_MIN_VCPUS = 2
    _BATCH_MIN_MEMORY_MIB = 2048

    @classmethod
    def _batch_sizing(cls, memory_mb: int | None) -> tuple[int, int]:
        """``(vcpus, memory_mib)`` for a Batch EC2 job from a node's profile memory.

        Unlike Fargate there is no fixed cpu/memory table — Batch places the
        job on any instance in the compute environment with at least these
        resources. Memory is passed through (floored), not inflated: an EC2
        instance's memory is shared with the ECS agent and the NVIDIA runtime,
        and asking for the whole instance would make the job unschedulable.
        """
        memory = max(cls._BATCH_MIN_MEMORY_MIB, int(memory_mb or cls._BATCH_MIN_MEMORY_MIB))
        vcpus = max(cls._BATCH_MIN_VCPUS, int(memory * 1024 / 1769 / 1024) or 0)
        return vcpus, memory

    @classmethod
    def _fargate_sizing(cls, memory_mb: int | None) -> tuple[str, str]:
        """Snap a node's profile memory to a valid Fargate ``(cpu, memory)``.

        The node catalog sizes nodes in Lambda terms, where CPU is implied by
        memory at ~1 vCPU per 1769 MB. The same intent is preserved here: the
        CPU tier is chosen so the task gets AT LEAST the compute the profile
        implied, and memory is then clamped into that tier's valid band.
        Returned as strings because RegisterTaskDefinition's task-level
        cpu/memory fields are string-typed.

        Worked example, because the rounding is not intuitive: HEAVY's 4096 MB
        implies 4096 * 1024 / 1769 = 2370 CPU units. The 2048-unit tier is
        BELOW that, so the first tier satisfying "at least" is 4096 units,
        whose memory band starts at 8192 MiB — so HEAVY lands on 4 vCPU /
        8 GiB, not 2 vCPU / 4 GiB. Memory is therefore inflated as a side
        effect of the CPU floor, never reduced.

        That inflation is ACCEPTED, deliberately. Honouring the requested
        memory exactly would mean dropping to the 2048-unit tier, i.e. giving
        the task less CPU than the Lambda profile implied, and this tier exists
        for multi-minute ffmpeg work where losing headroom is the worse trade.
        Reviewers periodically read the over-provision as a bug; it is a
        decision. Do not "fix" it to honour requested memory without revisiting
        that trade explicitly.
        """
        requested = max(512, int(memory_mb or 1024))
        implied_cpu_units = int(requested * 1024 / 1769)
        for cpu, mem_min, mem_max in cls._FARGATE_CPU_TIERS:
            if cpu >= implied_cpu_units and requested <= mem_max:
                memory = max(mem_min, requested)
                # Fargate memory must be a whole GiB above 4096 in most tiers;
                # rounding up to the next 1024 keeps every pair valid.
                memory = ((memory + 1023) // 1024) * 1024
                return str(cpu), str(min(memory, mem_max))
        cpu, mem_min, mem_max = cls._FARGATE_CPU_TIERS[-1]
        return str(cpu), str(mem_max)

    #: Fargate ephemeral storage bounds (GiB). Below the minimum the platform
    #: default (20) applies and the API rejects the field, so it is omitted.
    _FARGATE_EPHEMERAL_MIN_GIB = 21
    _FARGATE_EPHEMERAL_MAX_GIB = 200

    @staticmethod
    def _fargate_cpu_architecture(architecture: str | None) -> str:
        """Map a manifest/SSM ``architecture`` onto Fargate's ``cpuArchitecture``.

        Same vocabulary and defaulting as the Lambda path
        (:func:`domain.runtime_facts.normalize_architecture`): absent → arm64,
        ``x86_64`` (and its aliases) → ``X86_64``. Anything else is rejected
        here, before RegisterTaskDefinition, with the offending value named.
        """
        arch = runtime_facts.normalize_architecture(architecture)
        return "X86_64" if arch == runtime_facts.ARCH_X86_64 else "ARM64"

    @classmethod
    def _fargate_ephemeral_storage(cls, ephemeral_storage_gb: int | None) -> dict[str, int] | None:
        """Build the ``ephemeralStorage`` block, or ``None`` for the platform default.

        Clamped into Fargate's 21-200 GiB band rather than rejected: the catalog
        model already bounds the manifest value, so an out-of-band value here can
        only come from a hand-edited catalog item, and a clamped disk is a better
        outcome than a failed deploy of the whole pipeline.
        """
        if not ephemeral_storage_gb or int(ephemeral_storage_gb) < cls._FARGATE_EPHEMERAL_MIN_GIB:
            return None
        size = min(int(ephemeral_storage_gb), cls._FARGATE_EPHEMERAL_MAX_GIB)
        return {"sizeInGiB": size}

    def _ecs_task_family(self, pipeline_id: str, node_alias: str) -> str:
        """Task-definition family for one (pipeline, node) — shared naming.

        MUST stay in lockstep with the ecs-dispatcher worker, which derives
        the same family at RunTask time from the context's pipeline_id and
        alias; both sides call :func:`build_ecs_task_family_name`.
        """
        return build_ecs_task_family_name(
            self._resource_prefix,
            self._environment,
            "pipe",
            pipeline_id[:8],
            node_alias,
        )

    def create_node_task_definition(
        self,
        pipeline_id: str,
        node: NodeConfig,
        image_uri: str,
        *,
        task_role_arn: str,
        memory_mb: int | None = None,
        extra_env: dict[str, str] | None = None,
        architecture: str | None = None,
        ephemeral_storage_gb: int | None = None,
        cpu_units: int | None = None,
    ) -> str:
        """Register the ECS task definition for an ``ecs_fargate`` node.

        The Fargate analogue of :meth:`create_node_lambda`: one task-definition
        family per (pipeline, node alias), a new revision per deploy.
        ``RegisterTaskDefinition`` is create-only — re-registering the same
        family just adds a revision and ``RunTask`` by bare family resolves the
        latest ACTIVE one — so there is no conflict/update split here.

        The container runs ``node_middleware.ecs_entrypoint`` (the image's
        ENTRYPOINT); everything execution-specific arrives at RunTask time via
        the dispatcher's ``NODE_DISPATCH_URI`` override, so the definition
        carries only the static identity + service env a node Lambda would get.

        Args:
            pipeline_id: Owning pipeline ID.
            node: Node configuration (alias, instance_id, node_type).
            image_uri: Digest-pinned ECR image reference.
            task_role_arn: The PER-PIPELINE role the container runs as — the
                same identity the pipeline's node Lambdas use. This is a
                tenant-isolation requirement: the derived bucket denies any
                writer that is neither TenantId-tagged nor named
                ``{prefix}-{env}-pipe-role-*``, so a shared cluster role cannot
                write a tenant's output. The separate CDK-owned EXECUTION role
                (image pull + log delivery) is the ECS agent's identity and
                handles no tenant data.
            memory_mb: Task memory (MiB). With ``cpu_units`` it is the node's
                declared Fargate size, already a valid pair (``compute_sizing``
                validates it); without, it is read in Lambda terms and snapped to a
                pair by :meth:`_fargate_sizing`.
            extra_env: Service-level env vars (same set node Lambdas get).
                Identity keys always win.
            architecture: CPU architecture the node IMAGE was built for —
                ``"arm64"`` (default, every node before red-raw-mezzanine) or
                ``"x86_64"``. Published by the image build as the node's
                ``architecture`` SSM parameter and mapped to Fargate's
                ``runtimePlatform.cpuArchitecture``. A mismatch is not a slow
                start, it is a container that never starts (exec format error),
                so the value flows from the build rather than being assumed.
            ephemeral_storage_gb: Fargate ephemeral disk in GiB (21-200). The
                manifest's ``ephemeral_storage_gb`` for nodes that stage large
                originals on local disk; ``None`` leaves Fargate's 20 GiB default.
            cpu_units: Task CPU units from the node's ``compute`` block (1024 per
                vCPU).

        Returns:
            The registered task definition ARN (``family:revision``-qualified).

        Raises:
            ValueError: When the ECS node tier is not wired into this
                environment (missing execution role / log group), the
                ``task_role_arn`` is empty, or ``image_uri`` is empty.
        """
        if not image_uri:
            raise ValueError(f"ecs_fargate node {node.node_type!r} requires an image_uri")
        if not task_role_arn:
            raise ValueError(
                f"ecs_fargate node {node.node_type!r} requires the pipeline's task role ARN"
            )
        if not (self._ecs_execution_role_arn and self._ecs_node_log_group):
            raise ValueError(
                "ECS node tier is not configured (NODE_TASK_EXECUTION_ROLE_ARN / "
                "ECS_NODE_LOG_GROUP missing) — deploy the pipelines service "
                "stack with the ECS node cluster before deploying ecs_fargate nodes."
            )

        family = self._ecs_task_family(pipeline_id, node.alias)
        if cpu_units:
            cpu, memory = str(int(cpu_units)), str(int(memory_mb or 0))
        else:
            cpu, memory = self._fargate_sizing(memory_mb)
        cpu_architecture = self._fargate_cpu_architecture(architecture)
        ephemeral_storage = self._fargate_ephemeral_storage(ephemeral_storage_gb)

        identity_vars = {
            "PIPELINE_ID": pipeline_id,
            "NODE_INSTANCE_ID": node.instance_id,
            "NODE_TYPE": node.node_type,
            "NODE_ALIAS": node.alias,
            # The middleware prefers these env vars over the (fake) Lambda
            # context for log coordinates on lineage events; the stream name is
            # per-task and unknowable here, so only the group is pinned. The
            # adapter fills the stream in at runtime from the task metadata
            # endpoint (ecs_entrypoint.read_task_telemetry).
            "AWS_LAMBDA_LOG_GROUP_NAME": self._ecs_node_log_group,
            # Fargate's billed dimensions, so the middleware can emit compute
            # meters for this tier. Without them the step reports NO compute
            # cost at all: _memory_limit_mb() finds no Lambda memory var and
            # the meter is suppressed rather than guessing, which made the
            # single most expensive tier look free. Deliberately NOT
            # AWS_LAMBDA_FUNCTION_MEMORY_SIZE — that would price Fargate
            # consumption against the Lambda price book.
            "NODE_FARGATE_VCPU": str(int(cpu) / 1024.0),
            "NODE_FARGATE_MEMORY_MB": str(memory),
        }
        env_vars = {**(extra_env or {}), **identity_vars}
        env_vars = with_background_sdk_retry_env(env_vars)

        response = self._ecs.register_task_definition(
            family=family,
            requiresCompatibilities=["FARGATE"],
            networkMode="awsvpc",
            cpu=cpu,
            memory=memory,
            # The platform the node image was built for. arm64 for every node
            # that graduated from a node Lambda; x86_64 for images that wrap an
            # x86-only binary (red-raw-mezzanine's REDline).
            runtimePlatform={"cpuArchitecture": cpu_architecture, "operatingSystemFamily": "LINUX"},
            # Only sent when the node asked for more than Fargate's 20 GiB
            # default — the API rejects sizeInGiB below 21.
            **({"ephemeralStorage": ephemeral_storage} if ephemeral_storage else {}),
            executionRoleArn=self._ecs_execution_role_arn,
            taskRoleArn=task_role_arn,
            containerDefinitions=[
                {
                    # MUST stay "node": the dispatcher's containerOverrides
                    # target this name (ECS_CONTAINER_NAME default).
                    "name": "node",
                    "image": image_uri,
                    "essential": True,
                    "environment": [
                        {"name": k, "value": str(v)} for k, v in sorted(env_vars.items())
                    ],
                    "logConfiguration": {
                        "logDriver": "awslogs",
                        "options": {
                            "awslogs-group": self._ecs_node_log_group,
                            "awslogs-region": self._region,
                            "awslogs-stream-prefix": family,
                        },
                    },
                }
            ],
            tags=[
                {"key": k, "value": v}
                for k, v in merge_custom_tags(
                    {
                        "mlake:pipeline": pipeline_id,
                        "mlake:node-instance": node.instance_id,
                        "mlake:node-type": node.node_type,
                    }
                ).items()
            ],
        )
        arn = str(response["taskDefinition"]["taskDefinitionArn"])
        logger.info(
            "Registered ECS task definition for node",
            extra={
                "pipeline_id": pipeline_id,
                "instance_id": node.instance_id,
                "family": family,
                "task_definition_arn": arn,
                "cpu": cpu,
                "memory": memory,
            },
        )
        return arn

    def create_node_job_definition(
        self,
        pipeline_id: str,
        node: NodeConfig,
        image_uri: str,
        *,
        task_role_arn: str,
        memory_mb: int | None = None,
        extra_env: dict[str, str] | None = None,
        architecture: str | None = None,
        gpu_count: int = 1,
        vcpus: int | None = None,
        timeout_seconds: int | None = None,
    ) -> str:
        """Register the AWS Batch job definition for an ``aws_batch`` node.

        The Batch analogue of :meth:`create_node_task_definition`, for the EC2
        GPU tier: one job-definition name per (pipeline, node alias) — the SAME
        name the Fargate path would use as a task-definition family, derived
        by :func:`build_ecs_task_family_name`, so the dispatcher can address
        either tier by the one shared helper — and a new revision per deploy.
        ``RegisterJobDefinition`` is create-only and ``SubmitJob`` with a bare
        name resolves the latest ACTIVE revision, exactly like RunTask with a
        bare family.

        The container is the same image + adapter contract as the Fargate
        tier (``node_middleware.ecs_entrypoint``, ``NODE_DISPATCH_URI`` /
        ``NODE_TASK_TOKEN`` arriving as job container overrides). What differs:

        * ``resourceRequirements`` asks for ``gpu_count`` GPUs, which makes
          Batch place the job on a GPU instance and the NVIDIA container
          runtime expose the device + driver libraries to the container.
        * Sizing is ``(vcpus, memory)`` from :meth:`_batch_sizing`, not a
          Fargate table.
        * Logs go to the SAME shared node log group as Fargate tasks (Batch
          runs on ECS, so ``awslogs`` works unchanged), stream prefix = name.
        * ``NODE_COMPUTE_TIER=aws_batch`` + ``NODE_BATCH_VCPU`` /
          ``NODE_BATCH_MEMORY_MB`` / ``NODE_BATCH_GPU`` let the middleware
          meter the tier honestly instead of pricing it as Fargate.

        Args:
            pipeline_id: Owning pipeline ID.
            node: Node configuration (alias, instance_id, node_type).
            image_uri: Digest-pinned ECR image reference (must be x86_64 — the
                GPU compute environment is x86 instances).
            task_role_arn: The PER-PIPELINE role the container runs as (same
                tenant-isolation reasoning as the Fargate tier).
            memory_mb: Profile memory (MiB).
            extra_env: Service-level env vars. Identity keys always win.
            architecture: The image's architecture; anything but x86_64 is
                rejected here because the GPU instances are x86.
            gpu_count: GPUs to request, from the node's ``compute.gpu.count``.
            vcpus: vCPUs from the node's ``compute`` block; without, derived from
                ``memory_mb`` by :meth:`_batch_sizing`.
            timeout_seconds: Batch attempt timeout. Defaults to the node's
                state timeout so a job whose state has already timed out does
                not keep a GPU instance busy.

        Returns:
            The registered job definition ARN (``name:revision``-qualified).
        """
        if not image_uri:
            raise ValueError(f"aws_batch node {node.node_type!r} requires an image_uri")
        if not task_role_arn:
            raise ValueError(
                f"aws_batch node {node.node_type!r} requires the pipeline's task role ARN"
            )
        if not (self._ecs_execution_role_arn and self._ecs_node_log_group):
            raise ValueError(
                "ECS node tier is not configured (NODE_TASK_EXECUTION_ROLE_ARN / "
                "ECS_NODE_LOG_GROUP missing) — the Batch tier shares its execution "
                "role and log group; deploy the pipelines service stack with the ECS "
                "node cluster before deploying aws_batch nodes."
            )
        if not self._batch_job_queue_arn:
            raise ValueError(
                "AWS Batch GPU tier is not configured (BATCH_JOB_QUEUE_ARN missing) — "
                "enable the Batch GPU node compute in the pipelines service stack "
                "before deploying aws_batch nodes."
            )
        arch = runtime_facts.normalize_architecture(architecture)
        if arch != runtime_facts.ARCH_X86_64:
            raise ValueError(
                f"aws_batch node {node.node_type!r} image is {arch}; the Batch GPU "
                "compute environment runs x86_64 instances. Declare "
                '"architecture": "x86_64" on the node.'
            )

        name = self._ecs_task_family(pipeline_id, node.alias)
        if vcpus:
            vcpus, memory = int(vcpus), int(memory_mb or self._BATCH_MIN_MEMORY_MIB)
        else:
            vcpus, memory = self._batch_sizing(memory_mb)
        gpus = max(1, int(gpu_count or 1))

        identity_vars = {
            "PIPELINE_ID": pipeline_id,
            "NODE_INSTANCE_ID": node.instance_id,
            "NODE_TYPE": node.node_type,
            "NODE_ALIAS": node.alias,
            "AWS_LAMBDA_LOG_GROUP_NAME": self._ecs_node_log_group,
            # Metering: the tier and its billed dimensions. NOT the Fargate
            # variables — that would price EC2 GPU time from the Fargate book.
            "NODE_COMPUTE_TIER": "aws_batch",
            "NODE_BATCH_VCPU": str(vcpus),
            "NODE_BATCH_MEMORY_MB": str(memory),
            "NODE_BATCH_GPU": str(gpus),
        }
        env_vars = {**(extra_env or {}), **identity_vars}
        env_vars = with_background_sdk_retry_env(env_vars)

        kwargs: dict[str, Any] = {
            "jobDefinitionName": name,
            "type": "container",
            "platformCapabilities": ["EC2"],
            "propagateTags": True,
            "tags": {
                "PipelineId": pipeline_id,
                "NodeAlias": node.alias,
                "NodeType": node.node_type,
                "ManagedBy": "medialake-pipelines",
            },
            # One attempt: retries are the Step Functions state's business
            # (its Retry block re-invokes the dispatcher), and a Batch-level
            # retry would run the node twice behind one task token.
            "retryStrategy": {"attempts": 1},
            "containerProperties": {
                "image": image_uri,
                "resourceRequirements": [
                    {"type": "VCPU", "value": str(vcpus)},
                    {"type": "MEMORY", "value": str(memory)},
                    {"type": "GPU", "value": str(gpus)},
                ],
                "jobRoleArn": task_role_arn,
                "executionRoleArn": self._ecs_execution_role_arn,
                "environment": [{"name": k, "value": str(v)} for k, v in sorted(env_vars.items())],
                "logConfiguration": {
                    "logDriver": "awslogs",
                    "options": {
                        "awslogs-group": self._ecs_node_log_group,
                        "awslogs-region": self._region,
                        "awslogs-stream-prefix": name,
                    },
                },
            },
        }
        if timeout_seconds and int(timeout_seconds) >= 60:
            kwargs["timeout"] = {"attemptDurationSeconds": int(timeout_seconds)}

        response = self._batch.register_job_definition(**kwargs)
        arn = str(response.get("jobDefinitionArn") or "")
        logger.info(
            "Registered Batch job definition for aws_batch node",
            extra={
                "pipeline_id": pipeline_id,
                "node_alias": node.alias,
                "job_definition": name,
                "revision": response.get("revision"),
                "vcpus": vcpus,
                "memory": memory,
                "gpus": gpus,
                "image_uri": image_uri,
            },
        )
        return arn

    def _deregister_job_definition(self, job_definition_arn: str) -> None:
        """Deregister a Batch job definition revision, ignoring already-inactive."""
        try:
            self._batch.deregister_job_definition(jobDefinition=job_definition_arn)
        except ClientError as exc:
            message = str(exc)
            if "INACTIVE" in message or "not found" in message.lower():
                logger.debug("Batch job definition already inactive: %s", job_definition_arn)
            else:
                raise

    def _deregister_task_definition(self, task_definition_arn: str) -> None:
        """Deregister one task-definition revision, ignoring not-found/INACTIVE."""
        try:
            self._ecs.deregister_task_definition(taskDefinition=task_definition_arn)
        except ClientError as exc:
            message = str(exc)
            if exc.response["Error"]["Code"] in (
                "ClientException",
                "InvalidParameterException",
            ) and ("Unable to describe task definition" in message or "INACTIVE" in message):
                logger.debug("Task definition already gone/inactive: %s", task_definition_arn)
            else:
                raise

    # ------------------------------------------------------------------
    # Private helpers — resource deletion (idempotent)
    # ------------------------------------------------------------------

    def _delete_lambda(self, function_arn: str) -> None:
        """Delete a Lambda function, ignoring ResourceNotFoundException.

        Also the uniform node-teardown entrypoint: every caller (undeploy,
        graph-removal cleanup, rollback tracking) holds the manifest/tracked
        ARN, and for an ``ecs_fargate`` node that ARN is an ECS task
        definition. Branching HERE — on the unmistakable ARN shape — keeps a
        task-definition ARN from ever reaching ``lambda:DeleteFunction`` (which
        would surface as a confusing validation error) without teaching each of
        the four call sites about node execution tiers.
        """
        if ":task-definition/" in function_arn:
            self._deregister_task_definition(function_arn)
            return
        if ":job-definition/" in function_arn:
            # aws_batch node: the analogue of the task-definition branch above.
            self._deregister_job_definition(function_arn)
            return
        # The manifest holds the QUALIFIED ARN (``…:function:{name}:{version}``)
        # because the ASL pins the version it ran. DeleteFunction given a
        # qualified ARN deletes only that version and leaves ``$LATEST`` — and so
        # the function — behind, which is how a deleted 35-node pipeline left 34
        # functions on a dev account. Delete the function itself.
        function_ref = _unqualified_function_ref(function_arn)
        try:
            self._lambda.delete_function(FunctionName=function_ref)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                logger.debug("Lambda already deleted: %s", function_ref)
            else:
                raise
        # Lambda never deletes a function's log group with the function, and
        # ``apply_log_retention`` creates it up front, so without this every
        # deleted node left an empty, never-expiring log group.
        self._delete_lambda_log_group(function_ref.rsplit(":", 1)[-1])

    def _delete_lambda_log_group(self, function_name: str) -> None:
        """Delete ``/aws/lambda/{function_name}`` (idempotent, best-effort)."""
        if not function_name:
            return
        log_group = f"/aws/lambda/{function_name}"
        try:
            self._logs.delete_log_group(logGroupName=log_group)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code not in ("ResourceNotFoundException", "ResourceNotFound"):
                logger.warning(
                    "Could not delete node log group",
                    extra={"log_group": log_group, "error_code": code},
                )

    def _delete_state_machine(self, sfn_arn: str) -> None:
        """Delete a Step Functions state machine, ignoring not-found."""
        try:
            self._sfn.delete_state_machine(stateMachineArn=sfn_arn)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "StateMachineDoesNotExist":
                logger.debug("SFN already deleted: %s", sfn_arn)
            else:
                raise

    def _delete_iam_role(self, role_name: str) -> None:
        """Delete an IAM role after detaching policies, ignoring not-found."""
        try:
            # Detach managed policies first
            paginator = self._iam.get_paginator("list_attached_role_policies")
            for page in paginator.paginate(RoleName=role_name):
                for policy in page.get("AttachedPolicies", []):
                    self._iam.detach_role_policy(
                        RoleName=role_name,
                        PolicyArn=policy["PolicyArn"],
                    )
            # Delete inline policies
            inline_paginator = self._iam.get_paginator("list_role_policies")
            for page in inline_paginator.paginate(RoleName=role_name):
                for policy_name in page.get("PolicyNames", []):
                    self._iam.delete_role_policy(
                        RoleName=role_name,
                        PolicyName=policy_name,
                    )
            self._iam.delete_role(RoleName=role_name)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "NoSuchEntity":
                logger.debug("IAM role already deleted: %s", role_name)
            else:
                raise

    def _delete_sqs_queue(self, queue_arn: str) -> None:
        """Delete an SQS queue by ARN, ignoring not-found."""
        # Extract queue name from ARN to get URL
        # ARN format: arn:aws:sqs:region:account:queue-name
        parts = queue_arn.split(":")
        if len(parts) < 6:
            logger.warning("Invalid SQS ARN: %s", queue_arn)
            return
        queue_name = parts[-1]
        try:
            resp = self._sqs.get_queue_url(QueueName=queue_name)
            self._sqs.delete_queue(QueueUrl=resp["QueueUrl"])
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code in (
                "AWS.SimpleQueueService.NonExistentQueue",
                "QueueDoesNotExist",
            ):
                logger.debug("SQS queue already deleted: %s", queue_arn)
            else:
                raise

    def _delete_eventbridge_rule(self, rule_name: str, event_bus_name: str | None = None) -> None:
        """Delete an EventBridge rule and its targets, ignoring not-found.

        ``event_bus_name`` is NOT optional in practice — every rule this
        provisioner creates lives on the deployment's CUSTOM bus (see
        :meth:`_create_eventbridge_rule`, which passes ``EventBusName``), and
        ``DeleteRule`` without it targets the DEFAULT bus. Omitting it therefore
        raised ``ResourceNotFoundException`` for a rule that plainly existed,
        which this method's own not-found branch then logged as "already
        deleted" — so every trigger rule survived undeploy AND rollback, kept
        matching events, and was still delivering into a deleted pipeline's
        queue. It defaults to ``None`` only so an existing caller with a bare
        name is not silently rewritten to a different bus; callers that hold the
        rule ARN should pass the bus from it.
        """
        kwargs: dict[str, Any] = {}
        if event_bus_name:
            kwargs["EventBusName"] = event_bus_name
        try:
            # Remove targets first
            targets_resp = self._events.list_targets_by_rule(Rule=rule_name, **kwargs)
            target_ids = [t["Id"] for t in targets_resp.get("Targets", [])]
            if target_ids:
                self._events.remove_targets(Rule=rule_name, Ids=target_ids, **kwargs)
            self._events.delete_rule(Name=rule_name, **kwargs)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                logger.debug("EventBridge rule already deleted: %s", rule_name)
            else:
                raise

    # ------------------------------------------------------------------
    # Resource naming helpers (delegates to PipelinesService.ResourceNaming)
    # ------------------------------------------------------------------

    def _pipeline_sfn_name(self, pipeline_id: str) -> str:
        # Step Functions state machine names are capped at 80 chars. The name
        # embeds the pipeline's friendly name (slugified, truncated to fit) so
        # it is identifiable in the console, while ALWAYS preserving the
        # ``{prefix}-{env}-pipeline-`` head (the IAM execution/API policies scope
        # per-pipeline access by that glob) and a trailing pipeline-id uid (for
        # uniqueness + create/update/delete idempotency).
        return build_pipeline_resource_name(
            self._resource_prefix,
            self._environment,
            "pipeline",
            pipeline_id,
            self._pipeline_name,
            max_length=STEP_FUNCTIONS_NAME_MAX_LENGTH,
        )

    def _pipeline_lambda_name(self, pipeline_id: str, node_alias: str) -> str:
        # Lambda function names are capped at 64 chars. The friendly name is
        # slugified into the middle and the node alias is kept as the trailing
        # discriminator; the shared builder preserves the ``{prefix}-{env}-pipe``
        # head and the pipeline uid, truncating only the friendly slug when the
        # total would overflow.
        return build_pipeline_resource_name(
            self._resource_prefix,
            self._environment,
            "pipe",
            pipeline_id,
            self._pipeline_name,
            node_alias,
            max_length=LAMBDA_FUNCTION_NAME_MAX_LENGTH,
        )

    def _pipeline_role_name(self, pipeline_id: str) -> str:
        # IAM role names are capped at 64 chars. IAM permits a wider charset,
        # but the shared alphanumeric set is a safe subset and keeps the name
        # consistent with the other per-pipeline resources.
        return build_pipeline_resource_name(
            self._resource_prefix,
            self._environment,
            "pipe-role",
            pipeline_id,
            self._pipeline_name,
            max_length=IAM_ROLE_NAME_MAX_LENGTH,
        )

    #: Suffix that marks the per-tenant trigger role. A per-pipeline name cannot end
    #: with it: build_pipeline_resource_name puts nothing but the pipeline uid and the
    #: caller's own suffix after the friendly slug.
    TENANT_TRIGGER_ROLE_SUFFIX = "tenant-trigger"

    def tenant_trigger_role_name(self, tenant_id: str) -> str:
        """The tenant's shared trigger role — ``{prefix}-{env}-pipe-role-{h}-tenant-trigger``.

        ``{h}`` is a SHA-256 prefix of the tenant id: deterministic, charset-safe and
        fixed-length whatever the tenant id looks like (a hex-tail uid, as pipelines
        use, could collide for tenant ids that share hex characters). Keeps the
        ``pipe-role`` infix for the same reason as :meth:`_trigger_role_name`: the
        deploy worker's IAM grant, ``PassRole`` and the derived bucket's allowlist
        all match ``{prefix}-{env}-pipe-role-*``.
        """
        digest = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:12]
        name = (
            f"{self._resource_prefix}-{self._environment}-pipe-role-"
            f"{digest}-{self.TENANT_TRIGGER_ROLE_SUFFIX}"
        )
        if len(name) > IAM_ROLE_NAME_MAX_LENGTH:
            raise ValueError(f"tenant trigger role name exceeds IAM's 64 characters: {name}")
        return name

    @classmethod
    def is_tenant_trigger_role(cls, role_name_or_arn: str) -> bool:
        """True for the shared per-tenant trigger role, which no single pipeline owns."""
        return role_name_or_arn.rsplit("/", 1)[-1].endswith(f"-{cls.TENANT_TRIGGER_ROLE_SUFFIX}")

    def _trigger_role_name(self, pipeline_id: str) -> str:
        """The LEGACY per-pipeline trigger role — ``…-pipe-role-{slug}-{uid}-trigger``.

        No longer created (see :meth:`create_trigger_role`). Kept so a redeploy can
        find and remove the role a pipeline deployed before the change still has.

        Keeps the ``pipe-role`` infix on purpose: the deploy worker's IAM grant
        (``IAMRoleManagement`` / ``PassRole`` in ``pipelines_service_stack``) and
        the derived bucket's tenant-isolation allowlist both match
        ``{prefix}-{env}-pipe-role-*``, so a name outside that shape could not be
        created, passed to Lambda, or (were it ever needed) write a proxy.
        """
        return build_pipeline_resource_name(
            self._resource_prefix,
            self._environment,
            "pipe-role",
            pipeline_id,
            self._pipeline_name,
            "trigger",
            max_length=IAM_ROLE_NAME_MAX_LENGTH,
        )

    def _pipeline_queue_name(self, pipeline_id: str) -> str:
        return build_pipeline_resource_name(
            self._resource_prefix,
            self._environment,
            "pipe",
            pipeline_id,
            self._pipeline_name,
            "trigger",
            max_length=SQS_QUEUE_NAME_MAX_LENGTH,
        )

    def _pipeline_fifo_queue_name(self, pipeline_id: str) -> str:
        """The ordered stage's FIFO queue: the standard name built 5 shorter, + ``.fifo``.

        So the name with its suffix stays within SQS's 80 characters, and the
        ``{prefix}-{env}-pipe-`` head (the trigger role's and the sweeper's glob) holds.
        """
        return (
            build_pipeline_resource_name(
                self._resource_prefix,
                self._environment,
                "pipe",
                pipeline_id,
                self._pipeline_name,
                "trigger",
                max_length=SQS_QUEUE_NAME_MAX_LENGTH - len(self.FIFO_SUFFIX),
            )
            + self.FIFO_SUFFIX
        )

    def _pipeline_fifo_dlq_name(self, pipeline_id: str) -> str:
        """The FIFO queue's dead-letter queue, which SQS requires to be FIFO too."""
        return (
            build_pipeline_resource_name(
                self._resource_prefix,
                self._environment,
                "pipe",
                pipeline_id,
                self._pipeline_name,
                "trigger-dlq",
                max_length=SQS_QUEUE_NAME_MAX_LENGTH - len(self.FIFO_SUFFIX),
            )
            + self.FIFO_SUFFIX
        )

    def _pipeline_dlq_name(self, pipeline_id: str) -> str:
        return build_pipeline_resource_name(
            self._resource_prefix,
            self._environment,
            "pipe",
            pipeline_id,
            self._pipeline_name,
            "trigger-dlq",
            max_length=SQS_QUEUE_NAME_MAX_LENGTH,
        )

    def _pipeline_step_dlq_name(self, pipeline_id: str) -> str:
        """Per-pipeline step-failure DLQ name (self-contained to the pipeline).

        Distinct from the trigger DLQ: this one holds TERMINAL step failures
        (class-routed), created at deploy and torn down on undeploy with the
        rest of the pipeline's resources.
        """
        return build_pipeline_resource_name(
            self._resource_prefix,
            self._environment,
            "pipe",
            pipeline_id,
            self._pipeline_name,
            "step-dlq",
            max_length=SQS_QUEUE_NAME_MAX_LENGTH,
        )

    def _pipeline_trigger_lambda_name(self, pipeline_id: str) -> str:
        return build_pipeline_resource_name(
            self._resource_prefix,
            self._environment,
            "pipe",
            pipeline_id,
            self._pipeline_name,
            "trigger",
            max_length=LAMBDA_FUNCTION_NAME_MAX_LENGTH,
        )

    def _pipeline_rule_name(self, pipeline_id: str, trigger_index: int, rule_id: str = "") -> str:
        # EventBridge rule names are capped at 64 chars. The trigger index is
        # kept as the trailing discriminator after the uid so a redeploy
        # resolves the same name for every rule (create/delete stay in sync).
        # A multi-rule trigger appends its rule_id (the condition id) after the
        # index, so adding/removing one condition touches exactly one rule.
        suffixes = [str(trigger_index)] + ([rule_id] if rule_id else [])
        return build_pipeline_resource_name(
            self._resource_prefix,
            self._environment,
            "pipe-rule",
            pipeline_id,
            self._pipeline_name,
            *suffixes,
            max_length=EVENTBRIDGE_RULE_NAME_MAX_LENGTH,
        )

    def _pipeline_target_id(self, target_index: int = 0) -> str:
        # EventBridge target IDs must be unique within a rule and stay <= 64
        # chars. The rule name already scopes the pipeline, so the target id just
        # needs to be short and distinct per target. A small random token gives
        # headroom for rules that carry several targets in future (each target
        # gets its own id) while keeping the id well under the limit — the old
        # "{rule_name}-target" scheme reached 65 chars for a 5-char prefix and
        # PutTargets rejected it. remove-then-put clears stale ids on redeploy,
        # so a non-deterministic id is safe and never accumulates duplicates.
        return f"t{target_index}-{uuid.uuid4().hex[:6]}"

    # ------------------------------------------------------------------
    # Trigger config extraction
    # ------------------------------------------------------------------

    @staticmethod
    def _extract_trigger_configs(trigger_nodes: list[NodeConfig]) -> list[TriggerConfig]:
        """Extract TriggerConfig from trigger node configurations."""
        configs: list[TriggerConfig] = []
        for node in trigger_nodes:
            cfg = node.configuration
            trigger = TriggerConfig(
                trigger_type=cfg.get("trigger_type", "eventbridge"),
                event_pattern=cfg.get("event_pattern"),
                schedule_expression=cfg.get("schedule_expression"),
                max_concurrent_executions=trigger_node_cap(cfg),
            )
            configs.append(trigger)
        return configs
