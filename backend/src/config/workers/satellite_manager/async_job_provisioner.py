"""Satellite Region Manager — Async Job Provisioning.

Provisions async job infrastructure in a satellite region/account:
  1. Create EventBridge rules on the DEFAULT bus for AWS service completions
     (MediaConvert, Transcribe, Rekognition, Bedrock)
  2. Create IAM role for cross-region event forwarding
  3. Configure cross-region targets to forward events to primary region's custom bus
  4. Create MediaConvert execution role in satellite
  5. Create media-assets output bucket in satellite region
  6. Discover and store MediaConvert endpoint URL in satellite SSM

Decommission:
  - Remove async-*-completion EventBridge rules from satellite default bus
  - Remove cross-region forwarding IAM role (if no other users)
  - Retain media-assets bucket (data retention policy)

Each step is idempotent — re-running on existing resources is a no-op.

"""

from __future__ import annotations

import contextlib
import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Tracer
from botocore.exceptions import ClientError

from shared_utilities.config_utils import get_env

logger = Logger()
tracer = Tracer()

# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------

# Naming inputs are REQUIRED (no fallback): a silently-wrong prefix/environment
# would build resource names nothing else references. Fails at cold start.
ENVIRONMENT = get_env("ENVIRONMENT", required=True)
RESOURCE_PREFIX = get_env("RESOURCE_PREFIX", required=True)
PRIMARY_ACCOUNT_ID = os.environ.get("PRIMARY_ACCOUNT_ID", "")
PRIMARY_REGION = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")
PRIMARY_EVENT_BUS_NAME = os.environ.get("EVENT_BUS_NAME", "")

# Async job completion event sources and their patterns
ASYNC_JOB_EVENT_RULES = [
    {
        "suffix": "mediaconvert-completion",
        "source": ["aws.mediaconvert"],
        "detail_type": ["MediaConvert Job State Change"],
        "detail": {"status": ["COMPLETE", "ERROR", "CANCELED"]},
        "description": "Forward MediaConvert job completions to primary region",
    },
    {
        "suffix": "transcribe-completion",
        "source": ["aws.transcribe"],
        "detail_type": ["Transcribe Job State Change"],
        "detail": {"TranscriptionJobStatus": ["COMPLETED", "FAILED"]},
        "description": "Forward Transcribe job completions to primary region",
    },
    {
        "suffix": "rekognition-completion",
        "source": ["aws.rekognition"],
        "detail_type": ["Rekognition Video Analysis Complete"],
        "detail": None,
        "description": "Forward Rekognition video analysis completions to primary region",
    },
    {
        "suffix": "bedrock-completion",
        "source": ["aws.bedrock"],
        "detail_type": ["Batch Inference Job State Change"],
        "detail": None,
        "description": "Forward Bedrock batch inference completions to primary region",
    },
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _boto_client(service: str, region: str, credentials: dict[str, str] | None = None):
    """Create a boto3 client, optionally with assumed-role credentials."""
    kwargs: dict[str, Any] = {"region_name": region}
    if credentials:
        kwargs.update(credentials)
    return boto3.client(service, **kwargs)


def _rule_name(suffix: str, account_id: str, region: str) -> str:
    """Build an async job EventBridge rule name."""
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-{suffix}-{account_id}-{region}"


def _forwarding_role_name(account_id: str, region: str) -> str:
    """Build the cross-region forwarding IAM role name."""
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}-async-fwd-{account_id}-{region}"


def _media_assets_bucket_name(region: str, account_id: str) -> str:
    """Build the media-assets output bucket name for a satellite region."""
    acct_prefix = account_id[:6]
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}-media-assets-{region}-{acct_prefix}"


# ===========================================================================
# Async Job Event Forwarding
# ===========================================================================


