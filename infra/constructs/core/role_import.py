"""Importing a same-account IAM role whose ARN is only known at deploy time.

Service stacks run their Lambdas under roles created elsewhere (the OpenSearch
FGAC category roles, the Neptune read and write roles, the platform console role) and
receive each role's ARN from SSM. That ARN is an unresolved token at synth time.

Imported with ``iam.Role.from_role_arn``, CDK cannot tell which account the role
lives in. Every grant on a table, queue or bucket then goes to two places: the
identity policy on the role, and a resource policy on the target as a fallback
for a possible cross-account caller. These roles always live in the deploying
account, so the identity policy alone is enough and the resource-policy copy
only adds a statement for someone to review. On DynamoDB it also needs
``dynamodb:PutResourcePolicy`` at deploy time.

:func:`import_same_account_role` imports the role by NAME instead. CDK then builds
the ARN from the stack's own account, can see that role and resource share an
account, and writes the grant to the identity policy only.

The name is the part of the ARN after ``:role/``. That is correct for roles
without an IAM path, which is every role the platform creates. A role with a
path would yield ``path/name``, so the helper must not be pointed at one.
"""

from __future__ import annotations

from aws_cdk import Fn
from aws_cdk import aws_iam as iam

from constructs import Construct

__all__ = ["import_same_account_role"]


def import_same_account_role(
    scope: Construct,
    construct_id: str,
    role_arn: str,
    *,
    mutable: bool | None = None,
) -> iam.IRole:
    """Import a role from this account by ARN, so grants land on the role only.

    Args:
        scope: Construct scope (the stack or a construct within it).
        construct_id: Construct id of the imported role handle.
        role_arn: The role's ARN, typically an SSM dynamic reference.
        mutable: Passed through to ``from_role_name``. ``None`` keeps CDK's
            default (mutable).

    Returns:
        The imported role.
    """
    role_name = Fn.select(1, Fn.split(":role/", role_arn))
    if mutable is None:
        return iam.Role.from_role_name(scope, construct_id, role_name)
    return iam.Role.from_role_name(scope, construct_id, role_name, mutable=mutable)
