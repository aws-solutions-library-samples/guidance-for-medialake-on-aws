"""Hand the shared API's address to every function that can read a release flag.

A function reads a release flag with ``shared_utilities.release_flags``: a signed call to
the Config service on the shared API, which needs ``PLATFORM_API_BASE_URL``. Each stack
used to pass that variable to the functions that already made a cross-service call and to
no others, so most functions could not read a flag at all (they answer every flag's
catalog default and say nothing). It is handed out from here instead, so a function has
the address whichever stack hosts it and whoever wrote it:

* a function ``LambdaFactory`` builds gets it from the factory (:func:`factory_api_address`),
  unless its stack passed one, which is kept;
* any other Python function gets it from an Aspect (:func:`hand_out_api_address`).

The second path sets the variable without looking, because a function's environment
cannot be read back once it is built. That is sound because the platform has one API
address (``tests/test_service_url_consolidation.py``): a function built outside the factory
that names the address names this same parameter, so setting it again changes nothing.

Who gets nothing, on purpose:

* **A stack that deploys before the API** (``ServiceIdentity.NO_RELEASE_FLAG_READERS``).
  The address is an SSM parameter the API stack writes, resolved while CloudFormation
  builds the change set, so such a stack would abort on a clean account.
* **A private deployment** (``network.private_deployment``). A private API answers only
  inside the VPC, and ``LambdaFactory`` moves a function there when its stack passes the
  address. Handing the address to every function would either give most of them a URL
  they cannot reach or move every function into the VPC, and neither is a change to make
  for a flag. There a function reads flags only when its stack passes the address itself.
* **A function outside the factory that is not Python.** The reader is Python, and what
  is left are CDK's own provider functions.

The other half, the identity the read is made as, is a role tag:
``ServiceIdentity.RELEASE_FLAGS_READER``.
"""

from __future__ import annotations

from typing import Any

import jsii
from aws_cdk import Aspects, IAspect, Stack
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_ssm as ssm

from constants import EnvVars, ServiceIdentity, SSMPaths
from constructs.core.private_access import private_deployment

from .._cdk import Construct

__all__ = [
    "PlatformApiAddress",
    "factory_api_address",
    "hand_out_api_address",
    "register_api_address_handout",
]

_REGISTERED: set[tuple[str, str]] = set()


def register_api_address_handout(*, resource_prefix: str, environment: str) -> None:
    """Turn the hand-out on for ``{prefix}-{env}``. Unregistered means off.

    ``app.py`` registers each environment before it creates that environment's stacks,
    the way it registers a private deployment. A stack built alone (a unit test) is not
    registered, so its factory hands out nothing it was not asked for.
    """
    _REGISTERED.add((resource_prefix, environment))


def _top_level_stack(scope: Construct) -> Stack:
    stack = Stack.of(scope)
    while stack.nested_stack_parent is not None:
        stack = stack.nested_stack_parent
    return stack


def _hands_out(stack: Stack, *, resource_prefix: str, environment: str) -> bool:
    """Whether functions of ``stack`` are given the address (module docstring)."""
    if not ServiceIdentity.reads_release_flags(type(stack).__name__):
        return False
    return not private_deployment(resource_prefix=resource_prefix, environment=environment)


def _address(scope: Construct, *, resource_prefix: str, environment: str) -> str:
    """The address, read in ``scope``'s own stack (a nested stack reads it itself).

    The lookup reuses the stack's parameter when one is already there.
    """
    return ssm.StringParameter.value_for_string_parameter(
        Stack.of(scope), SSMPaths.api_gateway_rest_api_endpoint(resource_prefix, environment)
    )


def factory_api_address(scope: Construct, *, resource_prefix: str, environment: str) -> str | None:
    """The address ``LambdaFactory`` gives a function it builds in ``scope``, or ``None``.

    ``None`` when the environment is not registered, for a stack that deploys before the
    API, and for a private deployment.
    """
    if (resource_prefix, environment) not in _REGISTERED:
        return None
    if not _hands_out(
        _top_level_stack(scope), resource_prefix=resource_prefix, environment=environment
    ):
        return None
    return _address(scope, resource_prefix=resource_prefix, environment=environment)


@jsii.implements(IAspect)
class PlatformApiAddress:
    """Set ``PLATFORM_API_BASE_URL`` on every Python function built outside a factory."""

    def __init__(self, *, resource_prefix: str, environment: str) -> None:
        self._resource_prefix = resource_prefix
        self._environment = environment

    def visit(self, node: Any) -> None:  # noqa: D102 — IAspect
        if not isinstance(node, lambda_.Function):
            return
        if node.runtime.family != lambda_.RuntimeFamily.PYTHON:
            return
        if _built_by_a_factory(node):
            return  # the factory decided, and kept an address the stack passed
        node.add_environment(
            EnvVars.PLATFORM_API_BASE_URL,
            _address(node, resource_prefix=self._resource_prefix, environment=self._environment),
        )


def _built_by_a_factory(function: lambda_.Function) -> bool:
    # Imported here: the factory imports this module.
    from .lambda_factory import LambdaFactory

    return any(isinstance(scope, LambdaFactory) for scope in function.node.scopes)


def hand_out_api_address(stack: Stack, *, resource_prefix: str, environment: str) -> bool:
    """Give the Python functions of ``stack`` built outside a factory the API address.

    Returns whether it did: ``False`` for a stack that deploys before the API and for a
    private deployment (module docstring), where nothing is added to the stack.
    """
    if not _hands_out(stack, resource_prefix=resource_prefix, environment=environment):
        return False
    Aspects.of(stack).add(
        PlatformApiAddress(resource_prefix=resource_prefix, environment=environment)
    )
    return True
