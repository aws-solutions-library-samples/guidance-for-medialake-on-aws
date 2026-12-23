"""Every function that can read a release flag is handed the API address.

A function reads a release flag by calling the Config service on the shared API, so it
needs ``PLATFORM_API_BASE_URL``. Stacks used to pass it to the functions that already made
a cross-service call and to no others, so most functions could not read a flag at all.
It is handed out from one module now, on two paths: ``LambdaFactory`` for the functions
it builds, an Aspect for the rest.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, NestedStack, Stack, assertions
from aws_cdk import aws_lambda as lambda_

from constants import EnvVars, ServiceIdentity, SSMPaths
from constructs.compute import platform_api_address as handout
from constructs.compute.lambda_factory import LambdaFactory, LambdaFactoryProps
from constructs.compute.platform_api_address import (
    hand_out_api_address,
    register_api_address_handout,
)
from constructs.core import private_access as pa

PREFIX = "ml2"
NAME = "dev"
ENV = Environment(account="123456789012", region="us-east-1")
ADDRESS = EnvVars.PLATFORM_API_BASE_URL
PARAMETER_PATH = SSMPaths.api_gateway_rest_api_endpoint(PREFIX, NAME)


class TenantsServiceStack(Stack):
    """Stands in for a service stack: it deploys after the API, so it reads flags."""


class CoreStack(Stack):
    """Stands in for a stack that deploys before the API exists."""


@pytest.fixture(autouse=True)
def _clean_registrations(monkeypatch):
    """A public deployment that nobody registered, restored after each test."""
    monkeypatch.setattr(handout, "_REGISTERED", set())
    pa.register_private_deployment(resource_prefix=PREFIX, environment=NAME, enabled=False)
    yield
    pa.register_private_deployment(resource_prefix=PREFIX, environment=NAME, enabled=False)


def _function(scope, name: str, *, runtime=None, environment=None) -> lambda_.Function:
    runtime = runtime or lambda_.Runtime.PYTHON_3_13
    python = runtime.family == lambda_.RuntimeFamily.PYTHON
    return lambda_.Function(
        scope,
        name,
        runtime=runtime,
        handler="index.handler",
        code=lambda_.Code.from_inline(
            "def handler(event, context): pass" if python else "exports.handler = async () => {}"
        ),
        environment=environment,
    )


def _factory(stack: Stack) -> LambdaFactory:
    return LambdaFactory(
        stack,
        "Factory",
        LambdaFactoryProps(environment=NAME, resource_prefix=PREFIX, event_bus_name="bus"),
    )


def _hand_out(stack: Stack) -> bool:
    return hand_out_api_address(stack, resource_prefix=PREFIX, environment=NAME)


def _variables(template: assertions.Template) -> dict[str, dict]:
    """Function logical id (trimmed of its hash) to its environment variables."""
    return {
        logical_id[:-8]: fn["Properties"].get("Environment", {}).get("Variables", {})
        for logical_id, fn in template.find_resources("AWS::Lambda::Function").items()
    }


def _address_parameters(template: assertions.Template) -> dict[str, dict]:
    return {
        name: parameter
        for name, parameter in template.to_json().get("Parameters", {}).items()
        if parameter.get("Default") == PARAMETER_PATH
    }


# ---------------------------------------------------------------------------
# Functions built outside a factory: the Aspect
# ---------------------------------------------------------------------------


def test_a_python_function_gets_the_address_from_the_parameter_the_api_writes():
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    _function(stack, "Worker", environment={"OTHER": "x"})
    assert _hand_out(stack) is True
    template = assertions.Template.from_stack(stack)
    variables = _variables(template)["Worker"]
    assert variables["OTHER"] == "x"
    (parameter_name,) = _address_parameters(template)
    assert variables[ADDRESS] == {"Ref": parameter_name}
    parameter = template.to_json()["Parameters"][parameter_name]
    assert parameter["Type"] == "AWS::SSM::Parameter::Value<String>"


def test_a_function_with_no_environment_at_all_gets_the_address():
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    _function(stack, "Bare")
    _hand_out(stack)
    assert ADDRESS in _variables(assertions.Template.from_stack(stack))["Bare"]


def test_functions_of_one_stack_share_one_parameter():
    """Also the function that already named the address: it names this same parameter,
    so handing it out again changes nothing for it."""
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    own = handout._address(stack, resource_prefix=PREFIX, environment=NAME)
    _function(stack, "One")
    _function(stack, "Two", environment={ADDRESS: own})
    _hand_out(stack)
    template = assertions.Template.from_stack(stack)
    (parameter_name,) = _address_parameters(template)
    variables = _variables(template)
    assert variables["One"][ADDRESS] == {"Ref": parameter_name}
    assert variables["Two"][ADDRESS] == {"Ref": parameter_name}


def test_a_function_that_is_not_python_is_left_alone():
    """The reader is Python. What is left outside a factory are CDK's provider functions."""
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    _function(stack, "Node", runtime=lambda_.Runtime.NODEJS_22_X)
    _hand_out(stack)
    template = assertions.Template.from_stack(stack)
    assert ADDRESS not in _variables(template)["Node"]
    # Nothing in the stack needed the parameter, so the stack does not read it.
    assert _address_parameters(template) == {}


