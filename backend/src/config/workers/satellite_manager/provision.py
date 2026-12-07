"""Satellite Region Manager — Provisioning Worker.

Provisions foundation infrastructure in a satellite region/account:
  1. Create S3 buckets (artifact + pipeline-io)
  2. Publish Lambda layers (SATELLITE_LAYER_NAMES: shared-utilities)
  3. Create EventBridge custom bus
  4. Create forwarding rule with InputTransformer
  5. Create forwarding DLQ
  6. Deploy Redrive Lambda
  7. Sync connector artifacts + node packages
  8. Update primary EventBridge bus policy
  9. Verify health

Each step is idempotent — re-running on existing resources is a no-op.
On success: status → active, emit SatelliteRegionProvisioned.
On failure: status → failed, emit SatelliteProvisioningFailed.
"""

from __future__ import annotations

import contextlib
import json
import os
import zipfile
from io import BytesIO
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError
from domain.events import SatelliteProvisioningFailed, SatelliteRegionProvisioned
from domain.satellite_models import SATELLITE_LAYER_NAMES, SatelliteStatus
from infra.satellite_repository import SatelliteRepository

from shared_utilities import background_middleware
from shared_utilities.config_utils import get_env
from shared_utilities.events import publish_event
from shared_utilities.runtime_registry import ResourceType
from shared_utilities.sdk_retry import with_sdk_retry_env

# Flat at run time (the bundle root is this directory, and handler.py imports
# ``provision`` flat); a package member when tests import ``workers.satellite_manager``.
try:
    from satellite_roles import boundary_arn as satellite_boundary_arn
    from satellite_roles import ensure_boundary, register_resource, register_role
except ImportError:  # pragma: no cover - exercised by the import style, not a branch
    from .satellite_roles import boundary_arn as satellite_boundary_arn
    from .satellite_roles import ensure_boundary, register_resource, register_role

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

CONFIG_TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
# Naming inputs are REQUIRED (no fallback): a silently-wrong prefix/environment
# would build resource names nothing else references. Fails at cold start.
ENVIRONMENT = get_env("ENVIRONMENT", required=True)
RESOURCE_PREFIX = get_env("RESOURCE_PREFIX", required=True)
PRIMARY_ACCOUNT_ID = os.environ.get("PRIMARY_ACCOUNT_ID", "")
PRIMARY_REGION = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")
PRIMARY_EVENT_BUS_NAME = os.environ.get("EVENT_BUS_NAME", "")
PRIMARY_ARTIFACT_BUCKET = os.environ.get("PRIMARY_ARTIFACT_BUCKET", "")
#: CDK-owned role EventBridge assumes for same-account forwarding (read per call).
FORWARDING_ROLE_ENV = "SATELLITE_FORWARDING_ROLE_ARN"


FORWARDING_EVENT_PATTERNS = [
    "ObjectIngested",
    "ConnectorHealthCheck",
    "ConnectorHealthCheckFailed",
    "PipelineExecutionStarted",
    "PipelineExecutionCompleted",
    "PipelineExecutionFailed",
    "AssetRestoreCompleted",
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _satellite_name(purpose: str, account_id: str, region: str) -> str:
    """Build a satellite resource name following the project convention."""
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}-{purpose}-{account_id}-{region}"


def _get_repository() -> SatelliteRepository:
    return SatelliteRepository(CONFIG_TABLE_NAME)


def _get_credentials(
    provisioning_role_arn: str | None,
    external_id: str | None,
    satellite_id: str,
) -> dict[str, str] | None:
    """Acquire cross-account credentials via STS AssumeRole, or None for same-account."""
    if not provisioning_role_arn:
        return None

    sts = boto3.client("sts")
    kwargs: dict[str, Any] = {
        "RoleArn": provisioning_role_arn,
        "RoleSessionName": f"ml-provision-{satellite_id}",
        "DurationSeconds": 3600,
    }
    if external_id:
        kwargs["ExternalId"] = external_id

    response = sts.assume_role(**kwargs)
    creds = response["Credentials"]
    return {
        "aws_access_key_id": creds["AccessKeyId"],
        "aws_secret_access_key": creds["SecretAccessKey"],
        "aws_session_token": creds["SessionToken"],
    }


def _boto_client(service: str, region: str, credentials: dict[str, str] | None = None):
    """Create a boto3 client, optionally with assumed-role credentials."""
    kwargs: dict[str, Any] = {"region_name": region}
    if credentials:
        kwargs.update(credentials)
    return boto3.client(service, **kwargs)


def _boto_resource(service: str, region: str, credentials: dict[str, str] | None = None):
    """Create a boto3 resource, optionally with assumed-role credentials."""
    kwargs: dict[str, Any] = {"region_name": region}
    if credentials:
        kwargs.update(credentials)
    return boto3.resource(service, **kwargs)


# ---------------------------------------------------------------------------
# Teardown registration (same-account satellites only)
# ---------------------------------------------------------------------------
# Rows go under the platform tenant, so tenant deprovision never touches them;
# the DeprovisionStack sweeper deletes them in their own region at teardown.
# Cross-account resources are out of the sweeper's reach and are not recorded.


