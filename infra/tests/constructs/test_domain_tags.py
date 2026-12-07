"""DomainTagAspect: every Lambda and alarm carries the domain it belongs to.

The platform health page attributes Lambda errors and alarm markers to a service row
by the ``medialake:domain`` tag. These tests pin the resolution order and the
resource shapes the aspect has to reach.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Aspects, CustomResource, RemovalPolicy, Stack, Tags
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_s3 as s3
from aws_cdk import custom_resources as cr
from aws_cdk.assertions import Template

from constants import LambdaLayers, PlatformObservability
from constructs import Construct
from constructs.core.domain_tags import DomainTagAspect, UnattributedStackError

TAG = PlatformObservability.TAG_DOMAIN


class AssetServiceStack(Stack):
    """Named like a real stack so the default mapping applies."""


class UnmappedStack(Stack):
    pass


def _function(scope: Construct, cid: str) -> lambda_.Function:
    return lambda_.Function(
        scope,
        cid,
        runtime=lambda_.Runtime.PYTHON_3_13,
        handler="index.handler",
        code=lambda_.Code.from_inline("def handler(e, c): return None"),
    )


def _alarm(scope: Construct, cid: str, fn: lambda_.Function) -> cloudwatch.Alarm:
    return cloudwatch.Alarm(
        scope, cid, metric=fn.metric_errors(), threshold=5, evaluation_periods=2
    )


def _tags(template: Template, resource_type: str) -> list[dict[str, str]]:
    return [
        {tag["Key"]: tag["Value"] for tag in resource["Properties"].get("Tags", [])}
        for resource in template.find_resources(resource_type).values()
    ]


def _synth(stack: Stack, aspect: DomainTagAspect | None = None) -> Template:
    Aspects.of(stack.node.root).add(aspect or DomainTagAspect())
    return Template.from_stack(stack)


class TestResolution:
    def test_functions_and_alarms_take_the_stacks_domain(self):
        stack = AssetServiceStack(App(), "S")
        fn = _function(stack, "Fn")
        _alarm(stack, "Alarm", fn)
        template = _synth(stack)
        assert [t[TAG] for t in _tags(template, "AWS::Lambda::Function")] == ["assets"]
        assert [t[TAG] for t in _tags(template, "AWS::CloudWatch::Alarm")] == ["assets"]

    def test_an_explicit_override_wins_over_the_stack(self):
        """DataPlaneStack hosts the entities graph workers; they belong to entities."""
        stack = AssetServiceStack(App(), "S")
        group = Construct(stack, "Graph")
        _function(group, "Worker")
        DomainTagAspect.tag(group, "entities")
        template = _synth(stack)
        assert [t[TAG] for t in _tags(template, "AWS::Lambda::Function")] == ["entities"]

    def test_the_nearest_override_wins(self):
        stack = AssetServiceStack(App(), "S")
        outer = Construct(stack, "Outer")
        inner = Construct(outer, "Inner")
        _function(inner, "Fn")
        DomainTagAspect.tag(outer, "search")
        DomainTagAspect.tag(inner, "media")
        template = _synth(stack)
        assert [t[TAG] for t in _tags(template, "AWS::Lambda::Function")] == ["media"]

    def test_a_queue_tag_on_the_subtree_beats_the_stack_default(self):
        """ManagedQueue tags its subtree with the queue's domain (priority 100); the
        stack default must not overwrite that on the queue's own alarm."""
        stack = AssetServiceStack(App(), "S")
        group = Construct(stack, "Queue")
        _alarm(group, "Depth", _function(stack, "Fn"))
        Tags.of(group).add(TAG, "pipelines")
        template = _synth(stack)
        assert [t[TAG] for t in _tags(template, "AWS::CloudWatch::Alarm")] == ["pipelines"]

    def test_an_explicit_override_beats_a_subtree_tag(self):
        stack = AssetServiceStack(App(), "S")
        group = Construct(stack, "Queue")
        _function(group, "Fn")
        Tags.of(group).add(TAG, "pipelines")
        DomainTagAspect.tag(group, "media")
        template = _synth(stack)
        assert [t[TAG] for t in _tags(template, "AWS::Lambda::Function")] == ["media"]

    def test_custom_resource_provider_functions_are_tagged_too(self):
        """CDK emits these as bare CfnResources with no TagManager; they are still
        functions in the account and must not escape the invariant."""
        stack = AssetServiceStack(App(), "S")
        # auto_delete_objects is the real-world source: CDK's singleton handler.
        s3.Bucket(stack, "Bucket", auto_delete_objects=True, removal_policy=RemovalPolicy.DESTROY)
        template = _synth(stack)
        tags = _tags(template, "AWS::Lambda::Function")
        assert tags and all(TAG in t for t in tags)


