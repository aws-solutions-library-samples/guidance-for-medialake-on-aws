"""A connector's runtime resources as a plan: ordered steps with one shared rollback.

Provisioning a connector creates several AWS resources in sequence, each depending on
what came before (a queue's ARN goes into the role, the role into the function, the
function into its trigger). Each resource is one step here: a function that creates it
and records what it made, under the camelCase keys
:meth:`ConnectorProvisioner.deprovision_connector` reads. A shape's plan is its steps in
order, and :func:`run_plan` runs them with one rollback: when any step raises, every
resource recorded so far is deleted, best-effort, and the original error is re-raised
with whatever the rollback could not delete attached (``RETAINED_ATTRIBUTE``).

Two shapes exist:

* the **queue shape** (:data:`QUEUE_PLAN`, the S3 connector): a dead-letter queue, an
  ingestion queue the bucket's events are routed to, a worker on its own role fed by
  that queue, the bucket's EventBridge notifications, an optional upload CORS rule and
  an error alarm;
* the **poll shape** (:data:`POLL_PLAN`): a worker on its own role, ticked by a
  Scheduler schedule.

A step reads its inputs from the run's spec (what the caller asked for) and from
``run.values`` (what earlier steps produced). Steps never catch their own failures
unless the resource is best-effort, so a required step's failure always rolls back.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from domain.declaration import WorkerFunction
from domain.ingest_mode import tick_minutes
from domain.poll_interval import tick_input, tick_schedule_expression
from domain.worker_settings import (
    CONFIG_VARIABLE,
    DEPLOYMENT_NAME_VARIABLE,
    check_environment,
    encode_settings,
)

from shared_utilities import queue_tags
from shared_utilities.custom_tags import merge_custom_tags
from shared_utilities.live_sources.metrics import DEFAULT_NAMESPACE as CONNECTOR_METRICS_NAMESPACE
from shared_utilities.live_sources.metrics import NAMESPACE_ENV as METRICS_NAMESPACE_VARIABLE
from shared_utilities.runtime_network import with_runtime_network
from shared_utilities.sdk_retry import with_sdk_retry_env

logger = Logger(child=True)

__all__ = [
    "POLL_PLAN",
    "QUEUE_PLAN",
    "PlanRun",
    "PollWorkerSpec",
    "StepHook",
    "counted_steps",
    "created_hook",
    "step_hook",
    "QueueWorkerSpec",
    "WorkerFunctionsSpec",
    "error_code",
    "function_queue_arns",
    "function_queue_variables",
    "run_plan",
    "v2_bus_arn",
]

#: Visibility timeout for a Tier-1 DLQ, in seconds: at least the platform DLQ
#: escalator's function timeout, or Lambda refuses the event source mapping that feeds
#: the failed-message inbox (``PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS``).
ESCALATOR_VISIBILITY_TIMEOUT_SECONDS = 300
#: SQS retention for both queues: 14 days.
QUEUE_RETENTION_SECONDS = "1209600"


def error_code(exc: Exception) -> str:
    """The AWS error code of a botocore ``ClientError`` ("" for anything else)."""
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        return str((response.get("Error") or {}).get("Code") or "")
    return ""


def v2_bus_arn() -> str:
    """This deployment's EventsV2 bus ARN from ``EVENT_BUS_ARN``, or ``""``."""
    arn = os.environ.get("EVENT_BUS_ARN", "")
    return arn if ":event-busv2/" in arn else ""


@dataclass(frozen=True)
class QueueWorkerSpec:
    """What a queue-shape (S3) connector is provisioned with."""

    connector_id: str
    tenant_id: str
    bucket_name: str
    bucket_region: str
    event_bus_name: str
    version_s3_bucket: str
    version_s3_key: str
    prefix: str | None = None
    max_receive_count: int = 3
    visibility_timeout_multiplier: int = 6
    lambda_timeout_seconds: int = 300
    deployed_version: str | None = None
    lambda_layers: Sequence[str] | None = None
    connector_config: dict[str, Any] | None = None
    max_concurrency: int | None = None
    version_retention: dict | None = None
    asset_service_url: str = ""
    asset_api_execute_arn: str = ""
    human_review_table: str = ""
    checksum_compute_queue_url: str = ""
    checksum_compute_queue_arn: str = ""
    health_sns_topic_arn: str = ""
    upload_permission: str = "read_only"
    ownership: str = "customer"
    connector_type: str = ""
    part_ingest: bool = False

    @property
    def short_id(self) -> str:
        return self.connector_id[:8]


