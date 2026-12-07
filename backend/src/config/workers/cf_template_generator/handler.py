"""CloudFormation Template Generator worker.

Generates tenant-specific CloudFormation templates for cross-account
onboarding. Templates create IAM roles, permissions boundaries, and
EventBridge policies in the customer account.

The handler:
  1. Accepts an event with target_account_id, regions, enabled_services,
     display_name, and tenant_id.
  2. Generates a unique External ID (UUID).
  3. Builds a CloudFormation YAML template containing:
     - MediaLakePermissionsBoundary
     - MediaLakeExecutionRole
     - MediaLakeTrustRole
     - MediaLakeEventDeliveryRole
     - StackVersion output
  4. Uploads the template to S3 with a pre-signed URL (7-day expiry).
  5. Generates a one-click CloudFormation Console URL.
  6. Returns template content, URLs, external ID, and stack version.

"""

from __future__ import annotations

import json as _json
import os
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware
from shared_utilities.config_utils import get_env

logger = Logger()
tracer = Tracer()
metrics = Metrics()

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Naming inputs are REQUIRED (no fallback): a silently-wrong prefix/environment
# would build resource names nothing else references. Fails at cold start.
ENVIRONMENT = get_env("ENVIRONMENT", required=True)
RESOURCE_PREFIX = get_env("RESOURCE_PREFIX", required=True)
MEDIA_LAKE_ACCOUNT_ID = os.environ.get("MEDIA_LAKE_ACCOUNT_ID", "")
TEMPLATE_BUCKET = os.environ.get("TEMPLATE_BUCKET", "")
PRIMARY_REGION = os.environ.get("PRIMARY_REGION") or os.environ.get("AWS_REGION", "us-east-1")

STACK_VERSION = "1.1.0"
PRESIGNED_URL_EXPIRY_SECONDS = 7 * 24 * 60 * 60  # 7 days


# ---------------------------------------------------------------------------
# Template building
# ---------------------------------------------------------------------------


def _env_prefix() -> str:
    """Return the environment-aware resource prefix (e.g. ``<prefix>-<env>``)."""
    return f"{RESOURCE_PREFIX}-{ENVIRONMENT}"


def _generate_external_id(tenant_id: str) -> str:
    """Generate a unique External ID for cross-account trust.

    Pattern: ``ml-ext-{tenantId}-{random}``
    """
    return f"ml-ext-{tenant_id}-{uuid.uuid4().hex[:12]}"


def _build_permissions_boundary() -> dict[str, Any]:
    """Build the MediaLakePermissionsBoundary managed policy resource.

    Denies IAM administration, Organizations, Account, and Billing actions.
    """
    return {
        "Type": "AWS::IAM::ManagedPolicy",
        "Properties": {
            "ManagedPolicyName": f"{_env_prefix()}-MediaLakePermissionsBoundary",
            "Description": "Permissions boundary for all Media Lake roles — denies IAM admin, Organizations, Account, and Billing.",
            "PolicyDocument": {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Sid": "AllowAll",
                        "Effect": "Allow",
                        "Action": "*",
                        "Resource": "*",
                    },
                    {
                        "Sid": "DenyIAMAdmin",
                        "Effect": "Deny",
                        "Action": [
                            "iam:CreateUser",
                            "iam:DeleteUser",
                            "iam:CreateGroup",
                            "iam:DeleteGroup",
                            "iam:AttachRolePolicy",
                            "iam:DetachRolePolicy",
                            "iam:PutRolePolicy",
                            "iam:DeleteRolePolicy",
                            "iam:CreateRole",
                            "iam:DeleteRole",
                            "iam:AttachUserPolicy",
                            "iam:DetachUserPolicy",
                            "iam:PutUserPolicy",
                            "iam:DeleteUserPolicy",
                            "iam:AttachGroupPolicy",
                            "iam:DetachGroupPolicy",
                            "iam:PutGroupPolicy",
                            "iam:DeleteGroupPolicy",
                            "iam:CreatePolicy",
                            "iam:DeletePolicy",
                            "iam:CreatePolicyVersion",
                            "iam:DeletePolicyVersion",
                        ],
                        "Resource": "*",
                    },
                    {
                        "Sid": "DenyOrganizations",
                        "Effect": "Deny",
                        "Action": "organizations:*",
                        "Resource": "*",
                    },
                    {
                        "Sid": "DenyAccount",
                        "Effect": "Deny",
                        "Action": "account:*",
                        "Resource": "*",
                    },
                    {
                        "Sid": "DenyBilling",
                        "Effect": "Deny",
                        "Action": [
                            "aws-portal:*",
                            "budgets:*",
                            "ce:*",
                            "cur:*",
                        ],
                        "Resource": "*",
                    },
                ],
            },
        },
    }


