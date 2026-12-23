"""Runtime resource sweeper for Media Lake teardown.

Reads runtime-resource records (written by
:class:`shared_utilities.runtime_registry.RuntimeResourceRegistry`) from one or
more service DynamoDB tables and deletes the underlying AWS resources in a
dependency-safe order.

This is the deletion engine used by the DeprovisionStack's sweeper Lambda. Its
``Delete``-time Custom Resource invokes :func:`sweep_tables` while every service
table still exists, so all runtime resources can be enumerated and removed
before CloudFormation tears the rest of the stacks down.

Design goals:
- **Idempotent**: deleting an already-absent resource is a success, not an error.
- **Best-effort**: a failure on one resource never stops processing the rest;
  failures are collected and reported.
- **Ordered**: resources are deleted by ``deletion_order`` (ascending) so that
  dependents are removed before the things they depend on. IAM roles are deleted
  last and only after their permissions boundary is cleared and their policies
  detached/deleted — the exact sequence required to delete a boundary policy.
- **Self-preserving**: the sweeper never deletes a resource whose name is in the
  ``protected`` set (its own Lambda/role/log groups).
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import boto3
from botocore.exceptions import ClientError

from shared_utilities.runtime_registry import (
    RESOURCE_SK_PREFIX,
    ResourceType,
    deletion_order_for,
    is_keep_only,
    split_event_rule_arn,
)

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

logger = logging.getLogger(__name__)

#: A resource type no producer writes any more, but which deployments that ran an
#: older build still hold rows for. Connectors used to put a weekly S3 Inventory
#: configuration on each connector bucket. The sweeper must still remove those
#: rows: an unknown type raises, which fails the sweep and with it the
#: DeprovisionStack delete.
LEGACY_S3_INVENTORY_CONFIG = "s3_inventory_config"

#: S3 error codes that mean the bucket, or the configuration on it, is gone.
#: S3 never uses the shared ``*NotFound*`` codes, so without these a connector
#: bucket deleted before teardown turned every row on it into a failed sweep.
_S3_ABSENT_CODES = frozenset(
    {"NoSuchBucket", "NoSuchConfiguration", "NoSuchLifecycleConfiguration"}
)


@dataclass
class SweepResult:
    """Summary of a sweep operation.

    ``deleted`` and ``already_absent`` are kept APART deliberately, and that
    separation is the point of this class rather than a nicety.

    A delete that returns "not found" used to be recorded as a DELETION, which
    made two very different outcomes indistinguishable: the resource really was
    removed, or the record's identifier was WRONG and the sweeper asked the API
    about something that never existed. The second is a silent orphan — the row
    is cleared, the sweep reports success, and the resource stays live. It is
    exactly how the runtime pipeline rules survived every teardown: DeleteRule
    against the wrong event bus returns ResourceNotFoundException, which read as
    "already gone".

    So: ``deleted`` means the delete API accepted the call. ``already_absent``
    means the resource was not there to delete. A caller that provisioned a
    resource and then swept it should assert it landed in ``deleted`` —
    ``already_absent`` for something you just created is a bug in the record, not
    a success.

    Note that ``AccessDenied`` is NOT in this category: it is not a not-found
    error, so it raises and lands in ``failed``. A missing IAM grant is therefore
    already visible; a wrong identifier was not, until now.

    Attributes:
        deleted_count: Resources whose delete API call succeeded.
        already_absent_count: Resources the API reported as non-existent.
        failed_count: Resources that could not be deleted (includes AccessDenied).
        deleted: List of ``{"resource_type", "physical_id"}`` actually deleted.
        already_absent: Same shape, for records whose resource was not found.
        failed: List of ``{"resource_type", "physical_id", "error"}``.
        scanned_tables: Names of tables that were scanned.
        missing_tables: Names of configured tables that do not exist. They are
            skipped; a name here means the sweep list points at a table that
            is not deployed.
    """

    deleted_count: int = 0
    already_absent_count: int = 0
    failed_count: int = 0
    deleted: list[dict[str, str]] = field(default_factory=list)
    already_absent: list[dict[str, str]] = field(default_factory=list)
    failed: list[dict[str, str]] = field(default_factory=list)
    scanned_tables: list[str] = field(default_factory=list)
    missing_tables: list[str] = field(default_factory=list)
    #: Keep-only rows (see ``runtime_registry.KEEP_ONLY_TYPES``): listed, never deleted,
    #: their registry rows left in place. Neither a deletion nor a failure.
    kept: list[dict[str, str]] = field(default_factory=list)

    @property
    def status(self) -> str:
        """Overall status string."""
        return "partial_failure" if self.failed_count else "success"

    def to_dict(self) -> dict[str, Any]:
        """Serialize for the Lambda / Custom Resource response."""
        return {
            "status": self.status,
            "deleted_count": self.deleted_count,
            "already_absent_count": self.already_absent_count,
            "failed_count": self.failed_count,
            "deleted": self.deleted,
            "already_absent": self.already_absent,
            "failed": self.failed,
            "kept": self.kept,
            "scanned_tables": self.scanned_tables,
            "missing_tables": self.missing_tables,
        }


# ---------------------------------------------------------------------------
# DynamoDB enumeration
# ---------------------------------------------------------------------------


def scan_runtime_resources(table: Table) -> list[dict[str, Any]]:
    """Scan a single service table for all runtime-resource records.

    Uses a filter on the ``SK`` prefix so only ``RESOURCE#*`` items are
    returned. Paginates through the full table.

    Args:
        table: DynamoDB Table resource to scan.

    Returns:
        List of runtime-resource item dicts.
    """
    from boto3.dynamodb.conditions import Attr

    items: list[dict[str, Any]] = []
    scan_kwargs = {
        "FilterExpression": Attr("SK").begins_with(f"{RESOURCE_SK_PREFIX}#"),
    }
    last_key: dict[str, Any] | None = None
    while True:
        if last_key:
            scan_kwargs["ExclusiveStartKey"] = last_key
        resp = table.scan(**scan_kwargs)
        items.extend(resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
    return items


def _sort_by_deletion_order(items: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return items sorted ascending by their deletion order."""

    def _rank(item: dict[str, Any]) -> int:
        order = item.get("deletion_order")
        if isinstance(order, int):
            return order
        return deletion_order_for(item.get("resource_type", ""))

    return sorted(items, key=_rank)


# ---------------------------------------------------------------------------
# Physical resource deletion (each idempotent / best-effort)
# ---------------------------------------------------------------------------


#: How long :meth:`ResourceDeleter._delete_sagemaker_endpoint` waits for an
#: endpoint to disappear, and how often it looks. Endpoint deletion typically
#: completes in one to a few minutes; the cap keeps a stuck endpoint from eating
#: the sweeper Lambda's whole budget (``Deprovision.SWEEP_TIMEOUT_MINUTES``) and
#: starving every resource after it. A timeout is raised, so it lands in
#: ``failed`` and names the endpoint.
ENDPOINT_DELETE_WAIT_SECONDS = 300
ENDPOINT_DELETE_POLL_SECONDS = 10

#: Third-party provider resources are deleted over HTTPS with
#: the tenant's provider key. Defaults; a row's ``extra.endpoint`` overrides the base.
HIGGSFIELD_BASE_URL = "https://platform.higgsfield.ai"
ELEVENLABS_BASE_URL = "https://api.elevenlabs.io"
PROVIDER_DELETE_TIMEOUT_SECONDS = 20

#: Error codes SageMaker and Application Auto Scaling use for "no such
#: resource" that the shared not-found set does not cover. Kept separate from
#: :meth:`ResourceDeleter._is_not_found` because ``ValidationException`` is NOT a
#: not-found code in general — only with the specific message below.
_VALIDATION_CODES = frozenset({"ValidationException", "ValidationError"})
_VALIDATION_NOT_FOUND_MARKERS = ("could not find", "no scalable target found")


