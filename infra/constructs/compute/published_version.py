"""The version a warm (provisioned-concurrency) Lambda's ``live`` alias serves.

Why not ``fn.current_version``. CDK names that ``AWS::Lambda::Version`` with a hash
of the function's properties plus, with ``@aws-cdk/aws-lambda:recognizeLayerVersion``
on, a hash of each layer. For a layer imported by ARN the layer hash includes its
compatible runtimes, which ``LayerVersion.from_layer_version_arn`` sets to CDK's
process-global ``Runtime.ALL``. Every ``Runtime`` created anywhere in the app appends
to that list, and every ``custom_resources.Provider`` creates one. Adding one
unrelated Provider (Transaction Search, in another stack) therefore moved the
version id of the unchanged custom authorizer; CloudFormation created a Version for
an unchanged ``$LATEST`` and Lambda refused with "A version for this Lambda function
exists ( 8 )", rolling back ApiStack.

What replaces it. ``Custom::LambdaPublishedVersion`` calls ``PublishVersion`` at
deploy time and the alias points at the number it returns. Lambda publishes only
when the code or configuration changed since the last version and otherwise returns
that version, so Lambda, not a CDK hash, decides whether a version is new.

When the resource runs. CloudFormation sends an Update only when a property changes,
so the resource carries the function's own configuration in two parts:

* ``ConfigurationDigest``: SHA-256 of the function's properties as resolved at synth.
  A synth-time change (code asset, env var, memory, a late ``add_environment``)
  changes it. Literal values stay out of the template this way, which also keeps
  ``tests/test_deploy_time_contracts.py`` from reading them as by-name lookups.
* ``DeployTimeInputs``: every intrinsic (``Ref``, ``Fn::GetAtt``, ``Fn::ImportValue``,
  ``Fn::Sub``, ``Fn::FindInMap``) inside those properties. CloudFormation resolves
  them on each deploy, so a value that changes without a template change (a layer
  ARN republished to SSM) still changes the resource. ``fn.current_version`` never
  saw those, so a new SSM layer never reached the warm alias.

Nothing outside the function's own properties is an input, so ``Runtime.ALL``, a CDK
upgrade or an unrelated construct cannot move anything. Both values are computed
lazily at final synthesis, after every mutation and after cross-stack references
have become imports in this stack.

Not covered: an ``add_property_override`` on the function's ``CfnFunction`` (L1
overrides are not part of the L1 properties read here). No provisioned function has
one today.

One publisher Lambda and Provider per stack serves every warm function in it.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import jsii
from aws_cdk import CustomResource, IAnyProducer, IResolveContext, Lazy, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sns as sns

from constants import LambdaPublishedVersion as C

from .._cdk import Construct
from .custom_resource_provider import CustomResourceProvider, CustomResourceProviderProps
from .lambda_profiles import LambdaProfiles

#: ``CfnFunction`` properties (L1 names) that are function-level settings, not part
#: of a published version. Everything else is fingerprinted, so a property CDK adds
#: later is included by default: an extra Update is harmless because Lambda returns
#: the existing version when nothing changed.
NOT_VERSIONED = frozenset(
    {
        "tags",  # tags belong to the function, not to a version
        "reservedConcurrentExecutions",  # function-level concurrency setting
    }
)

_INTRINSICS = frozenset({"Ref", "Fn::GetAtt", "Fn::ImportValue", "Fn::Sub", "Fn::FindInMap"})

_PUBLISHER_ID = "LambdaVersionPublisher"


def _deploy_time_inputs(value) -> list:
    """Every intrinsic leaf in ``value``, deduplicated and in a stable order."""
    found: list = []

    def walk(node) -> None:
        if isinstance(node, dict):
            if len(node) == 1 and next(iter(node)) in _INTRINSICS:
                found.append(node)
                return
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    unique = {json.dumps(leaf, sort_keys=True): leaf for leaf in found}
    return [unique[key] for key in sorted(unique)]


def _versioned_configuration(function: lambda_.Function) -> dict:
    cfn = function.node.default_child
    resolved = Stack.of(function).resolve(cfn._cfn_properties)  # noqa: SLF001
    return {k: v for k, v in (resolved or {}).items() if k not in NOT_VERSIONED}


@jsii.implements(IAnyProducer)
class _Digest:
    def __init__(self, function: lambda_.Function) -> None:
        self._function = function

    def produce(self, context: IResolveContext) -> str:  # noqa: ARG002
        config = _versioned_configuration(self._function)
        canonical = json.dumps(config, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


@jsii.implements(IAnyProducer)
class _Inputs:
    def __init__(self, function: lambda_.Function) -> None:
        self._function = function

    def produce(self, context: IResolveContext) -> list:  # noqa: ARG002
        return _deploy_time_inputs(_versioned_configuration(self._function))


class LambdaVersionPublisher(Construct):
    """The stack's one publisher Lambda and Provider, shared by every warm function."""

    @staticmethod
    def of(
        scope: Construct,
        *,
        resource_prefix: str,
        environment: str,
        metrics_namespace: str,
        alarm_topic: sns.ITopic | None,
    ) -> LambdaVersionPublisher:
        stack = Stack.of(scope)
        existing = stack.node.try_find_child(_PUBLISHER_ID)
        if existing is not None:
            return existing  # type: ignore[return-value]
        return LambdaVersionPublisher(
            stack,
            _PUBLISHER_ID,
            resource_prefix=resource_prefix,
            environment=environment,
            metrics_namespace=metrics_namespace,
            alarm_topic=alarm_topic,
        )

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        resource_prefix: str,
        environment: str,
        metrics_namespace: str,
        alarm_topic: sns.ITopic | None,
    ) -> None:
        super().__init__(scope, construct_id)
        # Imported here: python_lambda imports base_lambda, which imports this module.
        from .python_lambda import PythonLambdaConstruct, PythonLambdaProps

        stack = Stack.of(self)
        # Unique per stack and stable across synths.
        suffix = hashlib.sha256(stack.node.path.encode()).hexdigest()[:8]
        self._handler = PythonLambdaConstruct(
            self,
            "Handler",
            props=PythonLambdaProps(
                function_name=f"{C.HANDLER_FUNCTION_NAME}-{suffix}",
                entry=str(
                    Path(__file__).resolve().parents[2]
                    / "custom_resources"
                    / "publish_function_version"
                ),
                environment=environment,
                metrics_namespace=metrics_namespace,
                resource_prefix=resource_prefix,
                description="Publishes the version a warm Lambda's live alias serves",
                profile=LambdaProfiles.BACKGROUND,
                include_shared_utilities_layer=False,
                provisioned_concurrent_executions=None,
                snap_start=False,
                alarm_topic=alarm_topic,
            ),
        )
        self._provider = CustomResourceProvider(
            self,
            "Provider",
            props=CustomResourceProviderProps(handler=self._handler.function),
        )

    @property
    def service_token(self) -> str:
        return self._provider.service_token

    @property
    def handler(self) -> lambda_.Function:
        return self._handler.function

    def allow(self, function: lambda_.IFunction) -> None:
        """Let the publisher read and publish ``function`` (and nothing else)."""
        self._handler.function.add_to_role_policy(
            iam.PolicyStatement(
                actions=["lambda:PublishVersion", "lambda:GetFunctionConfiguration"],
                resources=[function.function_arn],
            )
        )


