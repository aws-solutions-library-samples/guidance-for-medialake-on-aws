"""The landing shape: a connector that copies into a bucket Media Lake makes for it.

A type that declares ``landing_bucket`` is built from the steps of both older shapes
(design 4.3), in this order:

1. the landing bucket (:func:`landing_bucket`);
2. the ingestion queue and its dead-letter queue (queue shape);
3. the route from the landing bucket's S3 events to the ingestion queue (queue shape);
4. the queues of the declared worker functions (poll shape);
5. one role for all of the connector's functions (:func:`landing_worker_role`);
6. the ingest function, the pinned S3 package, and its queue trigger;
7. the landing bucket's EventBridge notifications (queue shape);
8. the control function (the type's own worker) and its declared functions (poll shape);
9. the hooks queue, key and public endpoint, for a ``notify`` type (:func:`landing_endpoint`);
10. the tick schedule (poll shape);
11. the result and an error alarm on the ingest function.

Steps of the older shapes run against a *view* of the run: the same ``created``,
``values`` and ``result`` maps with the queue spec (the ingest function) or the poll spec
(the control function) as ``spec``, so they are the very functions the other shapes run.

Nothing here names a connector type: the bucket, the pinned ingest package and the
control package all come from the type's declaration.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.role_policies import LandingWorkerGrants, PollWorkerGrants, QueueWorkerGrants

from infra.connector_plans import (
    PlanRun,
    PollWorkerSpec,
    QueueWorkerSpec,
    Step,
    _connector_tags,
    _create_queue_function,
    _create_queue_trigger,
    bucket_event_notifications,
    dead_letter_queue,
    dlq_escalator,
    error_code,
    function_queue_arns,
    ingestion_queue,
    poll_worker_function,
    s3_event_route,
    tick_schedule,
    worker_function_queues,
    worker_functions,
)

logger = Logger(child=True)

__all__ = [
    "HOOKS_CREATED_KEYS",
    "LANDING_PLAN",
    "LANDING_PLAN_WITHOUT_ENDPOINT",
    "LandingWorkerSpec",
    "landing_bucket",
    "landing_endpoint",
    "landing_grants",
    "landing_plan",
]

#: The bucket's lifecycle rule: an upload nobody completed is aborted after this many days.
ABORT_INCOMPLETE_UPLOAD_DAYS = 7
ABORT_RULE_ID = "AbortIncompleteMultipartUploads"
DENY_INSECURE_TRANSPORT_SID = "DenyInsecureTransport"

#: What the hooks step records on ``run.created`` (and so on the record), by plan key.
HOOKS_CREATED_KEYS = (
    "hooksQueueUrl",
    "hooksDlqUrl",
    "hooksMappingUUID",
    "webhookKeySecretArn",
    "webhookEndpointId",
    "webhookEndpointUrl",
)


@dataclass(frozen=True)
class LandingWorkerSpec:
    """What a landing connector is provisioned with: both shapes' specs, and the bucket."""

    connector_id: str
    tenant_id: str
    #: The landing bucket, named by ``ConnectorResourceNames.landing_bucket``.
    bucket_name: str
    bucket_region: str
    #: The KMS key the bucket's default encryption names (the deployment's uploads key).
    kms_key_arn: str
    #: The ingest function: the pinned package, on the landing bucket.
    queue: QueueWorkerSpec
    #: The control function: the type's own package, with its declared functions.
    poll: PollWorkerSpec
    #: Builds the hooks queue, key and public endpoint (a ``notify`` type), or ``None``.
    endpoint: Callable[[PlanRun], None] | None = None
    #: Set for a type that signs in with a web identity token; step 4 of the build.
    token_audience: str = ""

    @property
    def short_id(self) -> str:
        return self.connector_id[:8]


def _view(run: PlanRun, spec: Any) -> PlanRun:
    """``run`` with another ``spec``: the same maps, so what a step writes is shared."""
    sub = PlanRun(provisioner=run.provisioner, spec=spec)
    sub.created, sub.values, sub.result = run.created, run.values, run.result
    return sub


# --- Step 1: the bucket ------------------------------------------------------------