@dataclass(frozen=True)
class PollWorkerSpec:
    """What a poll-shape connector is provisioned with."""

    connector_id: str
    tenant_id: str
    state_pk: str
    connectors_table: str
    platform_api_base_url: str
    connector_config: dict[str, Any]
    integration_ids: Sequence[str]
    execute_api_arns: Sequence[str]
    version_s3_bucket: str
    version_s3_key: str
    deployed_version: str
    lambda_layers: Sequence[str]
    tick_role_arn: str
    lambda_settings: dict[str, Any] | None = None
    required_environment: Sequence[str] | None = None
    integrations_cmk_arn: str = ""
    delete_rows: bool = False
    owns_state: bool = False
    hooks_queue_arn: str = ""
    webhook_key_secret_name: str = ""
    connector_type: str = ""
    event_bus_name: str = ""
    published_detail_types: Sequence[str] = ()
    #: The type's declared extra worker functions, each fed by its own queue.
    functions: Sequence[WorkerFunction] = ()

    @property
    def settings(self) -> dict[str, Any]:
        return dict(self.lambda_settings or {})


@dataclass(frozen=True)
class WorkerFunctionsSpec:
    """What the worker-function steps read, for building functions beside an existing
    worker (an upgrade to a version that declares one the connector lacks).

    :class:`PollWorkerSpec` carries the same attributes, so the steps take either.
    """

    connector_id: str
    tenant_id: str
    version_s3_bucket: str
    version_s3_key: str
    lambda_layers: Sequence[str]
    connector_config: dict[str, Any]
    functions: Sequence[WorkerFunction]
    lambda_settings: dict[str, Any] | None = None

    @property
    def settings(self) -> dict[str, Any]:
        return dict(self.lambda_settings or {})


#: Called with ``(key, value)`` each time a step records something on a run
#: (:func:`created_hook`).
CreatedHook = Callable[[str, Any], None]

#: The hook a run in progress sets, like :data:`_STEP_HOOK`, so the plans stay free of
#: any knowledge of what listens.
_CREATED_HOOK: ContextVar[CreatedHook | None] = ContextVar(
    "connector_plan_created_hook", default=None
)


@contextmanager
def created_hook(hook: CreatedHook | None) -> Iterator[None]:
    """Report everything a plan run inside the block records, as it records it.

    A build that is killed part-way never reaches its last step, so the caller that
    must know what exists (the runtime registry) learns of each resource when the step
    that made it writes it, not when the plan ends.
    """
    token = _CREATED_HOOK.set(hook)
    try:
        yield
    finally:
        _CREATED_HOOK.reset(token)


class _Recorded(dict):
    """A dict that tells the enclosing :func:`created_hook` about every key written.

    The hook is best-effort: a hook that raises never fails the step that wrote.
    """

    def _notify(self, key: str, value: Any) -> None:
        hook = _CREATED_HOOK.get()
        if hook is None:
            return
        try:
            hook(key, value)
        except Exception as exc:  # noqa: BLE001 — bookkeeping must not fail a build
            logger.warning("Created-resource hook failed", extra={"key": key, "error": str(exc)})

    def __setitem__(self, key: str, value: Any) -> None:
        super().__setitem__(key, value)
        self._notify(key, value)

    def update(self, *args: Any, **kwargs: Any) -> None:
        for key, value in dict(*args, **kwargs).items():
            self[key] = value


@dataclass
class PlanRun:
    """One provisioning run: its inputs, and what its steps made so far."""

    provisioner: Any
    spec: Any
    #: Resources created so far, under the keys ``deprovision_connector`` reads.
    created: dict[str, Any] = field(default_factory=dict)
    #: Intermediate values steps hand to later steps (ARNs, URLs, names).
    values: dict[str, Any] = field(default_factory=dict)
    #: What the provisioning answers, beyond ``created``.
    result: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # Writes after this point are reported to the run's :func:`created_hook`; what a
        # caller seeded (the bucket name) is not something a step made.
        self.created = _Recorded(self.created)
        self.result = _Recorded(self.result)


Step = Callable[[PlanRun], None]


#: Called with a step's key just before it runs (``on_step`` of :func:`run_plan`).
StepHook = Callable[[str], None]

#: Steps that only shape what the plan answers: nothing is built, so they are neither
#: reported as progress nor counted.
BOOKKEEPING_STEPS = frozenset(
    {
        "queue_shape_result",
        "poll_shape_result",
        "poll_shape_functions_result",
        "landing_shape_result",
    }
)

#: The hook :func:`run_plan` falls back to. A run in progress sets it (``step_hook``)
#: so the provisioner's own calls, several layers above this module, need no extra
#: parameter and the plans stay free of any knowledge of what listens.
_STEP_HOOK: ContextVar[StepHook | None] = ContextVar("connector_plan_step_hook", default=None)


def counted_steps(steps: Sequence[Step]) -> list[str]:
    """The keys (function names) of the steps that build something, in order."""
    return [step.__name__ for step in steps if step.__name__ not in BOOKKEEPING_STEPS]


@contextmanager
def step_hook(hook: StepHook | None) -> Iterator[None]:
    """Report every plan step run inside the block to ``hook``."""
    token = _STEP_HOOK.set(hook)
    try:
        yield
    finally:
        _STEP_HOOK.reset(token)


