"""Tag every Lambda function and CloudWatch alarm with its owning domain.

The platform health page attributes Lambda errors to a service row, and its alarm
markers to the same row, by the ``medialake:domain`` tag (see
``PlatformObservability.STACK_DOMAINS`` for why tags rather than names). This module
is the one place that tag is applied, as an Aspect over the whole app, so a function
cannot be created without being attributed: there is no per-construct line to
forget.

Applied to the L1 resources (``CfnFunction``, ``CfnAlarm``) rather than the L2
constructs, because a meaningful share of the app's functions are created by CDK
itself — provider frameworks, bucket auto-delete handlers, log-retention
singletons — and never exist as an L2 the app could see. Tagging the L1 catches all
of them.

Visited by an Aspect rather than ``Tags.of(stack)`` so the domain can differ within
one stack: ``DataPlaneStack`` hosts the entities graph workers, the search
provisioner and the platform DLQ escalator side by side. An explicit
:meth:`DomainTagAspect.tag` on any ancestor construct wins over the stack default.
"""

from __future__ import annotations

import re

import jsii
from aws_cdk import CfnResource, IAspect, Stack, TagManager
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_lambda as lambda_
from aws_cdk import custom_resources as cr

from constants import PlatformObservability
from constructs import IConstruct
from constructs.compute.base_lambda import BaseLambdaConstruct

__all__ = ["DomainTagAspect", "UnattributedStackError"]

#: Construct-tree metadata key carrying an explicit domain override.
_CONTEXT_KEY = "medialake:domain"

#: Tag priorities. ``Tags.of(...).add`` defaults to 100.
_DEFAULT_PRIORITY = 0
_EXPLICIT_PRIORITY = 200

#: Fixed construct ids CDK gives its per-stack singleton deploy-time functions:
#: ``AwsCustomResource`` (``AWS679f53fac002430cb0da5b7982bd2287``), log retention
#: (``LogRetention<hash>``), bucket auto-delete
#: (``Custom::S3AutoDeleteObjectsCustomResourceProvider``) and bucket deployment
#: (``Custom::CDKBucketDeployment<hash>``).
_PLUMBING_ID = re.compile(
    r"^(AWS679f53fac002430cb0da5b7982bd2287|LogRetention[0-9a-f]{32}"
    r"|Custom::S3AutoDeleteObjectsCustomResourceProvider|Custom::CDKBucketDeployment\w*)$"
)

#: Resource types CDK sometimes emits as an untyped ``CfnResource``.
_RAW_TAGGABLE_TYPES = frozenset({"AWS::Lambda::Function"})


class UnattributedStackError(ValueError):
    """A stack with Lambdas or alarms has no entry in ``STACK_DOMAINS``."""


