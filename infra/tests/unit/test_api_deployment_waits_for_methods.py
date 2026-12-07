"""The API deployment trigger must wait for every method in its stack.

Service stacks add methods to the IMPORTED shared RestApi, so the methods live under
that import in the construct tree, not under the Lambda construct passed as
``depends_on``. Without an explicit edge CloudFormation ran the trigger in parallel
and ``createDeployment`` snapshotted the stage before the stack's own methods existed
(seen on a fresh install: ``/v1/me/*`` 403 "Invalid key=value pair").
"""

from __future__ import annotations

import os
import sys

import aws_cdk as cdk
from aws_cdk import assertions
from aws_cdk import aws_apigateway as apigateway

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from constructs.edge.api_deployment import ApiDeploymentTrigger


def _stack() -> tuple[cdk.Stack, apigateway.IRestApi]:
    stack = cdk.Stack(
        cdk.App(), "Svc", env=cdk.Environment(account="123456789012", region="eu-west-1")
    )
    api = apigateway.RestApi.from_rest_api_attributes(
        stack, "SharedApi", rest_api_id="abc123", root_resource_id="root123"
    )
    return stack, api


def _add_methods(api: apigateway.IRestApi) -> None:
    me = api.root.add_resource("me")
    me.add_method("GET", apigateway.MockIntegration())
    me.add_resource("{proxy+}").add_method("POST", apigateway.MockIntegration())


def _trigger_depends_on(template: assertions.Template) -> set[str]:
    triggers = template.find_resources("AWS::CloudFormation::CustomResource")
    assert len(triggers) == 1
    return set(next(iter(triggers.values())).get("DependsOn", []))


def _method_ids(template: assertions.Template) -> set[str]:
    return set(template.find_resources("AWS::ApiGateway::Method"))


def test_trigger_waits_for_methods_added_before_it():
    stack, api = _stack()
    _add_methods(api)
    ApiDeploymentTrigger(
        stack, "ApiDeployment", resource_prefix="ml2", environment="dev", stack_label="Svc"
    )
    template = assertions.Template.from_stack(stack)
    assert _method_ids(template)
    assert _method_ids(template) <= _trigger_depends_on(template)


def test_trigger_waits_for_methods_added_after_it():
    stack, api = _stack()
    ApiDeploymentTrigger(
        stack, "ApiDeployment", resource_prefix="ml2", environment="dev", stack_label="Svc"
    )
    _add_methods(api)
    template = assertions.Template.from_stack(stack)
    assert _method_ids(template) <= _trigger_depends_on(template)


def test_methods_in_another_stack_are_not_dependencies():
    app = cdk.App()
    env = cdk.Environment(account="123456789012", region="eu-west-1")
    a = cdk.Stack(app, "A", env=env)
    b = cdk.Stack(app, "B", env=env)
    for stack in (a, b):
        api = apigateway.RestApi.from_rest_api_attributes(
            stack, "SharedApi", rest_api_id="abc123", root_resource_id="root123"
        )
        _add_methods(api)
    ApiDeploymentTrigger(
        a, "ApiDeployment", resource_prefix="ml2", environment="dev", stack_label="A"
    )
    template_a = assertions.Template.from_stack(a)
    assert _method_ids(template_a) <= _trigger_depends_on(template_a)
    # Synthesizing stack B must not fail on a cross-stack dependency edge.
    assertions.Template.from_stack(b)