def run_plan(
    run: PlanRun,
    steps: Sequence[Step],
    *,
    failure_message: str,
    on_step: StepHook | None = None,
) -> None:
    """Run ``steps`` in order; on a failure delete what they made and re-raise.

    ``on_step`` (default: the hook of the enclosing :func:`step_hook`) is called with
    each building step's key before it runs. A hook that raises fails the run, which
    rolls back like any failed step.
    """
    hook = on_step or _STEP_HOOK.get()
    prov = run.provisioner
    connector_id = run.spec.connector_id
    try:
        for step in steps:
            if hook is not None and step.__name__ not in BOOKKEEPING_STEPS:
                hook(step.__name__)
            step(run)
    except Exception as exc:
        # Compensating teardown: a failed deploy never leaves orphaned infrastructure.
        # Cleanup errors are logged but never mask the original error.
        logger.error(
            failure_message,
            extra={
                "connector_id": connector_id,
                "error": str(exc),
                "created_resources": sorted(run.created),
            },
        )
        try:
            prov._note_retained(exc, prov.deprovision_connector(connector_id, run.created))
            logger.info(
                "Rolled back partially created connector resources",
                extra={"connector_id": connector_id},
            )
        except Exception as cleanup_exc:  # noqa: BLE001 — never mask the original error
            logger.error(
                "Rollback after provisioning failure encountered errors",
                extra={"connector_id": connector_id, "error": str(cleanup_exc)},
            )
        raise


def _connector_tags(spec: Any, **extra: str) -> dict[str, str]:
    return merge_custom_tags(
        {"ConnectorId": spec.connector_id, "TenantId": spec.tenant_id, **extra}
    )


def _function_tags(spec: Any) -> dict[str, str]:
    return merge_custom_tags(
        {
            "ConnectorId": spec.connector_id,
            "TenantId": spec.tenant_id,
            "ManagedBy": "medialake-connector-service",
        }
    )


def _queue_arn(prov: Any, queue_url: str) -> str:
    attrs = prov.sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])
    return attrs["Attributes"]["QueueArn"]


# --- Queue shape ------------------------------------------------------------------


def dead_letter_queue(run: PlanRun) -> None:
    """The Tier-1 DLQ, the ingestion queue's redrive target. There is no Tier-2 queue."""
    prov, spec = run.provisioner, run.spec
    names = prov._names
    url = prov.sqs.create_queue(
        QueueName=names.dlq_tier1(spec.connector_id),
        Attributes={
            "MessageRetentionPeriod": QUEUE_RETENTION_SECONDS,
            # At least the escalator's own timeout, or attaching it fails.
            "VisibilityTimeout": str(ESCALATOR_VISIBILITY_TIMEOUT_SECONDS),
        },
        # Discovery tags put this queue on the platform observability read path. The
        # replay target is the ingestion queue's name, deterministic before it exists.
        tags=queue_tags.dlq_tags(
            domain="connectors",
            replay_target=names.ingestion_queue(spec.connector_id),
            extra=_connector_tags(spec, Tier="1"),
        ),
    )["QueueUrl"]
    run.created["dlqTier1Url"] = url
    run.values["dlq_t1_url"] = url
    run.values["dlq_t1_arn"] = _queue_arn(prov, url)


def dlq_escalator(run: PlanRun) -> None:
    """The platform escalator reads the DLQ, so a dead message reaches the inbox on
    arrival. Best effort, and never for a satellite (see ``_attach_dlq_escalator``)."""
    run.provisioner._attach_dlq_escalator(
        run.values["dlq_t1_arn"], run.spec.connector_id, run.created
    )


def ingestion_queue(run: PlanRun) -> None:
    """The queue the bucket's events land in, redriving to the DLQ."""
    prov, spec = run.provisioner, run.spec
    redrive = json.dumps(
        {"deadLetterTargetArn": run.values["dlq_t1_arn"], "maxReceiveCount": spec.max_receive_count}
    )
    url = prov.sqs.create_queue(
        QueueName=prov._names.ingestion_queue(spec.connector_id),
        Attributes={
            "VisibilityTimeout": str(
                spec.visibility_timeout_multiplier * spec.lambda_timeout_seconds
            ),
            "MessageRetentionPeriod": QUEUE_RETENTION_SECONDS,
            "RedrivePolicy": redrive,
        },
        tags=queue_tags.main_queue_tags(domain="connectors", extra=_connector_tags(spec)),
    )["QueueUrl"]
    run.created["sqsQueueUrl"] = url
    run.values["queue_url"] = url
    run.values["queue_arn"] = _queue_arn(prov, url)


