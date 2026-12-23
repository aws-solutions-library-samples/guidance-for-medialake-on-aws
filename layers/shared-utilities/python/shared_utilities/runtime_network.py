"""Where a Lambda function created at run time must live so it can reach the API.

Connector queue workers and pipeline node functions are created by the platform at run
time (``lambda:CreateFunction``), not by CloudFormation, and they call the REST API.
With ``network.private_deployment`` the API answers only through the ``execute-api`` endpoint
in the VPC, so such a function must be attached to the VPC, like the functions the CDK
app builds (``LambdaFactory``).

The infra gives the creating function two variables, set only when the API is private:

* ``RUNTIME_LAMBDA_SUBNET_IDS``: the private subnets, comma-separated.
* ``RUNTIME_LAMBDA_SECURITY_GROUP_IDS``: the security groups, comma-separated.

With either unset nothing changes: the function is created outside the VPC, as before.
"""

from __future__ import annotations

import os
from typing import Any

SUBNETS_ENV = "RUNTIME_LAMBDA_SUBNET_IDS"
SECURITY_GROUPS_ENV = "RUNTIME_LAMBDA_SECURITY_GROUP_IDS"

#: The managed policy a VPC-attached function's role needs to make its network
#: interfaces (``ec2:CreateNetworkInterface`` and the rest).
VPC_ACCESS_POLICY_NAME = "service-role/AWSLambdaVPCAccessExecutionRole"


def _ids(name: str) -> list[str]:
    return [part.strip() for part in os.environ.get(name, "").split(",") if part.strip()]


def runtime_vpc_config() -> dict[str, Any] | None:
    """``create_function``'s ``VpcConfig`` when the API is private, else ``None``."""
    subnets, groups = _ids(SUBNETS_ENV), _ids(SECURITY_GROUPS_ENV)
    if not subnets or not groups:
        return None
    return {"SubnetIds": subnets, "SecurityGroupIds": groups}


def vpc_access_policy_arn(partition: str = "aws") -> str:
    """The ARN of :data:`VPC_ACCESS_POLICY_NAME` in ``partition``."""
    return f"arn:{partition}:iam::aws:policy/{VPC_ACCESS_POLICY_NAME}"


#: What a VPC-attached function's role must be allowed to do (the contents of
#: ``AWSLambdaVPCAccessExecutionRole``). Written inline, because the roles created at
#: run time get inline policies (the creator may ``PutRolePolicy``, not attach a
#: managed policy), and their permissions boundary must allow the same actions.
VPC_ACCESS_ACTIONS: tuple[str, ...] = (
    "ec2:CreateNetworkInterface",
    "ec2:DescribeNetworkInterfaces",
    "ec2:DescribeSubnets",
    "ec2:DeleteNetworkInterface",
    "ec2:AssignPrivateIpAddresses",
    "ec2:UnassignPrivateIpAddresses",
)


def vpc_access_statements() -> list[dict[str, Any]]:
    """The inline statement a created role needs when the API is private, else none."""
    if runtime_vpc_config() is None:
        return []
    return [
        {
            "Sid": "RuntimeVpcNetworkInterfaces",
            "Effect": "Allow",
            "Action": list(VPC_ACCESS_ACTIONS),
            # These EC2 actions do not support resource-level scoping.
            "Resource": "*",
        }
    ]


def with_runtime_network(create_kwargs: dict[str, Any]) -> dict[str, Any]:
    """``create_kwargs`` plus ``VpcConfig`` when the API is private. Does not mutate."""
    config = runtime_vpc_config()
    if config is None:
        return dict(create_kwargs)
    return {**create_kwargs, "VpcConfig": config}