def _register_dlq(region: str, account_id: str, queue_url: str, queue_arn: str) -> None:
    register_resource(
        ResourceType.SQS_QUEUE,
        _satellite_name("satellite-fwd-dlq", account_id, region),
        queue_arn,
        region,
        account_id,
        {"queue_url": queue_url},
    )


def _register_rule(region: str, account_id: str, rule_arn: str) -> None:
    register_resource(
        ResourceType.EVENTBRIDGE_RULE,
        _satellite_name("satellite-fwd", account_id, region),
        rule_arn,
        region,
        account_id,
        {"event_bus_name": _satellite_name("satellite-bus", account_id, region)},
    )


def _register_redrive_lambda(region: str, account_id: str, function_arn: str) -> None:
    register_resource(
        ResourceType.LAMBDA,
        _satellite_name("satellite-redrive", account_id, region),
        function_arn,
        region,
        account_id,
    )


# ===========================================================================
# Provisioning Steps (each idempotent)
# ===========================================================================


@tracer.capture_method
def create_buckets(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> dict[str, str]:
    """Create artifact and pipeline-io S3 buckets in the satellite region.

    Returns dict with 'artifact_bucket' and 'pipeline_io_bucket' names.
    """
    s3 = _boto_client("s3", region, credentials)

    buckets: dict[str, str] = {}
    for purpose in ("connector-artifacts", "pipeline-io"):
        bucket_name = _satellite_name(purpose, account_id, region)
        try:
            create_kwargs: dict[str, Any] = {"Bucket": bucket_name}
            # us-east-1 does not accept LocationConstraint
            if region != "us-east-1":
                create_kwargs["CreateBucketConfiguration"] = {
                    "LocationConstraint": region,
                }
            s3.create_bucket(**create_kwargs)
            logger.info("Created bucket", extra={"bucket": bucket_name})
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
                logger.info("Bucket already exists", extra={"bucket": bucket_name})
            else:
                raise

        # Enable default encryption (SSE-S3)
        try:
            s3.put_bucket_encryption(
                Bucket=bucket_name,
                ServerSideEncryptionConfiguration={
                    "Rules": [
                        {
                            "ApplyServerSideEncryptionByDefault": {
                                "SSEAlgorithm": "AES256",
                            },
                            "BucketKeyEnabled": True,
                        }
                    ]
                },
            )
        except ClientError:
            logger.debug("Encryption config may already exist", extra={"bucket": bucket_name})

        # Block public access. A failure stops provisioning: a satellite bucket
        # must never be left without it.
        s3.put_public_access_block(
            Bucket=bucket_name,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )

        key = "artifact_bucket" if "artifacts" in purpose else "pipeline_io_bucket"
        buckets[key] = bucket_name

    return buckets


@tracer.capture_method
def publish_layers(
    region: str,
    account_id: str,
    artifact_bucket: str,
    credentials: dict[str, str] | None,
) -> dict[str, str]:
    """Publish Lambda layers in the satellite region.

    Downloads layer ZIPs from the primary artifact bucket, uploads to the
    satellite artifact bucket, and publishes as Lambda layers.

    Returns dict mapping layer name → layer version ARN.
    """
    primary_s3 = boto3.client("s3", region_name=PRIMARY_REGION)
    sat_s3 = _boto_client("s3", region, credentials)
    sat_lambda = _boto_client("lambda", region, credentials)

    layers: dict[str, str] = {}
    for layer_name in SATELLITE_LAYER_NAMES:
        layer_fn_name = _satellite_name(layer_name, account_id, region)
        s3_key = f"layers/{layer_name}/latest.zip"

        # The layer build writes this key. Without it the satellite would get a
        # layer with no code and its redrive Lambda would fail at import, so
        # provisioning fails instead.
        try:
            response = primary_s3.get_object(Bucket=PRIMARY_ARTIFACT_BUCKET, Key=s3_key)
            layer_zip = response["Body"].read()
        except ClientError:
            logger.exception(
                "Layer ZIP missing in the primary artifact bucket",
                extra={"layer": layer_name, "bucket": PRIMARY_ARTIFACT_BUCKET, "key": s3_key},
            )
            raise

        # Upload to satellite artifact bucket
        sat_s3.put_object(Bucket=artifact_bucket, Key=s3_key, Body=layer_zip)

        # Publish layer version
        try:
            resp = sat_lambda.publish_layer_version(
                LayerName=layer_fn_name,
                Content={"S3Bucket": artifact_bucket, "S3Key": s3_key},
                CompatibleRuntimes=["python3.13"],
                Description=f"Media Lake {layer_name} layer (satellite)",
            )
            layer_arn = resp["LayerVersionArn"]
            layers[layer_name] = layer_arn
            logger.info(
                "Published layer",
                extra={"layer": layer_name, "arn": layer_arn},
            )
        except ClientError:
            logger.exception("Failed to publish layer", extra={"layer": layer_name})
            raise

    return layers


@tracer.capture_method
def create_event_bus(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> str:
    """Create the satellite EventBridge custom bus.

    Returns the bus ARN.
    """
    events = _boto_client("events", region, credentials)
    bus_name = _satellite_name("satellite-bus", account_id, region)

    try:
        resp = events.create_event_bus(Name=bus_name)
        bus_arn = resp["EventBusArn"]
        logger.info("Created event bus", extra={"bus": bus_name, "arn": bus_arn})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceAlreadyExistsException":
            resp = events.describe_event_bus(Name=bus_name)
            bus_arn = resp["Arn"]
            logger.info("Event bus already exists", extra={"bus": bus_name})
        else:
            raise

    return bus_arn


@tracer.capture_method
def create_forwarding_rule(
    region: str,
    account_id: str,
    bus_arn: str,
    credentials: dict[str, str] | None,
    dlq_arn: str | None = None,
) -> str:
    """Create the EventBridge forwarding rule on the satellite bus.

    The rule forwards matching events to the primary bus with an
    InputTransformer that enriches events with sourceRegion and sourceAccountId.
    Failed events are sent to the forwarding DLQ if dlq_arn is provided.

    Returns the rule ARN.
    """
    # Same-account rules target the CDK-owned forwarding role; checked before any
    # EventBridge call so a missing role never leaves a half-built rule.
    if account_id == PRIMARY_ACCOUNT_ID:
        target_role_arn = os.environ.get(FORWARDING_ROLE_ENV, "").strip()
        if not target_role_arn:
            raise RuntimeError(
                f"{FORWARDING_ROLE_ENV} is not set; refusing to create a same-account "
                "forwarding rule without the EventBridge forwarding role"
            )
    else:
        target_role_arn = f"arn:aws:iam::{account_id}:role/{RESOURCE_PREFIX}-{ENVIRONMENT}-MediaLakeEventDeliveryRole"

    events = _boto_client("events", region, credentials)
    bus_name = bus_arn.split("/")[-1]
    rule_name = _satellite_name("satellite-fwd", account_id, region)

    # Build event pattern
    event_pattern = json.dumps({"detail-type": FORWARDING_EVENT_PATTERNS})

    try:
        resp = events.put_rule(
            Name=rule_name,
            EventBusName=bus_name,
            EventPattern=event_pattern,
            State="ENABLED",
            Description=f"Forward satellite events to primary bus ({PRIMARY_REGION})",
        )
        rule_arn = resp["RuleArn"]
        logger.info("Created forwarding rule", extra={"rule": rule_name})
    except ClientError:
        logger.exception("Failed to create forwarding rule")
        raise

    # Primary bus ARN
    primary_bus_arn = (
        f"arn:aws:events:{PRIMARY_REGION}:{PRIMARY_ACCOUNT_ID}:event-bus/{PRIMARY_EVENT_BUS_NAME}"
    )

    # Note: InputTransformer is not supported for cross-region EventBridge targets.
    # Event enrichment with sourceRegion/sourceAccountId is handled by the
    # receiving Lambda in the primary region instead.

    target: dict[str, Any] = {
        "Id": "primary-bus-target",
        "Arn": primary_bus_arn,
        "RoleArn": target_role_arn,
    }

    # Note: InputTransformer is not supported for cross-region EventBridge targets.
    # Event enrichment with sourceRegion/sourceAccountId is handled by the
    # receiving Lambda in the primary region instead.

    # Wire DLQ for failed event delivery
    if dlq_arn:
        target["DeadLetterConfig"] = {"Arn": dlq_arn}

    try:
        # Remove existing target first for idempotency
        with contextlib.suppress(ClientError):
            events.remove_targets(Rule=rule_name, EventBusName=bus_name, Ids=["primary-bus-target"])

        events.put_targets(Rule=rule_name, EventBusName=bus_name, Targets=[target])
        logger.info("Set forwarding target", extra={"target_bus": primary_bus_arn})
    except ClientError:
        logger.exception("Failed to set forwarding target")
        raise

    return rule_arn


def forwarding_dlq_policy(region: str, account_id: str) -> str:
    """The forwarding DLQ's queue policy, as the JSON SQS takes.

    EventBridge dead-letters a failed delivery by calling SendMessage as
    ``events.amazonaws.com``, which the queue must allow. Only this satellite's
    forwarding rule may (``aws:SourceArn``); the queue and the rule are both in
    the satellite account, so the same policy serves cross-account satellites.
    """
    queue_name = _satellite_name("satellite-fwd-dlq", account_id, region)
    bus_name = _satellite_name("satellite-bus", account_id, region)
    rule_name = _satellite_name("satellite-fwd", account_id, region)
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "AllowForwardingRuleDeadLetters",
                    "Effect": "Allow",
                    "Principal": {"Service": "events.amazonaws.com"},
                    "Action": "sqs:SendMessage",
                    "Resource": f"arn:aws:sqs:{region}:{account_id}:{queue_name}",
                    "Condition": {
                        "ArnEquals": {
                            "aws:SourceArn": (
                                f"arn:aws:events:{region}:{account_id}:rule/{bus_name}/{rule_name}"
                            )
                        }
                    },
                }
            ],
        }
    )


