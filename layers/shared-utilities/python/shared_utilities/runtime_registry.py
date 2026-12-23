"""Runtime resource registry for Media Lake services.

Media Lake services provision AWS resources *at runtime* (after CDK deploy)
that CloudFormation does not manage — per-pipeline IAM roles, Lambdas, Step
Functions, SQS queues, EventBridge rules, per-tenant Rekognition collections,
S3 Vector indexes, integration secrets. Because CloudFormation does not own
these resources, ``cdk destroy`` cannot remove them, leaving orphans that later
block stack deletion (e.g. an IAM permissions-boundary policy that cannot be
deleted while still attached to runtime-created roles).

This module provides a uniform way for any service to record the runtime
resources it creates into its OWN DynamoDB table. A central deprovision sweeper
(see :mod:`shared_utilities.resource_sweeper`) reads these records across all
service tables on teardown and deletes the physical resources in a safe,
dependency-aware order.

REGISTRATION IS MANDATORY, NOT BEST-EFFORT
------------------------------------------
The ``register`` CALL is best-effort — a bookkeeping write must never fail the
user's request that provisioned the resource. But OMITTING the call is a defect,
and ``backend/tests/guardrails/test_runtime_resources_are_registered.py`` fails
CI when a service creates a resource type it never registers. That guardrail
exists because the omission is otherwise completely silent: the resource is
created, the deploy succeeds, the tests pass, and it surfaces months later as a
recurring charge or an undeletable stack.

Two of the tracked types make the consequence sharper than "a leak":

* ``IAM_ROLE`` — a runtime role holding a CloudFormation-managed permissions
  boundary makes the boundary POLICY undeletable, taking its stack with it.
* ``VECTOR_INDEX`` — an S3 Vector index makes its CDK-owned vector BUCKET
  undeletable.

TYPES THAT NEED ``extra``
-------------------------
Some resources have no standalone identity and cannot be deleted from
``physical_id`` alone. The sweeper RAISES for these rather than silently
returning success, so a forgotten field shows up as a failed sweep entry naming
the resource:

============================ ==========================================
resource_type                required ``extra``
============================ ==========================================
``eventbridge_rule``         ``event_bus_name`` (custom-bus rules only;
                             falls back to the recorded ``arn``)
``vector_index``             ``vector_bucket_name``
``scheduler_schedule``       ``group_name`` (non-default groups)
``sqs_queue``                ``queue_url`` (optional — falls back to
                             ``sqs:GetQueueUrl``)
``autoscaling_target``       ``service_namespace``, ``resource_id`` and
                             ``scalable_dimension`` (all three)
============================ ==========================================

DEPLOYMENT-WIDE (``PLATFORM``) ROWS
-----------------------------------
Resources that belong to the deployment rather than to any tenant — the
SageMaker models, endpoint configs, endpoints, scaling targets and alarms the
models service runs for everyone — are registered under the reserved
``PLATFORM`` tenant (``PK = TENANT#PLATFORM``) with ``service="models"``. Use
:meth:`RuntimeResourceRegistry.register_platform` rather than spelling the
sentinel at the call site. The sentinel is defined in
:mod:`shared_utilities.reserved_tenants`; this library deliberately does not
import the Templates domain to get it. A real tenant can never hold a reserved
id, so no tenant-scoped key can address these rows.

TWO WIRING STEPS THAT ARE NOT IN THIS FILE
------------------------------------------
1. The service's table must be listed in ``Deprovision.SERVICE_TABLE_NAMES``
   (``infra/constants/_deploy.py``). The sweeper scans only those tables, and
   its DynamoDB grant is built from the same list.
2. Physical names must start with ``{resource_prefix}-{environment}-``. The
   sweeper's IAM is scoped to that glob, so an unprefixed name fails
   ``AccessDenied`` even when the row exists.

Item schema (stored in the service's existing table)::

    PK = TENANT#{tenant_id}
    SK = RESOURCE#{service}#{resource_type}#{physical_id}

    {
        "PK": "TENANT#t-123",
        "SK": "RESOURCE#pipelines#iam_role#mlake-dev-pipe-role-abc",
        "entity_type": "RUNTIME_RESOURCE",
        "service": "pipelines",
        "resource_type": "iam_role",
        "physical_id": "mlake-dev-pipe-role-abc",
        "arn": "arn:aws:iam::123:role/mlake-dev-pipe-role-abc",
        "region": "us-east-1",
        "account_id": "123456789012",
        "permissions_boundary_arn": "arn:aws:iam::123:policy/...",   # iam_role only
        "parent_entity_id": "pipeline-abc",
        "deletion_order": 70,
        "created_at": "2026-01-01T00:00:00Z",
        "created_by": "user-789",
        "tenant_id": "t-123"
    }

Usage::

    from shared_utilities.runtime_registry import (
        RuntimeResourceRegistry, ResourceType,
    )

    registry = RuntimeResourceRegistry(table_name=os.environ["PIPELINES_TABLE"])
    registry.register(
        tenant_id=ctx.tenant_id,
        service="pipelines",
        resource_type=ResourceType.IAM_ROLE,
        physical_id=role_name,
        arn=role_arn,
        permissions_boundary_arn=boundary_arn,
        parent_entity_id=pipeline_id,
        created_by=ctx.user_id,
    )
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import boto3

from shared_utilities.reserved_tenants import PLATFORM_TENANT_ID
from shared_utilities.time_utils import utc_iso

if TYPE_CHECKING:
    from mypy_boto3_dynamodb.service_resource import Table

logger = logging.getLogger(__name__)

#: Prefix for all runtime-resource sort keys.
RESOURCE_SK_PREFIX = "RESOURCE"

#: ``entity_type`` discriminator stored on every runtime-resource item.
RUNTIME_RESOURCE_ENTITY_TYPE = "RUNTIME_RESOURCE"

#: Tenant partition-key prefix (matches platform convention TENANT#{id}).
_TENANT_PK_PREFIX = "TENANT"


class ResourceType(StrEnum):
    """Types of runtime-created AWS resources tracked by the registry.

    The string value is embedded in the DynamoDB sort key, so values are
    stable and must not change once in use.
    """

    EVENT_SOURCE_MAPPING = "event_source_mapping"
    LOG_GROUP = "log_group"
    LAMBDA = "lambda"
    EVENTBRIDGE_RULE = "eventbridge_rule"
    SQS_QUEUE = "sqs_queue"
    STATE_MACHINE = "state_machine"
    CLOUDWATCH_ALARM = "cloudwatch_alarm"
    SCHEDULER_SCHEDULE = "scheduler_schedule"
    #: One Media Lake-managed lifecycle rule on a connector bucket (asset-storage-tiering).
    #: Identified by ``(bucket, rule id)``; removed by a merge that keeps the
    #: customer's own rules, never by ``DeleteBucketLifecycle`` alone.
    S3_LIFECYCLE_RULE = "s3_lifecycle_rule"
    #: S3 Vector index created inside the CloudFormation-owned vector BUCKET.
    #: Deleting the bucket fails while an index remains, so an unregistered
    #: runtime index takes the owning stack down with it.
    VECTOR_INDEX = "vector_index"
    #: Secrets Manager secret. Deleted with ``ForceDeleteWithoutRecovery`` — the
    #: default 7-30 day recovery window keeps the NAME reserved, so a redeploy
    #: into the same environment collides on it.
    #:
    #: The value is a resource-TYPE discriminator embedded in the DynamoDB sort
    #: key (``RESOURCE#{service}#secret#{physical_id}``), not a credential — and
    #: it is load-bearing, so it must not be renamed to appease the scanner.
    SECRET = "secret"  # nosec B105 - resource-type discriminator, not a password
    #: Rekognition face collection. Per tenant, account-level, and billed for
    #: stored face vectors, so an orphan keeps costing money indefinitely.
    REKOGNITION_COLLECTION = "rekognition_collection"
    #: ECS task definition registered per (pipeline, ecs_fargate node) by the
    #: pipeline deploy worker. An orphaned ACTIVE task definition costs nothing
    #: directly, but it references the CDK-owned node task/execution roles —
    #: keeping the family registered leaves dangling role references and lets a
    #: later ``RunTask`` resurrect a deleted node.
    ECS_TASK_DEFINITION = "ecs_task_definition"
    #: Amazon Bedrock managed Knowledge Base, created per tenant by the Search
    #: Service when an operator adds a Bedrock search provider. Account-level and
    #: billed for stored vectors and every ingestion job, so an orphan keeps
    #: costing money — and it holds a reference to the CDK-owned service role,
    #: which IAM will not delete while a principal still names it.
    BEDROCK_KNOWLEDGE_BASE = "bedrock_knowledge_base"
    #: Data source attached to a Bedrock Knowledge Base. Addressed as
    #: ``(knowledgeBaseId, dataSourceId)`` so ``extra.knowledge_base_id`` is
    #: REQUIRED; a bare data source id cannot be deleted. Ordered before its
    #: knowledge base because the KB refuses deletion while a data source remains.
    BEDROCK_DATA_SOURCE = "bedrock_data_source"
    #: AgentCore Gateway target created by ToolRegistry for an MCP server
    #: (``s-{serverKey}``). It has no standalone identity — a target is deleted
    #: through its gateway — so ``extra.gateway_id`` is REQUIRED
    #: "Runtime resource registry"). Deleted BEFORE its credential provider.
    GATEWAY_TARGET = "gateway_target"
    #: AgentCore Identity credential provider (API key or OAuth2) backing an MCP
    #: server's outbound calls. ``extra.provider_kind`` is REQUIRED
    #: (``api_key`` or ``oauth2``). Deleted AFTER its gateway target and BEFORE
    #: the credential ``secret`` it reads.
    CREDENTIAL_PROVIDER = "credential_provider"
    #: AWS Batch job definition registered per (pipeline, aws_batch node) —
    #: the GPU tier's analogue of the task definition, with the same reason to
    #: sweep it: an orphaned ACTIVE revision lets SubmitJob resurrect a deleted
    #: node and keeps referencing the node IAM roles.
    BATCH_JOB_DEFINITION = "batch_job_definition"
    #: Application Auto Scaling scalable target on a SageMaker endpoint variant,
    #: with its scaling policies as children (deregistering the target removes
    #: them, and the deleter removes them explicitly first). Has no standalone
    #: identity: ``extra`` MUST carry ``service_namespace``, ``resource_id``
    #: (``endpoint/{name}/variant/{variant}``) and ``scalable_dimension``. An
    #: orphaned target keeps trying to scale an endpoint, and while it is
    #: registered the endpoint cannot be cleanly updated or deleted.
    AUTOSCALING_TARGET = "autoscaling_target"
    #: SageMaker real-time endpoint. Billed per INSTANCE-HOUR for as long as it
    #: is InService, whether or not anything calls it — an orphan is the most
    #: expensive leak in this registry (a single GPU instance is dollars per
    #: hour, indefinitely). Deleted after its scaling target and alarms, and the
    #: sweeper waits for it to be gone before moving on.
    SAGEMAKER_ENDPOINT = "sagemaker_endpoint"
    #: SageMaker endpoint configuration. Free by itself, but it names the model
    #: and instance type, and an orphan lets a later ``CreateEndpoint`` /
    #: ``UpdateEndpoint`` resurrect a billed endpoint from a torn-down
    #: deployment. Deleted after the endpoint that uses it.
    SAGEMAKER_ENDPOINT_CONFIG = "sagemaker_endpoint_config"
    #: SageMaker model. Free by itself, but it references the model artefact in
    #: S3 and the execution role, so an orphan keeps a dangling role reference
    #: and can be redeployed. Deleted last of the SageMaker chain, after every
    #: endpoint config that names it, and before the IAM roles.
    SAGEMAKER_MODEL = "sagemaker_model"
    #: Higgsfield custom reference (a prepared character/style, ``POST
    #: /v1/custom-references``) created by the Models service for a reference-library
    #: collection. Lives on the PROVIDER's platform under the
    #: tenant's key, so the sweeper deletes it through that key: ``extra.secret_arn``
    #: (the Integration secret holding ``apiKey``) is REQUIRED and the type is
    #: ordered BEFORE ``secret`` so the key still exists when it runs. A hand-attached
    #: resource is never registered, so it is never deleted.
    HIGGSFIELD_CUSTOM_REFERENCE = "higgsfield_custom_reference"
    #: ElevenLabs voice created from a voice library's samples, same lifecycle and
    #: same ``extra.secret_arn`` requirement as the Higgsfield reference above. Voice
    #: slots are a per-account quota on ElevenLabs, so an orphan takes a slot forever.
    ELEVENLABS_VOICE = "elevenlabs_voice"
    IAM_ROLE = "iam_role"
    IAM_POLICY = "iam_policy"
    #: EventsV2 subscriber created at runtime (pipeline trigger routes). The
    #: physical id is the subscriber ARN — ``DeleteSubscriber`` takes nothing else,
    #: and the ARN ends in a generated id no name can reconstruct. Ordered before the
    #: queue it delivers to, so no delivery dead-letters against a deleted queue.
    EVENTSV2_SUBSCRIBER = "eventsv2_subscriber"
    #: An S3 bucket that holds customers' bytes and OUTLIVES its owner: the landing
    #: bucket of a connector, kept when the connector is deleted. KEEP-ONLY (see
    #: :data:`KEEP_ONLY_TYPES`): the row is a record of what was kept so it can be
    #: listed. No sweep, deprovision or delete path deletes a resource of this type.
    S3_BUCKET = "s3_bucket"


#: Types that are recorded and shown but NEVER deleted by any sweep. The sweeper lists
#: them as kept and leaves their rows; its deleter refuses them; no deleter exists.
KEEP_ONLY_TYPES: frozenset[ResourceType] = frozenset({ResourceType.S3_BUCKET})


def is_keep_only(resource_type: ResourceType | str) -> bool:
    """True when ``resource_type`` is recorded for listing and never deleted."""
    try:
        return ResourceType(resource_type) in KEEP_ONLY_TYPES
    except ValueError:
        return False


#: Dependency-safe deletion order. Lower numbers are deleted first. Resources
#: that other resources depend on (IAM roles, state machines) are deleted last
#: so their dependents are gone before they are removed. This mirrors the
#: manual recovery sequence: detach event source mappings and functions before
#: deleting queues, and clear/delete IAM roles only after everything that
#: referenced them is gone.
#:
#: ``IAM_POLICY`` is LAST, after ``IAM_ROLE``, and that ordering is the reason
#: the type exists: IAM refuses to delete a customer-managed policy while any
#: entity still attaches it or uses it as a permissions boundary. Deleting the
#: policy before the roles that reference it fails every time; deleting it after
#: succeeds. Getting this backwards is what leaves a boundary policy permanently
#: undeletable and takes its owning CloudFormation stack down with it.
DELETION_ORDER: dict[ResourceType, int] = {
    ResourceType.EVENT_SOURCE_MAPPING: 10,
    ResourceType.LOG_GROUP: 15,
    ResourceType.LAMBDA: 20,
    ResourceType.EVENTBRIDGE_RULE: 30,
    ResourceType.EVENTSV2_SUBSCRIBER: 31,
    ResourceType.SQS_QUEUE: 40,
    # Before the state machine and the Lambdas are gone? No — AFTER, at 45: a
    # vector index is written by those Lambdas, and deleting it out from under a
    # running embedding write would fail the write rather than the delete. It
    # still lands well before CloudFormation reaches the vector bucket, which is
    # the ordering that actually matters.
    ResourceType.VECTOR_INDEX: 45,
    ResourceType.STATE_MACHINE: 50,
    # MCP server teardown: the gateway target is deleted first (it names
    # the provider), then the credential provider (it names the secret), then
    # the SECRET at 63. Both sit above the Lambdas/state machines that call the
    # gateway and below SECRET, so target -> provider -> secret always holds.
    # They sit at 51 and 52 so the SageMaker chain below keeps 55 to 59.
    ResourceType.GATEWAY_TARGET: 51,
    ResourceType.CREDENTIAL_PROVIDER: 52,
    # The SageMaker chain: alarms, then the scaling target and its
    # policies, then the endpoint (the sweeper waits until it is gone), then the
    # endpoint config, then the model. Alarms moved from 60 to 55 to make room —
    # nothing depends on an alarm, so deleting it earlier is always safe, and the
    # whole chain still precedes the IAM roles (a model names its execution role).
    ResourceType.CLOUDWATCH_ALARM: 55,
    ResourceType.AUTOSCALING_TARGET: 56,
    ResourceType.SAGEMAKER_ENDPOINT: 57,
    ResourceType.SAGEMAKER_ENDPOINT_CONFIG: 58,
    ResourceType.SAGEMAKER_MODEL: 59,
    ResourceType.SCHEDULER_SCHEDULE: 61,
    # Third-party provider resources are deleted with the tenant's provider key, read
    # from the Integration SECRET — so they must go before ``SECRET`` (63). Nothing
    # in the account depends on them.
    ResourceType.HIGGSFIELD_CUSTOM_REFERENCE: 62,
    ResourceType.ELEVENLABS_VOICE: 62,
    ResourceType.S3_LIFECYCLE_RULE: 63,
    # Secrets and Rekognition collections are leaves — nothing depends on them —
    # but they are read BY the runtime Lambdas, so they go after those.
    ResourceType.SECRET: 63,
    ResourceType.REKOGNITION_COLLECTION: 64,
    # After the state machine (whose dispatcher invokes RunTask against it) and
    # before the IAM roles it references via taskRoleArn/executionRoleArn.
    ResourceType.ECS_TASK_DEFINITION: 66,
    # A knowledge base refuses DeleteKnowledgeBase while a data source is attached,
    # so the data source goes first. Both go after the runtime Lambdas/state
    # machines that start ingestion jobs against them, and BEFORE the IAM roles:
    # the KB names the CDK-owned service role, and a role that is still referenced
    # by a live KB is exactly the dangling-reference case the IAM ordering exists for.
    ResourceType.BEDROCK_DATA_SOURCE: 67,
    ResourceType.BEDROCK_KNOWLEDGE_BASE: 68,
    ResourceType.BATCH_JOB_DEFINITION: 69,
    ResourceType.IAM_ROLE: 70,
    ResourceType.IAM_POLICY: 80,
    # Keep-only: the rank only orders the listing (before the IAM ranks, which must stay
    # last); nothing is ever deleted at it.
    ResourceType.S3_BUCKET: 62,
}


def deletion_order_for(resource_type: ResourceType | str) -> int:
    """Return the deletion-order rank for a resource type.

    Unknown types sort at 65 — after every dependent resource but BEFORE
    ``IAM_ROLE`` (70) and ``IAM_POLICY`` (80). That is deliberate and
    conservative: an unrecognised resource is far more likely to be something
    that *references* a role than something a role references, so deleting it
    first is the ordering that cannot deadlock.

    Args:
        resource_type: A :class:`ResourceType` or its string value.

    Returns:
        Integer rank; lower is deleted earlier.
    """
    if isinstance(resource_type, str):
        try:
            resource_type = ResourceType(resource_type)
        except ValueError:
            return 65
    return DELETION_ORDER.get(resource_type, 65)


def build_resource_sk(
    service: str,
    resource_type: ResourceType | str,
    physical_id: str,
) -> str:
    """Build the DynamoDB sort key for a runtime resource record.

    Args:
        service: Owning service name (e.g. ``"pipelines"``).
        resource_type: Resource type.
        physical_id: Physical resource identifier (role name, queue name, ...).

    Returns:
        Sort key like ``RESOURCE#pipelines#iam_role#mlake-dev-pipe-role-abc``.
    """
    rt = resource_type.value if isinstance(resource_type, ResourceType) else resource_type
    return f"{RESOURCE_SK_PREFIX}#{service}#{rt}#{physical_id}"


def build_tenant_pk(tenant_id: str) -> str:
    """Build the tenant partition key (``TENANT#{tenant_id}``)."""
    return f"{_TENANT_PK_PREFIX}#{tenant_id}"


def split_event_rule_arn(rule_arn: str) -> tuple[str, str]:
    """Split an EventBridge rule ARN into ``(event_bus_name, rule_name)``.

    An EventBridge rule ARN carries the bus in its resource path ONLY when the
    rule is on a custom bus::

        arn:aws:events:us-east-1:123:rule/my-rule                  -> ("default", "my-rule")
        arn:aws:events:us-east-1:123:rule/my-bus/my-rule           -> ("my-bus", "my-rule")

    This distinction is load-bearing and was the reason runtime pipeline rules
    survived every teardown. ``arn.split("rule/")[-1]`` yields ``my-bus/my-rule``
    for the custom-bus form, which is not a legal rule name, and ``DeleteRule``
    without ``EventBusName`` targets the DEFAULT bus — so the delete raised
    ``ResourceNotFoundException``, that error was treated as "already gone", and
    the rule was left running against a bus whose stack was about to be deleted.

    Returns ``("default", <arn>)`` unchanged for anything that is not a rule ARN,
    so a caller that was handed a bare rule name still gets a usable pair.
    """
    if "rule/" not in rule_arn:
        return "default", rule_arn
    path = rule_arn.split("rule/", 1)[1]
    if "/" in path:
        bus, _, name = path.partition("/")
        return bus or "default", name
    return "default", path


@dataclass
class RuntimeResource:
    """A single runtime-created AWS resource record.

    Attributes:
        service: Owning service name.
        resource_type: Type of resource.
        physical_id: Physical identifier used to delete it.
        arn: Resource ARN when available.
        region: AWS region the resource lives in.
        account_id: AWS account the resource lives in.
        permissions_boundary_arn: For IAM roles, the boundary policy ARN that
            must be cleared before the role (and the policy) can be deleted.
        parent_entity_id: The domain entity that owns this resource
            (e.g. the pipeline or connector id).
        created_by: User/principal that triggered provisioning.
        extra: Optional resource-specific fields (e.g. queue URL, rule targets).
    """

    service: str
    resource_type: ResourceType
    physical_id: str
    arn: str = ""
    region: str = ""
    account_id: str = ""
    permissions_boundary_arn: str = ""
    parent_entity_id: str = ""
    created_by: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def to_item(self, tenant_id: str) -> dict[str, Any]:
        """Serialize to a DynamoDB item (all snake_case business attributes)."""
        rt = self.resource_type
        item: dict[str, Any] = {
            "PK": build_tenant_pk(tenant_id),
            "SK": build_resource_sk(self.service, rt, self.physical_id),
            "entity_type": RUNTIME_RESOURCE_ENTITY_TYPE,
            "tenant_id": tenant_id,
            "service": self.service,
            "resource_type": rt.value if isinstance(rt, ResourceType) else rt,
            "physical_id": self.physical_id,
            "deletion_order": deletion_order_for(rt),
            "created_at": utc_iso(),
        }
        if self.arn:
            item["arn"] = self.arn
        if self.region:
            item["region"] = self.region
        if self.account_id:
            item["account_id"] = self.account_id
        if self.permissions_boundary_arn:
            item["permissions_boundary_arn"] = self.permissions_boundary_arn
        if self.parent_entity_id:
            item["parent_entity_id"] = self.parent_entity_id
        if self.created_by:
            item["created_by"] = self.created_by
        if self.extra:
            # Namespaced to avoid clobbering structural attributes.
            item["extra"] = self.extra
        return item


class RuntimeResourceRegistry:
    """Records and removes runtime-resource entries in a service's DynamoDB table.

    All boto3 access is lazy and injectable for testing.
    """

    def __init__(
        self,
        table_name: str | None = None,
        *,
        table: Table | None = None,
        region: str | None = None,
    ) -> None:
        """Initialize the registry.

        Args:
            table_name: Name of the service's DynamoDB table. Falls back to
                the ``RUNTIME_REGISTRY_TABLE`` env var when omitted.
            table: Pre-built DynamoDB Table resource (for testing).
            region: AWS region for the DynamoDB resource.
        """
        self._table_name = table_name or os.environ.get("RUNTIME_REGISTRY_TABLE")
        self._region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._table = table

    @property
    def table(self) -> Table:
        """Lazily resolve the DynamoDB Table resource."""
        if self._table is None:
            if not self._table_name:
                raise ValueError(
                    "RuntimeResourceRegistry requires a table_name "
                    "(or RUNTIME_REGISTRY_TABLE env var)"
                )
            self._table = boto3.resource("dynamodb", region_name=self._region).Table(
                self._table_name
            )
        return self._table

    def register(
        self,
        *,
        tenant_id: str,
        service: str,
        resource_type: ResourceType | str,
        physical_id: str,
        arn: str = "",
        region: str = "",
        account_id: str = "",
        permissions_boundary_arn: str = "",
        parent_entity_id: str = "",
        created_by: str = "",
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record a runtime resource. Idempotent (overwrites by PK/SK).

        Args:
            tenant_id: Owning tenant.
            service: Owning service name.
            resource_type: Type of resource.
            physical_id: Physical identifier used to delete it.
            arn: Resource ARN when available.
            region: AWS region (defaults to the registry's region).
            account_id: AWS account id.
            permissions_boundary_arn: IAM role boundary policy ARN, if any.
            parent_entity_id: Owning domain entity id.
            created_by: Principal that triggered provisioning.
            extra: Optional resource-specific fields.

        Returns:
            The stored DynamoDB item.
        """
        rt = ResourceType(resource_type) if isinstance(resource_type, str) else resource_type
        resource = RuntimeResource(
            service=service,
            resource_type=rt,
            physical_id=physical_id,
            arn=arn,
            region=region or self._region,
            account_id=account_id,
            permissions_boundary_arn=permissions_boundary_arn,
            parent_entity_id=parent_entity_id,
            created_by=created_by,
            extra=extra or {},
        )
        item = resource.to_item(tenant_id)
        self.table.put_item(Item=item)
        logger.info(
            "Registered runtime resource",
            extra={
                "service": service,
                "resource_type": item["resource_type"],
                "physical_id": physical_id,
            },
        )
        return item

    def register_platform(
        self,
        *,
        service: str,
        resource_type: ResourceType | str,
        physical_id: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Record a DEPLOYMENT-WIDE runtime resource under the ``PLATFORM`` tenant.

        For resources no tenant owns — the models service's SageMaker models,
        endpoint configs, endpoints, scaling targets and alarms
        (``service="models"``). Equivalent to :meth:`register` with
        ``tenant_id=PLATFORM_TENANT_ID``; it exists so the sentinel is never
        spelled (or misspelled) at a call site. ``kwargs`` are passed through to
        :meth:`register` (``arn``, ``region``, ``account_id``, ``extra``, ...).
        """
        return self.register(
            tenant_id=PLATFORM_TENANT_ID,
            service=service,
            resource_type=resource_type,
            physical_id=physical_id,
            **kwargs,
        )

    def deregister_platform(
        self,
        *,
        service: str,
        resource_type: ResourceType | str,
        physical_id: str,
    ) -> None:
        """Remove a ``PLATFORM`` row after the resource is deleted. Idempotent."""
        self.deregister(
            tenant_id=PLATFORM_TENANT_ID,
            service=service,
            resource_type=resource_type,
            physical_id=physical_id,
        )

    def deregister(
        self,
        *,
        tenant_id: str,
        service: str,
        resource_type: ResourceType | str,
        physical_id: str,
    ) -> None:
        """Remove a runtime-resource record after the resource is deleted.

        Idempotent: deleting a missing item is a no-op.
        """
        rt = resource_type.value if isinstance(resource_type, ResourceType) else resource_type
        self.table.delete_item(
            Key={
                "PK": build_tenant_pk(tenant_id),
                "SK": build_resource_sk(service, rt, physical_id),
            }
        )
        logger.info(
            "Deregistered runtime resource",
            extra={"service": service, "resource_type": rt, "physical_id": physical_id},
        )
