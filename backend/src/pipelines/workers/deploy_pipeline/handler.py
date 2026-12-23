"""Deploy Pipeline Worker — unified deploy / undeploy / test dispatcher.

The Deploy Lambda is the single control plane for every destructive
pipeline lifecycle transition. It owns the four-tier provisioning flow
(IAM → Lambdas → Step Functions → Triggers), the reverse-dependency
undeploy flow, and the ephemeral test-execution flow. Each entry point
shares the same optimistic-lock discipline — the API layer rotates the
pipeline's ``version_token`` before async-invoking the Deploy Lambda, and
this module uses ``PipelineRepository.conditional_update_status`` to
acquire the lock atomically. Stale invocations exit silently.

Event contract::

    {"action": "deploy",    "pipeline_id": ..., "tenant_id": ..., "version_token": ...}
    {"action": "undeploy",  "pipeline_id": ..., "tenant_id": ..., "version_token": ...,
                            "final_status": "deleted" | "draft"}
    {"action": "test",      "pipeline_id": ..., "tenant_id": ...,
                            "test_payload": {...}, "start_from": str|None,
                            "stop_at": str|None, "timeout_seconds": int}

Unknown actions raise :class:`DeployError` with code ``PIPE_DISPATCH`` so
the outer observability layer can key on a stable, machine-readable error
code.

Covers:
    * Action dispatcher.
    * Deploy flow.
    * Undeploy flow.
    * Test flow.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import time
import uuid
from collections.abc import Callable
from typing import Any

from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import (
    ENV_FACES_UNATTENDED_IDENTITIES,
    background_middleware,
    compute_sizing,
    feature_enabled,
)
from shared_utilities.config_utils import get_env
from shared_utilities.custom_tags import merge_custom_tags
from shared_utilities.event_routing import may_match_classic_produced
from shared_utilities.events import publish_detail
from shared_utilities.runtime_registry import split_event_rule_arn

try:
    from _provision_lambdas_parallel import DeployError, provision_lambdas_parallel
    from integration_bindings import (
        PipelineBindings,
        build_policy,
        refuse_secret_placeholders,
        resolve_bindings,
    )
    from step_sizing import sizing_keys, step_definition
except ImportError:
    from ._provision_lambdas_parallel import DeployError, provision_lambdas_parallel
    from .integration_bindings import (
        PipelineBindings,
        build_policy,
        refuse_secret_placeholders,
        resolve_bindings,
    )
    from .step_sizing import sizing_keys, step_definition

__all__ = [
    "DeployError",
    "_NodeDefEntry",
    "deploy_pipeline",
    "handler",
    "test_pipeline",
    "undeploy_pipeline",
]

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Environment variables
# ---------------------------------------------------------------------------

PIPELINES_TABLE = os.environ.get("PIPELINES_TABLE", "")
EXECUTIONS_TABLE = os.environ.get("EXECUTIONS_TABLE", "")
# Compound-trigger state. Injected into every trigger Lambda's
# env; the deploy worker itself never reads the table.
TRIGGER_STATE_TABLE = os.environ.get("TRIGGER_STATE_TABLE", "")
#: Deploy-config setting forwarded to every trigger worker.
MAX_SEGMENT_ROW_FANOUT = os.environ.get("MAX_SEGMENT_ROW_FANOUT", "500")
REGION = os.environ.get("AWS_REGION", "us-east-1")
ACCOUNT_ID = os.environ.get("ACCOUNT_ID", "")
PERMISSIONS_BOUNDARY_ARN = os.environ.get("PERMISSIONS_BOUNDARY_ARN", "")
# Naming inputs are REQUIRED (no fallback): a silently-wrong prefix/environment
# would provision every per-pipeline resource under a name nothing else can
# find. Fails at cold start so the misconfiguration is impossible to miss.
RESOURCE_PREFIX = get_env("RESOURCE_PREFIX", required=True)
ENVIRONMENT = get_env("ENVIRONMENT", required=True)
EVENT_BUS_NAME = os.environ.get("EVENT_BUS_NAME", "")
#: The EventsV2 bus ARN, or "" (classic only, or a Region without EventsV2).
EVENT_BUS_ARN = (
    os.environ.get("EVENT_BUS_ARN", "")
    if ":event-busv2/" in os.environ.get("EVENT_BUS_ARN", "")
    else ""
)
NODES_TABLE = os.environ.get("NODES_TABLE", "")
CONTENT_BUCKET = os.environ.get("CONTENT_BUCKET", "")
RUNTIME_DATA_BUCKET = os.environ.get("RUNTIME_DATA_BUCKET", "")
# Retention (days) applied to each provisioned node/trigger Lambda log group.
# Same value the API Lambda reports on the step-logs response, so the retention
# in force and the retention reported cannot diverge. 0 / unset / unparseable
# means leave the log groups at Lambda's implicit "never expire".
try:
    STEP_LOG_RETENTION_DAYS = int(os.environ.get("STEP_LOG_RETENTION_DAYS", "0"))
except ValueError:
    STEP_LOG_RETENTION_DAYS = 0
# Step Functions execution logging. Attaching a loggingConfiguration is the one
# part of provisioning that can fail CreateStateMachine itself, so it stays
# switchable from deployment config: set false to restore the pre-logging deploy
# path without a code rollback. Off means step lifecycle lands only via
# execution_event_processor (on execution-status change) instead of per-step.
SFN_LOGGING_ENABLED = os.environ.get("SFN_LOGGING_ENABLED", "true").strip().lower() not in (
    "false",
    "0",
    "no",
)
# Subscription-filter destination: the sfn_events_ingest worker. Empty means the
# per-pipeline log group is still created and retained (readable in the console)
# but nothing is subscribed to it.
SFN_EVENTS_INGEST_FN_ARN = os.environ.get("SFN_EVENTS_INGEST_FN_ARN", "")
# Managed derived-media bucket (CloudFront-served). Passed into every pipeline's
# trigger Lambda env so it flows down the SFN context to producer nodes
# (MediaConvert proxy finalize copies the proxy here as origin=managed).
DERIVED_BUCKET = os.environ.get("DERIVED_BUCKET", "")
NODE_ARTIFACT_BUCKET = os.environ.get("RUNTIME_DATA_BUCKET", "") or os.environ.get(
    "CONTENT_BUCKET", ""
)
NODE_MIDDLEWARE_PYTHON_LAYER_ARN = os.environ.get("NODE_MIDDLEWARE_PYTHON_LAYER_ARN", "")
NODE_MIDDLEWARE_JS_LAYER_ARN = os.environ.get("NODE_MIDDLEWARE_JS_LAYER_ARN", "")
SHARED_UTILS_LAYER_ARN = os.environ.get("SHARED_UTILS_LAYER_ARN", "")
# AWS-managed Lambda Powertools (Python) layer — attached to every Python node
# Lambda + the trigger Lambda. Powertools is never bundled into a node artifact
# or a custom layer; it is the AWS-published managed layer.
POWERTOOLS_LAYER_ARN = os.environ.get("POWERTOOLS_LAYER_ARN", "")
# Architecture every node Lambda is provisioned on, and therefore the only
# architecture a manifest-declared layer ARN is looked up for. Fixed
# rather than configurable: the node artifacts and container images are all built
# arm64, so a node running x86_64 could not use them anyway.
NODE_LAYER_ARCHITECTURE = "arm64"
# The canonical base URL for internal calls, injected into every node Lambda.
PLATFORM_API_BASE_URL = os.environ.get("PLATFORM_API_BASE_URL", "")
# --- Legacy per-service URL vars: NODE-LAMBDA COMPATIBILITY ONLY -------------
# The deployment derives all of these from PLATFORM_API_BASE_URL and injects
# them here so published node versions under extensions/**/<version>/ — which
# are immutable artifacts pinned to these names — keep resolving. They disagree
# about what they append (the middleware clients add "/v1/...", the catalog and
# integration clients add a bare path), which is exactly why new node versions
# must use the middleware's service_urls helper instead. Retire these once no
# supported node version reads them.
ASSET_SERVICE_URL = os.environ.get("ASSET_SERVICE_URL", "")
MODELS_SERVICE_URL = os.environ.get("MODELS_SERVICE_URL", "")
INDEXES_SERVICE_URL = os.environ.get("INDEXES_SERVICE_URL", "")
INTEGRATIONS_SERVICE_URL = os.environ.get("INTEGRATIONS_SERVICE_URL", "")
MEDIACONVERT_ENDPOINT_URL = os.environ.get("MEDIACONVERT_ENDPOINT_URL", "")
MEDIACONVERT_EXECUTION_ROLE_ARN = os.environ.get("MEDIACONVERT_EXECUTION_ROLE_ARN", "")
# 2.4.0: the pipeline queue (its concurrent-feed budget is what lets smart crop run).
MEDIACONVERT_QUEUE_ARN = os.environ.get("MEDIACONVERT_QUEUE_ARN", "")
# --- ECS Fargate node tier (all CDK-owned, from PipelinesServiceStack) -------
# The shared dispatcher Lambda every ecs_fargate node's SFN state invokes with
# .waitForTaskToken. Empty when the environment has no ECS node tier; deploying
# a pipeline containing an ecs_fargate node then fails with PIPE_ECS_UNCONFIGURED
# rather than silently compiling a placeholder ARN into the state machine.
ECS_DISPATCHER_FN_ARN = os.environ.get("ECS_DISPATCHER_FN_ARN", "")
# Roles + log group baked into each registered node task definition.
NODE_TASK_EXECUTION_ROLE_ARN = os.environ.get("NODE_TASK_EXECUTION_ROLE_ARN", "")
ECS_NODE_LOG_GROUP = os.environ.get("ECS_NODE_LOG_GROUP", "")
# AWS Batch GPU node tier (aws_batch execution pattern). Empty when the
# environment has not enabled it; the provisioner then refuses aws_batch nodes
# with a clear error instead of registering a job definition nothing can run.
BATCH_JOB_QUEUE_ARN = os.environ.get("BATCH_JOB_QUEUE_ARN", "")
# Pending-jobs DynamoDB table — async-wait nodes (wait-for-async-job) write the
# task-token record here so the completion router can resume the paused SFN.
# Without this, the node falls back to the literal "pending-jobs" default and
# writes to the wrong (nonexistent) table.
PENDING_JOBS_TABLE = os.environ.get("PENDING_JOBS_TABLE", "")


# ---------------------------------------------------------------------------
# Node Lambda provisioning helpers
# ---------------------------------------------------------------------------


def _resolve_node_layer_arns(layer_names: list[str], runtime: str) -> list[str]:
    """Resolve manifest-declared layer NAMES to ARNs via SSM.

    Names rather than ARNs is the manifest contract, because an ARN carries an
    account, a region and a version. Resolution therefore happens here, at
    provision time, against the path the platform already publishes:
    ``/{prefix}/{env}/layers/{name}/python{ver}/{arch}/arn``.

    An unresolvable name yields an EMPTY STRING in the returned list rather than
    being skipped — ``middleware_layer_arns`` then raises. Filtering here would
    make the missing layer indistinguishable from a node that declared nothing.

    Node Lambdas are provisioned arm64, so the architecture is fixed; the Python
    version comes from the runtime string (``python3.13`` → ``3.13``).
    """
    if not layer_names:
        return []

    resource_prefix = get_env("RESOURCE_PREFIX", required=True)
    environment = get_env("ENVIRONMENT", required=True)
    python_version = runtime.removeprefix("python") or "3.13"
    import boto3 as _boto3  # noqa: PLC0415 — lazy, matching the other SSM readers here

    ssm_client = _boto3.client("ssm", region_name=os.environ.get("AWS_REGION", REGION))

    resolved: list[str] = []
    for name in layer_names:
        parameter = (
            f"/{resource_prefix}/{environment}/layers/{name}"
            f"/python{python_version}/{NODE_LAYER_ARCHITECTURE}/arn"
        )
        value = ""
        try:
            response = ssm_client.get_parameter(Name=parameter)
            value = (response.get("Parameter", {}) or {}).get("Value") or ""
        except Exception as exc:  # noqa: BLE001 — any failure is an unresolved layer
            logger.warning(
                "Could not resolve node layer ARN",
                extra={"layer": name, "parameter": parameter, "error": str(exc)},
            )
        # A placeholder ARN means the layer stack deployed but CodeBuild has not
        # published yet. Attaching it would fail CreateFunction with a confusing
        # "layer not found"; treating it as unresolved produces an error that names
        # the layer and says why.
        if "PLACEHOLDER" in value:
            logger.warning(
                "Node layer ARN is still the pre-build placeholder",
                extra={"layer": name, "parameter": parameter},
            )
            value = ""
        resolved.append(value)
    return resolved


def _layer_arns_for_runtime(
    runtime: str, node_layers: list[str] | None = None, node_type: str = ""
) -> list[str]:
    """Return the Lambda layer ARNs appropriate for ``runtime``.

    Thin wrapper around the central pure function
    :func:`infra.node_runtime.middleware_layer_arns` that resolves
    ARNs from the module-level environment variables.

    Python nodes get the Python node-middleware layer + shared-utilities +
    the AWS-managed Lambda Powertools layer. Node.js nodes get the JS
    node-middleware layer. Unknown runtimes return an empty list (no layers
    attached).

    ``node_layers`` are the manifest-declared layer NAMES, resolved to
    ARNs here and appended after the middleware. The pure function raises on an
    unresolved name or on exceeding Lambda's five-layer ceiling — deliberately, so
    a dropped layer can never become a first-invocation ImportError.
    """
    from infra.node_runtime import middleware_layer_arns  # noqa: PLC0415

    return middleware_layer_arns(
        runtime,
        python_layer_arn=NODE_MIDDLEWARE_PYTHON_LAYER_ARN,
        js_layer_arn=NODE_MIDDLEWARE_JS_LAYER_ARN,
        shared_utils_layer_arn=SHARED_UTILS_LAYER_ARN,
        powertools_layer_arn=POWERTOOLS_LAYER_ARN,
        node_layer_arns=_resolve_node_layer_arns(list(node_layers or []), runtime),
        node_type=node_type,
    )


def _node_service_env() -> dict[str, str]:
    """Return the service-level env vars to inject into every node Lambda.

    Only keys with non-empty values are included so that empty strings
    don't shadow node-side defaults or cause accidental overrides.
    """
    candidates: dict[str, str] = {
        # Canonical base URL — what new node versions read via the middleware's
        # service_urls helper.
        "PLATFORM_API_BASE_URL": PLATFORM_API_BASE_URL,
        # Legacy per-service names, same origin, kept for published node
        # versions pinned to them (see the module-level note).
        "ASSET_SERVICE_URL": ASSET_SERVICE_URL,
        "MODELS_SERVICE_URL": MODELS_SERVICE_URL,
        "INDEXES_SERVICE_URL": INDEXES_SERVICE_URL,
        "INTEGRATIONS_SERVICE_URL": INTEGRATIONS_SERVICE_URL,
        "CONTENT_BUCKET": CONTENT_BUCKET,
        "EVENT_BUS_NAME": EVENT_BUS_NAME,
        # EventsV2: the middleware and ctx.events publish here when it is a V2 ARN.
        # Without it every node published classic, which kept every consumer of
        # node events (lineage, step IO, realtime) on the classic bus.
        "EVENT_BUS_ARN": EVENT_BUS_ARN,
        "RUNTIME_DATA_BUCKET": RUNTIME_DATA_BUCKET,
        # Managed derived-media bucket — the proxy-finalize node falls back to this
        # env when the SFN context omits derived_bucket (robust copy-to-Derived).
        "DERIVED_BUCKET": DERIVED_BUCKET,
        "MEDIACONVERT_ENDPOINT_URL": MEDIACONVERT_ENDPOINT_URL,
        "MEDIACONVERT_EXECUTION_ROLE_ARN": MEDIACONVERT_EXECUTION_ROLE_ARN,
        "MEDIACONVERT_QUEUE_ARN": MEDIACONVERT_QUEUE_ARN,
        # Async-wait nodes register their task-token record here so the
        # completion router can resume the paused SFN execution.
        "PENDING_JOBS_TABLE": PENDING_JOBS_TABLE,
        # Step reuse: the middleware reads and advances the asset-centric replay
        # pointers here (REPLAY#STEP# rows). Only nodes the compiler gave a
        # `replay` block touch it; the role grant is tenant-scoped.
        "EXECUTIONS_TABLE": EXECUTIONS_TABLE,
        # Naming inputs for node middleware and nodes that reconstruct
        # resource names by convention (e.g. invoke-pipeline resolves child
        # trigger queues; medialake_node_core.replay partitions the
        # replay-pointer keyspace by ENV#{environment}). Both are strict
        # module constants (no fallback) — see the top of this file.
        "RESOURCE_PREFIX": RESOURCE_PREFIX,
        "ENVIRONMENT": ENVIRONMENT,
        # Deployment feature flags, forwarded from THIS worker's own env.
        #
        # A node reads its flag from `os.environ` and treats absent as off, so a
        # flag that is not forwarded is indistinguishable from one turned off —
        # and every face node was reading it absent. On a deployment this meant:
        # `face-name` scored 195 clusters and named none of them
        # (`FACES_CELEBRITY_NAMING_ENABLED`), `face-suggest` would emit no
        # candidates at all (`FACES_SUGGESTION_ENABLED`), and `face-resolve`
        # raised at entry (`FACES_UNATTENDED_IDENTITIES`) — three pipelines
        # broken by one missing propagation, two of them silently. Turning the
        # flags on in deployment config had no effect because the values stopped
        # here, on the worker that provisions the nodes.
        #
        # Forwarded rather than re-read from config: this worker's env IS the
        # deployment's answer, and a second source would be a second thing to
        # keep in step. `"false"` is a non-empty string and so survives the
        # filter below — a node's env states the deployment's position either
        # way instead of leaving it to be inferred from absence.
        **_feature_flag_env(),
    }
    return {k: v for k, v in candidates.items() if v}


#: Deployment feature flags a provisioned node Lambda may read. Every one of these is
#: consumed by at least one node in `extensions/nodes/`; the stack sets them on this
#: worker (`PipelinesServiceStack`), and this list is what carries them the last hop.
NODE_FEATURE_FLAGS: tuple[str, ...] = (
    "FACES_ENABLED",
    "FACES_SUGGESTION_ENABLED",
    "FACES_AUTO_ACCEPT_MATCHES",
    "FACES_ENROLLMENT_ENABLED",
    "FACES_UNATTENDED_IDENTITIES",
    "FACES_CELEBRITY_NAMING_ENABLED",
    "SHOTS_ENABLED",
)


def _feature_flag_env() -> dict[str, str]:
    """This worker's feature flags, for injection into the nodes it provisions.

    Unset flags come back as ``""`` and are dropped by the non-empty filter in
    :func:`_node_service_env`, which is the single place that rule lives — an empty string
    injected into a node's env would shadow a node-side default with a value that reads as
    neither on nor off.
    """
    return {name: os.environ.get(name, "") for name in NODE_FEATURE_FLAGS}


def _trigger_metrics_namespace() -> str:
    """CloudWatch metrics namespace for per-pipeline trigger Lambdas.

    Always deployment-scoped: ``{prefix}-{environment}/Pipelines``. A bare
    shared namespace would merge metrics from every deployment in the account,
    so an explicit ``POWERTOOLS_METRICS_NAMESPACE`` on the deploy worker is
    only honoured when it already carries the deployment stem.
    """
    stem = f"{RESOURCE_PREFIX}-{ENVIRONMENT}"
    override = os.environ.get("POWERTOOLS_METRICS_NAMESPACE", "")
    if override and stem in override:
        return override
    return f"{stem}/Pipelines"


def _deploy_max_workers() -> int:
    """Tier-2 parallel-provisioning fan-out width.

    Defaults to 10 (the AWS Lambda concurrent ``CreateFunction`` ceiling per
    account) and is tunable via the ``DEPLOY_MAX_WORKERS`` env var for
    accounts with a raised quota. Clamped to ``[1, 50]`` so a mis-set value
    can neither stall the deploy (0 workers) nor hammer the control plane.
    """
    try:
        value = int(os.environ.get("DEPLOY_MAX_WORKERS", "10"))
    except (TypeError, ValueError):
        return 10
    return max(1, min(value, 50))


def _deploy_max_retries() -> int:
    """Max attempts per Lambda control-plane call during Tier-2 fan-out.

    Defaults to 3, tunable via the ``DEPLOY_MAX_RETRIES`` env var. Clamped to
    ``[1, 10]`` to keep a mis-set value from disabling retries or wedging the
    deploy in an unbounded backoff loop.
    """
    try:
        value = int(os.environ.get("DEPLOY_MAX_RETRIES", "3"))
    except (TypeError, ValueError):
        return 3
    return max(1, min(value, 10))


# ---------------------------------------------------------------------------
# Lazy singletons — dependency-injectable for tests
# ---------------------------------------------------------------------------


def _get_repository(override: Any = None) -> Any:
    """Return a :class:`PipelineRepository` bound to ``PIPELINES_TABLE``."""
    if override is not None:
        return override
    from infra.repositories import PipelineRepository

    return PipelineRepository(PIPELINES_TABLE)


def _get_execution_repository(override: Any = None) -> Any:
    """Return an :class:`ExecutionRepository` bound to ``EXECUTIONS_TABLE``."""
    if override is not None:
        return override
    from infra.repositories import ExecutionRepository

    return ExecutionRepository(EXECUTIONS_TABLE)


def _get_provisioner(override: Any = None) -> Any:
    """Return a :class:`PipelineProvisioner` with module-level config."""
    if override is not None:
        return override
    from infra.provisioner import PipelineProvisioner

    return PipelineProvisioner(
        region=REGION,
        account_id=ACCOUNT_ID,
        permissions_boundary_arn=PERMISSIONS_BOUNDARY_ARN or None,
        resource_prefix=RESOURCE_PREFIX,
        environment=ENVIRONMENT,
        # Enables tenant-scoped S3 statements on per-pipeline roles
        # (enforced at the identity layer).
        runtime_data_bucket=RUNTIME_DATA_BUCKET or None,
        step_log_retention_days=STEP_LOG_RETENTION_DAYS,
        sfn_logging_enabled=SFN_LOGGING_ENABLED,
        sfn_events_ingest_arn=SFN_EVENTS_INGEST_FN_ARN or None,
        ecs_execution_role_arn=NODE_TASK_EXECUTION_ROLE_ARN or None,
        ecs_node_log_group=ECS_NODE_LOG_GROUP or None,
        batch_job_queue_arn=BATCH_JOB_QUEUE_ARN or None,
        trigger_routes=_trigger_routes(),
        mediaconvert_execution_role_arn=MEDIACONVERT_EXECUTION_ROLE_ARN or None,
    )


def _trigger_routes() -> Any:
    """EventsV2 subscribers / Scheduler schedules for trigger routes, from env.

    ``None`` when neither is wired (a Region without EventsV2 and an environment
    without the CDK schedule group): every route then stays a classic rule.
    """
    from infra.trigger_routes import (  # noqa: PLC0415 — lazy (test-light)
        TriggerRoutes,
        trigger_route_config_from_env,
    )

    config = trigger_route_config_from_env(dict(os.environ))
    if not (config.subscribers_enabled or config.scheduler_enabled):
        return None
    return TriggerRoutes(config, region=REGION)


def _route_kind(arn: str) -> str:
    from infra.trigger_routes import route_kind  # noqa: PLC0415

    return route_kind(arn)


def _routes_need_migration(
    provisioner: Any, manifest: Any, trigger_configs: list[Any] | None = None
) -> bool:
    """Whether ``manifest`` holds a classic rule this environment would now replace.

    Only EventsV2 makes a classic rule obsolete: every recorded classic rule is an
    EVENT rule, because a classic schedule rule on the app bus never deployed
    (``PutRule`` refuses a schedule on a custom bus — defect P-1). So in a Region
    without EventsV2, where Scheduler alone is wired, classic event rules are the
    correct route and must not force every redeploy.

    A rule whose pattern can match a classic-produced event (connector functions,
    pipeline nodes; ``shared_utilities.event_routing``) stays a classic rule on
    EventsV2 too, so it is not a migration. With ``trigger_configs`` the check is
    per pattern: a migration exists only if some pattern would now be a
    subscriber. Without them every classic rule counts (the conservative answer).
    """
    routes = getattr(provisioner, "_routes", None)
    if manifest is None or routes is None or not routes.config.subscribers_enabled:
        return False
    has_classic = any(
        arn and _route_kind(arn) == "rule"
        for trig in manifest.triggers.values()
        for arn in trig.all_rule_arns()
    )
    if not has_classic or trigger_configs is None:
        return has_classic
    movable = [
        spec
        for config in trigger_configs
        for spec in config.rule_specs()
        if not may_match_classic_produced(spec.event_pattern)
    ]
    if not movable:
        return False
    recorded_subscribers = sum(
        1
        for trig in manifest.triggers.values()
        for arn in trig.all_rule_arns()
        if arn and _route_kind(arn) == "subscriber"
    )
    return recorded_subscribers < len(movable)


def _delete_superseded_routes(
    provisioner: Any,
    *,
    previous: Any,
    current_route_arns: set[str],
    pipeline_id: str,
) -> None:
    """Delete the previous manifest's routes that the new manifest does not hold."""
    if previous is None:
        return
    for trig in previous.triggers.values():
        for arn in trig.all_rule_arns():
            if not arn or arn in current_route_arns:
                continue
            try:
                provisioner.delete_trigger_route(arn)
                logger.info(
                    "Deleted superseded trigger route",
                    extra={"pipeline_id": pipeline_id, "route": arn},
                )
            except Exception:  # noqa: BLE001 — registered for the sweeper; never fail a deploy
                logger.exception(
                    "Could not delete a superseded trigger route",
                    extra={"pipeline_id": pipeline_id, "route": arn},
                )


def _resolve_resource_slug(repo: Any, provisioner: Any, pipeline: Any) -> str:
    """Return the pipeline's frozen resource slug, freezing it on first deploy.

    The slug — not the live display name — goes into every per-pipeline resource
    name, so renaming a pipeline never moves its resources. Resolution order:

    1. the persisted ``resource_slug`` (the normal case after the first deploy);
    2. for a pipeline deployed before slugs were persisted, the slug its state
       machine was actually named with — its current display name may have been
       renamed since, and rebuilding names from that would miss the live Lambdas
       and roles;
    3. otherwise (never deployed) the sanitized display name.

    Cases 2 and 3 are written back write-once, and the stored value wins, so
    concurrent deploys agree.
    """
    if pipeline.resource_slug is not None:
        return pipeline.resource_slug

    from shared_utilities.resource_naming import pipeline_resource_slug  # noqa: PLC0415

    manifest = pipeline.resource_manifest or {}
    deployed_sfn_arn = pipeline.state_machine_arn or manifest.get("sfn_arn") or ""
    slug = provisioner.infer_resource_slug(pipeline.pipeline_id, deployed_sfn_arn)
    if slug is None:
        slug = pipeline_resource_slug(pipeline.name or "")
    try:
        slug = repo.ensure_resource_slug(pipeline.tenant_id, pipeline.pipeline_id, slug)
    except Exception:  # noqa: BLE001 — never strand a locked deploy on bookkeeping
        # The deploy lock is already held, so raising here would leave the row in
        # `provisioning` with no failure event. Proceed with the derived slug; the
        # next deploy re-derives the same value (from the state machine once it
        # exists) and persists it.
        logger.warning(
            "Could not persist resource slug; continuing with derived slug",
            extra={"pipeline_id": pipeline.pipeline_id, "resource_slug": slug},
            exc_info=True,
        )
        return slug
    pipeline.resource_slug = slug
    return slug