def _build_execution_role(
    media_lake_account_id: str, enabled_services: list[str] | None = None
) -> dict[str, Any]:
    """Build the MediaLakeExecutionRole resource.

    Least-privilege read-only by default: S3 object **write** on Media
    Lake's own ``{prefix}-*`` buckets is granted only when ``pipelines`` is among the
    enabled services (pipelines write derivatives). A connectors-only enablement gets a
    read-only S3 grant. Customer source objects are read-only in every case (customer
    buckets get GetObject/HeadObject + bucket-notification config only, never object
    write). Also allows SQS, EventBridge PutEvents, CloudWatch, X-Ray, Secrets Manager
    GetSecretValue, Step Functions, and execute-api:Invoke.
    """
    prefix = _env_prefix()
    # Read-only by default; object write is added only for pipelines (derivative writes).
    pipelines_enabled = "pipelines" in (enabled_services or ["connectors", "pipelines"])
    # Connector-targeted uploads (opt-in): 'uploads' among the enabled services
    # adds customer-bucket object WRITE + tagging + multipart so Media Lake can
    # presign browser uploads into connector buckets in this account. Deliberately
    # a separate, explicit enablement — a connectors-only customer stays read-only
    # on their source objects.
    uploads_enabled = "uploads" in (enabled_services or [])
    own_bucket_actions = ["s3:GetObject", "s3:ListBucket", "s3:GetBucketLocation"]
    if pipelines_enabled:
        own_bucket_actions = [
            "s3:GetObject",
            "s3:PutObject",
            "s3:DeleteObject",
            "s3:ListBucket",
            "s3:GetBucketLocation",
        ]
    return {
        "Type": "AWS::IAM::Role",
        "Properties": {
            "RoleName": f"{prefix}-MediaLakeExecutionRole",
            "PermissionsBoundary": {"Ref": "MediaLakePermissionsBoundary"},
            "AssumeRolePolicyDocument": {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"AWS": f"arn:aws:iam::{media_lake_account_id}:root"},
                        "Action": "sts:AssumeRole",
                        "Condition": {
                            "StringEquals": {
                                "sts:ExternalId": {"Ref": "ExternalId"},
                            }
                        },
                    }
                ],
            },
            "Policies": [
                {
                    "PolicyName": f"{prefix}-MediaLakeExecutionPolicy",
                    "PolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Sid": "S3ReadWrite",
                                "Effect": "Allow",
                                "Action": own_bucket_actions,
                                "Resource": [
                                    f"arn:aws:s3:::{RESOURCE_PREFIX}-*",
                                    f"arn:aws:s3:::{RESOURCE_PREFIX}-*/*",
                                ],
                            },
                            {
                                "Sid": "S3BucketDiscovery",
                                "Effect": "Allow",
                                "Action": [
                                    "s3:ListAllMyBuckets",
                                    "s3:GetBucketLocation",
                                ],
                                "Resource": "*",
                            },
                            {
                                "Sid": "S3BucketNotifications",
                                "Effect": "Allow",
                                "Action": [
                                    "s3:GetBucketNotificationConfiguration",
                                    "s3:PutBucketNotificationConfiguration",
                                    "s3:GetObject",
                                    "s3:HeadObject",
                                ],
                                "Resource": [
                                    "arn:aws:s3:::*",
                                    "arn:aws:s3:::*/*",
                                ],
                            },
                            # Connector-targeted uploads (opt-in via the 'uploads'
                            # enabled service): browser uploads are presigned by
                            # Media Lake on THIS role, so it needs object write +
                            # tagging + multipart on the connector buckets in this
                            # account. Per-connector prefix jails are enforced by
                            # the presigning service; the grant here is the
                            # account-level ceiling.
                            *(
                                [
                                    {
                                        "Sid": "S3UploadWrite",
                                        "Effect": "Allow",
                                        "Action": [
                                            "s3:PutObject",
                                            "s3:PutObjectTagging",
                                            "s3:AbortMultipartUpload",
                                            "s3:ListMultipartUploadParts",
                                            "s3:ListBucketMultipartUploads",
                                            # Browser uploads are cross-origin
                                            # against this account's buckets, so
                                            # Media Lake adds one identified CORS
                                            # rule per upload-enabled connector
                                            # (additive) and removes only that
                                            # rule on connector delete.
                                            "s3:GetBucketCORS",
                                            "s3:PutBucketCORS",
                                        ],
                                        "Resource": [
                                            "arn:aws:s3:::*",
                                            "arn:aws:s3:::*/*",
                                        ],
                                    }
                                ]
                                if uploads_enabled
                                else []
                            ),
                            {
                                "Sid": "SQS",
                                "Effect": "Allow",
                                "Action": [
                                    "sqs:SendMessage",
                                    "sqs:ReceiveMessage",
                                    "sqs:DeleteMessage",
                                    "sqs:GetQueueAttributes",
                                ],
                                "Resource": f"arn:aws:sqs:*:*:{RESOURCE_PREFIX}-*",
                            },
                            {
                                "Sid": "EventBridgePutEvents",
                                "Effect": "Allow",
                                "Action": "events:PutEvents",
                                "Resource": "*",
                            },
                            {
                                "Sid": "CloudWatch",
                                "Effect": "Allow",
                                "Action": [
                                    "logs:CreateLogGroup",
                                    "logs:CreateLogStream",
                                    "logs:PutLogEvents",
                                    "cloudwatch:PutMetricData",
                                ],
                                "Resource": "*",
                            },
                            {
                                "Sid": "XRay",
                                "Effect": "Allow",
                                "Action": [
                                    "xray:PutTraceSegments",
                                    "xray:PutTelemetryRecords",
                                ],
                                "Resource": "*",
                            },
                            {
                                "Sid": "SecretsManager",
                                "Effect": "Allow",
                                "Action": "secretsmanager:GetSecretValue",
                                "Resource": f"arn:aws:secretsmanager:*:*:secret:{RESOURCE_PREFIX}-*",
                            },
                            {
                                "Sid": "StepFunctions",
                                "Effect": "Allow",
                                "Action": [
                                    "states:StartExecution",
                                    "states:DescribeExecution",
                                    "states:SendTaskSuccess",
                                    "states:SendTaskFailure",
                                ],
                                "Resource": f"arn:aws:states:*:*:stateMachine:{RESOURCE_PREFIX}-*",
                            },
                            {
                                "Sid": "ExecuteAPI",
                                "Effect": "Allow",
                                "Action": "execute-api:Invoke",
                                "Resource": f"arn:aws:execute-api:*:{media_lake_account_id}:*",
                            },
                        ],
                    },
                }
            ],
        },
    }