def s3_event_route(run: PlanRun) -> None:
    """Route the bucket's S3 events to the ingestion queue.

    EventsV2 subscribers where the deployment runs V2, else a classic rule on the
    default bus; same body either way. When the queue-stats trigger is reachable, the
    route also nudges it with a static ``{tenant_id, connector_id}`` payload so the
    queue gauge updates on arrival, not only on drain. A first-part-intake connector
    always gets the classic rule: the shared V2 ``aws.s3`` source admits only the
    connector detail types, and widening it would put every UploadPart in the Region
    on the V2 bus.
    """
    prov, spec = run.provisioner, run.spec
    queue_arn = run.values["queue_arn"]
    rule_name = prov._names.eventbridge_rule(spec.connector_id)
    pattern = prov._build_event_pattern(spec.bucket_name, spec.prefix, part_ingest=spec.part_ingest)
    stats_queue_arn = prov._reachable_stats_queue_arn(
        os.environ.get("QUEUE_STATS_TRIGGER_QUEUE_ARN", ""), spec.connector_id
    )
    routes = None if spec.part_ingest else prov._connector_routes()
    if routes is not None:
        tags = _connector_tags(spec)
        arns: list[str] = []
        run.created["eventBridgeSubscriberArns"] = ""
        for name, target, transformer in prov._route_targets(
            rule_name, queue_arn, stats_queue_arn, spec.tenant_id, spec.connector_id
        ):
            arns.append(
                routes.create(
                    name=name,
                    event_pattern=pattern,
                    target_arn=target,
                    transformer=transformer,
                    tags=tags,
                )
            )
            # Recorded as each is created, so rollback removes what exists.
            run.created["eventBridgeSubscriberArns"] = ",".join(arns)
        run.values["rule_name"] = ""
        return

    prov.events.put_rule(
        Name=rule_name,
        EventPattern=pattern,
        State="ENABLED",
        Description=f"S3 events for connector {spec.connector_id}",
        Tags=[{"Key": k, "Value": v} for k, v in _connector_tags(spec).items()],
    )
    # Recorded before the targets, so a target or policy failure still removes it.
    run.created["eventBridgeRuleName"] = rule_name
    run.values["rule_name"] = rule_name
    targets: list[dict[str, Any]] = [{"Id": f"connector-{spec.short_id}", "Arn": queue_arn}]
    if stats_queue_arn:
        targets.append(
            {
                "Id": f"connector-{spec.short_id}-stats",
                "Arn": stats_queue_arn,
                # The trigger shape parse_trigger() accepts; the ids are known now.
                "InputTransformer": {
                    "InputPathsMap": {},
                    "InputTemplate": json.dumps(
                        {"detail": {"tenant_id": spec.tenant_id, "connector_id": spec.connector_id}}
                    ),
                },
            }
        )
    prov.events.put_targets(Rule=rule_name, Targets=targets)
    policy = json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "AllowEventBridgeSend",
                    "Effect": "Allow",
                    "Principal": {"Service": "events.amazonaws.com"},
                    "Action": "sqs:SendMessage",
                    "Resource": queue_arn,
                    "Condition": {
                        "ArnEquals": {
                            "aws:SourceArn": f"arn:aws:events:{prov._region}:*:rule/{rule_name}"
                        }
                    },
                }
            ],
        }
    )
    prov.sqs.set_queue_attributes(QueueUrl=run.values["queue_url"], Attributes={"Policy": policy})


def queue_worker_role(run: PlanRun) -> None:
    """The worker's own scoped role. There is no shared role and no fallback."""
    prov, spec = run.provisioner, run.spec
    human_review_table_arn = (
        f"arn:aws:dynamodb:{prov._region}:{prov.account_id}:table/{spec.human_review_table}"
        if spec.human_review_table
        else ""
    )
    role_arn = prov._create_connector_role(
        connector_id=spec.connector_id,
        tenant_id=spec.tenant_id,
        bucket_name=spec.bucket_name,
        queue_arn=run.values["queue_arn"],
        dlq_t1_arn=run.values["dlq_t1_arn"],
        event_bus_name=spec.event_bus_name,
        asset_api_execute_arn=spec.asset_api_execute_arn,
        human_review_table_arn=human_review_table_arn,
        checksum_compute_queue_arn=spec.checksum_compute_queue_arn,
        upload_permission=spec.upload_permission,
        prefix=spec.prefix,
        connector_type=spec.connector_type,
        part_ingest=spec.part_ingest,
    )
    run.created["connectorRoleArn"] = role_arn
    run.values["role_arn"] = role_arn


def _queue_worker_environment(spec: QueueWorkerSpec) -> dict[str, str]:
    return {
        "CONNECTOR_ID": spec.connector_id,
        "TENANT_ID": spec.tenant_id,
        "DEPLOYED_VERSION": spec.deployed_version or "1.0.0",
        "PLATFORM_API_BASE_URL": spec.asset_service_url,
        # Legacy name, same value: published artifacts are immutable and read it.
        # Retire once no supported connector version reads it.
        "ASSET_SERVICE_URL": spec.asset_service_url,
        "EVENT_BUS_NAME": spec.event_bus_name,
        CONFIG_VARIABLE: encode_settings(spec.connector_config or {}),
        # EventsV2 (only a V2 ARN; empty keeps the connector classic).
        "EVENT_BUS_ARN": v2_bus_arn(),
        # Effective version retention, sent with every registration.
        "VERSION_RETENTION": json.dumps(spec.version_retention or {}, default=str),
        "HUMAN_REVIEW_TABLE": spec.human_review_table,
        "CHECKSUM_COMPUTE_QUEUE_URL": spec.checksum_compute_queue_url,
        "POWERTOOLS_SERVICE_NAME": f"connector-{spec.short_id}",
        "POWERTOOLS_LOG_LEVEL": "INFO",
        "POWERTOOLS_METRICS_NAMESPACE": "MediaLake/Connectors",
    }