@jsii.implements(IAspect)
class DomainTagAspect:
    """Adds ``medialake:domain`` to every function and alarm it visits.

    Args:
        stack_domains: Stack class name -> domain. Defaults to
            ``PlatformObservability.STACK_DOMAINS``; injectable for tests.
        strict: Raise :class:`UnattributedStackError` for a function or alarm in a
            stack with no mapping. The app runs strict so a new stack fails synth
            instead of disappearing from the health page; unit tests that build a
            throwaway ``Stack`` run lenient.
    """

    def __init__(
        self,
        stack_domains: dict[str, str] | None = None,
        *,
        strict: bool = True,
    ) -> None:
        self._stack_domains = (
            PlatformObservability.STACK_DOMAINS if stack_domains is None else stack_domains
        )
        self._strict = strict
        self._plumbing_cache: dict[str, frozenset[str]] = {}

    @staticmethod
    def tag(scope: IConstruct, domain: str) -> None:
        """Attribute ``scope`` and everything beneath it to ``domain``.

        Stored as node metadata rather than context: context is read-only once a
        construct has children, and these overrides are applied to constructs after
        they are built.
        """
        scope.node.add_metadata(_CONTEXT_KEY, domain)

    def visit(self, node: IConstruct) -> None:
        if isinstance(node, (lambda_.CfnFunction, cloudwatch.CfnAlarm)):
            self._tag_l1(node)
        elif isinstance(node, CfnResource) and node.cfn_resource_type in _RAW_TAGGABLE_TYPES:
            self._tag_raw(node)

    # -- deploy-time plumbing -------------------------------------------------

    def _plumbing_paths(self, node: IConstruct) -> frozenset[str]:
        """Construct paths whose Lambdas only run during a CloudFormation deploy.

        Computed once per stack from its whole subtree, because a custom resource's
        handler is usually a sibling of the ``Provider`` that invokes it, so the
        relationship cannot be seen from the handler's own ancestors:

        * every ``custom_resources.Provider`` subtree (its ``framework-onEvent`` /
          ``isComplete`` / ``onTimeout`` functions) **and** the user handlers it
          was given (``on_event_handler``, ``is_complete_handler``) — the seed,
          bootstrap and provisioner functions;
        * every ``AwsCustomResource`` singleton, log-retention singleton, bucket
          auto-delete and bucket-deployment provider (matched by their fixed
          construct ids, which CDK reuses per stack).

        These are real functions and stay tagged, but as ``build`` rather than as
        the stack's service: they appear on no service row and inflate no
        service's function list. Before this, 119 of them were listed across the
        domain pages as if they were the service's own workers.
        """
        # Per stack, keyed by path: a custom resource's Provider and its handler
        # live in the same stack, and jsii hands back a fresh proxy for the same
        # construct on every call, so ``id()`` cannot be a cache key.
        stack = Stack.of(node)
        key = stack.node.path
        cached = self._plumbing_cache.get(key)
        if cached is not None:
            return cached
        paths: set[str] = set()
        for child in stack.node.find_all():
            if isinstance(child, cr.Provider):
                paths.add(child.node.path)
                for handler in (child.on_event_handler, child.is_complete_handler):
                    handler_node = getattr(handler, "node", None)
                    if handler_node is None:
                        continue
                    paths.add(handler_node.path)
                    # A handler built by BaseLambdaConstruct has its per-function
                    # alarms as siblings under that wrapper; include the wrapper so
                    # the alarms follow the function (an alarm marker must not link
                    # to a row whose function list omits the function it watches).
                    parent = handler_node.scope
                    if isinstance(parent, BaseLambdaConstruct):
                        paths.add(parent.node.path)
            elif _PLUMBING_ID.match(child.node.id):
                paths.add(child.node.path)
        frozen = frozenset(paths)
        self._plumbing_cache[key] = frozen
        return frozen

    def _is_plumbing(self, node: IConstruct) -> bool:
        path = node.node.path
        return any(path == p or path.startswith(p + "/") for p in self._plumbing_paths(node))

    def _tag_raw(self, node: CfnResource) -> None:
        """Tag a function CDK emits as a bare ``CfnResource`` (no TagManager).

        ``CustomResourceProvider`` singletons — the S3 auto-delete handler, the
        log-retention function — are written this way, so neither ``Tags.of`` nor
        the L1 path reaches them. They are real functions in the account, so they
        are tagged by property override to keep "every function carries a domain"
        true without exceptions.
        """
        resolved = self.resolve(node)
        if resolved is None:
            return
        node.add_property_override(
            "Tags", [{"Key": PlatformObservability.TAG_DOMAIN, "Value": resolved[0]}]
        )

    def _tag_l1(self, node: IConstruct) -> None:
        resolved = self.resolve(node)
        if resolved is None:
            return
        domain, explicit = resolved
        # An explicit override outranks ``Tags.of(...)`` (priority 100) — a
        # ManagedQueue tags its subtree with the queue's domain, and a construct
        # deliberately re-attributed must win over that. The stack default yields
        # to it, so a queue's own alarm keeps the queue's declared domain.
        # TagManager.of, not ``node.tags``: CfnFunction is ITaggable but CfnAlarm is
        # ITaggableV2, which exposes its manager under a different attribute.
        manager = TagManager.of(node)
        if manager is None:
            return
        manager.set_tag(
            PlatformObservability.TAG_DOMAIN,
            domain,
            priority=_EXPLICIT_PRIORITY if explicit else _DEFAULT_PRIORITY,
        )

    def resolve(self, node: IConstruct) -> tuple[str, bool] | None:
        """``(domain, explicit)``: nearest override, else the stack's mapped domain.

        Deploy-time plumbing resolves to ``DOMAIN_UNATTRIBUTED`` before either, as an
        explicit attribution so it outranks a subtree ``Tags.of``. That includes a
        plumbing function's own per-function alarms (see :meth:`_plumbing_paths`),
        so an alarm and the function it watches always agree.
        """
        if self._is_plumbing(node):
            return PlatformObservability.DOMAIN_UNATTRIBUTED, True
        for scope in reversed(node.node.scopes):
            for entry in scope.node.metadata:
                if entry.type == _CONTEXT_KEY:
                    return str(entry.data), True

        stack = Stack.of(node)
        name = type(stack).__name__
        domain = self._stack_domains.get(name)
        if domain is None and self._strict:
            raise UnattributedStackError(
                f"{name} defines {node.node.path} but has no entry in "
                "PlatformObservability.STACK_DOMAINS; add one so its Lambdas and "
                "alarms appear on the platform health timeline."
            )
        return (domain, False) if domain is not None else None