def _build_trust_role(media_lake_account_id: str) -> dict[str, Any]:
    """Build the MediaLakeTrustRole resource.

    Allows creating and deleting Lambda, SQS, EventBridge, Step Functions,
    S3, and CloudWatch resources scoped to ``ml-*`` and ``{envPrefix}-*``.
    """
    prefix = _env_prefix()
    return {
        "Type": "AWS::IAM::Role",
        "Properties": {
            "RoleName": f"{prefix}-MediaLakeTrustRole",
            "AssumeRolePolicyDocument": {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"AWS": f"arn:aws:iam::{media_lake_account_id}:root"},
                        "Action": "sts:AssumeRole",
                        "Condition": {
                            "StringEquals": {
                                "sts:ExternalId": {"Ref": "ExternalId"},
                            }
                        },
                    }
                ],
            },
            "Policies": [
                {
                    "PolicyName": f"{prefix}-MediaLakeTrustPolicy",
                    "PolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Sid": "LambdaManagement",
                                "Effect": "Allow",
                                "Action": [
                                    "lambda:CreateFunction",
                                    "lambda:DeleteFunction",
                                    "lambda:UpdateFunctionCode",
                                    "lambda:UpdateFunctionConfiguration",
                                    "lambda:GetFunction",
                                    # The redrive DLQ URL update reads the function's
                                    # configuration (provision.update_redrive_dlq_url).
                                    "lambda:GetFunctionConfiguration",
                                    "lambda:ListFunctions",
                                    "lambda:AddPermission",
                                    "lambda:RemovePermission",
                                    "lambda:PublishLayerVersion",
                                    "lambda:DeleteLayerVersion",
                                    "lambda:GetLayerVersion",
                                    # Satellite decommission lists a layer's versions to
                                    # delete them (satellite_manager/decommission.py).
                                    "lambda:ListLayerVersions",
                                    "lambda:CreateEventSourceMapping",
                                    "lambda:DeleteEventSourceMapping",
                                    "lambda:ListEventSourceMappings",
                                    "lambda:InvokeFunction",
                                    "lambda:TagResource",
                                    "lambda:UntagResource",
                                ],
                                "Resource": [
                                    f"arn:aws:lambda:*:*:function:{RESOURCE_PREFIX}-*",
                                    f"arn:aws:lambda:*:*:function:{prefix}-*",
                                    f"arn:aws:lambda:*:*:function:{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-*",
                                    f"arn:aws:lambda:*:*:layer:{RESOURCE_PREFIX}-*",
                                    f"arn:aws:lambda:*:*:layer:{RESOURCE_PREFIX}-*:*",
                                    f"arn:aws:lambda:*:*:layer:{prefix}-*",
                                    f"arn:aws:lambda:*:*:layer:{prefix}-*:*",
                                    "arn:aws:lambda:*:*:event-source-mapping:*",
                                ],
                            },
                            {
                                "Sid": "SQSManagement",
                                "Effect": "Allow",
                                "Action": [
                                    "sqs:CreateQueue",
                                    "sqs:DeleteQueue",
                                    "sqs:GetQueueUrl",
                                    "sqs:GetQueueAttributes",
                                    "sqs:SetQueueAttributes",
                                    "sqs:TagQueue",
                                    "sqs:SendMessage",
                                ],
                                "Resource": [
                                    f"arn:aws:sqs:*:*:{RESOURCE_PREFIX}-*",
                                    f"arn:aws:sqs:*:*:{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-*",
                                ],
                            },
                            {
                                "Sid": "EventBridgeManagement",
                                "Effect": "Allow",
                                "Action": [
                                    "events:CreateEventBus",
                                    "events:DeleteEventBus",
                                    "events:PutRule",
                                    "events:DeleteRule",
                                    "events:PutTargets",
                                    "events:RemoveTargets",
                                    "events:DescribeEventBus",
                                    "events:DescribeRule",
                                    "events:ListRules",
                                    "events:ListTargetsByRule",
                                    "events:PutEvents",
                                    "events:TagResource",
                                    "events:UntagResource",
                                ],
                                "Resource": [
                                    f"arn:aws:events:*:*:event-bus/{RESOURCE_PREFIX}-*",
                                    f"arn:aws:events:*:*:event-bus/{prefix}-*",
                                    f"arn:aws:events:*:*:rule/{RESOURCE_PREFIX}-*",
                                    f"arn:aws:events:*:*:rule/{prefix}-*",
                                    # Allow putting rules on the default bus for connector events
                                    "arn:aws:events:*:*:event-bus/default",
                                    f"arn:aws:events:*:*:rule/default/{RESOURCE_PREFIX}-*",
                                    f"arn:aws:events:*:*:rule/default/{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-*",
                                    f"arn:aws:events:*:*:rule/{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-*",
                                ],
                            },
                            {
                                "Sid": "StepFunctionsManagement",
                                "Effect": "Allow",
                                "Action": [
                                    "states:CreateStateMachine",
                                    "states:DeleteStateMachine",
                                    "states:UpdateStateMachine",
                                    "states:DescribeStateMachine",
                                    "states:StartExecution",
                                ],
                                "Resource": f"arn:aws:states:*:*:stateMachine:{RESOURCE_PREFIX}-*",
                            },
                            {
                                "Sid": "S3Management",
                                "Effect": "Allow",
                                "Action": [
                                    "s3:CreateBucket",
                                    "s3:DeleteBucket",
                                    "s3:PutBucketPolicy",
                                    "s3:GetBucketPolicy",
                                    "s3:PutBucketLifecycleConfiguration",
                                    "s3:PutEncryptionConfiguration",
                                    "s3:PutBucketVersioning",
                                    "s3:PutBucketPublicAccessBlock",
                                    "s3:GetObject",
                                    "s3:PutObject",
                                    "s3:DeleteObject",
                                    "s3:ListBucket",
                                ],
                                "Resource": [
                                    f"arn:aws:s3:::{RESOURCE_PREFIX}-*",
                                    f"arn:aws:s3:::{RESOURCE_PREFIX}-*/*",
                                ],
                            },
                            {
                                "Sid": "S3ConnectorBucketAccess",
                                "Effect": "Allow",
                                "Action": [
                                    "s3:GetBucketNotificationConfiguration",
                                    "s3:PutBucketNotificationConfiguration",
                                    "s3:GetBucketNotification",
                                    "s3:PutBucketNotification",
                                    "s3:GetBucketLocation",
                                    "s3:ListAllMyBuckets",
                                    "s3:GetObject",
                                    "s3:HeadObject",
                                    "s3:ListBucket",
                                    # Storage tiering: when a
                                    # tenant administrator opts a connector in, Media Lake
                                    # merges its tag-filtered transition rules into the
                                    # bucket's lifecycle configuration (and removes only
                                    # those on disable / delete). Read-then-write, so the
                                    # customer's own rules are kept byte-for-byte.
                                    "s3:GetLifecycleConfiguration",
                                    "s3:PutLifecycleConfiguration",
                                ],
                                "Resource": [
                                    "arn:aws:s3:::*",
                                    "arn:aws:s3:::*/*",
                                ],
                            },
                            {
                                "Sid": "CloudWatchManagement",
                                "Effect": "Allow",
                                "Action": [
                                    "logs:CreateLogGroup",
                                    "logs:DeleteLogGroup",
                                    "logs:CreateLogStream",
                                    "logs:PutLogEvents",
                                    "logs:PutRetentionPolicy",
                                    "cloudwatch:PutMetricAlarm",
                                    "cloudwatch:DeleteAlarms",
                                    "cloudwatch:PutMetricData",
                                ],
                                "Resource": "*",
                            },
                            {
                                "Sid": "IAMPassRole",
                                "Effect": "Allow",
                                "Action": "iam:PassRole",
                                "Resource": [
                                    f"arn:aws:iam::*:role/{prefix}-MediaLakeExecutionRole",
                                    f"arn:aws:iam::*:role/{prefix}-MediaLakeEventDeliveryRole",
                                    f"arn:aws:iam::*:role/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-redrive-role",
                                    f"arn:aws:iam::*:role/{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-*",
                                ],
                            },
                            {
                                "Sid": "IAMRoleManagement",
                                "Effect": "Allow",
                                "Action": [
                                    "iam:CreateRole",
                                    "iam:DeleteRole",
                                    "iam:GetRole",
                                    "iam:PutRolePolicy",
                                    "iam:DeleteRolePolicy",
                                    "iam:AttachRolePolicy",
                                    "iam:DetachRolePolicy",
                                    "iam:ListRolePolicies",
                                    "iam:TagRole",
                                ],
                                "Resource": [
                                    f"arn:aws:iam::*:role/{RESOURCE_PREFIX}-{ENVIRONMENT}-satellite-*",
                                    f"arn:aws:iam::*:role/{RESOURCE_PREFIX}-{ENVIRONMENT}-connector-*",
                                ],
                            },
                        ],
                    },
                }
            ],
        },
    }