def queue_worker_function(run: PlanRun) -> None:
    """The worker function, from the version artifact.

    Outside this account and Region the artifact bucket is not readable by Lambda, so
    the code is downloaded and passed as ``ZipFile``.
    """
    name, arn = _create_queue_function(
        run, run.spec, run.values["role_arn"], created_key="lambdaFunctionName"
    )
    run.values["function_name"] = name
    run.values["function_arn"] = arn


def _create_queue_function(
    run: PlanRun,
    spec: QueueWorkerSpec,
    role_arn: str,
    *,
    created_key: str,
    extra_environment: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Create the queue-shape worker described by ``spec``; answer ``(name, arn)``.

    The function's name is recorded under ``created_key`` as soon as it exists, so a
    later failure still tears it down.
    """
    prov = run.provisioner
    function_name = prov._names.ingest_lambda(spec.connector_id)
    env_vars = {**_queue_worker_environment(spec), **(extra_environment or {})}
    check_environment(env_vars)
    try:
        if prov._is_cross_account_or_region(spec.version_s3_bucket):
            logger.info(
                "Downloading code artifact for cross-account Lambda",
                extra={"bucket": spec.version_s3_bucket, "key": spec.version_s3_key},
            )
            body = boto3.client("s3").get_object(
                Bucket=spec.version_s3_bucket, Key=spec.version_s3_key
            )["Body"]
            code: dict[str, Any] = {"ZipFile": body.read()}
        else:
            code = {"S3Bucket": spec.version_s3_bucket, "S3Key": spec.version_s3_key}
        function_arn = prov.lambda_client.create_function(
            **with_runtime_network(
                {
                    "FunctionName": function_name,
                    "Runtime": "python3.13",
                    "Role": role_arn,
                    "Handler": "handler.handler",
                    "Code": code,
                    "Timeout": spec.lambda_timeout_seconds,
                    "MemorySize": 1024,
                    "Environment": {
                        "Variables": with_sdk_retry_env(env_vars, spec.lambda_timeout_seconds)
                    },
                    "Architectures": ["arm64"],
                    "Layers": list(spec.lambda_layers or []),
                    "Tags": _function_tags(spec),
                    "TracingConfig": {"Mode": "Active"},
                }
            )
        )["FunctionArn"]
        # Recorded as soon as it exists, so a later failure still tears it down.
        run.created[created_key] = function_name
        logger.info(
            "Per-connector Lambda created",
            extra={"function_name": function_name, "version": spec.deployed_version},
        )
        if not prov._wait_for_lambda_active(function_name):
            raise RuntimeError(f"Lambda {function_name} did not become Active within timeout")
        return function_name, function_arn
    except Exception as e:
        logger.error(
            "Failed to create per-connector Lambda",
            extra={"connector_id": spec.connector_id, "error": str(e)},
        )
        raise RuntimeError(f"Per-connector Lambda creation failed: {e}") from e


def queue_trigger(run: PlanRun) -> None:
    """The ingestion queue feeds the worker, ten at a time, partial failures reported."""
    _create_queue_trigger(run, run.spec, run.values["function_arn"])


def _create_queue_trigger(run: PlanRun, spec: QueueWorkerSpec, function_arn: str) -> None:
    prov = run.provisioner
    try:
        kwargs: dict[str, Any] = {
            "EventSourceArn": run.values["queue_arn"],
            "FunctionName": function_arn,
            "BatchSize": 10,
            "Enabled": True,
            "FunctionResponseTypes": ["ReportBatchItemFailures"],
        }
        if spec.max_concurrency:
            kwargs["ScalingConfig"] = {"MaximumConcurrency": int(spec.max_concurrency)}
        uuid = prov.lambda_client.create_event_source_mapping(**kwargs).get("UUID")
        if uuid:
            run.created["eventSourceMappingUUID"] = uuid
            run.values["event_source_mapping_uuid"] = uuid
    except Exception as e:
        logger.error(
            "Failed to create event source mapping",
            extra={"connector_id": spec.connector_id, "error": str(e)},
        )
        raise RuntimeError(f"Event source mapping creation failed: {e}") from e


def bucket_event_notifications(run: PlanRun) -> None:
    """Turn on the bucket's EventBridge notifications (idempotent)."""
    run.provisioner._enable_eventbridge_on_bucket(run.spec.bucket_name)


def upload_cors(run: PlanRun) -> None:
    """Browser uploads need a CORS rule on a customer bucket that opted into uploads.

    A managed bucket's CORS is declared in its CDK construct; a rule written here would
    be dropped by the next deploy.
    """
    spec = run.spec
    if spec.upload_permission == "read_write" and spec.ownership != "managed":
        rule_id = run.provisioner.provision_upload_cors(spec.connector_id, spec.bucket_name)
        if rule_id:
            run.created["uploadCorsRuleId"] = rule_id


def queue_shape_result(run: PlanRun) -> None:
    """What the queue shape answers: its identifiers, then the best-effort extras."""
    created, values, spec = run.created, run.values, run.spec
    result: dict[str, Any] = {
        "sqsQueueUrl": values["queue_url"],
        "sqsQueueArn": values["queue_arn"],
        "dlqTier1Url": values["dlq_t1_url"],
        "dlqTier1Arn": values["dlq_t1_arn"],
        "eventBridgeRuleName": values["rule_name"],
    }
    for key in ("eventBridgeSubscriberArns", "dlqEscalatorMappingUUID"):
        if created.get(key):
            result[key] = created[key]
    if values.get("event_source_mapping_uuid"):
        result["eventSourceMappingUUID"] = values["event_source_mapping_uuid"]
    result["lambdaFunctionName"] = values["function_name"]
    if spec.deployed_version:
        result["deployedVersion"] = spec.deployed_version
    result["connectorRoleArn"] = values["role_arn"]
    if created.get("uploadCorsRuleId"):
        result["uploadCorsRuleId"] = created["uploadCorsRuleId"]
    run.result.update(result)


def error_alarm(run: PlanRun) -> None:
    """An alarm on the worker's Errors (best effort, so not recorded for rollback)."""
    spec = run.spec
    if not spec.health_sns_topic_arn:
        return
    name = run.provisioner.provision_error_alarm(
        connector_id=spec.connector_id,
        tenant_id=spec.tenant_id,
        ingest_lambda_name=run.values["function_name"],
        sns_topic_arn=spec.health_sns_topic_arn,
    )
    if name:
        run.result["errorAlarmName"] = name


#: The queue shape, in creation order.
QUEUE_PLAN: tuple[Step, ...] = (
    dead_letter_queue,
    dlq_escalator,
    ingestion_queue,
    s3_event_route,
    queue_worker_role,
    queue_worker_function,
    queue_trigger,
    bucket_event_notifications,
    upload_cors,
    queue_shape_result,
    error_alarm,
)


# --- Poll shape -------------------------------------------------------------------


def poll_worker_environment(spec: PollWorkerSpec, prov: Any) -> dict[str, str]:
    """The poll worker's environment. Checked before anything is built."""
    variables = {
        "CONNECTOR_ID": spec.connector_id,
        "TENANT_ID": spec.tenant_id,
        # Which deployment the worker belongs to: a worker that writes into a shared
        # remote system tags what it creates with it, and recognises its own.
        DEPLOYMENT_NAME_VARIABLE: prov.deployment_name,
        "CONNECTORS_TABLE": spec.connectors_table,
        "CONNECTOR_STATE_PK": spec.state_pk,
        "PLATFORM_API_BASE_URL": spec.platform_api_base_url,
        "DEPLOYED_VERSION": spec.deployed_version,
        CONFIG_VARIABLE: encode_settings(spec.connector_config),
        "POWERTOOLS_SERVICE_NAME": f"connector-{spec.connector_id[:8]}",
        "POWERTOOLS_LOG_LEVEL": "INFO",
        # Where the worker's live-source metrics land (the gateway reads them there).
        METRICS_NAMESPACE_VARIABLE: CONNECTOR_METRICS_NAMESPACE,
    }
    if spec.event_bus_name and spec.published_detail_types:
        variables["EVENT_BUS_NAME"] = spec.event_bus_name
        # EventsV2 (only a V2 ARN): the publish helper sends there.
        if v2_bus_arn():
            variables["EVENT_BUS_ARN"] = v2_bus_arn()
    return variables


def poll_worker_role(run: PlanRun) -> None:
    prov, spec = run.provisioner, run.spec
    policy = prov._poll_role_policy_document(
        spec.connector_id,
        tenant_id=spec.tenant_id,
        state_pk=spec.state_pk,
        connectors_table=spec.connectors_table,
        function_name=prov._names.poll_lambda(spec.connector_id),
        integration_ids=list(spec.integration_ids),
        execute_api_arns=list(spec.execute_api_arns),
        integrations_cmk_arn=spec.integrations_cmk_arn,
        delete_rows=spec.delete_rows,
        owns_state=spec.owns_state,
        hooks_queue_arn=spec.hooks_queue_arn,
        webhook_key_secret_name=spec.webhook_key_secret_name,
        event_bus_name=spec.event_bus_name,
        published_detail_types=spec.published_detail_types,
        function_queue_arns=function_queue_arns(prov, spec.connector_id, spec.functions),
    )
    role_arn = prov._create_poll_role(
        spec.connector_id, spec.tenant_id, policy, spec.connector_type
    )
    run.created["connectorRoleArn"] = role_arn
    run.values["role_arn"] = role_arn


def poll_worker_function(run: PlanRun) -> None:
    prov, spec = run.provisioner, run.spec
    settings = spec.settings
    function_name = prov._names.poll_lambda(spec.connector_id)
    function_arn = prov.lambda_client.create_function(
        **with_runtime_network(
            {
                "FunctionName": function_name,
                "Runtime": str(settings.get("runtime") or "python3.13"),
                "Role": run.values["role_arn"],
                "Handler": "handler.handler",
                "Code": {"S3Bucket": spec.version_s3_bucket, "S3Key": spec.version_s3_key},
                "Timeout": int(settings.get("timeout_seconds") or 60),
                "MemorySize": int(settings.get("memory_mb") or 512),
                "Environment": {"Variables": run.values["environment"]},
                "Architectures": [str(settings.get("architecture") or "arm64")],
                "Layers": list(spec.lambda_layers or []),
                "Tags": _function_tags(spec),
                "TracingConfig": {"Mode": "Active"},
            }
        )
    )["FunctionArn"]
    run.created["lambdaFunctionName"] = function_name
    run.values["function_name"] = function_name
    run.values["function_arn"] = function_arn
    if not prov._wait_for_lambda_active(function_name):
        raise RuntimeError(f"Lambda {function_name} did not become Active")
    reserved = settings.get("reserved_concurrency")
    if isinstance(reserved, int) and not isinstance(reserved, bool) and reserved > 0:
        prov.lambda_client.put_function_concurrency(
            FunctionName=function_name, ReservedConcurrentExecutions=reserved
        )
    # The worker never raises (failures are recorded on its state rows), so a retried
    # event would only repeat an observe the next tick makes anyway.
    prov.lambda_client.put_function_event_invoke_config(
        FunctionName=function_name, MaximumRetryAttempts=0, MaximumEventAgeInSeconds=120
    )


def tick_schedule(run: PlanRun) -> None:
    """Scheduler ticks the worker every ``pollIntervalMinutes``.

    A new connector has no committed webhook, so it ticks at ``pollIntervalMinutes``
    even when it asks for webhook mode: only the activation commit moves the tick to
    ``reconcileIntervalMinutes``. A schedule left by an earlier attempt is repointed.
    """
    prov, spec = run.provisioner, run.spec
    name = prov._names.tick_schedule(spec.connector_id)
    minutes = tick_minutes(spec.connector_config, None)
    schedule = {
        "Name": name,
        "GroupName": "default",
        "ScheduleExpression": tick_schedule_expression(minutes),
        "FlexibleTimeWindow": {"Mode": "OFF"},
        "State": "ENABLED",
        "Description": f"Ticks connector {spec.connector_id}",
        "Target": {
            "Arn": run.values["function_arn"],
            "RoleArn": spec.tick_role_arn,
            "Input": tick_input(minutes),
            "RetryPolicy": {"MaximumRetryAttempts": 0, "MaximumEventAgeInSeconds": 60},
        },
    }
    try:
        prov.scheduler.create_schedule(**schedule)
    except Exception as e:
        if error_code(e) != "ConflictException":
            raise
        prov.scheduler.update_schedule(**schedule)
    run.created["tickScheduleName"] = name
    run.values["tick_schedule_name"] = name


def poll_shape_result(run: PlanRun) -> None:
    run.result.update(
        {
            "lambdaFunctionName": run.values["function_name"],
            "lambdaFunctionArn": run.values["function_arn"],
            "connectorRoleArn": run.values["role_arn"],
            "tickScheduleName": run.values["tick_schedule_name"],
            "deployedVersion": run.spec.deployed_version,
        }
    )


# --- Declared worker functions (poll shape) -----------------------------------------

#: The longest SQS visibility timeout, 12 hours.
MAX_VISIBILITY_TIMEOUT_SECONDS = 43_200
#: Receives before a worker function's message moves to its dead-letter queue.
WORKER_FUNCTION_MAX_RECEIVES = 3


def _queue_url(prov: Any, name: str) -> str:
    return f"https://sqs.{prov._region}.amazonaws.com/{prov.account_id}/{name}"


def function_queue_arns(
    prov: Any, connector_id: str, functions: Sequence[WorkerFunction]
) -> list[str]:
    """The queue ARNs of a connector's declared functions (deterministic: by name)."""
    return [
        f"arn:aws:sqs:{prov._region}:{prov.account_id}:"
        f"{prov._names.worker_function_queue(connector_id, fn.name)}"
        for fn in functions
    ]


def function_queue_variables(
    prov: Any, connector_id: str, functions: Sequence[WorkerFunction]
) -> dict[str, str]:
    """``{NAME}_QUEUE_URL`` for each declared function: how the main worker reaches it."""
    return {
        fn.queue_url_variable: _queue_url(
            prov, prov._names.worker_function_queue(connector_id, fn.name)
        )
        for fn in functions
    }


def _append(run: PlanRun, key: str, value: str) -> None:
    """Record one more of a list-valued resource, comma-joined like the subscribers."""
    current = [v for v in str(run.created.get(key) or "").split(",") if v]
    run.created[key] = ",".join([*current, value])


def worker_function_queues(run: PlanRun) -> None:
    """A queue and a dead-letter queue for each declared worker function.

    The visibility timeout is six times the function's timeout (Lambda's guidance for
    an SQS source), capped at SQS's 12 hours.
    """
    prov, spec = run.provisioner, run.spec
    names = prov._names
    for fn in spec.functions:
        queue_name = names.worker_function_queue(spec.connector_id, fn.name)
        dlq_url = prov.sqs.create_queue(
            QueueName=names.worker_function_dlq(spec.connector_id, fn.name),
            Attributes={"MessageRetentionPeriod": QUEUE_RETENTION_SECONDS},
            tags=queue_tags.dlq_tags(
                domain="connectors", replay_target=queue_name, extra=_connector_tags(spec)
            ),
        )["QueueUrl"]
        _append(run, "workerFunctionQueueUrls", dlq_url)
        redrive = json.dumps(
            {
                "deadLetterTargetArn": _queue_arn(prov, dlq_url),
                "maxReceiveCount": WORKER_FUNCTION_MAX_RECEIVES,
            }
        )
        url = prov.sqs.create_queue(
            QueueName=queue_name,
            Attributes={
                "VisibilityTimeout": str(
                    min(6 * fn.timeout_seconds, MAX_VISIBILITY_TIMEOUT_SECONDS)
                ),
                "MessageRetentionPeriod": QUEUE_RETENTION_SECONDS,
                "RedrivePolicy": redrive,
            },
            tags=queue_tags.main_queue_tags(domain="connectors", extra=_connector_tags(spec)),
        )["QueueUrl"]
        _append(run, "workerFunctionQueueUrls", url)
        run.values.setdefault("function_queues", {})[fn.name] = (url, _queue_arn(prov, url))
        # The main worker reaches the function through the URL SQS answered.
        run.values["environment"][fn.queue_url_variable] = url


def worker_functions(run: PlanRun) -> None:
    """Each declared function, on the worker's role and environment, fed by its queue."""
    prov, spec = run.provisioner, run.spec
    settings = spec.settings
    for fn in spec.functions:
        name = prov._names.worker_function(spec.connector_id, fn.name)
        environment = {**run.values["environment"], "WORKER_FUNCTION": fn.name}
        check_environment(environment)
        prov.lambda_client.create_function(
            **with_runtime_network(
                {
                    "FunctionName": name,
                    "Runtime": str(settings.get("runtime") or "python3.13"),
                    "Role": run.values["role_arn"],
                    "Handler": fn.handler,
                    "Code": {"S3Bucket": spec.version_s3_bucket, "S3Key": spec.version_s3_key},
                    "Timeout": fn.timeout_seconds,
                    "MemorySize": fn.memory_mb,
                    "EphemeralStorage": {"Size": fn.ephemeral_storage_mb},
                    "Environment": {
                        "Variables": with_sdk_retry_env(environment, fn.timeout_seconds)
                    },
                    "Architectures": [str(settings.get("architecture") or "arm64")],
                    "Layers": list(spec.lambda_layers or []),
                    "Tags": _function_tags(spec),
                    "TracingConfig": {"Mode": "Active"},
                }
            ),
        )
        _append(run, "workerFunctionNames", name)
        if not prov._wait_for_lambda_active(name):
            raise RuntimeError(f"Lambda {name} did not become Active")
        _url, queue_arn = run.values["function_queues"][fn.name]
        mapping: dict[str, Any] = {
            "EventSourceArn": queue_arn,
            "FunctionName": name,
            "BatchSize": fn.batch_size,
            "Enabled": True,
            "FunctionResponseTypes": ["ReportBatchItemFailures"],
        }
        cap = fn.max_concurrency(spec.connector_config)
        if cap:
            mapping["ScalingConfig"] = {"MaximumConcurrency": cap}
        uuid = prov.lambda_client.create_event_source_mapping(**mapping).get("UUID")
        if uuid:
            _append(run, "workerFunctionMappingUUIDs", uuid)


def poll_shape_functions_result(run: PlanRun) -> None:
    for key in ("workerFunctionNames", "workerFunctionQueueUrls", "workerFunctionMappingUUIDs"):
        if run.created.get(key):
            run.result[key] = run.created[key]


#: The poll shape, in creation order. The worker-function steps do nothing for a type
#: that declares no functions.
POLL_PLAN: tuple[Step, ...] = (
    worker_function_queues,
    poll_worker_role,
    poll_worker_function,
    worker_functions,
    tick_schedule,
    poll_shape_result,
    poll_shape_functions_result,
)
