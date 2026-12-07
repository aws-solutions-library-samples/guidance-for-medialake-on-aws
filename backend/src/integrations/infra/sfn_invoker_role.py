"""IAM adapter for the external Step Functions invoker role.

Registering a target used to require an administrator to create this role by hand,
because its CDK construct was deliberately removed: in production it grants access
to a customer-owned state machine, which is an administrator's decision rather than
the platform's. That reasoning justifies *who* decides, not *how much typing* it
takes — so the decision stays admin-gated and the mechanics move here.

FOLLOWING THE EXISTING PRECEDENT, NOT INVENTING ONE

The platform already creates IAM roles at runtime from a service:
``pipelines/infra/provisioner.py`` calls ``create_role`` and ``put_role_policy``,
with the privilege scoped by role-name prefix rather than ``*``. This mirrors that
shape. Generating a CloudFormation snippet for an operator to apply was the
considered alternative and was rejected as a novel pattern where an established one
exists.

THE POLICY IS DERIVED, NEVER PATCHED

``sync_targets`` rebuilds the whole inline policy from the registry's currently
active targets. Read-modify-write on the live policy would drift the moment two
registrations raced or a partial failure left a statement behind; deriving it means
the registry is the single source of truth and every write is self-healing. It also
makes deactivation trivially correct — the statement simply stops being generated.

THE TRUST CONDITION IS LOAD-BEARING

The principal is the account root plus an ``ArnLike`` on ``aws:PrincipalArn``
matching the per-pipeline roles. Those roles are minted per pipeline and do not
exist when this role is created, so they cannot be enumerated. Dropping the
condition would let *any* principal in the account assume this role and start
executions on the external machine — the exact privilege escalation the target registration exists to
prevent.

"""

from __future__ import annotations

import json
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

logger = Logger(child=True)

#: Inline policy name. One policy holding one statement per target, rebuilt whole.
POLICY_NAME = "ExternalSfnInvokerPolicy"

#: Role-name suffix. MUST stay in step with
#: ``constants.IntegrationService.EXT_SFN_INVOKER_ROLE_SUFFIX``: the per-pipeline
#: role's assume grant and its permissions boundary both scope to this prefix, so a
#: divergence produces a role that is created and then silently unusable.
ROLE_SUFFIX = "ext-sfn-invoker"


class SfnInvokerRoleError(Exception):
    """Provisioning the invoker role or its policy failed."""


def _execution_arn(state_machine_arn: str) -> str:
    """Derive the execution ARN pattern from a state machine ARN.

    ``…:stateMachine:Name`` → ``…:execution:Name:*``. Built by substitution rather
    than string concatenation so a malformed input cannot silently widen the scope
    to another resource type.
    """
    if ":stateMachine:" not in state_machine_arn:
        raise SfnInvokerRoleError(
            f"not a state machine ARN, refusing to derive an execution scope from it: "
            f"{state_machine_arn}"
        )
    return f"{state_machine_arn.replace(':stateMachine:', ':execution:')}:*"