@tracer.capture_method
def create_forwarding_role(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> str:
    """Create IAM role for cross-region EventBridge forwarding.

    The role allows EventBridge in the satellite region to put events
    on the primary region's custom event bus.

    Returns the role ARN.
    """
    iam = _boto_client("iam", region, credentials)
    role_name = _forwarding_role_name(account_id, region)

    primary_bus_arn = (
        f"arn:aws:events:{PRIMARY_REGION}:{PRIMARY_ACCOUNT_ID}:event-bus/{PRIMARY_EVENT_BUS_NAME}"
    )

    trust_policy = json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "events.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": account_id},
                    },
                }
            ],
        }
    )

    permissions_policy = json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Action": "events:PutEvents",
                    "Resource": primary_bus_arn,
                }
            ],
        }
    )

    try:
        resp = iam.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=trust_policy,
            Description=(
                f"Allows EventBridge in {region} to forward async job "
                f"completion events to primary bus in {PRIMARY_REGION}"
            ),
        )
        role_arn = resp["Role"]["Arn"]
        logger.info("Created forwarding role", extra={"role": role_name, "arn": role_arn})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "EntityAlreadyExists":
            role_arn = f"arn:aws:iam::{account_id}:role/{role_name}"
            logger.info("Forwarding role already exists", extra={"role": role_name})
            # Update the trust and permissions policies for idempotency
            iam.update_assume_role_policy(
                RoleName=role_name,
                PolicyDocument=trust_policy,
            )
        else:
            raise

    # Attach inline policy for PutEvents
    iam.put_role_policy(
        RoleName=role_name,
        PolicyName="async-job-forwarding",
        PolicyDocument=permissions_policy,
    )

    return role_arn


@tracer.capture_method
def create_async_job_forwarding_rules(
    region: str,
    account_id: str,
    forwarding_role_arn: str,
    credentials: dict[str, str] | None,
) -> list[str]:
    """Create EventBridge rules on the DEFAULT bus in the satellite region.

    Each rule matches completion events from a specific AWS service and
    forwards them to the primary region's custom event bus via a cross-region target.

    Returns list of created rule ARNs.
    """
    events = _boto_client("events", region, credentials)

    primary_bus_arn = (
        f"arn:aws:events:{PRIMARY_REGION}:{PRIMARY_ACCOUNT_ID}:event-bus/{PRIMARY_EVENT_BUS_NAME}"
    )

    rule_arns: list[str] = []

    for rule_config in ASYNC_JOB_EVENT_RULES:
        rule_name_str = _rule_name(rule_config["suffix"], account_id, region)

        # Build event pattern
        event_pattern: dict[str, Any] = {
            "source": rule_config["source"],
            "detail-type": rule_config["detail_type"],
        }
        if rule_config["detail"]:
            event_pattern["detail"] = rule_config["detail"]

        try:
            resp = events.put_rule(
                Name=rule_name_str,
                EventBusName="default",
                EventPattern=json.dumps(event_pattern),
                State="ENABLED",
                Description=rule_config["description"],
            )
            rule_arn = resp["RuleArn"]
            rule_arns.append(rule_arn)
            logger.info(
                "Created async job forwarding rule",
                extra={"rule": rule_name_str, "source": rule_config["source"][0]},
            )
        except ClientError:
            logger.exception("Failed to create forwarding rule", extra={"rule": rule_name_str})
            raise

        # Set cross-region target
        target: dict[str, Any] = {
            "Id": f"primary-bus-{rule_config['suffix']}",
            "Arn": primary_bus_arn,
            "RoleArn": forwarding_role_arn,
        }

        try:
            # Remove existing target first for idempotency
            with contextlib.suppress(ClientError):
                events.remove_targets(
                    Rule=rule_name_str,
                    EventBusName="default",
                    Ids=[f"primary-bus-{rule_config['suffix']}"],
                )

            events.put_targets(
                Rule=rule_name_str,
                EventBusName="default",
                Targets=[target],
            )
            logger.info(
                "Set cross-region forwarding target",
                extra={"rule": rule_name_str, "target_bus": primary_bus_arn},
            )
        except ClientError:
            logger.exception("Failed to set forwarding target", extra={"rule": rule_name_str})
            raise

    return rule_arns


