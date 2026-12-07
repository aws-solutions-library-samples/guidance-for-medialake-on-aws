"""Shared Lambda execution roles per permission class."""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Template

from constructs.compute.shared_function_role import shared_function_role


def _stack() -> Stack:
    return Stack(App(), "S", env=Environment(account="123456789012", region="us-east-1"))


def _fn(stack: Stack, cid: str, cls: str) -> lambda_.Function:
    return lambda_.Function(
        stack,
        cid,
        runtime=lambda_.Runtime.PYTHON_3_13,
        handler="index.handler",
        code=lambda_.Code.from_inline("def handler(e, c): return {}"),
        role=shared_function_role(stack, cls),
    )


def test_functions_of_one_class_share_one_role_that_can_log():
    stack = _stack()
    _fn(stack, "A", "domain-workers")
    _fn(stack, "B", "domain-workers")
    template = Template.from_stack(stack)

    template.resource_count_is("AWS::IAM::Role", 1)
    (role,) = template.find_resources("AWS::IAM::Role").values()
    assert "AWSLambdaBasicExecutionRole" in str(role["Properties"]["ManagedPolicyArns"])


def test_different_classes_get_different_roles():
    stack = _stack()
    _fn(stack, "A", "one")
    _fn(stack, "B", "two")
    Template.from_stack(stack).resource_count_is("AWS::IAM::Role", 2)


def test_a_vpc_class_carries_the_eni_policy():
    stack = _stack()
    role = shared_function_role(stack, "vpc-workers", vpc=True)
    (rendered,) = Template.from_stack(stack).find_resources("AWS::IAM::Role").values()
    assert role is shared_function_role(stack, "vpc-workers", vpc=True)
    assert "AWSLambdaVPCAccessExecutionRole" in str(rendered["Properties"]["ManagedPolicyArns"])


def test_vpc_and_non_vpc_functions_cannot_share_a_class():
    stack = _stack()
    shared_function_role(stack, "mixed")
    with pytest.raises(ValueError, match="both VPC and non-VPC"):
        shared_function_role(stack, "mixed", vpc=True)
