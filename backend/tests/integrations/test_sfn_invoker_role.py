"""Tests for the external SFN invoker role provisioner.

This is the one place in the feature where a service writes IAM, so the assertions
below are about containment as much as behaviour: the trust condition must be
present, the role name must keep the prefix the pipeline role's assume grant and
permissions boundary are scoped to, and the inline policy must be derived from the
registry rather than accumulated.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

from integrations.infra.sfn_invoker_role import (
    POLICY_NAME,
    ROLE_SUFFIX,
    SfnInvokerRoleError,
    SfnInvokerRoleProvisioner,
)

ACCOUNT = "123456789012"
PREFIX = "ml2-dev"
ARN_A = f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:machine-a"
ARN_B = f"arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:machine-b"


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Op")


@pytest.fixture()
def iam():
    return MagicMock()


@pytest.fixture()
def provisioner(iam):
    return SfnInvokerRoleProvisioner(stack_prefix=PREFIX, account_id=ACCOUNT, iam_client=iam)


class TestNaming:
    def test_role_name_keeps_the_prefix_the_assume_grant_is_scoped_to(self, provisioner):
        """A name outside `{prefix}-ext-sfn-invoker*` is created and then unusable.

        Both the per-pipeline role's inline grant and its permissions boundary scope
        `sts:AssumeRole` to that prefix, so the failure would surface only at run
        time, as an AccessDenied nobody would connect back to a naming choice.
        """
        assert provisioner.role_name == f"{PREFIX}-{ROLE_SUFFIX}"
        assert provisioner.role_name.startswith(f"{PREFIX}-ext-sfn-invoker")

    def test_role_arn_is_built_from_the_account(self, provisioner):
        assert provisioner.role_arn == f"arn:aws:iam::{ACCOUNT}:role/{PREFIX}-{ROLE_SUFFIX}"

    def test_missing_stack_prefix_is_refused(self, iam):
        with pytest.raises(SfnInvokerRoleError, match="stack_prefix"):
            SfnInvokerRoleProvisioner(stack_prefix="", account_id=ACCOUNT, iam_client=iam)

    def test_missing_account_is_refused(self, iam):
        with pytest.raises(SfnInvokerRoleError, match="account_id"):
            SfnInvokerRoleProvisioner(stack_prefix=PREFIX, account_id="", iam_client=iam)


class TestTrustPolicy:
    def test_creates_the_role_with_a_condition_narrowing_the_principal(self, provisioner, iam):
        """`Principal: root` WITHOUT the condition would be an escalation.

        It would let any principal in the account assume this role and start
        executions on the customer's state machine — precisely what the trust condition exists to
        prevent. The condition is the whole security property, so it is asserted
        rather than assumed.
        """
        provisioner.ensure_role()

        doc = json.loads(iam.create_role.call_args[1]["AssumeRolePolicyDocument"])
        statement = doc["Statement"][0]

        assert statement["Principal"]["AWS"] == f"arn:aws:iam::{ACCOUNT}:root"
        assert statement["Action"] == "sts:AssumeRole"
        condition = statement["Condition"]["ArnLike"]["aws:PrincipalArn"]
        assert condition == f"arn:aws:iam::{ACCOUNT}:role/{PREFIX}-pipe-role-*"

    def test_trust_is_not_open_to_the_whole_account(self, provisioner, iam):
        provisioner.ensure_role()
        doc = iam.create_role.call_args[1]["AssumeRolePolicyDocument"]
        assert "Condition" in doc

    def test_role_is_tagged_as_platform_managed(self, provisioner, iam):
        provisioner.ensure_role()
        tags = {t["Key"]: t["Value"] for t in iam.create_role.call_args[1]["Tags"]}
        assert tags["media_lake_managed"] == "true"
        assert tags["media_lake_stack_prefix"] == PREFIX


class TestEnsureRoleIsIdempotent:
    def test_existing_role_is_not_an_error(self, provisioner, iam):
        iam.create_role.side_effect = _client_error("EntityAlreadyExists")
        assert provisioner.ensure_role() == provisioner.role_arn

    def test_existing_role_trust_policy_is_left_alone(self, provisioner, iam):
        """An operator may have widened the trust deliberately.

        Narrowing it back on the next registration would break running pipelines for
        a reason nobody asked for, so `ensure_role` never updates an existing trust
        document.
        """
        iam.create_role.side_effect = _client_error("EntityAlreadyExists")
        provisioner.ensure_role()
        iam.update_assume_role_policy.assert_not_called()

    def test_other_iam_failures_are_surfaced(self, provisioner, iam):
        iam.create_role.side_effect = _client_error("AccessDenied")
        with pytest.raises(SfnInvokerRoleError, match="could not create role"):
            provisioner.ensure_role()


class TestPolicyIsDerivedFromTheRegistry:
    def test_one_statement_per_action_group_scoped_to_the_given_machines(self, provisioner, iam):
        provisioner.sync_targets([ARN_A, ARN_B])

        doc = json.loads(iam.put_role_policy.call_args[1]["PolicyDocument"])
        start, introspect = doc["Statement"]

        assert start["Action"] == "states:StartExecution"
        assert start["Resource"] == [ARN_A, ARN_B]
        assert introspect["Action"] == ["states:DescribeExecution", "states:StopExecution"]
        assert introspect["Resource"] == [
            f"arn:aws:states:us-east-1:{ACCOUNT}:execution:machine-a:*",
            f"arn:aws:states:us-east-1:{ACCOUNT}:execution:machine-b:*",
        ]

    def test_no_wildcard_resource_is_ever_written(self, provisioner, iam):
        provisioner.sync_targets([ARN_A])
        doc = iam.put_role_policy.call_args[1]["PolicyDocument"]
        assert '"*"' not in doc

    def test_the_policy_replaces_rather_than_accumulates(self, provisioner, iam):
        """Deriving from the registry is what makes deactivation correct.

        A read-modify-write would leave the removed machine behind, so the second
        sync must contain only what the second call names.
        """
        provisioner.sync_targets([ARN_A, ARN_B])
        provisioner.sync_targets([ARN_A])

        doc = json.loads(iam.put_role_policy.call_args[1]["PolicyDocument"])
        assert doc["Statement"][0]["Resource"] == [ARN_A]
        assert ARN_B not in json.dumps(doc)

    def test_duplicates_collapse_and_order_is_stable(self, provisioner, iam):
        """A replayed sync must produce a byte-identical document."""
        provisioner.sync_targets([ARN_B, ARN_A, ARN_B])
        first = iam.put_role_policy.call_args[1]["PolicyDocument"]
        provisioner.sync_targets([ARN_A, ARN_B])
        assert iam.put_role_policy.call_args[1]["PolicyDocument"] == first

    def test_policy_name_is_the_documented_one(self, provisioner, iam):
        provisioner.sync_targets([ARN_A])
        assert iam.put_role_policy.call_args[1]["PolicyName"] == POLICY_NAME

    def test_write_failures_are_surfaced(self, provisioner, iam):
        iam.put_role_policy.side_effect = _client_error("AccessDenied")
        with pytest.raises(SfnInvokerRoleError, match="could not write policy"):
            provisioner.sync_targets([ARN_A])


class TestNoActiveTargets:
    def test_empty_list_deletes_the_policy(self, provisioner, iam):
        """IAM rejects a statement-less document, and "no targets" is a real state."""
        provisioner.sync_targets([])
        iam.delete_role_policy.assert_called_once_with(
            RoleName=provisioner.role_name, PolicyName=POLICY_NAME
        )
        iam.put_role_policy.assert_not_called()

    def test_already_absent_policy_is_not_an_error(self, provisioner, iam):
        iam.delete_role_policy.side_effect = _client_error("NoSuchEntity")
        provisioner.sync_targets([])

    def test_other_delete_failures_are_surfaced(self, provisioner, iam):
        iam.delete_role_policy.side_effect = _client_error("AccessDenied")
        with pytest.raises(SfnInvokerRoleError, match="could not remove policy"):
            provisioner.sync_targets([])


class TestExecutionScopeDerivation:
    def test_a_non_state_machine_arn_is_refused(self, provisioner, iam):
        """Concatenating onto an unexpected ARN could widen the scope silently."""
        with pytest.raises(SfnInvokerRoleError, match="not a state machine ARN"):
            provisioner.sync_targets([f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:f"])
        iam.put_role_policy.assert_not_called()


class TestPermissionsBoundary:
    """The boundary is what caps a runtime-created role.

    Within the name-scoped `iam:CreateRole`/`iam:PutRolePolicy` grant, IAM does not
    restrict what an inline policy may GRANT — so without the boundary, code
    execution in the integrations Lambda could write `s3:*` into the role and the
    name scope would not object. The CDK grant conditions `iam:CreateRole` on this
    exact boundary being carried, making the pair below the whole property:
    configured means attached, unconfigured means the create fails closed at IAM.
    """

    BOUNDARY = f"arn:aws:iam::{ACCOUNT}:policy/{PREFIX}-ext-sfn-invoker-boundary"

    def test_configured_boundary_is_attached_at_creation(self, iam):
        provisioner = SfnInvokerRoleProvisioner(
            stack_prefix=PREFIX,
            account_id=ACCOUNT,
            permissions_boundary_arn=self.BOUNDARY,
            iam_client=iam,
        )

        provisioner.ensure_role()

        assert iam.create_role.call_args[1]["PermissionsBoundary"] == self.BOUNDARY

    def test_unconfigured_boundary_is_omitted_not_sent_empty(self, iam):
        """No boundary env var means the request carries NO boundary key.

        Sending an empty string would be an IAM validation error dressed up as a
        provisioning failure; omitting the key leaves the refusal to the CDK
        grant's condition, whose error names the actual policy.
        """
        provisioner = SfnInvokerRoleProvisioner(
            stack_prefix=PREFIX, account_id=ACCOUNT, iam_client=iam
        )

        provisioner.ensure_role()

        assert "PermissionsBoundary" not in iam.create_role.call_args[1]
