"""Per-stack shared Lambda execution roles, one per *permission class*.

A Lambda function mints its own execution role unless it is given one, so a stack
with a dozen workers carries a dozen roles — most of them holding nearly the same
grants on the same domain tables and queues. Functions in one permission class share
one role instead; each keeps granting exactly as before (``table.grant_*(fn)``,
``fn.add_to_role_policy``), and those grants land on the shared role, which therefore
holds the union of its members' permissions.

That union is the trade-off, so classes are declared explicitly at call sites and
follow these rules:

* only functions of ONE domain, in ONE stack, doing one kind of work;
* never an internet-facing API handler together with a background worker;
* never a function holding a privileged capability (``iam``, ``sts``, ``lambda``
  invoke, Secrets Manager, Cognito admin, Rekognition, Bedrock, SageMaker, ...) —
  those keep their own role;
* never VPC and non-VPC functions together;
* sharing may add the class's sibling queues/tables/buses to a member, never a new
  AWS service beyond EventBridge/SQS/CloudWatch publishing.
"""

from __future__ import annotations

import re

from aws_cdk import Stack
from aws_cdk import aws_iam as iam

from .._cdk import Construct

_BASIC = "service-role/AWSLambdaBasicExecutionRole"
_VPC = "service-role/AWSLambdaVPCAccessExecutionRole"


def _pascal(name: str) -> str:
    return "".join(part[:1].upper() + part[1:] for part in re.split(r"[^A-Za-z0-9]+", name) if part)


def shared_function_role(scope: Construct, permission_class: str, *, vpc: bool = False) -> iam.Role:
    """The stack's shared execution role for ``permission_class``, created on first use.

    ``vpc`` adds the ENI-management policy a VPC-attached function needs (CDK only
    adds it to roles it creates itself). Asking for one class with both values is
    an error: VPC and non-VPC functions do not share a role.
    """
    stack = Stack.of(scope)
    construct_id = f"SharedFnRole{_pascal(permission_class)}"
    existing = stack.node.try_find_child(construct_id)
    if existing is not None:
        if getattr(existing, "_medialake_vpc", None) != vpc:
            raise ValueError(
                f"permission class {permission_class!r} is used by both VPC and non-VPC "
                "functions; give them different classes"
            )
        return existing  # type: ignore[return-value]
    role = iam.Role(
        stack,
        construct_id,
        assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
        description=f"Shared execution role for the {permission_class} Lambda functions",
        managed_policies=[
            iam.ManagedPolicy.from_aws_managed_policy_name(_BASIC),
            *([iam.ManagedPolicy.from_aws_managed_policy_name(_VPC)] if vpc else []),
        ],
    )
    role._medialake_vpc = vpc  # type: ignore[attr-defined]
    return role