class TestDeployTimePlumbing:
    """Functions that only run during a deploy are tagged build, not the service."""

    def test_a_custom_resource_handler_and_its_provider_are_build(self):
        stack = AssetServiceStack(App(), "S")
        handler = _function(stack, "SeedHandler")
        provider = cr.Provider(stack, "SeedProvider", on_event_handler=handler)
        CustomResource(stack, "Seed", service_token=provider.service_token)
        worker = _function(stack, "Worker")
        template = _synth(stack)
        by_id = {
            lid: {t["Key"]: t["Value"] for t in r["Properties"].get("Tags", [])}[TAG]
            for lid, r in template.find_resources("AWS::Lambda::Function").items()
        }
        build = PlatformObservability.DOMAIN_UNATTRIBUTED
        assert by_id[stack.get_logical_id(handler.node.default_child)] == build
        framework = [lid for lid in by_id if lid.startswith("SeedProviderframework")]
        assert framework and all(by_id[lid] == build for lid in framework)
        # A normal worker in the same stack keeps the service domain.
        assert by_id[stack.get_logical_id(worker.node.default_child)] == "assets"

    def test_cdk_singletons_are_build(self):
        stack = AssetServiceStack(App(), "S")
        s3.Bucket(stack, "Bucket", auto_delete_objects=True, removal_policy=RemovalPolicy.DESTROY)
        template = _synth(stack)
        tags = _tags(template, "AWS::Lambda::Function")
        assert tags and all(t[TAG] == PlatformObservability.DOMAIN_UNATTRIBUTED for t in tags)

    def test_an_unrelated_stack_alarm_keeps_the_service_domain(self):
        stack = AssetServiceStack(App(), "S")
        handler = _function(stack, "SeedHandler")
        cr.Provider(stack, "SeedProvider", on_event_handler=handler)
        _alarm(stack, "SeedErrors", handler)
        template = _synth(stack)
        assert [t[TAG] for t in _tags(template, "AWS::CloudWatch::Alarm")] == ["assets"]


class TestStrictness:
    def test_an_unmapped_stack_fails_synth_with_a_pointer_to_the_fix(self):
        stack = UnmappedStack(App(), "S")
        _function(stack, "Fn")
        with pytest.raises(Exception, match="STACK_DOMAINS"):
            _synth(stack)

    def test_lenient_mode_leaves_an_unmapped_stack_untagged(self):
        stack = UnmappedStack(App(), "S")
        _function(stack, "Fn")
        template = _synth(stack, DomainTagAspect(strict=False))
        assert all(TAG not in t for t in _tags(template, "AWS::Lambda::Function"))

    def test_an_unmapped_stack_without_functions_or_alarms_is_fine(self):
        _synth(UnmappedStack(App(), "S"))

    def test_the_error_type_is_exported(self):
        assert issubclass(UnattributedStackError, ValueError)


class TestTheMapping:
    def test_mapped_domains_are_observable_or_known_extra(self):
        """A typo here would put a stack's functions on a row nobody looks at."""
        known = set(LambdaLayers.OBSERVABLE_DOMAIN_NAMES) | {
            PlatformObservability.DOMAIN_UNATTRIBUTED,
            "auth",
            "uploads",
            "websocket_transport",
            "deprovision",
        }
        assert set(PlatformObservability.STACK_DOMAINS.values()) <= known