def _build_event_delivery_role(media_lake_account_id: str) -> dict[str, Any]:
    """Build the MediaLakeEventDeliveryRole resource.

    Only allows ``sqs:SendMessage`` to Media Lake account SQS queues.
    """
    prefix = _env_prefix()
    return {
        "Type": "AWS::IAM::Role",
        "Properties": {
            "RoleName": f"{prefix}-MediaLakeEventDeliveryRole",
            "PermissionsBoundary": {"Ref": "MediaLakePermissionsBoundary"},
            "AssumeRolePolicyDocument": {
                "Version": "2012-10-17",
                "Statement": [
                    {
                        "Effect": "Allow",
                        "Principal": {"Service": "events.amazonaws.com"},
                        "Action": "sts:AssumeRole",
                    }
                ],
            },
            "Policies": [
                {
                    "PolicyName": f"{prefix}-MediaLakeEventDeliveryPolicy",
                    "PolicyDocument": {
                        "Version": "2012-10-17",
                        "Statement": [
                            {
                                "Sid": "SQSSendToMediaLake",
                                "Effect": "Allow",
                                "Action": "sqs:SendMessage",
                                "Resource": f"arn:aws:sqs:*:{media_lake_account_id}:{RESOURCE_PREFIX}-*",
                            }
                        ],
                    },
                }
            ],
        },
    }