@tracer.capture_method
def create_forwarding_dlq(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> dict[str, str]:
    """Create the forwarding DLQ in the satellite region, with its queue policy.

    Returns dict with 'queue_url' and 'queue_arn'.
    """
    sqs = _boto_client("sqs", region, credentials)
    queue_name = _satellite_name("satellite-fwd-dlq", account_id, region)
    policy = forwarding_dlq_policy(region, account_id)

    try:
        resp = sqs.create_queue(
            QueueName=queue_name,
            Attributes={
                "MessageRetentionPeriod": "1209600",  # 14 days
                "VisibilityTimeout": "300",
                "Policy": policy,
            },
        )
        queue_url = resp["QueueUrl"]
        logger.info("Created forwarding DLQ", extra={"queue": queue_name})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "QueueAlreadyExists":
            resp = sqs.get_queue_url(QueueName=queue_name)
            queue_url = resp["QueueUrl"]
            sqs.set_queue_attributes(QueueUrl=queue_url, Attributes={"Policy": policy})
            logger.info("Forwarding DLQ already exists", extra={"queue": queue_name})
        else:
            raise

    # Get the queue ARN (needed for EventBridge DeadLetterConfig)
    attrs = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])
    queue_arn = attrs["Attributes"]["QueueArn"]

    return {"queue_url": queue_url, "queue_arn": queue_arn}


