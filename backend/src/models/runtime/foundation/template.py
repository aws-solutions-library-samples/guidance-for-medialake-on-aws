"""The base foundation of a runtime-model location.

Pure: builds the CloudFormation template (a dict) that the satellite manager's ``model-runtime``
step set deploys as the foundation deployer role (``deployer.py``). No AWS call.

Inputs come from the location's records: account and region from the satellite record, the
model-location external ID from the ``model_runtime`` extension, and the home principals it trusts.
Every principal it names exists when the template is written: the model location role, the agent,
gateway, status-delivery and runtime roles it creates, the home location-manager role and the home
Models Service role. It names **no** home broker or replicator role (a later
foundation update adds those), and the image repository has **no** push statement.

Principals created later (per-Deployment roles) are admitted only by a statement on the location
account's root restricted with ``ArnLike aws:PrincipalArn`` to ``{prefix}-{env}-model-*`` roles.
KMS keys are administered by the role that deploys the stack, never by the account root.

Network: only the ``managed`` profile, a dedicated VPC with two isolated subnets, an S3 gateway
endpoint limited to the two location buckets and a security group whose only egress is TCP 443 to
the regional S3 prefix list.

The agent and gateway functions are created only when their code location is given: the first
apply creates storage, keys, roles and the network, and the step set applies again with the code.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..errors import ErrorCode, StateError
from ..state.location_trust import (
    agent_function_name,
    location_manager_role_name,
    location_role_name,
    location_role_trust_policy,
    location_scope,
    replicator_role_name,
    transfer_broker_role_name,
)

__all__ = [
    "FOUNDATION_VERSION",
    "MODEL_DETAIL_TYPES",
    "CODE_PREFIX",
    "FoundationCode",
    "FoundationInputs",
    "satellite_artifact_bucket",
    "build_foundation_template",
    "extension_from_outputs",
    "foundation_names",
]

FOUNDATION_VERSION = "1.5.5"
#: The only status types the location forwards to home.
MODEL_DETAIL_TYPES = (
    "ModelDeploymentObserved",
    "ModelReplicaObserved",
    "ModelLocationHealth",
    "ModelCleanupVerified",
)
STATUS_SOURCE = "media-lake.modelctl"
IO_PREFIX = "models-io/"
#: Where location code lives in the satellite's shared artifact bucket (and in home's
#: ``layer-artifacts`` bucket it is copied from), beside the connector and layer artifacts.
CODE_PREFIX = "modelctl/location-code/"
TTL_TAG = {"Key": "medialake:ttl", "Value": "7d"}
GATEWAY_RESERVED_CONCURRENCY = 20
AGENT_RESERVED_CONCURRENCY = 5
LAMBDA_RUNTIME = "python3.13"
AGENT_HANDLER = "modelctl_agent.handler.handler"
GATEWAY_HANDLER = "modelctl_gateway.handler.handler"
#: The functions run on arm64: the runtime layer's native wheels (pydantic-core in Powertools,
#: PyYAML, rpds) are the ones home's arm64 workers use.
LAMBDA_ARCHITECTURE = "arm64"
#: The AWS-published Powertools layer (pydantic, Powertools) home's workers use; the same version
#: as ``infra/constants`` ``Lambda.POWERTOOLS_LAYER_VERSION_ARM64``.
POWERTOOLS_LAYER = (
    "arn:aws:lambda:{region}:017000801446:layer:AWSLambdaPowertoolsPythonV3-python313-arm64:23"
)
#: The driver writes async I/O here (``<io_root>/<model>/async-*``): the location ``IO_PREFIX``.
DRIVER_IO_ROOT = "models-io"
_ACCOUNT = re.compile(r"^\d{12}$")
_ROLE_ARN = re.compile(r"^arn:aws:iam::\d{12}:role/[\w+=,.@/-]+$")
_EVENT_BUS_ARN = re.compile(r"^arn:aws:events:[a-z0-9-]+:\d{12}:event-bus/[\w.-]+$")


def satellite_artifact_bucket(prefix: str, environment: str, account: str, region: str) -> str:
    """The satellite's shared artifact bucket (``satellite_manager.provision``), per account+region.

    Every satellite already has it; the satellite manager fills it from home's ``layer-artifacts``
    bucket for layers and connectors, and the model foundation uses it the same way rather than
    creating a bucket of its own.
    """
    return f"{prefix}-{environment}-connector-artifacts-{account}-{region}"


@dataclass(frozen=True)
class FoundationCode:
    """Where the agent and gateway zips are: keys under ``CODE_PREFIX`` in the satellite's
    shared artifact bucket (:func:`satellite_artifact_bucket`)."""

    bucket: str
    agent_key: str
    gateway_key: str
    #: The location runtime layer (the runtime package, ``shared_utilities`` and their
    #: third-party dependencies): with it the agent runs the drivers.
    runtime_key: str | None = None


@dataclass(frozen=True)
class FoundationInputs:
    prefix: str
    environment: str
    location_id: str
    #: From the satellite record.
    location_account: str
    location_region: str
    #: From the ``model_runtime`` extension; never the satellite's own.
    external_id: str
    home_account: str
    home_region: str
    #: Home ``{prefix}-{env}-modelctl-status`` bus.
    home_status_bus_arn: str
    #: The exact home Models Service role the gateway admits.
    home_invoker_role_arn: str
    #: The role CloudFormation runs as in the location; it alone administers the KMS keys.
    deployer_role_arn: str
    #: ``com.amazonaws.<region>.s3`` managed prefix list id (``managed`` profile egress).
    s3_prefix_list_id: str
    network_profile: str = "managed"
    vpc_cidr: str = "10.80.0.0/16"
    code: FoundationCode | None = None
    #: Bumped to repair the location role's trust after home's location manager was recreated:
    #: IAM pins a trusted role by its unique id, so the trust policy must be rewritten.
    trust_epoch: int = 0


#: The suffix of each region-qualified IAM name (``{prefix}-{env}-modelctl-{region}-<suffix>``).
IAM_SUFFIXES = {
    "location_role": "location",
    "agent_role": "agent",
    "gateway_role": "gateway",
    "status_delivery_role": "status",
    "sagemaker_exec_role": "sm-exec",
    "lambda_exec_role": "fn-exec",
    "boundary": "location-boundary",
}
#: IAM's role-name limit.
ROLE_NAME_LIMIT = 64


def foundation_names(prefix: str, environment: str, account: str, region: str) -> dict[str, str]:
    """Every physical name the foundation creates (decommission and the probe use these)."""
    c = f"{prefix}-{environment}-modelctl"
    # IAM names are account-wide, so they carry the region (``location_scope``); the rest are
    # regional resources already. Suffixes are exact: policies name them, never ``{c}-*``.
    r = location_scope(prefix, environment, region)
    return {
        "location_role": location_role_name(prefix, environment, region),
        "agent_role": f"{r}-{IAM_SUFFIXES['agent_role']}",
        "agent_function": agent_function_name(prefix, environment),
        "gateway_role": f"{r}-{IAM_SUFFIXES['gateway_role']}",
        "gateway_function": f"{c}-gateway",
        "status_delivery_role": f"{r}-{IAM_SUFFIXES['status_delivery_role']}",
        "sagemaker_exec_role": f"{r}-{IAM_SUFFIXES['sagemaker_exec_role']}",
        "lambda_exec_role": f"{r}-{IAM_SUFFIXES['lambda_exec_role']}",
        "boundary": f"{r}-{IAM_SUFFIXES['boundary']}",
        "artifact_bucket": f"{c}-artifacts-{account}-{region}",
        "io_bucket": f"{c}-io-{account}-{region}",
        "code_bucket": satellite_artifact_bucket(prefix, environment, account, region),
        "reemit_rule": f"{c}-agent-reemit",
        "runtime_layer": f"{c}-runtime",
        "success_topic": f"{c}-async-success",
        "failure_topic": f"{c}-async-failure",
        "repository": f"{c}-images",
        "desired_table": f"{c}-desired",
        "jobs_table": f"{c}-jobs",
        "registry_table": f"{c}-registry",
        "events_bus": f"{c}-events",
        "status_rule": f"{c}-status-forward",
        "signing_alias": f"alias/{c}-signing",
        "runtime_pattern": f"{prefix}-{environment}-model-*",
    }


def _check(i: FoundationInputs) -> None:
    def bad(msg: str) -> StateError:
        return StateError(ErrorCode.PLACEMENT_INVALID, msg)

    if not (_ACCOUNT.fullmatch(i.location_account) and _ACCOUNT.fullmatch(i.home_account)):
        raise bad("account ids are 12 digits")
    names = foundation_names(i.prefix, i.environment, i.location_account, i.location_region)
    too_long = [k for k in IAM_SUFFIXES if k != "boundary" and len(names[k]) > ROLE_NAME_LIMIT]
    if too_long:
        raise bad(f"role names exceed {ROLE_NAME_LIMIT} characters: {sorted(too_long)}")
    if i.location_account == i.home_account and i.location_region == i.home_region:
        raise bad("a model location cannot be the home account and region")
    for arn in (i.home_invoker_role_arn, i.deployer_role_arn):
        if not _ROLE_ARN.fullmatch(arn):
            raise bad("principals are exact aws-partition role ARNs")
    if i.home_invoker_role_arn.split(":")[4] != i.home_account:
        raise bad("the gateway invoker is a home role")
    if i.deployer_role_arn.split(":")[4] != i.location_account:
        raise bad("the deployer is a role in the location account")
    if not _EVENT_BUS_ARN.fullmatch(i.home_status_bus_arn) or i.home_status_bus_arn.split(":")[
        4
    ] != (i.home_account):
        raise bad("the status bus is the home modelctl-status bus")
    if len(i.external_id) < 32:
        raise bad("the model-location external ID is at least 32 characters")
    if i.network_profile != "managed":
        raise bad(f"network profile {i.network_profile!r} is not supported; use managed")
    if not re.fullmatch(r"pl-[0-9a-f]{8,17}", i.s3_prefix_list_id):
        raise bad("the S3 prefix list id is pl-<hex>")


def _doc(*statements: Mapping[str, Any]) -> dict[str, Any]:
    return {"Version": "2012-10-17", "Statement": list(statements)}


def build_foundation_template(i: FoundationInputs) -> dict[str, Any]:
    """The base foundation template for one location, or ``PLACEMENT_INVALID``."""
    _check(i)
    n = foundation_names(i.prefix, i.environment, i.location_account, i.location_region)
    acct, region = i.location_account, i.location_region

    def role_arn(name: str) -> str:
        return f"arn:aws:iam::{acct}:role/{name}"

    def ref(logical: str) -> dict[str, Any]:
        return {"Ref": logical}

    def att(logical: str, attr: str = "Arn") -> dict[str, Any]:
        return {"Fn::GetAtt": [logical, attr]}

    agent_role = role_arn(n["agent_role"])
    gateway_role = role_arn(n["gateway_role"])
    runtime_roles = [role_arn(n["sagemaker_exec_role"]), role_arn(n["lambda_exec_role"])]
    pattern = f"arn:aws:iam::{acct}:role/{n['runtime_pattern']}"
    location_manager = (
        f"arn:aws:iam::{i.home_account}:role/{location_manager_role_name(i.prefix, i.environment)}"
    )
    root = f"arn:aws:iam::{acct}:root"
    #: Home's replicator CodeBuild service role: it pushes images through a
    #: replicate-image session on the location role and writes bundle objects itself.
    replicator = (
        f"arn:aws:iam::{i.home_account}:role/{replicator_role_name(i.prefix, i.environment)}"
    )
    #: Home's transfer broker: job inputs in, job outputs out, nothing else.
    broker = (
        f"arn:aws:iam::{i.home_account}:role/{transfer_broker_role_name(i.prefix, i.environment)}"
    )
    repository_arn = f"arn:aws:ecr:{region}:{acct}:repository/{n['repository']}"
    replicating = {"StringEquals": {"aws:PrincipalTag/medialake:operation": "replicate-image"}}
    agent_fn = f"arn:aws:lambda:{region}:{acct}:function:{n['agent_function']}"
    jobs_table = f"arn:aws:dynamodb:{region}:{acct}:table/{n['jobs_table']}"
    tables = [
        f"arn:aws:dynamodb:{region}:{acct}:table/{n[k]}"
        for k in ("desired_table", "jobs_table", "registry_table")
    ]
    artifact_bucket = f"arn:aws:s3:::{n['artifact_bucket']}"
    io_bucket = f"arn:aws:s3:::{n['io_bucket']}"
    foundation_arns = [
        artifact_bucket,
        io_bucket,
        *tables,
        f"arn:aws:ecr:{region}:{acct}:repository/{n['repository']}",
        f"arn:aws:events:{region}:{acct}:event-bus/{n['events_bus']}",
        f"arn:aws:events:{region}:{acct}:rule/{n['events_bus']}/*",
    ]
    tags = [
        {"Key": "medialake:deployment", "Value": f"{i.prefix}-{i.environment}"},
        {"Key": "medialake:location", "Value": i.location_id},
        {"Key": "medialake:component", "Value": "modelctl-foundation"},
        {"Key": "medialake:foundation-version", "Value": FOUNDATION_VERSION},
    ]
    resources: dict[str, Any] = {}

    # ── Boundary for every role the foundation creates ─────────────────────
    resources["LocationBoundary"] = {
        "Type": "AWS::IAM::ManagedPolicy",
        "Properties": {
            "ManagedPolicyName": n["boundary"],
            "Description": "Runtime-model location boundary",
            "PolicyDocument": _doc(
                {
                    "Sid": "AllowWithinIdentityPolicies",
                    "Effect": "Allow",
                    "Action": "*",
                    "Resource": "*",
                },
                {
                    # Every IAM write family. Not NotAction: NotAction with Deny denies every
                    # action outside the list, in every service, not just IAM.
                    "Sid": "DenyIamChanges",
                    "Effect": "Deny",
                    "Action": [
                        "iam:Add*",
                        "iam:Attach*",
                        "iam:Change*",
                        "iam:Create*",
                        "iam:Deactivate*",
                        "iam:Delete*",
                        "iam:Detach*",
                        "iam:Enable*",
                        "iam:Put*",
                        "iam:Remove*",
                        "iam:Reset*",
                        "iam:Resync*",
                        "iam:Set*",
                        "iam:Tag*",
                        "iam:Untag*",
                        "iam:Update*",
                        "iam:Upload*",
                    ],
                    "Resource": "*",
                },
                {
                    "Sid": "DenyFunctionUrls",
                    "Effect": "Deny",
                    "Action": ["lambda:CreateFunctionUrlConfig", "lambda:UpdateFunctionUrlConfig"],
                    "Resource": "*",
                },
                {
                    "Sid": "DenyFoundationChanges",
                    "Effect": "Deny",
                    "Action": [
                        "s3:PutBucket*",
                        "s3:DeleteBucket*",
                        "dynamodb:DeleteTable",
                        "dynamodb:UpdateTable",
                        "ecr:SetRepositoryPolicy",
                        "ecr:DeleteRepository*",
                        "ecr:PutLifecyclePolicy",
                        "events:PutPermission",
                        "events:RemovePermission",
                        "events:DeleteEventBus",
                        "events:PutRule",
                        "events:DeleteRule",
                        "events:PutTargets",
                        "events:RemoveTargets",
                    ],
                    "Resource": foundation_arns,
                },
                {
                    "Sid": "DenyFoundationFunctionChanges",
                    "Effect": "Deny",
                    "Action": [
                        "lambda:Update*",
                        "lambda:Delete*",
                        "lambda:AddPermission",
                        "lambda:RemovePermission",
                        "lambda:Put*",
                    ],
                    "Resource": f"arn:aws:lambda:{region}:{acct}:function:{i.prefix}-{i.environment}-modelctl-*",
                },
                {
                    "Sid": "DenyKeyAndStackAdmin",
                    "Effect": "Deny",
                    "Action": [
                        "kms:PutKeyPolicy",
                        "kms:ScheduleKeyDeletion",
                        "kms:Disable*",
                        "kms:Create*",
                        "kms:Delete*",
                        "cloudformation:*",
                    ],
                    "Resource": "*",
                },
            ),
        },
    }
    boundary = ref("LocationBoundary")

    def role(
        name: str, trust: dict[str, Any], statements: list[dict[str, Any]], description: str
    ) -> dict[str, Any]:
        return {
            "Type": "AWS::IAM::Role",
            "Properties": {
                "RoleName": name,
                "Description": description,
                "AssumeRolePolicyDocument": trust,
                "PermissionsBoundary": boundary,
                "MaxSessionDuration": 3600,
                "Policies": [{"PolicyName": "location", "PolicyDocument": _doc(*statements)}],
                "Tags": tags,
            },
        }

    service = lambda svc, **cond: _doc(  # noqa: E731 - small trust builder
        {
            "Effect": "Allow",
            "Principal": {"Service": svc},
            "Action": "sts:AssumeRole",
            **({"Condition": cond} if cond else {}),
        }
    )
    logs = {
        "Sid": "Logs",
        "Effect": "Allow",
        "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
        "Resource": f"arn:aws:logs:{region}:{acct}:log-group:/aws/lambda/{i.prefix}-{i.environment}-*",
    }

    def kms_s3(key: str, bucket: str, actions: list[str]) -> dict[str, Any]:
        return {
            "Effect": "Allow",
            "Action": actions,
            "Resource": att(key),
            "Condition": {
                "StringEquals": {"kms:ViaService": f"s3.{region}.amazonaws.com"},
                "StringLike": {"kms:EncryptionContext:aws:s3:arn": f"{bucket}/{IO_PREFIX}*"},
            },
        }

    # ── Roles ─────────────────────────────────────────────────────────────
    trust = location_role_trust_policy(
        home_account=i.home_account,
        prefix=i.prefix,
        environment=i.environment,
        location_id=i.location_id,
        external_id=i.external_id,
        epoch=i.trust_epoch,
        replicator_role_arn=replicator,
    )
    not_replicating = {
        "StringNotEquals": {"aws:PrincipalTag/medialake:operation": "replicate-image"}
    }
    resources["ModelLocationRole"] = role(
        n["location_role"],
        trust,
        [
            {
                # A replicate-image session pushes images and does nothing else.
                "Sid": "InvokeAgent",
                "Effect": "Allow",
                "Action": "lambda:InvokeFunction",
                "Resource": agent_fn,
                "Condition": not_replicating,
            },
            {
                "Sid": "ReadStatus",
                "Effect": "Allow",
                "Action": ["dynamodb:GetItem", "dynamodb:Query"],
                "Resource": jobs_table,
                "Condition": not_replicating,
            },
            {
                # A session policy cannot grant it, so the role does.
                "Sid": "ReplicatorRegistryToken",
                "Effect": "Allow",
                "Action": "ecr:GetAuthorizationToken",
                "Resource": "*",
                "Condition": replicating,
            },
            {
                "Sid": "ReplicatorPush",
                "Effect": "Allow",
                "Action": [
                    "ecr:BatchCheckLayerAvailability",
                    "ecr:InitiateLayerUpload",
                    "ecr:UploadLayerPart",
                    "ecr:CompleteLayerUpload",
                    "ecr:PutImage",
                    "ecr:DescribeImages",
                    "ecr:BatchGetImage",
                ],
                "Resource": repository_arn,
                "Condition": replicating,
            },
        ],
        "Home's only management path into this location (design 21.2)",
    )
    resources["AgentRole"] = role(
        n["agent_role"],
        service("lambda.amazonaws.com"),
        [
            logs,
            {
                "Sid": "Tables",
                "Effect": "Allow",
                "Action": ["dynamodb:*Item", "dynamodb:Query", "dynamodb:Scan"],
                "Resource": tables,
            },
            {
                "Sid": "Status",
                "Effect": "Allow",
                "Action": "events:PutEvents",
                "Resource": f"arn:aws:events:{region}:{acct}:event-bus/{n['events_bus']}",
            },
            {
                "Sid": "RuntimeResources",
                "Effect": "Allow",
                "Action": [
                    "sagemaker:*",
                    "lambda:*",
                    "application-autoscaling:*",
                    "cloudwatch:*Alarm*",
                ],
                "Resource": [
                    f"arn:aws:sagemaker:{region}:{acct}:*/{n['runtime_pattern']}",
                    f"arn:aws:lambda:{region}:{acct}:function:{n['runtime_pattern']}",
                    f"arn:aws:application-autoscaling:{region}:{acct}:scalable-target/*",
                    f"arn:aws:cloudwatch:{region}:{acct}:alarm:*{n['runtime_pattern']}",
                ],
            },
            {
                # Decommission: after cleanupLocation verifies an empty registry, the
                # agent empties the location's buckets (every version) and repository.
                "Sid": "EmptyForDecommission",
                "Effect": "Allow",
                "Action": [
                    "s3:ListBucket",
                    "s3:ListBucketVersions",
                    "s3:DeleteObject",
                    "s3:DeleteObjectVersion",
                ],
                "Resource": [artifact_bucket, f"{artifact_bucket}/*", io_bucket, f"{io_bucket}/*"],
            },
            {
                "Sid": "EmptyRepositoryForDecommission",
                "Effect": "Allow",
                "Action": ["ecr:ListImages", "ecr:BatchDeleteImage"],
                "Resource": f"arn:aws:ecr:{region}:{acct}:repository/{n['repository']}",
            },
            {
                # The health probe checks the gateway's shape: reads only.
                "Sid": "ProbeGateway",
                "Effect": "Allow",
                "Action": [
                    "lambda:GetFunctionConcurrency",
                    "lambda:GetFunctionUrlConfig",
                    "lambda:GetPolicy",
                ],
                "Resource": f"arn:aws:lambda:{region}:{acct}:function:{n['gateway_function']}",
            },
            {
                "Sid": "PassRuntimeRoles",
                "Effect": "Allow",
                "Action": "iam:PassRole",
                "Resource": runtime_roles,
            },
            {
                # The driver's reads that have no resource-level scope.
                "Sid": "DriverReads",
                "Effect": "Allow",
                "Action": [
                    "sagemaker:ListEndpoints",
                    "application-autoscaling:Describe*",
                    "cloudwatch:DescribeAlarms",
                    # The driver checks an existing alarm's ownership tags before it updates
                    # it (found live on a canary upgrade during release testing).
                    "cloudwatch:ListTagsForResource",
                    "cloudwatch:GetMetricStatistics",
                    # Endpoint quotas for previews, read by quotaCheck.
                    "servicequotas:ListServiceQuotas",
                    "ec2:DescribeVpcs",
                    "ec2:DescribeSubnets",
                    "ec2:DescribeSecurityGroups",
                ],
                "Resource": "*",
            },
            {
                # Replica verification: the digest in its own repository, and the
                # copied bundle objects and manifest in its own artifact bucket.
                "Sid": "VerifyReplicas",
                "Effect": "Allow",
                "Action": [
                    "ecr:DescribeImages",
                    "s3:GetObject",
                    "s3:GetObjectVersion",
                    "s3:GetObjectAttributes",
                    "s3:GetObjectVersionAttributes",
                    "s3:ListBucket",
                ],
                "Resource": [repository_arn, artifact_bucket, f"{artifact_bucket}/models/*"],
            },
            {
                # Decommission: detached runtime endpoint interfaces in its own subnets.
                "Sid": "ReleaseEndpointInterfaces",
                "Effect": "Allow",
                "Action": "ec2:DeleteNetworkInterface",
                "Resource": f"arn:aws:ec2:{region}:{acct}:network-interface/*",
                "Condition": {
                    "ArnEquals": {
                        "ec2:Subnet": [
                            {"Fn::Sub": f"arn:aws:ec2:{region}:{acct}:subnet/${{IsolatedSubnet0}}"},
                            {"Fn::Sub": f"arn:aws:ec2:{region}:{acct}:subnet/${{IsolatedSubnet1}}"},
                        ]
                    }
                },
            },
            {
                "Sid": "DescribeInterfaces",
                "Effect": "Allow",
                "Action": "ec2:DescribeNetworkInterfaces",
                "Resource": "*",
            },
            {
                # Application Auto Scaling checks the caller's alarm permissions with no
                # resource, so alarm-ARN grants are refused (as for home's deploy worker; found
                # live on the first scaling target in loc-euw1-test).
                "Sid": "ScalingAlarmsOnBehalf",
                "Effect": "Allow",
                "Action": ["cloudwatch:PutMetricAlarm", "cloudwatch:DeleteAlarms"],
                "Resource": "*",
            },
            {
                "Sid": "EndpointScalingOnBehalf",
                "Effect": "Allow",
                "Action": "sagemaker:UpdateEndpointWeightsAndCapacities",
                "Resource": f"arn:aws:sagemaker:{region}:{acct}:endpoint/{n['runtime_pattern']}",
            },
        ],
        "Location agent: applies desired state and signs status",
    )
    resources["GatewayRole"] = role(
        n["gateway_role"],
        service("lambda.amazonaws.com"),
        [
            logs,
            {
                "Sid": "Jobs",
                "Effect": "Allow",
                "Action": ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"],
                "Resource": jobs_table,
            },
            {
                "Sid": "Io",
                "Effect": "Allow",
                "Action": [
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:PutObjectTagging",
                    "s3:AbortMultipartUpload",
                ],
                "Resource": f"{io_bucket}/{IO_PREFIX}*",
            },
            {
                # An output that does not exist yet must read as NoSuchKey, the "still running"
                # answer, not AccessDenied (found live on the first status poll in loc-euw1-test).
                "Sid": "IoList",
                "Effect": "Allow",
                "Action": "s3:ListBucket",
                "Resource": io_bucket,
                "Condition": {"StringLike": {"s3:prefix": f"{IO_PREFIX}*"}},
            },
            {
                # The gateway runs in the isolated subnets: Lambda creates its network
                # interfaces as this role (what AWSLambdaVPCAccessExecutionRole grants).
                "Sid": "VpcNetworkInterfaces",
                "Effect": "Allow",
                "Action": [
                    "ec2:CreateNetworkInterface",
                    "ec2:DescribeNetworkInterfaces",
                    "ec2:DescribeSubnets",
                    "ec2:DeleteNetworkInterface",
                    "ec2:AssignPrivateIpAddresses",
                    "ec2:UnassignPrivateIpAddresses",
                ],
                "Resource": "*",
            },
            {
                "Sid": "InvokeRuntime",
                "Effect": "Allow",
                "Action": ["sagemaker:InvokeEndpointAsync", "lambda:InvokeFunction"],
                "Resource": [
                    f"arn:aws:sagemaker:{region}:{acct}:endpoint/{n['runtime_pattern']}",
                    f"arn:aws:lambda:{region}:{acct}:function:{n['runtime_pattern']}",
                ],
            },
        ],
        "Location gateway: home Models Service calls it with lambda:InvokeFunction",
    )
    resources["StatusDeliveryRole"] = role(
        n["status_delivery_role"],
        service(
            "events.amazonaws.com",
            StringEquals={"aws:SourceAccount": acct},
            ArnEquals={
                "aws:SourceArn": f"arn:aws:events:{region}:{acct}:rule/{n['events_bus']}/{n['status_rule']}"
            },
        ),
        [
            {
                "Sid": "DeliverStatus",
                "Effect": "Allow",
                "Action": "events:PutEvents",
                "Resource": i.home_status_bus_arn,
            }
        ],
        "Forwards signed status to home modelctl-status",
    )
    runtime_io = [
        {
            "Sid": "Io",
            "Effect": "Allow",
            "Action": [
                "s3:GetObject",
                "s3:PutObject",
                "s3:PutObjectTagging",
                "s3:AbortMultipartUpload",
            ],
            "Resource": f"{io_bucket}/{IO_PREFIX}*",
        },
        {
            "Sid": "Artifacts",
            "Effect": "Allow",
            "Action": ["s3:GetObject", "s3:GetObjectVersion"],
            "Resource": f"{artifact_bucket}/*",
        },
        {
            # SageMaker lists an S3Prefix ModelDataSource before it downloads it; without this
            # the endpoint fails (found live: the first endpoint in loc-euw1-test).
            "Sid": "ListArtifacts",
            "Effect": "Allow",
            "Action": "s3:ListBucket",
            "Resource": artifact_bucket,
            "Condition": {"StringLike": {"s3:prefix": "models/*"}},
        },
        {
            "Sid": "Pull",
            "Effect": "Allow",
            "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"],
            "Resource": f"arn:aws:ecr:{region}:{acct}:repository/{n['repository']}",
        },
        {
            "Sid": "PullToken",
            "Effect": "Allow",
            "Action": "ecr:GetAuthorizationToken",
            "Resource": "*",
        },
        logs,
    ]
    topics = [
        f"arn:aws:sns:{region}:{acct}:{n['success_topic']}",
        f"arn:aws:sns:{region}:{acct}:{n['failure_topic']}",
    ]
    resources["SageMakerExecRole"] = role(
        n["sagemaker_exec_role"],
        service("sagemaker.amazonaws.com"),
        [
            *runtime_io,
            {
                "Sid": "PublishAsyncTopics",
                "Effect": "Allow",
                "Action": "sns:Publish",
                "Resource": topics,
            },
            {
                # Endpoint containers log and publish metrics as this role.
                "Sid": "EndpointLogsAndMetrics",
                "Effect": "Allow",
                "Action": [
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "logs:DescribeLogStreams",
                ],
                "Resource": f"arn:aws:logs:{region}:{acct}:log-group:/aws/sagemaker/*",
            },
            {
                "Sid": "EndpointMetrics",
                "Effect": "Allow",
                "Action": "cloudwatch:PutMetricData",
                "Resource": "*",
            },
            {
                # VPC hosting: SageMaker creates the endpoint's interfaces as this role.
                "Sid": "VpcHostingEnis",
                "Effect": "Allow",
                "Action": [
                    "ec2:CreateNetworkInterface",
                    "ec2:CreateNetworkInterfacePermission",
                    "ec2:DeleteNetworkInterface",
                    "ec2:DeleteNetworkInterfacePermission",
                    "ec2:DescribeNetworkInterfaces",
                    "ec2:DescribeVpcs",
                    "ec2:DescribeVpcEndpoints",
                    "ec2:DescribeDhcpOptions",
                    "ec2:DescribeSubnets",
                    "ec2:DescribeSecurityGroups",
                ],
                "Resource": "*",
            },
        ],
        "sagemaker-async runtime role",
    )
    resources["LambdaExecRole"] = role(
        n["lambda_exec_role"],
        service("lambda.amazonaws.com"),
        runtime_io,
        "lambda-container runtime role",
    )

    # ── KMS ───────────────────────────────────────────────────────────────
    admin = {
        "Sid": "Administer",
        "Effect": "Allow",
        "Principal": {"AWS": i.deployer_role_arn},
        "Action": [
            "kms:Create*",
            "kms:Describe*",
            "kms:Enable*",
            "kms:List*",
            "kms:Put*",
            "kms:Update*",
            "kms:Revoke*",
            "kms:Disable*",
            "kms:Get*",
            "kms:Delete*",
            "kms:TagResource",
            "kms:UntagResource",
            "kms:ScheduleKeyDeletion",
            "kms:CancelKeyDeletion",
        ],
        "Resource": "*",
    }

    def data_key(users: list[str], description: str, *via: str) -> dict[str, Any]:
        services = [f"{v}.{region}.amazonaws.com" for v in via]
        return {
            "Type": "AWS::KMS::Key",
            "Properties": {
                "Description": description,
                "EnableKeyRotation": True,
                "PendingWindowInDays": 7,
                "KeyPolicy": _doc(
                    admin,
                    {
                        "Sid": "UseThroughService",
                        "Effect": "Allow",
                        "Principal": {"AWS": users},
                        "Action": ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
                        "Resource": "*",
                        "Condition": {"StringEquals": {"kms:ViaService": services}},
                    },
                    {
                        "Sid": "UseByLaterRuntimeRoles",
                        "Effect": "Allow",
                        "Principal": {"AWS": root},
                        "Action": ["kms:Decrypt", "kms:GenerateDataKey*", "kms:DescribeKey"],
                        "Resource": "*",
                        "Condition": {
                            "StringEquals": {"kms:ViaService": services},
                            "ArnLike": {"aws:PrincipalArn": pattern},
                        },
                    },
                ),
                "Tags": tags,
            },
            "DependsOn": ["SageMakerExecRole", "LambdaExecRole", "GatewayRole"],
        }

    resources["ArtifactsKey"] = data_key(
        [*runtime_roles, agent_role], "Location model artifacts", "s3"
    )
    resources["ArtifactsKey"]["DependsOn"] = [*resources["ArtifactsKey"]["DependsOn"], "AgentRole"]
    # The home replicator writes bundle objects through S3 under models/ only.
    resources["ArtifactsKey"]["Properties"]["KeyPolicy"]["Statement"].append(
        {
            "Sid": "ReplicatorWritesBundles",
            "Effect": "Allow",
            "Principal": {"AWS": replicator},
            "Action": ["kms:GenerateDataKey", "kms:Decrypt"],
            "Resource": "*",
            "Condition": {
                "StringEquals": {"kms:ViaService": f"s3.{region}.amazonaws.com"},
                "StringLike": {"kms:EncryptionContext:aws:s3:arn": f"{artifact_bucket}/models/*"},
            },
        }
    )
    # SNS too: the async success and failure topics are encrypted with it.
    resources["IoKey"] = data_key(
        [*runtime_roles, gateway_role], "Location modelctl-io", "s3", "sns"
    )
    resources["IoKey"]["Properties"]["KeyPolicy"]["Statement"].append(
        {
            "Sid": "AgentDescribes",
            "Effect": "Allow",
            "Principal": {"AWS": agent_role},
            "Action": "kms:DescribeKey",
            "Resource": "*",
        }
    )
    resources["IoKey"]["Properties"]["KeyPolicy"]["Statement"] += [
        {
            "Sid": "BrokerEncryptsInputs",
            "Effect": "Allow",
            "Principal": {"AWS": broker},
            "Action": ["kms:GenerateDataKey", "kms:Encrypt"],
            "Resource": "*",
            "Condition": {
                "StringEquals": {"kms:ViaService": f"s3.{region}.amazonaws.com"},
                "StringLike": {
                    "kms:EncryptionContext:aws:s3:arn": f"{io_bucket}/{IO_PREFIX}*/input/*"
                },
            },
        },
        {
            "Sid": "BrokerDecryptsOutputs",
            "Effect": "Allow",
            "Principal": {"AWS": broker},
            "Action": ["kms:Decrypt"],
            "Resource": "*",
            "Condition": {
                "StringEquals": {"kms:ViaService": f"s3.{region}.amazonaws.com"},
                "StringLike": {
                    # SageMaker writes results under async-output/results/, the same prefix
                    # BrokerReadsOutputs grants on the bucket.
                    "kms:EncryptionContext:aws:s3:arn": (
                        f"{io_bucket}/{IO_PREFIX}*/async-output/results/*"
                    )
                },
            },
        },
    ]
    resources["IoKey"]["DependsOn"] = [*resources["IoKey"]["DependsOn"], "AgentRole"]
    resources["EcrKey"] = data_key(runtime_roles, "Location modelctl-images", "ecr")
    resources["SigningKey"] = {
        "Type": "AWS::KMS::Key",
        "Properties": {
            "Description": "Signs location status envelopes",
            "KeySpec": "ECC_NIST_P256",
            "KeyUsage": "SIGN_VERIFY",
            "PendingWindowInDays": 7,
            "KeyPolicy": _doc(
                admin,
                {
                    "Sid": "AgentSigns",
                    "Effect": "Allow",
                    "Principal": {"AWS": agent_role},
                    "Action": "kms:Sign",
                    "Resource": "*",
                },
                {
                    "Sid": "OnlyTheAgentSigns",
                    "Effect": "Deny",
                    "Principal": "*",
                    "Action": "kms:Sign",
                    "Resource": "*",
                    "Condition": {"ArnNotEquals": {"aws:PrincipalArn": agent_role}},
                },
                {
                    "Sid": "HomeReadsThePublicKey",
                    "Effect": "Allow",
                    "Principal": {"AWS": [location_manager, i.deployer_role_arn, agent_role]},
                    "Action": ["kms:GetPublicKey", "kms:DescribeKey"],
                    "Resource": "*",
                },
            ),
            "Tags": tags,
        },
        "DependsOn": ["AgentRole"],
    }

    # Key grants, as separate policies: the keys' policies name the roles, so the roles cannot
    # reference the keys in their own inline policies without a dependency cycle.
    def grants(roles: list[str], statements: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "Type": "AWS::IAM::Policy",
            "Properties": {
                "PolicyName": "location-keys",
                "Roles": [ref(r) for r in roles],
                "PolicyDocument": _doc(*statements),
            },
        }

    io_key_use = kms_s3("IoKey", io_bucket, ["kms:GenerateDataKey", "kms:Decrypt"])
    artifacts_key_use = {
        "Sid": "ArtifactsKey",
        "Effect": "Allow",
        "Action": "kms:Decrypt",
        "Resource": att("ArtifactsKey"),
        "Condition": {"StringEquals": {"kms:ViaService": f"s3.{region}.amazonaws.com"}},
    }
    resources["AgentKeyGrants"] = grants(
        ["AgentRole"],
        [
            {
                "Sid": "Sign",
                "Effect": "Allow",
                "Action": ["kms:Sign", "kms:GetPublicKey"],
                "Resource": att("SigningKey"),
            },
            {
                # CreateEndpointConfig names the I/O key for async outputs.
                "Sid": "DescribeIoKey",
                "Effect": "Allow",
                "Action": "kms:DescribeKey",
                "Resource": att("IoKey"),
            },
        ],
    )
    resources["GatewayKeyGrants"] = grants(["GatewayRole"], [io_key_use])
    resources["RuntimeKeyGrants"] = grants(
        ["SageMakerExecRole", "LambdaExecRole"], [io_key_use, artifacts_key_use]
    )
    resources["SigningKeyAlias"] = {
        "Type": "AWS::KMS::Alias",
        "Properties": {"AliasName": n["signing_alias"], "TargetKeyId": ref("SigningKey")},
    }

    # ── Buckets ─────────────────────────────────────────────
    def bucket(name: str, key: str, lifecycle: list[dict[str, Any]]) -> dict[str, Any]:
        return {
            "Type": "AWS::S3::Bucket",
            "Properties": {
                "BucketName": name,
                "VersioningConfiguration": {"Status": "Enabled"},
                "OwnershipControls": {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]},
                "PublicAccessBlockConfiguration": {
                    "BlockPublicAcls": True,
                    "BlockPublicPolicy": True,
                    "IgnorePublicAcls": True,
                    "RestrictPublicBuckets": True,
                },
                "BucketEncryption": {
                    "ServerSideEncryptionConfiguration": [
                        {
                            "ServerSideEncryptionByDefault": {
                                "SSEAlgorithm": "aws:kms",
                                "KMSMasterKeyID": att(key),
                            },
                            "BucketKeyEnabled": False,
                        }
                    ]
                },
                "LifecycleConfiguration": {"Rules": lifecycle},
                "Tags": tags,
            },
        }

    housekeeping = [
        {
            "Id": "noncurrent",
            "Status": "Enabled",
            "NoncurrentVersionExpiration": {"NoncurrentDays": 1},
        },
        {
            "Id": "multipart",
            "Status": "Enabled",
            "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1},
        },
    ]
    resources["ArtifactBucket"] = bucket(n["artifact_bucket"], "ArtifactsKey", housekeeping)
    resources["IoBucket"] = bucket(
        n["io_bucket"],
        "IoKey",
        [
            # Tag-filtered, not a prefix wildcard: lifecycle prefixes cannot match models-io/*/tmp/.
            {"Id": "ttl-7d", "Status": "Enabled", "TagFilters": [TTL_TAG], "ExpirationInDays": 7},
            *housekeeping,
        ],
    )

    def bucket_policy(
        bucket_logical: str, arn: str, key: str, grants: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return {
            "Type": "AWS::S3::BucketPolicy",
            "Properties": {
                "Bucket": ref(bucket_logical),
                "PolicyDocument": _doc(
                    {
                        "Sid": "DenyInsecureTransport",
                        "Effect": "Deny",
                        "Principal": "*",
                        "Action": "s3:*",
                        "Resource": [arn, f"{arn}/*"],
                        "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                    },
                    {
                        "Sid": "DenyOtherKeys",
                        "Effect": "Deny",
                        "Principal": "*",
                        "Action": "s3:PutObject",
                        "Resource": f"{arn}/*",
                        "Condition": {
                            "StringNotEqualsIfExists": {
                                "s3:x-amz-server-side-encryption-aws-kms-key-id": att(key)
                            }
                        },
                    },
                    *grants,
                ),
            },
        }

    io_rw = [
        "s3:GetObject",
        "s3:PutObject",
        "s3:PutObjectTagging",
        "s3:AbortMultipartUpload",
        "s3:ListMultipartUploadParts",
    ]
    resources["IoBucketPolicy"] = bucket_policy(
        "IoBucket",
        io_bucket,
        "IoKey",
        [
            {
                "Sid": "GatewayAndRuntime",
                "Effect": "Allow",
                "Principal": {"AWS": [gateway_role, *runtime_roles]},
                "Action": io_rw,
                "Resource": f"{io_bucket}/{IO_PREFIX}*",
            },
            {
                "Sid": "LaterRuntimeRoles",
                "Effect": "Allow",
                "Principal": {"AWS": root},
                "Action": io_rw,
                "Resource": f"{io_bucket}/{IO_PREFIX}*",
                "Condition": {"ArnLike": {"aws:PrincipalArn": pattern}},
            },
            {
                # The broker writes a job's input only under its input/ prefix and
                # only with the 7-day TTL tag the lifecycle rule expires.
                "Sid": "BrokerWritesInputs",
                "Effect": "Allow",
                "Principal": {"AWS": broker},
                "Action": ["s3:PutObject", "s3:PutObjectTagging"],
                "Resource": f"{io_bucket}/{IO_PREFIX}*/input/*",
                "Condition": {"StringEquals": {"s3:RequestObjectTag/medialake:ttl": "7d"}},
            },
            {
                # Job results the endpoint wrote (``<ioId>/async-output/results/<jobId>/``),
                # copied home when larger than the gateway's fetch.
                "Sid": "BrokerReadsOutputs",
                "Effect": "Allow",
                "Principal": {"AWS": broker},
                "Action": ["s3:GetObject"],
                "Resource": f"{io_bucket}/{IO_PREFIX}*/async-output/results/*",
            },
        ],
    )
    resources["ArtifactBucketPolicy"] = bucket_policy(
        "ArtifactBucket",
        artifact_bucket,
        "ArtifactsKey",
        [
            {
                "Sid": "RuntimeRead",
                "Effect": "Allow",
                "Principal": {"AWS": runtime_roles},
                "Action": ["s3:GetObject", "s3:GetObjectVersion"],
                "Resource": f"{artifact_bucket}/*",
            },
            {
                "Sid": "RuntimeList",
                "Effect": "Allow",
                "Principal": {"AWS": runtime_roles},
                "Action": "s3:ListBucket",
                "Resource": artifact_bucket,
                "Condition": {"StringLike": {"s3:prefix": "models/*"}},
            },
            {
                "Sid": "LaterRuntimeRolesRead",
                "Effect": "Allow",
                "Principal": {"AWS": root},
                "Action": ["s3:GetObject", "s3:GetObjectVersion"],
                "Resource": f"{artifact_bucket}/*",
                "Condition": {"ArnLike": {"aws:PrincipalArn": pattern}},
            },
            {
                "Sid": "ReplicatorWritesBundles",
                "Effect": "Allow",
                "Principal": {"AWS": replicator},
                # GetObjectVersion: the multipart re-hash reads the landed version.
                "Action": [
                    "s3:GetObject",
                    "s3:GetObjectVersion",
                    "s3:PutObject",
                    "s3:AbortMultipartUpload",
                    "s3:ListMultipartUploadParts",
                    "s3:GetObjectAttributes",
                ],
                "Resource": f"{artifact_bucket}/models/*",
            },
            {
                # Lets a missing key read as NotFound rather than AccessDenied. No s3:prefix
                # condition: a HeadObject or GetObjectAttributes request carries no prefix, so
                # the condition would never match and a missing key would read as AccessDenied.
                "Sid": "ReplicatorListsBundles",
                "Effect": "Allow",
                "Principal": {"AWS": replicator},
                "Action": "s3:ListBucket",
                "Resource": artifact_bucket,
            },
        ],
    )

    # ── Image repository: pull for runtime, push for the location role's replicate-image
    #    session only; never the home replicator itself ────────────
    pull = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources["ImagesRepository"] = {
        "Type": "AWS::ECR::Repository",
        "Properties": {
            "RepositoryName": n["repository"],
            "ImageTagMutability": "IMMUTABLE",
            "ImageScanningConfiguration": {"ScanOnPush": True},
            "EncryptionConfiguration": {"EncryptionType": "KMS", "KmsKey": att("EcrKey")},
            "EmptyOnDelete": True,
            "RepositoryPolicyText": _doc(
                {
                    "Sid": "RuntimePull",
                    "Effect": "Allow",
                    "Principal": {"AWS": runtime_roles},
                    "Action": pull,
                },
                {
                    "Sid": "LaterRuntimeRolesPull",
                    "Effect": "Allow",
                    "Principal": {"AWS": root},
                    "Action": pull,
                    "Condition": {"ArnLike": {"aws:PrincipalArn": pattern}},
                },
                {
                    "Sid": "LambdaPull",
                    "Effect": "Allow",
                    "Principal": {"Service": "lambda.amazonaws.com"},
                    "Action": pull,
                    "Condition": {
                        "StringEquals": {"aws:SourceAccount": acct},
                        "ArnLike": {
                            "aws:SourceArn": f"arn:aws:lambda:{region}:{acct}:function:{n['runtime_pattern']}"
                        },
                    },
                },
                {
                    "Sid": "LocationRolePushesReplicas",
                    "Effect": "Allow",
                    "Principal": {"AWS": role_arn(n["location_role"])},
                    "Action": [
                        "ecr:BatchCheckLayerAvailability",
                        "ecr:InitiateLayerUpload",
                        "ecr:UploadLayerPart",
                        "ecr:CompleteLayerUpload",
                        "ecr:PutImage",
                        "ecr:DescribeImages",
                        "ecr:BatchGetImage",
                    ],
                    "Condition": replicating,
                },
            ),
            "Tags": tags,
        },
        # The policy names the location role, which must exist first.
        "DependsOn": ["ModelLocationRole"],
    }

    # ── Async notification topics (the driver names them on every endpoint) ──
    for logical, key, label in (
        ("AsyncSuccessTopic", "success_topic", "success"),
        ("AsyncFailureTopic", "failure_topic", "failure"),
    ):
        resources[logical] = {
            "Type": "AWS::SNS::Topic",
            "Properties": {
                "TopicName": n[key],
                "DisplayName": f"Model runtime async inference {label}",
                "KmsMasterKeyId": att("IoKey"),
                "Tags": tags,
            },
        }

    # ── Local tables ──────────────────────────────────────────────────────
    def table(name: str, ttl: bool = False) -> dict[str, Any]:
        props: dict[str, Any] = {
            "TableName": name,
            "BillingMode": "PAY_PER_REQUEST",
            "KeySchema": [
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            "AttributeDefinitions": [
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            "PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True},
            "SSESpecification": {"SSEEnabled": True},
            "Tags": tags,
        }
        if ttl:
            props["TimeToLiveSpecification"] = {"AttributeName": "ttl", "Enabled": True}
        return {"Type": "AWS::DynamoDB::Table", "Properties": props}

    resources["DesiredTable"] = table(n["desired_table"])
    resources["JobsTable"] = table(n["jobs_table"], ttl=True)
    resources["RegistryTable"] = table(n["registry_table"])

    # ── Status events: local bus → home modelctl-status ───────────────────
    resources["EventsBus"] = {
        "Type": "AWS::Events::EventBus",
        "Properties": {"Name": n["events_bus"], "Tags": tags},
    }
    resources["StatusForwardRule"] = {
        "Type": "AWS::Events::Rule",
        "Properties": {
            "Name": n["status_rule"],
            "EventBusName": ref("EventsBus"),
            "EventPattern": {"source": [STATUS_SOURCE], "detail-type": list(MODEL_DETAIL_TYPES)},
            "State": "ENABLED",
            "Targets": [
                {
                    "Id": "home-status",
                    "Arn": i.home_status_bus_arn,
                    "RoleArn": att("StatusDeliveryRole"),
                }
            ],
        },
    }

    # ── Network (managed profile) ─────────────────────────────────────────
    resources["Vpc"] = {
        "Type": "AWS::EC2::VPC",
        "Properties": {
            "CidrBlock": i.vpc_cidr,
            "EnableDnsSupport": True,
            "EnableDnsHostnames": True,
            "Tags": tags,
        },
    }
    for idx in (0, 1):
        resources[f"IsolatedSubnet{idx}"] = {
            "Type": "AWS::EC2::Subnet",
            "Properties": {
                "VpcId": ref("Vpc"),
                "AvailabilityZone": {"Fn::Select": [idx, {"Fn::GetAZs": ""}]},
                "CidrBlock": {"Fn::Select": [idx, {"Fn::Cidr": [i.vpc_cidr, 2, 8]}]},
                "MapPublicIpOnLaunch": False,
                "Tags": tags,
            },
        }
        resources[f"IsolatedRouteTable{idx}"] = {
            "Type": "AWS::EC2::RouteTable",
            "Properties": {"VpcId": ref("Vpc"), "Tags": tags},
        }
        resources[f"IsolatedSubnet{idx}Routes"] = {
            "Type": "AWS::EC2::SubnetRouteTableAssociation",
            "Properties": {
                "SubnetId": ref(f"IsolatedSubnet{idx}"),
                "RouteTableId": ref(f"IsolatedRouteTable{idx}"),
            },
        }
    resources["S3Endpoint"] = {
        "Type": "AWS::EC2::VPCEndpoint",
        "Properties": {
            "VpcId": ref("Vpc"),
            "ServiceName": f"com.amazonaws.{region}.s3",
            "VpcEndpointType": "Gateway",
            "RouteTableIds": [ref("IsolatedRouteTable0"), ref("IsolatedRouteTable1")],
            "PolicyDocument": _doc(
                {
                    "Sid": "LocationBucketsOnly",
                    "Effect": "Allow",
                    "Principal": "*",
                    "Action": "s3:*",
                    "Resource": [
                        artifact_bucket,
                        f"{artifact_bucket}/*",
                        io_bucket,
                        f"{io_bucket}/*",
                    ],
                }
            ),
        },
    }
    resources["ModelSecurityGroup"] = {
        "Type": "AWS::EC2::SecurityGroup",
        "Properties": {
            "GroupDescription": "Runtime models - egress only to S3 over TLS",
            "VpcId": ref("Vpc"),
            "SecurityGroupEgress": [
                {
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                    "DestinationPrefixListId": i.s3_prefix_list_id,
                }
            ],
            "Tags": tags,
        },
    }

    # ── SageMaker runtime for the gateway: an interface endpoint, reachable only
    #    from the gateway's own security group, allowing only async invocation ──
    resources["GatewaySecurityGroup"] = {
        "Type": "AWS::EC2::SecurityGroup",
        "Properties": {
            "GroupDescription": "Location gateway - S3 and the SageMaker runtime endpoint only",
            "VpcId": ref("Vpc"),
            "SecurityGroupEgress": [
                {
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                    "DestinationPrefixListId": i.s3_prefix_list_id,
                }
            ],
            "Tags": tags,
        },
    }
    resources["RuntimeEndpointSecurityGroup"] = {
        "Type": "AWS::EC2::SecurityGroup",
        "Properties": {
            "GroupDescription": "SageMaker runtime interface endpoint - TLS from the gateway",
            "VpcId": ref("Vpc"),
            "SecurityGroupIngress": [
                {
                    "IpProtocol": "tcp",
                    "FromPort": 443,
                    "ToPort": 443,
                    "SourceSecurityGroupId": att("GatewaySecurityGroup", "GroupId"),
                }
            ],
            # No egress: an explicit loopback rule replaces the default allow-all.
            "SecurityGroupEgress": [{"IpProtocol": "-1", "CidrIp": "127.0.0.1/32"}],
            "Tags": tags,
        },
    }
    resources["GatewayToRuntimeEndpoint"] = {
        "Type": "AWS::EC2::SecurityGroupEgress",
        "Properties": {
            "GroupId": att("GatewaySecurityGroup", "GroupId"),
            "IpProtocol": "tcp",
            "FromPort": 443,
            "ToPort": 443,
            "DestinationSecurityGroupId": att("RuntimeEndpointSecurityGroup", "GroupId"),
        },
    }
    resources["SageMakerRuntimeEndpoint"] = {
        "Type": "AWS::EC2::VPCEndpoint",
        "Properties": {
            "VpcId": ref("Vpc"),
            "ServiceName": f"com.amazonaws.{region}.sagemaker.runtime",
            "VpcEndpointType": "Interface",
            "PrivateDnsEnabled": True,
            "SubnetIds": [ref("IsolatedSubnet0"), ref("IsolatedSubnet1")],
            "SecurityGroupIds": [att("RuntimeEndpointSecurityGroup", "GroupId")],
            "PolicyDocument": _doc(
                {
                    "Sid": "AsyncInvokeRuntimeEndpointsOnly",
                    "Effect": "Allow",
                    "Principal": "*",
                    "Action": "sagemaker:InvokeEndpointAsync",
                    "Resource": (
                        f"arn:aws:sagemaker:{region}:{acct}:endpoint/{n['runtime_pattern']}"
                    ),
                }
            ),
        },
    }

    # ── Agent and gateway functions (second apply, once their code is staged) ──
    outputs: dict[str, Any] = {}
    if i.code is not None:
        if i.code.bucket != n["code_bucket"] or not all(
            k.startswith(CODE_PREFIX)
            for k in (i.code.agent_key, i.code.gateway_key, i.code.runtime_key)
            if k is not None
        ):
            raise StateError(
                ErrorCode.PLACEMENT_INVALID,
                f"location code must be under {CODE_PREFIX} in {n['code_bucket']}",
            )
        vpc = {
            "SubnetIds": [ref("IsolatedSubnet0"), ref("IsolatedSubnet1")],
            "SecurityGroupIds": [ref("ModelSecurityGroup")],
        }

        def function(
            name: str, role_logical: str, key: str, handler: str, reserved: int, env: dict[str, Any]
        ) -> dict[str, Any]:
            return {
                "Type": "AWS::Lambda::Function",
                "Properties": {
                    "FunctionName": name,
                    "Runtime": LAMBDA_RUNTIME,
                    "Architectures": [LAMBDA_ARCHITECTURE],
                    "Handler": handler,
                    "Role": att(role_logical),
                    "Code": {"S3Bucket": i.code.bucket, "S3Key": key},
                    "Timeout": 60,
                    "MemorySize": 512,
                    "ReservedConcurrentExecutions": reserved,
                    "Environment": {"Variables": env},
                    "Tags": tags,
                },
            }

        env = {
            "LOCATION_ID": i.location_id,
            "JOBS_TABLE": ref("JobsTable"),
            "DESIRED_TABLE": ref("DesiredTable"),
            "REGISTRY_TABLE": ref("RegistryTable"),
            "IO_BUCKET": ref("IoBucket"),
        }
        resources["AgentFunction"] = function(
            n["agent_function"],
            "AgentRole",
            i.code.agent_key,
            AGENT_HANDLER,
            AGENT_RESERVED_CONCURRENCY,
            {
                **env,
                "SIGNING_KEY_ID": ref("SigningKey"),
                "EVENTS_BUS": ref("EventsBus"),
                "GATEWAY_FUNCTION": n["gateway_function"],
                "ARTIFACT_BUCKET": ref("ArtifactBucket"),
                "IMAGES_REPOSITORY": ref("ImagesRepository"),
                "HOME_INVOKER_ROLE_ARN": i.home_invoker_role_arn,
            },
        )
        if i.code.runtime_key is not None:
            resources["RuntimeLayer"] = {
                "Type": "AWS::Lambda::LayerVersion",
                "Properties": {
                    "LayerName": n["runtime_layer"],
                    "Description": "Runtime-model drivers for the location agent (design 21.5)",
                    "Content": {"S3Bucket": i.code.bucket, "S3Key": i.code.runtime_key},
                    "CompatibleRuntimes": [LAMBDA_RUNTIME],
                    "CompatibleArchitectures": [LAMBDA_ARCHITECTURE],
                },
            }
            agent = resources["AgentFunction"]["Properties"]
            agent["Layers"] = [POWERTOOLS_LAYER.format(region=region), ref("RuntimeLayer")]
            agent["MemorySize"] = 1024
            agent["Timeout"] = 300
            agent["Environment"]["Variables"].update(
                {
                    # sagemaker-async settings (drivers/sagemaker_async/settings.py ENV).
                    "MODELCTL_EXEC_ROLE_ARN": att("SageMakerExecRole"),
                    "MODEL_SUBNET_IDS": {
                        "Fn::Join": [",", [ref("IsolatedSubnet0"), ref("IsolatedSubnet1")]]
                    },
                    "MODEL_SECURITY_GROUP_ID": att("ModelSecurityGroup", "GroupId"),
                    "MODELCTL_ASYNC_SUCCESS_TOPIC_ARN": ref("AsyncSuccessTopic"),
                    "MODELCTL_ASYNC_FAILURE_TOPIC_ARN": ref("AsyncFailureTopic"),
                    "MODELCTL_IO_BUCKET": ref("IoBucket"),
                    "MODELCTL_KMS_KEY_ARN": att("IoKey"),
                    "MODELCTL_IO_ROOT": DRIVER_IO_ROOT,
                    "RESOURCE_PREFIX": i.prefix,
                    "ENVIRONMENT": i.environment,
                    # The drivers' registry rows go to the location's own registry table.
                    "MODELS_RUNTIME_TABLE_NAME": ref("RegistryTable"),
                    "POWERTOOLS_SERVICE_NAME": "modelctl-agent",
                }
            )
        resources["GatewayFunction"] = function(
            n["gateway_function"],
            "GatewayRole",
            i.code.gateway_key,
            GATEWAY_HANDLER,
            GATEWAY_RESERVED_CONCURRENCY,
            env,
        )
        resources["GatewayFunction"]["Properties"]["VpcConfig"] = {
            **vpc,
            "SecurityGroupIds": [ref("GatewaySecurityGroup")],
        }
        resources["GatewayFunction"]["Properties"]["Environment"]["Variables"].update(
            {
                "IO_KEY_ARN": att("IoKey"),
                "RUNTIME_ENDPOINT_PREFIX": f"{i.prefix}-{i.environment}-model-",
            }
        )
        resources["GatewayFunction"]["DependsOn"] = ["SageMakerRuntimeEndpoint"]
        resources["GatewayInvokeByHome"] = {
            "Type": "AWS::Lambda::Permission",
            "Properties": {
                "FunctionName": ref("GatewayFunction"),
                "Action": "lambda:InvokeFunction",
                "Principal": i.home_invoker_role_arn,
            },
        }
        # Re-emit every stream every 15 minutes, so status converges.
        resources["AgentReemitRule"] = {
            "Type": "AWS::Events::Rule",
            "Properties": {
                "Name": n["reemit_rule"],
                "ScheduleExpression": "rate(15 minutes)",
                "State": "ENABLED",
                "Targets": [{"Id": "agent", "Arn": att("AgentFunction")}],
            },
        }
        resources["AgentReemitPermission"] = {
            "Type": "AWS::Lambda::Permission",
            "Properties": {
                "FunctionName": ref("AgentFunction"),
                "Action": "lambda:InvokeFunction",
                "Principal": "events.amazonaws.com",
                "SourceArn": att("AgentReemitRule"),
            },
        }
        outputs["AgentFunctionName"] = {"Value": ref("AgentFunction")}
        outputs["GatewayFunctionName"] = {"Value": ref("GatewayFunction")}

    outputs.update(
        {
            "FoundationVersion": {"Value": FOUNDATION_VERSION},
            "LocationRoleArn": {"Value": att("ModelLocationRole")},
            "StatusDeliveryRoleArn": {"Value": att("StatusDeliveryRole")},
            "SigningKeyArn": {"Value": att("SigningKey")},
            "ArtifactBucketName": {"Value": ref("ArtifactBucket")},
            "IoBucketName": {"Value": ref("IoBucket")},
            "ImagesRepositoryName": {"Value": ref("ImagesRepository")},
            "ArtifactsKeyArn": {"Value": att("ArtifactsKey")},
            "IoKeyArn": {"Value": att("IoKey")},
            "EcrKeyArn": {"Value": att("EcrKey")},
            "VpcId": {"Value": ref("Vpc")},
            "SubnetIds": {
                "Value": {"Fn::Join": [",", [ref("IsolatedSubnet0"), ref("IsolatedSubnet1")]]}
            },
            "SecurityGroupId": {"Value": att("ModelSecurityGroup", "GroupId")},
        }
    )
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": f"Media Lake runtime-model location {i.location_id}, base foundation {FOUNDATION_VERSION}",
        "Resources": resources,
        "Outputs": outputs,
    }


def extension_from_outputs(outputs: Mapping[str, str]) -> dict[str, Any]:
    """The ``model_runtime`` extension fields a deployed foundation's outputs fill."""
    out: dict[str, Any] = {
        "location_role_arn": outputs["LocationRoleArn"],
        "status_delivery_role_arn": outputs["StatusDeliveryRoleArn"],
        "signing_key_arn": outputs["SigningKeyArn"],
        "artifact_bucket": outputs["ArtifactBucketName"],
        "io_bucket": outputs["IoBucketName"],
        "ecr_repository": outputs["ImagesRepositoryName"],
        "kms_key_arns": {
            "artifacts": outputs["ArtifactsKeyArn"],
            "io": outputs["IoKeyArn"],
            "ecr": outputs["EcrKeyArn"],
        },
        "foundation_version": outputs["FoundationVersion"],
    }
    if "AgentFunctionName" in outputs:
        out["agent_id"] = outputs["AgentFunctionName"]
    if "GatewayFunctionName" in outputs:
        out["gateway_id"] = outputs["GatewayFunctionName"]
    return out


def template_body(template: Mapping[str, Any]) -> str:
    """Compact JSON for ``CreateStack``/``UpdateStack`` ``TemplateBody`` (51,200-byte limit)."""
    return json.dumps(template, separators=(",", ":"), sort_keys=True)