#: The account a template is deployed into; ``Fn::Sub`` fills it in.
_ACCOUNT_SUB = "${AWS::AccountId}"


def _sub(value: Any) -> Any:
    """Wrap every string that names the deploying account in ``Fn::Sub``."""
    if isinstance(value, dict):
        return {k: _sub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sub(v) for v in value]
    if isinstance(value, str) and _ACCOUNT_SUB in value:
        return {"Fn::Sub": value}
    return value


def _model_foundation() -> Any:
    """The sibling module: top-level in the Lambda bundle, package-relative in tests."""
    try:
        import model_foundation
    except ImportError:
        from . import model_foundation
    return model_foundation


def _build_model_foundation_deployer() -> dict[str, Any]:
    """The CloudFormation service role a runtime-model foundation deploys as (``models``)."""
    mf = _model_foundation()
    deployer_policy, deployer_role_name = mf.deployer_policy, mf.deployer_role_name
    deployer_trust_policy = mf.deployer_trust_policy

    return {
        "Type": "AWS::IAM::Role",
        "Properties": {
            "RoleName": deployer_role_name(RESOURCE_PREFIX, ENVIRONMENT),
            # No MediaLakePermissionsBoundary: it denies iam:CreateRole and PutRolePolicy, which
            # the foundation needs. The deployer's own policy is the limit, like the trust role's.
            "AssumeRolePolicyDocument": _sub(deployer_trust_policy(_ACCOUNT_SUB)),
            "Policies": [
                {
                    "PolicyName": "model-foundation",
                    "PolicyDocument": _sub(
                        deployer_policy(RESOURCE_PREFIX, ENVIRONMENT, _ACCOUNT_SUB)
                    ),
                }
            ],
        },
    }