def _required_autoscaling_key(physical_id: str, extra: dict[str, Any]) -> dict[str, str]:
    """``(ServiceNamespace, ResourceId, ScalableDimension)`` for an autoscaling_target row.

    A scalable target has no identity of its own — every Application Auto Scaling
    API addresses it by all three — so a row missing any of them is a row the
    sweeper cannot act on. Raising (rather than reporting success) makes the
    producer's omission a failed sweep entry naming the target.
    """
    key = {
        "ServiceNamespace": (extra or {}).get("service_namespace") or "",
        "ResourceId": (extra or {}).get("resource_id") or "",
        "ScalableDimension": (extra or {}).get("scalable_dimension") or "",
    }
    missing = [k for k, v in key.items() if not v]
    if missing:
        raise ValueError(
            f"autoscaling_target {physical_id!r} is missing extra "
            f"{', '.join(missing)}; a scalable target is identified by "
            "(service_namespace, resource_id, scalable_dimension) and cannot be "
            "deregistered without all three"
        )
    return key


class ResourceDeleter:
    """Deletes physical AWS resources by type. boto3 clients are injectable."""

    def __init__(
        self,
        *,
        region: str | None = None,
        clients: dict[str, Any] | None = None,
        endpoint_wait_seconds: float = ENDPOINT_DELETE_WAIT_SECONDS,
        endpoint_poll_seconds: float = ENDPOINT_DELETE_POLL_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._region = region
        #: Injected clients win for their service, whatever the row's region (tests).
        self._clients = clients or {}
        self._endpoint_wait_seconds = endpoint_wait_seconds
        self._endpoint_poll_seconds = endpoint_poll_seconds
        self._sleep = sleep
        self._regional: dict[tuple[str, str | None], Any] = {}
        # Per-row state: delete() sets the region of the row being handled and
        # _client() reads it. An instance is single-threaded; do not share one
        # across threads.
        self._row_region = region

    def _client(self, service: str) -> Any:
        """A client for ``service`` in the current row's region, cached per (service, region)."""
        if service in self._clients:
            return self._clients[service]
        key = (service, self._row_region)
        if key not in self._regional:
            self._regional[key] = boto3.client(service, region_name=key[1])
        return self._regional[key]

    @staticmethod
    def _is_not_found(err: ClientError) -> bool:
        code = err.response.get("Error", {}).get("Code", "")
        if code in _S3_ABSENT_CODES:
            return True
        return code in {
            "ResourceNotFoundException",
            "ResourceNotFound",
            "NoSuchEntity",
            "NotFoundException",
            "404",
            "EntityNotFoundException",
        }

    @staticmethod
    def _is_validation_not_found(err: ClientError) -> bool:
        """SageMaker / Application Auto Scaling "not found" shapes.

        SageMaker reports a missing model, endpoint config or endpoint as
        ``ValidationException: Could not find ...`` — never as a
        ``ResourceNotFound`` code — and Application Auto Scaling reports a
        missing scalable target as ``ObjectNotFoundException`` (moto emulates it
        as ``ValidationException: No scalable target found``). Without this, an
        already-deleted endpoint would raise and be recorded as a FAILED sweep.
        """
        error = err.response.get("Error", {})
        code = error.get("Code", "")
        if code == "ObjectNotFoundException":
            return True
        message = str(error.get("Message", "") or err).lower()
        return code in _VALIDATION_CODES and any(
            m in message for m in _VALIDATION_NOT_FOUND_MARKERS
        )

    @classmethod
    def _is_any_not_found(cls, err: ClientError) -> bool:
        """Either not-found shape: the shared codes or the SageMaker/AAS ones."""
        return cls._is_not_found(err) or cls._is_validation_not_found(err)

    def delete(self, item: dict[str, Any]) -> bool:
        """Delete the physical resource described by a registry item.

        Returns:
            ``True`` when the delete API accepted the call, ``False`` when the
            resource was reported as not existing. That distinction is the
            caller's only way to tell a real deletion from a record whose
            identifier was wrong — see :class:`SweepResult`.

        Raises:
            On unexpected errors, including ``AccessDenied``.
        """
        resource_type = item.get("resource_type", "")
        physical_id = item.get("physical_id", "")
        extra = item.get("extra", {}) or {}
        if is_keep_only(resource_type):
            # Defence in depth: ``sweep_items`` never calls this for a keep-only row, and
            # there is no deleter to dispatch to. A caller that does is refused.
            raise ValueError(
                f"{resource_type} {physical_id!r} is keep-only: it is recorded and listed, "
                "never deleted"
            )
        # Each row is deleted in the region it was created in (satellite rows
        # carry another region); rows without one use the sweeper's region.
        # Not thread-safe: this is per-row state on the instance.
        self._row_region = item.get("region") or self._region

        dispatch = {
            ResourceType.EVENT_SOURCE_MAPPING.value: self._delete_event_source_mapping,
            ResourceType.LOG_GROUP.value: self._delete_log_group,
            ResourceType.LAMBDA.value: self._delete_lambda,
            ResourceType.EVENTBRIDGE_RULE.value: self._delete_eventbridge_rule,
            ResourceType.EVENTSV2_SUBSCRIBER.value: self._delete_eventsv2_subscriber,
            ResourceType.SQS_QUEUE.value: self._delete_sqs_queue,
            ResourceType.STATE_MACHINE.value: self._delete_state_machine,
            ResourceType.CLOUDWATCH_ALARM.value: self._delete_cloudwatch_alarm,
            ResourceType.SCHEDULER_SCHEDULE.value: self._delete_scheduler_schedule,
            ResourceType.S3_LIFECYCLE_RULE.value: self._delete_s3_lifecycle_rule,
            LEGACY_S3_INVENTORY_CONFIG: self._delete_legacy_s3_inventory_config,
            ResourceType.VECTOR_INDEX.value: self._delete_vector_index,
            ResourceType.SECRET.value: self._delete_secret,
            ResourceType.GATEWAY_TARGET.value: self._delete_gateway_target,
            ResourceType.CREDENTIAL_PROVIDER.value: self._delete_credential_provider,
            ResourceType.REKOGNITION_COLLECTION.value: self._delete_rekognition_collection,
            ResourceType.HIGGSFIELD_CUSTOM_REFERENCE.value: (
                self._delete_higgsfield_custom_reference
            ),
            ResourceType.ELEVENLABS_VOICE.value: self._delete_elevenlabs_voice,
            ResourceType.ECS_TASK_DEFINITION.value: self._delete_ecs_task_definition,
            ResourceType.BEDROCK_DATA_SOURCE.value: self._delete_bedrock_data_source,
            ResourceType.BEDROCK_KNOWLEDGE_BASE.value: self._delete_bedrock_knowledge_base,
            ResourceType.BATCH_JOB_DEFINITION.value: self._delete_batch_job_definition,
            ResourceType.AUTOSCALING_TARGET.value: self._delete_autoscaling_target,
            ResourceType.SAGEMAKER_ENDPOINT.value: self._delete_sagemaker_endpoint,
            ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value: self._delete_sagemaker_endpoint_config,
            ResourceType.SAGEMAKER_MODEL.value: self._delete_sagemaker_model,
            ResourceType.IAM_ROLE.value: self._delete_iam_role,
            ResourceType.IAM_POLICY.value: self._delete_iam_policy,
        }
        handler = dispatch.get(resource_type)
        if handler is None:
            raise ValueError(f"Unknown resource_type '{resource_type}' for {physical_id}")
        return bool(handler(item, physical_id, extra))

    # -- individual deleters ------------------------------------------------

    def _delete_event_source_mapping(self, item, physical_id, extra) -> bool:
        try:
            self._client("lambda").delete_event_source_mapping(UUID=physical_id)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_log_group(self, item, physical_id, extra) -> bool:
        try:
            self._client("logs").delete_log_group(logGroupName=physical_id)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_lambda(self, item, physical_id, extra) -> bool:
        try:
            self._client("lambda").delete_function(FunctionName=physical_id)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_ecs_task_definition(self, item, physical_id, extra) -> bool:
        """Deregister an ECS task definition revision.

        ``physical_id`` is ``family:revision`` (what the pipelines deploy
        worker registers); the full task-definition ARN also works. ECS has
        no hard delete for INACTIVE revisions worth waiting on here —
        deregistering removes the family from ``RunTask`` resolution, which
        is what prevents a deleted node from being resurrected. An
        already-INACTIVE revision deregisters idempotently, so only a
        missing record maps to not-found.
        """
        ecs = self._client("ecs")
        try:
            ecs.deregister_task_definition(taskDefinition=physical_id)
        except ClientError as e:
            # ECS reports an unknown task definition as ClientException with a
            # message, not a dedicated not-found code.
            message = str(e)
            if self._is_not_found(e) or "Unable to describe task definition" in message:
                return False
            if "already in INACTIVE" in message or "is INACTIVE" in message:
                return True
            raise
        return True

    def _delete_batch_job_definition(self, item, physical_id, extra) -> bool:
        """Deregister an AWS Batch job definition revision (``name:revision`` or ARN).

        Same semantics as the ECS task definition: deregistering flips the
        revision INACTIVE so ``SubmitJob`` can no longer resolve it; an
        already-INACTIVE revision deregisters idempotently.
        """
        batch = self._client("batch")
        try:
            batch.deregister_job_definition(jobDefinition=item.get("arn") or physical_id)
        except ClientError as e:
            message = str(e)
            if self._is_not_found(e) or "does not exist" in message.lower():
                return False
            if "INACTIVE" in message:
                return True
            raise
        return True

    def _delete_eventbridge_rule(self, item, physical_id, extra) -> bool:
        events = self._client("events")
        bus_name, rule_name = self._resolve_rule_identity(item, physical_id, extra)
        list_kwargs = {"Rule": rule_name}
        if bus_name:
            list_kwargs["EventBusName"] = bus_name
        try:
            # Targets must be removed before a rule can be deleted.
            target_ids: list[str] = []
            paginator = events.get_paginator("list_targets_by_rule")
            for page in paginator.paginate(**list_kwargs):
                target_ids.extend(t["Id"] for t in page.get("Targets", []))
            if target_ids:
                remove_kwargs = {"Rule": rule_name, "Ids": target_ids}
                if bus_name:
                    remove_kwargs["EventBusName"] = bus_name
                events.remove_targets(**remove_kwargs)
            delete_kwargs = {"Name": rule_name}
            if bus_name:
                delete_kwargs["EventBusName"] = bus_name
            events.delete_rule(**delete_kwargs)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    @staticmethod
    def _resolve_rule_identity(item, physical_id, extra) -> tuple[str, str]:
        """Return ``(event_bus_name, rule_name)`` for an eventbridge_rule record.

        Three sources, in order of trust:

        1. ``extra.event_bus_name`` — what a correct producer writes.
        2. The recorded ``arn``, split with :func:`split_event_rule_arn`.
        3. ``physical_id`` itself, when it is a ``bus/rule`` path.

        (3) exists because it is what ALREADY sits in every deployed environment:
        the pipelines producer wrote ``physical_id`` as ``arn.split("rule/")[-1]``,
        which for a custom-bus rule is ``{bus}/{rule}`` with no ``event_bus_name``
        anywhere on the record. Those rows cannot be rewritten retroactively, so
        the sweeper has to be able to read them, or the rules they describe stay
        orphaned forever on every environment deployed before this fix.
        """
        bus_name = (extra or {}).get("event_bus_name") or ""
        arn = item.get("arn") or ""
        if not bus_name and arn:
            bus_name, name_from_arn = split_event_rule_arn(arn)
            if name_from_arn:
                return bus_name, name_from_arn
        if "/" in physical_id:
            # Legacy row: physical_id is "{bus}/{rule}".
            legacy_bus, _, legacy_name = physical_id.partition("/")
            return bus_name or legacy_bus or "default", legacy_name
        return bus_name or "default", physical_id

    def _delete_sqs_queue(self, item, physical_id, extra) -> bool:
        sqs = self._client("sqs")
        queue_url = extra.get("queue_url")
        try:
            if not queue_url:
                queue_url = sqs.get_queue_url(QueueName=physical_id)["QueueUrl"]
            sqs.delete_queue(QueueUrl=queue_url)
        except ClientError as e:
            code = e.response.get("Error", {}).get("Code", "")
            if code in {"AWS.SimpleQueueService.NonExistentQueue"} or self._is_not_found(e):
                return False
            raise
        return True

    def _delete_state_machine(self, item, physical_id, extra) -> bool:
        # physical_id is the state machine ARN for SFN.
        arn = item.get("arn") or physical_id
        try:
            self._client("stepfunctions").delete_state_machine(stateMachineArn=arn)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_cloudwatch_alarm(self, item, physical_id, extra) -> bool:
        try:
            self._client("cloudwatch").delete_alarms(AlarmNames=[physical_id])
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        # DeleteAlarms is silent about alarms that do not exist, so a successful
        # call is not proof one was removed. Reported as deleted because that is
        # the best the API allows; verify mode is what distinguishes them.
        return True

    def _delete_eventsv2_subscriber(self, item, physical_id, extra) -> bool:
        """Delete an EventsV2 subscriber by ARN, waiting out the bus's create/delete slot.

        EventBridge runs one subscriber create or delete at a time per bus; a
        concurrent one fails ``ConcurrentModificationException``. The sweep runs
        while other teardown is in flight, so it retries that (bounded).
        """
        arn = item.get("arn") or physical_id
        client = self._client("eventbridgev2")
        for attempt in range(8):
            try:
                client.delete_subscriber(SubscriberArn=arn)
                return True
            except ClientError as e:
                if self._is_not_found(e):
                    return False
                code = e.response.get("Error", {}).get("Code", "")
                if code not in {"ConcurrentModificationException", "ThrottlingException"}:
                    raise
                if attempt == 7:
                    raise
                time.sleep(min(8.0, 0.5 * (2**attempt)))
        return False

    def _delete_scheduler_schedule(self, item, physical_id, extra) -> bool:
        group = extra.get("group_name", "default")
        try:
            self._client("scheduler").delete_schedule(Name=physical_id, GroupName=group)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_s3_lifecycle_rule(self, item, physical_id, extra) -> bool:
        """Remove ONE lifecycle rule by id, keeping every other rule on the bucket.

        ``extra.bucket_name`` is REQUIRED. The bucket's
        configuration is read, the rule removed by id, and the rest written back
        byte-for-byte; when ours was the only rule the configuration is deleted (an
        empty rule list is not a valid configuration). Never a bare
        ``DeleteBucketLifecycle`` while a customer rule remains.
        """
        bucket = (extra or {}).get("bucket_name")
        if not bucket:
            raise ValueError(
                f"s3_lifecycle_rule {physical_id!r} has no extra.bucket_name; a lifecycle "
                "rule is identified by (bucket, id) and cannot be removed without the bucket"
            )
        s3 = self._client("s3")
        try:
            rules = list(s3.get_bucket_lifecycle_configuration(Bucket=bucket).get("Rules") or [])
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        remaining = [r for r in rules if str(r.get("ID") or "") != physical_id]
        if len(remaining) == len(rules):
            return False
        if remaining:
            s3.put_bucket_lifecycle_configuration(
                Bucket=bucket, LifecycleConfiguration={"Rules": remaining}
            )
        else:
            s3.delete_bucket_lifecycle(Bucket=bucket)
        return True

    def _delete_legacy_s3_inventory_config(self, item, physical_id, extra) -> bool:
        """Delete a legacy bucket inventory configuration (see ``LEGACY_S3_INVENTORY_CONFIG``).

        ``extra.bucket_name`` is REQUIRED: a configuration is identified by
        ``(bucket, id)``. A missing bucket raises, so the row shows up as a failed
        sweep entry instead of a silent orphan. A bucket or configuration that is
        already gone is ``already_absent``.
        """
        bucket = (extra or {}).get("bucket_name")
        if not bucket:
            raise ValueError(
                f"s3_inventory_config {physical_id!r} has no extra.bucket_name; "
                "an inventory configuration is identified by (bucket, id) and "
                "cannot be deleted without the bucket"
            )
        try:
            self._client("s3").delete_bucket_inventory_configuration(Bucket=bucket, Id=physical_id)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_vector_index(self, item, physical_id, extra) -> bool:
        """Delete an S3 Vector index.

        ``extra.vector_bucket_name`` is REQUIRED: an index is addressed as
        ``(vectorBucketName, indexName)``. This is the one runtime resource here
        whose omission BLOCKS a CloudFormation delete rather than merely leaking —
        the vector bucket is CDK-owned (``s3vectors.CfnVectorBucket``) and cannot
        be deleted while an index remains inside it.
        """
        bucket = (extra or {}).get("vector_bucket_name")
        if not bucket:
            raise ValueError(
                f"vector_index {physical_id!r} has no extra.vector_bucket_name; an "
                "S3 Vector index is identified by (bucket, index) and cannot be "
                "deleted without the bucket"
            )
        try:
            self._client("s3vectors").delete_index(vectorBucketName=bucket, indexName=physical_id)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_secret(self, item, physical_id, extra) -> bool:
        """Delete a Secrets Manager secret immediately.

        ``ForceDeleteWithoutRecovery`` skips the 7-30 day recovery window. That is
        correct for teardown specifically: the window keeps the secret NAME
        reserved, and integration secret names are deterministic
        (``{stack_prefix}/{tenant}/integration/{id}``), so a redeploy into the same
        environment would fail to recreate them. Note the two options are mutually
        exclusive in the API — passing both is an error.
        """
        try:
            self._client("secretsmanager").delete_secret(
                SecretId=item.get("arn") or physical_id,
                ForceDeleteWithoutRecovery=True,
            )
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_gateway_target(self, item, physical_id, extra) -> bool:
        """Delete an AgentCore Gateway target (``s-{serverKey}``).

        A target has no standalone identity: ``DeleteGatewayTarget`` needs the
        gateway identifier and the target id, so ``extra.gateway_id`` is REQUIRED
        and its omission raises rather than silently "succeeding".
        Deleted before its credential provider.
        """
        gateway_id = (extra or {}).get("gateway_id")
        if not gateway_id:
            raise ValueError(
                f"gateway_target {physical_id!r} has no extra.gateway_id; an "
                "AgentCore gateway target is identified by (gateway, target) and "
                "cannot be deleted without the gateway id"
            )
        try:
            self._client("bedrock-agentcore-control").delete_gateway_target(
                gatewayIdentifier=gateway_id, targetId=physical_id
            )
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_credential_provider(self, item, physical_id, extra) -> bool:
        """Delete an AgentCore Identity credential provider by name.

        ``extra.provider_kind`` (``api_key`` or ``oauth2``) selects the control
        API; the provider name alone deletes it. Deleted after its gateway
        target and before the credential ``secret`` it reads.
        """
        provider_kind = (extra or {}).get("provider_kind")
        client = self._client("bedrock-agentcore-control")
        try:
            if provider_kind == "api_key":
                client.delete_api_key_credential_provider(name=physical_id)
            elif provider_kind == "oauth2":
                client.delete_oauth2_credential_provider(name=physical_id)
            else:
                raise ValueError(
                    f"credential_provider {physical_id!r} has an unknown "
                    f"extra.provider_kind {provider_kind!r}; expected 'api_key' or 'oauth2'"
                )
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_rekognition_collection(self, item, physical_id, extra) -> bool:
        """Delete a Rekognition face collection.

        Billed for stored face vectors, so an orphan is a recurring charge rather
        than inert residue. Nothing owns these but the tenant record that created
        them.
        """
        try:
            self._client("rekognition").delete_collection(CollectionId=physical_id)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    # -- third-party provider resources ---------------

    def _provider_api_key(self, resource_type: str, physical_id: str, extra) -> str:
        """The tenant's provider API key, read from the Integration secret in ``extra``.

        ``extra.secret_arn`` is REQUIRED: the resource lives on the provider's
        platform under that key and nothing else can delete it. The type is ordered
        before ``secret`` so the key is still there to read.
        """
        secret_arn = (extra or {}).get("secret_arn")
        if not secret_arn:
            raise ValueError(
                f"{resource_type} {physical_id!r} has no extra.secret_arn; a provider "
                "resource is deleted with the tenant's provider key and cannot be "
                "deleted without the Integration secret that holds it"
            )
        response = self._client("secretsmanager").get_secret_value(SecretId=secret_arn)
        values = json.loads(response.get("SecretString") or "{}")
        api_key = values.get("apiKey") or values.get("api_key")
        if not api_key:
            raise ValueError(f"Integration secret for {physical_id!r} carries no apiKey")
        return str(api_key)

    def _provider_delete(self, url: str, headers: dict[str, str]) -> bool:
        """``DELETE url``; True when accepted, False when the provider says it is gone."""
        request = urllib.request.Request(url, headers=headers, method="DELETE")
        try:
            with urllib.request.urlopen(request, timeout=PROVIDER_DELETE_TIMEOUT_SECONDS):
                return True
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            raise

    def _delete_higgsfield_custom_reference(self, item, physical_id, extra) -> bool:
        """Delete a Higgsfield custom reference (``DELETE /v1/custom-references/{id}``)."""
        api_key = self._provider_api_key("higgsfield_custom_reference", physical_id, extra)
        base = ((extra or {}).get("endpoint") or HIGGSFIELD_BASE_URL).rstrip("/")
        return self._provider_delete(
            f"{base}/v1/custom-references/{physical_id}",
            {"Authorization": f"Key {api_key}"},
        )

    def _delete_elevenlabs_voice(self, item, physical_id, extra) -> bool:
        """Delete an ElevenLabs voice (``DELETE /v1/voices/{voice_id}``)."""
        api_key = self._provider_api_key("elevenlabs_voice", physical_id, extra)
        base = ((extra or {}).get("endpoint") or ELEVENLABS_BASE_URL).rstrip("/")
        return self._provider_delete(f"{base}/v1/voices/{physical_id}", {"xi-api-key": api_key})

    def _delete_bedrock_data_source(self, item, physical_id, extra) -> bool:
        """Delete a data source attached to a Bedrock Knowledge Base.

        ``extra.knowledge_base_id`` is REQUIRED: a data source is addressed as
        ``(knowledgeBaseId, dataSourceId)``, and the KB refuses its own deletion
        while a data source remains — so a data source that cannot be found by
        id would leave its KB permanently undeletable, which is the failure the
        raise-rather-than-report rule exists to surface.

        Deletion is asynchronous on the service side (``DELETING`` → gone). The
        registry treats an accepted call as deleted; a lingering resource
        surfaces in the verify pass rather than being masked here.
        """
        kb_id = (extra or {}).get("knowledge_base_id")
        if not kb_id:
            raise ValueError(
                f"bedrock_data_source {physical_id!r} has no extra.knowledge_base_id; a "
                "data source is identified by (knowledgeBaseId, dataSourceId) and cannot "
                "be deleted without the knowledge base"
            )
        try:
            self._client("bedrock-agent").delete_data_source(
                knowledgeBaseId=kb_id, dataSourceId=physical_id
            )
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_bedrock_knowledge_base(self, item, physical_id, extra) -> bool:
        """Delete a Bedrock managed Knowledge Base by id.

        Ordered after its data sources (see ``DELETION_ORDER``). A KB whose data
        source is still attached fails with ``ConflictException`` — that is a
        real error the sweep should report, not a not-found, so it is re-raised.
        """
        try:
            self._client("bedrock-agent").delete_knowledge_base(knowledgeBaseId=physical_id)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_autoscaling_target(self, item, physical_id, extra) -> bool:
        """Delete a scalable target's scaling policies, then deregister the target.

        ``extra`` MUST carry ``service_namespace``, ``resource_id`` and
        ``scalable_dimension`` (see :func:`_required_autoscaling_key`).

        Policies are deleted explicitly first rather than trusted to cascade:
        real Application Auto Scaling removes them on deregistration, but a
        target-tracking policy also owns CloudWatch alarms, and deleting the
        policy is what removes those. Ordered BEFORE the endpoint
        (``DELETION_ORDER``): a registered target keeps trying to scale an
        endpoint that is being deleted.
        """
        key = _required_autoscaling_key(physical_id, extra)
        aas = self._client("application-autoscaling")
        try:
            paginator = aas.get_paginator("describe_scaling_policies")
            for page in paginator.paginate(**key):
                for policy in page.get("ScalingPolicies", []):
                    try:
                        aas.delete_scaling_policy(PolicyName=policy["PolicyName"], **key)
                    except ClientError as e:
                        if not self._is_any_not_found(e):
                            raise
            aas.deregister_scalable_target(**key)
        except ClientError as e:
            if not self._is_any_not_found(e):
                raise
            return False
        return True

    def _delete_sagemaker_endpoint(self, item, physical_id, extra) -> bool:
        """Delete a SageMaker endpoint and wait until it is gone.

        The endpoint is the resource that bills per instance-hour, so this is
        the one deletion in the chain whose COMPLETION matters: ``DeleteEndpoint``
        only moves it to ``Deleting``. The sweeper polls ``DescribeEndpoint``
        until it reports not-found (either error shape — see
        :meth:`_is_validation_not_found`) and raises on timeout, so a stuck
        endpoint is a failed entry rather than a silent success.

        An endpoint already ``Deleting`` (a previous sweep, or the service's own
        delete path) rejects a second ``DeleteEndpoint``; that is waited on, not
        reported as a failure.
        """
        sm = self._client("sagemaker")
        try:
            sm.delete_endpoint(EndpointName=physical_id)
        except ClientError as e:
            if self._is_any_not_found(e):
                return False
            if self._endpoint_status(sm, physical_id) != "Deleting":
                raise
        self._wait_endpoint_gone(sm, physical_id)
        return True

    def _endpoint_status(self, sm: Any, endpoint_name: str) -> str:
        """Current endpoint status, or ``""`` when it no longer exists."""
        try:
            return sm.describe_endpoint(EndpointName=endpoint_name).get("EndpointStatus", "")
        except ClientError as e:
            if self._is_any_not_found(e):
                return ""
            raise

    def _wait_endpoint_gone(self, sm: Any, endpoint_name: str) -> None:
        waited = 0.0
        while True:
            status = self._endpoint_status(sm, endpoint_name)
            if not status:
                return
            if waited >= self._endpoint_wait_seconds:
                raise TimeoutError(
                    f"sagemaker endpoint {endpoint_name!r} still {status!r} after "
                    f"{waited:.0f}s; it may still be billing — re-run the sweep"
                )
            self._sleep(self._endpoint_poll_seconds)
            waited += self._endpoint_poll_seconds

    def _delete_sagemaker_endpoint_config(self, item, physical_id, extra) -> bool:
        """Delete a SageMaker endpoint config (after the endpoint that used it)."""
        try:
            self._client("sagemaker").delete_endpoint_config(EndpointConfigName=physical_id)
        except ClientError as e:
            if not self._is_any_not_found(e):
                raise
            return False
        return True

    def _delete_sagemaker_model(self, item, physical_id, extra) -> bool:
        """Delete a SageMaker model (after every endpoint config naming it)."""
        try:
            self._client("sagemaker").delete_model(ModelName=physical_id)
        except ClientError as e:
            if not self._is_any_not_found(e):
                raise
            return False
        return True

    def _delete_iam_role(self, item, physical_id, extra) -> bool:
        """Delete an IAM role, clearing its permissions boundary first.

        Order matters: clear the boundary, detach managed policies, delete
        inline policies, remove from instance profiles, then delete the role.
        This is what allows a boundary policy to be deleted afterwards.
        """
        iam = self._client("iam")
        role_name = physical_id
        try:
            # 1. Clear the permissions boundary (if set).
            try:
                iam.delete_role_permissions_boundary(RoleName=role_name)
            except ClientError as e:
                if not self._is_not_found(e):
                    # NoSuchEntity here can mean role gone OR no boundary set.
                    code = e.response.get("Error", {}).get("Code", "")
                    if code != "NoSuchEntity":
                        raise

            # 2. Detach managed policies.
            paginator = iam.get_paginator("list_attached_role_policies")
            for page in paginator.paginate(RoleName=role_name):
                for pol in page.get("AttachedPolicies", []):
                    iam.detach_role_policy(RoleName=role_name, PolicyArn=pol["PolicyArn"])

            # 3. Delete inline policies.
            inline_paginator = iam.get_paginator("list_role_policies")
            for page in inline_paginator.paginate(RoleName=role_name):
                for pol_name in page.get("PolicyNames", []):
                    iam.delete_role_policy(RoleName=role_name, PolicyName=pol_name)

            # 4. Remove from instance profiles.
            ip_paginator = iam.get_paginator("list_instance_profiles_for_role")
            for page in ip_paginator.paginate(RoleName=role_name):
                for ip in page.get("InstanceProfiles", []):
                    iam.remove_role_from_instance_profile(
                        InstanceProfileName=ip["InstanceProfileName"], RoleName=role_name
                    )

            # 5. Delete the role.
            iam.delete_role(RoleName=role_name)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True

    def _delete_iam_policy(self, item, physical_id, extra) -> bool:
        """Delete a customer-managed IAM policy, detaching it from everything first.

        Deleted at ``DELETION_ORDER`` 80 — AFTER every ``iam_role`` (70). That is
        not a nicety: ``iam:DeletePolicy`` fails with ``DeleteConflict`` while any
        entity attaches the policy, and it fails while any entity uses it as a
        permissions BOUNDARY, which ``ListEntitiesForPolicy`` does not report. So
        the sequence is:

        1. detach from every role, user and group that attaches it,
        2. clear it as a permissions boundary from every role and user that
           carries it — but only where the boundary IS this policy, since
           clearing an unrelated boundary would widen that entity's effective
           permissions (a separate API, and the step people forget),
        3. delete every non-default version — ``DeletePolicy`` refuses while
           more than the default version exists,
        4. delete the policy.

        ``physical_id`` is the policy ARN when available (``arn`` is preferred),
        because every IAM policy API addresses a managed policy by ARN and not by
        name.
        """
        iam = self._client("iam")
        policy_arn = item.get("arn") or physical_id
        if not policy_arn.startswith("arn:"):
            raise ValueError(
                f"iam_policy {physical_id!r} is not an ARN; managed-policy APIs "
                "address policies by ARN, so the record must carry one"
            )

        boundary_roles = (extra or {}).get("boundary_role_names") or []
        boundary_users = (extra or {}).get("boundary_user_names") or []

        try:
            # 1. Detach from every attached entity.
            paginator = iam.get_paginator("list_entities_for_policy")
            for page in paginator.paginate(PolicyArn=policy_arn):
                for role in page.get("PolicyRoles", []):
                    iam.detach_role_policy(RoleName=role["RoleName"], PolicyArn=policy_arn)
                for user in page.get("PolicyUsers", []):
                    iam.detach_user_policy(UserName=user["UserName"], PolicyArn=policy_arn)
                for group in page.get("PolicyGroups", []):
                    iam.detach_group_policy(GroupName=group["GroupName"], PolicyArn=policy_arn)

            # 2. Clear it as a permissions boundary, but ONLY where the boundary
            #    actually IS this policy. ListEntitiesForPolicy does not report
            #    boundary usage, so the candidate entities are named by the
            #    producer — and an unconditional
            #    delete_*_permissions_boundary would strip whatever boundary the
            #    entity happens to carry, including a different, still-required
            #    one. That silently WIDENS that entity's effective permissions,
            #    which is a worse outcome than failing to delete a policy.
            for role_name in boundary_roles:
                try:
                    current = (
                        iam.get_role(RoleName=role_name)
                        .get("Role", {})
                        .get("PermissionsBoundary", {})
                        .get("PermissionsBoundaryArn")
                    )
                    if current == policy_arn:
                        iam.delete_role_permissions_boundary(RoleName=role_name)
                except ClientError as e:
                    if not self._is_not_found(e):
                        raise
            for user_name in boundary_users:
                try:
                    current = (
                        iam.get_user(UserName=user_name)
                        .get("User", {})
                        .get("PermissionsBoundary", {})
                        .get("PermissionsBoundaryArn")
                    )
                    if current == policy_arn:
                        iam.delete_user_permissions_boundary(UserName=user_name)
                except ClientError as e:
                    if not self._is_not_found(e):
                        raise

            # 3. Non-default versions block DeletePolicy.
            version_paginator = iam.get_paginator("list_policy_versions")
            for page in version_paginator.paginate(PolicyArn=policy_arn):
                for version in page.get("Versions", []):
                    if version.get("IsDefaultVersion"):
                        continue
                    iam.delete_policy_version(PolicyArn=policy_arn, VersionId=version["VersionId"])

            # 4. The policy itself.
            iam.delete_policy(PolicyArn=policy_arn)
        except ClientError as e:
            if not self._is_not_found(e):
                raise
            return False
        return True


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


#: ``sweep_status`` stamped on a registry row whose resource the API reported
#: absent. The row is KEPT: for a resource the registry says was created,
#: "not found" most likely means the recorded identifier is wrong and the real
#: resource is still live — deleting the row destroyed the only evidence of that
#: leak. Only a confirmed deletion clears the row.
SWEEP_STATUS_ABSENT_UNVERIFIED = "absent_unverified"


def _record_sweep_outcome(
    registry_table: Table, item: dict[str, Any], *, really_deleted: bool
) -> None:
    """Clear the row after a confirmed deletion; otherwise mark it unverified-absent."""
    key = {"PK": item["PK"], "SK": item["SK"]}
    try:
        if really_deleted:
            registry_table.delete_item(Key=key)
            return
        registry_table.update_item(
            Key=key,
            UpdateExpression="SET sweep_status = :s, sweep_checked_at = :at",
            ExpressionAttributeValues={
                ":s": SWEEP_STATUS_ABSENT_UNVERIFIED,
                ":at": datetime.now(UTC).isoformat(),
            },
        )
    except ClientError as e:
        logger.warning(
            "Failed to record sweep outcome on registry row",
            extra={"physical_id": item.get("physical_id", ""), "error": str(e)},
        )


def sweep_items(
    items: list[dict[str, Any]],
    *,
    deleter: ResourceDeleter,
    protected: set[str] | None = None,
    registry_table: Table | None = None,
) -> SweepResult:
    """Delete the physical resources described by ``items`` in safe order.

    Args:
        items: Runtime-resource records (across one or more tables).
        deleter: The :class:`ResourceDeleter` to use.
        protected: Physical ids that must never be deleted (the sweeper's own).
        registry_table: When provided, successfully-deleted records are removed
            from this table. (Optional — on full teardown the table is destroyed
            anyway, but clearing keeps re-runs clean.)

    Returns:
        A :class:`SweepResult` summary.
    """
    result = SweepResult()
    protected = protected or set()

    for item in _sort_by_deletion_order(items):
        physical_id = item.get("physical_id", "")
        resource_type = item.get("resource_type", "")

        if physical_id in protected:
            logger.info("Skipping protected resource", extra={"physical_id": physical_id})
            continue

        if is_keep_only(resource_type):
            # Listed, never deleted; its row stays so the next listing still shows it.
            result.kept.append({"resource_type": resource_type, "physical_id": physical_id})
            logger.info(
                "Keeping a keep-only runtime resource",
                extra={"resource_type": resource_type, "physical_id": physical_id},
            )
            continue

        try:
            really_deleted = deleter.delete(item)
            record = {"resource_type": resource_type, "physical_id": physical_id}
            if really_deleted:
                result.deleted_count += 1
                result.deleted.append(record)
            else:
                # The API said it was not there. NOT reported as a deletion:
                # for a resource the caller just provisioned this means the
                # record's identifier is wrong and the real resource is still
                # live. See SweepResult.
                result.already_absent_count += 1
                result.already_absent.append(record)
                logger.warning(
                    "Runtime resource was already absent — if it was expected to "
                    "exist, the registry record's identifier is wrong",
                    extra={"resource_type": resource_type, "physical_id": physical_id},
                )
            if registry_table is not None:
                _record_sweep_outcome(registry_table, item, really_deleted=really_deleted)
        except Exception as e:
            logger.error(
                "Failed to delete runtime resource",
                extra={
                    "resource_type": resource_type,
                    "physical_id": physical_id,
                    "error": str(e),
                },
            )
            result.failed_count += 1
            result.failed.append(
                {
                    "resource_type": resource_type,
                    "physical_id": physical_id,
                    "error": str(e),
                }
            )

    return result


class ResourceProbe:
    """Read-only existence checks for recorded runtime resources.

    The counterpart to :class:`ResourceDeleter`, and the instrument that makes
    teardown verifiable WITHOUT destroying anything. For each registry row it
    answers one question — is the resource this record describes actually there?

    That is the question the sweep itself cannot answer. A delete returning
    "not found" is indistinguishable from a successful delete after the fact, so
    a record with a wrong identifier looks like a clean teardown. Probing BEFORE
    a sweep turns that into a visible ``absent`` verdict on a resource the caller
    knows it created.

    Verdicts:
        ``exists``  — the resource is there and the sweeper can see it.
        ``absent``  — the API reports no such resource. For something just
                      provisioned this means the RECORD is wrong.
        ``denied``  — the probe was refused. The delete would be too, so this
                      predicts an ``AccessDenied`` failure without causing one.
        ``unknown`` — no probe implemented, or an unexpected error.
    """

    def __init__(self, *, region: str | None = None, clients: dict[str, Any] | None = None) -> None:
        self._region = region
        #: Injected clients win for their service, whatever the row's region (tests).
        self._clients = clients or {}
        self._regional: dict[tuple[str, str | None], Any] = {}
        # Per-row state: probe() sets the region of the row being handled and
        # _client() reads it. An instance is single-threaded; do not share one
        # across threads.
        self._row_region = region

    def _client(self, service: str) -> Any:
        """A client for ``service`` in the current row's region, cached per (service, region)."""
        if service in self._clients:
            return self._clients[service]
        key = (service, self._row_region)
        if key not in self._regional:
            self._regional[key] = boto3.client(service, region_name=key[1])
        return self._regional[key]

    @staticmethod
    def _is_denied(err: ClientError) -> bool:
        code = err.response.get("Error", {}).get("Code", "")
        return code in {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"}

    def probe(self, item: dict[str, Any]) -> str:
        """Return the verdict for one registry row."""
        resource_type = item.get("resource_type", "")
        physical_id = item.get("physical_id", "")
        extra = item.get("extra", {}) or {}
        # Probe in the row's own region, like ResourceDeleter.delete.
        self._row_region = item.get("region") or self._region

        probes = {
            ResourceType.EVENT_SOURCE_MAPPING.value: lambda: self._client(
                "lambda"
            ).get_event_source_mapping(UUID=physical_id),
            ResourceType.LAMBDA.value: lambda: self._client("lambda").get_function(
                FunctionName=physical_id
            ),
            ResourceType.STATE_MACHINE.value: lambda: self._client(
                "stepfunctions"
            ).describe_state_machine(stateMachineArn=item.get("arn") or physical_id),
            ResourceType.SQS_QUEUE.value: lambda: self._client("sqs").get_queue_url(
                QueueName=physical_id
            ),
            ResourceType.SCHEDULER_SCHEDULE.value: lambda: self._client("scheduler").get_schedule(
                Name=physical_id, GroupName=extra.get("group_name", "default")
            ),
            ResourceType.SECRET.value: lambda: self._client("secretsmanager").describe_secret(
                SecretId=item.get("arn") or physical_id
            ),
            ResourceType.REKOGNITION_COLLECTION.value: lambda: self._client(
                "rekognition"
            ).describe_collection(CollectionId=physical_id),
            ResourceType.IAM_ROLE.value: lambda: self._client("iam").get_role(RoleName=physical_id),
            ResourceType.IAM_POLICY.value: lambda: self._client("iam").get_policy(
                PolicyArn=item.get("arn") or physical_id
            ),
            ResourceType.EVENTBRIDGE_RULE.value: lambda: self._probe_rule(item, physical_id, extra),
            ResourceType.EVENTSV2_SUBSCRIBER.value: lambda: self._client(
                "eventbridgev2"
            ).describe_subscriber(SubscriberArn=item.get("arn") or physical_id),
            ResourceType.LOG_GROUP.value: lambda: self._probe_log_group(physical_id),
            ResourceType.CLOUDWATCH_ALARM.value: lambda: self._probe_alarm(physical_id),
            ResourceType.VECTOR_INDEX.value: lambda: self._probe_vector_index(physical_id, extra),
            # Read-only, and the only thing the sweeper ever does with a kept bucket.
            ResourceType.S3_BUCKET.value: lambda: self._client("s3").head_bucket(
                Bucket=physical_id
            ),
            ResourceType.S3_LIFECYCLE_RULE.value: lambda: self._probe_lifecycle_rule(
                physical_id, extra
            ),
            LEGACY_S3_INVENTORY_CONFIG: lambda: self._probe_legacy_inventory(physical_id, extra),
            ResourceType.BATCH_JOB_DEFINITION.value: lambda: self._probe_job_definition(
                item, physical_id
            ),
            ResourceType.ECS_TASK_DEFINITION.value: lambda: self._probe_task_definition(
                item, physical_id
            ),
            ResourceType.BEDROCK_KNOWLEDGE_BASE.value: lambda: self._client(
                "bedrock-agent"
            ).get_knowledge_base(knowledgeBaseId=physical_id),
            ResourceType.BEDROCK_DATA_SOURCE.value: lambda: self._probe_bedrock_data_source(
                physical_id, extra
            ),
            ResourceType.GATEWAY_TARGET.value: lambda: self._probe_gateway_target(
                physical_id, extra
            ),
            ResourceType.CREDENTIAL_PROVIDER.value: lambda: self._probe_credential_provider(
                physical_id, extra
            ),
            ResourceType.SAGEMAKER_ENDPOINT.value: lambda: self._client(
                "sagemaker"
            ).describe_endpoint(EndpointName=physical_id),
            ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value: lambda: self._client(
                "sagemaker"
            ).describe_endpoint_config(EndpointConfigName=physical_id),
            ResourceType.SAGEMAKER_MODEL.value: lambda: self._client("sagemaker").describe_model(
                ModelName=physical_id
            ),
            ResourceType.AUTOSCALING_TARGET.value: lambda: self._probe_scalable_target(
                physical_id, extra
            ),
            ResourceType.HIGGSFIELD_CUSTOM_REFERENCE.value: lambda: self._probe_provider_resource(
                "/v1/custom-references/",
                HIGGSFIELD_BASE_URL,
                physical_id,
                extra,
                "Authorization",
                "Key ",
            ),
            ResourceType.ELEVENLABS_VOICE.value: lambda: self._probe_provider_resource(
                "/v1/voices/", ELEVENLABS_BASE_URL, physical_id, extra, "xi-api-key", ""
            ),
        }
        fn = probes.get(resource_type)
        if fn is None:
            return "unknown"
        try:
            return "exists" if fn() is not False else "absent"
        except ClientError as e:
            # Both not-found shapes: SageMaker reports a missing resource as
            # ValidationException "Could not find ...", not a NotFound code.
            if ResourceDeleter._is_any_not_found(e):
                return "absent"
            if self._is_denied(e):
                return "denied"
            logger.warning(
                "Probe failed",
                extra={"resource_type": resource_type, "physical_id": physical_id, "error": str(e)},
            )
            return "unknown"
        except Exception as e:  # a probe must never abort the whole report
            logger.warning(
                "Probe raised",
                extra={"resource_type": resource_type, "physical_id": physical_id, "error": str(e)},
            )
            return "unknown"

    def _probe_provider_resource(
        self, path: str, default_base: str, physical_id: str, extra, header: str, prefix: str
    ) -> Any:
        """``GET`` a third-party provider resource with the tenant's key."""
        secret_arn = (extra or {}).get("secret_arn")
        if not secret_arn:
            raise ValueError("no extra.secret_arn")
        response = self._client("secretsmanager").get_secret_value(SecretId=secret_arn)
        values = json.loads(response.get("SecretString") or "{}")
        api_key = str(values.get("apiKey") or values.get("api_key") or "")
        base = ((extra or {}).get("endpoint") or default_base).rstrip("/")
        request = urllib.request.Request(
            f"{base}{path}{physical_id}", headers={header: f"{prefix}{api_key}"}, method="GET"
        )
        try:
            with urllib.request.urlopen(request, timeout=PROVIDER_DELETE_TIMEOUT_SECONDS):
                return True
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
            raise

    def _probe_rule(self, item, physical_id, extra) -> Any:
        bus, name = ResourceDeleter._resolve_rule_identity(item, physical_id, extra)
        kwargs = {"Name": name}
        if bus:
            kwargs["EventBusName"] = bus
        return self._client("events").describe_rule(**kwargs)

    def _probe_task_definition(self, item, physical_id) -> Any:
        """Existence = an ACTIVE revision. Deregistration only flips a task
        definition to INACTIVE (Describe still returns it), so status — not
        the Describe call succeeding — is what distinguishes swept from live.
        ECS reports a completely unknown family/revision as a generic
        ``ClientException`` rather than a dedicated not-found code, so that
        message is mapped to ``absent`` here instead of relying on the
        caller's shared not-found matching.
        """
        try:
            resp = self._client("ecs").describe_task_definition(
                taskDefinition=item.get("arn") or physical_id
            )
        except ClientError as e:
            if "Unable to describe task definition" in str(e):
                return False
            raise
        status = (resp.get("taskDefinition") or {}).get("status", "")
        return resp if status == "ACTIVE" else False

    def _probe_job_definition(self, item, physical_id) -> Any:
        """Existence = an ACTIVE revision (deregistration only flips INACTIVE)."""
        resp = self._client("batch").describe_job_definitions(
            jobDefinitions=[item.get("arn") or physical_id]
        )
        defs = resp.get("jobDefinitions") or []
        if not defs:
            return False
        return resp if defs[0].get("status") == "ACTIVE" else False

    def _probe_log_group(self, physical_id) -> Any:
        # DescribeLogGroups authorizes only against ``log-group:*`` (every group
        # in the account), so the sweeper's name-scoped grant cannot use it.
        # DescribeSubscriptionFilters is a group-level action on the exact name:
        # it answers for a group that exists and raises ResourceNotFoundException
        # for one that does not.
        return self._client("logs").describe_subscription_filters(logGroupName=physical_id, limit=1)

    def _probe_alarm(self, physical_id) -> Any:
        resp = self._client("cloudwatch").describe_alarms(AlarmNames=[physical_id])
        return bool(resp.get("MetricAlarms") or resp.get("CompositeAlarms")) or False

    def _probe_vector_index(self, physical_id, extra) -> Any:
        bucket = extra.get("vector_bucket_name")
        if not bucket:
            return False
        return self._client("s3vectors").get_index(vectorBucketName=bucket, indexName=physical_id)

    def _probe_lifecycle_rule(self, physical_id, extra) -> Any:
        """Existence = a rule with this id is in the bucket's lifecycle configuration."""
        bucket = extra.get("bucket_name")
        if not bucket:
            return False
        try:
            rules = (
                self._client("s3").get_bucket_lifecycle_configuration(Bucket=bucket).get("Rules")
            )
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") in _S3_ABSENT_CODES:
                return False
            raise
        return any(str(r.get("ID") or "") == physical_id for r in rules or [])

    def _probe_legacy_inventory(self, physical_id, extra) -> Any:
        """Existence of a legacy inventory configuration (needs ``extra.bucket_name``)."""
        bucket = extra.get("bucket_name")
        if not bucket:
            return False
        return self._client("s3").get_bucket_inventory_configuration(Bucket=bucket, Id=physical_id)

    def _probe_scalable_target(self, physical_id, extra) -> Any:
        """Existence = DescribeScalableTargets returns the exact target.

        A missing ``extra`` key raises (verdict ``unknown``) rather than
        reporting ``absent``: the record is unusable, which is not the same as
        the target being gone.
        """
        key = _required_autoscaling_key(physical_id, extra)
        resp = self._client("application-autoscaling").describe_scalable_targets(
            ServiceNamespace=key["ServiceNamespace"],
            ResourceIds=[key["ResourceId"]],
            ScalableDimension=key["ScalableDimension"],
        )
        return resp if resp.get("ScalableTargets") else False

    def _probe_bedrock_data_source(self, physical_id, extra) -> Any:
        kb_id = extra.get("knowledge_base_id")
        if not kb_id:
            return False
        return self._client("bedrock-agent").get_data_source(
            knowledgeBaseId=kb_id, dataSourceId=physical_id
        )

    def _probe_gateway_target(self, physical_id, extra) -> Any:
        """Existence of an AgentCore gateway target (needs ``extra.gateway_id``)."""
        gateway_id = extra.get("gateway_id")
        if not gateway_id:
            return False
        return self._client("bedrock-agentcore-control").get_gateway_target(
            gatewayIdentifier=gateway_id, targetId=physical_id
        )

    def _probe_credential_provider(self, physical_id, extra) -> Any:
        """Existence of an AgentCore credential provider by name and kind."""
        provider_kind = extra.get("provider_kind")
        client = self._client("bedrock-agentcore-control")
        if provider_kind == "api_key":
            return client.get_api_key_credential_provider(name=physical_id)
        if provider_kind == "oauth2":
            return client.get_oauth2_credential_provider(name=physical_id)
        return False


def verify_tables(
    table_names: Iterable[str],
    *,
    region: str | None = None,
    dynamodb_resource: Any = None,
    probe: ResourceProbe | None = None,
) -> dict[str, Any]:
    """Report on every recorded runtime resource WITHOUT deleting anything.

    Deletes nothing and clears no registry rows, so it is safe to run against a
    live environment and repeatable. This is what makes deployed teardown
    verification cheap: previously the only way to exercise the sweeper was to
    destroy an environment, and the sweep erased the records it acted on.

    Returns a dict with per-verdict counts plus the rows behind each, so a caller
    that just provisioned resources can assert the shape it expects:

    * ``denied > 0``  — the sweeper lacks a grant. The delete WOULD fail.
    * ``absent > 0``  — for a resource you just created, the registry record's
      identifier is wrong and the real resource will be orphaned.
    * ``unknown > 0`` — no probe, or an unexpected error; investigate rather
      than treat as pass.

    A clean verification is ``exists`` for everything you provisioned and
    nothing in ``denied``/``absent``/``unknown``.
    """
    dynamodb = dynamodb_resource or boto3.resource("dynamodb", region_name=region)
    probe = probe or ResourceProbe(region=region)

    verdicts: dict[str, list[dict[str, str]]] = {
        "exists": [],
        "absent": [],
        "denied": [],
        "unknown": [],
    }
    scanned: list[str] = []
    missing: list[str] = []
    for table_name in table_names:
        table = dynamodb.Table(table_name)
        try:
            items = scan_runtime_resources(table)
        except ClientError as e:
            if ResourceDeleter._is_not_found(e):
                logger.warning("Table not found, skipping", extra={"table": table_name})
                missing.append(table_name)
                continue
            raise
        scanned.append(table_name)
        for item in _sort_by_deletion_order(items):
            verdict = probe.probe(item)
            verdicts[verdict].append(
                {
                    "resource_type": item.get("resource_type", ""),
                    "physical_id": item.get("physical_id", ""),
                    "service": item.get("service", ""),
                }
            )

    # A configured table that does not exist means the sweep list is wrong.
    healthy = not (verdicts["denied"] or verdicts["unknown"] or missing)
    report = {
        "status": "ok" if healthy else "attention",
        "counts": {k: len(v) for k, v in verdicts.items()},
        "scanned_tables": scanned,
        "missing_tables": missing,
        **verdicts,
    }
    logger.info("Verify complete", extra=report["counts"])
    return report


def sweep_tables(
    table_names: Iterable[str],
    *,
    region: str | None = None,
    protected: set[str] | None = None,
    clear_registry: bool = True,
    dynamodb_resource: Any = None,
    deleter: ResourceDeleter | None = None,
) -> SweepResult:
    """Scan service tables for runtime resources and delete them.

    Args:
        table_names: Names of the service DynamoDB tables to sweep.
        region: AWS region.
        protected: Physical ids the sweeper must never delete.
        clear_registry: When True, delete registry rows for resources that were
            successfully removed.
        dynamodb_resource: Optional pre-built DynamoDB resource (for testing).
        deleter: Optional pre-built :class:`ResourceDeleter` (for testing).

    Returns:
        A combined :class:`SweepResult` across all tables.
    """
    dynamodb = dynamodb_resource or boto3.resource("dynamodb", region_name=region)
    deleter = deleter or ResourceDeleter(region=region)

    combined = SweepResult()
    for table_name in table_names:
        table = dynamodb.Table(table_name)
        try:
            items = scan_runtime_resources(table)
        except ClientError as e:
            if ResourceDeleter._is_not_found(e):
                logger.warning("Table not found, skipping", extra={"table": table_name})
                combined.missing_tables.append(table_name)
                continue
            raise
        combined.scanned_tables.append(table_name)
        if not items:
            continue
        res = sweep_items(
            items,
            deleter=deleter,
            protected=protected,
            registry_table=table if clear_registry else None,
        )
        combined.deleted_count += res.deleted_count
        combined.already_absent_count += res.already_absent_count
        combined.failed_count += res.failed_count
        combined.deleted.extend(res.deleted)
        combined.already_absent.extend(res.already_absent)
        combined.failed.extend(res.failed)
        combined.kept.extend(res.kept)

    logger.info(
        "Sweep complete",
        extra={
            "deleted": combined.deleted_count,
            "already_absent": combined.already_absent_count,
            "failed": combined.failed_count,
            "tables": combined.scanned_tables,
            "missing_tables": combined.missing_tables,
        },
    )
    return combined