@tracer.capture_method
def provision_async_job_forwarding(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Provision async job event forwarding in a satellite region.

    Creates:
      1. IAM role for cross-region event forwarding
      2. EventBridge rules on the DEFAULT bus for each supported AWS service
      3. Cross-region targets pointing to the primary region's custom event bus

    Returns dict with forwarding_role_arn and rule_arns.
    """
    # Create forwarding IAM role
    forwarding_role_arn = create_forwarding_role(region, account_id, credentials)

    # Create EventBridge rules with cross-region targets
    rule_arns = create_async_job_forwarding_rules(
        region, account_id, forwarding_role_arn, credentials
    )

    logger.info(
        "Async job forwarding provisioned",
        extra={
            "region": region,
            "account_id": account_id,
            "rule_count": len(rule_arns),
        },
    )

    return {
        "forwarding_role_arn": forwarding_role_arn,
        "rule_arns": rule_arns,
    }


# ===========================================================================
# MediaConvert Infrastructure in Satellite
# ===========================================================================


@tracer.capture_method
def create_mediaconvert_execution_role(
    region: str,
    account_id: str,
    output_bucket_name: str,
    credentials: dict[str, str] | None,
) -> str:
    """Create MediaConvert execution role in the satellite region.

    The role trusts mediaconvert.amazonaws.com and grants:
      - S3 read on source buckets (any bucket)
      - S3 write on the output bucket
      - KMS Decrypt/GenerateDataKey for encrypted buckets

    Returns the role ARN.
    """
    iam = _boto_client("iam", region, credentials)
    role_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-mediaconvert-exec-{region}"

    trust_policy = json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"Service": "mediaconvert.amazonaws.com"},
                    "Action": "sts:AssumeRole",
                }
            ],
        }
    )

    permissions_policy = json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "S3ReadSourceBuckets",
                    "Effect": "Allow",
                    "Action": [
                        "s3:GetObject",
                        "s3:GetObjectVersion",
                        "s3:GetBucketLocation",
                        "s3:ListBucket",
                    ],
                    "Resource": ["arn:aws:s3:::*", "arn:aws:s3:::*/*"],
                },
                {
                    "Sid": "S3WriteOutputBucket",
                    "Effect": "Allow",
                    "Action": [
                        "s3:PutObject",
                        "s3:GetObject",
                        "s3:ListBucket",
                    ],
                    "Resource": [
                        f"arn:aws:s3:::{output_bucket_name}",
                        f"arn:aws:s3:::{output_bucket_name}/*",
                    ],
                },
                {
                    "Sid": "KMSDecryptForEncryptedBuckets",
                    "Effect": "Allow",
                    "Action": [
                        "kms:Decrypt",
                        "kms:GenerateDataKey",
                    ],
                    "Resource": "*",
                    "Condition": {
                        "StringLike": {
                            "kms:ViaService": "s3.*.amazonaws.com",
                        }
                    },
                },
            ],
        }
    )

    try:
        resp = iam.create_role(
            RoleName=role_name,
            AssumeRolePolicyDocument=trust_policy,
            Description="MediaConvert execution role for satellite pipeline transcoding jobs",
        )
        role_arn = resp["Role"]["Arn"]
        logger.info("Created MediaConvert execution role", extra={"role": role_name})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "EntityAlreadyExists":
            role_arn = f"arn:aws:iam::{account_id}:role/{role_name}"
            logger.info("MediaConvert execution role already exists", extra={"role": role_name})
            # Update trust policy for idempotency
            iam.update_assume_role_policy(
                RoleName=role_name,
                PolicyDocument=trust_policy,
            )
        else:
            raise

    # Attach inline policy
    iam.put_role_policy(
        RoleName=role_name,
        PolicyName="mediaconvert-execution",
        PolicyDocument=permissions_policy,
    )

    return role_arn


@tracer.capture_method
def create_media_assets_bucket(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None,
) -> str:
    """Create media-assets output bucket in the satellite region.

    Bucket naming: {resource_prefix}-{environment}-media-assets-{region}-{first_6_chars_of_account_id}
    Configured with:
      - Block public access
      - SSL enforcement (via bucket policy)
      - SSE-S3 encryption
      - Lifecycle rules (30d→IA, 180d→Glacier)

    Returns the bucket name.
    """
    s3 = _boto_client("s3", region, credentials)
    bucket_name = _media_assets_bucket_name(region, account_id)

    try:
        create_kwargs: dict[str, Any] = {"Bucket": bucket_name}
        if region != "us-east-1":
            create_kwargs["CreateBucketConfiguration"] = {
                "LocationConstraint": region,
            }
        s3.create_bucket(**create_kwargs)
        logger.info("Created media-assets bucket", extra={"bucket": bucket_name})
    except ClientError as exc:
        code = exc.response["Error"]["Code"]
        if code in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            logger.info("Media-assets bucket already exists", extra={"bucket": bucket_name})
        else:
            raise

    # Block public access
    s3.put_public_access_block(
        Bucket=bucket_name,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )

    # Enable default encryption (SSE-S3)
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

    # Configure lifecycle rules (30d→IA, 180d→Glacier)
    s3.put_bucket_lifecycle_configuration(
        Bucket=bucket_name,
        LifecycleConfiguration={
            "Rules": [
                {
                    "ID": "TransitionToIA",
                    "Status": "Enabled",
                    "Filter": {"Prefix": ""},
                    "Transitions": [
                        {
                            "Days": 30,
                            "StorageClass": "STANDARD_IA",
                        }
                    ],
                },
                {
                    "ID": "TransitionToGlacier",
                    "Status": "Enabled",
                    "Filter": {"Prefix": ""},
                    "Transitions": [
                        {
                            "Days": 180,
                            "StorageClass": "GLACIER",
                        }
                    ],
                },
            ]
        },
    )

    # Enforce SSL via bucket policy
    ssl_policy = json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "EnforceSSL",
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": "s3:*",
                    "Resource": [
                        f"arn:aws:s3:::{bucket_name}",
                        f"arn:aws:s3:::{bucket_name}/*",
                    ],
                    "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                }
            ],
        }
    )
    s3.put_bucket_policy(Bucket=bucket_name, Policy=ssl_policy)

    return bucket_name


@tracer.capture_method
def discover_mediaconvert_endpoint(
    region: str,
    credentials: dict[str, str] | None,
) -> str:
    """Discover the per-account MediaConvert API endpoint URL.

    Returns the endpoint URL string.
    """
    mc = _boto_client("mediaconvert", region, credentials)

    resp = mc.describe_endpoints(MaxResults=1)
    endpoints = resp.get("Endpoints", [])
    if not endpoints:
        raise RuntimeError(f"No MediaConvert endpoint found in region {region}")

    endpoint_url = endpoints[0]["Url"]
    logger.info("Discovered MediaConvert endpoint", extra={"endpoint": endpoint_url})
    return endpoint_url


@tracer.capture_method
def store_satellite_ssm_parameters(
    region: str,
    execution_role_arn: str,
    output_bucket_name: str,
    endpoint_url: str,
    credentials: dict[str, str] | None,
) -> None:
    """Store MediaConvert infrastructure references in SSM in the satellite region."""
    ssm = _boto_client("ssm", region, credentials)

    parameters = [
        {
            "name": f"/{RESOURCE_PREFIX}/{ENVIRONMENT}/mediaconvert/execution-role-arn",
            "value": execution_role_arn,
            "description": "MediaConvert execution role ARN (satellite)",
        },
        {
            "name": f"/{RESOURCE_PREFIX}/{ENVIRONMENT}/mediaconvert/output-bucket-name",
            "value": output_bucket_name,
            "description": "MediaConvert media-assets output bucket name (satellite)",
        },
        {
            "name": f"/{RESOURCE_PREFIX}/{ENVIRONMENT}/mediaconvert/endpoint-url",
            "value": endpoint_url,
            "description": "MediaConvert API endpoint URL (satellite)",
        },
    ]

    for param in parameters:
        ssm.put_parameter(
            Name=param["name"],
            Value=param["value"],
            Type="String",
            Description=param["description"],
            Overwrite=True,
        )
        logger.info("Stored SSM parameter", extra={"param_name": param["name"]})


@tracer.capture_method
def provision_mediaconvert_infrastructure(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None = None,
) -> dict[str, str]:
    """Provision MediaConvert infrastructure in a satellite region.

    Creates:
      1. MediaConvert execution role
      2. Media-assets output bucket
      3. Discovers MediaConvert endpoint URL
      4. Stores all references in SSM

    Returns dict with execution_role_arn, output_bucket_name, endpoint_url.
    """
    # Create media-assets bucket (needed for role permissions)
    output_bucket_name = create_media_assets_bucket(region, account_id, credentials)

    # Create execution role
    execution_role_arn = create_mediaconvert_execution_role(
        region, account_id, output_bucket_name, credentials
    )

    # Discover endpoint
    endpoint_url = discover_mediaconvert_endpoint(region, credentials)

    # Store in SSM
    store_satellite_ssm_parameters(
        region, execution_role_arn, output_bucket_name, endpoint_url, credentials
    )

    logger.info(
        "MediaConvert infrastructure provisioned in satellite",
        extra={
            "region": region,
            "execution_role_arn": execution_role_arn,
            "output_bucket": output_bucket_name,
            "endpoint_url": endpoint_url,
        },
    )

    return {
        "execution_role_arn": execution_role_arn,
        "output_bucket_name": output_bucket_name,
        "endpoint_url": endpoint_url,
    }


# ===========================================================================
# Decommission Async Job Resources
# ===========================================================================


@tracer.capture_method
def decommission_async_job_forwarding(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Remove async job forwarding resources from a satellite region.

    Removes:
      1. EventBridge rules on the DEFAULT bus for async job completions
      2. Cross-region forwarding IAM role (if no other policies attached)

    Does NOT remove:
      - Media-assets bucket (data retention policy)

    Returns dict with removed_rules count and role_removed flag.
    """
    events = _boto_client("events", region, credentials)
    iam = _boto_client("iam", region, credentials)

    removed_rules = 0

    # Remove EventBridge rules from default bus
    for rule_config in ASYNC_JOB_EVENT_RULES:
        rule_name_str = _rule_name(rule_config["suffix"], account_id, region)

        # Remove targets first
        try:
            events.remove_targets(
                Rule=rule_name_str,
                EventBusName="default",
                Ids=[f"primary-bus-{rule_config['suffix']}"],
            )
            logger.info("Removed forwarding target", extra={"rule": rule_name_str})
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                logger.info("Rule target already removed", extra={"rule": rule_name_str})
            else:
                raise

        # Delete the rule
        try:
            events.delete_rule(Name=rule_name_str, EventBusName="default")
            removed_rules += 1
            logger.info("Deleted async job forwarding rule", extra={"rule": rule_name_str})
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                logger.info("Rule already deleted", extra={"rule": rule_name_str})
            else:
                raise

    # Remove forwarding IAM role
    role_name = _forwarding_role_name(account_id, region)
    role_removed = False

    try:
        # Remove inline policies first
        try:
            iam.delete_role_policy(
                RoleName=role_name,
                PolicyName="async-job-forwarding",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "NoSuchEntity":
                raise

        # Delete the role
        iam.delete_role(RoleName=role_name)
        role_removed = True
        logger.info("Deleted forwarding role", extra={"role": role_name})
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchEntity":
            logger.info("Forwarding role already deleted", extra={"role": role_name})
            role_removed = True
        else:
            raise

    logger.info(
        "Async job forwarding decommissioned",
        extra={
            "region": region,
            "removed_rules": removed_rules,
            "role_removed": role_removed,
        },
    )

    return {
        "removed_rules": removed_rules,
        "role_removed": role_removed,
    }


@tracer.capture_method
def decommission_mediaconvert_role(
    region: str,
    account_id: str,  # noqa: ARG001
    credentials: dict[str, str] | None = None,
) -> bool:
    """Remove MediaConvert execution role from satellite region.

    Returns True if role was removed, False if it was already gone.
    Note: media-assets bucket is RETAINED per data retention policy.
    """
    iam = _boto_client("iam", region, credentials)
    role_name = f"{RESOURCE_PREFIX}-{ENVIRONMENT}-mediaconvert-exec-{region}"

    try:
        # Remove inline policies first
        try:
            iam.delete_role_policy(
                RoleName=role_name,
                PolicyName="mediaconvert-execution",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "NoSuchEntity":
                raise

        # Delete the role
        iam.delete_role(RoleName=role_name)
        logger.info("Deleted MediaConvert execution role", extra={"role": role_name})
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "NoSuchEntity":
            logger.info("MediaConvert execution role already deleted", extra={"role": role_name})
            return True
        raise


@tracer.capture_method
@tracer.capture_method
def delete_satellite_ssm_parameters(
    region: str,
    credentials: dict[str, str] | None = None,
) -> tuple[list[str], list[str]]:
    """Delete the satellite SSM parameters :func:`store_satellite_ssm_parameters` wrote.

    These parameters are written at RUNTIME by this worker, in the SATELLITE
    region — they are not CloudFormation resources, so ``cdk destroy`` cannot
    remove them and they outlive the deployment that created them. Worse than
    litter: they keep publishing a MediaConvert execution-role ARN that
    decommission has already deleted, so anything reading them afterwards is
    reading a dangling reference.

    Idempotent: a parameter that is already gone is not an error, so this is safe
    on a re-run or a partial decommission.

    Returns ``(deleted, failed)``. A parameter that failed for any reason OTHER
    than "already gone" is reported in ``failed`` rather than swallowed: it is
    still publishing a dangling reference, so a caller must not describe the
    region as decommissioned. Every parameter is still attempted — one failure
    does not abort the rest.
    """
    ssm = _boto_client("ssm", region, credentials)
    names = [
        f"/{RESOURCE_PREFIX}/{ENVIRONMENT}/mediaconvert/execution-role-arn",
        f"/{RESOURCE_PREFIX}/{ENVIRONMENT}/mediaconvert/output-bucket-name",
        f"/{RESOURCE_PREFIX}/{ENVIRONMENT}/mediaconvert/endpoint-url",
    ]

    deleted: list[str] = []
    failed: list[str] = []
    for name in names:
        try:
            ssm.delete_parameter(Name=name)
            deleted.append(name)
            logger.info("Deleted SSM parameter", extra={"param_name": name})
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ParameterNotFound":
                logger.info("SSM parameter already deleted", extra={"param_name": name})
                continue
            # Reported, not swallowed — but one parameter must not abort the rest
            # of the decommission.
            failed.append(name)
            logger.warning(
                "Failed to delete SSM parameter",
                extra={"param_name": name, "error": str(exc)},
            )
    return deleted, failed


@tracer.capture_method
def decommission_async_job_infrastructure(
    region: str,
    account_id: str,
    credentials: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Full decommission of async job infrastructure in a satellite region.

    Removes:
      - EventBridge forwarding rules
      - Forwarding IAM role
      - MediaConvert execution role
      - The runtime-written satellite SSM parameters

    Retains:
      - Media-assets bucket (data retention policy)

    Returns a summary dict. ``decommissioned`` is False when any SSM parameter
    could not be deleted — the region still publishes a dangling pointer, so the
    caller must not treat it as fully torn down.
    """
    # Remove forwarding rules and role
    forwarding_result = decommission_async_job_forwarding(region, account_id, credentials)

    # Remove MediaConvert execution role
    mc_role_removed = decommission_mediaconvert_role(region, account_id, credentials)

    # Remove the SSM parameters this worker wrote. Ordered AFTER the role
    # deletion so a parameter is never removed while the resource it names is
    # still live — a half-decommissioned region should lose the pointer last.
    ssm_deleted, ssm_failed = delete_satellite_ssm_parameters(region, credentials)

    if ssm_failed:
        logger.error(
            "Async job decommission incomplete: SSM parameters left behind",
            extra={
                "region": region,
                "account_id": account_id,
                "ssm_parameters_failed": ssm_failed,
            },
        )
    else:
        logger.info(
            "Async job infrastructure decommissioned",
            extra={
                "region": region,
                "account_id": account_id,
                "forwarding_rules_removed": forwarding_result["removed_rules"],
                "forwarding_role_removed": forwarding_result["role_removed"],
                "mediaconvert_role_removed": mc_role_removed,
                "ssm_parameters_removed": ssm_deleted,
                "media_assets_bucket_retained": True,
            },
        )

    return {
        "forwarding_rules_removed": forwarding_result["removed_rules"],
        "forwarding_role_removed": forwarding_result["role_removed"],
        "mediaconvert_role_removed": mc_role_removed,
        "ssm_parameters_removed": ssm_deleted,
        "ssm_parameters_failed": ssm_failed,
        "decommissioned": not ssm_failed,
        "media_assets_bucket_retained": True,
    }