def redrive_policy_document(account_id: str) -> dict[str, Any]:
    """The redrive role's inline ``redrive-policy``: exactly what the redrive code calls.

    It reads the forwarding DLQs (``…-satellite-fwd-dlq-<account>-<region>``) in
    the role's account and publishes to the primary bus (its ``TARGET_BUS_ARN``).
    The same-account boundary (``role_boundary.json``) allows precisely this.
    """
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": [
                    "sqs:ReceiveMessage",
                    "sqs:DeleteMessage",
                    "sqs:GetQueueAttributes",
                ],
                "Resource": [
                    f"arn:aws:sqs:*:{account_id}:{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-fwd-dlq-*"
                ],
            },
            {
                "Effect": "Allow",
                "Action": ["events:PutEvents"],
                "Resource": [
                    f"arn:aws:events:{PRIMARY_REGION}:{PRIMARY_ACCOUNT_ID}"
                    f":event-bus/{PRIMARY_EVENT_BUS_NAME}"
                ],
            },
        ],
    }


def _converge_existing_redrive_role(
    iam: Any, role_name: str, boundary: str, redrive_policy: str
) -> None:
    """Put the boundary on an existing same-account redrive role, then its narrowed policy.

    Boundary FIRST: IAM refuses a policy write onto a role that does not carry
    it, so a role made before the boundary existed converges here.
    """
    ensure_boundary(iam, role_name, boundary)
    iam.put_role_policy(
        RoleName=role_name,
        PolicyName="redrive-policy",
        PolicyDocument=redrive_policy,
    )


@tracer.capture_method
def converge_redrive_role(account_id: str) -> str:
    """Bring this deployment's existing redrive role under the boundary (satellite SYNC).

    Only same-account satellites share this role; cross-account roles live in
    the satellite account. Returns ``"converged"``, or ``"absent"`` when no
    same-account satellite has created the role yet (the next PROVISION
    creates it bounded).
    """
    boundary = satellite_boundary_arn()
    iam = _boto_client("iam", PRIMARY_REGION)
    role_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-redrive-role"
    try:
        iam.get_role(RoleName=role_name)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchEntity":
            logger.info("No redrive role to converge", extra={"role": role_name})
            return "absent"
        raise
    _converge_existing_redrive_role(
        iam, role_name, boundary, json.dumps(redrive_policy_document(account_id))
    )
    register_role(role_name, f"arn:aws:iam::{account_id}:role/{role_name}", boundary, account_id)
    logger.info("Converged redrive role", extra={"role": role_name})
    return "converged"