def _bucket_policy(bucket_name: str) -> str:
    import json

    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": DENY_INSECURE_TRANSPORT_SID,
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": "s3:*",
                    "Resource": [f"arn:aws:s3:::{bucket_name}", f"arn:aws:s3:::{bucket_name}/*"],
                    "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                }
            ],
        }
    )


def _bucket_exists(s3: Any, name: str) -> bool:
    """Whether the bucket exists and is ours. ``HeadBucket`` answers ``403`` for another
    account's bucket, which is a failure, not "absent"."""
    try:
        s3.head_bucket(Bucket=name)
    except ClientError as exc:
        if error_code(exc) in ("404", "NoSuchBucket", "NotFound"):
            return False
        raise
    return True


def landing_bucket(run: PlanRun) -> None:
    """Make the landing bucket, with every setting of design 4.2, and make it again safely.

    Every call is made whether or not the bucket was just created, so a retry after a run
    that died half-way converges on the same bucket. Only a bucket this run created is
    recorded for rollback (``landingBucketCreated``): one that already existed is the
    earlier attempt's, and is never deleted by this one.
    """
    prov, spec = run.provisioner, run.spec
    name, region = spec.bucket_name, spec.bucket_region
    if not name.startswith(f"{prov._names.service_prefix}-"):
        raise ValueError(f"{name!r} is not a connector bucket of this deployment")
    if not spec.kms_key_arn:
        raise ValueError(
            "This deployment names no encryption key for landing buckets (the core key's "
            "parameter could not be read, and LANDING_BUCKET_KMS_KEY_ARN is not set), so "
            "none can be made"
        )
    s3 = prov.s3
    if not _bucket_exists(s3, name):
        try:
            s3.create_bucket(
                Bucket=name,
                **(
                    {"CreateBucketConfiguration": {"LocationConstraint": region}}
                    if region != "us-east-1"
                    else {}
                ),
            )
            # Recorded before the settings, so a failure on any of them still removes it.
            run.created["landingBucketCreated"] = name
        except ClientError as exc:
            # Ours already (made between the look and the call). Anything else, including a
            # name another account owns, is a failure: the settings below must never be
            # written onto someone else's bucket.
            if error_code(exc) != "BucketAlreadyOwnedByYou":
                raise
    run.values["landing_bucket"] = name

    s3.put_public_access_block(
        Bucket=name,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )
    s3.put_bucket_encryption(
        Bucket=name,
        ServerSideEncryptionConfiguration={
            "Rules": [
                {
                    "ApplyServerSideEncryptionByDefault": {
                        "SSEAlgorithm": "aws:kms",
                        "KMSMasterKeyID": spec.kms_key_arn,
                    },
                    "BucketKeyEnabled": True,
                }
            ]
        },
    )
    s3.put_bucket_versioning(Bucket=name, VersioningConfiguration={"Status": "Enabled"})
    s3.put_bucket_policy(Bucket=name, Policy=_bucket_policy(name))
    prov._enable_eventbridge_on_bucket(name)
    s3.put_bucket_lifecycle_configuration(
        Bucket=name,
        LifecycleConfiguration={
            "Rules": [
                {
                    "ID": ABORT_RULE_ID,
                    "Status": "Enabled",
                    "Filter": {"Prefix": ""},
                    "AbortIncompleteMultipartUpload": {
                        "DaysAfterInitiation": ABORT_INCOMPLETE_UPLOAD_DAYS
                    },
                }
            ]
        },
    )
    s3.put_bucket_tagging(
        Bucket=name,
        Tagging={
            "TagSet": [
                {"Key": key, "Value": value}
                for key, value in _connector_tags(
                    spec, ManagedBy="medialake-connector-service"
                ).items()
            ]
        },
    )
    logger.info("Landing bucket ready", extra={"bucket": name, "connector_id": spec.connector_id})


# --- Steps 5, 6 and 8: the role and the two functions --------------------------------