def _get_sfn_generator(override: Any = None) -> Any:
    """Return an :class:`SfnDefinitionGenerator`."""
    if override is not None:
        return override
    from infra.sfn_generator import SfnDefinitionGenerator

    # The bus is baked into the definition: a tolerated step failure publishes
    # StepFailureHandled from the state machine (one generator, so the change-hash
    # and the deployed definition agree).
    return SfnDefinitionGenerator(
        event_bus_name=EVENT_BUS_NAME or None, event_bus_arn=EVENT_BUS_ARN or None
    )


def _get_events_client(override: Any = None) -> Any:
    """Return a boto3 EventBridge client used to publish domain events."""
    if override is not None:
        return override
    import boto3

    return boto3.client("events", region_name=REGION)


# ---------------------------------------------------------------------------
# Helpers — hashing / time / node definitions
# ---------------------------------------------------------------------------


def _now_epoch() -> int:
    """Return the current POSIX epoch (seconds)."""
    return int(time.time())


def _function_name(arn: str) -> str:
    """The unqualified function name in a Lambda function ARN.

    Pipeline node ARNs are published-version ARNs (``...:function:<name>:<n>``).
    The teardown registry must hold the bare name: ``DeleteFunction`` on
    ``<name>:<n>`` deletes only that version and leaves the function, and
    ``/aws/lambda/<name>:<n>`` is not a log group name at all.
    """
    return arn.split(":function:")[-1].split(":")[0]


def _register_runtime_resources(
    *,
    tenant_id: str,
    pipeline_id: str,
    role_arn: str,
    sfn_arn: str,
    lambda_arns: dict[str, str],
    trigger_resources: Any,
    user_id: str,
    sfn_log_group: str = "",
    trigger_role_arn: str = "",
) -> None:
    """Record runtime-created resources in the pipelines table for teardown.

    Best-effort: failures here must never fail a deploy. The records are read
    by the DeprovisionStack sweeper on ``cdk destroy`` to delete resources that
    CloudFormation does not manage (per-pipeline IAM role, Lambdas, SFN, queues,
    EventBridge rules).
    """
    if not PIPELINES_TABLE:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        registry = RuntimeResourceRegistry(table_name=PIPELINES_TABLE, region=REGION)

        def _reg(resource_type, physical_id, arn="", **extra):
            if not physical_id:
                return
            registry.register(
                tenant_id=tenant_id,
                service="pipelines",
                resource_type=resource_type,
                physical_id=physical_id,
                arn=arn,
                region=REGION,
                account_id=ACCOUNT_ID,
                parent_entity_id=pipeline_id,
                created_by=user_id,
                **extra,
            )

        # IAM roles — record the permissions boundary so the sweeper can clear it.
        # Both the node role and the trigger's own role: an
        # unregistered role holding the CloudFormation-managed boundary makes the
        # boundary policy undeletable and blocks `cdk destroy` (AGENTS.md).
        for arn in (role_arn, trigger_role_arn):
            if arn:
                _reg(
                    ResourceType.IAM_ROLE,
                    arn.split("/")[-1],
                    arn=arn,
                    permissions_boundary_arn=PERMISSIONS_BOUNDARY_ARN,
                )

        # State machine — physical id is the ARN for SFN deletion.
        if sfn_arn:
            _reg(ResourceType.STATE_MACHINE, sfn_arn, arn=sfn_arn)

        # SFN vended log group. Registered like the Lambda log groups so the
        # DeprovisionStack sweeper removes it on teardown — CloudFormation does
        # not own it, and deleting it also removes its subscription filter.
        # Ordered ahead of the state machine by DELETION_ORDER (log_group 15 <
        # state_machine 50), which is correct: the writer goes last.
        if sfn_log_group:
            _reg(ResourceType.LOG_GROUP, sfn_log_group)

        # Lambdas — physical id is the unqualified function name (derived from ARN).
        # ecs_fargate nodes appear in the same alias→ARN map with their task
        # definition ARN; registered under their own type so the sweeper
        # deregisters them (an unregistered ACTIVE family would let RunTask
        # resurrect a torn-down node and keeps referencing the node IAM roles).
        for arn in (lambda_arns or {}).values():
            if arn and ":function:" in arn:
                fn_name = _function_name(arn)
                _reg(ResourceType.LAMBDA, fn_name, arn=arn)
                _reg(ResourceType.LOG_GROUP, f"/aws/lambda/{fn_name}")
            elif arn and ":task-definition/" in arn:
                # Physical id is family:revision — what DeregisterTaskDefinition
                # takes, and it starts with {prefix}-{env}- so the sweeper's IAM
                # name-glob covers it. No per-node log group: ECS nodes share
                # the CDK-owned cluster log group.
                _reg(ResourceType.ECS_TASK_DEFINITION, arn.split("/")[-1], arn=arn)
            elif arn and ":job-definition/" in arn:
                # aws_batch node — same reasoning as the task definition: an
                # orphaned ACTIVE job definition lets SubmitJob resurrect a
                # torn-down node and keeps referencing the node IAM roles.
                _reg(ResourceType.BATCH_JOB_DEFINITION, arn.split("/")[-1], arn=arn)

        # Trigger resources (queue, dlq, trigger lambda, esm, rules).
        if trigger_resources is not None:
            queue_arn = getattr(trigger_resources, "queue_arn", "") or ""
            dlq_arn = getattr(trigger_resources, "dlq_arn", "") or ""
            trigger_lambda_arn = getattr(trigger_resources, "trigger_lambda_arn", "") or ""
            esm_uuid = getattr(trigger_resources, "esm_uuid", "") or ""
            # The ordered stage: the FIFO queue, its FIFO DLQ and the
            # gate's mapping are runtime resources like the standard ones. The queue
            # physical id is the name with its ``.fifo`` suffix (GetQueueUrl takes it
            # whole), which still starts with ``{prefix}-{env}-``.
            fifo_queue_arn = getattr(trigger_resources, "fifo_queue_arn", "") or ""
            fifo_dlq_arn = getattr(trigger_resources, "fifo_dlq_arn", "") or ""
            fifo_esm_uuid = getattr(trigger_resources, "fifo_esm_uuid", "") or ""
            for q_arn in (queue_arn, dlq_arn, fifo_queue_arn, fifo_dlq_arn):
                if q_arn:
                    _reg(ResourceType.SQS_QUEUE, q_arn.split(":")[-1], arn=q_arn)
            if trigger_lambda_arn and ":function:" in trigger_lambda_arn:
                trig_fn = _function_name(trigger_lambda_arn)
                _reg(ResourceType.LAMBDA, trig_fn, arn=trigger_lambda_arn)
                _reg(ResourceType.LOG_GROUP, f"/aws/lambda/{trig_fn}")
            for mapping_uuid in (esm_uuid, fifo_esm_uuid):
                if mapping_uuid:
                    _reg(ResourceType.EVENT_SOURCE_MAPPING, mapping_uuid)
            # EventBridge rules. The bus MUST be recorded: these rules live on the
            # deployment's custom bus, whose ARN form is rule/{bus}/{rule}. The
            # previous `split("rule/")[-1]` recorded "{bus}/{rule}" as the rule
            # name with no bus at all, so the sweeper deleted neither — it asked
            # the DEFAULT bus for a rule name that cannot exist, got
            # ResourceNotFoundException, and counted it as already gone.
            for rule_arn in getattr(trigger_resources, "rule_arns", []) or []:
                if not rule_arn:
                    continue
                kind = _route_kind(rule_arn)
                if kind == "subscriber":
                    # Physical id is the ARN: DeleteSubscriber takes nothing else.
                    _reg(ResourceType.EVENTSV2_SUBSCRIBER, rule_arn, arn=rule_arn)
                elif kind == "schedule":
                    from infra.trigger_routes import split_schedule_arn  # noqa: PLC0415

                    group, name = split_schedule_arn(rule_arn)
                    _reg(
                        ResourceType.SCHEDULER_SCHEDULE,
                        name,
                        arn=rule_arn,
                        extra={"group_name": group},
                    )
                else:
                    bus_name, rule_name = split_event_rule_arn(rule_arn)
                    _reg(
                        ResourceType.EVENTBRIDGE_RULE,
                        rule_name,
                        arn=rule_arn,
                        extra={"event_bus_name": bus_name},
                    )
    except Exception as exc:  # noqa: BLE001 — registration is best-effort
        logger.warning(
            "Failed to register runtime resources for teardown",
            extra={"pipeline_id": pipeline_id, "error": str(exc)},
        )


def _deregister_runtime_resources(
    *,
    tenant_id: str,
    pipeline_id: str,
    manifest: Any,
) -> None:
    """Remove runtime-resource registry records for a pipeline (best-effort).

    Called on undeploy/delete so the DeprovisionStack sweeper does not later
    attempt to delete resources that are already gone.
    """
    if not PIPELINES_TABLE or manifest is None:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        registry = RuntimeResourceRegistry(table_name=PIPELINES_TABLE, region=REGION)

        def _dereg(resource_type, physical_id):
            if not physical_id:
                return
            registry.deregister(
                tenant_id=tenant_id,
                service="pipelines",
                resource_type=resource_type,
                physical_id=physical_id,
            )

        if manifest.iam_role_arn:
            _dereg(ResourceType.IAM_ROLE, manifest.iam_role_arn.split("/")[-1])
        # The tenant's shared trigger role stays registered: other pipelines still
        # run as it, and the sweeper must still find it on stack teardown.
        trigger_role = getattr(manifest, "trigger_role_arn", "")
        if trigger_role and not _is_tenant_trigger_role(trigger_role):
            _dereg(ResourceType.IAM_ROLE, trigger_role.split("/")[-1])
        if manifest.sfn_arn:
            _dereg(ResourceType.STATE_MACHINE, manifest.sfn_arn)
        if getattr(manifest, "sfn_log_group", ""):
            _dereg(ResourceType.LOG_GROUP, manifest.sfn_log_group)
        for entry in manifest.lambdas.values():
            arn = getattr(entry, "arn", "")
            if arn and ":function:" in arn:
                fn_name = _function_name(arn)
                _dereg(ResourceType.LAMBDA, fn_name)
                _dereg(ResourceType.LOG_GROUP, f"/aws/lambda/{fn_name}")
            elif arn and ":task-definition/" in arn:
                # Must agree with _register_runtime_resources: family:revision.
                _dereg(ResourceType.ECS_TASK_DEFINITION, arn.split("/")[-1])
            elif arn and ":job-definition/" in arn:
                _dereg(ResourceType.BATCH_JOB_DEFINITION, arn.split("/")[-1])
        if manifest.sqs_queue_arn:
            _dereg(ResourceType.SQS_QUEUE, manifest.sqs_queue_arn.split(":")[-1])
        if manifest.sqs_dlq_arn:
            _dereg(ResourceType.SQS_QUEUE, manifest.sqs_dlq_arn.split(":")[-1])
        _deregister_ordered_stage(_dereg, ResourceType, manifest)
        if manifest.trigger_lambda_arn and ":function:" in manifest.trigger_lambda_arn:
            trig_fn = _function_name(manifest.trigger_lambda_arn)
            _dereg(ResourceType.LAMBDA, trig_fn)
            _dereg(ResourceType.LOG_GROUP, f"/aws/lambda/{trig_fn}")
        if getattr(manifest, "esm_uuid", ""):
            _dereg(ResourceType.EVENT_SOURCE_MAPPING, manifest.esm_uuid)
        for trig in manifest.triggers.values():
            arns = trig.all_rule_arns() if hasattr(trig, "all_rule_arns") else [trig.arn]
            for arn in arns:
                if not arn:
                    continue
                # Must agree with _register_runtime_resources, which keys a rule's
                # SK on the BARE rule name (via the shared splitter), a
                # subscriber's on its ARN and a schedule's on its name.
                kind = _route_kind(arn)
                if kind == "subscriber":
                    _dereg(ResourceType.EVENTSV2_SUBSCRIBER, arn)
                elif kind == "schedule":
                    from infra.trigger_routes import split_schedule_arn  # noqa: PLC0415

                    _dereg(ResourceType.SCHEDULER_SCHEDULE, split_schedule_arn(arn)[1])
                elif getattr(trig, "trigger_type", "") == "eventbridge":
                    _dereg(ResourceType.EVENTBRIDGE_RULE, split_event_rule_arn(arn)[1])
    except Exception as exc:  # noqa: BLE001 — deregistration is best-effort
        logger.warning(
            "Failed to deregister runtime resources",
            extra={"pipeline_id": pipeline_id, "error": str(exc)},
        )


def _deregister_ordered_stage(dereg: Any, resource_type: Any, manifest: Any) -> None:
    """Deregister a manifest's ordered stage (FIFO queue, FIFO DLQ, gate mapping)."""
    for queue_arn in (
        getattr(manifest, "fifo_queue_arn", ""),
        getattr(manifest, "fifo_dlq_arn", ""),
    ):
        if queue_arn:
            dereg(resource_type.SQS_QUEUE, queue_arn.split(":")[-1])
    if getattr(manifest, "fifo_esm_uuid", ""):
        dereg(resource_type.EVENT_SOURCE_MAPPING, manifest.fifo_esm_uuid)


def _deregister_ordered_runtime_resources(
    *, tenant_id: str, pipeline_id: str, manifest: Any
) -> None:
    """Deregister only a manifest's ordered stage (best-effort, like the full form)."""
    if not PIPELINES_TABLE or manifest is None:
        return
    try:
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        registry = RuntimeResourceRegistry(table_name=PIPELINES_TABLE, region=REGION)

        def _dereg(resource_type, physical_id):
            if physical_id:
                registry.deregister(
                    tenant_id=tenant_id,
                    service="pipelines",
                    resource_type=resource_type,
                    physical_id=physical_id,
                )

        _deregister_ordered_stage(_dereg, ResourceType, manifest)
    except Exception as exc:  # noqa: BLE001 — deregistration is best-effort
        logger.warning(
            "Failed to deregister the retired ordered trigger stage",
            extra={"pipeline_id": pipeline_id, "error": str(exc)},
        )


def _delete_ordered_stage(provisioner: Any, manifest: Any, record_error: Any) -> None:
    """Delete a manifest's ordered stage: the gate's mapping first, then both queues.

    Best-effort per resource, like the rest of teardown (``record_error(kind, id,
    exc)`` collects what failed). Used by undeploy and by a redeploy whose pipeline
    no longer has an ordered trigger.
    """
    fifo_queue_arn = getattr(manifest, "fifo_queue_arn", "")
    if fifo_queue_arn and manifest.trigger_lambda_arn:
        try:
            provisioner.delete_event_source_mapping(
                function_name=manifest.trigger_lambda_arn, queue_arn=fifo_queue_arn
            )
        except Exception as exc:  # noqa: BLE001 — best-effort
            record_error("event_source_mapping", fifo_queue_arn, exc)
    for queue_arn in (fifo_queue_arn, getattr(manifest, "fifo_dlq_arn", "")):
        if queue_arn:
            try:
                provisioner._delete_sqs_queue(queue_arn)  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001 — best-effort
                record_error("sqs_queue", queue_arn, exc)


def _now_iso() -> str:
    """Return the current UTC time as an ISO-8601 ``Z`` string."""
    from datetime import UTC, datetime

    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _NodeDefEntry(dict):
    """Dict subclass that also exposes a ``connections`` attribute.

    ``validate_connections()`` accesses node definitions via ``getattr``
    (e.g. ``getattr(node_def, 'connections', None)``), while the rest of
    the deploy handler accesses them as plain dicts (``node_def['artifact_s3_uri']``).
    This wrapper satisfies both access patterns.
    """

    connections: Any  # NodeConnections | None

    def __init__(self, mapping: dict[str, Any], connections: Any = None) -> None:
        super().__init__(mapping)
        self.connections = connections


def _parse_connections(raw: dict[str, Any] | None) -> Any:
    """Parse a raw connections dict into a ``NodeConnections`` Pydantic model.

    Returns ``None`` when the input is empty or missing so that
    ``validate_connections()`` gracefully skips the node.
    """
    if not raw:
        return None
    try:
        from nodes.domain.models import NodeConnections  # noqa: PLC0415

        return NodeConnections.model_validate(raw)
    except Exception:  # noqa: BLE001 — graceful fallback
        return None


# Node sizing comes from the node version's typed ``compute`` block
# (shared_utilities.compute_sizing). The profile table and the
# Lambda clamp that used to live here moved there unchanged, so the node catalog
# serves the same sizing this worker provisions. These wrappers add the worker's log
# lines and shape the result as the provisioning entry reads it.


def _positive_int(raw: Any) -> int | None:
    """``raw`` as a positive int, or ``None``. DynamoDB numerics arrive as Decimal."""
    if raw is None or raw == "":
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _resolve_node_sizing(catalog_item: dict[str, Any], *, node_type: str = "") -> dict[str, Any]:
    """The provisioning entry's sizing keys, from the item's ``compute`` block.

    A Lambda (and the Lambda behind a task-token or approval step) gets
    ``memory_mb``, ``timeout_s`` and ``ephemeral_storage_mb``, clamped to Lambda's
    limits; ``wait-for-async-job`` declares a 7,200 s deadline, which is its Step
    Functions task timeout, so its Lambda gets the 900 s ceiling. An AgentCore node's
    Lambda is the default profile with the node's timeout. A Fargate node gets the
    task's ``cpu_units``, ``memory_mb`` and ``ephemeral_storage_gb``; a Batch node its
    ``vcpus``, ``memory_mb`` and ``gpu_count``. A block that does not parse falls back
    to the default Lambda sizing with a warning: a stale catalog row should degrade a
    node, not block every deploy in the account.
    """
    raw = catalog_item.get("compute")
    try:
        node_compute = compute_sizing.parse_compute(raw) if raw else None
    except ValueError as exc:
        logger.warning(
            "Unreadable node compute block; falling back to the default Lambda sizing",
            extra={"node_type": node_type, "compute": raw, "error": str(exc)},
        )
        raw = node_compute = None
    keys = sizing_keys(raw)
    if isinstance(node_compute, compute_sizing.LambdaCompute):
        requested = (
            node_compute.memory_mb,
            node_compute.timeout_seconds,
            node_compute.ephemeral_mb,
        )
        applied = (keys["memory_mb"], keys["timeout_s"], keys["ephemeral_storage_mb"])
        if any(r is not None and r != a for r, a in zip(requested, applied, strict=True)):
            logger.info(
                "Node sizing clamped to Lambda limits",
                extra={
                    "node_type": node_type,
                    "requested": dict(
                        zip(("memory_mb", "timeout_s", "ephemeral_mb"), requested, strict=True)
                    ),
                    "applied": dict(
                        zip(("memory_mb", "timeout_s", "ephemeral_mb"), applied, strict=True)
                    ),
                },
            )
    return keys