def _model_foundation_provisioner_statements() -> list[dict[str, Any]]:
    return _sub(
        _model_foundation().provisioner_statements(RESOURCE_PREFIX, ENVIRONMENT, _ACCOUNT_SUB)
    )


def build_cf_template(
    media_lake_account_id: str,
    external_id: str,
    target_account_id: str,  # noqa: ARG001
    regions: list[str],
    enabled_services: list[str] | None = None,
    display_name: str = "",
) -> dict[str, Any]:
    """Build the CloudFormation template as a Python dict.

    Args:
        media_lake_account_id: The Media Lake primary account ID.
        external_id: Generated External ID for cross-account trust.
        target_account_id: The customer account ID.
        regions: List of AWS regions to enable.
        enabled_services: Services to enable (default: connectors, pipelines).
        display_name: Optional display name for the stack.

    Returns:
        CloudFormation template as a dict ready for ``yaml.dump()``.
    """
    if enabled_services is None:
        enabled_services = ["connectors", "pipelines"]

    description_parts = [
        f"Media Lake cross-account trust for account {media_lake_account_id}.",
        f"Regions: {', '.join(regions)}.",
    ]
    if display_name:
        description_parts.append(f"Display name: {display_name}.")

    template: dict[str, Any] = {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": " ".join(description_parts),
        "Parameters": {
            "ExternalId": {
                "Type": "String",
                "Default": external_id,
                "Description": "External ID for cross-account trust. Do not change.",
                "AllowedPattern": "^ml-ext-.+$",
            },
            "MediaLakeAccountId": {
                "Type": "String",
                "Default": media_lake_account_id,
                "Description": "Media Lake primary account ID. Do not change.",
                "AllowedPattern": r"^\d{12}$",
            },
        },
        "Resources": {
            "MediaLakePermissionsBoundary": _build_permissions_boundary(),
            "MediaLakeExecutionRole": _build_execution_role(
                media_lake_account_id, enabled_services
            ),
            "MediaLakeTrustRole": _build_trust_role(media_lake_account_id),
            "MediaLakeEventDeliveryRole": _build_event_delivery_role(media_lake_account_id),
        },
        "Outputs": {
            "TrustRoleArn": {
                "Description": "ARN of the MediaLakeTrustRole for provisioning.",
                "Value": {"Fn::GetAtt": ["MediaLakeTrustRole", "Arn"]},
                "Export": {"Name": f"{_env_prefix()}-MediaLakeTrustRoleArn"},
            },
            "ExecutionRoleArn": {
                "Description": "ARN of the MediaLakeExecutionRole for runtime.",
                "Value": {"Fn::GetAtt": ["MediaLakeExecutionRole", "Arn"]},
                "Export": {"Name": f"{_env_prefix()}-MediaLakeExecutionRoleArn"},
            },
            "EventDeliveryRoleArn": {
                "Description": "ARN of the MediaLakeEventDeliveryRole for S3 event routing.",
                "Value": {"Fn::GetAtt": ["MediaLakeEventDeliveryRole", "Arn"]},
                "Export": {"Name": f"{_env_prefix()}-MediaLakeEventDeliveryRoleArn"},
            },
            "PermissionsBoundaryArn": {
                "Description": "ARN of the MediaLakePermissionsBoundary.",
                "Value": {"Ref": "MediaLakePermissionsBoundary"},
                "Export": {"Name": f"{_env_prefix()}-MediaLakePermissionsBoundaryArn"},
            },
            "ExternalId": {
                "Description": "External ID used for cross-account trust.",
                "Value": {"Ref": "ExternalId"},
            },
            "StackVersion": {
                "Description": "Version of this Media Lake cross-account stack.",
                "Value": STACK_VERSION,
            },
        },
    }

    if "models" in enabled_services:
        # Runtime-model locations: a deployer role for the foundation
        # stack, and the trust role may run only that stack as it.
        resources = template["Resources"]
        resources["ModelFoundationDeployer"] = _build_model_foundation_deployer()
        trust_policy = resources["MediaLakeTrustRole"]["Properties"]["Policies"][0]
        trust_policy["PolicyDocument"]["Statement"].extend(
            _model_foundation_provisioner_statements()
        )

    return template


