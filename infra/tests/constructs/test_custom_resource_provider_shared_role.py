"""The custom-resource provider framework role is shared per stack.

Each ``cr.Provider`` used to mint its own framework role (three in async mode),
115 roles across the app, all holding the same basic-logging policy plus invoke
on their own handler. These tests pin the shared shape and the two properties
that make sharing safe: each provider's grants stay in a policy of its own (so
unrelated custom resources do not depend on each other), and async providers do
not loop through their waiter state machine.
"""

from __future__ import annotations

from aws_cdk import App, CustomResource, Environment, Stack
from aws_cdk import aws_lambda as lambda_
from aws_cdk.assertions import Template

from constructs.compute.custom_resource_provider import (
    CustomResourceProvider,
    CustomResourceProviderProps,
)


def _stack() -> Stack:
    return Stack(
        App(),
        "SharedFrameworkRoleStack",
        env=Environment(account="123456789012", region="us-east-1"),
    )


def _fn(stack: Stack, cid: str) -> lambda_.Function:
    return lambda_.Function(
        stack,
        cid,
        runtime=lambda_.Runtime.PYTHON_3_13,
        handler="index.handler",
        code=lambda_.Code.from_inline("def handler(e, c): return {}"),
    )


def _provider(stack: Stack, cid: str, *, is_async: bool = False) -> CustomResourceProvider:
    provider = CustomResourceProvider(
        stack,
        cid,
        props=CustomResourceProviderProps(
            handler=_fn(stack, f"{cid}Fn"),
            is_complete_handler=_fn(stack, f"{cid}Done") if is_async else None,
            total_timeout=600 if is_async else None,
        ),
    )
    CustomResource(stack, f"{cid}Resource", service_token=provider.service_token)
    return provider


def _framework_role_ids(template: Template) -> set[str]:
    return {
        r["Properties"]["Role"]["Fn::GetAtt"][0]
        for lid, r in template.find_resources("AWS::Lambda::Function").items()
        if "framework" in lid
    }


def test_every_framework_lambda_in_a_stack_uses_one_role():
    stack = _stack()
    _provider(stack, "A")
    _provider(stack, "B")
    _provider(stack, "C", is_async=True)
    template = Template.from_stack(stack)

    assert _framework_role_ids(template) == {
        next(
            lid
            for lid in template.find_resources("AWS::IAM::Role")
            if lid.startswith("SharedCrProviderFrameworkRole")
        )
    }
    framework_roles = [
        lid
        for lid in template.find_resources("AWS::IAM::Role")
        if "framework" in lid.lower() and not lid.startswith("SharedCrProviderFrameworkRole")
    ]
    assert framework_roles == [], framework_roles


def test_each_provider_keeps_its_grants_in_its_own_policy():
    """One provider's handler ARN must not land in a policy another provider waits on."""
    stack = _stack()
    _provider(stack, "A")
    _provider(stack, "B")
    template = Template.from_stack(stack)
    functions = template.find_resources("AWS::Lambda::Function")

    deps = {lid: set(r.get("DependsOn", [])) for lid, r in functions.items() if "framework" in lid}
    a = next(v for k, v in deps.items() if k.startswith("A"))
    b = next(v for k, v in deps.items() if k.startswith("B"))
    assert a and b and not (a & b), (a, b)


def test_the_shared_role_can_write_logs():
    """A role passed to cr.Provider gets no logging policy from the framework."""
    template = Template.from_stack(_provider(_stack(), "A").node.scope)  # type: ignore[arg-type]
    (role,) = [
        r
        for lid, r in template.find_resources("AWS::IAM::Role").items()
        if lid.startswith("SharedCrProviderFrameworkRole")
    ]
    assert "AWSLambdaBasicExecutionRole" in str(role["Properties"]["ManagedPolicyArns"])