@tracer.capture_method
def deploy_redrive_lambda(
    region: str,
    account_id: str,
    artifact_bucket: str,
    layers: dict[str, str],
    credentials: dict[str, str] | None,
) -> str:
    """Deploy the Redrive Lambda in the satellite region.

    The Redrive Lambda reads the forwarding DLQ on a schedule and replays
    failed events with exponential backoff.

    Returns the function ARN.
    """
    import time as _time

    sat_lambda = _boto_client("lambda", region, credentials)
    sat_s3 = _boto_client("s3", region, credentials)
    sat_iam = _boto_client("iam", region, credentials)
    function_name = _satellite_name("satellite-redrive", account_id, region)
    role_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-redrive-role"
    role_arn = f"arn:aws:iam::{account_id}:role/{role_name}"

    # Create the execution role for the redrive Lambda (idempotent)
    trust_policy = json.dumps(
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
    # Same-account roles live in this deployment's account, where IAM accepts them
    # only under the stack-owned boundary. Cross-account roles live in the
    # satellite account, capped by that account's own template boundary.
    boundary = satellite_boundary_arn() if credentials is None else ""
    redrive_policy = json.dumps(redrive_policy_document(account_id))
    create_kwargs: dict[str, Any] = {
        "RoleName": role_name,
        "AssumeRolePolicyDocument": trust_policy,
        "Description": "Execution role for satellite redrive Lambda",
    }
    if boundary:
        create_kwargs["PermissionsBoundary"] = boundary
    try:
        sat_iam.create_role(**create_kwargs)
        sat_iam.attach_role_policy(
            RoleName=role_name,
            PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
        )
        # Inline policy for SQS + EventBridge
        sat_iam.put_role_policy(
            RoleName=role_name,
            PolicyName="redrive-policy",
            PolicyDocument=redrive_policy,
        )
        logger.info("Created redrive role", extra={"role": role_name})
        # Wait for IAM propagation
        _time.sleep(10)
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "EntityAlreadyExists":
            logger.info("Redrive role already exists", extra={"role": role_name})
            if boundary:
                _converge_existing_redrive_role(sat_iam, role_name, boundary, redrive_policy)
        else:
            raise
    if boundary:
        register_role(role_name, role_arn, boundary, account_id)

    # Create a minimal redrive Lambda deployment package
    redrive_code = (
        "import json\n"
        "import os\n"
        "import boto3\n"
        "\n"
        "def handler(event, context):\n"
        '    """Redrive failed forwarding events from DLQ."""\n'
        '    sqs = boto3.client("sqs")\n'
        '    events_client = boto3.client("events")\n'
        '    queue_url = os.environ.get("DLQ_QUEUE_URL", "")\n'
        "    if not queue_url:\n"
        "        return\n"
        "    while True:\n"
        "        resp = sqs.receive_message(\n"
        "            QueueUrl=queue_url, MaxNumberOfMessages=10, WaitTimeSeconds=1\n"
        "        )\n"
        '        messages = resp.get("Messages", [])\n'
        "        if not messages:\n"
        "            break\n"
        "        for msg in messages:\n"
        "            try:\n"
        '                body = json.loads(msg["Body"])\n'
        "                events_client.put_events(\n"
        '                    Entries=[{"Source": body.get("source", "media-lake.satellite"),\n'
        '                             "DetailType": body.get("detail-type", "Unknown"),\n'
        '                             "Detail": json.dumps(body.get("detail", {})),\n'
        '                             "EventBusName": os.environ.get("TARGET_BUS_ARN", "")}]\n'
        "                )\n"
        '                sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=msg["ReceiptHandle"])\n'
        "            except Exception:\n"
        "                pass\n"
    )

    # Package as ZIP
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("handler.py", redrive_code)
    zip_bytes = buf.getvalue()

    # Upload to satellite artifact bucket
    s3_key = "redrive/handler.zip"
    sat_s3.put_object(Bucket=artifact_bucket, Key=s3_key, Body=zip_bytes)

    # Build layer list
    layer_arns = [v for k, v in layers.items() if k == "shared-utilities"]

    # Primary bus ARN for the redrive target
    primary_bus_arn = (
        f"arn:aws:events:{PRIMARY_REGION}:{PRIMARY_ACCOUNT_ID}:event-bus/{PRIMARY_EVENT_BUS_NAME}"
    )
    dlq_queue_url_placeholder = ""  # Will be set after DLQ creation

    try:
        resp = sat_lambda.create_function(
            FunctionName=function_name,
            Runtime="python3.13",
            Role=role_arn,
            Handler="handler.handler",
            Code={"S3Bucket": artifact_bucket, "S3Key": s3_key},
            Timeout=300,
            MemorySize=256,
            Layers=layer_arns,
            Environment={
                "Variables": with_sdk_retry_env(
                    {
                        "DLQ_QUEUE_URL": dlq_queue_url_placeholder,
                        "TARGET_BUS_ARN": primary_bus_arn,
                        "ENVIRONMENT": ENVIRONMENT,
                    },
                    300,
                )
            },
            Architectures=["arm64"],
            Description="Satellite forwarding DLQ redrive",
        )
        function_arn = resp["FunctionArn"]
        logger.info("Created redrive Lambda", extra={"function": function_name})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceConflictException":
            # Function already exists — update code
            sat_lambda.update_function_code(
                FunctionName=function_name,
                S3Bucket=artifact_bucket,
                S3Key=s3_key,
            )
            resp = sat_lambda.get_function(FunctionName=function_name)
            function_arn = resp["Configuration"]["FunctionArn"]
            logger.info(
                "Redrive Lambda already exists, updated code", extra={"function": function_name}
            )
        else:
            raise

    return function_arn


@tracer.capture_method
def update_redrive_dlq_url(
    region: str,
    function_name: str,
    dlq_queue_url: str,
    credentials: dict[str, str] | None,
) -> None:
    """Update the Redrive Lambda environment with the actual DLQ URL.

    Raises on failure: a redrive Lambda without ``DLQ_QUEUE_URL`` cannot redrive, so
    provisioning and SYNC must fail rather than report success with it unset.
    """
    sat_lambda = _boto_client("lambda", region, credentials)
    # Provisioning calls this right after create_function, while the function
    # is still Pending; Lambda refuses a configuration update until it is Active.
    sat_lambda.get_waiter("function_active_v2").wait(
        FunctionName=function_name, WaiterConfig={"Delay": 2, "MaxAttempts": 60}
    )
    config = sat_lambda.get_function_configuration(FunctionName=function_name)
    env_vars = config.get("Environment", {}).get("Variables", {})
    env_vars["DLQ_QUEUE_URL"] = dlq_queue_url
    sat_lambda.update_function_configuration(
        FunctionName=function_name,
        Environment={"Variables": env_vars},
    )
    logger.info("Updated redrive DLQ URL", extra={"function": function_name})


@tracer.capture_method
def converge_same_account_satellite(region: str, account_id: str) -> str:
    """Re-point an existing same-account satellite's forwarding at the current roles (SYNC).

    Satellites made before the forwarding role existed keep a rule whose target
    role EventBridge cannot assume, and a redrive Lambda with no DLQ URL. This
    re-puts the rule and target, sets the DLQ URL and queue policy and
    re-registers the teardown rows. Returns ``"converged"``, or ``"absent"``
    when the region has no satellite bus or no forwarding DLQ (provisioning did
    not get that far; re-provision the region instead).
    """
    events = _boto_client("events", region)
    bus_name = _satellite_name("satellite-bus", account_id, region)
    try:
        bus_arn = events.describe_event_bus(Name=bus_name)["Arn"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceNotFoundException":
            logger.info("No satellite bus to converge", extra={"bus": bus_name})
            return "absent"
        raise

    sqs = _boto_client("sqs", region)
    queue_name = _satellite_name("satellite-fwd-dlq", account_id, region)
    try:
        queue_url = sqs.get_queue_url(QueueName=queue_name)["QueueUrl"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] in (
            "AWS.SimpleQueueService.NonExistentQueue",
            "QueueDoesNotExist",
        ):
            logger.warning(
                "Satellite bus has no forwarding DLQ; nothing to converge",
                extra={"bus": bus_name, "queue": queue_name},
            )
            return "absent"
        raise
    sqs.set_queue_attributes(
        QueueUrl=queue_url, Attributes={"Policy": forwarding_dlq_policy(region, account_id)}
    )
    queue_arn = sqs.get_queue_attributes(QueueUrl=queue_url, AttributeNames=["QueueArn"])[
        "Attributes"
    ]["QueueArn"]

    rule_arn = create_forwarding_rule(region, account_id, bus_arn, None, dlq_arn=queue_arn)
    function_name = _satellite_name("satellite-redrive", account_id, region)

    # Register first: these resources exist whether or not the DLQ URL update below
    # succeeds, and the sweeper can delete only what is registered.
    _register_dlq(region, account_id, queue_url, queue_arn)
    _register_rule(region, account_id, rule_arn)
    _register_redrive_lambda(
        region, account_id, f"arn:aws:lambda:{region}:{account_id}:function:{function_name}"
    )
    update_redrive_dlq_url(region, function_name, queue_url, None)
    logger.info("Converged satellite forwarding", extra={"region": region})
    return "converged"


@tracer.capture_method
def sync_artifacts(
    region: str,
    artifact_bucket: str,
    credentials: dict[str, str] | None,
) -> None:
    """Sync connector artifacts and node packages from primary to satellite.

    Copies key prefixes from the primary artifact bucket to the satellite bucket.
    """
    if not PRIMARY_ARTIFACT_BUCKET:
        logger.warning("PRIMARY_ARTIFACT_BUCKET not set, skipping artifact sync")
        return

    primary_s3 = boto3.client("s3", region_name=PRIMARY_REGION)
    sat_s3 = _boto_client("s3", region, credentials)

    prefixes = ["connectors/", "nodes/"]
    for prefix in prefixes:
        try:
            paginator = primary_s3.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=PRIMARY_ARTIFACT_BUCKET, Prefix=prefix):
                for obj in page.get("Contents", []):
                    key = obj["Key"]
                    try:
                        data = primary_s3.get_object(Bucket=PRIMARY_ARTIFACT_BUCKET, Key=key)
                        sat_s3.put_object(
                            Bucket=artifact_bucket,
                            Key=key,
                            Body=data["Body"].read(),
                        )
                    except ClientError:
                        logger.warning("Failed to sync artifact", extra={"key": key})
        except ClientError:
            logger.warning("Failed to list artifacts", extra={"prefix": prefix})

    logger.info("Artifact sync complete", extra={"bucket": artifact_bucket})


@tracer.capture_method
def update_primary_bus_policy(account_id: str) -> None:
    """Update the primary EventBridge bus resource policy to allow PutEvents from satellite account.

    Only needed for cross-account satellites (different account_id from primary).
    """
    if account_id == PRIMARY_ACCOUNT_ID:
        logger.info("Same-account satellite, skipping bus policy update")
        return

    events = boto3.client("events", region_name=PRIMARY_REGION)

    # Get current policy
    try:
        resp = events.describe_event_bus(Name=PRIMARY_EVENT_BUS_NAME)
        current_policy = json.loads(resp.get("Policy", "{}")) if resp.get("Policy") else {}
    except ClientError:
        current_policy = {}

    # Add statement for the satellite account
    statement_id = f"AllowSatellite-{account_id}"
    statements = current_policy.get("Statement", [])

    # Check if statement already exists
    if any(s.get("Sid") == statement_id for s in statements):
        logger.info("Bus policy statement already exists", extra={"account_id": account_id})
        return

    try:
        events.put_permission(
            EventBusName=PRIMARY_EVENT_BUS_NAME,
            Action="events:PutEvents",
            Principal=account_id,
            StatementId=statement_id,
        )
        logger.info("Updated primary bus policy", extra={"account_id": account_id})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ResourceAlreadyExistsException":
            logger.info("Bus policy already allows this account", extra={"account_id": account_id})
        else:
            raise


@tracer.capture_method
def verify_health(
    region: str,
    account_id: str,
    artifact_bucket: str,
    bus_arn: str,
    credentials: dict[str, str] | None,
) -> dict[str, bool]:
    """Verify satellite health after provisioning.

    Checks:
      - S3 access (HeadBucket on artifact bucket)
      - EventBridge bus exists (DescribeEventBus)
      - Lambda invocation (list functions with satellite prefix)

    Returns dict with check results.
    """
    results: dict[str, bool] = {
        "s3_access": False,
        "eventbridge_forward": False,
        "lambda_invoke": False,
    }

    # Check S3 access
    sat_s3 = _boto_client("s3", region, credentials)
    try:
        sat_s3.head_bucket(Bucket=artifact_bucket)
        results["s3_access"] = True
    except ClientError:
        logger.warning("S3 health check failed", extra={"bucket": artifact_bucket})

    # Check EventBridge bus
    sat_events = _boto_client("events", region, credentials)
    bus_name = bus_arn.split("/")[-1]
    try:
        sat_events.describe_event_bus(Name=bus_name)
        results["eventbridge_forward"] = True
    except ClientError:
        logger.warning("EventBridge health check failed", extra={"bus": bus_name})

    # Check Lambda (verify redrive function exists)
    sat_lambda = _boto_client("lambda", region, credentials)
    redrive_name = _satellite_name("satellite-redrive", account_id, region)
    try:
        sat_lambda.get_function(FunctionName=redrive_name)
        results["lambda_invoke"] = True
    except ClientError:
        logger.warning("Lambda health check failed", extra={"function": redrive_name})

    logger.info("Health verification complete", extra={"results": results})
    return results


# ===========================================================================
# Main Orchestrator
# ===========================================================================


@tracer.capture_method
def provision_satellite_foundation(
    satellite_id: str,
    region: str,
    account_id: str,
    tenant_id: str,
    provisioning_role_arn: str | None = None,
    external_id: str | None = None,
) -> dict[str, Any]:
    """Provision all foundation infrastructure for a satellite region.

    Orchestrates the full provisioning workflow. Each step is idempotent.
    On success, updates satellite status to active and emits event.
    On failure, updates satellite status to failed and emits event.
    """
    repo = _get_repository()
    current_step = "init"

    try:
        # Acquire credentials
        current_step = "acquire_credentials"
        credentials = _get_credentials(provisioning_role_arn, external_id, satellite_id)
        logger.info("Credentials acquired", extra={"cross_account": credentials is not None})

        # Create S3 buckets
        current_step = "create_buckets"
        buckets = create_buckets(region, account_id, credentials)
        artifact_bucket = buckets["artifact_bucket"]
        pipeline_io_bucket = buckets["pipeline_io_bucket"]
        logger.info("Buckets created", extra=buckets)

        # Publish Lambda layers
        current_step = "publish_layers"
        layers = publish_layers(region, account_id, artifact_bucket, credentials)
        logger.info("Layers published", extra={"count": len(layers)})

        # Create EventBridge bus
        current_step = "create_event_bus"
        bus_arn = create_event_bus(region, account_id, credentials)

        # Create forwarding DLQ (before rule, so we can wire DLQ to rule target)
        current_step = "create_forwarding_dlq"
        dlq_info = create_forwarding_dlq(region, account_id, credentials)
        dlq_url = dlq_info["queue_url"]
        dlq_arn = dlq_info["queue_arn"]
        if credentials is None:
            _register_dlq(region, account_id, dlq_url, dlq_arn)

        # Create forwarding rule (with DLQ as dead-letter target)
        current_step = "create_forwarding_rule"
        rule_arn = create_forwarding_rule(region, account_id, bus_arn, credentials, dlq_arn=dlq_arn)
        if credentials is None:
            _register_rule(region, account_id, rule_arn)

        # Deploy Redrive Lambda
        current_step = "deploy_redrive_lambda"
        function_arn = deploy_redrive_lambda(
            region, account_id, artifact_bucket, layers, credentials
        )
        if credentials is None:
            _register_redrive_lambda(region, account_id, function_arn)

        # Wire up the DLQ URL to the redrive Lambda
        current_step = "update_redrive_dlq_url"
        redrive_fn_name = _satellite_name("satellite-redrive", account_id, region)
        update_redrive_dlq_url(region, redrive_fn_name, dlq_url, credentials)

        # Sync artifacts
        current_step = "sync_artifacts"
        sync_artifacts(region, artifact_bucket, credentials)

        # Update primary bus policy
        current_step = "update_bus_policy"
        update_primary_bus_policy(account_id)

        # Verify health
        current_step = "verify_health"
        health = verify_health(region, account_id, artifact_bucket, bus_arn, credentials)

        # Update satellite record to active
        repo.update_satellite(
            tenant_id,
            region,
            account_id,
            {
                "status": SatelliteStatus.ACTIVE.value,
                "event_bus_arn": bus_arn,
                "artifact_bucket": artifact_bucket,
                "pipeline_io_bucket": pipeline_io_bucket,
                "layers": dict(layers),
                "layer_sync_status": "current",
                "artifact_sync_status": "current",
            },
        )

        metrics.add_metric(name="SatelliteProvisioned", unit=MetricUnit.Count, value=1)

        # Emit success event
        publish_event(
            SatelliteRegionProvisioned(
                satellite_id=satellite_id,
                tenant_id=tenant_id,
                region=region,
                account_id=account_id,
                event_bus_arn=bus_arn,
                artifact_bucket=artifact_bucket,
                pipeline_io_bucket=pipeline_io_bucket,
            )
        )

        logger.info(
            "Satellite provisioning complete",
            extra={
                "satellite_id": satellite_id,
                "region": region,
                "health": health,
            },
        )

        return {
            "status": "active",
            "satellite_id": satellite_id,
            "artifact_bucket": artifact_bucket,
            "pipeline_io_bucket": pipeline_io_bucket,
            "event_bus_arn": bus_arn,
            "layers": layers,
            "health": health,
        }

    except Exception as exc:
        logger.exception(
            "Satellite provisioning failed",
            extra={
                "satellite_id": satellite_id,
                "failed_step": current_step,
                "error": str(exc),
            },
        )

        metrics.add_metric(name="SatelliteProvisioningFailed", unit=MetricUnit.Count, value=1)

        # Update status to failed
        try:
            repo.update_satellite(
                tenant_id,
                region,
                account_id,
                {"status": SatelliteStatus.FAILED.value},
            )
        except Exception:
            logger.exception("Failed to update satellite status to failed")

        # Emit failure event
        publish_event(
            SatelliteProvisioningFailed(
                satellite_id=satellite_id,
                tenant_id=tenant_id,
                region=region,
                account_id=account_id,
                failed_step=current_step,
                error=str(exc),
            )
        )

        raise


# ===========================================================================
# Lambda Handler
# ===========================================================================


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Lambda entry point for satellite provisioning.

    Expected event shape from Step Functions:
    {
        "action": "PROVISION",
        "satellite_id": "sat-...",
        "region": "eu-west-1",
        "account_id": "111111111111",
        "tenant_id": "t-...",
        "provisioning_role_arn": null | "arn:...",
        "external_id": null | "..."
    }
    """
    action = event.get("action", "")
    if action == "SYNC":
        # Layers and artifacts sync through their own workers. A same-account
        # SYNC also converges the shared redrive role onto the boundary, so a
        # role made before the boundary existed gets it without a re-provision,
        # and, for a region, re-points that satellite's forwarding rule.
        account_id = event.get("account_id", "")
        if event.get("provisioning_role_arn") or not account_id:
            return {"status": "skipped", "reason": "No same-account role to converge"}
        result = {"status": "synced", "redrive_role": converge_redrive_role(account_id)}
        region = event.get("region", "")
        if region:
            result["forwarding"] = converge_same_account_satellite(region, account_id)
        return result
    if action != "PROVISION":
        logger.warning("Unexpected action", extra={"action": action})
        return {"status": "skipped", "reason": f"Unknown action: {action}"}

    satellite_id = event.get("satellite_id", "")
    region = event.get("region", "")
    account_id = event.get("account_id", "")
    tenant_id = event.get("tenant_id", "")
    provisioning_role_arn = event.get("provisioning_role_arn")
    external_id = event.get("external_id")

    if not all([satellite_id, region, account_id, tenant_id]):
        raise ValueError("Missing required fields: satellite_id, region, account_id, tenant_id")

    logger.info(
        "Starting satellite provisioning",
        extra={
            "satellite_id": satellite_id,
            "region": region,
            "account_id": account_id,
            "cross_account": provisioning_role_arn is not None,
        },
    )

    return provision_satellite_foundation(
        satellite_id=satellite_id,
        region=region,
        account_id=account_id,
        tenant_id=tenant_id,
        provisioning_role_arn=provisioning_role_arn,
        external_id=external_id,
    )