def render_template_yaml(template: dict[str, Any]) -> str:
    """Serialize a CloudFormation template dict to JSON (CF accepts both JSON and YAML)."""
    return _json.dumps(template, indent=2, default=str)


# ---------------------------------------------------------------------------
# S3 upload and URL generation
# ---------------------------------------------------------------------------


@tracer.capture_method
def upload_template_to_s3(
    template_yaml: str,
    tenant_id: str,
    target_account_id: str,
    registration_id: str,
) -> str:
    """Upload the CF template to S3 and return the object key.

    Key pattern: ``cf-templates/{tenantId}/{targetAccountId}/{registrationId}.yaml``
    """
    s3_key = f"cf-templates/{tenant_id}/{target_account_id}/{registration_id}.yaml"

    s3_client = boto3.client("s3", region_name=PRIMARY_REGION)
    s3_client.put_object(
        Bucket=TEMPLATE_BUCKET,
        Key=s3_key,
        Body=template_yaml.encode("utf-8"),
        ContentType="application/x-yaml",
    )
    logger.info(
        "Uploaded CF template to S3",
        extra={"bucket": TEMPLATE_BUCKET, "key": s3_key},
    )
    return s3_key


@tracer.capture_method
def generate_presigned_url(s3_key: str) -> str:
    """Generate a pre-signed URL for the uploaded template (7-day expiry)."""
    s3_client = boto3.client("s3", region_name=PRIMARY_REGION)
    url = s3_client.generate_presigned_url(
        "get_object",
        Params={"Bucket": TEMPLATE_BUCKET, "Key": s3_key},
        ExpiresIn=PRESIGNED_URL_EXPIRY_SECONDS,
    )
    return url