def test_a_function_in_a_nested_stack_gets_the_address():
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    nested = NestedStack(stack, "Workers")
    _function(nested, "Inner")
    _hand_out(stack)
    template = assertions.Template.from_stack(nested)
    assert ADDRESS in _variables(template)["Inner"]
    assert len(_address_parameters(template)) == 1


def test_a_stack_that_deploys_before_the_api_gets_nothing():
    """The address is a parameter the API stack writes. A stack that deploys before it
    cannot read that parameter: its first deploy on a clean account would abort."""
    assert "CoreStack" in ServiceIdentity.NO_RELEASE_FLAG_READERS
    stack = CoreStack(App(), "Core", env=ENV)
    _function(stack, "Helper")
    assert _hand_out(stack) is False
    template = assertions.Template.from_stack(stack)
    assert ADDRESS not in _variables(template)["Helper"]
    assert _address_parameters(template) == {}


def test_a_private_deployment_hands_out_nothing():
    """With a private API a function reaches it only from inside the VPC, and
    ``LambdaFactory`` moves a function there when its stack passes the address. Handing
    the address to every function would give most of them a URL they cannot reach."""
    pa.register_private_deployment(resource_prefix=PREFIX, environment=NAME, enabled=True)
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    _function(stack, "Worker")
    assert _hand_out(stack) is False
    template = assertions.Template.from_stack(stack)
    assert ADDRESS not in _variables(template)["Worker"]
    assert _address_parameters(template) == {}


def test_the_aspect_leaves_a_function_a_factory_built_to_the_factory():
    """The factory keeps an address the stack passed, so the Aspect must not set it."""
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    factory = _factory(stack)
    _function(factory, "Inner", environment={ADDRESS: "https://its.own.invalid/v1"})
    _hand_out(stack)
    template = assertions.Template.from_stack(stack)
    assert _variables(template)["FactoryInner"][ADDRESS] == "https://its.own.invalid/v1"


# ---------------------------------------------------------------------------
# Functions a factory builds: ``LambdaFactory._inject_env``
# ---------------------------------------------------------------------------


def test_a_factory_gives_its_functions_the_address():
    register_api_address_handout(resource_prefix=PREFIX, environment=NAME)
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    env = _factory(stack)._inject_env({"OTHER": "x"})
    assert env["OTHER"] == "x"
    template = assertions.Template.from_stack(stack)
    (parameter_name,) = _address_parameters(template)
    assert stack.resolve(env[ADDRESS]) == {"Ref": parameter_name}


def test_a_factory_keeps_the_address_the_stack_passed():
    register_api_address_handout(resource_prefix=PREFIX, environment=NAME)
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    env = _factory(stack)._inject_env({ADDRESS: "https://its.own.invalid/v1"})
    assert env[ADDRESS] == "https://its.own.invalid/v1"
    # Nothing needed the parameter, so the stack does not read it.
    assert _address_parameters(assertions.Template.from_stack(stack)) == {}


def test_a_factory_in_a_nested_stack_reads_the_parameter_there():
    register_api_address_handout(resource_prefix=PREFIX, environment=NAME)
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    nested = NestedStack(stack, "Workers")
    env = _factory(nested)._inject_env({})
    assert ADDRESS in env
    assert len(_address_parameters(assertions.Template.from_stack(nested))) == 1


def test_a_factory_hands_out_nothing_until_the_app_registers_the_environment():
    """A stack built alone (most tests) gets exactly the environment it asked for."""
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    assert ADDRESS not in _factory(stack)._inject_env({})


def test_a_factory_hands_out_nothing_in_a_stack_that_deploys_before_the_api():
    register_api_address_handout(resource_prefix=PREFIX, environment=NAME)
    stack = CoreStack(App(), "Core", env=ENV)
    assert ADDRESS not in _factory(stack)._inject_env({})


def test_a_factory_hands_out_nothing_in_a_private_deployment():
    """So the factory moves no function into the VPC that its stack did not send there."""
    register_api_address_handout(resource_prefix=PREFIX, environment=NAME)
    pa.register_private_deployment(resource_prefix=PREFIX, environment=NAME, enabled=True)
    stack = TenantsServiceStack(App(), "Svc", env=ENV)
    factory = _factory(stack)
    env = factory._inject_env({})
    assert ADDRESS not in env
    assert factory._vpc_config_for(False, env) is None
