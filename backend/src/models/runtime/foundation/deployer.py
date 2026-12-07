"""Who may deploy a location's foundation, and with what.

The satellite's provisioning role never creates foundation resources itself. It starts the
``{prefix}-{env}-modelctl-foundation`` stack and passes a dedicated CloudFormation service role,
``{prefix}-{env}-modelctl-foundation-deployer``, which alone holds the permissions below. That role
trusts only ``cloudformation.amazonaws.com`` from the location account, and its permissions name
only the foundation's own resources (``{prefix}-{env}-modelctl-*``) plus the read and network
actions CloudFormation needs. It is also the KMS keys' administrator (the template's
``deployer_role_arn``).

The cross-account onboarding template (``config/workers/cf_template_generator``) creates the role in
a customer account when the ``models`` service is enabled, from a copy of these documents that a
test holds equal to this module. For a same-account location the home stack creates it.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "FOUNDATION_STACK",
    "deployer_policy",
    "deployer_role_name",
    "deployer_trust_policy",
    "foundation_stack_name",
    "provisioner_statements",
]

FOUNDATION_STACK = "foundation"
#: ``foundation.template.IAM_SUFFIXES`` role values; a test holds them equal.
_ROLE_SUFFIXES = ("location", "agent", "gateway", "status", "sm-exec", "fn-exec")


def foundation_stack_name(prefix: str, environment: str) -> str:
    return f"{prefix}-{environment}-modelctl-{FOUNDATION_STACK}"


def deployer_role_name(prefix: str, environment: str) -> str:
    return f"{prefix}-{environment}-modelctl-foundation-deployer"


def deployer_trust_policy(account: str) -> dict[str, Any]:
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Principal": {"Service": "cloudformation.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {"StringEquals": {"aws:SourceAccount": account}},
            }
        ],
    }


def deployer_policy(
    prefix: str, environment: str, account: str, home_region: str | None = None
) -> dict[str, Any]:
    """What CloudFormation may do as the deployer: the foundation's resources only.

    Region-wildcarded, because one role serves the account's locations in every region. When the
    account is home's, ``home_region`` adds a Deny there, so the deployer can never change home's
    own ``modelctl-*`` functions, tables or buses.
    """
    c = f"{prefix}-{environment}-modelctl"
    model = f"{prefix}-{environment}-model"
    # Only region-qualified foundation names (``{c}-<region>-<suffix>``), never home's own
    # ``{c}-*`` roles, which share the account when a location is in home's account.
    roles = [f"arn:aws:iam::{account}:role/{c}-??-*-?-{s}" for s in _ROLE_SUFFIXES]
    boundary = f"arn:aws:iam::{account}:policy/{c}-??-*-?-location-boundary"
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                # CloudFormation's resource handlers read back every attribute they manage (an
                # ECR repository update reads its lifecycle policy, S3 reads a dozen bucket
                # configurations). Reads only, on the foundation's own resources.
                "Sid": "ReadOwnResources",
                "Effect": "Allow",
                "Action": [
                    "s3:Get*",
                    "s3:List*",
                    "ecr:Get*",
                    "ecr:Describe*",
                    "ecr:List*",
                    "dynamodb:Describe*",
                    "dynamodb:List*",
                    "lambda:Get*",
                    "lambda:List*",
                    "events:Describe*",
                    "events:List*",
                ],
                "Resource": [
                    f"arn:aws:s3:::{c}-*",
                    f"arn:aws:ecr:*:{account}:repository/{c}-*",
                    f"arn:aws:dynamodb:*:{account}:table/{c}-*",
                    f"arn:aws:lambda:*:{account}:function:{c}-*",
                    f"arn:aws:events:*:{account}:event-bus/{c}-*",
                    f"arn:aws:events:*:{account}:rule/{c}-*",
                    f"arn:aws:events:*:{account}:rule/{c}-*/*",
                ],
            },
            {
                "Sid": "Roles",
                "Effect": "Allow",
                "Action": [
                    "iam:CreateRole",
                    "iam:DeleteRole",
                    "iam:GetRole",
                    "iam:UpdateRole",
                    "iam:UpdateRoleDescription",
                    "iam:UpdateAssumeRolePolicy",
                    "iam:PutRolePolicy",
                    "iam:DeleteRolePolicy",
                    "iam:GetRolePolicy",
                    "iam:PutRolePermissionsBoundary",
                    "iam:TagRole",
                    "iam:UntagRole",
                    "iam:ListRoleTags",
                    "iam:PassRole",
                ],
                "Resource": roles,
            },
            {
                "Sid": "Boundary",
                "Effect": "Allow",
                "Action": [
                    "iam:CreatePolicy",
                    "iam:DeletePolicy",
                    "iam:GetPolicy",
                    "iam:GetPolicyVersion",
                    "iam:ListPolicyVersions",
                    "iam:CreatePolicyVersion",
                    "iam:DeletePolicyVersion",
                    "iam:TagPolicy",
                    "iam:UntagPolicy",
                ],
                "Resource": boundary,
            },
            {
                "Sid": "CreateRolesOnlyWithTheBoundary",
                "Effect": "Deny",
                "Action": ["iam:CreateRole", "iam:PutRolePermissionsBoundary"],
                "Resource": "*",
                "Condition": {"StringNotLike": {"iam:PermissionsBoundary": boundary}},
            },
            {
                "Sid": "Keys",
                "Effect": "Allow",
                "Action": [
                    "kms:CreateKey",
                    "kms:TagResource",
                    "kms:CreateAlias",
                    "kms:UpdateAlias",
                    "kms:DeleteAlias",
                    "kms:ListAliases",
                ],
                "Resource": "*",
            },
            {
                "Sid": "Buckets",
                "Effect": "Allow",
                "Action": [
                    "s3:CreateBucket",
                    "s3:DeleteBucket",
                    "s3:PutBucket*",
                    "s3:GetBucket*",
                    "s3:PutEncryptionConfiguration",
                    "s3:GetEncryptionConfiguration",
                    "s3:PutLifecycleConfiguration",
                    "s3:GetLifecycleConfiguration",
                    "s3:DeleteBucketPolicy",
                    "s3:PutBucketOwnershipControls",
                    "s3:ListBucket",
                ],
                "Resource": f"arn:aws:s3:::{c}-*",
            },
            {
                # Lambda reads function code as the caller (CloudFormation, as this role), from
                # the satellite's shared artifact bucket, under the model location prefix only.
                "Sid": "FunctionCode",
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:GetObjectVersion"],
                "Resource": (
                    f"arn:aws:s3:::{prefix}-{environment}-connector-artifacts-{account}-*"
                    "/modelctl/location-code/*"
                ),
            },
            {
                "Sid": "Repository",
                "Effect": "Allow",
                "Action": [
                    "ecr:CreateRepository",
                    "ecr:DeleteRepository",
                    "ecr:DescribeRepositories",
                    "ecr:SetRepositoryPolicy",
                    "ecr:GetRepositoryPolicy",
                    "ecr:DeleteRepositoryPolicy",
                    "ecr:PutImageScanningConfiguration",
                    "ecr:PutImageTagMutability",
                    "ecr:TagResource",
                    "ecr:UntagResource",
                    "ecr:ListTagsForResource",
                    "ecr:BatchDeleteImage",
                    "ecr:ListImages",
                ],
                "Resource": f"arn:aws:ecr:*:{account}:repository/{c}-*",
            },
            {
                "Sid": "Tables",
                "Effect": "Allow",
                "Action": [
                    "dynamodb:CreateTable",
                    "dynamodb:DeleteTable",
                    "dynamodb:DescribeTable",
                    "dynamodb:UpdateTable",
                    "dynamodb:UpdateTimeToLive",
                    "dynamodb:DescribeTimeToLive",
                    "dynamodb:UpdateContinuousBackups",
                    "dynamodb:DescribeContinuousBackups",
                    "dynamodb:TagResource",
                    "dynamodb:UntagResource",
                    "dynamodb:ListTagsOfResource",
                ],
                "Resource": f"arn:aws:dynamodb:*:{account}:table/{c}-*",
            },
            {
                "Sid": "Events",
                "Effect": "Allow",
                "Action": [
                    "events:CreateEventBus",
                    "events:DeleteEventBus",
                    "events:DescribeEventBus",
                    "events:PutRule",
                    "events:DeleteRule",
                    "events:DescribeRule",
                    "events:PutTargets",
                    "events:RemoveTargets",
                    "events:TagResource",
                    "events:UntagResource",
                    "events:ListTagsForResource",
                ],
                "Resource": [
                    f"arn:aws:events:*:{account}:event-bus/{c}-*",
                    f"arn:aws:events:*:{account}:rule/{c}-*/*",
                    f"arn:aws:events:*:{account}:rule/{c}-*",
                ],
            },
            {
                "Sid": "Functions",
                "Effect": "Allow",
                "Action": [
                    "lambda:CreateFunction",
                    "lambda:DeleteFunction",
                    "lambda:GetFunction",
                    "lambda:GetFunctionConfiguration",
                    "lambda:UpdateFunctionCode",
                    "lambda:UpdateFunctionConfiguration",
                    "lambda:PutFunctionConcurrency",
                    "lambda:DeleteFunctionConcurrency",
                    "lambda:AddPermission",
                    "lambda:RemovePermission",
                    "lambda:TagResource",
                    "lambda:UntagResource",
                    "lambda:ListTags",
                ],
                "Resource": f"arn:aws:lambda:*:{account}:function:{c}-*",
            },
            {
                "Sid": "RuntimeLayer",
                "Effect": "Allow",
                "Action": [
                    "lambda:PublishLayerVersion",
                    "lambda:DeleteLayerVersion",
                    "lambda:GetLayerVersion",
                ],
                "Resource": [
                    f"arn:aws:lambda:*:{account}:layer:{c}-*",
                    f"arn:aws:lambda:*:{account}:layer:{c}-*:*",
                ],
            },
            {
                # Attaching the AWS-published Powertools layer to the agent.
                "Sid": "PowertoolsLayer",
                "Effect": "Allow",
                "Action": "lambda:GetLayerVersion",
                "Resource": (
                    "arn:aws:lambda:*:017000801446:layer:AWSLambdaPowertoolsPythonV3-python313-*"
                ),
            },
            {
                "Sid": "AsyncTopics",
                "Effect": "Allow",
                "Action": [
                    "sns:CreateTopic",
                    "sns:DeleteTopic",
                    "sns:GetTopicAttributes",
                    "sns:SetTopicAttributes",
                    "sns:TagResource",
                    "sns:UntagResource",
                    "sns:ListTagsForResource",
                ],
                "Resource": f"arn:aws:sns:*:{account}:{c}-*",
            },
            {
                "Sid": "Network",
                "Effect": "Allow",
                "Action": [
                    "ec2:CreateVpc",
                    "ec2:DeleteVpc",
                    "ec2:ModifyVpcAttribute",
                    "ec2:CreateSubnet",
                    "ec2:DeleteSubnet",
                    "ec2:CreateRouteTable",
                    "ec2:DeleteRouteTable",
                    "ec2:AssociateRouteTable",
                    "ec2:DisassociateRouteTable",
                    "ec2:CreateVpcEndpoint",
                    "ec2:DeleteVpcEndpoints",
                    "ec2:ModifyVpcEndpoint",
                    "ec2:CreateSecurityGroup",
                    "ec2:DeleteSecurityGroup",
                    "ec2:AuthorizeSecurityGroupEgress",
                    "ec2:RevokeSecurityGroupEgress",
                    "ec2:AuthorizeSecurityGroupIngress",
                    "ec2:RevokeSecurityGroupIngress",
                    "ec2:CreateTags",
                    "ec2:DeleteTags",
                    "ec2:Describe*",
                ],
                "Resource": "*",
            },
            {
                "Sid": "NeverModelResourcesOrUrls",
                "Effect": "Deny",
                "Action": ["lambda:CreateFunctionUrlConfig", "lambda:UpdateFunctionUrlConfig"],
                "Resource": "*",
            },
            {
                "Sid": "NothingNamedLikeARuntimeModel",
                "Effect": "Deny",
                "Action": ["iam:*", "lambda:*", "s3:*", "ecr:*", "dynamodb:*"],
                "Resource": [
                    f"arn:aws:iam::{account}:role/{model}-*",
                    f"arn:aws:lambda:*:{account}:function:{model}-*",
                ],
            },
            *(
                [
                    {
                        "Sid": "NeverHomeRegion",
                        "Effect": "Deny",
                        "NotAction": ["iam:*", "kms:*", "ec2:Describe*"],
                        "Resource": "*",
                        "Condition": {"StringEquals": {"aws:RequestedRegion": home_region}},
                    }
                ]
                if home_region
                else []
            ),
        ],
    }


def provisioner_statements(prefix: str, environment: str, account: str) -> list[dict[str, Any]]:
    """What the satellite's provisioning role needs to run the stack, and nothing more."""
    stack = foundation_stack_name(prefix, environment)
    return [
        {
            "Sid": "ModelFoundationStack",
            "Effect": "Allow",
            "Action": [
                "cloudformation:CreateStack",
                "cloudformation:UpdateStack",
                "cloudformation:DeleteStack",
                "cloudformation:ContinueUpdateRollback",
                "cloudformation:DescribeStacks",
                "cloudformation:DescribeStackEvents",
                "cloudformation:GetTemplate",
            ],
            "Resource": f"arn:aws:cloudformation:*:{account}:stack/{stack}/*",
        },
        {
            "Sid": "PassModelFoundationDeployer",
            "Effect": "Allow",
            "Action": "iam:PassRole",
            "Resource": f"arn:aws:iam::{account}:role/{deployer_role_name(prefix, environment)}",
            "Condition": {"StringEquals": {"iam:PassedToService": "cloudformation.amazonaws.com"}},
        },
        {
            # DescribeManagedPrefixLists has no resource type, so it can only be granted on "*".
            "Sid": "ModelFoundationLookups",
            "Effect": "Allow",
            "Action": "ec2:DescribeManagedPrefixLists",
            "Resource": "*",
        },
        {
            # The location's status-signing key is created by the foundation stack, so its id
            # is not known in advance; the grant is this account's keys, and the key policy
            # (HomeReadsThePublicKey) is what limits it to the one key.
            "Sid": "ModelFoundationReadsSigningKey",
            "Effect": "Allow",
            "Action": "kms:GetPublicKey",
            "Resource": f"arn:aws:kms:*:{account}:key/*",
        },
    ]
