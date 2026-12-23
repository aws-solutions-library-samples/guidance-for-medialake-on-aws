"""Runtime provisioner for per-connector infrastructure.

Creates/deletes SQS queues, EventBridge rules, and scheduled syncs
at connector create/delete time (not CDK deploy-time).

"""

import fnmatch
import json
import os
import re
import time
from collections.abc import Callable, Sequence
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain import route_refilter
from domain import webhook_lifecycle as hooks
from domain.declaration import WorkerFunction
from domain.naming import ConnectorResourceNames
from domain.poll_interval import tick_input, tick_schedule_expression
from domain.role_policies import (
    POLL_WORKER_RULES,
    QUEUE_WORKER_RULES,
    LandingWorkerGrants,
    PolicyScope,
    PollWorkerGrants,
    QueueWorkerGrants,
    landing_policy_document,
    policy_document,
)
from domain.route_refilter import build_s3_event_pattern
from domain.worker_settings import (
    check_environment,
)
from infra.connector_plans import (
    POLL_PLAN,
    QUEUE_PLAN,
    PlanRun,
    PollWorkerSpec,
    QueueWorkerSpec,
    error_code,
    function_queue_variables,
    poll_worker_environment,
    run_plan,
    v2_bus_arn,
)
from infra.landing_plan import LandingWorkerSpec, landing_plan
from shared_utilities import queue_tags
from shared_utilities.custom_tags import merge_custom_tags
from shared_utilities.runtime_network import vpc_access_statements

logger = Logger(child=True)


def _with_runtime_network(policy_json: str) -> str:
    """The role policy, plus network-interface rights when the API is private.

    A connector's functions are attached to the VPC then (``connector_plans``), and a
    VPC-attached function's role must be able to make its network interfaces.
    """
    extra = vpc_access_statements()
    if not extra:
        return policy_json
    document = json.loads(policy_json)
    document["Statement"] = [*document["Statement"], *extra]
    return json.dumps(document)


#: Visibility timeout for a Tier-1 DLQ, in seconds. Must be at least the platform DLQ
#: escalator's function timeout (the BACKGROUND profile, 300s) or Lambda refuses to
#: create the event source mapping that feeds the failed-message inbox. Mirrors
#: ``PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS`` in infra, which
#: is where the CDK-declared queues get the same value; the two are separate because
#: infra constants are not importable from a Lambda bundle.
ESCALATOR_VISIBILITY_TIMEOUT_SECONDS = 300

#: Prefix for the CORS rule this service owns on a connector bucket. Browser
#: uploads (presigned PUT from the SPA) are cross-origin against the customer's
#: bucket, so without a CORS rule every upload fails in the browser with no
#: server-side signal. The rule is identified by ``ID`` so it can be added and
#: removed WITHOUT touching rules the customer already had.
UPLOAD_CORS_RULE_ID_PREFIX = "medialake-uploads-"


#: One definition, shared with the plan steps.
_error_code = error_code


#: Error codes that mean "already deleted" across the services a teardown touches.
_GONE_CODES = frozenset(
    {
        "ResourceNotFoundException",  # Lambda, EventBridge, Logs, Scheduler
        "NoSuchEntity",  # IAM
        "AWS.SimpleQueueService.NonExistentQueue",  # SQS (query protocol)
        "QueueDoesNotExist",  # SQS (JSON protocol)
    }
)

#: ``CreateQueue`` within 60 s of deleting a queue of the same name.
_QUEUE_DELETED_RECENTLY = frozenset(
    {"AWS.SimpleQueueService.QueueDeletedRecently", "QueueDeletedRecently"}
)
#: The wait before the one retry of a ``QueueDeletedRecently`` create, and the time that
#: must remain in the invocation to start it (step 2).
QUEUE_REUSE_WAIT_SECONDS = 65
QUEUE_REUSE_MIN_REMAINING_MS = 240_000
#: Backoff between ``CreateSecret`` retries while the key secret's name is still taken.
SECRET_NAME_BACKOFF_SECONDS = (1, 2, 4, 8)
#: Lambda refuses ``DeleteEventSourceMapping`` with ``ResourceInUseException`` while the
#: mapping is still changing state (the disable just sent leaves it ``Disabling`` for a
#: few seconds). The delete is retried this often, this far apart: 30 s in all.
HOOKS_MAPPING_DELETE_ATTEMPTS = 15
HOOKS_MAPPING_DELETE_DELAY_SECONDS = 2


#: Attribute a provisioning failure carries when its rollback left resources behind:
#: ``[(resource_type, physical_id), ...]`` (see ``ConnectorProvisioner._note_retained``).
RETAINED_ATTRIBUTE = "retained_resources"

#: How a landing bucket is named in the list of resources a teardown keeps: the runtime
#: registry's keep-only bucket type (``ResourceType.S3_BUCKET``), recorded and listed, never
#: deleted. The delete route registers it and answers it as kept.
LANDING_BUCKET_RESOURCE_TYPE = "s3_bucket"


def _listed(value: Any) -> list[str]:
    """A comma-joined resource list as recorded (``a,b``), without empties."""
    return [v for v in str(value or "").split(",") if v]


def _gone(exc: Exception) -> bool:
    """Whether a delete failed only because the resource no longer exists."""
    return _error_code(exc) in _GONE_CODES


_v2_bus_arn = v2_bus_arn


#: The connector calls the platform as ``connector-worker``. The custom authorizer
#: accepts that identity from a connector role only when this tag names it, and only
#: for the role's ``TenantId`` (service-caller-proof design, section 9).
CONNECTOR_SERVICE_CALLER_TAG = {"MediaLakeServiceCaller": "connector-worker"}

#: Env var naming the stack-owned permissions boundary every same-account connector
#: role must carry. IAM refuses the API's CreateRole, PutRolePolicy and
#: PutRolePermissionsBoundary on a connector role without it (runtime-role-boundaries
#: spec); the document is ``connector_role_boundary.json`` beside this file.
CONNECTOR_ROLE_BOUNDARY_ENV = "CONNECTOR_ROLE_BOUNDARY_ARN"

#: Variables from the connectors stack. The patterns match the platform's own buckets:
#: the compact form (``{prefix}-{env}-*-{account7}-*`` plus the CDK bootstrap bucket),
#: which covers every bucket the role boundary excludes by name and fits the function's
#: 4 KB environment. The managed intake bucket is the one platform bucket a connector
#: may watch.
PLATFORM_BUCKET_PATTERNS_ENV = "PLATFORM_BUCKET_ARN_PATTERNS"
MANAGED_INTAKE_BUCKET_ENV = "MANAGED_INTAKE_BUCKET"
#: The roots of the uploads bucket that hold assets (``UploadsBucket.USER_PREFIX`` and
#: ``SHARED_PREFIX`` in infra); keep in step with the role boundary's named statement.
MANAGED_INTAKE_ROOTS = ("user", "shared")


class PlatformBucketError(RuntimeError):
    """A connector role would reach a platform bucket, or the check cannot run."""


def assert_connector_bucket_allowed(bucket_name: str) -> None:
    """Refuse a connector bucket that is one of the platform's own.

    A connector's role names its bucket, so the only way it reaches a platform bucket
    is by being pointed at one. The managed intake connector is the single exception,
    by exact name. Fails closed: with either variable missing it raises instead of
    writing a role without the check.

    Raises:
        PlatformBucketError: the variables are unset, or ``bucket_name`` is a platform
            bucket other than the managed intake bucket.
    """
    patterns = [
        p.strip() for p in os.environ.get(PLATFORM_BUCKET_PATTERNS_ENV, "").split(",") if p.strip()
    ]
    managed = os.environ.get(MANAGED_INTAKE_BUCKET_ENV, "").strip()
    if not patterns or not managed:
        raise PlatformBucketError(
            f"{PLATFORM_BUCKET_PATTERNS_ENV} and {MANAGED_INTAKE_BUCKET_ENV} must be set; "
            "refusing to write a connector role policy without the platform bucket check"
        )
    if bucket_name == managed:
        return
    arn = f"arn:aws:s3:::{bucket_name}"
    if any(fnmatch.fnmatchcase(arn, pattern) for pattern in patterns):
        raise PlatformBucketError(
            f"{bucket_name!r} is one of this deployment's own buckets; only the managed "
            "intake bucket can back a connector"
        )


_BOUNDARY_ARN = re.compile(r"^arn:aws[a-z-]*:iam::\d{12}:policy/[\w+=,.@/-]+$")


class ConnectorRoleBoundaryError(RuntimeError):
    """``CONNECTOR_ROLE_BOUNDARY_ARN`` is unset or not a managed-policy ARN."""


def connector_role_boundary_arn() -> str:
    """The boundary every same-account connector role must carry.

    Raises:
        ConnectorRoleBoundaryError: when the variable is unset or malformed, so the
            failure is named before any IAM call instead of surfacing as AccessDenied.
    """
    arn = os.environ.get(CONNECTOR_ROLE_BOUNDARY_ENV, "").strip()
    if not _BOUNDARY_ARN.match(arn):
        raise ConnectorRoleBoundaryError(
            f"{CONNECTOR_ROLE_BOUNDARY_ENV} must be set to the connector role boundary "
            f"policy ARN (got {arn!r}); refusing to create or update a connector role without it"
        )
    return arn


