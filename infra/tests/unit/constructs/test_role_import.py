"""Grants to a role imported with ``import_same_account_role`` stay on the role.

A role imported by an unresolved ARN gets every DynamoDB, SQS and S3 grant twice:
on the role and, as a fallback for a possible cross-account caller, in a resource
policy on the target. The helper imports by name instead, so CDK can see that role
and resource share an account and writes the identity policy only. These tests pin
both halves: the resource-policy copy is gone, and the grant on the role is still
there.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Stack, assertions
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm

from constructs.core.role_import import import_same_account_role

ROLE_PARAM = "/ml2/dev/opensearch/roles/assets-role-arn"


@pytest.fixture
def template() -> assertions.Template:
    stack = Stack(App(), "S", env={"account": "123456789012", "region": "us-east-1"})
    role_arn = ssm.StringParameter.value_for_string_parameter(stack, ROLE_PARAM)
    role = import_same_account_role(stack, "AssetsOsRole", role_arn)

    table = dynamodb.TableV2(
        stack,
        "Table",
        partition_key=dynamodb.Attribute(name="pk", type=dynamodb.AttributeType.STRING),
    )
    table.grant_read_write_data(role)
    queue = sqs.Queue(stack, "Queue")
    queue.grant_send_messages(role)
    return assertions.Template.from_stack(stack)


def test_the_table_carries_no_resource_policy(template):
    for body in template.find_resources("AWS::DynamoDB::GlobalTable").values():
        for replica in body["Properties"]["Replicas"]:
            assert "ResourcePolicy" not in replica


def test_the_queue_gets_no_queue_policy(template):
    assert template.find_resources("AWS::SQS::QueuePolicy") == {}


def test_the_grant_is_on_the_role(template):
    policies = template.find_resources("AWS::IAM::Policy")
    assert len(policies) == 1
    (policy,) = policies.values()
    actions = json.dumps(policy["Properties"]["PolicyDocument"]["Statement"])
    assert "dynamodb:PutItem" in actions
    assert "sqs:SendMessage" in actions


def test_the_policy_attaches_to_the_role_name_from_the_arn(template):
    """The name is the part after ``:role/``, taken from the SSM value at deploy time."""
    (policy,) = template.find_resources("AWS::IAM::Policy").values()
    (role_ref,) = policy["Properties"]["Roles"]
    select = role_ref["Fn::Select"]
    assert select[0] == 1
    assert select[1]["Fn::Split"][0] == ":role/"