def _batch_fetch_node_versions(
    node_types: set[str],
    node_versions: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Batch-fetch node version records from the Nodes DynamoDB table.

    Returns a ``node_type -> raw DynamoDB item`` map. Each item includes
    the ``connections`` field with full handle metadata (inputs, outputs,
    types, required, max_connections).

    When ``node_versions`` is provided, the per-version records
    (``NODE#{id}#VERSION#{v}``) are fetched alongside the summary items and
    their ``compute`` block replaces the summary's: a step is sized by the
    version it is pinned to, and the summary describes only the newest one. The pinned version's ``execution_pattern``
    always replaces the summary's, which describes only the newest version.

    Falls back to an empty dict per node type when the table is not
    configured or the record is missing.
    """
    nodes_table = os.environ.get("NODES_TABLE", NODES_TABLE)
    if not nodes_table or not node_types:
        return {}

    node_versions = node_versions or {}
    results: dict[str, dict[str, Any]] = {}
    version_compute: dict[str, dict[str, Any]] = {}
    version_patterns: dict[str, str] = {}
    version_consumes: dict[str, dict[str, Any]] = {}
    version_reuse: dict[str, dict[str, Any]] = {}
    version_max_retries: dict[str, Any] = {}
    version_integration_fields: dict[str, list[dict[str, Any]]] = {}
    version_service_identities: dict[str, str] = {}
    version_state: dict[str, dict[str, Any]] = {}
    version_parameters: dict[str, list[dict[str, Any]]] = {}
    version_retired: dict[str, dict[str, str]] = {}
    # Summary keys + version keys (when the caller knows the versions).
    keys: list[dict[str, dict[str, str]]] = [
        {"PK": {"S": "SYSTEM#NODES"}, "SK": {"S": f"NODE#{nt}"}} for nt in node_types
    ]
    keys.extend(
        {"PK": {"S": "SYSTEM#NODES"}, "SK": {"S": f"NODE#{nt}#VERSION#{v}"}}
        for nt, v in node_versions.items()
        if nt in node_types and v
    )
    # DynamoDB BatchGetItem supports max 100 keys per call.
    for i in range(0, len(keys), 100):
        batch = keys[i : i + 100]
        try:
            # Use the low-level DynamoDB client directly (not via resource.meta.client
            # which applies unwanted transformations to key serialization).
            import boto3 as _boto3_client  # noqa: PLC0415

            ddb_client = _boto3_client.client(
                "dynamodb", region_name=os.environ.get("AWS_REGION", REGION)
            )
            resp = ddb_client.batch_get_item(
                RequestItems={
                    nodes_table: {
                        "Keys": batch,
                    },
                },
            )
            from boto3.dynamodb.types import TypeDeserializer  # noqa: PLC0415

            deserializer = TypeDeserializer()
            for item in resp.get("Responses", {}).get(nodes_table, []):
                # Deserialize DynamoDB typed values to plain Python types.
                flat_item = {k: deserializer.deserialize(v) for k, v in item.items()}
                node_id = flat_item.get("node_id", "")
                if not node_id:
                    continue
                if flat_item.get("entity_type") == "NodeVersion":
                    compute = flat_item.get("compute")
                    if isinstance(compute, dict) and compute:
                        version_compute[node_id] = compute
                    # The compute tier is per-VERSION too. Each version's artifact is
                    # built for exactly one tier: a Lambda image started as a Fargate
                    # task never receives an invocation and hangs until its heartbeat
                    # times out. Reading the summary would move every pipeline pinned
                    # to an older version onto whatever tier the newest one declares
                    # the moment that version is published (audio-normalize 1.1.0
                    # Lambda vs 2.0.0 Fargate).
                    pattern = flat_item.get("execution_pattern")
                    if pattern:
                        version_patterns[node_id] = str(pattern)
                    # The asset contract is per-VERSION (a node can change what it
                    # accepts between versions), so it is read off the version item
                    # like compute — never off the summary, which would pin
                    # every deployed version to whatever the newest one declares.
                    consumes = flat_item.get("consumes")
                    if isinstance(consumes, dict) and consumes:
                        version_consumes[node_id] = consumes
                    # The node's own retry count: per version, like compute.
                    if flat_item.get("max_retries") is not None:
                        version_max_retries[node_id] = flat_item["max_retries"]
                    # Step-reuse identity, fixed when the catalog seeded THIS
                    # version: allow_reuse derives from the version's own
                    # `deterministic`, and the code digest is its artifact's.
                    version_reuse[node_id] = {
                        "version": str(flat_item.get("version") or ""),
                        "allow_reuse": bool(flat_item.get("allow_reuse")),
                        "code_package_digest": str(flat_item.get("code_package_digest") or ""),
                        "runtime": str(flat_item.get("runtime") or ""),
                    }
                    # Per-version for the same reason: which integrations a node
                    # takes, and which hosts each key may go to, can change between
                    # versions, and the deploy grants against exactly these. Declared
                    # in ``parameters`` since R4; a version record written before R4
                    # carries them in ``fields``.
                    declared = flat_item.get("parameters")
                    # The declared parameters are per version too: the compiler fills
                    # each absent setting with ITS version's default.
                    if isinstance(declared, list):
                        version_parameters[node_id] = declared
                    if not isinstance(declared, list):
                        declared = flat_item.get("fields")
                    if isinstance(declared, list):
                        version_integration_fields[node_id] = _integration_field_dicts(declared)
                    # The service identity a pipeline holding this node acts with. Per-version and read off the version item only:
                    # the seeder writes it from the shipped manifest, and nothing
                    # else writes it.
                    identity = flat_item.get("service_identity")
                    if isinstance(identity, str) and identity:
                        version_service_identities[node_id] = identity
                    # The pipeline-state declaration (manifest ``state``) is
                    # per-version like ``consumes``: the compiler bakes it into the
                    # node's context and the role's state grant follows from it.
                    state_decl = flat_item.get("state")
                    if isinstance(state_decl, dict) and state_decl:
                        version_state[node_id] = _plain_numbers(state_decl)
                    # Retired (extensions/nodes/retired.yaml): the seeder marks the
                    # version deprecated with its replacement. Read per version so the
                    # deploy refuses exactly the pin that cannot run (PIPE_036).
                    if flat_item.get("deprecated") and flat_item.get("replaced_by"):
                        version_retired[node_id] = {
                            "version": str(flat_item.get("version") or ""),
                            "replaced_by": str(flat_item["replaced_by"]),
                            "message": str(flat_item.get("deprecation_message") or ""),
                        }
                else:
                    results[node_id] = flat_item
        except Exception as exc:  # noqa: BLE001 — graceful fallback
            logger.warning(
                "batch_get_item failed for Nodes table; connection validation will be skipped",
                extra={
                    "batch_size": len(batch),
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                },
            )

    # The pinned version's sizing is authoritative — it replaces the summary's.
    for node_id, compute in version_compute.items():
        if node_id in results:
            results[node_id]["compute"] = compute

    # The tier always comes from the pinned version (see the loop above).
    # Every consumer of the pattern reads this map: the catalog overlay onto
    # the canvas node, the container-tier alias set, and the provisioner.
    for node_id, pattern in version_patterns.items():
        if node_id in results:
            results[node_id]["execution_pattern"] = pattern

    # Same overlay for the asset contract. Like compute this always
    # wins: the version item is the ONLY place consumes is authored, so a value
    # on the summary item would be a stale copy.
    for node_id, consumes in version_consumes.items():
        if node_id in results:
            results[node_id]["consumes"] = consumes

    for node_id, integration_fields in version_integration_fields.items():
        if node_id in results:
            results[node_id]["integration_fields"] = integration_fields

    for node_id, reuse in version_reuse.items():
        if node_id in results:
            results[node_id]["reuse"] = reuse

    # Always from the pinned version; a summary item never carries either.
    for node_id in results:
        results[node_id].pop("state", None)
    for node_id, state_decl in version_state.items():
        if node_id in results:
            results[node_id]["state"] = state_decl

    for node_id in results:
        results[node_id].pop("service_identity", None)
    for node_id, identity in version_service_identities.items():
        if node_id in results:
            results[node_id]["service_identity"] = identity
    # Kept apart from the summary's ``parameters``, which describe the newest
    # version only (see _version_parameters).
    for node_id, parameters in version_parameters.items():
        if node_id in results:
            results[node_id]["version_parameters"] = parameters

    for node_id, retired in version_retired.items():
        if node_id in results:
            results[node_id]["retired"] = retired

    for node_id, max_retries in version_max_retries.items():
        if node_id in results:
            results[node_id]["max_retries"] = max_retries

    return results


def _refuse_retired_pins(catalog_items: dict[str, dict[str, Any]]) -> None:
    """Raise PIPE_036 when a pinned version is retired; the message names the replacement.

    A retired version calls an API the platform no longer serves, so provisioning it
    would deploy a pipeline that fails on its first run. Save/validate refuse the same
    pin; this covers a pipeline saved before the version was retired.
    """
    from domain.validation import retired_pin_message  # noqa: PLC0415 — lazy import

    problems = [
        retired_pin_message(
            node_type,
            item["retired"]["version"],
            item["retired"]["replaced_by"],
            item["retired"]["message"],
        )
        for node_type, item in sorted(catalog_items.items())
        if item.get("retired")
    ]
    if problems:
        raise DeployError("PIPE_036", "validate", " ".join(problems))


def _integration_field_dicts(fields: Any) -> list[dict[str, Any]]:
    """The ``integration_reference`` descriptors in a manifest's ``parameters``.

    Also accepts a pre-R4 ``fields`` list, which has the same shape for these keys.
    Group children are searched too, so a reference nested in a group still binds.
    """
    if not isinstance(fields, list):
        return []
    found: list[dict[str, Any]] = []
    for f in fields:
        if not isinstance(f, dict):
            continue
        if f.get("type") == "integration_reference":
            found.append(dict(f))
        found.extend(_integration_field_dicts(f.get("children")))
    return found


def _resolve_artifact_from_ssm(
    node_type: str, version: str
) -> tuple[str | None, str | None, str | None, str | None, str, str | None, str | None]:
    """Resolve a node's build outputs from SSM Parameter Store.

    Returns ``(artifact_s3_key, artifact_hash, runtime, image_uri, packaging,
    architecture, handler)``. ``architecture`` (``arm64``/``x86_64``) and
    ``handler`` are the multi-language fields published by
    ``buildspec-pipeline-nodes.yml``; both are ``None`` when a node predates
    them (the provisioner then applies its own defaults — arm64 + a
    runtime-derived handler).
    ``packaging`` is ``"container"`` when the node was built as a container
    image (an ``image-uri`` param is present or ``packaging`` says so), else
    ``"zip"``. The SSM paths follow the pattern:
        /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/artifact-s3-key
        /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/artifact-hash
        /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/runtime
        /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/image-uri
        /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/image-digest
        /{resource_prefix}/{environment}/pipeline-nodes/{node_id}/{version}/packaging

    The ``runtime`` param is written by the node build and is the
    authoritative runtime for the artifact (e.g. ``nodejs24.x``); the Nodes
    catalog summary item does not carry it.
    """
    resource_prefix = os.environ.get("RESOURCE_PREFIX", RESOURCE_PREFIX)
    environment = os.environ.get("ENVIRONMENT", ENVIRONMENT)
    ssm_prefix = f"/{resource_prefix}/{environment}/pipeline-nodes/{node_type}/{version}"

    try:
        import boto3 as _boto3  # noqa: PLC0415

        ssm_client = _boto3.client("ssm", region_name=os.environ.get("AWS_REGION", REGION))
        resp = ssm_client.get_parameters(
            Names=[
                f"{ssm_prefix}/artifact-s3-key",
                f"{ssm_prefix}/artifact-hash",
                f"{ssm_prefix}/runtime",
                f"{ssm_prefix}/architecture",
                f"{ssm_prefix}/handler",
                f"{ssm_prefix}/image-uri",
                f"{ssm_prefix}/image-digest",
                f"{ssm_prefix}/packaging",
            ],
        )
        params = {p["Name"].split("/")[-1]: p["Value"] for p in resp.get("Parameters", [])}
        s3_key = params.get("artifact-s3-key")
        image_uri = params.get("image-uri") or None
        packaging = params.get("packaging") or ("container" if image_uri else "zip")
        # A node must have EITHER a zip artifact key OR a container image URI.
        if not s3_key and not image_uri:
            logger.warning(
                "SSM node artifact not found (neither artifact-s3-key nor image-uri)",
                extra={
                    "node_type": node_type,
                    "version": version,
                    "ssm_prefix": ssm_prefix,
                    "params_found": list(params.keys()),
                    "invalid_params": resp.get("InvalidParameters", []),
                },
            )
        artifact_hash = params.get("artifact-hash", "")
        # Container nodes have no zip hash; use the image digest as the
        # change-detection sha so the diff engine can detect image changes.
        if not artifact_hash and image_uri:
            artifact_hash = params.get("image-digest", "")
        # Strip "sha256:" prefix if present for the code_sha256 field
        if artifact_hash.startswith("sha256:"):
            artifact_hash = artifact_hash[7:]
        runtime = params.get("runtime") or None
        architecture = params.get("architecture") or None
        node_handler = params.get("handler") or None
        return s3_key, artifact_hash, runtime, image_uri, packaging, architecture, node_handler
    except Exception:  # noqa: BLE001 — graceful fallback
        logger.warning(
            "Failed to resolve artifact from SSM",
            extra={"node_type": node_type, "version": version, "ssm_prefix": ssm_prefix},
        )
        return None, None, None, None, "zip", None, None


def _plain_numbers(value: Any) -> Any:
    """``Decimal`` → ``int`` / ``float`` throughout (TypeDeserializer yields Decimals)."""
    from decimal import Decimal  # noqa: PLC0415

    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain_numbers(v) for v in value]
    return value


def _fetch_node_definitions(
    node_types: set[str],
    node_versions: dict[str, str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Return a ``node_type -> definition`` map for the given node types.

    Each entry is a :class:`_NodeDefEntry` (dict subclass) that carries
    both the provisioning metadata (``artifact_s3_uri``, ``code_sha256``,
    ``runtime``, ``memory_mb``, ``timeout_s``) and a parsed
    ``connections`` attribute so that ``validate_connections()`` can
    perform handle-level validation.

    The handler batch-fetches node definition records from the Nodes
    catalog DynamoDB table to obtain connection metadata and version info.
    Artifact S3 keys are resolved from SSM Parameter Store where the
    node build pipeline publishes them.
    """
    if node_versions is None:
        node_versions = {}

    # Batch-fetch node definitions from the Nodes catalog for connection
    # metadata (+ the per-version items whose compute block is authoritative).
    catalog_items = _batch_fetch_node_versions(node_types, node_versions)
    _refuse_retired_pins(catalog_items)

    definitions: dict[str, dict[str, Any]] = {}
    content_bucket = os.environ.get("RUNTIME_DATA_BUCKET", "") or os.environ.get(
        "CONTENT_BUCKET", CONTENT_BUCKET
    )
    for node_type in node_types:
        catalog_item = catalog_items.get(node_type, {})
        raw_connections = catalog_item.get("connections")
        parsed_connections = _parse_connections(raw_connections)

        # Extract version and runtime from catalog item (fallback to defaults)
        version = node_versions.get(node_type) or catalog_item.get("version") or "1.0.0"
        # The catalog summary item lacks runtime; SSM (the build output) is
        # authoritative. Resolved from SSM below alongside the artifact.
        runtime = catalog_item.get("runtime") or "python3.13"
        execution_pattern = catalog_item.get("execution_pattern", "lambda")

        # Trigger nodes and eventbridge-pattern nodes don't have Lambda artifacts
        if execution_pattern == "eventbridge":
            definitions[node_type] = _NodeDefEntry(
                {
                    "artifact_s3_uri": "",
                    "code_sha256": "",
                    "runtime": runtime,
                    "memory_mb": 0,
                    "timeout_s": 0,
                    "version": version,
                    "execution_pattern": execution_pattern,
                    "category": catalog_item.get("category"),
                },
                connections=parsed_connections,
            )
            continue

        # Resolve real artifact + authoritative runtime + packaging from SSM.
        (
            artifact_s3_key,
            artifact_hash,
            ssm_runtime,
            image_uri,
            packaging,
            ssm_architecture,
            ssm_handler,
        ) = _resolve_artifact_from_ssm(node_type, version)
        # SSM runtime (the build output) wins over the catalog default so a
        # JS node is never provisioned under the python3.13 fallback.
        if ssm_runtime:
            runtime = ssm_runtime

        if packaging == "container" and image_uri:
            # Container node: provisioned from the ECR image (PackageType=Image),
            # not an S3 zip. artifact_s3_uri stays empty so the S3 HeadObject
            # pre-flight skips it; code_sha256 carries the image digest.
            artifact_s3_uri = ""
            code_sha256 = artifact_hash or ""
        elif artifact_s3_key:
            artifact_s3_uri = f"s3://{content_bucket}/{artifact_s3_key}"
            code_sha256 = artifact_hash or ""
        else:
            # Fallback: artifact not yet built — deploy will fail at pre-flight
            logger.warning(
                "No SSM artifact found for node; deploy will fail at pre-flight",
                extra={"node_type": node_type, "version": version},
            )
            artifact_s3_uri = ""
            code_sha256 = ""

        # Sizing: catalog profile as the baseline, then the node's own declared
        # timeout / memory / ephemeral overrides, then Lambda's hard limits.
        sizing = _resolve_node_sizing(catalog_item, node_type=node_type)

        definitions[node_type] = _NodeDefEntry(
            {
                "artifact_s3_uri": artifact_s3_uri,
                "code_sha256": code_sha256,
                "runtime": runtime,
                # Sizing from the version's compute block: memory_mb, timeout_s and
                # ephemeral_storage_mb for a Lambda; cpu_units, memory_mb and
                # ephemeral_storage_gb for a Fargate task; vcpus, memory_mb and
                # gpu_count for a Batch job.
                **sizing,
                # The raw block, so each step's override resolves against it
                # (step_sizing.step_definition).
                "compute": catalog_item.get("compute"),
                "version": version,
                "execution_pattern": execution_pattern,
                "category": catalog_item.get("category"),
                "packaging": packaging,
                "image_uri": image_uri or "",
                # Multi-language provisioning. Both may be None for
                # nodes built before these SSM params existed — the provisioner
                # then defaults to arm64 + a runtime-derived handler.
                "architecture": ssm_architecture,
                "handler": ssm_handler,
                # Map processor eligibility — read by the
                # deploy-time map-items validation. Undeclared write_scope
                # ("") means shared_resource and the node is Map-INELIGIBLE.
                "write_scope": catalog_item.get("write_scope", "") or "",
                "map_compatible": catalog_item.get("map_compatible"),
                # Manifest-declared layer NAMES. Resolved to ARNs at
                # provision time; membership was validated at seed time.
                "layers": list(catalog_item.get("layers") or []),
                # The node's declared asset contract (manifest ``consumes``),
                # baked into the compiled ASL so the middleware can resolve the
                # run's subject before the handler runs. Empty for a node that
                # declares nothing — such a node gets no subject resolved.
                "consumes": catalog_item.get("consumes") or {},
                # The node's pipeline-state declaration (manifest ``state``), from
                # the pinned version item. Empty for a node that keeps no state.
                "state": catalog_item.get("state") or {},
                # The attempts a step gets when neither it nor its pipeline sets them.
                # Missing here, every step fell back to 0 retries for unclassified
                # failures, whatever its manifest declared.
                "max_retries": catalog_item.get("max_retries"),
                # The pinned version's step-reuse identity, read off the
                # NodeVersion item by _batch_fetch_node_versions. Compiled into a
                # `replay` block by the generator (see _node_reuse_map).
                "reuse": catalog_item.get("reuse") or {},
                # The node's integration_reference fields (node-credentials): which
                # credentials it takes and the hosts each may be sent to. Bound at
                # deploy by integration_bindings.resolve_bindings.
                # The pinned version's declared parameters: the compiler bakes the
                # default of each one a node's settings leave out into its config.
                "parameters": _version_parameters(catalog_item, version),
                "fields": (
                    catalog_item["integration_fields"]
                    if "integration_fields" in catalog_item
                    else _integration_field_dicts(
                        catalog_item.get("parameters")
                        if isinstance(catalog_item.get("parameters"), list)
                        else catalog_item.get("fields")
                    )
                ),
                # The extra service identity the pipeline's role acts with when it
                # holds this node; "" for every other node.
                "service_identity": str(catalog_item.get("service_identity") or ""),
            },
            connections=parsed_connections,
        )
    return definitions


def _version_parameters(catalog_item: dict[str, Any], version: str) -> list[dict[str, Any]]:
    """The declared ``parameters`` of the version a pipeline pins.

    The version record's when it was read; else the summary's, but only when the summary
    describes that same version. Empty otherwise: a node's settings then reach it as
    stored, with no defaults filled in from another version's manifest.
    """
    declared = catalog_item.get("version_parameters")
    if isinstance(declared, list):
        return declared
    summary = catalog_item.get("parameters")
    if isinstance(summary, list) and str(catalog_item.get("version") or "") == version:
        return summary
    return []


def _apply_catalog_classification(node: Any, node_definitions: dict[str, Any]) -> Any:
    """Overlay the authoritative ``execution_pattern``/``category`` from the catalog.

    The canvas persists every node as ``category="flow"`` /
    ``execution_pattern="lambda"``; SFN state-type selection keys off
    ``execution_pattern`` + ``node_type``, so a ``flow`` node with no
    ``flow_type`` compiles to a no-op ``Pass``. The catalog carries the
    manifest's real values (e.g. ``external-sfn-step`` -> ``task_token``,
    ``update-asset-metadata`` -> ``asset_operations``) — apply them before
    diff/ASL generation so those nodes stop compiling to ``Pass``.
    """
    from domain.models import ExecutionPattern, NodeCategory  # noqa: PLC0415

    defn = node_definitions.get(node.node_type)
    if not defn:
        return node

    updates: dict[str, Any] = {}

    raw_ep = defn.get("execution_pattern")
    if raw_ep:
        try:
            resolved_ep = ExecutionPattern(str(raw_ep))
        except ValueError:
            resolved_ep = None
        if resolved_ep is not None and resolved_ep != node.execution_pattern:
            updates["execution_pattern"] = resolved_ep

    raw_cat = defn.get("category")
    if raw_cat:
        try:
            resolved_cat = NodeCategory(str(raw_cat))
        except ValueError:
            resolved_cat = None
        if (
            resolved_cat is not None
            and resolved_cat != NodeCategory.TRIGGER
            and resolved_cat != node.category
        ):
            updates["category"] = resolved_cat

    return node.model_copy(update=updates) if updates else node


def _build_node_version_map(nodes: list[Any]) -> dict[str, str]:
    """Build the ``node_type → version`` map for artifact resolution.

    Artifact resolution (and therefore Lambda code) is keyed by *node type*,
    not by node instance: every instance of a node type in one pipeline shares
    a single resolved artifact. Two instances declaring **different** versions
    of the same node type would silently deploy whichever version happened to
    be seen first (the other instance would run the wrong code — e.g. an
    ``s3-copy`` 1.1.0 prefix-mode node executing the 1.0.0 object-mode
    handler). Fail loudly instead so the graph author pins one version.

    Raises:
        DeployError: PIPE_MIXED_NODE_VERSIONS when two instances of the same
            node type declare different versions.
    """
    node_versions: dict[str, str] = {}
    for n in nodes:
        version = n.version or "1.0.0"
        existing = node_versions.get(n.node_type)
        if existing is not None and existing != version:
            raise DeployError(
                "PIPE_MIXED_NODE_VERSIONS",
                "validate",
                f"Node type '{n.node_type}' is used at conflicting versions "
                f"({existing} and {version}) in one pipeline. All instances "
                "of a node type must pin the same version.",
            )
        node_versions[n.node_type] = version
    return node_versions


#: Node types whose config names an external Step Functions target by registration id.
EXTERNAL_SFN_NODE_TYPES = frozenset({"external-sfn-step"})


def _ensure_external_sfn_targets(nodes: list[Any], tenant_id: str) -> None:
    """Materialise the registration for every external state machine this graph selects.

    The implicit-registry half of external state machine targets: an author picks a state machine by name in
    the canvas, and saving the pipeline is what brings the registration and its
    per-machine IAM statement into existence. An administrator reviews and revokes
    afterwards (``DELETE /integrations/sfn-targets/{id}``), which withdraws the
    permission along with the row.

    Never raises, and never fails the deploy — see
    ``IntegrationsGateway.ensure_sfn_target`` for why the contrast with
    ``integration_reference`` resolution is deliberate. The node itself fails closed
    at run time with a message naming the registry, so an unregistered target stays
    diagnosable; a deploy aborted half-way is not.
    """
    target_ids = {
        str(node.configuration.get("target_registration_id") or "").strip()
        for node in nodes
        if node.node_type in EXTERNAL_SFN_NODE_TYPES and isinstance(node.configuration, dict)
    }
    target_ids.discard("")
    if not target_ids:
        return

    from infra.integrations_gateway import get_integrations_gateway  # noqa: PLC0415

    gateway = get_integrations_gateway()
    for target_id in sorted(target_ids):
        try:
            ok, detail = gateway.ensure_sfn_target(tenant_id, target_id)
        except Exception as exc:  # noqa: BLE001 — must never fail the deploy
            ok, detail = False, str(exc)
        if ok:
            logger.info(
                "External SFN target registration ensured",
                extra={"target_id": target_id, "outcome": detail},
            )
        else:
            logger.warning(
                "Could not ensure the external SFN target registration; the deploy "
                "continues and the node will fail closed at run time if it stays "
                "unregistered",
                extra={"target_id": target_id, "reason": detail},
            )


def _is_tenant_trigger_role(role_name_or_arn: str) -> bool:
    """True for the tenant's shared trigger role (``…-tenant-trigger``).

    Mirrors ``PipelineProvisioner.is_tenant_trigger_role`` without importing the
    provisioner module on the teardown path.
    """
    return role_name_or_arn.rsplit("/", 1)[-1].endswith("-tenant-trigger")


def _retire_legacy_trigger_role(
    provisioner: Any, *, tenant_id: str, previous: str, current: str
) -> None:
    """Delete a pipeline's pre-sharing trigger role once it has moved off it.

    Best-effort: a role left behind is still registered, so the deprovision sweeper
    removes it on stack teardown; failing a successful deploy over it would be worse.
    """
    if not previous or previous == current or _is_tenant_trigger_role(previous):
        return
    name = _role_name_from_arn(previous)
    try:
        provisioner._delete_iam_role(name)  # noqa: SLF001
        if not PIPELINES_TABLE:
            return
        from shared_utilities.runtime_registry import (  # noqa: PLC0415
            ResourceType,
            RuntimeResourceRegistry,
        )

        RuntimeResourceRegistry(table_name=PIPELINES_TABLE, region=REGION).deregister(
            tenant_id=tenant_id,
            service="pipelines",
            resource_type=ResourceType.IAM_ROLE,
            physical_id=name,
        )
        logger.info("Retired legacy per-pipeline trigger role", extra={"role_name": name})
    except Exception:  # noqa: BLE001 — best-effort, see docstring
        logger.warning(
            "Could not retire legacy trigger role", extra={"role_name": name}, exc_info=True
        )


def _role_name_from_arn(role_arn: str) -> str:
    """Extract the role name from ``arn:aws:iam::<acct>:role/<name>``."""
    if "/" in role_arn:
        return role_arn.rsplit("/", 1)[-1]
    return role_arn


def _resolve_step_dlq_redrive_arn() -> str:
    """Resolve the shared step-DLQ redrive Lambda ARN from SSM (empty if absent).

    Published by PipelinesServiceStack at
    ``/{prefix}/{env}/pipelines/step-dlq-redrive-arn``. When absent (older
    deploys) the per-pipeline queue is still created; it just has no event-driven
    consumer wired until the next deploy after the stack ships.
    """
    resource_prefix = os.environ.get("RESOURCE_PREFIX", RESOURCE_PREFIX)
    environment = os.environ.get("ENVIRONMENT", ENVIRONMENT)
    ssm_path = f"/{resource_prefix}/{environment}/pipelines/step-dlq-redrive-arn"
    try:
        import boto3 as _boto3  # noqa: PLC0415

        ssm_client = _boto3.client("ssm", region_name=os.environ.get("AWS_REGION", REGION))
        resp = ssm_client.get_parameter(Name=ssm_path)
        return resp.get("Parameter", {}).get("Value", "") or ""
    except Exception as exc:  # noqa: BLE001 — additive consumer; degrade to no ESM
        # A missing parameter is the documented older-deploy case. Anything else
        # (AccessDenied above all) leaves every step DLQ without a consumer, so
        # say so: this used to fail silently on every deploy.
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", type(exc).__name__)
        log = logger.info if code == "ParameterNotFound" else logger.warning
        log(
            "Step-DLQ redrive ARN unavailable; the step DLQ gets no consumer",
            extra={"ssm_path": ssm_path, "error_code": code},
        )
        return ""


def _resolve_trigger_artifact_s3_key() -> str:
    """Resolve the trigger Lambda artifact S3 key from SSM Parameter Store.

    Returns the S3 key string, or empty string if not found.
    The SSM path follows the pattern:
        /{resource_prefix}/{environment}/pipeline-trigger/{version}/artifact-s3-key
    """
    resource_prefix = os.environ.get("RESOURCE_PREFIX", RESOURCE_PREFIX)
    environment = os.environ.get("ENVIRONMENT", ENVIRONMENT)
    version = "v1.0.0"  # PipelinesService.TRIGGER_ARTIFACT_VERSION
    ssm_path = f"/{resource_prefix}/{environment}/pipeline-trigger/{version}/artifact-s3-key"

    try:
        import boto3 as _boto3  # noqa: PLC0415

        ssm_client = _boto3.client("ssm", region_name=os.environ.get("AWS_REGION", REGION))
        resp = ssm_client.get_parameter(Name=ssm_path)
        s3_key = resp.get("Parameter", {}).get("Value", "")
        if s3_key:
            logger.info(
                "Resolved trigger artifact from SSM",
                extra={"ssm_path": ssm_path, "s3_key": s3_key},
            )
        return s3_key
    except Exception:  # noqa: BLE001 — graceful fallback
        logger.warning(
            "Failed to resolve trigger artifact from SSM",
            extra={"ssm_path": ssm_path},
        )
        return ""


def _publish_event(
    detail_type: str,
    detail: dict[str, Any],
    *,
    events_client: Any = None,
) -> None:
    """Best-effort EventBridge publish via the shared publisher. Never raises —
    event publish failures must not mask a successful deployment / undeploy.

    ``publish_detail`` stamps the platform envelope (``event_id``,
    ``timestamp``, ``correlation_id``) this worker used to omit and
    logs and counts a rejected entry. An injected ``events_client`` (tests)
    is passed straight through.
    """
    bus_name = os.environ.get("EVENT_BUS_NAME", EVENT_BUS_NAME)
    if not bus_name:
        logger.debug(
            "Skipping event publish — EVENT_BUS_NAME not configured",
            extra={"detail_type": detail_type},
        )
        return
    publish_detail(
        "media-lake.pipelines",
        detail_type,
        detail,
        tenant_id=detail.get("tenant_id"),
        event_bus_name=bus_name,
        client=events_client,
        activity=_declared_activity(detail_type, detail),
    )


def _declared_activity(detail_type: str, detail: dict[str, Any]) -> dict[str, Any] | None:
    """The activity block from the event class's own declaration.

    This worker publishes plain dicts, so the ``activity`` ClassVar on the matching
    ``domain.events`` class is applied here; otherwise the event reaches the Activity
    log with no actor, action or resource. The actor comes from the declared field:
    the worker runs with no request context.
    """
    import domain.events as events  # noqa: PLC0415 — lazy, the worker imports domain lazily

    from shared_utilities.activity import build_activity  # noqa: PLC0415

    cls = getattr(events, detail_type, None)
    spec = getattr(cls, "activity", None)
    if not spec:
        return None
    block = build_activity(spec, detail, prefer_field_actor=True)
    actor = (block or {}).get("actor")
    label = _REQUESTER_LABEL.get()
    if actor and not actor.get("label") and label:
        actor["label"] = label
    return block


#: The requester's display name for this invocation, sent by the API in ``user_label``.
#: The worker runs with no request context, so without it a deploy row names a bare id.
_REQUESTER_LABEL: contextvars.ContextVar[str] = contextvars.ContextVar(
    "deploy_requester_label", default=""
)


@contextlib.contextmanager
def requester_label(event: dict[str, Any]):
    """Hold ``event["user_label"]`` as the actor label of this invocation's events."""
    token = _REQUESTER_LABEL.set(str(event.get("user_label") or "").strip())
    try:
        yield
    finally:
        _REQUESTER_LABEL.reset(token)


def _update_sub_stage(
    repo: Any,
    tenant_id: str,
    pipeline_id: str,
    new_status: str,
    expected_token: str,
) -> None:
    """Advance the deployment sub-stage status; log-and-continue on conflict.

    Sub-stage updates are informational — they surface progress to the
    ``GET /pipelines/{id}`` endpoint. A lost race against the
    API layer or another deploy invocation is handled by the outer
    ``conditional_update_status`` acquired at the top of the flow, so
    we only log here and continue.
    """
    try:
        repo.conditional_update_status(
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            expected_token=expected_token,
            expected_status=new_status,  # unused on success-path; see below
            new_status=new_status,
        )
    except Exception as exc:  # noqa: BLE001 — sub-stage updates are informational
        # A ConditionalCheckFailed here is expected (status did not match
        # ``expected_status``). We intentionally swallow it — the outer
        # lock has already been taken and the sub-stage update is
        # best-effort. Fall back to the unconditional update so the UI
        # still shows sub-stage progress.
        logger.debug(
            "Conditional sub-stage update failed; using unconditional update",
            extra={
                "pipeline_id": pipeline_id,
                "new_status": new_status,
                "error": str(exc),
            },
        )
        try:
            repo.update_status(tenant_id, pipeline_id, new_status)
        except Exception:  # noqa: BLE001 — informational, never raise
            logger.warning(
                "Unconditional sub-stage update failed",
                extra={"pipeline_id": pipeline_id, "new_status": new_status},
            )


def _coerce_deploy_error(exc: BaseException, default_stage: str = "unexpected") -> DeployError:
    """Wrap ``exc`` in :class:`DeployError` unless it already is one."""
    if isinstance(exc, DeployError):
        return exc
    return DeployError(
        "PIPE_PROVISION_GENERIC",
        default_stage,
        str(exc) or exc.__class__.__name__,
    )


def _revert_adopted_node_patch(
    repo: Any, tenant_id: str, pipeline_id: str, adoption: dict[str, Any], reason: str
) -> None:
    """Put an automatically adopted node patch back after a failed redeploy.

    Adoption advances the pin and redeploys without anyone asking. When that
    redeploy fails the live state machine is still the previous definition (the
    tracker rolled the new resources back), so the row must not keep claiming the
    new version: the pipeline would read as running a version it is not, and the
    next adoption event would see the pin already advanced and skip.

    Restores every instance of the adopted node type to ``adoption["from"]`` and
    appends a version-history row saying what was reverted and why. Best-effort,
    like everything on this failure path: never raises.
    """
    node_type = str(adoption.get("node_type") or "")
    previous = str(adoption.get("from") or "")
    attempted = str(adoption.get("to") or "")
    if not node_type or not previous:
        return
    try:
        pipeline = repo.get(tenant_id, pipeline_id)
        if pipeline is None or pipeline.configuration is None:
            return
        instances = [n for n in pipeline.configuration.nodes if n.node_type == node_type]
        moved = [n.instance_id for n in instances if n.version == attempted]
        if not moved:
            return  # already back, or never advanced
        for n in instances:
            n.version = previous
        pipeline.current_version += 1
        repo.update(tenant_id, pipeline)
        repo.create_version(
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            version=pipeline.current_version,
            snapshot={
                "trigger": "node_patch",
                "outcome": "reverted_deploy_failed",
                "node_type": node_type,
                "from": attempted,
                "to": previous,
                "reason": reason[:500],
                "instances": sorted(moved),
                "reverted_at": _now_iso(),
            },
        )
        logger.warning(
            "Reverted an adopted node patch after a failed redeploy",
            extra={
                "pipeline_id": pipeline_id,
                "node_type": node_type,
                "from": attempted,
                "to": previous,
                "instances": sorted(moved),
            },
        )
    except Exception:  # noqa: BLE001 — failure path must never raise
        logger.exception(
            "Could not revert an adopted node patch",
            extra={"pipeline_id": pipeline_id, "node_type": node_type},
        )


def _handle_failure(
    repo: Any,
    tenant_id: str,
    pipeline_id: str,
    exc: BaseException,
    failed_arns: list[str] | None = None,
    *,
    user_id: str = "",
    creator_principal_type: str = "",
    pipeline_name: str = "",
    events_client: Any = None,
) -> None:
    """Persist ``deployment_error``, flip status to ``FAILED``, and emit
    a ``PipelineDeploymentFailed`` event.

    Best-effort: every write here is wrapped in try/except so a failure
    to persist the error does not mask the original exception. The
    EventBridge publish is also best-effort and is skipped silently when
    ``EVENT_BUS_NAME`` is unset (e.g. in unit tests).
    """
    err = _coerce_deploy_error(exc)
    payload: dict[str, Any] = {
        "deployment_error": {
            "code": err.code,
            "stage": err.stage,
            "message": err.message,
            "timestamp": _now_iso(),
        }
    }
    if failed_arns:
        payload["rollback_failed"] = failed_arns
    try:
        repo.update_status(tenant_id, pipeline_id, "failed", payload)
    except Exception:  # noqa: BLE001 — failure-path must never raise
        logger.exception(
            "Failed to persist deployment_error",
            extra={
                "pipeline_id": pipeline_id,
                "error_code": err.code,
                "error_stage": err.stage,
            },
        )

    # Emit PipelineDeploymentFailed for the notifications bridge. Best-
    # effort; never raise from the failure path.
    _publish_event(
        "PipelineDeploymentFailed",
        {
            "pipeline_id": pipeline_id,
            "tenant_id": tenant_id,
            "failed_by": user_id,
            "creator_principal_type": creator_principal_type,
            "pipeline_name": pipeline_name,
            "error_code": err.code,
            "error_stage": err.stage,
            "error_message": err.message,
        },
        events_client=events_client,
    )


# ---------------------------------------------------------------------------
# Deploy
# ---------------------------------------------------------------------------


def _build_artifact_resolver(
    node_definitions: dict[str, dict[str, Any]],
) -> Any:
    """Return an ``(s3_uri, code_sha256)`` resolver for the diff engine."""

    def _resolver(node_type: str) -> tuple[str, str]:
        entry = node_definitions.get(node_type)
        if entry is None:
            raise DeployError(
                "PIPE_NODE_DEF_MISSING",
                "validate",
                f"No node definition for node_type={node_type!r}",
            )
        return (entry["artifact_s3_uri"], entry["code_sha256"])

    return _resolver


def _build_layers_resolver(
    node_definitions: dict[str, dict[str, Any]],
) -> Any:
    """Return a ``node -> [layer_arns]`` resolver for the diff engine.

    Mirrors the provisioning-time layer attachment: resolve the node's
    runtime from its definition, then the middleware layers for that runtime plus
    any manifest-declared layers. Lets the diff detect a platform-layer bump (e.g.
    a node-middleware SDK republish) and force a full reconcile even when
    code/config are unchanged — and, now, a node-declared layer being rebuilt.
    """

    def _resolver(node: Any) -> list[str]:
        entry = node_definitions.get(node.node_type, {})
        runtime = str(entry.get("runtime", "python3.13"))
        return _layer_arns_for_runtime(
            runtime,
            node_layers=list(entry.get("layers") or []),
            node_type=node.node_type,
        )

    return _resolver


def _build_name_resolver(provisioner: Any, pipeline_id: str) -> Any:
    """``node -> function name`` for the diff's rename check, or ``None`` without one."""
    namer = getattr(provisioner, "_pipeline_lambda_name", None)
    if not callable(namer):
        return None
    return lambda node: namer(pipeline_id, node.alias)


def _build_sizing_resolver(
    node_definitions: dict[str, dict[str, Any]],
) -> Any:
    """Return a ``node -> (memory_mb, timeout_s)`` resolver for the diff engine.

    Reads the same ``memory_mb`` / ``timeout_s`` that ``_fetch_node_definitions``
    already resolved from the version's ``compute`` block, so the diff compares the
    desired sizing against what the resource manifest recorded at the last deploy.

    The defaults MUST match the BACKGROUND entry of ``compute_sizing.PROFILE_SIZING`` and
    :class:`LambdaResourceEntry`'s field defaults (1024 / 300). A manifest written
    before those fields were compared reads back as 1024/300, so a node genuinely
    on BACKGROUND compares equal and is not needlessly reconciled, while a node on
    any other profile is picked up exactly once and recorded correctly thereafter.
    """

    def _resolver(node: Any) -> tuple[int, int, int]:
        entry = step_definition(node_definitions.get(node.node_type, {}), node)
        return (
            int(entry.get("memory_mb") or 1024),
            int(entry.get("timeout_s") or 300),
            int(entry.get("ephemeral_storage_mb") or 512),
        )

    return _resolver


def _resolve_integration_grants(
    provisioner: Any,
    pipeline_id: str,
    tenant_id: str,
    nodes: list[Any],
    node_definitions: dict[str, dict[str, Any]],
) -> tuple[PipelineBindings, dict[str, Any] | None]:
    """Resolve every bound integration and build the role's grant for it.

    Returns ``(bindings, policy)``; ``policy`` is ``None`` when nothing is bound.
    Raises :class:`DeployError` on any refusal — see ``integration_bindings``.
    """
    refuse_secret_placeholders(nodes)
    # The provisioner names this deployment's resources, and the Integration Service
    # writes secrets under the same `{prefix}-{env}/` head.
    prefix = getattr(provisioner, "resource_prefix", None)
    environment = getattr(provisioner, "environment", None)
    bindings = resolve_bindings(
        nodes,
        node_definitions,
        tenant_id,
        resource_prefix=prefix if isinstance(prefix, str) and prefix else RESOURCE_PREFIX,
        environment=environment if isinstance(environment, str) and environment else ENVIRONMENT,
    )
    policy = build_policy(
        bindings,
        tenant_id=tenant_id,
        function_arn_for=lambda alias: provisioner.node_function_arn(pipeline_id, alias),
    )
    # A live-source node reads the TAMS integration its connector names, and one
    # pipeline serves every TAMS connector of the tenant, so its grant cannot name
    # integration ids the way a bound field does: it is narrowed by the secret's tags
    # instead, and only for those nodes' own functions.
    live_aliases = _live_source_aliases(nodes, node_definitions)
    if live_aliases:
        statement = provisioner.live_source_secrets_statement(
            pipeline_id, tenant_id=tenant_id, node_aliases=live_aliases
        )
        policy = {
            "Version": "2012-10-17",
            "Statement": [*((policy or {}).get("Statement") or []), statement],
        }
    if bindings:
        logger.info(
            "Resolved integration bindings",
            extra={
                "pipeline_id": pipeline_id,
                "bound_nodes": len(bindings.by_instance),
                "distinct_secrets": len(bindings.secret_arns),
            },
        )
    return bindings, policy


#: The service identity a node manifest declares to have its pipeline act as a
#: live-source node.
LIVE_SOURCE_SERVICE_IDENTITY = "live-source-node"


def _live_source_aliases(
    nodes: list[Any], node_definitions: dict[str, dict[str, Any]]
) -> list[str]:
    """The aliases of the pipeline's nodes whose manifest declares ``live-source-node``."""
    return sorted(
        str(node.alias)
        for node in nodes
        if (node_definitions.get(node.node_type) or {}).get("service_identity")
        == LIVE_SOURCE_SERVICE_IDENTITY
    )


def _build_env_builder(
    pipeline_id: str,
    tenant_id: str,
    node_env: dict[str, dict[str, str]] | None = None,
) -> Any:
    """Return the per-node Lambda environment builder used on config updates.

    Merges the service-level env (``ASSET_SERVICE_URL`` / ``MODELS_SERVICE_URL``
    / bucket names / etc. from :func:`_node_service_env`) with the per-node
    identity vars. Without the service env a recreated/updated node Lambda loses
    its downstream endpoints (e.g. AssetAccessor.resolve fails with "requires an
    asset_service_url"), so every code path that (re)builds a node's env must
    include it — not just the initial provisioner.

    ``node_env`` adds per-node variables — the integration bindings
    (``ML_NODE_INTEGRATIONS``) — so rebinding a node's integration reads to the diff
    engine as the config change it is. A node with none gets no extra key.
    """

    service_env = _node_service_env()
    per_node = node_env or {}

    def _env(node: Any) -> dict[str, Any]:
        return {
            **service_env,
            **per_node.get(node.instance_id, {}),
            "PIPELINE_ID": pipeline_id,
            "TENANT_ID": tenant_id,
            "NODE_INSTANCE_ID": node.instance_id,
            "NODE_TYPE": node.node_type,
            "NODE_ALIAS": node.alias,
        }

    return _env


#: Node type that re-starts its own pipeline (pipeline).
REQUEUE_SELF_NODE_TYPE = "requeue-self"


def _requeue_self_env(
    nodes: list[Any],
    queue_name: Callable[[], str],
    base: dict[str, dict[str, str]] | None = None,
) -> dict[str, dict[str, str]]:
    """``base`` plus ``PIPELINE_TRIGGER_QUEUE_NAME`` for every ``requeue-self`` node.

    The value is this pipeline's own trigger queue, named by the provisioner's
    ``_pipeline_queue_name`` (the same call that created the queue), so it matches
    the queue the deploy made, including after a rename and redeploy. Only
    ``requeue-self`` nodes get it: no other node has a reason to address its own
    pipeline's queue. The node needs no new IAM: ``GetQueueUrl`` and ``SendMessage``
    on ``{prefix}-{env}-pipe-*`` are already in the pipeline role.
    """
    env: dict[str, dict[str, str]] = {k: dict(v) for k, v in (base or {}).items()}
    requeue = [n for n in nodes if getattr(n, "node_type", "") == REQUEUE_SELF_NODE_TYPE]
    if not requeue:
        return env
    name = queue_name()
    for node in requeue:
        env.setdefault(node.instance_id, {})["PIPELINE_TRIGGER_QUEUE_NAME"] = name
    return env


#: Execution patterns whose nodes are containers started by the shared
#: dispatcher and parked on a task token: Fargate tasks and AWS Batch jobs.
#: Both compile to the same SFN state and both carry a non-Lambda resource ARN
#: (task definition / job definition) in the alias→ARN map.
_CONTAINER_TIER_PATTERNS: frozenset[str] = frozenset({"ecs_fargate", "aws_batch"})


def _ecs_fargate_aliases(
    nodes: list[Any],
    node_definitions: dict[str, dict[str, Any]],
) -> set[str]:
    """Aliases of nodes whose catalog definition declares a container tier
    (``ecs_fargate`` or ``aws_batch``).

    Keyed off the CATALOG's execution pattern, not the canvas node's — the
    canvas persists every node as ``execution_pattern="lambda"`` and the
    authoritative overlay happens in ``_apply_catalog_classification``, which
    reads the same ``node_definitions`` this does.
    """
    return {
        node.alias
        for node in nodes
        if str((node_definitions.get(node.node_type) or {}).get("execution_pattern", ""))
        in _CONTAINER_TIER_PATTERNS
        and getattr(node, "alias", None)
    }


def _overlay_dispatcher_arns(
    lambda_arns: dict[str, str],
    ecs_aliases: set[str],
) -> dict[str, str]:
    """Point every ecs_fargate alias at the shared dispatcher Lambda.

    The alias→ARN map carries each node's REAL resource identity — for an
    ecs_fargate node that is its task-definition ARN, which is what the
    manifest records, the tracker rolls back, and the sweeper deletes. But
    the compiled state machine never invokes the task definition; its
    ``.waitForTaskToken`` state invokes the shared ecs-dispatcher Lambda,
    which derives the family at RunTask time. This overlay is applied at
    EVERY ``generate()`` boundary — the diff's hash function, the Tier 3
    build, and the test-run build — so the hash always describes the
    definition that actually ships (the _build_sfn_hash contract).
    """
    if not ecs_aliases:
        return lambda_arns
    overlaid = dict(lambda_arns)
    for alias in ecs_aliases:
        overlaid[alias] = ECS_DISPATCHER_FN_ARN
    return overlaid


def _build_sfn_hash(
    sfn_gen: Any,
    settings: Any,
    *,
    trigger_aliases: dict[str, str] | None = None,
    node_consumes: dict[str, dict[str, Any]] | None = None,
    ecs_aliases: set[str] | None = None,
    node_reuse: dict[str, dict[str, Any]] | None = None,
    node_state: dict[str, dict[str, Any]] | None = None,
    state_context: dict[str, Any] | None = None,
    node_max_retries: dict[str, int] | None = None,
    node_parameters: dict[str, list[dict[str, Any]]] | None = None,
) -> Any:
    """Return a hash function over the canonical ASL JSON.

    The hash decides whether the state machine is redeployed, so it MUST generate the
    same definition the deploy generates. Every argument the real ``generate()`` call
    passes has to be threaded through here or the hash describes a definition that
    was never shipped.

    ``node_consumes`` in particular: a manifest gaining or changing a ``consumes``
    contract alters the compiled ASL (each node's context block carries it), but the
    hash omitted it — so the diff reported "unchanged", the state machine kept an ASL
    with no ``consumes``, and every node declaring a subject resolved nothing while
    the manifest and the deploy-time reachability gate both believed the contract was
    live. ``trigger_aliases`` was already diverging the same way.

    ``ecs_aliases`` for the same reason: the Tier 3 build overlays the shared
    dispatcher ARN over every ecs_fargate alias, so the hash must too, or the
    two describe different definitions and every deploy of such a pipeline
    reports a phantom SFN change.
    """

    def _hash(nodes: Any, edges: Any, lambda_arns: dict[str, str]) -> str:
        asl = sfn_gen.generate(
            nodes,
            edges,
            settings,
            lambda_arns=_overlay_dispatcher_arns(lambda_arns, ecs_aliases or set()),
            trigger_aliases=trigger_aliases,
            node_consumes=node_consumes,
            node_reuse=node_reuse,
            node_state=node_state,
            state_context=state_context,
            node_max_retries=node_max_retries,
            node_parameters=node_parameters,
        )
        canonical = json.dumps(asl, sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    return _hash


def _node_consumes_map(
    node_definitions: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Build the ``"{node_type}@{version}"`` -> ``consumes`` map for the compiler.

    Keyed by type AND version because the asset contract is per-version: a node
    that changes what it accepts in v2 must not have v1's steps compiled against
    the v2 contract. The generator looks up the same composite key from each
    node's pinned version, so a pipeline pinning an older version keeps that
    version's contract.

    Nodes that declare nothing are omitted from this map rather than mapped to
    ``{}``; the generator's lookup defaults to ``{}`` either way, so the compiled
    ASL still carries an explicit ``"consumes": {}`` for them. That is
    deliberate — the field being always-present means a reader of a compiled
    definition can tell "declares nothing" from "was compiled before contracts
    existed".
    """
    out: dict[str, dict[str, Any]] = {}
    for node_type, definition in (node_definitions or {}).items():
        consumes = definition.get("consumes") or {}
        if not consumes:
            continue
        version = str(definition.get("version") or "1.0.0")
        out[f"{node_type}@{version}"] = consumes
    return out


def _state_hash(settings: Any) -> str:
    """SHA-256 of the canonical ``settings.state`` (``""`` for a pipeline without state)."""
    state = getattr(settings, "state", None)
    if state is None:
        return ""
    canonical = json.dumps(state.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _node_state_map(
    node_definitions: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """``"{node_type}@{version}"`` -> manifest ``state`` block, for the compiler.

    Per version like ``consumes``: which scopes a node uses can change between
    versions, and the compiled context and the role's grant follow the pinned one.
    """
    out: dict[str, dict[str, Any]] = {}
    for node_type, definition in (node_definitions or {}).items():
        state = definition.get("state") or {}
        if not state:
            continue
        version = str(definition.get("version") or "1.0.0")
        out[f"{node_type}@{version}"] = state
    return out


#: Wall-clock budget of the post-deploy state sweep; the rest expires by TTL.
_STATE_SWEEP_BUDGET_SECONDS = 60


def _state_repository(state_repo: Any = None) -> Any:
    """The platform-side pipeline state repository, or ``None`` when unconfigured."""
    if state_repo is not None:
        return state_repo
    table = os.environ.get("TRIGGER_STATE_TABLE", TRIGGER_STATE_TABLE)
    if not table:
        return None
    from infra.pipeline_state_repository import PipelineStateRepository  # noqa: PLC0415

    return PipelineStateRepository(
        table, bucket=os.environ.get("RUNTIME_DATA_BUCKET", RUNTIME_DATA_BUCKET)
    )


def _state_teardown_incomplete(stage: str, pipeline_id: str, detail: str) -> None:
    logger.error(
        "Pipeline state teardown incomplete; the remainder expires by TTL",
        extra={"stage": stage, "pipeline_id": pipeline_id, "detail": detail},
    )
    metrics.add_metric(name="PipelineStateTeardownIncomplete", unit="Count", value=1)


def _erase_pipeline_state(tenant_id: str, pipeline_id: str, *, state_repo: Any = None) -> None:
    """Delete a deleted pipeline's trigger partition, every state shard and its S3 prefix."""
    repo = _state_repository(state_repo)
    if repo is None:
        return
    try:
        result = repo.erase_pipeline(tenant_id, pipeline_id)
    except Exception as exc:  # noqa: BLE001 — never block the delete on state cleanup
        _state_teardown_incomplete("erase_pipeline", pipeline_id, f"{type(exc).__name__}: {exc}")
        return
    if not result.complete:
        _state_teardown_incomplete("erase_pipeline", pipeline_id, "; ".join(result.errors))
        return
    logger.info(
        "Pipeline state erased",
        extra={"pipeline_id": pipeline_id, "rows": result.rows, "objects": result.objects},
    )


def _sweep_state_after_deploy(
    previous: Any,
    pipeline: Any,
    *,
    tenant_id: str,
    pipeline_id: str,
    state_repo: Any = None,
) -> None:
    """Post-deploy state sweep: best-effort, within 60 seconds.

    - an ``epoch`` raise: the previous namespace's pipeline and step rows (all 16
      possible shards, since the shard count may have changed with it);
    - node instances removed from the graph: their step rows in the current
      namespace (pipeline documents are shared and stay).

    Anything left when the budget runs out expires by TTL and is unreachable
    meanwhile, because no compiled context names the old namespace or instance.
    """
    if previous is None:
        return
    state = pipeline.configuration.settings.state
    previous_epoch = int(getattr(previous, "state_epoch", 0) or 0)
    sweep_ns = (
        f"e{previous_epoch}"
        if state is not None and previous_epoch and state.epoch > previous_epoch
        else ""
    )
    current_ids = {n.instance_id for n in pipeline.configuration.nodes}
    removed = sorted(set(previous.lambdas or {}) - current_ids) if state is not None else []
    if not sweep_ns and not removed:
        return
    repo = _state_repository(state_repo)
    if repo is None:
        return
    import time  # noqa: PLC0415

    deadline = time.monotonic() + _STATE_SWEEP_BUDGET_SECONDS
    try:
        if sweep_ns:
            result = repo.sweep_namespace(tenant_id, pipeline_id, sweep_ns, deadline=deadline)
            if not result.complete:
                _state_teardown_incomplete("epoch_sweep", pipeline_id, "; ".join(result.errors))
                return
        if removed:
            result = repo.sweep_step_instances(
                tenant_id, pipeline_id, f"e{state.epoch}", removed, deadline=deadline
            )
            if not result.complete:
                _state_teardown_incomplete(
                    "removed_instances", pipeline_id, "; ".join(result.errors)
                )
    except Exception as exc:  # noqa: BLE001 — a sweep never fails a finished deploy
        _state_teardown_incomplete("post_deploy_sweep", pipeline_id, f"{type(exc).__name__}: {exc}")


def _state_grant(tenant_id: str, pipeline_id: str, settings: Any) -> Any:
    """The role's pipeline-state grant (``infra.provisioner.StateGrant``) or ``None``."""
    from infra.provisioner import StateGrant  # noqa: PLC0415 — lazy, like the provisioner

    return StateGrant.for_pipeline(tenant_id, pipeline_id, settings)


def _test_state_group(settings: Any, test_payload: dict[str, Any]) -> str:
    """The state group of a test run, or raise ``PIPE_049`` naming the missing path.

    ``test_payload`` stands in for the trigger output (the test path builds none of
    its own); a test start's origin is ``manual``, so ``groupKeyByOrigin["manual"]``
    applies when set.
    """
    state = getattr(settings, "state", None)
    if state is None:
        return ""
    from domain.state_group import GroupUnresolved, resolve_group  # noqa: PLC0415

    trigger_output = {**(test_payload or {}), "origin": {"kind": "manual", "triggeredBy": "test"}}
    try:
        return resolve_group(
            group_key=state.group_key,
            group_key_by_origin=state.group_key_by_origin,
            trigger_output=trigger_output,
        )
    except GroupUnresolved as exc:
        raise DeployError(
            "PIPE_049",
            "test",
            f"The state group key does not resolve from the test payload: {exc.path} "
            f"{exc.reason} (template {exc.template!r}). Add it to the test payload.",
        ) from exc


def _state_context(
    settings: Any, *, tenant_id: str, pipeline_id: str, test: bool = False
) -> dict[str, Any] | None:
    """The compiled pipeline half of every state node's ``state`` block."""
    state = getattr(settings, "state", None)
    if state is None:
        return None
    from domain.state_settings import compile_state_context  # noqa: PLC0415

    return compile_state_context(
        state,
        table=os.environ.get("TRIGGER_STATE_TABLE", TRIGGER_STATE_TABLE),
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        overflow_bucket=os.environ.get("RUNTIME_DATA_BUCKET", RUNTIME_DATA_BUCKET),
        timeout_seconds=getattr(settings, "timeout", None),
        test=test,
    )


def _node_parameters_map(
    node_definitions: dict[str, dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """``"{node_type}@{version}"`` -> the version's declared ``parameters``.

    The compiler gives each node the manifest default of every parameter its settings
    leave out. A version that declares none is omitted.
    """
    out: dict[str, list[dict[str, Any]]] = {}
    for node_type, definition in (node_definitions or {}).items():
        parameters = definition.get("parameters")
        if not isinstance(parameters, list) or not parameters:
            continue
        out[f"{node_type}@{definition.get('version') or '1.0.0'}"] = parameters
    return out


def _batch_timeout(node: Any) -> int | None:
    """A Batch attempt's limit: the step's own time limit, else its legacy parameter."""
    step = getattr(getattr(node, "compute", None), "timeout_seconds", None)
    return int(step or (node.configuration or {}).get("timeout_seconds") or 0) or None


def _node_max_retries_map(node_definitions: dict[str, dict[str, Any]]) -> dict[str, int]:
    """``"{node_type}@{version}"`` -> the manifest's ``max_retries``.

    The attempts a step gets when neither it nor its pipeline sets them. A version
    whose record carries none is omitted, and the compiler reads it as 0.
    """
    out: dict[str, int] = {}
    for node_type, definition in (node_definitions or {}).items():
        value = definition.get("max_retries")
        if isinstance(value, bool) or value is None:
            continue
        try:
            out[f"{node_type}@{definition.get('version') or '1.0.0'}"] = int(value)
        except (TypeError, ValueError):
            continue
    return out


def _node_reuse_map(
    node_definitions: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Build the ``"{node_type}@{version}"`` -> reuse identity map for the compiler.

    Only versions whose catalog record allows reuse AND carries a code digest are
    included: those are the steps the compiler gives a ``replay`` block. Keyed by
    the version the reuse record was read from — the pinned version — never the
    summary's newest.
    """
    out: dict[str, dict[str, Any]] = {}
    for node_type, definition in (node_definitions or {}).items():
        reuse = definition.get("reuse") or {}
        if not reuse.get("allow_reuse") or not reuse.get("code_package_digest"):
            continue
        version = reuse.get("version") or str(definition.get("version") or "1.0.0")
        out[f"{node_type}@{version}"] = {
            "allow_reuse": True,
            "code_package_digest": reuse["code_package_digest"],
            "runtime": reuse.get("runtime", ""),
            "handler_identity": "",
        }
    return out


def _trigger_alias_map(nodes: list[Any]) -> dict[str, str]:
    """Map trigger-node alias → instance_id.

    Trigger nodes are stripped before ``sfn_gen.generate`` (only non-trigger
    nodes compile to states), so their aliases never reach the generator's
    alias map. Node configs still reference them
    (``{{nodes.<trigger_alias>.output.asset_id}}``); the runtime resolver needs
    the alias→instance_id entry to route those to the seeded trigger output.

    Matched by ``node_type`` against :data:`TRIGGER_NODE_TYPES` as well as by
    category, because a trigger's ``category`` is not reliable: the canvas
    serializer defaults it to ``"flow"``, so EVERY canvas-authored pipeline
    stores its trigger that way while seeded templates hard-code ``"trigger"``.

    This used to special-case ``manual-trigger`` alone — the one type whose
    ``category="flow"`` shape had been hit in practice. That fixed the instance
    and left the class: a canvas-authored pipeline using any OTHER trigger had
    its alias dropped, and every ``{{nodes.<trigger>.output.*}}`` reference in it
    failed to resolve with ``VAR_001``.
    """
    from domain.models import NodeCategory  # noqa: PLC0415 — lazy (test-light)
    from domain.trigger_provisioner import TRIGGER_NODE_TYPES  # noqa: PLC0415

    return {
        n.alias: n.instance_id
        for n in nodes
        if (n.category == NodeCategory.TRIGGER or n.node_type in TRIGGER_NODE_TYPES)
        and getattr(n, "alias", None)
    }


def _trigger_pattern_hash(node: Any) -> str:
    """Hash the canonical JSON of a trigger node's event pattern / schedule."""
    canonical = json.dumps(node.configuration, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


#: Trigger node types whose events carry a subject asset. A schedule trigger fires on a
#: clock and names nothing; a manual or agent start is launched ON something; a
#: connector or service event announces an asset that already exists.
#:
#: ``representation-registered-trigger`` was missing: its ``RepresentationRegistered``
#: event names ``asset_id`` and the trigger worker synthesises the subject from it, so
#: a pipeline whose only trigger was that node was refused at deploy for a subject it
#: would in fact receive. ``pipeline-event-trigger`` is listed on the strength of
#: ``ExecutionCompleted``/``ExecutionFailed`` now carrying ``asset_ids``;
#: before that the worker refused every match at its envelope gate, so the entry was a
#: promise the runtime did not keep.
_SUBJECT_BEARING_TRIGGERS = frozenset(
    {
        "manual-trigger",
        "agent-trigger",
        # Its BatchSettled event carries a trigger-output/3 envelope whose subjects
        # are every member of the batch (domain.batch_settlement).
        "batch-settled-trigger",
        "connector-event-trigger",
        "connector-ingest-trigger",
        "pipeline-event-trigger",
        "representation-registered-trigger",
        "service-event-trigger",
        "asset-conditions-trigger",
        # Can, not must: the endpoint's subject mapping (owned by the webhooks domain,
        # not visible at deploy) decides. The trigger worker does not yet enforce entry
        # nodes' ``consumes.subject``, so a request whose mapping yields no asset starts
        # a run that fails at the first node needing one; the endpoint test console
        # shows the mapped envelope so this is caught before go-live.
        "webhook-trigger",
        # Fires on a production alias move of one asset's namespace; the event names
        # the asset (asset_id), exactly as asset-conditions metadata conditions do.
        "metadata-trigger",
    }
)


def _trigger_can_supply_subject(trigger_nodes: list[Any]) -> bool:
    """Whether any trigger on this graph can carry a subject asset."""
    return any(
        str(getattr(node, "node_type", "")) in _SUBJECT_BEARING_TRIGGERS for node in trigger_nodes
    )


#: Trigger node types whose configuration may carry ``subjectExpansion``.
#: Only the raw domain-event trigger sees a ``MetadataAliasUpdated`` to fan out.
_SUBJECT_EXPANSION_TRIGGERS = frozenset({"service-event-trigger"})
_SUBJECT_EXPANSIONS = frozenset({"none", "segment_rows"})


def _subject_kinds_env(trigger_nodes: list[Any]) -> str:
    """The ``TRIGGER_SUBJECT_KINDS`` env value: comma-joined kinds, from the first trigger.

    ``domain.launch_subjects.trigger_subject_kinds`` reads the same declaration the Bin's
    eligibility does (``accepts_subjects``, else the legacy ``accepts``/``subjectKinds``),
    so what a user may launch a run on and what a domain event may start one on agree.
    """
    from domain.launch_subjects import trigger_subject_kinds  # noqa: PLC0415

    if not trigger_nodes:
        return ""
    return ",".join(trigger_subject_kinds(trigger_nodes[0]))


def _subject_expansion_env(trigger_nodes: list[Any]) -> str:
    """The ``TRIGGER_SUBJECT_EXPANSION`` env value: ``""`` or ``"segment_rows"``.

    Read from the FIRST trigger node (the one the worker is wired to, see
    ``TRIGGER_INSTANCE_ID``). Refused at validate time on a trigger type that cannot
    honour it, so a pipeline is never deployed believing it fans out when it will not.
    """
    if not trigger_nodes:
        return ""
    node = trigger_nodes[0]
    cfg = dict(getattr(node, "configuration", None) or {})
    expansion = str(cfg.get("subjectExpansion") or "none")
    if expansion not in _SUBJECT_EXPANSIONS:
        raise DeployError(
            "PIPE_008",
            "validate",
            f"subjectExpansion must be one of {sorted(_SUBJECT_EXPANSIONS)}, got {expansion!r}.",
        )
    if expansion == "none":
        return ""
    if str(getattr(node, "node_type", "")) not in _SUBJECT_EXPANSION_TRIGGERS:
        raise DeployError(
            "PIPE_008",
            "validate",
            f"subjectExpansion={expansion!r} is only honoured on "
            f"{sorted(_SUBJECT_EXPANSION_TRIGGERS)}, not on {node.node_type!r}.",
        )
    return expansion


def _trigger_event_params_env(trigger_nodes: list[Any]) -> str:
    """The ``TRIGGER_EVENT_PARAMS`` env value: the pipeline's event-params declaration.

    The union over its trigger nodes (``domain.event_params.merge_event_params``) as
    JSON; empty when no trigger declares any. Save already refused a bad declaration
    (PIPE_048); this is the deploy-time backstop, refused before anything is provisioned.
    """
    from domain.event_params import EventParamsError, merge_event_params  # noqa: PLC0415

    try:
        merged = merge_event_params(
            (str(getattr(n, "alias", "") or n.instance_id), getattr(n, "event_params", None))
            for n in trigger_nodes
        )
    except EventParamsError as exc:
        raise DeployError("PIPE_048", "validate", str(exc)) from exc
    return json.dumps(merged, sort_keys=True, separators=(",", ":")) if merged else ""


def _compound_trigger_conditions_env(trigger_nodes: list[Any]) -> str:
    """The ``TRIGGER_CONDITIONS`` env value: the compound trigger's config as JSON.

    Empty when the pipeline has no ``asset-conditions-trigger``. The worker only
    has one ``TRIGGER_INSTANCE_ID`` (the first trigger node), so a compound trigger
    that is not first would be compiled but never consulted — refused here rather
    than deployed half-wired.
    """
    stateful = {"asset-conditions-trigger", "metadata-trigger"}
    compound = [n for n in trigger_nodes if n.node_type in stateful]
    if not compound:
        return ""
    if len(compound) > 1:
        raise DeployError(
            "PIPE_008",
            "validate",
            "A pipeline may carry at most one asset-conditions-trigger or metadata-trigger.",
        )
    if trigger_nodes[0] is not compound[0]:
        raise DeployError(
            "PIPE_008",
            "validate",
            f"A {compound[0].node_type} must be the pipeline's only trigger node.",
        )
    cfg = dict(compound[0].configuration or {})
    if compound[0].node_type == "metadata-trigger":
        # Compiled here (not at runtime) so a bad predicate fails the deploy's validate
        # stage, not every delivery.
        from domain.trigger_conditions import TriggerSpec, metadata_trigger_config  # noqa: PLC0415

        compiled = metadata_trigger_config(cfg)
        try:
            TriggerSpec.from_config("_validate_", compiled)
        except ValueError as exc:
            raise DeployError("PIPE_008", "validate", f"metadata-trigger: {exc}") from exc
        return json.dumps(compiled, sort_keys=True, separators=(",", ":"))
    return json.dumps(
        {"conditions": cfg.get("conditions") or [], "pairing": cfg.get("pairing") or {}},
        sort_keys=True,
        separators=(",", ":"),
    )


def _data_expiration_days() -> int:
    """The runtime-data bucket's object expiration (``PIPELINE_DATA_EXPIRATION_DAYS``)."""
    from domain.state_settings import DEFAULT_DATA_EXPIRATION_DAYS  # noqa: PLC0415

    try:
        return int(os.environ.get("PIPELINE_DATA_EXPIRATION_DAYS") or DEFAULT_DATA_EXPIRATION_DAYS)
    except ValueError:
        return DEFAULT_DATA_EXPIRATION_DAYS


def _validate_pipeline_state(pipeline: Any, node_definitions: dict[str, Any]) -> DeployError | None:
    """PIPE_049 / PIPE_050 / PIPE_038 at deploy, or ``None`` when the state block holds."""
    from domain.resource_manifest import ResourceManifest  # noqa: PLC0415
    from domain.validation import (  # noqa: PLC0415
        validate_state_declarations,
        validate_state_settings,
    )

    deployed = (
        ResourceManifest.from_dict(pipeline.resource_manifest).deployed_state
        if pipeline.resource_manifest
        else (0, 0)
    )
    settings_result, state = validate_state_settings(
        pipeline.configuration.settings.state,
        data_expiration_days=_data_expiration_days(),
        deployed_epoch=deployed[0],
        deployed_partitions=deployed[1],
    )
    errors = list(settings_result.errors)
    if settings_result.is_valid:
        errors += validate_state_declarations(
            pipeline.configuration.nodes, state, node_definitions
        ).errors
    if not errors:
        return None
    return DeployError(errors[0].code, "validate", "; ".join(e.message for e in errors))


#: Single-flight hold budget for a pipeline without a run timeout.
_SINGLE_FLIGHT_DEFAULT_HOLD_SECONDS = 3_900
#: Added to the run timeout: a held start waits at most this long past it.
_SINGLE_FLIGHT_HOLD_MARGIN_SECONDS = 300


def _pipeline_state_env(state: Any, asl: dict[str, Any]) -> str:
    """The trigger worker's ``PIPELINE_STATE`` value, ``""`` for a pipeline without state.

    ``hold_budget_seconds`` is the compiled run timeout (``TimeoutSeconds``, which a
    step's own limit may have lifted above ``settings.timeout``) plus five minutes:
    a held start waits for the holder to end, and a holder that outlives its own
    timeout is ended by Step Functions.
    """
    if state is None:
        return ""
    timeout = asl.get("TimeoutSeconds") if isinstance(asl, dict) else None
    hold_budget = (
        int(timeout) + _SINGLE_FLIGHT_HOLD_MARGIN_SECONDS
        if isinstance(timeout, int) and timeout > 0
        else _SINGLE_FLIGHT_DEFAULT_HOLD_SECONDS
    )
    return json.dumps(
        {
            "group_key": state.group_key,
            "group_key_by_origin": dict(state.group_key_by_origin),
            "single_flight": bool(state.single_flight),
            "coalesce_event_types": list(getattr(state, "coalesce_event_types", []) or []),
            "hold_budget_seconds": hold_budget,
        },
        sort_keys=True,
    )


def _validate_trigger_patterns(
    trigger_nodes: list[Any], *, pipeline_id: str, tenant_id: str
) -> DeployError | None:
    """Compile every trigger's EventBridge pattern and validate it BEFORE provisioning.

    ``validate_event_pattern`` existed with no call site, so a malformed
    ``detail_filter`` on a service-event trigger (a scalar where EventBridge wants
    an array, an unknown top-level key) surfaced only when ``PutRule`` rejected it —
    late in TIER 4, after the role, Lambdas and state machine already existed and
    had to be rolled back. Compiling here reuses the exact builder the provisioner
    will use, so what is validated is what will be sent.

    Schedule triggers carry no pattern and are skipped. Returns the first violation
    as a ``DeployError`` in the ``validate`` stage, or ``None``.
    """
    from domain.validation import validate_event_pattern  # noqa: PLC0415

    try:
        _compound_trigger_conditions_env(trigger_nodes)
        _subject_expansion_env(trigger_nodes)
    except DeployError as err:
        return err

    for node in trigger_nodes:
        try:
            config = _node_to_trigger_config(node, pipeline_id=pipeline_id, tenant_id=tenant_id)
        except Exception as exc:  # noqa: BLE001 — a builder refusing its config IS a validation failure
            return DeployError(
                "PIPE_008",
                "validate",
                f"Trigger '{getattr(node, 'alias', None) or node.instance_id}' "
                f"({node.node_type}) has an invalid configuration: {exc}",
            )
        if config.event_pattern is None and not config.rules:
            continue
        for spec in config.rule_specs():
            result = validate_event_pattern(spec.event_pattern)
            if not result.is_valid:
                first = result.errors[0]
                which = f" rule '{spec.rule_id}'" if spec.rule_id else ""
                return DeployError(
                    first.code or "PIPE_008",
                    "validate",
                    f"Trigger '{getattr(node, 'alias', None) or node.instance_id}' "
                    f"({node.node_type}){which}: {first.message}",
                )
    return None


def _warn_governed_namespaces(
    trigger_nodes: list[Any], *, tenant_id: str, pipeline_id: str
) -> list[str]:
    """Log + count a warning per listened namespace the tenant governs (N3).

    Returns the warning messages (for tests and callers that surface them). The
    Schema Service read is advisory: an unanswerable lookup produces no warning.
    """
    from domain.trigger_loops import (  # noqa: PLC0415
        governed_namespace_warnings,
        listened_namespaces,
    )

    if not listened_namespaces(trigger_nodes):
        return []
    from infra.namespace_governance import namespace_write_mode  # noqa: PLC0415

    result = governed_namespace_warnings(
        trigger_nodes, lambda ns: namespace_write_mode(tenant_id, ns)
    )
    for warning in result.errors:
        logger.warning(
            warning.message,
            extra={"code": warning.code, "pipeline_id": pipeline_id, "tenant_id": tenant_id},
        )
        metrics.add_metric(name="TriggerGovernedNamespaceWarning", unit="Count", value=1)
    return [w.message for w in result.errors]


def _warn_self_reviews(
    trigger_nodes: list[Any], body_nodes: list[Any], *, tenant_id: str, pipeline_id: str
) -> list[str]:
    """Log + count PIPE_SELF_REVIEW (Q28): a review trigger in a pipeline that opens
    reviews. Advice only; the trigger worker drops the pipeline's own review events.
    """
    from domain.trigger_loops import self_review_warnings  # noqa: PLC0415

    result = self_review_warnings(trigger_nodes, body_nodes)
    for warning in result.errors:
        logger.warning(
            warning.message,
            extra={"code": warning.code, "pipeline_id": pipeline_id, "tenant_id": tenant_id},
        )
        metrics.add_metric(name="TriggerSelfReviewWarning", unit="Count", value=1)
    return [w.message for w in result.errors]


#: EventBridge's default rules-per-bus quota. Adjustable per account, so the deploy
#: reads the live ceiling from env when the account has had it raised.
EVENTBRIDGE_RULES_PER_BUS_QUOTA = int(os.environ.get("EVENTBRIDGE_RULES_PER_BUS_QUOTA", "300"))
#: Refuse a deploy that would take the bus past this fraction of the quota. The
#: headroom is for the rules a deploy in flight elsewhere is about to add.
EVENTBRIDGE_RULES_HEADROOM = 0.8


def _count_rules_on_bus(events_client: Any, event_bus_name: str) -> int:
    count = 0
    kwargs: dict[str, Any] = {"EventBusName": event_bus_name, "Limit": 100}
    while True:
        page = events_client.list_rules(**kwargs)
        count += len(page.get("Rules", []))
        token = page.get("NextToken")
        if not token:
            return count
        kwargs["NextToken"] = token


#: EventsV2 subscribers per bus (Service Quotas default; counts every owner — CDK
#: consumers, connectors, every pipeline). Adjustable, hence the env override.
EVENTSV2_SUBSCRIBERS_PER_BUS_QUOTA = int(
    os.environ.get("EVENTSV2_SUBSCRIBERS_PER_BUS_QUOTA", "10000")
)


def _validate_rule_quota(
    events_client: Any,
    *,
    event_bus_name: str,
    trigger_nodes: list[Any],
    pipeline_id: str,
    tenant_id: str,
    existing_rule_count: int = 0,
    routes: Any = None,
) -> DeployError | None:
    """Refuse a deploy that would push the bus past the rules quota (finding N4).

    One rule per trigger was invisible against a 300-rule bus; one rule per
    CONDITION is not — a compound trigger with two conditions costs two, and a
    tenant-dense deployment can reach the ceiling. ``existing_rule_count`` is how
    many rules this pipeline already holds (a redeploy replaces them, so they do
    not count twice).
    """
    # On EventsV2 event routes are subscribers (10,000 per bus) and schedule routes
    # are Scheduler schedules (no per-bus count); otherwise classic rules (300).
    v2 = routes is not None and routes.config.subscribers_enabled
    if not v2 and (events_client is None or not event_bus_name):
        return None
    wanted = 0
    for node in trigger_nodes:
        try:
            config = _node_to_trigger_config(node, pipeline_id=pipeline_id, tenant_id=tenant_id)
        except Exception:  # noqa: BLE001 — pattern validation reports this one
            return None
        schedule_is_rule = not (routes is not None and routes.config.scheduler_enabled)
        wanted += len(config.rule_specs()) or (
            1 if config.schedule_expression and schedule_is_rule and not v2 else 0
        )
    if wanted == 0:
        return None
    try:
        current = (
            routes.count_subscribers() if v2 else _count_rules_on_bus(events_client, event_bus_name)
        )
    except Exception as exc:  # noqa: BLE001 — a quota read failure must not block deploys
        logger.warning(
            "Could not count rules on the bus; skipping quota check", extra={"error": str(exc)}
        )
        return None
    quota = EVENTSV2_SUBSCRIBERS_PER_BUS_QUOTA if v2 else EVENTBRIDGE_RULES_PER_BUS_QUOTA
    ceiling = int(quota * EVENTBRIDGE_RULES_HEADROOM)
    projected = current - existing_rule_count + wanted
    if projected > ceiling:
        return DeployError(
            "PIPE_RULE_QUOTA",
            "validate",
            f"Deploying would put {projected} {'subscribers' if v2 else 'rules'} on bus "
            f"'{routes.config.event_bus_arn if v2 else event_bus_name}' "
            f"(ceiling {ceiling} = {EVENTBRIDGE_RULES_HEADROOM:.0%} of the "
            f"{quota} quota). Undeploy unused pipelines "
            "or request a quota increase.",
        )
    return None


def _force_recreate_lambdas_for_grant_remint(
    diff: Any, non_trigger_nodes: list[Any]
) -> dict[str, str]:
    """Reroute every existing node Lambda through a full recreate.

    Used when the pipeline's IAM RoleId changed: Lambda re-mints the managed-key
    env-decrypt grant ONLY on ``create_function``, so a plain update leaves the
    node unable to decrypt its env vars. Every existing node is moved into
    ``lambdas_to_create`` (as its :class:`NodeConfig`) and cleared from the
    update / unchanged buckets, so the provisioner recreates it wholesale and
    the grant is minted against the new RoleId.

    Returns ``{instance_id: existing_arn}`` for the functions that must be
    DELETED before recreation — the caller deletes them up front, because the
    provisioner's create path runs before its best-effort delete step and its
    ResourceConflict fallback would otherwise turn the "create" into an in-place
    update (no re-mint). A pre-delete guarantees ``create_function`` runs clean.
    """
    node_by_id = {n.instance_id: n for n in non_trigger_nodes}
    already_creating = {n.instance_id for n in diff.lambdas_to_create}

    to_recreate: set[str] = set()
    to_recreate.update(diff.lambdas_unchanged.keys())
    to_recreate.update(diff.lambdas_to_update_code.keys())
    to_recreate.update(diff.lambdas_to_update_config.keys())
    to_recreate -= already_creating

    delete_first: dict[str, str] = {}
    for instance_id in to_recreate:
        arn = diff.lambdas_unchanged.get(instance_id, "")
        if arn:
            delete_first[instance_id] = arn
        # Clear any existing routing; the node is recreated wholesale.
        diff.lambdas_to_update_code.pop(instance_id, None)
        diff.lambdas_to_update_config.pop(instance_id, None)
        diff.lambdas_unchanged.pop(instance_id, None)
        node = node_by_id.get(instance_id)
        if node is not None:
            diff.lambdas_to_create.append(node)

    return delete_first


def deploy_pipeline(
    event: dict[str, Any],
    *,
    repo: Any = None,
    provisioner: Any = None,
    sfn_gen: Any = None,
    events_client: Any = None,
    node_definitions: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute the deploy / redeploy flow.

    Args:
        event: Deploy-action event payload.
        repo: Injected :class:`PipelineRepository`. Defaults to module
            singleton built from ``PIPELINES_TABLE``.
        provisioner: Injected :class:`PipelineProvisioner`. Defaults to
            module singleton.
        sfn_gen: Injected :class:`SfnDefinitionGenerator`.
        events_client: Injected EventBridge client for test seams.
        node_definitions: Optional pre-resolved node-definition map.
            When ``None`` the handler calls
            :func:`_fetch_node_definitions`.

    Returns:
        Either ``{"status": "deployed", ...}`` on success, or
        ``{"status": "skipped", "reason": "lock_conflict"}`` when the
        optimistic lock is held by another invocation.

    Raises:
        DeployError: On validation failures, provisioning failures, or
            persistence errors. The Lambda runtime surfaces this for
            observability; the pipeline row is already marked ``FAILED``.
    """
    tenant_id = event["tenant_id"]
    pipeline_id = event["pipeline_id"]
    expected_token = event["version_token"]
    user_id = event.get("user_id", "") or ""
    # Carry-throughs from the API layer for the notifications bridge.
    # When the deploy worker is invoked outside ``create_pipeline.py``
    # (e.g. the redeploy callback) these may be empty; we re-resolve
    # them from the persisted pipeline below once it's loaded.
    creator_principal_type = event.get("creator_principal_type", "") or ""
    pipeline_name = event.get("pipeline_name", "") or ""

    repo = _get_repository(repo)
    provisioner = _get_provisioner(provisioner)
    sfn_gen = _get_sfn_generator(sfn_gen)
    # A subscriber that has to be replaced replays from here, so no event published
    # while this deploy runs falls into the delete/create gap.
    from datetime import UTC, datetime  # noqa: PLC0415 — module keeps datetime lazy

    deploy_started_at = datetime.now(UTC)

    # ------------------------------------------------------------------
    # STEP 1 — Acquire optimistic lock (INITIALIZING → PROVISIONING)
    # ------------------------------------------------------------------
    try:
        repo.conditional_update_status(
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            expected_token=expected_token,
            expected_status="initializing",
            new_status="provisioning",
        )
    except repo.ConditionalCheckFailed:
        logger.warning(
            "Deploy lock conflict; exiting silently",
            extra={"pipeline_id": pipeline_id, "tenant_id": tenant_id},
        )
        return {
            "status": "skipped",
            "reason": "lock_conflict",
            "pipeline_id": pipeline_id,
        }

    # ------------------------------------------------------------------
    # STEP 2 — Fetch pipeline + node definitions
    # ------------------------------------------------------------------
    from domain.models import NodeCategory  # noqa: PLC0415 — lazy to keep tests lightweight

    pipeline = repo.get(tenant_id, pipeline_id)
    if pipeline is None:
        err = DeployError("PIPE_NOT_FOUND", "fetch", f"Pipeline {pipeline_id} not found")
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            err,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        raise err

    # Re-hydrate carry-throughs from the persisted record so failure
    # events always include identity even when the worker was invoked
    # without the API-layer preamble (redeploy callback, retries, etc.).
    if not creator_principal_type:
        creator_principal_type = pipeline.creator_principal_type or ""
    if not pipeline_name:
        pipeline_name = pipeline.name or ""

    # Embed the pipeline's frozen resource slug into every per-pipeline resource
    # this deploy creates or updates (state machine, node Lambdas, role, trigger
    # queues/rules) so they are identifiable in the AWS console. Deliberately not
    # the live display name: that can be renamed, and update paths rebuild
    # resource names to address existing resources.
    provisioner.set_pipeline_name(_resolve_resource_slug(repo, provisioner, pipeline))

    non_trigger_nodes = [
        n for n in pipeline.configuration.nodes if n.category != NodeCategory.TRIGGER
    ]
    trigger_nodes = [n for n in pipeline.configuration.nodes if n.category == NodeCategory.TRIGGER]
    node_types_needed = {n.node_type for n in non_trigger_nodes}
    if node_definitions is None:
        # Build a node_type → version map from the pipeline's node configs
        # (raises PIPE_MIXED_NODE_VERSIONS on conflicting versions). The lock
        # already moved the pipeline to PROVISIONING, so route failures
        # through _handle_failure or the record is stranded mid-deploy.
        try:
            node_versions = _build_node_version_map(non_trigger_nodes)
            node_definitions = _fetch_node_definitions(node_types_needed, node_versions)
        except DeployError as err:
            _handle_failure(
                repo,
                tenant_id,
                pipeline_id,
                err,
                user_id=user_id,
                creator_principal_type=creator_principal_type,
                pipeline_name=pipeline_name,
                events_client=events_client,
            )
            raise

    # Filter out nodes whose execution_pattern is "eventbridge" (trigger nodes
    # that were saved with the wrong category in the pipeline config).
    # These don't need Lambda provisioning — they get EventBridge rules instead.
    eventbridge_node_types = {
        nt
        for nt, defn in node_definitions.items()
        if defn.get("execution_pattern") == "eventbridge"
    }
    if eventbridge_node_types:
        # Move misclassified trigger nodes to the trigger_nodes list
        reclassified = [n for n in non_trigger_nodes if n.node_type in eventbridge_node_types]
        trigger_nodes = trigger_nodes + reclassified
        non_trigger_nodes = [
            n for n in non_trigger_nodes if n.node_type not in eventbridge_node_types
        ]

    # Overlay the authoritative execution_pattern/category from the Nodes catalog
    # onto each non-trigger node before diff/ASL generation. The canvas persists
    # every node as category="flow"/execution_pattern="lambda", so task_token and
    # asset_operations nodes would otherwise compile to no-op Pass states.
    non_trigger_nodes = [
        _apply_catalog_classification(n, node_definitions) for n in non_trigger_nodes
    ]

    # ------------------------------------------------------------------
    # STEP 3 — Validate graph + connections
    # ------------------------------------------------------------------
    from domain.validation import (  # noqa: PLC0415 — lazy import
        validate_connections,
        validate_graph,
    )

    # The same parallelBranches plan the API validated and the compiler emits; without
    # it a parallel fan-out the save accepted is refused here as PIPE_032.
    graph_result = validate_graph(
        pipeline.configuration.nodes,
        pipeline.configuration.edges,
        parallel_branches=pipeline.configuration.settings.parallel_branches,
    )
    if not graph_result.is_valid:
        first = graph_result.errors[0]
        err = DeployError(
            first.code or "PIPE_VALIDATION_INVALID_GRAPH",
            "validate",
            first.message,
        )
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            err,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        raise err

    # Assert every non-trigger node has a definition available.
    for node in non_trigger_nodes:
        if node.node_type not in node_definitions:
            err = DeployError(
                "PIPE_009",
                "validate",
                f"Node type {node.node_type!r} has no catalog entry",
            )
            _handle_failure(
                repo,
                tenant_id,
                pipeline_id,
                err,
                user_id=user_id,
                creator_principal_type=creator_principal_type,
                pipeline_name=pipeline_name,
                events_client=events_client,
            )
            raise err

    # Identity deploy gates: a pipeline may only select
    # a review mode this deployment permits. Checked HERE — at deploy — because a
    # pipeline that names people unattended in a review-gated deployment fails
    # usefully now and uselessly later: at execution time the refusal arrives after
    # somebody has already been named.
    from domain.identity_gates import (  # noqa: PLC0415 — lazy import
        IdentityGateViolation,
        validate_identity_gates,
    )

    identity_settings = pipeline.configuration.settings.identity
    if identity_settings is not None:
        try:
            validate_identity_gates(
                identity_settings.model_dump(exclude_none=True),
                unattended_identities_permitted=feature_enabled(ENV_FACES_UNATTENDED_IDENTITIES),
            )
        except IdentityGateViolation as violation:
            err = DeployError(violation.code, "validate", violation.message)
            _handle_failure(
                repo,
                tenant_id,
                pipeline_id,
                err,
                user_id=user_id,
                creator_principal_type=creator_principal_type,
                pipeline_name=pipeline_name,
                events_client=events_client,
            )
            raise err from violation

    # Handle-level connection validation (PIPE_007, PIPE_009, PIPE_010, PIPE_011).
    conn_result = validate_connections(
        pipeline.configuration.nodes,
        pipeline.configuration.edges,
        node_definitions,
    )
    if not conn_result.is_valid:
        first = conn_result.errors[0]
        err = DeployError(
            first.code or "PIPE_VALIDATION_INVALID_CONNECTIONS",
            "validate",
            first.message,
        )
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            err,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        raise err

    # Pipeline state (PIPE_049, PIPE_050, PIPE_038, pipeline). Re-checked at
    # deploy against the DEPLOYED manifest: an epoch may only rise and the shard
    # count changes only with it, and a node version published after the save may
    # declare a scope the pipeline does not enable.
    state_err = _validate_pipeline_state(pipeline, node_definitions)
    if state_err is not None:
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            state_err,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        raise state_err

    # Trigger patterns (PIPE_008) — compiled with the same builders TIER 4 will use
    # and validated here, so a malformed detail_filter fails in `validate` rather
    # than at PutRule after the role/Lambdas/state machine already exist.
    pattern_err = _validate_trigger_patterns(
        trigger_nodes, pipeline_id=pipeline_id, tenant_id=tenant_id
    )
    if pattern_err is not None:
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            pattern_err,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        raise pattern_err

    # Self-loop (PIPE_SELF_LOOP) — a pipeline that triggers on a fact its own body
    # writes (a namespace via update-asset-metadata, a purpose via
    # representation-register) restarts itself on every run. Decidable from this
    # body alone; cross-pipeline cycles wait on `produces` declarations.
    from domain.trigger_loops import validate_no_self_loop  # noqa: PLC0415

    loop_result = validate_no_self_loop(trigger_nodes, non_trigger_nodes)
    if not loop_result.is_valid:
        first = loop_result.errors[0]
        loop_err = DeployError(first.code, "validate", first.message)
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            loop_err,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        raise loop_err

    # Governed namespace (PIPE_GOVERNED_NAMESPACE, finding N3) — advice, not a gate.
    # A metadata condition on a namespace the tenant governs is satisfied on
    # PROMOTION, not on the producer's write; the author should know that before
    # wondering why the consumer never starts. Failure to answer is silence.
    _warn_governed_namespaces(trigger_nodes, tenant_id=tenant_id, pipeline_id=pipeline_id)
    # Self-review (PIPE_SELF_REVIEW, Q28) — advice, not a gate.
    _warn_self_reviews(
        trigger_nodes, non_trigger_nodes, tenant_id=tenant_id, pipeline_id=pipeline_id
    )

    # Rules-per-bus quota (PIPE_RULE_QUOTA) — a compound trigger costs one rule per
    # condition, so the count is no longer "one per pipeline". Checked in validate
    # so the refusal costs nothing; a redeploy's own existing rules are netted out.
    existing_rules = 0
    if pipeline.resource_manifest:
        from domain.resource_manifest import ResourceManifest as _RM  # noqa: PLC0415

        prior = _RM.from_dict(pipeline.resource_manifest)
        quota_routes = getattr(provisioner, "_routes", None)
        counted_kind = (
            "subscriber"
            if quota_routes is not None and quota_routes.config.subscribers_enabled
            else "rule"
        )
        existing_rules = sum(
            1
            for t in prior.triggers.values()
            for arn in t.all_rule_arns()
            if arn and _route_kind(arn) == counted_kind
        )
    quota_err = _validate_rule_quota(
        events_client,
        event_bus_name=os.environ.get("EVENT_BUS_NAME", EVENT_BUS_NAME),
        trigger_nodes=trigger_nodes,
        pipeline_id=pipeline_id,
        tenant_id=tenant_id,
        existing_rule_count=existing_rules,
        routes=getattr(provisioner, "_routes", None),
    )
    if quota_err is not None:
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            quota_err,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        raise quota_err

    # Map processor eligibility — fail CLOSED before any
    # provisioning. A map-items node's referenced processor must be a
    # Lambda-backed node whose manifest EXPLICITLY declares a safe
    # write_scope; undeclared defaults to shared_resource and is rejected.
    #
    # Ordered BEFORE the external-target registration below: that call performs
    # an IAM write, and main's own reasoning for its placement is that an
    # invalid graph must never provoke one. A map pipeline whose processor is
    # ineligible is exactly such a graph, so it has to be rejected first.
    from domain.map_config import (  # noqa: PLC0415 — lazy import
        MapConfigError,
        is_blocking_processor,
        parse_map_items_config,
        validate_history_budget,
        validate_processor_eligibility,
    )

    node_by_instance = {n.instance_id: n for n in non_trigger_nodes}
    for node in non_trigger_nodes:
        if node.node_type != "map-items":
            continue
        try:
            map_config = parse_map_items_config(node.configuration)
            processor_node = node_by_instance.get(map_config.processor_instance_id)
            if processor_node is None:
                raise MapConfigError(
                    f"processor instance {map_config.processor_instance_id!r} "
                    "is not a node in this pipeline"
                )
            processor_def = node_definitions.get(processor_node.node_type, {})
            validate_processor_eligibility(dict(processor_def), node_type=processor_node.node_type)
            # Only here is the processor's execution pattern known, so only here can the
            # history budget be charged correctly. A blocking processor costs more events
            # per iteration than a Lambda one, and the difference is what decides whether
            # a fanned-out review fits the 25,000-event quota at all.
            validate_history_budget(
                map_config.max_iterations,
                blocking=is_blocking_processor(dict(processor_def)),
            )
        except MapConfigError as exc:
            err = DeployError("PIPE_MAP_VALIDATION", "validate", str(exc))
            _handle_failure(
                repo,
                tenant_id,
                pipeline_id,
                err,
                user_id=user_id,
                creator_principal_type=creator_principal_type,
                pipeline_name=pipeline_name,
                events_client=events_client,
            )
            raise err from exc
        except Exception as exc:  # noqa: BLE001 — see below
            # The optimistic lock has ALREADY moved this row to `provisioning`,
            # and this gate sits before the STEP 5 try/except that would
            # otherwise net a stray exception. So anything escaping here strands
            # the pipeline mid-deploy with no deployment_error and no failure
            # event — and unrecoverably, because the next deploy's lock requires
            # `initializing` and exits as a lock conflict.
            #
            # `except MapConfigError` alone was too narrow to hold that line:
            # MapConfigError subclasses ValueError (not the reverse), so a plain
            # ValueError/TypeError from malformed author JSON slipped straight
            # past it. map_config now raises MapConfigError for those, and this
            # is the belt to that braces: an unexpected fault still fails the
            # deploy VISIBLY rather than leaving a row nobody can move.
            err = DeployError(
                "PIPE_MAP_VALIDATION",
                "validate",
                f"unexpected error validating map-items node {node.instance_id!r}: {exc}",
            )
            _handle_failure(
                repo,
                tenant_id,
                pipeline_id,
                err,
                user_id=user_id,
                creator_principal_type=creator_principal_type,
                pipeline_name=pipeline_name,
                events_client=events_client,
            )
            raise err from exc

    # The graph is valid, so the external state machines it selects are the ones the
    # author meant. Materialise their registrations here — before any resource is
    # provisioned, so a pipeline is never deployed against a target that was never
    # attempted, and after validation, so an invalid graph cannot provoke an IAM write.
    _ensure_external_sfn_targets(pipeline.configuration.nodes, tenant_id)

    # Integration bindings (node-credentials): every bound integration_reference is
    # resolved, checked and turned into a per-node env var and grant HERE, before any
    # resource exists — a bad reference fails the deploy, not the node's first run.
    try:
        integration_bindings, integration_policy = _resolve_integration_grants(
            provisioner, pipeline_id, tenant_id, non_trigger_nodes, node_definitions
        )
    except DeployError as err:
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            err,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        raise

    # ------------------------------------------------------------------
    # STEP 4 — Compute ResourceDiff
    # ------------------------------------------------------------------
    from domain.incremental import (  # noqa: PLC0415
        compute_config_hash,
        compute_graph_hash,
        compute_layers_hash,
        compute_resource_diff,
        compute_step_settings_hash,
    )
    from domain.resource_manifest import (  # noqa: PLC0415
        LambdaResourceEntry,
        ResourceManifest,
        TriggerResourceEntry,
    )
    from domain.runtime_config import runtime_configuration  # noqa: PLC0415

    existing_manifest_dict = pipeline.resource_manifest
    existing_manifest = (
        ResourceManifest.from_dict(existing_manifest_dict) if existing_manifest_dict else None
    )

    artifact_resolver = _build_artifact_resolver(node_definitions)
    # Per-node env: integration bindings, plus the own trigger queue for requeue-self
    # nodes. One value for the diff's env hash and the Lambdas it provisions.
    node_env = _requeue_self_env(
        non_trigger_nodes,
        lambda: provisioner._pipeline_queue_name(pipeline_id),  # noqa: SLF001
        integration_bindings.env_by_instance(),
    )
    env_builder = _build_env_builder(pipeline_id, tenant_id, node_env=node_env)
    # ecs_fargate nodes compile against the shared dispatcher; fail before any
    # resource is touched when the pipeline needs it and the environment lacks it.
    #
    # Routed through _handle_failure rather than raised bare: the optimistic lock
    # in STEP 1 has ALREADY moved this row to `provisioning`, and this gate sits
    # before the STEP 5 try/except, so a bare raise strands the pipeline with no
    # deployment_error and no failure event — unrecoverably, because the next
    # deploy's lock requires `initializing` and exits as a lock conflict. Same
    # reasoning as the map-items gate above.
    ecs_aliases = _ecs_fargate_aliases(non_trigger_nodes, node_definitions)
    if ecs_aliases and not ECS_DISPATCHER_FN_ARN:
        err = DeployError(
            "PIPE_ECS_UNCONFIGURED",
            "preflight",
            "Pipeline contains ecs_fargate node(s) "
            f"({', '.join(sorted(ecs_aliases))}) but ECS_DISPATCHER_FN_ARN is not "
            "configured — deploy the pipelines service stack with the ECS node tier.",
        )
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            err,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        raise err
    sfn_hash_fn = _build_sfn_hash(
        sfn_gen,
        pipeline.configuration.settings,
        trigger_aliases=_trigger_alias_map(pipeline.configuration.nodes),
        node_consumes=_node_consumes_map(node_definitions),
        ecs_aliases=ecs_aliases,
        node_reuse=_node_reuse_map(node_definitions),
        node_state=_node_state_map(node_definitions),
        state_context=_state_context(
            pipeline.configuration.settings, tenant_id=tenant_id, pipeline_id=pipeline_id
        ),
        node_max_retries=_node_max_retries_map(node_definitions),
        node_parameters=_node_parameters_map(node_definitions),
    )
    layers_resolver = _build_layers_resolver(node_definitions)
    sizing_resolver = _build_sizing_resolver(node_definitions)

    diff = compute_resource_diff(
        existing_manifest,
        non_trigger_nodes,
        pipeline.configuration.edges,
        artifact_resolver=artifact_resolver,
        env_builder=env_builder,
        sfn_hash=sfn_hash_fn,
        trigger_pattern_hash=_trigger_pattern_hash,
        layers_resolver=layers_resolver,
        sizing_resolver=sizing_resolver,
        name_resolver=_build_name_resolver(provisioner, pipeline.pipeline_id),
    )

    # KMS env-decrypt grant self-heal. Node Lambda env vars are encrypted with
    # the managed ``aws/lambda`` key; Lambda mints the decrypt grant per-function
    # against the execution role's RoleId and re-mints it ONLY on
    # ``create_function``. If the role was deleted+recreated out of band (same
    # name, new RoleId — e.g. rollback on a failed deploy, or the manual KMS
    # remediation), an update-only redeploy leaves every node Lambda unable to
    # decrypt its env vars (Lambda.KMSAccessDeniedException on cold start). When
    # the live RoleId differs from the one recorded in the manifest, force the
    # existing node Lambdas through delete+recreate so the grant is re-minted.
    # A manifest with an empty iam_role_id predates this field — record the id
    # going forward but never force (avoids a fleet-wide recreate on rollout).
    role_id_changed = False
    live_role_id = ""
    grant_remint_deletes: dict[str, str] = {}
    if existing_manifest is not None and existing_manifest.iam_role_arn:
        live_role_id = provisioner.get_role_id(pipeline_id)
        recorded_role_id = existing_manifest.iam_role_id
        if live_role_id and recorded_role_id and live_role_id != recorded_role_id:
            role_id_changed = True
            grant_remint_deletes = _force_recreate_lambdas_for_grant_remint(diff, non_trigger_nodes)
            logger.warning(
                "Pipeline role RoleId changed since last deploy — forcing node "
                "Lambda recreation to re-mint the KMS env-decrypt grant",
                extra={
                    "pipeline_id": pipeline_id,
                    "recorded_role_id": recorded_role_id,
                    "live_role_id": live_role_id,
                    "recreate_count": len(grant_remint_deletes),
                },
            )

    # Early short-circuit for no-op redeploys: nothing to do,
    # just stamp a fresh token and bounce back to DEPLOYED. A RoleId change is a
    # real change (the grant must be re-minted) even when code/config are
    # identical, so it suppresses the short-circuit.
    # A pipeline whose routes are classic rules while this environment now runs
    # EventsV2 / Scheduler is NOT a no-op: the redeploy is how it moves (design P5).
    routes_need_migration = _routes_need_migration(
        provisioner,
        existing_manifest,
        [
            _node_to_trigger_config(n, pipeline_id=pipeline_id, tenant_id=tenant_id)
            for n in trigger_nodes
        ],
    )
    # A settings.state change (group key, single flight, epoch, shards) lands in the
    # role's state grant and the trigger Lambda's environment, which a no-op skips.
    state_changed = existing_manifest is not None and existing_manifest.state_hash != _state_hash(
        pipeline.configuration.settings
    )
    if (
        not diff.has_changes
        and not role_id_changed
        and not routes_need_migration
        and not state_changed
        and existing_manifest is not None
    ):
        # The grant is converged even on a no-op: a policy deleted out of band, or a
        # role that predates the tenant tag, is repaired by redeploying.
        try:
            provisioner.apply_integration_secrets_policy(
                pipeline_id, tenant_id=tenant_id, policy=integration_policy
            )
        except Exception as exc:
            err = _coerce_deploy_error(exc, "grant_integrations")
            _handle_failure(
                repo,
                tenant_id,
                pipeline_id,
                err,
                user_id=user_id,
                creator_principal_type=creator_principal_type,
                pipeline_name=pipeline_name,
                events_client=events_client,
            )
            raise err from exc
        # The log subscription is converged on a no-op too: its filter pattern
        # lives in this code, so a release that widens it (the Pass/Succeed/Fail
        # types the Playback coverage check needs) must reach a pipeline whose
        # definition did not change. Idempotent upsert, best-effort. This sits
        # outside the provisioning try/rollback below, with the lock already
        # taken, so nothing may escape here: an exception would strand the row
        # in `provisioning` with no deployment_error and no way to retry.
        if getattr(existing_manifest, "sfn_log_group", ""):
            try:
                provisioner.ensure_sfn_log_subscription(existing_manifest.sfn_log_group)
            except Exception:  # noqa: BLE001 — best-effort; the deploy itself is a no-op
                logger.warning(
                    "Could not converge the SFN log subscription on a no-op redeploy",
                    extra={"pipeline_id": pipeline_id, "tenant_id": tenant_id},
                )
        new_token = uuid.uuid4().hex
        # Backfill the RoleId on a legacy manifest that predates the field so a
        # FUTURE role churn is detectable. No-op when already set.
        if live_role_id and not existing_manifest.iam_role_id:
            existing_manifest_dict = {**existing_manifest_dict, "iam_role_id": live_role_id}
        repo.finalize_deployment(
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            status="deployed",
            version_token=new_token,
            resource_manifest=existing_manifest_dict,
            state_machine_arn=pipeline.state_machine_arn or existing_manifest.sfn_arn,
            lambda_arns=pipeline.lambda_arns or {},
            # No config change → the current version is what's live. Stamping it
            # also backfills deployed_version on pipelines deployed before this
            # field existed.
            deployed_version=pipeline.current_version,
        )
        _publish_event(
            "PipelineDeployed",
            {
                "pipeline_id": pipeline_id,
                "tenant_id": tenant_id,
                "deployed_by": user_id,
                "creator_principal_type": creator_principal_type,
                "pipeline_name": pipeline_name,
                "state_machine_arn": pipeline.state_machine_arn or existing_manifest.sfn_arn,
                "lambda_count": len(existing_manifest.lambdas),
                "trigger_count": len(existing_manifest.triggers),
                "no_op": True,
            },
            events_client=events_client,
        )
        return {
            "status": "deployed",
            "pipeline_id": pipeline_id,
            "no_op": True,
        }

    # ------------------------------------------------------------------
    # STEP 5 — Four-tier provisioning with ResourceTracker
    # ------------------------------------------------------------------
    from infra.resource_tracker import ResourceTracker, safe_delete  # noqa: PLC0415

    tracker = ResourceTracker()

    try:
        _update_sub_stage(repo, tenant_id, pipeline_id, "creating_resources", expected_token)

        # TIER 1 — IAM execution role. create_iam_role is idempotent (creates
        # the role or refreshes its inline policy), so call it on every deploy
        # so permission changes reach existing per-pipeline roles. Only register
        # rollback-deletion when the role was newly created this run.
        is_cold_start = (
            diff.is_full_provision
            or existing_manifest is None
            or not existing_manifest.iam_role_arn
        )
        role_arn = provisioner.create_iam_role(
            pipeline_id,
            tenant_id=tenant_id,
            # Capability statements are attached only for what the pipeline
            # contains (Rekognition for face nodes). Passed on EVERY deploy, not
            # only cold start, because the inline policy is rewritten each time —
            # so a pipeline that drops its face nodes loses the grant on redeploy.
            node_types={node.node_type for node in pipeline.configuration.nodes},
            # Tags the role a live-source-node role while the pipeline
            # holds such a node; untagged on the deploy that drops the last one.
            live_source=bool(_live_source_aliases(non_trigger_nodes, node_definitions)),
            # Pipeline state: its own shards, a read of its trigger partition
            # and its overflow prefix, only while settings.state is present.
            state=_state_grant(tenant_id, pipeline_id, pipeline.configuration.settings),
        )
        # Before the Lambdas, so a node's first invocation finds its grant in place
        # (the middleware still retries AccessDenied while IAM propagates).
        provisioner.apply_integration_secrets_policy(
            pipeline_id, tenant_id=tenant_id, policy=integration_policy
        )
        # Record the live RoleId in the manifest so a future deploy can detect
        # role churn and re-mint the Lambda managed-key grant. Reuse
        # the value already fetched above when it hasn't changed.
        deployed_role_id = live_role_id or provisioner.get_role_id(pipeline_id)

        if is_cold_start:

            def _delete_role(arn: str, provisioner=provisioner) -> None:
                safe_delete(
                    lambda: provisioner._delete_iam_role(_role_name_from_arn(arn))  # noqa: SLF001
                )

            tracker.track("iam-role", role_arn, _delete_role)

        # KMS env-decrypt grant self-heal: when the RoleId changed we recreate
        # every node Lambda. Delete the existing functions FIRST — the Tier 2
        # create path would otherwise hit ResourceConflict and fall back to an
        # in-place update, which does NOT re-mint the managed-key grant. A clean
        # delete guarantees the subsequent create_function mints a fresh grant
        # against the new RoleId. Best-effort: a missing function is fine.
        if grant_remint_deletes:
            for _instance_id, arn in grant_remint_deletes.items():
                safe_delete(lambda arn=arn: provisioner._delete_lambda(arn))  # noqa: SLF001
            logger.info(
                "Deleted node Lambdas ahead of grant-remint recreation",
                extra={"pipeline_id": pipeline_id, "deleted": len(grant_remint_deletes)},
            )

        # TIER 2 — Lambdas in parallel
        _update_sub_stage(repo, tenant_id, pipeline_id, "processing_nodes", expected_token)
        lambda_arns = provision_lambdas_parallel(
            diff=diff,
            nodes=non_trigger_nodes,
            role_arn=role_arn,
            provisioner=provisioner,
            artifact_resolver=artifact_resolver,
            tracker=tracker,
            pipeline_id=pipeline_id,
            max_workers=_deploy_max_workers(),
            max_retries=_deploy_max_retries(),
            node_definitions=node_definitions,
            service_env=_node_service_env(),
            node_env=node_env,
            layer_arns_resolver=_layer_arns_for_runtime,
        )

        # TIER 3 — Step Functions state machine
        _update_sub_stage(repo, tenant_id, pipeline_id, "building_asl", expected_token)
        asl = sfn_gen.generate(
            non_trigger_nodes,
            pipeline.configuration.edges,
            pipeline.configuration.settings,
            # ecs_fargate aliases invoke the shared dispatcher, not their own
            # resource ARN (which is a task definition). Same overlay the hash
            # function applies — the two MUST agree or every deploy reports a
            # phantom definition change.
            lambda_arns=_overlay_dispatcher_arns(lambda_arns, ecs_aliases),
            trigger_aliases=_trigger_alias_map(pipeline.configuration.nodes),
            node_consumes=_node_consumes_map(node_definitions),
            node_reuse=_node_reuse_map(node_definitions),
            node_state=_node_state_map(node_definitions),
            state_context=_state_context(
                pipeline.configuration.settings, tenant_id=tenant_id, pipeline_id=pipeline_id
            ),
            node_max_retries=_node_max_retries_map(node_definitions),
            node_parameters=_node_parameters_map(node_definitions),
        )
        sfn_definition_hash = hashlib.sha256(
            json.dumps(asl, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest()

        _update_sub_stage(repo, tenant_id, pipeline_id, "creating_state_machine", expected_token)

        # Per-pipeline vended log group for SFN execution history. Created
        # BEFORE the state machine because SFN validates the destination during
        # Create/UpdateStateMachine. An empty ARN back means logging could not
        # be set up (or is switched off), in which case the state machine is
        # created with no logging configuration rather than failing the deploy.
        sfn_log_group_arn = provisioner.ensure_sfn_log_group(tenant_id, pipeline_id)
        sfn_log_group = (
            provisioner.sfn_log_group_name(tenant_id, pipeline_id) if sfn_log_group_arn else ""
        )
        if sfn_log_group and not (
            diff.sfn_exists and existing_manifest is not None and existing_manifest.sfn_log_group
        ):
            # Only roll back a log group this deploy actually created; a group
            # carried over from a previous deploy holds that run's history.
            def _delete_sfn_log_group(name: str, provisioner=provisioner) -> None:
                safe_delete(lambda: provisioner.delete_sfn_log_group(name))

            tracker.track("sfn-log-group", sfn_log_group, _delete_sfn_log_group)

        sfn_definition_changed = True
        if diff.sfn_exists and existing_manifest is not None and existing_manifest.sfn_arn:
            # Decide on the REAL definition, not on the pre-provision prediction.
            #
            # `diff.sfn_needs_update` is computed before any Lambda is provisioned,
            # from a symbol table that can only guess at qualified ARNs. By this
            # point `asl` is the actual definition — built from the ARNs
            # provisioning really returned — and `sfn_definition_hash` is its hash.
            # Comparing that against the stored hash is authoritative, cannot
            # under-report, and self-heals a pipeline whose recorded hash already
            # drifted from what is deployed.
            definition_differs = sfn_definition_hash != (
                existing_manifest.sfn_definition_hash or ""
            )
            if diff.sfn_needs_update or definition_differs:
                provisioner.update_state_machine(
                    existing_manifest.sfn_arn, asl, log_group_arn=sfn_log_group_arn
                )
            else:
                sfn_definition_changed = False
                # The definition is byte-identical so UpdateStateMachine is
                # skipped — but the logging configuration still has to be
                # reconciled, or a state machine deployed before logging existed
                # would never acquire it.
                provisioner.ensure_state_machine_logging(
                    existing_manifest.sfn_arn, sfn_log_group_arn
                )
                # Record what is actually DEPLOYED, not what was generated. Writing
                # this run's hash after skipping the update asserts a definition was
                # shipped when it was not, and every later deploy then matches that
                # fiction and short-circuits as a no-op — which is what made the
                # stale-version drift permanent and invisible.
                sfn_definition_hash = existing_manifest.sfn_definition_hash or sfn_definition_hash
            sfn_arn = existing_manifest.sfn_arn
        else:
            sfn_arn = provisioner.create_sfn_state_machine(
                pipeline_id, asl, role_arn, log_group_arn=sfn_log_group_arn
            )

            def _delete_sfn(arn: str, provisioner=provisioner) -> None:
                safe_delete(lambda: provisioner._delete_state_machine(arn))  # noqa: SLF001

            tracker.track("sfn", sfn_arn, _delete_sfn)

        # Subscribe the step-lifecycle ingest to the log group (idempotent
        # upsert on a stable filter name, so redeploys do not accumulate).
        if sfn_log_group:
            provisioner.ensure_sfn_log_subscription(sfn_log_group)

        # As-ran versioning: publish an immutable
        # SFN version and move the environment alias to it on every definition
        # change, so executions can StartExecution against the alias (current)
        # while past runs replay against the exact version that ran. When the
        # definition is byte-identical to the last deploy we skip the publish
        # (idempotent) and carry the prior version/alias ARNs forward.
        sfn_alias_name = os.environ.get("ENVIRONMENT", ENVIRONMENT)
        if sfn_definition_changed or not (existing_manifest and existing_manifest.sfn_version_arn):
            sfn_version_arn = provisioner.publish_state_machine_version(
                sfn_arn,
                description=f"pipeline {pipeline_id} v{pipeline.current_version}",
            )
            sfn_alias_arn = provisioner.create_or_update_state_machine_alias(
                sfn_alias_name, sfn_version_arn
            )
        else:
            sfn_version_arn = existing_manifest.sfn_version_arn
            sfn_alias_arn = existing_manifest.sfn_alias_arn

        # TIER 4 — Triggers (SQS + EventBridge rules + trigger Lambda + event source mapping)
        _update_sub_stage(repo, tenant_id, pipeline_id, "creating_event_rules", expected_token)
        trigger_configs = [
            _node_to_trigger_config(n, pipeline_id=pipeline_id, tenant_id=tenant_id)
            for n in trigger_nodes
        ]
        event_bus_name = os.environ.get("EVENT_BUS_NAME", EVENT_BUS_NAME)

        # Resolve trigger Lambda artifact from SSM
        trigger_lambda_code_bucket = ""
        trigger_lambda_code_key = ""
        trigger_lambda_layer_arns: list[str] = []
        trigger_lambda_env: dict[str, str] = {}
        trigger_role_arn = ""
        # The pipeline's in-flight limit, lowered by a trigger node's own cap
        # (domain.run_concurrency). It reaches both the trigger Lambda's count
        # and the event source mapping's poller cap below.
        from domain.run_concurrency import effective_max_concurrent  # noqa: PLC0415

        max_concurrent = effective_max_concurrent(
            pipeline.configuration.settings.max_concurrent_executions,
            (t.max_concurrent_executions for t in trigger_configs),
        )

        if trigger_configs:
            trigger_lambda_code_bucket = os.environ.get("RUNTIME_DATA_BUCKET", RUNTIME_DATA_BUCKET)
            trigger_lambda_code_key = _resolve_trigger_artifact_s3_key()
            # The trigger's OWN role, shared by every pipeline of this
            # tenant. Idempotent: created by the tenant's first deploy, policy
            # refreshed on every deploy so grant changes land. Never the node role —
            # see Provisioner.create_trigger_role. Deliberately NOT tracked for
            # rollback: other pipelines of the tenant may already run as it, so a
            # failed deploy of this one must not delete it.
            trigger_role_arn = provisioner.create_trigger_role(
                pipeline_id,
                tenant_id=tenant_id,
                executions_table=EXECUTIONS_TABLE,
                pipelines_table=PIPELINES_TABLE,
                trigger_state_table=TRIGGER_STATE_TABLE,
                event_bus_name=EVENT_BUS_NAME,
            )
            shared_utils_layer = os.environ.get("SHARED_UTILS_LAYER_ARN", SHARED_UTILS_LAYER_ARN)
            # The trigger Lambda imports aws_lambda_powertools directly, so it
            # needs the AWS-managed Powertools layer (shared-utilities provides
            # shared_utilities/requests but not Powertools).
            trigger_lambda_layer_arns = [
                arn for arn in (shared_utils_layer, POWERTOOLS_LAYER_ARN) if arn
            ]

            # Entry nodes from the EDGES, not from array position. See
            # domain/entry_nodes.py for what this replaces and why it mattered.
            from domain.entry_nodes import (  # noqa: PLC0415 — lazy (test-light)
                assert_subject_satisfiable,
                entry_instance_ids,
            )

            entry_ids = entry_instance_ids(non_trigger_nodes, pipeline.configuration.edges)
            assert_subject_satisfiable(
                [n for n in non_trigger_nodes if n.instance_id in set(entry_ids)],
                definitions=node_definitions or {},
                trigger_can_supply_subject=_trigger_can_supply_subject(trigger_nodes),
            )

            trigger_lambda_env = {
                # Triggers StartExecution against the
                # environment ALIAS ARN so new runs bind to the current published
                # version, while in-flight runs keep the version they started on.
                # Falls back to the bare state-machine ARN if no alias was set.
                "STATE_MACHINE_ARN": sfn_alias_arn or sfn_arn,
                "PIPELINE_ID": pipeline_id,
                "TENANT_ID": tenant_id,
                # Who hears about a refused automated start (TriggerRejected).
                "PIPELINE_NAME": pipeline.name or "",
                "PIPELINE_OWNER_ID": (
                    getattr(pipeline, "owner_id", None)
                    or getattr(pipeline, "created_by", None)
                    or ""
                ),
                "RUNTIME_DATA_BUCKET": os.environ.get("RUNTIME_DATA_BUCKET", RUNTIME_DATA_BUCKET),
                # Flows down the SFN context to producer nodes so the MediaConvert
                # proxy finalize can copy the proxy into the managed Derived bucket.
                "DERIVED_BUCKET": os.environ.get("DERIVED_BUCKET", DERIVED_BUCKET),
                # A JSON list: a graph may have more than one root, and seeding
                # only one left the others reading an empty input.
                "ENTRY_INSTANCE_IDS": json.dumps(entry_ids),
                # The trigger writes its canonical output.json to
                # nodes/{TRIGGER_INSTANCE_ID}/output.json so downstream nodes'
                # {{nodes.<trigger_alias>.output.*}} references resolve via the
                # uniform node_output_uri lookup. Empty when the pipeline has no
                # trigger node (the write is then skipped).
                "TRIGGER_INSTANCE_ID": (trigger_nodes[0].instance_id if trigger_nodes else ""),
                "MAX_CONCURRENT_EXECUTIONS": str(max_concurrent),
                # TriggerRejected is published here (the trigger role is granted it),
                # on EventsV2 when the environment has it.
                "EVENT_BUS_NAME": EVENT_BUS_NAME,
                **(
                    {"EVENT_BUS_ARN": os.environ["EVENT_BUS_ARN"]}
                    if ":event-busv2/" in os.environ.get("EVENT_BUS_ARN", "")
                    else {}
                ),
                # Powertools Metrics requires a namespace; the trigger handler
                # creates Metrics() with no explicit namespace and emits a
                # cold-start metric, which raises SchemaValidationError without
                # this env var. The namespace is scoped to
                # {prefix}-{environment} so two deployments sharing an AWS
                # account (for example two prefixes in the same environment) do not merge their
                # pipeline metrics into one namespace, where identical
                # dimensions would make per-deployment dashboards and alarms
                # read each other's data.
                "POWERTOOLS_METRICS_NAMESPACE": _trigger_metrics_namespace(),
                # Bookkeeping tables. These were never set, so the
                # run-group gate and execution stamp in the worker ran as no-ops
                # on every deployed pipeline. RUN_GROUPS_TABLE is the PIPELINES
                # table — run-group rows are RUNGROUP# items there.
                "EXECUTIONS_TABLE": EXECUTIONS_TABLE,
                "RUN_GROUPS_TABLE": PIPELINES_TABLE,
                "TRIGGER_STATE_TABLE": TRIGGER_STATE_TABLE,
                # Condition evaluation (asset-conditions-trigger) reads asset
                # state over the platform API.
                "ASSET_SERVICE_URL": ASSET_SERVICE_URL,
                "PLATFORM_API_BASE_URL": PLATFORM_API_BASE_URL,
                # Compound trigger: the compiled condition list. The
                # worker reads no pipeline config at runtime, so it rides the env.
                # Empty for every single-event trigger.
                "TRIGGER_CONDITIONS": _compound_trigger_conditions_env(trigger_nodes),
                # Event params: the event facts the worker copies into every
                # service-event run's params. Empty when no trigger declares any.
                "TRIGGER_EVENT_PARAMS": _trigger_event_params_env(trigger_nodes),
                # opt-in row fan-out and its deploy-wide cap.
                "TRIGGER_SUBJECT_EXPANSION": _subject_expansion_env(trigger_nodes),
                "MAX_SEGMENT_ROW_FANOUT": MAX_SEGMENT_ROW_FANOUT,
                # The reference kinds the trigger declares it runs on. A domain event
                # naming a segment (an item added to a collection) starts a run ON the
                # segment only when the pipeline accepts segments; otherwise on the asset.
                "TRIGGER_SUBJECT_KINDS": _subject_kinds_env(trigger_nodes),
                # Pipeline state: the group key the worker resolves
                # into context.state_group, and single flight. Empty without state.
                "PIPELINE_STATE": _pipeline_state_env(pipeline.configuration.settings.state, asl),
            }

        # First deploy (no prior manifest) → enable the ESM so the pipeline
        # starts processing immediately. Redeploy → honour the user's active
        # flag so a disabled pipeline stays buffered after re-provision.
        first_deploy = existing_manifest is None
        desired_enabled = True if first_deploy else bool(pipeline.active)

        trigger_resources = provisioner.create_trigger_resources(
            pipeline_id,
            triggers=trigger_configs,
            event_bus_name=event_bus_name,
            sfn_arn=sfn_arn,
            trigger_lambda_code_bucket=trigger_lambda_code_bucket,
            trigger_lambda_code_key=trigger_lambda_code_key,
            # The trigger's own role, not the node role (falls back to the node
            # role only for a pipeline with no triggers, where no Lambda is made).
            trigger_lambda_role_arn=trigger_role_arn or role_arn,
            trigger_lambda_layer_arns=trigger_lambda_layer_arns,
            trigger_lambda_env=trigger_lambda_env,
            max_concurrent_executions=max_concurrent,
            enabled=desired_enabled,
            tenant_id=tenant_id,
            replay_from=deploy_started_at,
        )

        # A pipeline that no longer has an ordered trigger loses its ordered stage:
        # nothing forwards to the FIFO queue any more, so its mapping and both queues
        # are removed (and deregistered) rather than left polling an empty queue.
        if (
            existing_manifest is not None
            and getattr(existing_manifest, "fifo_queue_arn", "")
            and not getattr(trigger_resources, "fifo_queue_arn", "")
        ):

            def _log_stale(kind: str, arn: str, exc: BaseException) -> None:
                logger.warning(
                    "Could not remove the retired ordered trigger stage",
                    extra={"pipeline_id": pipeline_id, "kind": kind, "arn": arn, "error": str(exc)},
                )

            _delete_ordered_stage(provisioner, existing_manifest, _log_stale)
            _deregister_ordered_runtime_resources(
                tenant_id=tenant_id, pipeline_id=pipeline_id, manifest=existing_manifest
            )

        if trigger_resources.dlq_arn:

            def _delete_dlq(arn: str, provisioner=provisioner) -> None:
                safe_delete(lambda: provisioner._delete_sqs_queue(arn))  # noqa: SLF001

            tracker.track("sqs-dlq", trigger_resources.dlq_arn, _delete_dlq)
        if trigger_resources.queue_arn:

            def _delete_q(arn: str, provisioner=provisioner) -> None:
                safe_delete(lambda: provisioner._delete_sqs_queue(arn))  # noqa: SLF001

            tracker.track("sqs", trigger_resources.queue_arn, _delete_q)
        prior_fifo = {
            getattr(existing_manifest, "fifo_queue_arn", "") if existing_manifest else "",
            getattr(existing_manifest, "fifo_dlq_arn", "") if existing_manifest else "",
        }
        for fifo_arn, kind in (
            (getattr(trigger_resources, "fifo_dlq_arn", ""), "sqs-fifo-dlq"),
            (getattr(trigger_resources, "fifo_queue_arn", ""), "sqs-fifo"),
        ):
            # Only a FIFO queue this deploy created is rolled back; one carried over
            # from the last deploy may hold records waiting for their group.
            if fifo_arn and fifo_arn not in prior_fifo:

                def _delete_fifo(arn: str, provisioner=provisioner) -> None:
                    safe_delete(lambda: provisioner._delete_sqs_queue(arn))  # noqa: SLF001

                tracker.track(kind, fifo_arn, _delete_fifo)
        if trigger_resources.trigger_lambda_arn:

            def _delete_trigger_fn(arn: str, provisioner=provisioner) -> None:
                safe_delete(lambda: provisioner._delete_lambda(arn))  # noqa: SLF001

            tracker.track(
                "trigger-lambda", trigger_resources.trigger_lambda_arn, _delete_trigger_fn
            )
        prior_route_arns = {
            arn
            for trig in (existing_manifest.triggers.values() if existing_manifest else [])
            for arn in trig.all_rule_arns()
            if arn
        }
        for rule_arn in trigger_resources.rule_arns:
            # Only a route THIS deploy created is rolled back. A subscriber that
            # already existed (same name, reconciled in place) belongs to the live
            # pipeline; deleting it on a failed redeploy would take the running
            # version's trigger with it. Classic put_rule is an upsert, so a rule
            # keeps the old behaviour (tracked either way).
            if rule_arn in prior_route_arns and _route_kind(rule_arn) != "rule":
                continue

            # Both the bus AND the name come from a rule ARN. A multi-rule trigger
            # (asset-conditions-trigger) names its rules by condition id, so an
            # index-based recomputation would miss every rule but the first; and
            # without the bus DeleteRule hits the DEFAULT bus, which is how a
            # rolled-back deploy once left its rule live on the custom bus.
            # delete_trigger_route dispatches on the ARN's kind.
            def _delete_route(_arn: str, provisioner=provisioner) -> None:
                safe_delete(lambda: provisioner.delete_trigger_route(_arn))

            tracker.track(f"route-{_route_kind(rule_arn)}", rule_arn, _delete_route)

        # --------------------------------------------------------------
        # STEP 6 — Finalize: build manifest + atomic write
        # --------------------------------------------------------------
        _update_sub_stage(repo, tenant_id, pipeline_id, "finalizing", expected_token)

        manifest_lambdas: dict[str, LambdaResourceEntry] = {}
        for node in non_trigger_nodes:
            arn = lambda_arns.get(node.alias)
            if arn is None:
                continue
            _s3_uri, code_sha256 = artifact_resolver(node.node_type)
            node_runtime = str(node_definitions[node.node_type].get("runtime", "python3.13"))
            manifest_lambdas[node.instance_id] = LambdaResourceEntry(
                arn=arn,
                node_instance_id=node.instance_id,
                node_type=node.node_type,
                version=node.version or node_definitions[node.node_type].get("version", "1.0.0"),
                code_sha256=code_sha256,
                config_hash=compute_config_hash(runtime_configuration(node.configuration)),
                layers_hash=compute_layers_hash(
                    _layer_arns_for_runtime(
                        node_runtime,
                        node_layers=list(node_definitions[node.node_type].get("layers") or []),
                        node_type=node.node_type,
                    )
                ),
                # The step's own sizing, so a step override does not read as drift on
                # every later deploy.
                memory_size=int(
                    step_definition(node_definitions[node.node_type], node).get("memory_mb", 1024)
                ),
                timeout=int(
                    step_definition(node_definitions[node.node_type], node).get("timeout_s", 300)
                ),
                site=node.site or "home",
                ephemeral_storage=int(
                    step_definition(node_definitions[node.node_type], node).get(
                        "ephemeral_storage_mb"
                    )
                    or 512
                ),
            )

        manifest_triggers: dict[str, TriggerResourceEntry] = {}
        grouped = getattr(trigger_resources, "rule_arns_by_trigger", None) or []
        for idx, node in enumerate(trigger_nodes):
            trigger_type = node.configuration.get("trigger_type", "eventbridge")
            if trigger_type == "scheduler":
                rule_arns: list[str] = []  # scheduler ARNs are not returned by the provisioner
            elif idx < len(grouped):
                rule_arns = list(grouped[idx])
            elif idx < len(trigger_resources.rule_arns):
                # Provisioner without grouping (tests / older double): one per trigger.
                rule_arns = [trigger_resources.rule_arns[idx]]
            else:
                rule_arns = []
            # A route the provisioner made a Scheduler schedule is recorded as one,
            # so undeploy deletes it from its own group (the recorded ARN carries it).
            if rule_arns and all(_route_kind(a) == "schedule" for a in rule_arns):
                trigger_type = "scheduler"
            manifest_triggers[node.instance_id] = TriggerResourceEntry(
                node_instance_id=node.instance_id,
                trigger_type=trigger_type,
                arn=rule_arns[0] if rule_arns else "",
                pattern_hash=_trigger_pattern_hash(node),
                rule_arns=rule_arns,
            )

        # Per-pipeline step-failure DLQ (self-contained lifecycle): create it at
        # deploy so the execution_event_processor can route this pipeline's
        # terminal step failures to a queue that lives and dies with the
        # pipeline. Best-effort — a DLQ-provision failure must not fail the
        # deploy (the feature degrades to "no dead-letter" until the next
        # deploy), so it is recorded only when creation succeeds.
        step_dlq_arn = ""
        step_dlq_url = ""
        try:
            redrive_arn = _resolve_step_dlq_redrive_arn()
            step_dlq_url, step_dlq_arn = provisioner.ensure_step_failure_dlq(
                pipeline_id, redrive_function_arn=redrive_arn
            )
        except Exception:  # noqa: BLE001 — DLQ is additive; never fail the deploy
            logger.exception(
                "Failed to provision per-pipeline step-failure DLQ",
                extra={"pipeline_id": pipeline_id},
            )

        manifest = ResourceManifest(
            iam_role_arn=role_arn,
            iam_role_id=deployed_role_id,
            sfn_arn=sfn_arn,
            sfn_version_arn=sfn_version_arn,
            sfn_alias_arn=sfn_alias_arn,
            sfn_definition_hash=sfn_definition_hash,
            sfn_log_group=sfn_log_group,
            lambdas=manifest_lambdas,
            sqs_queue_arn=trigger_resources.queue_arn or "",
            sqs_dlq_arn=trigger_resources.dlq_arn or "",
            step_dlq_arn=step_dlq_arn,
            step_dlq_url=step_dlq_url,
            trigger_lambda_arn=trigger_resources.trigger_lambda_arn or "",
            trigger_role_arn=trigger_role_arn,
            esm_uuid=trigger_resources.esm_uuid or "",
            fifo_queue_arn=getattr(trigger_resources, "fifo_queue_arn", "") or "",
            fifo_dlq_arn=getattr(trigger_resources, "fifo_dlq_arn", "") or "",
            fifo_esm_uuid=getattr(trigger_resources, "fifo_esm_uuid", "") or "",
            triggers=manifest_triggers,
            graph_hash=compute_graph_hash(
                pipeline.configuration.nodes, pipeline.configuration.edges
            ),
            step_settings_hash=compute_step_settings_hash(
                pipeline.configuration.nodes, pipeline.configuration.settings
            ),
            deployed_at=_now_iso(),
            deployed_by=user_id,
            pipeline_version=pipeline.current_version,
            # The state grant this deploy gave the role; 0 = none.
            state_epoch=(
                pipeline.configuration.settings.state.epoch
                if pipeline.configuration.settings.state
                else 0
            ),
            state_partitions=(
                pipeline.configuration.settings.state.partitions
                if pipeline.configuration.settings.state
                else 0
            ),
            state_hash=_state_hash(pipeline.configuration.settings),
        )

        # As-ran snapshot: persist the FULL pipeline graph
        # keyed by current_version — this is the version the just-published SFN
        # version (sfn_version_arn :N) executes, so Visual Replay can hydrate the
        # exact graph that ran even after the pipeline is later edited. Uses the
        # same serialized `configuration` shape the canvas already deserializes.
        #
        # Playback: the snapshot ALSO carries the immutable compiler
        # manifest (compiled state name → authored node identity), and the
        # write is FATAL — a published pipeline version without its manifest
        # is a deploy failure, because Playback enrichment never recompiles
        # historical definitions at read time.
        from domain.compiler_manifest import (  # noqa: PLC0415 — lazy (test-light)
            CompilerManifestError,
            build_compiler_manifest,
        )

        try:
            # MUST be the same node list that produced `asl` above: STEP 3 removes
            # eventbridge-pattern nodes from `non_trigger_nodes` and then overlays
            # the catalog's authoritative category/execution_pattern. The canvas
            # persists every node as category="flow"/execution_pattern="lambda",
            # so `pipeline.configuration.nodes` disagrees with the compiled graph
            # on both membership AND state kind — a conditional/approval node
            # would claim different __choice/__decision router names than the ASL
            # contains, and this fail-closed manifest turns that into a
            # PIPE_COMPILER_MANIFEST deploy failure.
            plan_states, plan_choices, plan_approvals = sfn_gen.naming_plan(
                non_trigger_nodes, pipeline.configuration.edges
            )
            compiler_manifest = build_compiler_manifest(
                asl,
                state_names=plan_states,
                choice_state_names=plan_choices,
                approval_choice_names=plan_approvals,
                nodes_by_id={
                    n.instance_id: {
                        "node_type": n.node_type,
                        "node_version": n.version,
                        "alias": n.alias,
                    }
                    for n in non_trigger_nodes
                },
                pipeline_id=pipeline_id,
                pipeline_version=pipeline.current_version,
                sfn_definition_hash=sfn_definition_hash,
                generated_at=_now_iso(),
            )
        except CompilerManifestError as exc:
            raise DeployError(
                "PIPE_COMPILER_MANIFEST",
                "deploy",
                f"Compiler manifest could not be built for version "
                f"{pipeline.current_version}: {exc}",
            ) from exc

        try:
            repo.create_version(
                tenant_id=tenant_id,
                pipeline_id=pipeline_id,
                version=pipeline.current_version,
                snapshot={
                    "configuration": pipeline.configuration.model_dump(mode="json"),
                    "compiler_manifest": compiler_manifest,
                },
            )
        except Exception as exc:
            # Previously best-effort; now fatal by design.
            # A deployed version whose snapshot/manifest never landed would be
            # a run Playback can never enrich, discovered only at render time.
            raise DeployError(
                "PIPE_VERSION_SNAPSHOT",
                "deploy",
                f"Failed to persist version snapshot + compiler manifest for "
                f"version {pipeline.current_version}",
            ) from exc

        new_token = uuid.uuid4().hex
        repo.finalize_deployment(
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            status="deployed",
            version_token=new_token,
            resource_manifest=manifest.to_dict(),
            state_machine_arn=sfn_arn,
            lambda_arns=lambda_arns,
            active=desired_enabled,
            # The just-published SFN version runs current_version, so that is
            # now the live/deployed version.
            deployed_version=pipeline.current_version,
        )
        tracker.clear()

        # Pipeline state: an epoch raise resets state, and a removed node
        # instance's private step rows go. After the new manifest is final, so a
        # failed deploy never deletes state the live version still reads.
        _sweep_state_after_deploy(
            existing_manifest, pipeline, tenant_id=tenant_id, pipeline_id=pipeline_id
        )

        # Delete every route the previous deploy owned that this one no longer
        # uses: a removed trigger condition, or — when the environment moved to
        # EventsV2 / Scheduler — the classic rule a subscriber or schedule now
        # replaces. Only after the new manifest is final, so a failed redeploy
        # never strips the live version's routes. Best-effort: an undeleted route
        # stays registered for the teardown sweeper and is logged.
        _delete_superseded_routes(
            provisioner,
            previous=existing_manifest,
            current_route_arns=set(trigger_resources.rule_arns),
            pipeline_id=pipeline_id,
        )

        # Prune old published SFN/Lambda versions to stay within AWS quotas
        # Best-effort: never fails an otherwise-good
        # deploy. Protects the just-published version + the recent safety
        # window; hot-window-execution cross-referencing arrives later.
        if sfn_definition_changed:
            try:
                provisioner.prune_state_machine_versions(
                    sfn_arn, keep_version_arns={sfn_version_arn}
                )
                for entry in manifest_lambdas.values():
                    if ":function:" in entry.arn:
                        fn_name = entry.arn.split(":function:")[-1].split(":")[0]
                        provisioner.prune_lambda_versions(fn_name)
            except Exception:  # noqa: BLE001 — hygiene must never break a deploy
                logger.exception(
                    "Version pruning failed (non-fatal)",
                    extra={"pipeline_id": pipeline_id},
                )

        # A pipeline deployed before triggers shared a tenant role still owns its
        # per-pipeline trigger role. The trigger Lambda was just moved onto the
        # tenant role (create_trigger_resources refreshes Role), so retire the old
        # one now that the new manifest no longer references it.
        _retire_legacy_trigger_role(
            provisioner,
            tenant_id=tenant_id,
            previous=existing_manifest.trigger_role_arn if existing_manifest else "",
            current=trigger_role_arn,
        )

        # Record runtime-created resources for teardown sweeping (best-effort).
        _register_runtime_resources(
            tenant_id=tenant_id,
            pipeline_id=pipeline_id,
            role_arn=role_arn,
            sfn_arn=sfn_arn,
            lambda_arns=lambda_arns,
            trigger_resources=trigger_resources,
            user_id=user_id,
            sfn_log_group=sfn_log_group,
            trigger_role_arn=trigger_role_arn,
        )

        # --------------------------------------------------------------
        # STEP 7 — Publish PipelineDeployed (best-effort)
        # --------------------------------------------------------------
        _publish_event(
            "PipelineDeployed",
            {
                "pipeline_id": pipeline_id,
                "tenant_id": tenant_id,
                "deployed_by": user_id,
                "creator_principal_type": creator_principal_type,
                "pipeline_name": pipeline_name,
                "state_machine_arn": sfn_arn,
                "lambda_count": len(manifest_lambdas),
                "trigger_count": len(manifest_triggers),
                # The webhooks domain activates exactly these trigger endpoints and
                # deactivates any other trigger endpoint of this pipeline.
                "webhook_trigger_instance_ids": [
                    n.instance_id for n in trigger_nodes if n.node_type == "webhook-trigger"
                ],
                "active": bool(desired_enabled),
            },
            events_client=events_client,
        )

        logger.info(
            "Pipeline deployed",
            extra={
                "pipeline_id": pipeline_id,
                "lambda_count": len(manifest_lambdas),
                "trigger_count": len(manifest_triggers),
                "sfn_arn": sfn_arn,
            },
        )

        return {
            "status": "deployed",
            "pipeline_id": pipeline_id,
            "tenant_id": tenant_id,
            "state_machine_arn": sfn_arn,
            "lambda_arns": lambda_arns,
            "resource_summary": {
                "lambda_count": len(manifest_lambdas),
                "trigger_count": len(manifest_triggers),
            },
            "version_token": new_token,
        }

    except Exception as exc:  # noqa: BLE001 — rollback + persist + re-raise
        failed_arns = tracker.rollback_all()
        logger.exception(
            "Deploy failed; rollback attempted",
            extra={
                "pipeline_id": pipeline_id,
                "failed_rollback_arns": failed_arns,
            },
        )
        _handle_failure(
            repo,
            tenant_id,
            pipeline_id,
            exc,
            failed_arns=failed_arns,
            user_id=user_id,
            creator_principal_type=creator_principal_type,
            pipeline_name=pipeline_name,
            events_client=events_client,
        )
        # Nobody asked for this deploy — an automatic patch adoption did.
        # Put the pin back so the row matches the definition that is still live.
        if event.get("trigger") == "node_patch":
            _revert_adopted_node_patch(
                repo,
                tenant_id,
                pipeline_id,
                event.get("adoption") or {},
                reason=str(exc),
            )
        raise


def _node_to_trigger_config(node: Any, pipeline_id: str = "", tenant_id: str = "") -> Any:
    """Build a ``TriggerConfig`` from a trigger-category node.

    Derives an EventBridge event pattern from the trigger node type when the
    node config doesn't already carry an explicit ``event_pattern`` (or a
    ``schedule_expression``). Each trigger node type maps to a dedicated
    pattern builder so EventBridge ``PutRule`` always receives a valid pattern.
    """
    from domain.models import TriggerConfig  # noqa: PLC0415
    from domain.run_concurrency import trigger_node_cap  # noqa: PLC0415
    from domain.trigger_provisioner import (  # noqa: PLC0415
        build_agent_trigger_pattern,
        build_batch_settled_pattern,
        build_connector_event_pattern,
        build_connector_ingest_pattern,
        build_manual_trigger_pattern,
        build_pipeline_event_pattern,
        build_representation_registered_pattern,
        build_service_event_pattern,
        build_webhook_trigger_pattern,
    )

    cfg = node.configuration or {}
    event_pattern = cfg.get("event_pattern")
    # The schedule-trigger node manifest names its parameter ``cron_expression``
    # (with ``timezone``, ``enabled`` and ``payload_override``); only an older
    # hand-written config used ``schedule_expression``. Reading just the latter is
    # why a canvas-authored schedule provisioned nothing (defect P-1).
    schedule_expression = cfg.get("schedule_expression") or (
        cfg.get("cron_expression") if node.node_type == "schedule-trigger" else None
    )

    # When the node config carries neither a pre-built event pattern nor a
    # schedule expression, derive an EventBridge pattern from the trigger node
    # type. Schedule triggers intentionally rely on schedule_expression and get
    # no event pattern.
    if not event_pattern and not schedule_expression:
        pattern_builders = {
            "manual-trigger": lambda: build_manual_trigger_pattern(tenant_id, pipeline_id),
            "agent-trigger": lambda: build_agent_trigger_pattern(tenant_id, pipeline_id),
            "connector-event-trigger": lambda: build_connector_event_pattern(tenant_id, cfg),
            "connector-ingest-trigger": lambda: build_connector_ingest_pattern(tenant_id, cfg),
            "representation-registered-trigger": lambda: build_representation_registered_pattern(
                tenant_id, cfg
            ),
            "service-event-trigger": lambda: build_service_event_pattern(tenant_id, cfg),
            "pipeline-event-trigger": lambda: build_pipeline_event_pattern(tenant_id, cfg),
            "batch-settled-trigger": lambda: build_batch_settled_pattern(tenant_id, cfg),
            "webhook-trigger": lambda: build_webhook_trigger_pattern(
                tenant_id, pipeline_id, node.instance_id, cfg
            ),
        }
        builder = pattern_builders.get(node.node_type)
        if builder is not None:
            event_pattern = builder()
        elif node.node_type in ("asset-conditions-trigger", "metadata-trigger"):
            # One EventBridge rule PER CONDITION, each named by its condition id: a representation rule and a metadata rule have no
            # filterable field in common, so a single union rule would have to
            # drop every filter and invoke the trigger on every asset event in the
            # tenant. Per-rule names also mean a condition change adds/removes
            # exactly that rule on redeploy.
            from domain.models import TriggerRuleSpec  # noqa: PLC0415
            from domain.trigger_provisioner import (  # noqa: PLC0415
                build_asset_conditions_patterns,
                build_metadata_trigger_patterns,
            )

            per_condition = (
                build_metadata_trigger_patterns(tenant_id, cfg)
                if node.node_type == "metadata-trigger"
                else build_asset_conditions_patterns(tenant_id, cfg)
            )
            return TriggerConfig(
                trigger_type=cfg.get("trigger_type", "eventbridge"),
                # Legacy single-pattern field left empty on purpose: the rules
                # list is authoritative and the provisioner reads rule_specs().
                event_pattern=None,
                schedule_expression=None,
                max_concurrent_executions=trigger_node_cap(cfg),
                rules=[
                    TriggerRuleSpec(rule_id=cond_id, event_pattern=pattern)
                    for cond_id, pattern in per_condition
                ],
            )

    ordered = node.node_type == "connector-event-trigger" and cfg.get("ordered") is True
    supersede_waiting = cfg.get("supersede_waiting") is True
    if supersede_waiting and not ordered:
        # Coalescing waiting records only exists on the FIFO stage.
        raise ValueError("supersede_waiting requires ordered")
    schedule_extra: dict[str, Any] = {}
    if schedule_expression:
        payload = cfg.get("payload_override")
        schedule_extra = {
            "schedule_timezone": cfg.get("timezone") or None,
            "schedule_enabled": cfg.get("enabled", True) is not False,
            "schedule_payload": payload if isinstance(payload, dict) else {},
        }
    return TriggerConfig(
        trigger_type=cfg.get("trigger_type", "eventbridge"),
        event_pattern=event_pattern,
        schedule_expression=schedule_expression,
        max_concurrent_executions=trigger_node_cap(cfg),
        ordered=ordered,
        supersede_waiting=supersede_waiting,
        event_types=(
            [str(t) for t in cfg.get("event_types") or [] if isinstance(t, str)] if ordered else []
        ),
        **schedule_extra,
    )


# ---------------------------------------------------------------------------
# Undeploy
# ---------------------------------------------------------------------------


_SCHEDULER_GROUP_NAME = "default"


def _delete_scheduler_schedule(schedule_name: str, region: str) -> None:
    """Delete an EventBridge Scheduler schedule, swallowing not-found errors."""
    import boto3
    from botocore.exceptions import ClientError

    client = boto3.client("scheduler", region_name=region)
    try:
        client.delete_schedule(Name=schedule_name, GroupName=_SCHEDULER_GROUP_NAME)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code in {"ResourceNotFoundException", "NotFoundException"}:
            return
        raise


def undeploy_pipeline(
    event: dict[str, Any],
    *,
    repo: Any = None,
    provisioner: Any = None,
    events_client: Any = None,
) -> dict[str, Any]:
    """Reverse-dependency teardown of every AWS resource owned by a pipeline.

    Deletions proceed best-effort — each failure is recorded in
    ``deletion_errors`` but does not abort the flow. The pipeline row's
    manifest is cleared at the end so future deploys always see a clean
    slate.
    """
    tenant_id = event["tenant_id"]
    pipeline_id = event["pipeline_id"]
    final_status = event.get("final_status", "deleted") or "deleted"
    user_id = event.get("user_id", "") or ""

    repo = _get_repository(repo)
    provisioner = _get_provisioner(provisioner)

    pipeline = repo.get(tenant_id, pipeline_id)
    if pipeline is None:
        logger.info(
            "Undeploy called on missing pipeline; nothing to do",
            extra={"pipeline_id": pipeline_id, "tenant_id": tenant_id},
        )
        return {
            "status": final_status,
            "pipeline_id": pipeline_id,
            "deletion_errors": [],
        }

    from domain.resource_manifest import ResourceManifest  # noqa: PLC0415

    manifest_dict = pipeline.resource_manifest
    manifest = ResourceManifest.from_dict(manifest_dict) if manifest_dict else None
    deletion_errors: list[dict[str, str]] = []

    def _record_error(stage: str, arn: str, exc: BaseException) -> None:
        deletion_errors.append(
            {
                "stage": stage,
                "arn": arn,
                "error": f"{type(exc).__name__}: {exc}",
            }
        )

    if manifest is not None:
        # 1. EventBridge rules — every rule each trigger owns, each deleted on ITS
        # bus. The previous loop deleted by bare name with no bus, which
        # DeleteRule resolves against the DEFAULT bus: the not-found was logged as
        # "already deleted" and the rule stayed live on the custom bus (the exact
        # failure _delete_eventbridge_rule's docstring records for rollback).
        # EventsV2 subscribers and Scheduler schedules are deleted the same way,
        # dispatched on the recorded ARN's kind — before the queue they deliver to,
        # so no in-flight delivery dead-letters against a queue already gone.
        for trig in manifest.triggers.values():
            for rule_arn in trig.all_rule_arns():
                if not rule_arn:
                    continue
                kind = _route_kind(rule_arn)
                if kind == "rule" and trig.trigger_type != "eventbridge":
                    continue
                try:
                    if kind == "rule":
                        rule_bus, rule_name = split_event_rule_arn(rule_arn)
                        provisioner._delete_eventbridge_rule(rule_name, rule_bus)  # noqa: SLF001
                    else:
                        provisioner.delete_trigger_route(rule_arn)
                except Exception as exc:  # noqa: BLE001 — best-effort
                    _record_error(
                        {"rule": "eventbridge_rule", "subscriber": "eventsv2_subscriber"}.get(
                            kind, "scheduler_schedule"
                        ),
                        rule_arn,
                        exc,
                    )

        # 2. Scheduler schedules recorded by an older deploy as a bare name in
        # group ``default`` (no schedule ARN in rule_arns).
        for trig in manifest.triggers.values():
            if trig.trigger_type == "scheduler" and not trig.rule_arns:
                schedule_name = trig.arn.rsplit("/", 1)[-1] if trig.arn else ""
                if schedule_name and _route_kind(trig.arn) != "schedule":
                    try:
                        _delete_scheduler_schedule(
                            schedule_name, os.environ.get("AWS_REGION", REGION)
                        )
                    except Exception as exc:  # noqa: BLE001 — best-effort
                        _record_error("scheduler_schedule", trig.arn, exc)

        # 3. Event source mappings + Trigger Lambda. The ordered stage first: its
        # gate mapping reads the FIFO queue, and both queues go with it.
        _delete_ordered_stage(provisioner, manifest, _record_error)
        if manifest.trigger_lambda_arn and manifest.sqs_queue_arn:
            try:
                provisioner.delete_event_source_mapping(
                    function_name=manifest.trigger_lambda_arn,
                    queue_arn=manifest.sqs_queue_arn,
                )
            except Exception as exc:  # noqa: BLE001 — best-effort
                _record_error("event_source_mapping", manifest.trigger_lambda_arn, exc)

        if manifest.trigger_lambda_arn:
            try:
                provisioner._delete_lambda(manifest.trigger_lambda_arn)  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001 — best-effort
                _record_error("trigger_lambda", manifest.trigger_lambda_arn, exc)

        # 4. SQS queues (main + DLQ)
        # Delete the step-DLQ's event-source mapping BEFORE the queue itself so
        # the redrive consumer stops polling a queue that is about to vanish.
        if manifest.step_dlq_arn:
            redrive_arn = _resolve_step_dlq_redrive_arn()
            if redrive_arn:
                try:
                    provisioner.delete_event_source_mapping(  # noqa: SLF001
                        function_name=redrive_arn, queue_arn=manifest.step_dlq_arn
                    )
                except Exception as exc:  # noqa: BLE001 — best-effort
                    _record_error("step_dlq_esm", manifest.step_dlq_arn, exc)

        for queue_arn in (manifest.sqs_queue_arn, manifest.sqs_dlq_arn, manifest.step_dlq_arn):
            if queue_arn:
                try:
                    provisioner._delete_sqs_queue(queue_arn)  # noqa: SLF001
                except Exception as exc:  # noqa: BLE001 — best-effort
                    _record_error("sqs_queue", queue_arn, exc)

        # 5. SFN state machine
        if manifest.sfn_arn:
            try:
                provisioner._delete_state_machine(manifest.sfn_arn)  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001 — best-effort
                _record_error("state_machine", manifest.sfn_arn, exc)

        # 5b. SFN vended log group — after the state machine, so nothing is
        # still writing to it. Deleting the group also drops its subscription
        # filter, so there is no separate filter teardown.
        if getattr(manifest, "sfn_log_group", ""):
            try:
                provisioner.delete_sfn_log_group(manifest.sfn_log_group)
            except Exception as exc:  # noqa: BLE001 — best-effort
                _record_error("sfn_log_group", manifest.sfn_log_group, exc)

        # 6. Lambdas
        for lambda_entry in manifest.lambdas.values():
            if lambda_entry.arn:
                try:
                    provisioner._delete_lambda(lambda_entry.arn)  # noqa: SLF001
                except Exception as exc:  # noqa: BLE001 — best-effort
                    _record_error("lambda", lambda_entry.arn, exc)

        # 7. IAM roles (policies detached inside _delete_iam_role). The trigger
        # role first: the trigger Lambda it belonged to was deleted in step 5. Only
        # a legacy per-pipeline trigger role is deleted here; the tenant's shared
        # one is left for the tenant's other pipelines (and the stack sweeper).
        if getattr(manifest, "trigger_role_arn", "") and not _is_tenant_trigger_role(
            manifest.trigger_role_arn
        ):
            trigger_role_name = _role_name_from_arn(manifest.trigger_role_arn)
            try:
                provisioner._delete_iam_role(trigger_role_name)  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001 — best-effort
                _record_error("iam_trigger_role", manifest.trigger_role_arn, exc)
        if manifest.iam_role_arn:
            role_name = _role_name_from_arn(manifest.iam_role_arn)
            try:
                provisioner._delete_iam_role(role_name)  # noqa: SLF001
            except Exception as exc:  # noqa: BLE001 — best-effort
                _record_error("iam_role", manifest.iam_role_arn, exc)

    # 8. Pipeline state (spec pipeline-state-live-entities) — only for a delete
    # or uninstall. An undeploy back to draft keeps state, like a disable. After the
    # roles, so no step of this pipeline can still write a row. Never blocks the
    # delete: what remains expires by TTL.
    if final_status == "deleted":
        _erase_pipeline_state(tenant_id, pipeline_id)

    # Clear the pipeline row regardless of partial-cleanup outcome.
    new_token = uuid.uuid4().hex
    repo.clear_deployment(
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        new_status=final_status,
        new_version_token=new_token,
    )

    # Remove runtime-resource registry records for this pipeline (best-effort).
    _deregister_runtime_resources(tenant_id=tenant_id, pipeline_id=pipeline_id, manifest=manifest)

    if deletion_errors:
        logger.warning(
            "PIPE_CLEANUP_PARTIAL — some deletions failed",
            extra={
                "pipeline_id": pipeline_id,
                "deletion_error_count": len(deletion_errors),
                "deletion_errors": deletion_errors,
            },
        )

    if final_status == "deleted":
        _publish_event(
            "PipelineDeleted",
            {
                "pipeline_id": pipeline_id,
                "tenant_id": tenant_id,
                "deleted_by": user_id,
            },
            events_client=events_client,
        )

    return {
        "status": final_status,
        "pipeline_id": pipeline_id,
        "deletion_errors": deletion_errors,
    }


# ---------------------------------------------------------------------------
# Test (ephemeral execution)
# ---------------------------------------------------------------------------


_DEFAULT_TEST_TIMEOUT_SECONDS = 600


def test_pipeline(
    event: dict[str, Any],
    *,
    repo: Any = None,
    execution_repo: Any = None,
    provisioner: Any = None,
    sfn_gen: Any = None,
    node_definitions: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run a pipeline's graph against an ephemeral SFN state machine.

    When the pipeline is already ``DEPLOYED`` the existing IAM role and
    Lambdas are reused — only a fresh SFN state machine (possibly scoped
    to a subset of the graph) is created. For non-deployed pipelines the
    full four-tier provisioning runs, but every resource is tagged as
    ephemeral (``mlake:test=true`` + ``mlake:ttl``) so the test-cleanup
    Lambda sweeps it on TTL expiry. The deployed pipeline row is NEVER
    mutated — this is the test-flow invariant.
    """
    from domain.models import DeploymentStatus, Execution, ExecutionStatus, NodeCategory

    tenant_id = event["tenant_id"]
    pipeline_id = event["pipeline_id"]
    test_payload = event.get("test_payload", {}) or {}
    start_from = event.get("start_from")
    stop_at = event.get("stop_at")
    user_id = event.get("user_id", "") or ""
    timeout_seconds = int(event.get("timeout_seconds") or _DEFAULT_TEST_TIMEOUT_SECONDS)

    repo = _get_repository(repo)
    execution_repo = _get_execution_repository(execution_repo)
    provisioner = _get_provisioner(provisioner)
    sfn_gen = _get_sfn_generator(sfn_gen)

    pipeline = repo.get(tenant_id, pipeline_id)
    if pipeline is None:
        raise DeployError("PIPE_NOT_FOUND", "fetch", f"Pipeline {pipeline_id} not found")

    # Ephemeral test resources carry the same slug as the deployed ones, so a
    # test run's state machine / Lambdas are identifiable in the console. Read-
    # only: a test run never freezes the slug (only a real deploy does). No-op
    # for the deployed-reuse branch (which addresses existing resources by their
    # manifest ARNs).
    if pipeline.resource_slug is not None:
        test_slug = pipeline.resource_slug
    else:
        from shared_utilities.resource_naming import pipeline_resource_slug  # noqa: PLC0415

        test_slug = pipeline_resource_slug(pipeline.name or "")
    provisioner.set_pipeline_name(test_slug)

    configuration = pipeline.configuration
    if start_from is not None:
        from domain.testing import extract_graph_subset  # noqa: PLC0415

        configuration = extract_graph_subset(configuration, start_from, stop_at)

    non_trigger_nodes = [n for n in configuration.nodes if n.category != NodeCategory.TRIGGER]
    if not non_trigger_nodes:
        raise DeployError(
            "PIPE_TEST_EMPTY_GRAPH",
            "test",
            "Test subset contains no executable nodes",
        )

    node_types_needed = {n.node_type for n in non_trigger_nodes}
    if node_definitions is None:
        node_versions = _build_node_version_map(non_trigger_nodes)
        node_definitions = _fetch_node_definitions(node_types_needed, node_versions)

    # ecs_fargate nodes compile against the shared dispatcher. Gate BEFORE the
    # provisioning branch below: the ephemeral path creates an IAM role, node
    # Lambdas and task definitions, so gating after it would leak every one of
    # them on an environment that can never run the test anyway. `ecs_aliases`
    # is reused when overlaying dispatcher ARNs onto the ASL further down.
    ecs_aliases = _ecs_fargate_aliases(non_trigger_nodes, node_definitions)
    if ecs_aliases and not ECS_DISPATCHER_FN_ARN:
        raise DeployError(
            "PIPE_ECS_UNCONFIGURED",
            "test",
            "Pipeline contains ecs_fargate node(s) "
            f"({', '.join(sorted(ecs_aliases))}) but ECS_DISPATCHER_FN_ARN is not "
            "configured — deploy the pipelines service stack with the ECS node tier.",
        )

    # Pipeline state: the test run's group, resolved from ``test_payload``
    # as the trigger output with the same resolver the trigger worker uses, BEFORE
    # anything is provisioned — an unresolvable template starts nothing.
    test_state_group = _test_state_group(configuration.settings, test_payload)

    now_epoch = _now_epoch()
    ttl_epoch = now_epoch + timeout_seconds + 60

    # Decide resource scope.
    deployed = pipeline.status == DeploymentStatus.DEPLOYED and pipeline.resource_manifest

    lambda_arns: dict[str, str]
    role_arn: str

    if deployed:
        # Reuse deployed Lambdas + IAM role. Only a NEW ephemeral SFN is
        # created below — never touch the deployed SFN ARN or manifest.
        from domain.resource_manifest import ResourceManifest  # noqa: PLC0415

        manifest = ResourceManifest.from_dict(pipeline.resource_manifest or {})
        # A draft with state needs the deployed role to hold the matching grant.
        # Patching a live role for a test run would widen it from a draft, so the
        # test is refused instead.
        draft_state = configuration.settings.state
        if draft_state is not None and manifest.state_partitions != draft_state.partitions:
            raise DeployError(
                "PIPE_TEST_STATE_UNGRANTED",
                "test",
                "The deployed pipeline's role has no pipeline-state grant for "
                f"{draft_state.partitions} partition(s) (it has "
                f"{manifest.state_partitions or 'none'}). Deploy the pipeline once with "
                "state enabled before testing it.",
            )
        role_arn = manifest.iam_role_arn
        lambda_arns = {}
        for node in non_trigger_nodes:
            entry = manifest.lambdas.get(node.instance_id)
            if entry is None:
                raise DeployError(
                    "PIPE_TEST_MISSING_LAMBDA",
                    "test",
                    f"No deployed Lambda for instance_id={node.instance_id}",
                )
            lambda_arns[node.alias] = entry.arn
    else:
        # Ephemeral provisioning — IAM role + Lambdas + (fresh) SFN. Integration
        # bindings are resolved first, exactly as a deploy does, so a test run of a
        # keyed node gets its key and a bad reference fails before anything exists.
        integration_bindings, integration_policy = _resolve_integration_grants(
            provisioner, pipeline_id, tenant_id, non_trigger_nodes, node_definitions
        )
        role_arn = provisioner.create_iam_role(
            pipeline_id,
            tenant_id=tenant_id,
            node_types={node.node_type for node in non_trigger_nodes},
            live_source=bool(_live_source_aliases(non_trigger_nodes, node_definitions)),
            # The ephemeral role gets the same state grant a deploy would.
            state=_state_grant(tenant_id, pipeline_id, configuration.settings),
        )
        provisioner.apply_integration_secrets_policy(
            pipeline_id, tenant_id=tenant_id, policy=integration_policy
        )
        lambda_arns = {}
        service_env = _node_service_env()
        for node in non_trigger_nodes:
            node_defn = step_definition(node_definitions[node.node_type], node)
            execution_pattern = str(node_defn.get("execution_pattern", "lambda"))
            if execution_pattern == "aws_batch":
                # GPU tier: a Batch job definition instead of a task definition;
                # the state machine invokes the same dispatcher, which reads
                # `context.compute` and calls SubmitJob.
                lambda_arns[node.alias] = provisioner.create_node_job_definition(
                    pipeline_id,
                    node,
                    str(node_defn.get("image_uri") or ""),
                    task_role_arn=role_arn,
                    memory_mb=int(node_defn.get("memory_mb") or 0) or None,
                    vcpus=int(node_defn.get("vcpus") or 0) or None,
                    gpu_count=int(node_defn.get("gpu_count") or 1),
                    extra_env=service_env,
                    architecture=node_defn.get("architecture") or None,
                    timeout_seconds=_batch_timeout(node),
                )
                continue
            if execution_pattern == "ecs_fargate":
                # Fargate node: register the task definition; the ephemeral
                # state machine invokes the shared dispatcher for this alias
                # (overlaid at generate below), which resolves this family.
                lambda_arns[node.alias] = provisioner.create_node_task_definition(
                    pipeline_id,
                    node,
                    str(node_defn.get("image_uri") or ""),
                    # Same per-pipeline identity the node Lambdas below use;
                    # the derived bucket's tenant-isolation policy requires it.
                    task_role_arn=role_arn,
                    memory_mb=int(node_defn.get("memory_mb") or 0) or None,
                    cpu_units=int(node_defn.get("cpu_units") or 0) or None,
                    extra_env=service_env,
                    # The image build publishes the platform it built for; the
                    # task definition must match it or every task fails at start.
                    architecture=node_defn.get("architecture") or None,
                    ephemeral_storage_gb=int(node_defn.get("ephemeral_storage_gb") or 0) or None,
                )
                continue
            s3_uri = node_defn["artifact_s3_uri"]
            runtime = str(node_defn.get("runtime", "python3.13"))
            layers = _layer_arns_for_runtime(
                runtime,
                node_layers=list(node_defn.get("layers") or []),
                node_type=node.node_type,
            )
            lambda_arns[node.alias] = provisioner.create_node_lambda(
                pipeline_id,
                node,
                role_arn,
                s3_uri,
                runtime=runtime,
                handler=node_defn.get("handler") or None,
                architecture=node_defn.get("architecture") or None,
                layer_arns=layers if layers else None,
                extra_env={**service_env, **integration_bindings.env_for(node.instance_id)},
                memory_mb=int(node_defn.get("memory_mb") or 0) or None,
                timeout_s=int(node_defn.get("timeout_s") or 0) or None,
                ephemeral_storage_mb=int(node_defn.get("ephemeral_storage_mb") or 0) or None,
                # Ephemeral test provisioning — a leftover function from a
                # previous test run may hold an env-decrypt grant bound to a
                # deleted ephemeral role; recreate it.
                recreate_on_conflict=True,
            )

    # Always create a NEW ephemeral SFN state machine — even when deployed.
    asl = sfn_gen.generate(
        non_trigger_nodes,
        configuration.edges,
        configuration.settings,
        lambda_arns=_overlay_dispatcher_arns(lambda_arns, ecs_aliases),
        trigger_aliases=_trigger_alias_map(configuration.nodes),
        # The test namespace (t{epoch}) and one-day TTLs: a test run reads and
        # writes freely and never sees deployed state.
        node_state=_node_state_map(node_definitions),
        state_context=_state_context(
            configuration.settings, tenant_id=tenant_id, pipeline_id=pipeline_id, test=True
        ),
        node_max_retries=_node_max_retries_map(node_definitions),
        node_parameters=_node_parameters_map(node_definitions),
    )

    # Name it deterministically so tests can assert tags and rediscover it.
    test_exec_suffix = uuid.uuid4().hex[:8]
    resource_prefix = os.environ.get("RESOURCE_PREFIX", RESOURCE_PREFIX)
    environment = os.environ.get("ENVIRONMENT", ENVIRONMENT)
    ephemeral_sfn_name = (
        f"{resource_prefix}-{environment}-sfn-{pipeline_id[:12]}-test-{test_exec_suffix}"
    )
    # Clamp to SFN's 80-character limit.
    ephemeral_sfn_name = ephemeral_sfn_name[:80]

    import json as _json  # noqa: PLC0415 — local alias for clarity

    sfn_resp = provisioner._sfn.create_state_machine(  # noqa: SLF001
        name=ephemeral_sfn_name,
        definition=_json.dumps(asl),
        roleArn=role_arn,
        type="STANDARD",
        tags=[
            {"key": key, "value": value}
            for key, value in merge_custom_tags(
                {
                    "mlake:tenant": tenant_id,
                    "mlake:pipeline": pipeline_id,
                    "mlake:test": "true",
                    "mlake:ttl": str(ttl_epoch),
                }
            ).items()
        ],
    )
    ephemeral_sfn_arn = sfn_resp["stateMachineArn"]

    # Build the SFN execution input. Node data is exchanged via deterministic
    # S3 keys (not SFN state), so StartExecution carries only execution context.
    # The test payload is surfaced under ``context.test_payload`` for the
    # diagnostic run; a real ingest seeds the first node's input.json via the
    # trigger worker.
    execution_id = f"test_{uuid.uuid4().hex[:8]}"
    correlation_id = test_payload.get("correlation_id") or uuid.uuid4().hex

    sfn_input = {
        "context": {
            "tenant_id": tenant_id,
            "pipeline_id": pipeline_id,
            # Every node reads both; a missing key fails the state with States.Runtime.
            # A test run is always started by the calling user.
            "pipeline_name": pipeline.name,
            "triggered_by": user_id,
            "data_bucket": os.environ.get("RUNTIME_DATA_BUCKET", RUNTIME_DATA_BUCKET),
            "derived_bucket": DERIVED_BUCKET,
            "execution_prefix": f"test/{tenant_id}/{pipeline_id}/{execution_id}/",
            "correlation_id": correlation_id,
            # Every node reads these; a test run has no subject and no parent run, and is
            # the top of its own chain.
            "input_subjects": [],
            "parent_execution_id": "",
            "parent_pipeline_id": "",
            "root_execution_id": execution_id,
            "is_test": True,
            "test_payload": test_payload,
            # Every start path writes it; "" when the run has no group.
            "state_group": test_state_group,
        },
    }

    # A test run a person starts acts as that person on collections routes (design:
    # pipeline-run-as). Their name goes on the run's record BEFORE the start, and a
    # failure here fails the test, so no node of the run can call while the record says
    # nobody started it.
    if user_id:
        execution_repo.record_run_starter(tenant_id, execution_id, pipeline_id, user_id)
    # Before the start, and fatal to it: a child of this run reads its root from the row.
    execution_repo.record_run_root(tenant_id, execution_id, pipeline_id, execution_id)

    exec_resp = provisioner._sfn.start_execution(  # noqa: SLF001
        stateMachineArn=ephemeral_sfn_arn,
        name=execution_id,
        input=_json.dumps(sfn_input),
    )
    execution_arn = exec_resp["executionArn"]

    # Record the test execution with is_test=True and 24h TTL.
    execution = Execution(
        execution_id=execution_id,
        tenant_id=tenant_id,
        pipeline_id=pipeline_id,
        pipeline_name=pipeline.name,
        pipeline_version=pipeline.current_version,
        status=ExecutionStatus.RUNNING,
        state_machine_arn=ephemeral_sfn_arn,
        execution_arn=execution_arn,
        start_time=_now_iso(),
        trigger_source="test",
        ttl=now_epoch + 86400,
        is_test=True,
    )
    try:
        execution_repo.create_execution(tenant_id, execution)
    except ValueError:
        # The starter record above created the row. Fill in the rest around it.
        execution_repo.update_execution(
            tenant_id,
            execution_id,
            {
                "pipeline_name": execution.pipeline_name,
                "pipeline_version": execution.pipeline_version,
                "status": execution.status.value,
                "state_machine_arn": execution.state_machine_arn,
                "execution_arn": execution.execution_arn,
                "start_time": execution.start_time,
                "trigger_source": execution.trigger_source,
                "ttl": execution.ttl,
                "is_test": True,
            },
        )

    logger.info(
        "Test execution started",
        extra={
            "pipeline_id": pipeline_id,
            "execution_id": execution_id,
            "ephemeral_sfn_arn": ephemeral_sfn_arn,
            "reused_deployed_resources": bool(deployed),
            "start_from": start_from,
            "stop_at": stop_at,
        },
    )

    return {
        "status": "started",
        "pipeline_id": pipeline_id,
        "execution_arn": execution_arn,
        "test_execution_id": execution_id,
        "ephemeral_sfn_arn": ephemeral_sfn_arn,
        "reused_deployed_resources": bool(deployed),
        "user_id": user_id,
    }


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


_ACTION_DISPATCH = {
    "deploy": deploy_pipeline,
    "undeploy": undeploy_pipeline,
    "test": test_pipeline,
}


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> Any:  # noqa: ARG001
    """Dispatch on ``event["action"]`` to the matching lifecycle function.

    Unknown / missing actions raise :class:`DeployError` with code
    ``PIPE_DISPATCH`` so the error surface stays stable.
    """
    action = event.get("action", "")
    pipeline_id = event.get("pipeline_id", "unknown")

    logger.info(
        "Deploy Lambda invoked",
        extra={"action": action, "pipeline_id": pipeline_id},
    )

    fn = _ACTION_DISPATCH.get(action)
    if fn is None:
        raise DeployError(
            "PIPE_DISPATCH",
            "dispatch",
            f"Unknown action: {action!r}",
        )

    with requester_label(event):
        return fn(event)