class SfnInvokerRoleProvisioner:
    """Creates and maintains the single invoker role for a deployment."""

    def __init__(
        self,
        *,
        stack_prefix: str,
        account_id: str,
        permissions_boundary_arn: str | None = None,
        iam_client: Any | None = None,
    ) -> None:
        """
        Args:
            stack_prefix: ``{resource_prefix}-{environment}`` — the API Lambda
                already receives this as ``STACK_PREFIX``.
            account_id: Account owning both the role and the state machines.
            permissions_boundary_arn: Boundary attached at role creation
                (``EXT_SFN_INVOKER_BOUNDARY_ARN``). The service's ``iam:CreateRole``
                grant is conditioned on exactly this boundary being carried, so an
                unset value means creation fails closed rather than minting an
                uncapped role. Optional only for tests and pre-boundary
                deployments, where the create is refused by IAM itself.
            iam_client: Injected for tests; a boto3 IAM client otherwise.
        """
        if not stack_prefix:
            raise SfnInvokerRoleError("stack_prefix is required to name the invoker role")
        if not account_id:
            raise SfnInvokerRoleError("account_id is required to build the trust policy")
        self._stack_prefix = stack_prefix
        self._account_id = account_id
        self._permissions_boundary_arn = permissions_boundary_arn
        self._iam = iam_client or boto3.client("iam")

    @property
    def role_name(self) -> str:
        return f"{self._stack_prefix}-{ROLE_SUFFIX}"

    @property
    def role_arn(self) -> str:
        return f"arn:aws:iam::{self._account_id}:role/{self.role_name}"

    def _trust_policy(self) -> dict[str, Any]:
        return {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Effect": "Allow",
                    "Principal": {"AWS": f"arn:aws:iam::{self._account_id}:root"},
                    "Action": "sts:AssumeRole",
                    "Condition": {
                        "ArnLike": {
                            "aws:PrincipalArn": (
                                f"arn:aws:iam::{self._account_id}:role/"
                                f"{self._stack_prefix}-pipe-role-*"
                            )
                        }
                    },
                }
            ],
        }

    def ensure_role(self) -> str:
        """Create the role if absent; return its ARN either way.

        Idempotent. An existing role's trust policy is left alone: an operator may
        have widened it deliberately (a second pipeline-role naming scheme, a
        cross-account principal), and silently narrowing that on the next
        registration would break running pipelines for no stated reason. The same
        applies to an existing role's (possibly absent) permissions boundary —
        pre-boundary roles keep working; the boundary applies to roles created
        from now on.
        """
        create_kwargs: dict[str, Any] = {
            "RoleName": self.role_name,
            "AssumeRolePolicyDocument": json.dumps(self._trust_policy()),
            "Description": (
                "Assumed by Media Lake pipeline roles to start registered "
                "external Step Functions state machines."
            ),
            "Tags": [
                {"Key": "media_lake_managed", "Value": "true"},
                {"Key": "media_lake_stack_prefix", "Value": self._stack_prefix},
            ],
        }
        # The cap that makes a runtime-created role safe: IAM does not restrict what
        # an inline policy may grant, so the boundary — not the name scope — is what
        # keeps this role a Step Functions invoker whatever is later written to it.
        # The service's iam:CreateRole grant requires it, so omitting it does not
        # mint an uncapped role; it fails the create.
        if self._permissions_boundary_arn:
            create_kwargs["PermissionsBoundary"] = self._permissions_boundary_arn
        try:
            self._iam.create_role(**create_kwargs)
            logger.info("Created external SFN invoker role", extra={"role": self.role_name})
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "EntityAlreadyExists":
                raise SfnInvokerRoleError(f"could not create role {self.role_name}: {exc}") from exc
            logger.debug("Invoker role already present", extra={"role": self.role_name})
        return self.role_arn

    def sync_targets(self, state_machine_arns: list[str]) -> None:
        """Rewrite the inline policy to exactly the given state machines.

        Passing an empty list deletes the policy rather than writing an empty
        document: IAM rejects a statement-less policy, and "no targets" is a real
        state after the last one is deactivated.
        """
        unique = sorted(set(state_machine_arns))

        if not unique:
            try:
                self._iam.delete_role_policy(RoleName=self.role_name, PolicyName=POLICY_NAME)
                logger.info(
                    "Removed invoker policy — no active targets remain",
                    extra={"role": self.role_name},
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] not in ("NoSuchEntity",):
                    raise SfnInvokerRoleError(
                        f"could not remove policy from {self.role_name}: {exc}"
                    ) from exc
            return

        document = {
            "Version": "2012-10-17",
            "Statement": [
                {
                    "Sid": "StartRegisteredStateMachines",
                    "Effect": "Allow",
                    "Action": "states:StartExecution",
                    "Resource": unique,
                },
                {
                    # The node polls and may cancel the execution it started.
                    "Sid": "IntrospectRegisteredExecutions",
                    "Effect": "Allow",
                    "Action": ["states:DescribeExecution", "states:StopExecution"],
                    "Resource": [_execution_arn(arn) for arn in unique],
                },
            ],
        }

        try:
            self._iam.put_role_policy(
                RoleName=self.role_name,
                PolicyName=POLICY_NAME,
                PolicyDocument=json.dumps(document),
            )
        except ClientError as exc:
            raise SfnInvokerRoleError(f"could not write policy to {self.role_name}: {exc}") from exc

        logger.info(
            "Synced invoker policy from the registry",
            extra={"role": self.role_name, "target_count": len(unique)},
        )