def landing_grants(
    *,
    bucket_name: str,
    queue: Mapping[str, Any],
    poll: Mapping[str, Any],
    token_audience: str = "",
) -> LandingWorkerGrants:
    """The grants of a landing connector's role, from plain values.

    One builder for the create step and for the refresh of an existing role, so a role
    that is refreshed ends up with exactly what a new one is made with. ``queue`` holds
    the ingest side (``queue_arn``, ``dlq_t1_arn``, ``event_bus_name``, the Asset Service
    ARN, the Human Review table and checksum queue ARNs), ``poll`` the control side (the
    keyword arguments of :class:`PollWorkerGrants`).
    """
    return LandingWorkerGrants(
        queue=QueueWorkerGrants(bucket_name=bucket_name, upload_permission="read_only", **queue),
        poll=PollWorkerGrants(**poll),
        token_audience=token_audience,
    )


def landing_worker_role(run: PlanRun) -> None:
    """The one role of the connector's functions, with the landing policy (design 4.4)."""
    prov, spec = run.provisioner, run.spec
    queue, poll = spec.queue, spec.poll
    human_review_table_arn = (
        f"arn:aws:dynamodb:{prov._region}:{prov.account_id}:table/{queue.human_review_table}"
        if queue.human_review_table
        else ""
    )
    grants = landing_grants(
        bucket_name=spec.bucket_name,
        queue={
            "queue_arn": run.values["queue_arn"],
            "dlq_t1_arn": run.values["dlq_t1_arn"],
            "event_bus_name": queue.event_bus_name,
            "asset_api_execute_arn": queue.asset_api_execute_arn,
            "human_review_table_arn": human_review_table_arn,
            "checksum_compute_queue_arn": queue.checksum_compute_queue_arn,
        },
        poll={
            "tenant_id": poll.tenant_id,
            "state_pk": poll.state_pk,
            "connectors_table": poll.connectors_table,
            "function_name": prov._names.poll_lambda(spec.connector_id),
            "integration_ids": tuple(poll.integration_ids),
            "execute_api_arns": tuple(poll.execute_api_arns),
            "integrations_cmk_arn": poll.integrations_cmk_arn,
            "delete_rows": poll.delete_rows,
            "owns_state": poll.owns_state,
            "hooks_queue_arn": poll.hooks_queue_arn,
            "webhook_key_secret_name": poll.webhook_key_secret_name,
            "event_bus_name": poll.event_bus_name,
            "published_detail_types": tuple(poll.published_detail_types),
            "function_queue_arns": tuple(
                function_queue_arns(prov, spec.connector_id, poll.functions)
            ),
        },
        token_audience=spec.token_audience,
    )
    role_arn = prov._create_poll_role(
        spec.connector_id,
        spec.tenant_id,
        prov._landing_role_policy_document(spec.connector_id, grants),
        poll.connector_type,
    )
    run.created["connectorRoleArn"] = role_arn
    run.values["role_arn"] = role_arn


def landing_ingest_function(run: PlanRun) -> None:
    """The ingest function: the S3 package the type pins, fed by the ingestion queue."""
    spec = run.spec
    name, arn = _create_queue_function(
        run,
        spec.queue,
        run.values["role_arn"],
        created_key="ingestFunctionName",
    )
    run.values["ingest_function_name"] = name
    run.values["ingest_function_arn"] = arn


def landing_ingest_trigger(run: PlanRun) -> None:
    _create_queue_trigger(run, run.spec.queue, run.values["ingest_function_arn"])


def landing_control_function(run: PlanRun) -> None:
    """The control function: the type's own worker, on the same role."""
    poll_worker_function(_view(run, run.spec.poll))


def landing_worker_function_queues(run: PlanRun) -> None:
    worker_function_queues(_view(run, run.spec.poll))


def landing_worker_functions(run: PlanRun) -> None:
    worker_functions(_view(run, run.spec.poll))


def landing_tick_schedule(run: PlanRun) -> None:
    tick_schedule(_view(run, run.spec.poll))


# --- Step 9: the endpoint ----------------------------------------------------------


def landing_endpoint(run: PlanRun) -> None:
    """The hooks queue, key and public endpoint (a ``notify`` type; else nothing).

    Built by the connectors service's webhook code (``webhook_flow``), handed to the plan
    as ``spec.endpoint`` so this module knows nothing of the webhooks service. What it
    makes is recorded on ``run.created`` under :data:`HOOKS_CREATED_KEYS` as it is made.
    """
    if run.spec.endpoint is not None:
        run.spec.endpoint(run)