class ConnectorProvisioner:
    """Provisions per-connector AWS resources at runtime."""

    def __init__(
        self,
        region: str | None = None,
        account_id: str | None = None,
        sqs_client: Any = None,
        events_client: Any = None,
        s3_client: Any = None,
        scheduler_client: Any = None,
        lambda_client: Any = None,
        cloudwatch_client: Any = None,
        iam_client: Any = None,
        logs_client: Any = None,
        secretsmanager_client: Any = None,
    ) -> None:
        self._region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._account_id = account_id
        self._sqs = sqs_client
        self._events = events_client
        self._s3 = s3_client
        self._scheduler = scheduler_client
        self._lambda = lambda_client
        self._cloudwatch = cloudwatch_client
        self._iam = iam_client
        self._logs = logs_client
        self._secretsmanager = secretsmanager_client
        self._is_satellite = False
        #: Revokes a connector's public endpoint: ``(tenant_id, endpoint_id)``. ``None``
        #: uses ``webhook_endpoints.delete_endpoint`` (tests stand one in).
        self.endpoint_revoker: Callable[[str, str], None] | None = None
        # EventsV2 subscriber routes for the S3 events (infra.connector_routes); built
        # lazily, only for same-account connectors where the deployment runs V2.
        self._routes: Any = None
        # Single source of truth for per-connector resource names, following the
        # {resource_prefix}-{environment}-connector-{short_id}-* convention.
        self._names = ConnectorResourceNames.from_env()

    @property
    def deployment_name(self) -> str:
        """This deployment's identifier, ``{resource_prefix}-{environment}``."""
        return f"{self._names.resource_prefix}-{self._names.environment}"

    @classmethod
    def for_satellite(
        cls,
        region: str,
        account_id: str,
        role_arn: str,
        external_id: str,
    ) -> "ConnectorProvisioner":
        """Create a provisioner that operates in a satellite account via AssumeRole.

        Args:
            region: Target region for resource creation.
            account_id: Target AWS account ID.
            role_arn: IAM role ARN to assume (e.g., MediaLakeTrustRole).
            external_id: External ID for the AssumeRole call.

        Returns:
            ConnectorProvisioner with cross-account credentials.
        """
        sts = boto3.client("sts")
        creds = sts.assume_role(
            RoleArn=role_arn,
            RoleSessionName="ml-connector-provision",
            ExternalId=external_id,
            DurationSeconds=3600,
        )["Credentials"]

        kwargs = {
            "aws_access_key_id": creds["AccessKeyId"],
            "aws_secret_access_key": creds["SecretAccessKey"],
            "aws_session_token": creds["SessionToken"],
            "region_name": region,
        }

        instance = cls(
            region=region,
            account_id=account_id,
            sqs_client=boto3.client("sqs", **kwargs),
            events_client=boto3.client("events", **kwargs),
            s3_client=boto3.client("s3", **kwargs),
            scheduler_client=boto3.client("scheduler", **kwargs),
            lambda_client=boto3.client("lambda", **kwargs),
            cloudwatch_client=boto3.client("cloudwatch", **kwargs),
            iam_client=boto3.client("iam", **kwargs),
            logs_client=boto3.client("logs", **kwargs),
        )
        instance._is_satellite = True
        return instance

    @property
    def sqs(self) -> Any:
        if self._sqs is None:
            self._sqs = boto3.client("sqs", region_name=self._region)
        return self._sqs

    @property
    def events(self) -> Any:
        if self._events is None:
            self._events = boto3.client("events", region_name=self._region)
        return self._events

    @property
    def s3(self) -> Any:
        if self._s3 is None:
            self._s3 = boto3.client("s3", region_name=self._region)
        return self._s3

    @property
    def scheduler(self) -> Any:
        if self._scheduler is None:
            self._scheduler = boto3.client("scheduler", region_name=self._region)
        return self._scheduler

    @property
    def lambda_client(self) -> Any:
        if self._lambda is None:
            self._lambda = boto3.client("lambda", region_name=self._region)
        return self._lambda

    @property
    def logs(self) -> Any:
        if self._logs is None:
            self._logs = boto3.client("logs", region_name=self._region)
        return self._logs

    @property
    def secretsmanager(self) -> Any:
        if self._secretsmanager is None:
            self._secretsmanager = boto3.client("secretsmanager", region_name=self._region)
        return self._secretsmanager

    @property
    def cloudwatch(self) -> Any:
        if self._cloudwatch is None:
            self._cloudwatch = boto3.client("cloudwatch", region_name=self._region)
        return self._cloudwatch

    @property
    def iam(self) -> Any:
        if self._iam is None:
            self._iam = boto3.client("iam")
        return self._iam

    @property
    def account_id(self) -> str:
        if self._account_id is None:
            self._account_id = boto3.client("sts").get_caller_identity()["Account"]
        return self._account_id

    # =========================================================================
    # Per-connector IAM role
    # =========================================================================

    def _converge_identity_tags(
        self, role_name: str, connector_id: str, tenant_id: str, connector_type: str
    ) -> None:
        """Re-apply the signed-identity binding tags to an existing connector role.

        CreateRole sets them at birth; a role created before they existed must still
        bind to its tenant's ``connector-worker`` (custom authorizer, signed service identity).
        ``ConnectorType`` is forwarded by the authorizer as ``callerConnectorType``; it is written only when the caller knows the type. The
        service-caller tag goes in the same call, so a convergence is one TagRole.
        """
        tags = [
            {"Key": "ConnectorId", "Value": connector_id},
            {"Key": "TenantId", "Value": tenant_id},
            {"Key": "ManagedBy", "Value": "medialake-connector-service"},
            {"Key": "media_lake_resource_prefix", "Value": self._names.resource_prefix},
            {"Key": "media_lake_env", "Value": self._names.environment},
        ]
        if connector_type:
            tags.append({"Key": "ConnectorType", "Value": connector_type})
        tags.extend({"Key": k, "Value": v} for k, v in CONNECTOR_SERVICE_CALLER_TAG.items())
        self.iam.tag_role(RoleName=role_name, Tags=tags)

    def _create_connector_role(
        self,
        connector_id: str,
        tenant_id: str,
        bucket_name: str,
        queue_arn: str,
        dlq_t1_arn: str,
        event_bus_name: str,
        asset_api_execute_arn: str = "",
        human_review_table_arn: str = "",
        checksum_compute_queue_arn: str = "",
        upload_permission: str = "read_only",
        prefix: str | None = None,
        connector_type: str = "",
        part_ingest: bool = False,
    ) -> str:
        """Create a scoped IAM role for a per-connector Lambda.

        The role grants only the permissions this specific connector needs:
        - Read from its target S3 bucket
        - Receive/delete from its SQS ingestion queue and send to its Tier-1 DLQ
        - Publish to EventBridge
        - Invoke the Asset Service API (SigV4/execute-api), when its ARN is supplied
        - Write a terminal failure to the shared Human Review table, when its ARN is supplied
        - Write CloudWatch logs and X-Ray traces
        - When ``upload_permission == "read_write"`` (the connector opted into
          uploads at onboarding): object write + tagging + multipart on the
          bucket, scoped to the connector's ``prefix`` jail when one is set —
          the provisioning half of connector-targeted uploads.
        - When ``part_ingest`` (S3 GetPart first-part intake): read in-progress
          uploads (``s3:GetIncompleteUpload``).

        This is the ONLY runtime role a Worker uses — there is no shared
        ``ConnectorLambdaRole`` and no shared-Lambda fallback.

        Returns:
            The role ARN.
        """
        role_name = self._names.role(connector_id)
        # A same-account role must carry the stack-owned boundary (IAM refuses it
        # otherwise). A satellite's role lives in that account, which caps its own.
        boundary = self._role_boundary_arn()

        assume_role_policy = json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"Service": "lambda.amazonaws.com"},
                        "Action": "sts:AssumeRole",
                    }
                ],
            }
        )

        inline_policy = self._connector_role_policy_document(
            connector_id,
            bucket_name=bucket_name,
            queue_arn=queue_arn,
            dlq_t1_arn=dlq_t1_arn,
            event_bus_name=event_bus_name,
            asset_api_execute_arn=asset_api_execute_arn,
            human_review_table_arn=human_review_table_arn,
            checksum_compute_queue_arn=checksum_compute_queue_arn,
            upload_permission=upload_permission,
            prefix=prefix,
            part_ingest=part_ingest,
        )

        try:
            resp = self.iam.create_role(
                RoleName=role_name,
                AssumeRolePolicyDocument=assume_role_policy,
                Description=f"Execution role for connector {connector_id}",
                **({"PermissionsBoundary": boundary} if boundary else {}),
                Tags=[
                    {"Key": key, "Value": value}
                    for key, value in merge_custom_tags(
                        {
                            "ConnectorId": connector_id,
                            "TenantId": tenant_id,
                            "ManagedBy": "medialake-connector-service",
                            # With ManagedBy + TenantId these bind the role's signed
                            # identity to this tenant's connector-worker, and to this
                            # deployment only (custom authorizer caller binding).
                            "media_lake_resource_prefix": self._names.resource_prefix,
                            "media_lake_env": self._names.environment,
                            # Forwarded as callerConnectorType.
                            **({"ConnectorType": connector_type} if connector_type else {}),
                            **CONNECTOR_SERVICE_CALLER_TAG,
                        }
                    ).items()
                ],
            )
            role_arn = resp["Role"]["Arn"]

            self.iam.put_role_policy(
                RoleName=role_name,
                PolicyName=self._names.policy(connector_id),
                PolicyDocument=inline_policy,
            )

            # IAM role propagation takes a few seconds
            logger.info("Waiting for IAM role propagation", extra={"role_name": role_name})
            time.sleep(10)

            logger.info(
                "Per-connector IAM role created",
                extra={"role_name": role_name, "connector_id": connector_id},
            )
            return role_arn
        except self.iam.exceptions.EntityAlreadyExistsException:
            # Role already exists (retry scenario). Re-apply the CURRENT policy rather
            # than trusting whatever an earlier run attached: put_role_policy
            # overwrites by name, so this is idempotent, and it is how a role created
            # before a grant was added picks that grant up. The boundary goes on
            # FIRST: IAM refuses a policy write onto a role that does not carry it.
            self._ensure_role_boundary(role_name, boundary)
            self.iam.put_role_policy(
                RoleName=role_name,
                PolicyName=self._names.policy(connector_id),
                PolicyDocument=inline_policy,
            )
            self._converge_identity_tags(role_name, connector_id, tenant_id, connector_type)
            resp = self.iam.get_role(RoleName=role_name)
            return resp["Role"]["Arn"]

    def _role_boundary_arn(self) -> str:
        """The boundary for a role this provisioner creates, or ``""`` for a satellite."""
        return "" if self._is_satellite else connector_role_boundary_arn()

    def _ensure_role_boundary(self, role_name: str, boundary: str) -> None:
        """Set the boundary on an existing role; re-setting the same one is a no-op in IAM."""
        if boundary:
            self.iam.put_role_permissions_boundary(RoleName=role_name, PermissionsBoundary=boundary)

    def _tag_service_caller(self, role_name: str) -> None:
        self.iam.tag_role(
            RoleName=role_name,
            Tags=[{"Key": k, "Value": v} for k, v in CONNECTOR_SERVICE_CALLER_TAG.items()],
        )

    def refresh_connector_role_policy(
        self,
        connector_id: str,
        *,
        bucket_name: str,
        queue_arn: str,
        dlq_t1_arn: str,
        event_bus_name: str,
        asset_api_execute_arn: str = "",
        human_review_table: str = "",
        checksum_compute_queue_arn: str = "",
        upload_permission: str = "read_only",
        prefix: str | None = None,
        tenant_id: str = "",
        connector_type: str = "",
        part_ingest: bool = False,
    ) -> None:
        """Re-apply the current inline policy to an already-provisioned connector's role.

        A role's policy is written once, at creation, so a grant added to
        :meth:`_connector_role_policy_document` later never reached the roles that
        already existed — which is how every managed-intake Worker stayed without
        ``kms:Decrypt`` on the platform's own uploads bucket. ``put_role_policy``
        overwrites by name, so calling this on every refresh is safe.

        ``human_review_table`` is the table NAME, as :meth:`provision_connector` takes it.
        """
        boundary = self._role_boundary_arn()
        human_review_table_arn = (
            f"arn:aws:dynamodb:{self._region}:{self.account_id}:table/{human_review_table}"
            if human_review_table
            else ""
        )
        # Boundary first: a role created before it existed converges here, and IAM
        # refuses the policy write below on a role without it.
        self._ensure_role_boundary(self._names.role(connector_id), boundary)
        self.iam.put_role_policy(
            RoleName=self._names.role(connector_id),
            PolicyName=self._names.policy(connector_id),
            PolicyDocument=self._connector_role_policy_document(
                connector_id,
                bucket_name=bucket_name,
                queue_arn=queue_arn,
                dlq_t1_arn=dlq_t1_arn,
                event_bus_name=event_bus_name,
                asset_api_execute_arn=asset_api_execute_arn,
                human_review_table_arn=human_review_table_arn,
                checksum_compute_queue_arn=checksum_compute_queue_arn,
                upload_permission=upload_permission,
                prefix=prefix,
                part_ingest=part_ingest,
            ),
        )
        if tenant_id:
            # The authorizer binds the Worker's signed identity through these tags (the
            # service-caller tag included); a role born before they existed gets them here.
            self._converge_identity_tags(
                self._names.role(connector_id), connector_id, tenant_id, connector_type
            )
        else:
            # A role made before the tag existed gains it here (upgrade, redeploy).
            self._tag_service_caller(self._names.role(connector_id))
        logger.info(
            "Per-connector IAM role policy re-applied",
            extra={"connector_id": connector_id, "role_name": self._names.role(connector_id)},
        )

    def _connector_role_policy_document(
        self,
        connector_id: str,
        *,
        bucket_name: str,
        queue_arn: str,
        dlq_t1_arn: str,
        event_bus_name: str,
        asset_api_execute_arn: str = "",
        human_review_table_arn: str = "",
        checksum_compute_queue_arn: str = "",
        upload_permission: str = "read_only",
        prefix: str | None = None,
        part_ingest: bool = False,
    ) -> str:
        """The inline policy a queue-shape (S3) connector's role carries, as JSON.

        One builder for both the create and the refresh path, so a role that is
        refreshed ends up with exactly what a new one is created with. The statements
        come from :data:`domain.role_policies.QUEUE_WORKER_RULES`.
        """
        assert_connector_bucket_allowed(bucket_name)
        # The platform's own uploads bucket holds assets under ``user/`` and ``shared/``
        # only (``scratch/`` is agent scratch, never an asset), and the role boundary
        # names just those two roots, so every object grant there is per root.
        managed = bucket_name == os.environ.get(MANAGED_INTAKE_BUCKET_ENV, "").strip()
        grants = QueueWorkerGrants(
            bucket_name=bucket_name,
            object_roots=MANAGED_INTAKE_ROOTS if managed else (),
            queue_arn=queue_arn,
            dlq_t1_arn=dlq_t1_arn,
            event_bus_name=event_bus_name,
            asset_api_execute_arn=asset_api_execute_arn,
            human_review_table_arn=human_review_table_arn,
            checksum_compute_queue_arn=checksum_compute_queue_arn,
            upload_permission=upload_permission,
            prefix=prefix,
            part_ingest=part_ingest,
        )
        return _with_runtime_network(
            policy_document(self._policy_scope(connector_id), grants, QUEUE_WORKER_RULES)
        )

    def _policy_scope(self, connector_id: str) -> PolicyScope:
        """Where this provisioner's roles live, for the statement rules."""
        return PolicyScope(
            region=self._region,
            account=self.account_id,
            deployment=self.deployment_name,
            log_group_wildcard=self._names.ingest_log_group_wildcard(connector_id),
        )

    def _attach_dlq_escalator(
        self,
        dlq_arn: str,
        connector_id: str,
        created: dict[str, Any],
    ) -> None:
        """Subscribe the platform DLQ escalator to a per-connector Tier-1 DLQ.

        Records the mapping UUID in ``created`` under ``dlqEscalatorMappingUUID`` so
        rollback and deprovisioning can remove it.

        A failure here is logged, not raised: the connector still ingests without the
        escalator attached, and refusing to create a connector because an observability
        subscription could not be made would be disproportionate. The warning is the
        signal that a DLQ is unwatched.
        """
        if self._is_satellite:
            logger.info(
                "Satellite connector — Tier-1 DLQ not attached to the hub escalator",
                extra={"connector_id": connector_id},
            )
            return

        escalator_arn = os.environ.get("ESCALATOR_FUNCTION_ARN", "")
        if not escalator_arn:
            logger.warning(
                "ESCALATOR_FUNCTION_ARN is unset — this connector's Tier-1 DLQ will not "
                "escalate to the failed-message inbox",
                extra={"connector_id": connector_id, "dlq_arn": dlq_arn},
            )
            return

        try:
            resp = self.lambda_client.create_event_source_mapping(
                EventSourceArn=dlq_arn,
                FunctionName=escalator_arn,
                # Matches the escalator's own batch sizing: ten single-item DynamoDB
                # writes stay well inside the Lambda timeout.
                BatchSize=10,
                Enabled=True,
                FunctionResponseTypes=["ReportBatchItemFailures"],
            )
        except Exception as exc:
            logger.warning(
                "Failed to attach the DLQ escalator — this connector's Tier-1 DLQ is unwatched",
                extra={"connector_id": connector_id, "dlq_arn": dlq_arn, "error": str(exc)},
            )
            return

        mapping_uuid = resp.get("UUID")
        if mapping_uuid:
            created["dlqEscalatorMappingUUID"] = mapping_uuid
            logger.info(
                "DLQ escalator attached",
                extra={"connector_id": connector_id, "mapping_uuid": mapping_uuid},
            )

    def _delete_connector_role(self, connector_id: str) -> bool:
        """Delete a per-connector IAM role and its inline policies. True when it is gone."""
        role_name = self._names.role(connector_id)
        try:
            # Delete inline policies first
            policies = self.iam.list_role_policies(RoleName=role_name)
            for policy_name in policies.get("PolicyNames", []):
                self.iam.delete_role_policy(RoleName=role_name, PolicyName=policy_name)
            self.iam.delete_role(RoleName=role_name)
            logger.info("Per-connector IAM role deleted", extra={"role_name": role_name})
        except Exception as e:
            if _gone(e):
                return True
            logger.warning("Failed to delete connector IAM role", extra={"error": str(e)})
            return False
        return True

    # =========================================================================
    # Provision
    # =========================================================================

    def provision_connector(
        self,
        connector_id: str,
        tenant_id: str,
        bucket_name: str,
        bucket_region: str,
        event_bus_name: str,
        prefix: str | None = None,
        max_receive_count: int = 3,
        visibility_timeout_multiplier: int = 6,
        lambda_timeout_seconds: int = 300,
        version_s3_bucket: str | None = None,
        version_s3_key: str | None = None,
        deployed_version: str | None = None,
        lambda_layers: list[str] | None = None,
        connector_config: dict[str, Any] | None = None,
        max_concurrency: int | None = None,
        version_retention: dict | None = None,
        asset_service_url: str = "",
        asset_api_execute_arn: str = "",
        human_review_table: str = "",
        checksum_compute_queue_url: str = "",
        checksum_compute_queue_arn: str = "",
        health_sns_topic_arn: str = "",
        upload_permission: str = "read_only",
        ownership: str = "customer",
        connector_type: str = "",
        part_ingest: bool = False,
    ) -> dict[str, str]:
        """Provision a per-connector Worker Lambda, SQS ingestion queue + Tier-1 DLQ,
        EventBridge rule, scoped role and CloudWatch alarm.

        With ``part_ingest`` (S3 GetPart first-part intake) the S3 route also matches
        S3's multipart-upload part-created and aborted events, and it is always a
        classic default-bus rule, never EventsV2 subscribers.

        The Worker is ALWAYS created from the Version Catalog artifact
        (``version_s3_bucket``/``version_s3_key``) on its OWN least-privilege role —
        there is no shared ``ConnectorLambdaRole`` and no shared-Lambda fallback.
        Callers must supply a version artifact; otherwise ``ValueError`` is raised.

        The Worker's settings arrive as ``CONNECTOR_CONFIG`` (``connector_config``, the
        validated ``config``); ``max_concurrency`` caps the event-source mapping.

        There is NO Tier-2 SQS queue: the Lambda ``DeadLetterConfig`` never
        fires for SQS event-source mappings, so terminal failures are handled by the
        Worker writing to the shared Human Review store, and retryable failures redrive
        to the Tier-1 DLQ.

        Resources are created in sequence and each success is recorded. If any
        step raises, every resource created so far is torn down (best-effort and
        idempotent) before the original error is re-raised, so a failed deploy
        never leaves orphaned infrastructure behind.

        Returns:
            Dict with sqsQueueUrl, sqsQueueArn, dlqTier1Url, dlqTier1Arn,
            eventBridgeRuleName, lambdaFunctionName, connectorRoleArn, and optionally
            eventSourceMappingUUID, deployedVersion, errorAlarmName.
        """
        if not (version_s3_bucket and version_s3_key):
            # Every Worker is created from a published Version Catalog artifact
            # on its own scoped role — there is no shared-Lambda fallback.
            raise ValueError(
                "A published Worker version artifact (version_s3_bucket/version_s3_key) "
                "is required to provision a connector — no shared-Lambda fallback exists."
            )
        spec = QueueWorkerSpec(
            connector_id=connector_id,
            tenant_id=tenant_id,
            bucket_name=bucket_name,
            bucket_region=bucket_region,
            event_bus_name=event_bus_name,
            prefix=prefix,
            max_receive_count=max_receive_count,
            visibility_timeout_multiplier=visibility_timeout_multiplier,
            lambda_timeout_seconds=lambda_timeout_seconds,
            version_s3_bucket=version_s3_bucket,
            version_s3_key=version_s3_key,
            deployed_version=deployed_version,
            lambda_layers=lambda_layers,
            connector_config=connector_config,
            max_concurrency=max_concurrency,
            version_retention=version_retention,
            asset_service_url=asset_service_url,
            asset_api_execute_arn=asset_api_execute_arn,
            human_review_table=human_review_table,
            checksum_compute_queue_url=checksum_compute_queue_url,
            checksum_compute_queue_arn=checksum_compute_queue_arn,
            health_sns_topic_arn=health_sns_topic_arn,
            upload_permission=upload_permission,
            ownership=ownership,
            connector_type=connector_type,
            part_ingest=part_ingest,
        )
        # ``created`` also carries the bucket, so the rollback can remove tier rules and the
        # upload CORS rule.
        run = PlanRun(provisioner=self, spec=spec, created={"bucketName": bucket_name})
        run_plan(
            run,
            QUEUE_PLAN,
            failure_message=(
                "Connector provisioning failed — rolling back partially created resources"
            ),
        )
        logger.info("Connector infrastructure provisioned", extra={"connector_id": connector_id})
        return run.result

    # =========================================================================
    # Browser-upload CORS (additive, ownership-scoped)
    # =========================================================================

    def _upload_cors_rule(self, connector_id: str) -> dict[str, Any]:
        """The single CORS rule this service owns for a connector bucket.

        ``ExposeHeaders`` MUST include ETag: a browser multipart upload cannot
        read part ETags without it, so completion would fail even though each
        part uploaded successfully. ``AllowedHeaders`` is ``*`` because a
        presigned PUT requires the client to send the exact signed headers
        (content-type, content-length, and any ``x-amz-*`` such as tagging);
        enumerating them invites a signature mismatch on a future change.
        Origins are configurable — see ``_upload_cors_origins``.
        """
        return {
            "ID": f"{UPLOAD_CORS_RULE_ID_PREFIX}{connector_id}",
            "AllowedMethods": ["GET", "HEAD", "PUT", "POST"],
            "AllowedOrigins": self._upload_cors_origins(),
            "AllowedHeaders": ["*"],
            "ExposeHeaders": ["ETag", "Location"],
            "MaxAgeSeconds": 3000,
        }

    @staticmethod
    def _upload_cors_origins() -> list[str]:
        """Allowed browser origins for connector-bucket uploads.

        ``UPLOAD_CORS_ALLOWED_ORIGINS`` (comma-separated) should carry the app's
        CloudFront/custom domain. Falls back to ``*`` so a dev deployment works
        out of the box; set it explicitly for anything customer-facing.
        """
        raw = os.environ.get("UPLOAD_CORS_ALLOWED_ORIGINS", "").strip()
        origins = [o.strip() for o in raw.split(",") if o.strip()]
        return origins or ["*"]

    def _get_bucket_cors_rules(self, bucket_name: str) -> tuple[list[dict[str, Any]], bool]:
        """Current CORS rules plus whether the bucket had ANY configuration.

        ``(rules, had_configuration)``. A bucket with no CORS configuration
        returns ``([], False)`` — the distinction matters on removal, where the
        original "no configuration at all" state must be restored exactly.
        """
        try:
            resp = self.s3.get_bucket_cors(Bucket=bucket_name)
            return list(resp.get("CORSRules", [])), True
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "NoSuchCORSConfiguration":
                return [], False
            raise

    def provision_upload_cors(self, connector_id: str, bucket_name: str) -> str:
        """Add this service's CORS rule to a connector bucket, additively.

        Every pre-existing rule is preserved verbatim; only a rule with OUR id
        is replaced (so re-provisioning is idempotent rather than duplicating).

        Returns the rule id on success, ``""`` on failure. Failure is logged and
        swallowed: a connector still ingests without browser-upload CORS, and
        refusing to create it would be disproportionate — but the warning is the
        signal that browser uploads to this bucket will fail.
        """
        try:
            existing, _had = self._get_bucket_cors_rules(bucket_name)
            rule = self._upload_cors_rule(connector_id)
            preserved = [r for r in existing if r.get("ID") != rule["ID"]]
            self.s3.put_bucket_cors(
                Bucket=bucket_name,
                CORSConfiguration={"CORSRules": [*preserved, rule]},
            )
            logger.info(
                "Browser-upload CORS rule added to connector bucket",
                extra={
                    "connector_id": connector_id,
                    "bucket": bucket_name,
                    "rule_id": rule["ID"],
                    "preserved_rules": len(preserved),
                },
            )
            return str(rule["ID"])
        except Exception as e:  # noqa: BLE001 — never block provisioning on CORS
            logger.warning(
                "Failed to add browser-upload CORS rule — browser uploads to this "
                "bucket will fail until it is added",
                extra={"connector_id": connector_id, "bucket": bucket_name, "error": str(e)},
            )
            return ""

    def remove_upload_cors(self, connector_id: str, bucket_name: str) -> None:
        """Remove ONLY this service's CORS rule, restoring the prior state.

        - Our rule absent → the bucket is left completely untouched.
        - Other rules remain → they are written back verbatim.
        - Our rule was the only one → the CORS configuration is DELETED, which
          restores the bucket's original "no CORS configuration" state rather
          than leaving an empty configuration behind.
        """
        rule_id = f"{UPLOAD_CORS_RULE_ID_PREFIX}{connector_id}"
        try:
            existing, had_configuration = self._get_bucket_cors_rules(bucket_name)
            if not had_configuration:
                return
            remaining = [r for r in existing if r.get("ID") != rule_id]
            if len(remaining) == len(existing):
                # Not ours to remove — leave the customer's configuration alone.
                return
            if remaining:
                self.s3.put_bucket_cors(
                    Bucket=bucket_name, CORSConfiguration={"CORSRules": remaining}
                )
            else:
                self.s3.delete_bucket_cors(Bucket=bucket_name)
            logger.info(
                "Browser-upload CORS rule removed from connector bucket",
                extra={
                    "connector_id": connector_id,
                    "bucket": bucket_name,
                    "rules_left": len(remaining),
                },
            )
        except Exception as e:  # noqa: BLE001 — cleanup must not mask deprovisioning
            logger.warning(
                "Failed to remove browser-upload CORS rule",
                extra={"connector_id": connector_id, "bucket": bucket_name, "error": str(e)},
            )

    # =========================================================================
    # Deprovision
    # =========================================================================

    def deprovision_connector(
        self, connector_id: str, resources: dict[str, str], *, keep_worker: bool = False
    ) -> list[tuple[str, str]]:
        """Delete the connector's runtime resources; answer the ones that are still there.

        Each step is best-effort (a teardown never stops half-way), and a resource it
        could not delete is answered as ``(resource_type, physical_id)`` — the runtime
        registry's own key — so the caller keeps that resource's registry row and the
        uninstall sweeper still finds it. A resource already gone counts as deleted.

        The worker's log group is deleted too: Lambda creates it on the first invocation
        and never deletes it with the function, so a deleted connector would otherwise
        leave it behind with no registry row pointing at it.

        ``keep_worker`` leaves the worker function, its log group and its role: a
        webhook-mode connector's asynchronous deactivation still needs the worker (it
        alone holds the store credentials) and deletes them itself when it is done
        (:meth:`delete_worker`, "Connector delete").
        """
        retained: list[tuple[str, str]] = []
        rule_name = resources.get("eventBridgeRuleName")
        short_id = connector_id[:8]

        # A poll connector's tick schedule goes first, so nothing invokes the worker
        # while it is being deleted.
        tick_schedule = resources.get("tickScheduleName")
        if tick_schedule and not self._delete_schedule(tick_schedule):
            retained.append(("scheduler_schedule", tick_schedule))

        # Remove Lambda event source mappings — the ingestion queue → Worker mapping and
        # the Tier-1 DLQ → escalator mapping. Both must go before their queues are
        # deleted, or the mapping is left pointing at a queue that no longer exists.
        for esm_key in ("eventSourceMappingUUID", "dlqEscalatorMappingUUID"):
            esm_uuid = resources.get(esm_key)
            if not esm_uuid:
                continue
            try:
                self.lambda_client.delete_event_source_mapping(UUID=esm_uuid)
            except Exception as e:
                if not _gone(e):
                    logger.warning(
                        f"Failed to delete event source mapping {esm_key}",
                        extra={"error": str(e)},
                    )
                    retained.append(("event_source_mapping", esm_uuid))

        # A declared worker function's mappings, functions and queues, in that order.
        retained.extend(self._delete_worker_functions(resources))

        # A landing connector's ingest function (its mapping is gone above). The control
        # function below is the connector's worker; this one is not, so it goes always.
        ingest_fn = resources.get("ingestFunctionName")
        if ingest_fn:
            try:
                self.lambda_client.delete_function(FunctionName=ingest_fn)
            except Exception as e:
                if not _gone(e):
                    logger.warning("Failed to delete ingest function", extra={"error": str(e)})
                    retained.append(("lambda", ingest_fn))
            if not self._delete_log_group(f"/aws/lambda/{ingest_fn}"):
                retained.append(("log_group", f"/aws/lambda/{ingest_fn}"))

        # A landing connector's hooks queue, key and endpoint, unless the worker's
        # deactivation (``keep_worker``) deletes them itself.
        if not keep_worker:
            retained.extend(self._delete_endpoint_resources(resources))

        # Delete per-connector Lambda function, then its log group (the writer first).
        fn_name = None if keep_worker else resources.get("lambdaFunctionName")
        if fn_name:
            try:
                self.lambda_client.delete_function(FunctionName=fn_name)
                logger.info("Per-connector Lambda deleted", extra={"function_name": fn_name})
            except Exception as e:
                if not _gone(e):
                    logger.warning("Failed to delete Lambda function", extra={"error": str(e)})
                    retained.append(("lambda", fn_name))
            log_group = f"/aws/lambda/{fn_name}"
            if not self._delete_log_group(log_group):
                retained.append(("log_group", log_group))

        # Remove EventsV2 subscribers before the queues they deliver to.
        subscriber_arns = [
            a for a in (resources.get("eventBridgeSubscriberArns") or "").split(",") if a
        ]
        if subscriber_arns:
            routes = self._connector_routes(required=True)
            for arn in subscriber_arns:
                try:
                    routes.delete(arn)
                except Exception as e:  # noqa: BLE001 — registered for the sweeper
                    if not _gone(e):
                        logger.warning(
                            "Failed to delete subscriber", extra={"arn": arn, "error": str(e)}
                        )
                        retained.append(("eventsv2_subscriber", arn))

        # Remove EventBridge targets and rule
        if rule_name:
            try:
                # Remove both target ids: the ingestion queue and (when the
                # arrival-side nudge was provisioned) the queue-stats trigger.
                # remove_targets tolerates unknown ids via FailedEntries, so
                # connectors provisioned before the stats target existed tear
                # down cleanly too.
                self.events.remove_targets(
                    Rule=rule_name,
                    Ids=[f"connector-{short_id}", f"connector-{short_id}-stats"],
                )
                self.events.delete_rule(Name=rule_name)
            except Exception as e:
                if not _gone(e):
                    logger.warning("Failed to delete EventBridge rule", extra={"error": str(e)})
                    retained.append(("eventbridge_rule", rule_name))

        # Delete SQS queues (ingestion + Tier-1 DLQ; there is no Tier-2).
        # ``dlqTier2Url`` is still tolerated for deprovisioning legacy connectors.
        for key in ("sqsQueueUrl", "dlqTier1Url", "dlqTier2Url"):
            url = resources.get(key)
            if url:
                try:
                    self.sqs.delete_queue(QueueUrl=url)
                except Exception as e:
                    if not _gone(e):
                        logger.warning(f"Failed to delete queue {key}", extra={"error": str(e)})
                        retained.append(("sqs_queue", url.rsplit("/", 1)[-1]))

        # Remove CloudWatch error alarm
        if not self.remove_error_alarm(connector_id):
            retained.append(("cloudwatch_alarm", self._names.error_alarm(connector_id)))

        bucket_name = resources.get("bucketName")
        if bucket_name:
            # Nothing may keep moving objects after the connector is gone.
            self.remove_tier_lifecycle_rules(connector_id, bucket_name)
            # Remove ONLY our CORS rule; anything the customer had is preserved.
            # Keyed on our rule id, so this is safe to attempt unconditionally
            # (a read_only connector simply has no rule to remove).
            self.remove_upload_cors(connector_id, bucket_name)

        # Delete per-connector IAM role
        if not keep_worker and not self._delete_connector_role(connector_id):
            retained.append(("iam_role", self._names.role(connector_id)))

        # The landing bucket. A bucket this run made and has not filled (a failed create)
        # is deleted, and only while it is empty: S3 refuses otherwise. A connector's
        # delete names it as ``landingBucketName`` and it is KEPT: its copies are the
        # customer's assets' bytes (design 4.12), so it is answered as a retained resource.
        created_bucket = resources.get("landingBucketCreated")
        if created_bucket and not self._delete_empty_bucket(created_bucket):
            retained.append((LANDING_BUCKET_RESOURCE_TYPE, created_bucket))
        kept_bucket = resources.get("landingBucketName")
        if kept_bucket and kept_bucket != created_bucket:
            retained.append((LANDING_BUCKET_RESOURCE_TYPE, kept_bucket))

        logger.info(
            "Connector infrastructure deprovisioned",
            extra={"connector_id": connector_id, "retained": [r[1] for r in retained]},
        )
        return retained

    def _delete_empty_bucket(self, bucket_name: str) -> bool:
        """Delete a bucket if it is empty. True when it is gone; False when it is not."""
        try:
            self.s3.delete_bucket(Bucket=bucket_name)
            logger.info("Landing bucket deleted", extra={"bucket": bucket_name})
        except Exception as e:  # noqa: BLE001 — best-effort, like every teardown step
            if error_code(e) == "NoSuchBucket":
                return True
            logger.warning(
                "Landing bucket not deleted", extra={"bucket": bucket_name, "error": str(e)}
            )
            return False
        return True

    def _revoke_endpoint(self, tenant_id: str, endpoint_id: str) -> None:
        """Revoke a connector's public endpoint (an endpoint already gone counts as revoked)."""
        revoker = self.endpoint_revoker
        if revoker is None:
            from webhook_endpoints import delete_endpoint  # noqa: PLC0415

            revoker = delete_endpoint
        revoker(tenant_id, endpoint_id)

    def _delete_endpoint_resources(self, resources: dict[str, str]) -> list[tuple[str, str]]:
        """A connector's hooks mapping, public endpoint, queues and key secret, in that order.

        The mapping first, so nothing reads a queue as it goes; the endpoint before the
        queue it feeds. Each is best-effort and answers what it could not delete.
        """
        retained: list[tuple[str, str]] = []
        mapping = resources.get("hooksMappingUUID")
        if mapping and not self.delete_hooks_mapping(mapping):
            retained.append(("event_source_mapping", mapping))
        endpoint_id = resources.get("webhookEndpointId")
        tenant_id = resources.get("tenantId")
        if endpoint_id and tenant_id:
            try:
                self._revoke_endpoint(tenant_id, endpoint_id)
            except Exception as e:  # noqa: BLE001 — the webhooks table goes with the stack
                logger.warning("Connector endpoint not revoked", extra={"error": type(e).__name__})
        for key in ("hooksQueueUrl", "hooksDlqUrl"):
            url = resources.get(key)
            if url and not self.delete_hooks_queue(url):
                retained.append(("sqs_queue", url.rsplit("/", 1)[-1]))
        secret = resources.get("webhookKeySecretArn")
        if secret and not self.delete_webhook_key_secret(secret):
            retained.append(("secret", secret))
        return retained

    def _delete_worker_functions(self, resources: dict[str, str]) -> list[tuple[str, str]]:
        """Delete declared worker functions' mappings, functions, log groups and queues."""
        retained: list[tuple[str, str]] = []
        for esm_uuid in _listed(resources.get("workerFunctionMappingUUIDs")):
            try:
                self.lambda_client.delete_event_source_mapping(UUID=esm_uuid)
            except Exception as e:
                if not _gone(e):
                    logger.warning(
                        "Failed to delete a worker function mapping", extra={"error": str(e)}
                    )
                    retained.append(("event_source_mapping", esm_uuid))
        for name in _listed(resources.get("workerFunctionNames")):
            try:
                self.lambda_client.delete_function(FunctionName=name)
            except Exception as e:
                if not _gone(e):
                    logger.warning("Failed to delete a worker function", extra={"error": str(e)})
                    retained.append(("lambda", name))
            if not self._delete_log_group(f"/aws/lambda/{name}"):
                retained.append(("log_group", f"/aws/lambda/{name}"))
        for url in _listed(resources.get("workerFunctionQueueUrls")):
            try:
                self.sqs.delete_queue(QueueUrl=url)
            except Exception as e:
                if not _gone(e):
                    logger.warning(
                        "Failed to delete a worker function queue", extra={"error": str(e)}
                    )
                    retained.append(("sqs_queue", url.rsplit("/", 1)[-1]))
        return retained

    def _note_retained(self, exc: BaseException, retained: list[tuple[str, str]]) -> None:
        """Carry what a rollback could not delete on the provisioning failure it re-raises.

        The caller registers those (:data:`RETAINED_ATTRIBUTE`) so the uninstall sweeper
        still deletes them; a rollback that left something behind must not leave it
        unrecorded too. Not for a satellite: its resources live in another account the
        sweeper cannot reach.
        """
        if retained and not self._is_satellite:
            setattr(exc, RETAINED_ATTRIBUTE, list(retained))

    def _delete_log_group(self, name: str) -> bool:
        """Delete a log group. True when it is gone (or never existed)."""
        try:
            self.logs.delete_log_group(logGroupName=name)
            logger.info("Log group deleted", extra={"log_group": name})
        except Exception as e:  # noqa: BLE001 — best-effort, like every teardown step
            if not _gone(e):
                logger.warning(
                    "Failed to delete log group", extra={"log_group": name, "error": str(e)}
                )
                return False
        return True

    # =========================================================================
    # Poll connectors (a scheduled worker: no queue or rule)
    # =========================================================================

    def _delete_schedule(self, schedule_name: str) -> bool:
        """Delete a schedule. True when it is gone (or never existed)."""
        try:
            self.scheduler.delete_schedule(Name=schedule_name, GroupName="default")
            logger.info("Schedule deleted", extra={"schedule": schedule_name})
        except Exception as e:  # noqa: BLE001 — best-effort, like every teardown step
            if _error_code(e) == "ResourceNotFoundException":
                return True
            logger.warning(
                "Failed to delete schedule", extra={"schedule": schedule_name, "error": str(e)}
            )
            return False
        return True

    def update_connector_filter(
        self,
        rule_name: str,
        bucket_name: str,
        prefix: str | None = None,
        subscriber_arns: str = "",
        part_ingest: bool = False,
    ) -> None:
        """Re-filter the connector's routes for a new prefix (rule or subscribers)."""
        event_pattern = self._build_event_pattern(bucket_name, prefix, part_ingest=part_ingest)
        arns = [a for a in subscriber_arns.split(",") if a]
        if arns:
            routes = self._connector_routes(required=True)
            for arn in arns:
                routes.update_filter(arn, event_pattern)
            logger.info("EventsV2 subscribers updated", extra={"subscribers": arns})
        if rule_name:
            self.events.put_rule(Name=rule_name, EventPattern=event_pattern, State="ENABLED")
            logger.info("EventBridge rule updated", extra={"rule_name": rule_name})

    def _connector_routes(self, *, required: bool = False) -> Any:
        """EventsV2 routes for same-account connectors, or ``None`` (classic).

        ``required``: a resource names subscribers, so a client is needed even when
        the current environment would not create new ones.
        """
        if self._routes is not None:
            return self._routes
        from infra.connector_routes import ConnectorRouteConfig, ConnectorRoutes  # noqa: PLC0415

        config = ConnectorRouteConfig.from_env()
        if self._is_satellite or not (config.enabled or required):
            return None
        # The V2 bus ingests S3 events of its own Region only (its aws.s3 event
        # source). A connector in another Region keeps a classic rule on that
        # Region's default bus, or its subscriber would never receive an event.
        if not required and config.event_bus_arn.split(":")[3:4] != [self._region]:
            return None
        self._routes = ConnectorRoutes(config)
        return self._routes

    def _reachable_stats_queue_arn(self, stats_queue_arn: str, connector_id: str) -> str:
        """The queue-stats trigger ARN if this connector's rule can target it, else ``""``.

        The trigger queue lives in the hub's account and Region. EventBridge only
        delivers to an SQS queue in another account with a target RoleArn, and never
        to one in another Region, so on a satellite (or another-Region) connector the
        nudge target made PutTargets fail and the whole connector rolled back
        ("RoleArn is required for target ..."). Such connectors go without the
        arrival-side nudge, as their DLQ already goes without the hub escalator.
        """
        if not stats_queue_arn:
            return ""
        parts = stats_queue_arn.split(":")
        if len(parts) >= 6 and parts[3] == self._region and parts[4] == self.account_id:
            return stats_queue_arn
        logger.info(
            "Queue-stats trigger is in another account or Region; skipping the arrival nudge",
            extra={
                "connector_id": connector_id,
                "stats_queue_arn": stats_queue_arn,
                "region": self._region,
                "account_id": self.account_id,
            },
        )
        return ""

    @staticmethod
    def _route_targets(
        rule_name: str,
        queue_arn: str,
        stats_queue_arn: str,
        tenant_id: str,
        connector_id: str,
    ) -> list[tuple[str, str, dict[str, Any]]]:
        """(subscriber name, target ARN, transformer) for each route of a connector."""
        from infra.connector_routes import envelope_transformer, stats_transformer  # noqa: PLC0415

        out = [(rule_name, queue_arn, envelope_transformer())]
        if stats_queue_arn:
            out.append(
                (f"{rule_name}-stats", stats_queue_arn, stats_transformer(tenant_id, connector_id))
            )
        return out

    def _poll_role_policy_document(
        self,
        connector_id: str,
        *,
        tenant_id: str,
        state_pk: str,
        connectors_table: str,
        function_name: str,
        integration_ids: list[str],
        execute_api_arns: list[str],
        integrations_cmk_arn: str = "",
        delete_rows: bool = False,
        owns_state: bool = False,
        hooks_queue_arn: str = "",
        webhook_key_secret_name: str = "",
        event_bus_name: str = "",
        published_detail_types: tuple[str, ...] | list[str] = (),
        function_queue_arns: Sequence[str] = (),
    ) -> str:
        """The inline policy of a ``poll`` connector's worker role, as a JSON document.

        Its own connectors-table partition, the secrets of the integrations its settings
        name, the platform routes it calls and its own function, plus what webhook mode
        and publishing its own events add. One builder for provisioning and
        :meth:`refresh_poll_role_policy`; the statements come from
        :data:`domain.role_policies.POLL_WORKER_RULES`.
        """
        grants = PollWorkerGrants(
            tenant_id=tenant_id,
            state_pk=state_pk,
            connectors_table=connectors_table,
            function_name=function_name,
            integration_ids=tuple(integration_ids),
            execute_api_arns=tuple(execute_api_arns),
            integrations_cmk_arn=integrations_cmk_arn,
            delete_rows=delete_rows,
            owns_state=owns_state,
            hooks_queue_arn=hooks_queue_arn,
            webhook_key_secret_name=webhook_key_secret_name,
            event_bus_name=event_bus_name,
            published_detail_types=tuple(published_detail_types),
            function_queue_arns=tuple(function_queue_arns),
        )
        return _with_runtime_network(
            policy_document(self._policy_scope(connector_id), grants, POLL_WORKER_RULES)
        )

    def _create_poll_role(
        self, connector_id: str, tenant_id: str, policy: str, connector_type: str
    ) -> str:
        """The worker's scoped role, tagged like every connector-worker role.

        ``ConnectorId``, ``TenantId``, ``ManagedBy`` and the deployment's prefix and
        environment are what bind its signed identity to this tenant's
        ``connector-worker`` (with ``ConnectorId`` forwarded as the calling connector).
        A role left by an earlier attempt is converged: tags re-applied, policy rewritten.
        """
        role_name = self._names.role(connector_id)
        assume = json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"Service": "lambda.amazonaws.com"},
                        "Action": "sts:AssumeRole",
                    }
                ],
            }
        )
        tags = merge_custom_tags(
            {
                "ConnectorId": connector_id,
                "TenantId": tenant_id,
                "ManagedBy": "medialake-connector-service",
                "media_lake_resource_prefix": self._names.resource_prefix,
                "media_lake_env": self._names.environment,
                # Forwarded as callerConnectorType.
                **({"ConnectorType": connector_type} if connector_type else {}),
            }
        )
        # The same stack-owned boundary and service-caller tag every per-connector role
        # carries (runtime-role-boundaries and service-caller-proof specs): the API may
        # create a connector role only with the boundary, and the authorizer accepts
        # connector-worker only from a role tagged for it.
        boundary = self._role_boundary_arn()
        tags = {**tags, **CONNECTOR_SERVICE_CALLER_TAG}
        created = False
        try:
            role_arn = self.iam.create_role(
                RoleName=role_name,
                AssumeRolePolicyDocument=assume,
                Description=f"Execution role for connector {connector_id}",
                Tags=[{"Key": k, "Value": v} for k, v in tags.items()],
                **({"PermissionsBoundary": boundary} if boundary else {}),
            )["Role"]["Arn"]
            created = True
        except self.iam.exceptions.EntityAlreadyExistsException:
            self._ensure_role_boundary(role_name, boundary)
            self._converge_identity_tags(role_name, connector_id, tenant_id, connector_type)
            role_arn = self.iam.get_role(RoleName=role_name)["Role"]["Arn"]
        self.iam.put_role_policy(
            RoleName=role_name, PolicyName=self._names.policy(connector_id), PolicyDocument=policy
        )
        if created:
            logger.info("Waiting for IAM role propagation", extra={"role_name": role_name})
            time.sleep(10)
        return role_arn

    def refresh_poll_role_policy(
        self, connector_id: str, *, tenant_id: str, connector_type: str = "", **policy_inputs: Any
    ) -> None:
        """Re-apply the current policy (and identity tags) to a poll connector's role."""
        role_name = self._names.role(connector_id)
        # Boundary first: IAM refuses the policy write on a role without it.
        self._ensure_role_boundary(role_name, self._role_boundary_arn())
        self.iam.put_role_policy(
            RoleName=role_name,
            PolicyName=self._names.policy(connector_id),
            PolicyDocument=self._poll_role_policy_document(
                connector_id,
                tenant_id=tenant_id,
                function_name=self._names.poll_lambda(connector_id),
                **policy_inputs,
            ),
        )
        self._converge_identity_tags(role_name, connector_id, tenant_id, connector_type)

    def provision_poll_connector(
        self,
        *,
        connector_id: str,
        tenant_id: str,
        state_pk: str,
        connectors_table: str,
        platform_api_base_url: str,
        connector_config: dict[str, Any],
        integration_ids: list[str],
        execute_api_arns: list[str],
        version_s3_bucket: str,
        version_s3_key: str,
        deployed_version: str,
        lambda_layers: list[str],
        tick_role_arn: str,
        lambda_settings: dict[str, Any] | None = None,
        required_environment: list[str] | None = None,
        integrations_cmk_arn: str = "",
        delete_rows: bool = False,
        owns_state: bool = False,
        hooks_queue_arn: str = "",
        webhook_key_secret_name: str = "",
        connector_type: str = "",
        event_bus_name: str = "",
        published_detail_types: tuple[str, ...] | list[str] = (),
        functions: Sequence[WorkerFunction] = (),
    ) -> dict[str, Any]:
        """A ``poll`` connector: one worker Lambda on its own scoped role, ticked by Scheduler.

        The worker is created from the version artifact; Scheduler invokes it every
        ``pollIntervalMinutes`` (:mod:`domain.poll_interval`; one minute when the type
        does not declare it), with
        ``{"action": "tick", "intervalSeconds": n}`` through
        ``tick_role_arn``. Its
        asynchronous invocations (the tick's own fan-out) are never retried and expire
        after two minutes — the next tick is the retry. There is no queue, event rule,
        event-source mapping, bucket notification or CORS.

        ``lambda_settings`` is the template's ``lambda`` block (runtime, architecture,
        memory_mb, timeout_seconds, reserved_concurrency). ``required_environment`` is
        the template's ``environment.required``: a variable the platform does not
        provide is refused before anything is built.

        A failure part-way tears down everything created so far and re-raises.
        """
        if not (version_s3_bucket and version_s3_key):
            raise ValueError("A published connector version artifact is required")
        if not tick_role_arn:
            raise ValueError(
                "This deployment has no connector tick role (CONNECTOR_TICK_ROLE_ARN), "
                "so nothing could invoke a poll connector's worker"
            )
        if self._is_satellite:
            raise ValueError("Poll connectors run in the primary account only")
        spec = PollWorkerSpec(
            connector_id=connector_id,
            tenant_id=tenant_id,
            state_pk=state_pk,
            connectors_table=connectors_table,
            platform_api_base_url=platform_api_base_url,
            connector_config=connector_config,
            integration_ids=integration_ids,
            execute_api_arns=execute_api_arns,
            version_s3_bucket=version_s3_bucket,
            version_s3_key=version_s3_key,
            deployed_version=deployed_version,
            lambda_layers=lambda_layers,
            tick_role_arn=tick_role_arn,
            lambda_settings=lambda_settings,
            required_environment=required_environment,
            integrations_cmk_arn=integrations_cmk_arn,
            delete_rows=delete_rows,
            owns_state=owns_state,
            hooks_queue_arn=hooks_queue_arn,
            webhook_key_secret_name=webhook_key_secret_name,
            connector_type=connector_type,
            event_bus_name=event_bus_name,
            published_detail_types=published_detail_types,
            functions=tuple(functions),
        )
        variables = poll_worker_environment(spec, self)
        # Each declared function's queue URL, so the size check below counts them; the
        # queue step writes the URL SQS answers.
        variables.update(function_queue_variables(self, connector_id, spec.functions))
        missing = [
            name for name in (required_environment or []) if not str(variables.get(name) or "")
        ]
        if missing:
            raise ValueError(
                f"The worker requires environment the platform does not provide: {missing}"
            )
        # Before anything is created: there is nothing to roll back yet.
        check_environment(variables)

        run = PlanRun(provisioner=self, spec=spec, values={"environment": variables})
        run_plan(
            run, POLL_PLAN, failure_message="Poll connector provisioning failed — rolling back"
        )
        logger.info("Poll connector provisioned", extra={"connector_id": connector_id})
        return run.result

    def _landing_role_policy_document(self, connector_id: str, grants: LandingWorkerGrants) -> str:
        """The inline policy of a landing connector's one role, as a JSON document.

        With a private API every function of the connector joins the VPC, and they all run
        as this one role, so it gains the network-interface rights like the other shapes.
        """
        return _with_runtime_network(
            landing_policy_document(self._policy_scope(connector_id), grants)
        )

    def refresh_landing_role_policy(
        self, connector_id: str, *, tenant_id: str, connector_type: str, grants: LandingWorkerGrants
    ) -> None:
        """Re-apply the current policy (and identity tags) to a landing connector's role."""
        role_name = self._names.role(connector_id)
        # Boundary first: IAM refuses the policy write on a role without it.
        self._ensure_role_boundary(role_name, self._role_boundary_arn())
        self.iam.put_role_policy(
            RoleName=role_name,
            PolicyName=self._names.policy(connector_id),
            PolicyDocument=self._landing_role_policy_document(connector_id, grants),
        )
        self._converge_identity_tags(role_name, connector_id, tenant_id, connector_type)

    def provision_landing_connector(self, spec: LandingWorkerSpec) -> dict[str, Any]:
        """A landing connector: its bucket, an ingest function, a control function, one role.

        The plan is :data:`infra.landing_plan.LANDING_PLAN` (design 4.3). The control
        function's environment gains ``LANDING_BUCKET``, and so does every declared
        function's (they copy it). A failure part-way tears down everything made so far,
        the landing bucket included when this run made it and it is empty, and re-raises.
        """
        queue, poll = spec.queue, spec.poll
        if not (queue.version_s3_bucket and queue.version_s3_key):
            raise ValueError("A published ingest package artifact is required")
        if not (poll.version_s3_bucket and poll.version_s3_key):
            raise ValueError("A published worker version artifact is required")
        if not poll.tick_role_arn:
            raise ValueError(
                "This deployment has no connector tick role (CONNECTOR_TICK_ROLE_ARN), "
                "so nothing could invoke the connector's worker"
            )
        if self._is_satellite:
            raise ValueError("Landing connectors run in the primary account only")
        variables = poll_worker_environment(poll, self)
        variables.update(function_queue_variables(self, spec.connector_id, poll.functions))
        variables["LANDING_BUCKET"] = spec.bucket_name
        missing = [
            name for name in (poll.required_environment or []) if not str(variables.get(name) or "")
        ]
        if missing:
            raise ValueError(
                f"The worker requires environment the platform does not provide: {missing}"
            )
        # Before anything is created: there is nothing to roll back yet.
        check_environment(variables)
        # ``tenantId`` rides along so a rollback can revoke the endpoint it made.
        run = PlanRun(
            provisioner=self,
            spec=spec,
            created={"tenantId": spec.tenant_id},
            values={"environment": variables},
        )
        run_plan(
            run,
            landing_plan(endpoint=spec.endpoint is not None),
            failure_message="Landing connector provisioning failed — rolling back",
        )
        logger.info("Landing connector provisioned", extra={"connector_id": spec.connector_id})
        return run.result

    def set_tick_interval(self, schedule_name: str, *, minutes: int) -> bool:
        """Tick a poll connector every ``minutes``. False when there is no schedule.

        Rewrites the schedule's expression and the tick's payload (which carries the
        interval to the worker), keeping everything else — its state included, so a
        paused connector stays paused.
        """
        try:
            current = self.scheduler.get_schedule(Name=schedule_name, GroupName="default")
        except Exception as e:
            if _error_code(e) == "ResourceNotFoundException":
                return False
            raise
        expression = tick_schedule_expression(minutes)
        target = {**current["Target"], "Input": tick_input(minutes)}
        if current.get("ScheduleExpression") == expression and current["Target"] == target:
            return True
        update = {
            key: current[key]
            for key in (
                "FlexibleTimeWindow",
                "Description",
                "State",
                "ScheduleExpressionTimezone",
                "StartDate",
                "EndDate",
                "KmsKeyArn",
                "ActionAfterCompletion",
            )
            if current.get(key) is not None
        }
        self.scheduler.update_schedule(
            Name=schedule_name,
            GroupName="default",
            ScheduleExpression=expression,
            Target=target,
            **update,
        )
        logger.info(
            "Tick interval set", extra={"schedule": schedule_name, "expression": expression}
        )
        return True

    def set_tick_schedule_enabled(self, schedule_name: str, *, enabled: bool) -> bool:
        """Pause or resume a poll connector's tick. False when there is no schedule.

        ``UpdateSchedule`` replaces the whole schedule, so the current definition is
        read and written back with only its state changed.
        """
        try:
            current = self.scheduler.get_schedule(Name=schedule_name, GroupName="default")
        except Exception as e:
            if _error_code(e) == "ResourceNotFoundException":
                return False
            raise
        state = "ENABLED" if enabled else "DISABLED"
        if current.get("State") == state:
            return True
        update = {
            key: current[key]
            for key in (
                "ScheduleExpression",
                "FlexibleTimeWindow",
                "Target",
                "Description",
                "ScheduleExpressionTimezone",
                "StartDate",
                "EndDate",
                "KmsKeyArn",
                "ActionAfterCompletion",
            )
            if current.get(key) is not None
        }
        self.scheduler.update_schedule(
            Name=schedule_name, GroupName="default", State=state, **update
        )
        logger.info("Tick schedule state set", extra={"schedule": schedule_name, "state": state})
        return True

    # =========================================================================
    # Webhook mode: hooks queues, key secret, hooks event-source mapping
    # =========================================================================

    def _create_fifo_queue(
        self,
        name: str,
        attributes: dict[str, str],
        tags: dict[str, str],
        *,
        remaining_ms: Any = None,
        sleep: Any = time.sleep,
    ) -> dict[str, str]:
        """Create one hooks FIFO queue; ``{"url", "arn"}``.

        A name deleted under a minute ago is refused by SQS (``QueueDeletedRecently``):
        waited out once, 65 s, and only when at least 240 s of the invocation remain
        (``remaining_ms``), else :class:`WebhookStepFailed` ``QUEUE_RECENTLY_DELETED``
        at once. A second refusal is the same failure.
        """
        for attempt in range(2):
            try:
                url = self.sqs.create_queue(QueueName=name, Attributes=attributes, tags=tags)[
                    "QueueUrl"
                ]
                break
            except Exception as e:
                if _error_code(e) not in _QUEUE_DELETED_RECENTLY:
                    raise
                left = remaining_ms() if callable(remaining_ms) else None
                if attempt or (left is not None and left < QUEUE_REUSE_MIN_REMAINING_MS):
                    raise hooks.WebhookStepFailed(
                        hooks.QUEUE_RECENTLY_DELETED,
                        f"{name} was deleted less than a minute ago",
                    ) from e
                logger.info(
                    "queue_recently_deleted_retry",
                    extra={"queue_name": name, "wait_seconds": QUEUE_REUSE_WAIT_SECONDS},
                )
                sleep(QUEUE_REUSE_WAIT_SECONDS)
        arn = self.sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])[
            "Attributes"
        ]["QueueArn"]
        return {"url": url, "arn": arn}

    def create_hooks_dlq(
        self,
        connector_id: str,
        tenant_id: str,
        *,
        remaining_ms: Any = None,
        sleep: Any = time.sleep,
    ) -> dict[str, str]:
        """The hooks queue's FIFO dead-letter queue (14 days, SSE-SQS, DLQ view tags)."""
        return self._create_fifo_queue(
            self._names.hooks_dlq(connector_id),
            {
                "FifoQueue": "true",
                "ContentBasedDeduplication": "false",
                "MessageRetentionPeriod": str(hooks.HOOKS_DLQ_RETENTION_SECONDS),
                "SqsManagedSseEnabled": "true",
            },
            queue_tags.dlq_tags(
                domain="connectors",
                replay_target=self._names.hooks_queue(connector_id),
                extra=merge_custom_tags({"ConnectorId": connector_id, "TenantId": tenant_id}),
            ),
            remaining_ms=remaining_ms,
            sleep=sleep,
        )

    def create_hooks_queue(
        self,
        connector_id: str,
        tenant_id: str,
        *,
        dlq_arn: str,
        timeout_seconds: Any,
        remaining_ms: Any = None,
        sleep: Any = time.sleep,
    ) -> dict[str, str]:
        """The hooks FIFO queue the ingress sends to.

        No content-based deduplication (the ingress sets the id), SSE-SQS, one day's
        retention, ``VisibilityTimeout = max(120, 6 × worker timeout)``, five receives
        before the DLQ.
        """
        return self._create_fifo_queue(
            self._names.hooks_queue(connector_id),
            {
                "FifoQueue": "true",
                "ContentBasedDeduplication": "false",
                "MessageRetentionPeriod": str(hooks.HOOKS_QUEUE_RETENTION_SECONDS),
                "SqsManagedSseEnabled": "true",
                "VisibilityTimeout": str(hooks.visibility_timeout_seconds(timeout_seconds)),
                "RedrivePolicy": json.dumps(
                    {
                        "deadLetterTargetArn": dlq_arn,
                        "maxReceiveCount": hooks.HOOKS_MAX_RECEIVE_COUNT,
                    }
                ),
            },
            queue_tags.main_queue_tags(
                domain="connectors",
                extra=merge_custom_tags({"ConnectorId": connector_id, "TenantId": tenant_id}),
            ),
            remaining_ms=remaining_ms,
            sleep=sleep,
        )

    def set_hooks_visibility_timeout(self, queue_url: str, timeout_seconds: Any) -> int:
        """Re-apply ``max(120, 6 × worker timeout)`` to the hooks queue; the value set."""
        seconds = hooks.visibility_timeout_seconds(timeout_seconds)
        self.sqs.set_queue_attributes(
            QueueUrl=queue_url, Attributes={"VisibilityTimeout": str(seconds)}
        )
        return seconds

    def worker_timeout_seconds(self, function_name: str) -> int:
        """The worker function's configured timeout (what the visibility follows)."""
        configuration = self.lambda_client.get_function_configuration(FunctionName=function_name)
        return int(configuration.get("Timeout") or hooks.DEFAULT_WORKER_TIMEOUT_SECONDS)

    def _key_secret_tags_match(self, name: str, tenant_id: str, connector_id: str) -> bool:
        described = self.secretsmanager.describe_secret(SecretId=name)
        tags = {t.get("Key"): t.get("Value") for t in described.get("Tags") or []}
        return tags.get("tenant_id") == tenant_id and tags.get("connector_id") == connector_id

    def create_webhook_key_secret(
        self,
        *,
        tenant_id: str,
        connector_id: str,
        ingress_role_name: str,
        sleep: Any = time.sleep,
    ) -> str:
        """Create the connector's webhook key secret with its resource policy; its ARN.

        A new 64-character key (``GetRandomPassword``) stored as ``{"value": key}``,
        tagged with the tenant and connector, then the resource policy that leaves
        reading the key to the worker role and the ingress role and writing it to the
        worker role (:func:`domain.webhook_lifecycle.key_secret_policy`). The key is
        never logged and never read back.

        The name is the connector's stable one, so it may still be taken (step 3): a name scheduled for deletion is retried with backoff, after restoring
        and force-deleting a leftover that was deleted without forcing; a live secret of
        the name is force-deleted and retried only when its ``tenant_id`` and
        ``connector_id`` tags are this connector's. A leftover is never reused. A name
        still taken fails with ``WEBHOOK_KEY_NAME_IN_USE``. A policy that cannot be
        attached deletes the new secret (forced) and re-raises.
        """
        name = self._names.webhook_key_secret(tenant_id, connector_id)
        key = self.secretsmanager.get_random_password(PasswordLength=64, ExcludePunctuation=True)[
            "RandomPassword"
        ]
        tags = merge_custom_tags(
            {
                "tenant_id": tenant_id,
                "connector_id": connector_id,
                "media_lake_service": "connectors",
            }
        )
        restored = False
        arn = ""
        for attempt in range(len(SECRET_NAME_BACKOFF_SECONDS) + 1):
            try:
                arn = self.secretsmanager.create_secret(
                    Name=name,
                    Description=f"Webhook key of connector {connector_id}",
                    SecretString=json.dumps({"value": key}),
                    Tags=[{"Key": k, "Value": v} for k, v in tags.items()],
                )["ARN"]
                break
            except Exception as e:
                code = _error_code(e)
                if code == "ResourceExistsException":
                    if not self._key_secret_tags_match(name, tenant_id, connector_id):
                        raise hooks.WebhookStepFailed(
                            hooks.WEBHOOK_KEY_NAME_IN_USE,
                            f"{name} exists and is not this connector's",
                        ) from e
                    described = self.secretsmanager.describe_secret(SecretId=name)
                    logger.info(
                        "webhook_key_leftover_deleted", extra={"secret_arn": described.get("ARN")}
                    )
                    self.secretsmanager.delete_secret(
                        SecretId=name, ForceDeleteWithoutRecovery=True
                    )
                elif code == "InvalidRequestException":
                    if not restored:
                        restored = True
                        described = self._describe_or_none(name)
                        if described and described.get("DeletedDate"):
                            # Deleted without forcing: its name stays reserved for the
                            # recovery window. Restore it only to force-delete it.
                            self.secretsmanager.restore_secret(SecretId=name)
                            self.secretsmanager.delete_secret(
                                SecretId=name, ForceDeleteWithoutRecovery=True
                            )
                else:
                    raise
                if attempt == len(SECRET_NAME_BACKOFF_SECONDS):
                    raise hooks.WebhookStepFailed(
                        hooks.WEBHOOK_KEY_NAME_IN_USE, f"{name} is still taken"
                    ) from e
                sleep(SECRET_NAME_BACKOFF_SECONDS[attempt])
        del key
        policy = hooks.key_secret_policy(
            account_id=self.account_id,
            worker_role_name=self._names.role(connector_id),
            ingress_role_name=ingress_role_name,
        )
        try:
            self.secretsmanager.put_resource_policy(
                SecretId=arn, ResourcePolicy=policy, BlockPublicPolicy=True
            )
        except Exception:
            self.delete_webhook_key_secret(arn)
            raise
        logger.info("Webhook key secret created", extra={"secret_arn": arn})
        return arn

    def _describe_or_none(self, name: str) -> dict[str, Any] | None:
        try:
            return self.secretsmanager.describe_secret(SecretId=name)
        except Exception as e:
            if _error_code(e) == "ResourceNotFoundException":
                return None
            raise

    def delete_webhook_key_secret(self, secret_id: str) -> bool:
        """Force-delete the key secret (no recovery window, so the name is free again).
        True when it is gone."""
        try:
            self.secretsmanager.delete_secret(SecretId=secret_id, ForceDeleteWithoutRecovery=True)
        except Exception as e:  # noqa: BLE001 — best-effort, like every teardown step
            if not _gone(e):
                logger.warning(
                    "Failed to delete the webhook key secret",
                    extra={"secret_arn": secret_id, "error": str(e)},
                )
                return False
        return True

    def create_hooks_event_source_mapping(self, *, queue_arn: str, function_name: str) -> str:
        """The hooks queue → worker mapping, created **disabled**; its UUID (step 7). Deliveries wait in the queue until the commit enables it."""
        return self.lambda_client.create_event_source_mapping(
            EventSourceArn=queue_arn,
            FunctionName=function_name,
            BatchSize=hooks.HOOKS_BATCH_SIZE,
            Enabled=False,
            FunctionResponseTypes=["ReportBatchItemFailures"],
        )["UUID"]

    def set_hooks_mapping_enabled(self, mapping_uuid: str, *, enabled: bool) -> None:
        self.lambda_client.update_event_source_mapping(UUID=mapping_uuid, Enabled=enabled)

    def delete_hooks_mapping(self, mapping_uuid: str, *, sleep: Any = time.sleep) -> bool:
        """Disable, then delete, the hooks mapping. True when it is gone.

        The disable leaves the mapping ``Disabling`` for a few seconds, and Lambda refuses
        a delete meanwhile (``ResourceInUseException``), so the delete is retried until the
        mapping settles (:data:`HOOKS_MAPPING_DELETE_ATTEMPTS`)."""
        try:
            self.lambda_client.update_event_source_mapping(UUID=mapping_uuid, Enabled=False)
        except Exception as e:  # noqa: BLE001 — the delete below is what matters
            if _gone(e):
                return True
        for attempt in range(HOOKS_MAPPING_DELETE_ATTEMPTS):
            try:
                self.lambda_client.delete_event_source_mapping(UUID=mapping_uuid)
                return True
            except Exception as e:  # noqa: BLE001 — best-effort, like every teardown step
                if _gone(e):
                    return True
                if (
                    _error_code(e) == "ResourceInUseException"
                    and attempt + 1 < HOOKS_MAPPING_DELETE_ATTEMPTS
                ):
                    sleep(HOOKS_MAPPING_DELETE_DELAY_SECONDS)
                    continue
                logger.warning(
                    "Failed to delete the hooks event source mapping",
                    extra={"esm_uuid": mapping_uuid, "error": str(e)},
                )
                return False
        return False

    def delete_hooks_queue(self, queue_url: str) -> bool:
        """Delete a hooks queue. True when it is gone."""
        try:
            self.sqs.delete_queue(QueueUrl=queue_url)
        except Exception as e:  # noqa: BLE001 — best-effort, like every teardown step
            if not _gone(e):
                logger.warning(
                    "Failed to delete a hooks queue",
                    extra={"queue_url": queue_url, "error": str(e)},
                )
                return False
        return True

    def hooks_queue_url(self, connector_id: str) -> str:
        """The hooks queue's URL in this account and region (it may not exist)."""
        return (
            f"https://sqs.{self._region}.amazonaws.com/{self.account_id}/"
            f"{self._names.hooks_queue(connector_id)}"
        )

    def hooks_dlq_url(self, connector_id: str) -> str:
        return (
            f"https://sqs.{self._region}.amazonaws.com/{self.account_id}/"
            f"{self._names.hooks_dlq(connector_id)}"
        )

    def delete_worker(self, connector_id: str, function_name: str) -> list[tuple[str, str]]:
        """Delete a worker function, its log group and its role, last;
        answer what is still there as ``(resource_type, physical_id)``."""
        retained: list[tuple[str, str]] = []
        try:
            self.lambda_client.delete_function(FunctionName=function_name)
        except Exception as e:  # noqa: BLE001 — best-effort, like every teardown step
            if not _gone(e):
                logger.warning(
                    "Failed to delete the worker function",
                    extra={"function_name": function_name, "error": str(e)},
                )
                retained.append(("lambda", function_name))
        log_group = f"/aws/lambda/{function_name}"
        if not self._delete_log_group(log_group):
            retained.append(("log_group", log_group))
        if not self._delete_connector_role(connector_id):
            retained.append(("iam_role", self._names.role(connector_id)))
        return retained

    # =========================================================================
    # Scheduled Sync
    # =========================================================================

    def provision_scheduled_sync(
        self,
        connector_id: str,
        cron_expression: str,
        sync_lambda_arn: str,
        role_arn: str,
        *,
        tenant_id: str,
        bucket_name: str,
    ) -> str:
        """Create EventBridge Scheduler schedule for full sync.

        The input is what the sync engine requires to run (``tenantId`` and
        ``bucketName`` with the connector); a schedule without them fails every run.

        Returns:
            Schedule name.
        """
        schedule_name = self._names.scheduled_sync(connector_id)

        self.scheduler.create_schedule(
            Name=schedule_name,
            GroupName="default",
            ScheduleExpression=f"cron({cron_expression})",
            FlexibleTimeWindow={"Mode": "OFF"},
            Target={
                "Arn": sync_lambda_arn,
                "RoleArn": role_arn,
                "Input": json.dumps(
                    {
                        "connectorId": connector_id,
                        "tenantId": tenant_id,
                        "bucketName": bucket_name,
                        "type": "full",
                    }
                ),
            },
            State="ENABLED",
            Description=f"Scheduled full sync for connector {connector_id}",
        )
        logger.info("Scheduled sync provisioned", extra={"connector_id": connector_id})
        return schedule_name

    def remove_scheduled_sync(self, connector_id: str) -> None:
        """Delete the scheduled sync rule."""
        schedule_name = self._names.scheduled_sync(connector_id)
        try:
            self.scheduler.delete_schedule(Name=schedule_name, GroupName="default")
            logger.info("Scheduled sync removed", extra={"connector_id": connector_id})
        except Exception as e:
            logger.warning("Failed to remove scheduled sync", extra={"error": str(e)})

    # =========================================================================
    # Internal helpers
    # =========================================================================

    def _wait_for_lambda_active(
        self,
        function_name: str,
        max_attempts: int = 30,
        delay_seconds: int = 2,
    ) -> bool:
        """Poll until Lambda function state is Active.

        Returns True if Active, False if timed out or failed.
        """
        for attempt in range(max_attempts):
            try:
                resp = self.lambda_client.get_function(FunctionName=function_name)
                state = resp.get("Configuration", {}).get("State", "")
                if state == "Active":
                    return True
                if state == "Failed":
                    logger.error(
                        "Lambda entered Failed state",
                        extra={
                            "function_name": function_name,
                            "reason": resp.get("Configuration", {}).get("StateReason", ""),
                        },
                    )
                    return False
            except Exception as e:
                logger.warning(
                    "Error polling Lambda state",
                    extra={"function_name": function_name, "error": str(e)},
                )
            time.sleep(delay_seconds)
        logger.error(
            "Timed out waiting for Lambda Active state",
            extra={"function_name": function_name, "attempts": max_attempts},
        )
        return False

    def _is_cross_account_or_region(self, s3_bucket: str | None) -> bool:
        """Check if the provisioner is operating cross-account or cross-region.

        When true, S3 artifacts from the primary account can't be referenced
        directly — they must be downloaded and uploaded as ZipFile.
        """
        if self._is_satellite:
            return True
        # Same account but different region — Lambda can't read S3 cross-region
        primary_region = os.environ.get("AWS_REGION", "us-east-1")
        return self._region != primary_region

    #: S3's multipart-upload detail-types a first-part-intake connector's rule adds
    #: (one builder: :func:`domain.route_refilter.build_s3_event_pattern`).
    PART_INGEST_DETAIL_TYPES = route_refilter.PART_INGEST_DETAIL_TYPES

    @staticmethod
    def _build_event_pattern(
        bucket_name: str, prefix: str | None = None, *, part_ingest: bool = False
    ) -> str:
        """Build the EventBridge pattern for the S3 events a connector consumes."""
        return build_s3_event_pattern(bucket_name, prefix, part_ingest=part_ingest)

    def _enable_eventbridge_on_bucket(self, bucket_name: str) -> None:
        """Enable EventBridge notifications on an S3 bucket (idempotent)."""
        try:
            current = self.s3.get_bucket_notification_configuration(Bucket=bucket_name)
            # Remove ResponseMetadata before putting back
            current.pop("ResponseMetadata", None)
            if "EventBridgeConfiguration" in current:
                return  # Already enabled
            current["EventBridgeConfiguration"] = {}
            self.s3.put_bucket_notification_configuration(
                Bucket=bucket_name, NotificationConfiguration=current
            )
            logger.info("EventBridge enabled on bucket", extra={"bucket": bucket_name})
        except Exception as e:
            logger.error(
                "Failed to enable EventBridge on bucket",
                extra={"bucket": bucket_name, "error": str(e)},
            )
            raise RuntimeError(f"Failed to enable EventBridge on bucket {bucket_name}: {e}") from e

    # =========================================================================
    # Storage tiering lifecycle rules
    # =========================================================================

    def _lifecycle_rules(self, bucket_name: str) -> list[dict[str, Any]]:
        """The bucket's current lifecycle rules (``[]`` when it has none)."""
        try:
            resp = self.s3.get_bucket_lifecycle_configuration(Bucket=bucket_name)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "NoSuchLifecycleConfiguration":
                return []
            raise
        return list(resp.get("Rules") or [])

    def provision_tier_lifecycle_rules(
        self, connector_id: str, bucket_name: str, prefix: str | None
    ) -> list[str]:
        """Upsert Media Lake's tier rules, keeping the customer's rules byte-for-byte.

        One rule per colder class, filtered on ``medialake-tier=<CLASS>`` under the
        connector prefix. Returns the rule ids written. Raises on refusal (the caller
        turns an ``AccessDenied`` into ``TIERING_UNAVAILABLE`` naming the grant).
        """
        from domain.tiering import merge_rules, tier_rules  # noqa: PLC0415

        ours = tier_rules(
            resource_prefix=self._names.resource_prefix,
            environment=self._names.environment,
            prefix=(prefix or "").strip("/") + "/" if (prefix or "").strip("/") else "",
        )
        merged = merge_rules(
            self._lifecycle_rules(bucket_name),
            ours,
            resource_prefix=self._names.resource_prefix,
            environment=self._names.environment,
        )
        self.s3.put_bucket_lifecycle_configuration(
            Bucket=bucket_name, LifecycleConfiguration={"Rules": merged}
        )
        logger.info(
            "Tier lifecycle rules written",
            extra={"connector_id": connector_id, "bucket": bucket_name, "rules": len(ours)},
        )
        return [r["ID"] for r in ours]

    def remove_tier_lifecycle_rules(self, connector_id: str, bucket_name: str) -> None:
        """Remove only Media Lake's tier rules; never ``DeleteBucketLifecycle``."""
        from domain.tiering import remove_rules  # noqa: PLC0415

        try:
            existing = self._lifecycle_rules(bucket_name)
            remaining = remove_rules(
                existing,
                resource_prefix=self._names.resource_prefix,
                environment=self._names.environment,
            )
            if len(remaining) == len(existing):
                return
            if remaining:
                self.s3.put_bucket_lifecycle_configuration(
                    Bucket=bucket_name, LifecycleConfiguration={"Rules": remaining}
                )
            else:
                # Ours were the only rules: an empty configuration is not valid, and the
                # bucket had none before we wrote ours.
                self.s3.delete_bucket_lifecycle(Bucket=bucket_name)
            logger.info(
                "Tier lifecycle rules removed",
                extra={"connector_id": connector_id, "bucket": bucket_name},
            )
        except Exception as e:
            logger.warning(
                "Failed to remove tier lifecycle rules",
                extra={"connector_id": connector_id, "error": str(e)},
            )

    # =========================================================================
    # CloudWatch Alarm
    # =========================================================================

    def provision_error_alarm(
        self,
        connector_id: str,
        tenant_id: str,
        ingest_lambda_name: str,
        sns_topic_arn: str,
        threshold: int = 5,
        period_seconds: int = 300,
    ) -> str:
        """Create CloudWatch alarm for connector ingest errors.

        Returns:
            Alarm name.
        """
        alarm_name = self._names.error_alarm(connector_id)

        try:
            self.cloudwatch.put_metric_alarm(
                AlarmName=alarm_name,
                AlarmDescription=f"connector_id={connector_id},tenant_id={tenant_id}",
                Namespace="AWS/Lambda",
                MetricName="Errors",
                Dimensions=[
                    {"Name": "FunctionName", "Value": ingest_lambda_name},
                ],
                Statistic="Sum",
                Period=period_seconds,
                EvaluationPeriods=1,
                Threshold=threshold,
                ComparisonOperator="GreaterThanThreshold",
                AlarmActions=[sns_topic_arn],
                OKActions=[sns_topic_arn],
                Tags=[
                    {"Key": key, "Value": value}
                    for key, value in merge_custom_tags(
                        {"ConnectorId": connector_id, "TenantId": tenant_id}
                    ).items()
                ],
                TreatMissingData="notBreaching",
            )
            logger.info(
                "Error alarm created",
                extra={"connector_id": connector_id, "alarm_name": alarm_name},
            )
            return alarm_name
        except Exception as e:
            logger.warning(
                "Failed to create error alarm",
                extra={"connector_id": connector_id, "error": str(e)},
            )
            return ""

    def remove_error_alarm(self, connector_id: str) -> bool:
        """Delete CloudWatch alarm for a connector. True when it is gone."""
        alarm_name = self._names.error_alarm(connector_id)
        try:
            self.cloudwatch.delete_alarms(AlarmNames=[alarm_name])
            logger.info(
                "Error alarm deleted",
                extra={"connector_id": connector_id, "alarm_name": alarm_name},
            )
        except Exception as e:
            logger.warning(
                "Failed to delete error alarm",
                extra={"connector_id": connector_id, "error": str(e)},
            )
            return False
        return True