class PublishedVersion(Construct):
    """``Custom::LambdaPublishedVersion`` for one warm function, as an ``IVersion``."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        function: lambda_.Function,
        resource_prefix: str,
        environment: str,
        metrics_namespace: str,
        alarm_topic: sns.ITopic | None = None,
    ) -> None:
        super().__init__(scope, construct_id)
        publisher = LambdaVersionPublisher.of(
            self,
            resource_prefix=resource_prefix,
            environment=environment,
            metrics_namespace=metrics_namespace,
            alarm_topic=alarm_topic,
        )
        publisher.allow(function)
        self.resource = CustomResource(
            self,
            "Resource",
            service_token=publisher.service_token,
            resource_type=C.RESOURCE_TYPE,
            # Like the Version it replaces: a version an alias may still serve is
            # never deleted by a rollback or a removal. The handler's Delete is a no-op.
            removal_policy=RemovalPolicy.RETAIN,
            properties={
                "FunctionName": function.function_name,
                "ConfigurationDigest": Lazy.uncached_any(_Digest(function)),
                "DeployTimeInputs": Lazy.uncached_any(_Inputs(function)),
            },
        )
        self.version: lambda_.IVersion = lambda_.Version.from_version_attributes(
            self,
            "Version",
            lambda_=function,
            version=self.resource.get_att_string("Version"),
        )