# --- Steps 7, 2, 3 and 11: the shared steps, on the right view ---------------------


def landing_dead_letter_queue(run: PlanRun) -> None:
    dead_letter_queue(_view(run, run.spec.queue))


def landing_dlq_escalator(run: PlanRun) -> None:
    dlq_escalator(_view(run, run.spec.queue))


def landing_ingestion_queue(run: PlanRun) -> None:
    ingestion_queue(_view(run, run.spec.queue))


def landing_s3_event_route(run: PlanRun) -> None:
    s3_event_route(_view(run, run.spec.queue))


def landing_bucket_event_notifications(run: PlanRun) -> None:
    bucket_event_notifications(_view(run, run.spec.queue))


def landing_shape_result(run: PlanRun) -> None:
    """What the landing shape answers: the queue shape's names, the control worker's,
    the ingest function, the bucket, and what the endpoint step made."""
    created, values, spec = run.created, run.values, run.spec
    result: dict[str, Any] = {
        "sqsQueueUrl": values["queue_url"],
        "sqsQueueArn": values["queue_arn"],
        "dlqTier1Url": values["dlq_t1_url"],
        "dlqTier1Arn": values["dlq_t1_arn"],
        "eventBridgeRuleName": values["rule_name"],
        "ingestFunctionName": values["ingest_function_name"],
        "ingestFunctionArn": values["ingest_function_arn"],
        "lambdaFunctionName": values["function_name"],
        "lambdaFunctionArn": values["function_arn"],
        "connectorRoleArn": values["role_arn"],
        "tickScheduleName": values["tick_schedule_name"],
        "deployedVersion": spec.poll.deployed_version,
        "landingBucketName": spec.bucket_name,
        "landingBucketRegion": spec.bucket_region,
    }
    for key in ("eventBridgeSubscriberArns", "dlqEscalatorMappingUUID", *HOOKS_CREATED_KEYS):
        if created.get(key):
            result[key] = created[key]
    if values.get("event_source_mapping_uuid"):
        result["eventSourceMappingUUID"] = values["event_source_mapping_uuid"]
    for key in ("workerFunctionNames", "workerFunctionQueueUrls", "workerFunctionMappingUUIDs"):
        if created.get(key):
            result[key] = created[key]
    run.result.update(result)


def landing_error_alarm(run: PlanRun) -> None:
    """An alarm on the ingest function's Errors (best effort, so not recorded for rollback)."""
    spec = run.spec
    if not spec.queue.health_sns_topic_arn:
        return
    name = run.provisioner.provision_error_alarm(
        connector_id=spec.connector_id,
        tenant_id=spec.tenant_id,
        ingest_lambda_name=run.values["ingest_function_name"],
        sns_topic_arn=spec.queue.health_sns_topic_arn,
    )
    if name:
        run.result["errorAlarmName"] = name


#: The landing shape, in creation order (design 4.3), for a type with a public endpoint.
LANDING_PLAN: tuple[Step, ...] = (
    landing_bucket,
    landing_dead_letter_queue,
    landing_dlq_escalator,
    landing_ingestion_queue,
    landing_s3_event_route,
    landing_worker_function_queues,
    landing_worker_role,
    landing_ingest_function,
    landing_ingest_trigger,
    landing_bucket_event_notifications,
    landing_control_function,
    landing_worker_functions,
    landing_endpoint,
    landing_tick_schedule,
    landing_shape_result,
    landing_error_alarm,
)

#: The same without the endpoint step, for a type that does not declare ``notify``.
LANDING_PLAN_WITHOUT_ENDPOINT: tuple[Step, ...] = tuple(
    step for step in LANDING_PLAN if step is not landing_endpoint
)


def landing_plan(*, endpoint: bool) -> tuple[Step, ...]:
    """The landing plan, with the endpoint step only for a type that has an endpoint."""
    return LANDING_PLAN if endpoint else LANDING_PLAN_WITHOUT_ENDPOINT