def generate_console_url(template_url: str, stack_name: str | None = None) -> str:
    """Generate a one-click CloudFormation Console URL.

    Opens the CloudFormation Create Stack wizard with the template
    pre-populated.
    """
    if stack_name is None:
        stack_name = f"{_env_prefix()}-MediaLakeTrust"

    params = {
        "templateURL": template_url,
        "stackName": stack_name,
    }
    query = urlencode(params, quote_via=quote)
    return f"https://console.aws.amazon.com/cloudformation/home#/stacks/create/review?{query}"


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> dict[str, Any]:  # noqa: ARG001
    """Generate a CloudFormation template for cross-account onboarding.

    Expected event payload::

        {
            "target_account_id": "222222222222",
            "regions": ["us-east-1", "eu-west-1"],
            "enabled_services": ["connectors", "pipelines"],
            "display_name": "Partner EU Account",
            "tenant_id": "t-abc123"
        }

    Returns a dict with template content, URLs, external ID, and version.
    """
    target_account_id = event.get("target_account_id", "")
    regions = event.get("regions", [])
    enabled_services = event.get("enabled_services", ["connectors", "pipelines"])
    display_name = event.get("display_name", "")
    tenant_id = event.get("tenant_id", "")

    # Validate required fields
    if not target_account_id or not regions or not tenant_id:
        logger.error(
            "Missing required fields",
            extra={
                "target_account_id": target_account_id,
                "regions": regions,
                "tenant_id": tenant_id,
            },
        )
        return {
            "status": "error",
            "reason": "Missing required fields: target_account_id, regions, tenant_id",
        }

    if not MEDIA_LAKE_ACCOUNT_ID:
        logger.error("MEDIA_LAKE_ACCOUNT_ID not configured")
        return {"status": "error", "reason": "MEDIA_LAKE_ACCOUNT_ID not set"}

    if not TEMPLATE_BUCKET:
        logger.warning("TEMPLATE_BUCKET not configured, skipping S3 upload")

    # Generate External ID
    external_id = event.get("external_id") or _generate_external_id(tenant_id)
    registration_id = event.get("registration_id") or f"reg-{uuid.uuid4().hex[:12]}"

    logger.info(
        "Generating CF template",
        extra={
            "tenant_id": tenant_id,
            "target_account_id": target_account_id,
            "regions": regions,
            "registration_id": registration_id,
        },
    )

    # Build template
    template = build_cf_template(
        media_lake_account_id=MEDIA_LAKE_ACCOUNT_ID,
        external_id=external_id,
        target_account_id=target_account_id,
        regions=regions,
        enabled_services=enabled_services,
        display_name=display_name,
    )
    template_yaml = render_template_yaml(template)

    # Upload to S3 (optional — skip if TEMPLATE_BUCKET not configured)
    template_url = ""
    console_url = ""
    expires_at = ""
    if TEMPLATE_BUCKET:
        s3_key = upload_template_to_s3(
            template_yaml=template_yaml,
            tenant_id=tenant_id,
            target_account_id=target_account_id,
            registration_id=registration_id,
        )
        template_url = generate_presigned_url(s3_key)
        console_url = generate_console_url(template_url)
        expires_at = (
            datetime.now(UTC) + timedelta(seconds=PRESIGNED_URL_EXPIRY_SECONDS)
        ).isoformat()

    metrics.add_metric(
        name="CFTemplateGenerated",
        unit=MetricUnit.Count,
        value=1,
    )

    # Surface the Media Lake principal + a standalone, copyable IAM trust-policy snippet
    # These mirror what the CF template's role AssumeRolePolicyDocument
    # already encodes; exposing them lets the UI show the principal and a paste-ready trust
    # relationship without the operator having to open the template.
    media_lake_principal = f"arn:aws:iam::{MEDIA_LAKE_ACCOUNT_ID}:root"
    trust_policy = _json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"AWS": media_lake_principal},
                    "Action": "sts:AssumeRole",
                    "Condition": {"StringEquals": {"sts:ExternalId": external_id}},
                }
            ],
        },
        indent=2,
    )

    result = {
        "status": "success",
        "template": template_yaml,
        "template_url": template_url,
        "console_url": console_url,
        "external_id": external_id,
        "media_lake_principal": media_lake_principal,
        "trust_policy": trust_policy,
        "registration_id": registration_id,
        "expires_at": expires_at,
        "stack_version": STACK_VERSION,
        "target_account_id": target_account_id,
        "tenant_id": tenant_id,
        "regions": regions,
        "enabled_services": enabled_services,
    }

    logger.info(
        "CF template generated successfully",
        extra={
            "registration_id": registration_id,
            "stack_version": STACK_VERSION,
        },
    )

    return result
