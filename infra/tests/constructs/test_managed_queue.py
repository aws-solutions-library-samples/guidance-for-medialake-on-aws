"""CDK template assertion tests for ManagedQueue and ManagedDeadLetterQueue.

The construct exists to make one specific historical failure impossible: 27
dead-letter queues declared across the platform, none with a consumer and 22 with
no alarm, so failed work expired silently after 14 days. These tests pin the
properties that make that unrepeatable — an alarm and discovery tags are produced
by the same call that produces the queue, so neither can be skipped.

"""

from __future__ import annotations

import pytest
from aws_cdk import App, Duration, RemovalPolicy, Stack
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sqs as sqs
from aws_cdk.assertions import Template

from constants import PlatformObservability
from constructs.core import (
    ManagedDeadLetterQueue,
    ManagedDeadLetterQueueProps,
    ManagedQueue,
    ManagedQueueProps,
)

PREFIX = "ml2"
ENV = "dev"


def _stack() -> tuple[Stack, sns.Topic]:
    app = App()
    stack = Stack(app, "TestStack")
    topic = sns.Topic(stack, "AlarmTopic", topic_name=f"{PREFIX}-{ENV}-platform-alarms")
    return stack, topic


def _managed_queue(**overrides) -> tuple[Template, ManagedQueue]:
    stack, topic = _stack()
    props_kwargs = {
        "name": "index-assets",
        "environment": ENV,
        "resource_prefix": PREFIX,
        "domain": "assets",
        "alarm_topic": topic,
    }
    props_kwargs.update(overrides)
    queue = ManagedQueue(stack, "IndexAssets", ManagedQueueProps(**props_kwargs))
    return Template.from_stack(stack), queue


def _managed_dlq(**overrides) -> Template:
    stack, topic = _stack()
    props_kwargs = {
        "name": "user-deprovision",
        "environment": ENV,
        "resource_prefix": PREFIX,
        "domain": "users",
        "alarm_topic": topic,
    }
    props_kwargs.update(overrides)
    ManagedDeadLetterQueue(stack, "Deprovision", ManagedDeadLetterQueueProps(**props_kwargs))
    return Template.from_stack(stack)


def _tag_map(properties: dict) -> dict[str, str]:
    return {tag["Key"]: tag["Value"] for tag in properties.get("Tags", [])}


def _queues_by_name(template: Template) -> dict[str, dict]:
    queues = template.find_resources("AWS::SQS::Queue")
    return {
        resource["Properties"]["QueueName"]: resource["Properties"]
        for resource in queues.values()
        if "QueueName" in resource["Properties"]
    }


# ---------------------------------------------------------------------------
# Naming
# ---------------------------------------------------------------------------


class TestNaming:
    def test_creates_exactly_two_queues(self):
        template, _ = _managed_queue()
        template.resource_count_is("AWS::SQS::Queue", 2)

    def test_physical_names_follow_the_platform_convention(self):
        template, _ = _managed_queue()
        names = set(_queues_by_name(template))
        assert names == {f"{PREFIX}-{ENV}-index-assets", f"{PREFIX}-{ENV}-index-assets-dlq"}

    def test_every_queue_is_explicitly_named(self):
        """27 of 60 existing queues relied on CDK-generated names, which are
        undiscoverable by a name-prefix SEARCH and unreadable in an alarm."""
        template, _ = _managed_queue()
        for resource in template.find_resources("AWS::SQS::Queue").values():
            assert resource["Properties"].get("QueueName")


# ---------------------------------------------------------------------------
# The alarm — the point of the construct
# ---------------------------------------------------------------------------


class TestDeadLetterAlarm:
    """Two alarms per DLQ with two different jobs.

    * ``-escalated`` fires on ANY message the escalator records: the one that
      cannot miss a fast drain (see TestEscalationAlarm).
    * ``-depth`` (name kept; it is the backstop) fires when a message has been
      STUCK — the escalator is not draining it. The dev drill (runbook step 7)
      stopped the escalator and dead-lettered a record: the visible count stayed 0
      for ten minutes because Lambda's poller kept receiving the message (in
      flight, ``NotVisible``) and getting throttled, so a depth-based backstop
      never fired. Age of the oldest message climbs in either state.
    """

    def _backstop(self, template):
        alarms = template.find_resources(
            "AWS::CloudWatch::Alarm", {"Properties": {"Namespace": "AWS/SQS"}}
        )
        assert len(alarms) == 1, alarms
        return next(iter(alarms.values()))["Properties"]

    def test_two_alarms_are_created_without_being_asked_for(self):
        template, _ = _managed_queue()
        template.resource_count_is("AWS::CloudWatch::Alarm", 2)

    def test_backstop_watches_age_of_oldest_message_not_visible_depth(self):
        """Visible depth is 0 while a stuck message is in flight with a throttled
        consumer; age is not. This is the drill-7 finding."""
        props = self._backstop(_managed_queue()[0])
        assert props["MetricName"] == "ApproximateAgeOfOldestMessage"
        assert props["Statistic"] == "Maximum"

    def test_backstop_threshold_is_one_full_receive_cycle(self):
        """Older than the escalator DLQ visibility timeout + 60 s means the
        escalator took the message at least once and did not store it."""
        from constants import PlatformObservability

        props = self._backstop(_managed_queue()[0])
        assert (
            props["Threshold"]
            == PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
            + PlatformObservability.DLQ_STUCK_GRACE_SECONDS
        )
        assert props["ComparisonOperator"] == "GreaterThanThreshold"
        assert props["EvaluationPeriods"] == 1

    def test_backstop_does_not_fire_on_an_idle_queue(self):
        """SQS publishes no age datapoint for an empty queue, and empty is fine."""
        assert self._backstop(_managed_queue()[0])["TreatMissingData"] == "notBreaching"

    def test_backstop_publishes_to_the_platform_topic(self):
        assert self._backstop(_managed_queue()[0])["AlarmActions"]

    def test_backstop_name_is_traceable_to_its_queue(self):
        assert (
            self._backstop(_managed_queue()[0])["AlarmName"]
            == f"{PREFIX}-{ENV}-index-assets-dlq-depth"
        )

    def test_backstop_description_points_at_the_escalator(self):
        description = self._backstop(_managed_queue()[0])["AlarmDescription"]
        assert "escalator" in description.lower()
        assert f"{PREFIX}-{ENV}-index-assets-dlq" in description

    def test_backstop_is_still_created_without_a_topic(self):
        """A missing topic must not silently skip the backstop. The escalation
        alarm IS skipped without a topic: it has no backstop role, and an alarm
        nobody hears is the failure mode the construct exists to remove."""
        template, _ = _managed_queue(alarm_topic=None)
        template.resource_count_is("AWS::CloudWatch::Alarm", 1)
        assert self._backstop(template)["MetricName"] == "ApproximateAgeOfOldestMessage"


# ---------------------------------------------------------------------------
# Discovery tags
# ---------------------------------------------------------------------------


class TestDiscoveryTags:
    def test_both_queues_are_marked_managed(self):
        template, _ = _managed_queue()
        for properties in _queues_by_name(template).values():
            assert _tag_map(properties)[PlatformObservability.TAG_MANAGED] == "true"

    def test_role_distinguishes_main_from_dlq(self):
        """Lets the reader pair a queue with its DLQ without parsing names."""
        template, _ = _managed_queue()
        queues = _queues_by_name(template)
        main = _tag_map(queues[f"{PREFIX}-{ENV}-index-assets"])
        dlq = _tag_map(queues[f"{PREFIX}-{ENV}-index-assets-dlq"])
        assert main[PlatformObservability.TAG_ROLE] == PlatformObservability.TAG_ROLE_MAIN
        assert dlq[PlatformObservability.TAG_ROLE] == PlatformObservability.TAG_ROLE_DLQ

    def test_domain_is_tagged_on_both(self):
        template, _ = _managed_queue()
        for properties in _queues_by_name(template).values():
            assert _tag_map(properties)[PlatformObservability.TAG_DOMAIN] == "assets"

    def test_dlq_records_its_replay_target(self):
        """This is what lets replay work with no per-domain code."""
        template, _ = _managed_queue()
        dlq = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets-dlq"]
        assert (
            _tag_map(dlq)[PlatformObservability.TAG_REPLAY_TARGET] == f"{PREFIX}-{ENV}-index-assets"
        )

    def test_replay_target_is_a_name_not_a_ref(self):
        """A URL tag would be a Ref to the main queue, which already depends on the
        DLQ through its redrive policy — an undeployable dependency cycle."""
        template, _ = _managed_queue()
        dlq = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets-dlq"]
        target = _tag_map(dlq)[PlatformObservability.TAG_REPLAY_TARGET]
        assert isinstance(target, str)

    def test_main_queue_has_no_replay_target(self):
        template, _ = _managed_queue()
        main = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets"]
        assert PlatformObservability.TAG_REPLAY_TARGET not in _tag_map(main)

    def test_dlq_kind_is_redrive(self):
        template, _ = _managed_queue()
        dlq = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets-dlq"]
        assert (
            _tag_map(dlq)[PlatformObservability.TAG_DLQ_KIND]
            == PlatformObservability.DLQ_KIND_REDRIVE
        )

    def test_extra_tags_apply_to_both_queues(self):
        template, _ = _managed_queue(extra_tags={"medialake:tier": "projector"})
        for properties in _queues_by_name(template).values():
            assert _tag_map(properties)["medialake:tier"] == "projector"


# ---------------------------------------------------------------------------
# Redrive policy
# ---------------------------------------------------------------------------


class TestRedrivePolicy:
    def test_main_queue_redrives_to_its_dlq(self):
        template, _ = _managed_queue()
        main = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets"]
        assert "RedrivePolicy" in main

    def test_default_max_receive_count_matches_the_platform_default(self):
        template, _ = _managed_queue()
        main = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets"]
        assert (
            main["RedrivePolicy"]["maxReceiveCount"]
            == PlatformObservability.DEFAULT_MAX_RECEIVE_COUNT
        )

    def test_max_receive_count_is_overridable(self):
        template, _ = _managed_queue(max_receive_count=5)
        main = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets"]
        assert main["RedrivePolicy"]["maxReceiveCount"] == 5

    def test_dlq_has_no_redrive_policy_of_its_own(self):
        """A DLQ with a DLQ would hide the failure one level deeper."""
        template, _ = _managed_queue()
        dlq = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets-dlq"]
        assert "RedrivePolicy" not in dlq


# ---------------------------------------------------------------------------
# Retention
# ---------------------------------------------------------------------------


class TestRetention:
    def test_dlq_retains_for_the_sqs_maximum_by_default(self):
        template, _ = _managed_queue()
        dlq = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets-dlq"]
        assert dlq["MessageRetentionPeriod"] == 14 * 24 * 3600

    def test_main_queue_retention_is_not_forced(self):
        """Some queues carry gauges that are worthless when stale and correctly
        expire in minutes; the construct must not override that."""
        template, _ = _managed_queue(retention_period=Duration.minutes(10))
        main = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets"]
        assert main["MessageRetentionPeriod"] == 600

    def test_dlq_retention_is_overridable(self):
        template, _ = _managed_queue(dlq_retention_period=Duration.days(4))
        dlq = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets-dlq"]
        assert dlq["MessageRetentionPeriod"] == 4 * 24 * 3600

    def test_visibility_timeout_is_passed_through(self):
        template, _ = _managed_queue(visibility_timeout=Duration.seconds(360))
        main = _queues_by_name(template)[f"{PREFIX}-{ENV}-index-assets"]
        assert main["VisibilityTimeout"] == 360


# ---------------------------------------------------------------------------
# Escalation — the consumer
# ---------------------------------------------------------------------------

ESCALATOR_ARN = "arn:aws:lambda:us-east-1:123456789012:function:ml2-dev-lambda-dlq-escalator"


class TestEscalation:
    """The alarm says something is stuck; the escalator is what preserves *what*.

    A dead-letter queue with an alarm and no consumer still loses the message after
    14 days — which was the state of all 27 of them. These tests pin that requesting
    an escalator produces a real event source mapping with partial-batch reporting,
    and that omitting one is visible rather than silent.
    """

    def test_requesting_an_escalator_creates_an_event_source_mapping(self):
        template, _ = _managed_queue(escalator_function_arn=ESCALATOR_ARN)
        template.resource_count_is("AWS::Lambda::EventSourceMapping", 1)

    def test_the_mapping_reads_the_dead_letter_queue_not_the_main_queue(self):
        """Reading the main queue would steal work from its real consumer."""
        template, queue = _managed_queue(escalator_function_arn=ESCALATOR_ARN)
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        source = next(iter(mappings.values()))["Properties"]["EventSourceArn"]
        assert source == {"Fn::GetAtt": [_logical_id(template, queue.dlq), "Arn"]}

    def test_the_mapping_targets_the_escalator_arn(self):
        template, _ = _managed_queue(escalator_function_arn=ESCALATOR_ARN)
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        assert next(iter(mappings.values()))["Properties"]["FunctionName"] == ESCALATOR_ARN

    def test_the_mapping_reports_partial_batch_failures(self):
        """Without this, one unwritable record forces redelivery of its whole batch
        indefinitely and the queue stops draining behind it."""
        template, _ = _managed_queue(escalator_function_arn=ESCALATOR_ARN)
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        properties = next(iter(mappings.values()))["Properties"]
        assert properties["FunctionResponseTypes"] == ["ReportBatchItemFailures"]

    def test_the_mapping_uses_the_shared_batch_settings(self):
        """Shared so all ~27 mappings cannot drift apart."""
        template, _ = _managed_queue(escalator_function_arn=ESCALATOR_ARN)
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        properties = next(iter(mappings.values()))["Properties"]
        assert properties["BatchSize"] == PlatformObservability.ESCALATOR_BATCH_SIZE
        assert (
            properties["MaximumBatchingWindowInSeconds"]
            == PlatformObservability.ESCALATOR_BATCHING_WINDOW_SECONDS
        )

    def test_omitting_the_escalator_creates_no_mapping(self):
        """The escape hatch. It exists so the construct's own unit tests have
        something to point at, not as a supported production configuration — a queue
        without a consumer is the defect this phase exists to remove."""
        template, _ = _managed_queue()
        template.resource_count_is("AWS::Lambda::EventSourceMapping", 0)

    def test_a_standalone_dead_letter_queue_is_also_consumed(self):
        """These were the least-watched queues in the platform, so they matter most."""
        template = _managed_dlq(escalator_function_arn=ESCALATOR_ARN)
        template.resource_count_is("AWS::Lambda::EventSourceMapping", 1)
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        assert next(iter(mappings.values()))["Properties"]["FunctionName"] == ESCALATOR_ARN

    def test_a_fifo_dead_letter_queue_is_consumed_too(self):
        template, _ = _managed_queue(
            name="graph-sync", fifo=True, escalator_function_arn=ESCALATOR_ARN
        )
        template.resource_count_is("AWS::Lambda::EventSourceMapping", 1)

    def test_the_construct_exposes_the_mapping(self):
        _, queue = _managed_queue(escalator_function_arn=ESCALATOR_ARN)
        assert queue.escalation is not None

    def test_the_construct_exposes_none_when_unwired(self):
        _, queue = _managed_queue()
        assert queue.escalation is None


def _logical_id(template: Template, resource) -> str:
    """Resolve a construct's synthesized logical id by matching its queue name."""
    for logical_id, body in template.find_resources("AWS::SQS::Queue").items():
        if body["Properties"].get("QueueName") == resource.node.default_child.queue_name:
            return logical_id
    raise AssertionError("queue not found in template")


# ---------------------------------------------------------------------------
# Encryption and transport
# ---------------------------------------------------------------------------


class TestEncryptionAndTransport:
    """Not options. Before the construct, 4 queues out of 60 set these — the other
    56 had not decided against them, they had never decided at all. Same failure
    mode as the missing alarms, so the construct decides once for everyone."""

    def test_both_queues_are_encrypted_at_rest(self):
        template, _ = _managed_queue()
        for queue in _queues_by_name(template).values():
            assert queue["SqsManagedSseEnabled"] is True

    def test_a_customer_managed_key_can_be_requested(self):
        template, _ = _managed_queue(encryption=sqs.QueueEncryption.KMS_MANAGED)
        for queue in _queues_by_name(template).values():
            assert "KmsMasterKeyId" in queue

    def test_both_queues_deny_plaintext_transport(self):
        template, _ = _managed_queue()
        policies = template.find_resources("AWS::SQS::QueuePolicy")
        assert len(policies) == 2
        for policy in policies.values():
            statements = policy["Properties"]["PolicyDocument"]["Statement"]
            denies = [
                s
                for s in statements
                if s["Effect"] == "Deny"
                and s.get("Condition", {}).get("Bool", {}).get("aws:SecureTransport") == "false"
            ]
            assert len(denies) == 1

    def test_the_standalone_dlq_is_encrypted_and_tls_only(self):
        template = _managed_dlq()
        queue = next(iter(_queues_by_name(template).values()))
        assert queue["SqsManagedSseEnabled"] is True
        policies = template.find_resources("AWS::SQS::QueuePolicy")
        assert len(policies) == 1


# ---------------------------------------------------------------------------
# FIFO
# ---------------------------------------------------------------------------


class TestFifo:
    def test_both_names_get_the_required_suffix(self):
        """SQS rejects a FIFO queue whose name does not end in .fifo."""
        template, _ = _managed_queue(name="graph-sync", fifo=True)
        names = set(_queues_by_name(template))
        assert names == {
            f"{PREFIX}-{ENV}-graph-sync.fifo",
            f"{PREFIX}-{ENV}-graph-sync-dlq.fifo",
        }

    def test_both_queues_are_fifo(self):
        template, _ = _managed_queue(name="graph-sync", fifo=True)
        for properties in _queues_by_name(template).values():
            assert properties["FifoQueue"] is True

    def test_content_based_deduplication_applies_to_the_main_queue(self):
        template, _ = _managed_queue(name="graph-sync", fifo=True, content_based_deduplication=True)
        main = _queues_by_name(template)[f"{PREFIX}-{ENV}-graph-sync.fifo"]
        assert main["ContentBasedDeduplication"] is True

    def test_alarm_name_drops_the_fifo_suffix(self):
        template, _ = _managed_queue(name="graph-sync", fifo=True)
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm", {"AlarmName": f"{PREFIX}-{ENV}-graph-sync-dlq-depth"}
        )

    def test_a_name_already_ending_in_fifo_is_not_doubled(self):
        template, _ = _managed_queue(name="graph-sync.fifo", fifo=True)
        names = set(_queues_by_name(template))
        assert f"{PREFIX}-{ENV}-graph-sync.fifo" in names
        assert not any(name.endswith(".fifo.fifo") for name in names)


# ---------------------------------------------------------------------------
# Standalone Lambda-failure DLQ
# ---------------------------------------------------------------------------


class TestManagedDeadLetterQueue:
    def test_creates_one_queue_only(self):
        """A Lambda async failure destination has no partner queue."""
        template = _managed_dlq()
        template.resource_count_is("AWS::SQS::Queue", 1)

    def test_appends_the_dlq_suffix(self):
        template = _managed_dlq()
        assert set(_queues_by_name(template)) == {f"{PREFIX}-{ENV}-user-deprovision-dlq"}

    def test_does_not_double_the_suffix(self):
        template = _managed_dlq(name="user-deprovision-dlq")
        assert set(_queues_by_name(template)) == {f"{PREFIX}-{ENV}-user-deprovision-dlq"}

    def test_is_alarmed_like_any_other_dlq(self):
        """These were the least-watched queues in the platform, because a Lambda's
        dead_letter_queue= reads like configuration rather than a place work
        accumulates."""
        template = _managed_dlq()
        template.resource_count_is("AWS::CloudWatch::Alarm", 2)
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm", {"Threshold": 0, "ComparisonOperator": "GreaterThanThreshold"}
        )

    def test_is_tagged_for_discovery(self):
        template = _managed_dlq()
        tags = _tag_map(next(iter(_queues_by_name(template).values())))
        assert tags[PlatformObservability.TAG_MANAGED] == "true"
        assert tags[PlatformObservability.TAG_ROLE] == PlatformObservability.TAG_ROLE_DLQ
        assert tags[PlatformObservability.TAG_DOMAIN] == "users"

    def test_kind_marks_it_as_a_lambda_failure_destination(self):
        """The inbox offers inspect and discard for these, not replay: a failed
        async invocation is retried by re-invoking, not by re-queueing."""
        template = _managed_dlq()
        tags = _tag_map(next(iter(_queues_by_name(template).values())))
        assert (
            tags[PlatformObservability.TAG_DLQ_KIND]
            == PlatformObservability.DLQ_KIND_LAMBDA_FAILURE
        )

    def test_carries_no_replay_target(self):
        template = _managed_dlq()
        tags = _tag_map(next(iter(_queues_by_name(template).values())))
        assert PlatformObservability.TAG_REPLAY_TARGET not in tags

    def test_has_no_redrive_policy(self):
        template = _managed_dlq()
        properties = next(iter(_queues_by_name(template).values()))
        assert "RedrivePolicy" not in properties

    def test_retains_for_the_sqs_maximum_by_default(self):
        template = _managed_dlq()
        properties = next(iter(_queues_by_name(template).values()))
        assert properties["MessageRetentionPeriod"] == 14 * 24 * 3600

    def test_queue_alias_returns_the_dlq(self):
        """Call sites pass it straight into a Lambda destination."""
        stack, topic = _stack()
        managed = ManagedDeadLetterQueue(
            stack,
            "Deprovision",
            ManagedDeadLetterQueueProps(
                name="user-deprovision",
                environment=ENV,
                resource_prefix=PREFIX,
                domain="users",
                alarm_topic=topic,
            ),
        )
        assert managed.queue is managed.dlq


# ---------------------------------------------------------------------------
# Accessors and grants
# ---------------------------------------------------------------------------


class TestAccessors:
    def test_exposes_both_queues(self):
        _, managed = _managed_queue()
        assert managed.queue is not managed.dlq

    def test_exposes_the_alarm(self):
        _, managed = _managed_queue()
        assert managed.alarm is not None

    def test_url_and_arn_delegate_to_the_main_queue(self):
        _, managed = _managed_queue()
        assert managed.queue_url == managed.queue.queue_url
        assert managed.queue_arn == managed.queue.queue_arn

    @pytest.mark.parametrize("method", ["grant_consume", "grant_send", "grant_dlq_consume"])
    def test_grant_helpers_exist(self, method):
        _, managed = _managed_queue()
        assert callable(getattr(managed, method))


# ---------------------------------------------------------------------------
# Removal policy
# ---------------------------------------------------------------------------


class TestRemovalPolicy:
    def test_retain_is_honoured_on_both_queues(self):
        template, _ = _managed_queue(removal_policy=RemovalPolicy.RETAIN)
        for resource in template.find_resources("AWS::SQS::Queue").values():
            assert resource.get("DeletionPolicy") == "Retain"


class TestEscalatorEventSourceMappingIsAcceptableToLambda:
    """Two constraints Lambda enforces at CREATE time, not at synth time.

    Both of these got through synth, through every unit test, and through a synth
    against an account where these stacks already existed — then failed a greenfield
    DataPlaneStack deploy. DataPlaneStack's own tests are quarantined, so nothing
    constructed these queues in CI at all. These tests exist because "it synthesised"
    proved nothing about whether Lambda would accept the mapping.
    """

    def test_a_dlq_visibility_timeout_covers_the_escalator_function_timeout(self):
        """Lambda refuses an SQS event source whose queue visibility timeout is below
        the consuming function's timeout — a redelivery mid-invocation would let two
        invocations process one message. The SQS default is 30s; the escalator runs
        for up to 300s."""
        stack = Stack(App(), "VisibilityStack")
        ManagedQueue(
            stack,
            "Q",
            props=ManagedQueueProps(
                name="thing",
                environment="dev",
                resource_prefix="ml2",
                domain="assets",
                escalator_function_arn="arn:aws:lambda:us-east-1:1:function:escalator",
            ),
        )
        template = Template.from_stack(stack)
        queues = template.find_resources("AWS::SQS::Queue")
        dlqs = [
            q for q in queues.values() if str(q["Properties"].get("QueueName", "")).endswith("-dlq")
        ]
        assert dlqs, "no dead-letter queue was created"
        for dlq in dlqs:
            assert (
                dlq["Properties"]["VisibilityTimeout"]
                >= PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
            )

    def test_a_standalone_dlq_visibility_timeout_covers_it_too(self):
        stack = Stack(App(), "StandaloneVisibilityStack")
        ManagedDeadLetterQueue(
            stack,
            "D",
            props=ManagedDeadLetterQueueProps(
                name="async-failures",
                environment="dev",
                resource_prefix="ml2",
                domain="assets",
                escalator_function_arn="arn:aws:lambda:us-east-1:1:function:escalator",
            ),
        )
        template = Template.from_stack(stack)
        (dlq,) = template.find_resources("AWS::SQS::Queue").values()
        assert (
            dlq["Properties"]["VisibilityTimeout"]
            >= PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
        )

    def test_a_fifo_dlq_gets_no_batching_window(self):
        """Lambda rejects a batching window on a FIFO event source outright."""
        stack = Stack(App(), "FifoStack")
        ManagedQueue(
            stack,
            "Q",
            props=ManagedQueueProps(
                name="ordered",
                environment="dev",
                resource_prefix="ml2",
                domain="entities",
                fifo=True,
                content_based_deduplication=True,
                escalator_function_arn="arn:aws:lambda:us-east-1:1:function:escalator",
            ),
        )
        template = Template.from_stack(stack)
        (mapping,) = template.find_resources("AWS::Lambda::EventSourceMapping").values()
        assert "MaximumBatchingWindowInSeconds" not in mapping["Properties"]
        # The batch size still applies — FIFO delivery is serialised per message
        # group, so the window bought nothing that the batch size does not.
        assert mapping["Properties"]["BatchSize"] == PlatformObservability.ESCALATOR_BATCH_SIZE

    def test_a_standard_dlq_keeps_its_batching_window(self):
        """The control: dropping the window everywhere would be the wrong fix."""
        stack = Stack(App(), "StandardStack")
        ManagedQueue(
            stack,
            "Q",
            props=ManagedQueueProps(
                name="unordered",
                environment="dev",
                resource_prefix="ml2",
                domain="assets",
                escalator_function_arn="arn:aws:lambda:us-east-1:1:function:escalator",
            ),
        )
        template = Template.from_stack(stack)
        (mapping,) = template.find_resources("AWS::Lambda::EventSourceMapping").values()
        assert (
            mapping["Properties"]["MaximumBatchingWindowInSeconds"]
            == PlatformObservability.ESCALATOR_BATCHING_WINDOW_SECONDS
        )


# ---------------------------------------------------------------------------
# The escalation-arrival alarm (durable-event review DEH-009)
# ---------------------------------------------------------------------------


class TestEscalationAlarm:
    """The depth alarm samples every 5 minutes; the escalator drains a DLQ in
    seconds. A failure can come and go between two samples. The escalator writes
    ``DlqEventEscalatedByQueue`` on every record it stores, so an alarm on THAT,
    dimensioned to this queue, cannot miss one."""

    def _escalation_alarm(self, template):
        alarms = template.find_resources(
            "AWS::CloudWatch::Alarm",
            {"Properties": {"MetricName": "DlqEventEscalatedByQueue"}},
        )
        assert len(alarms) == 1, alarms
        return next(iter(alarms.values()))["Properties"]

    def test_it_watches_the_escalators_metric_in_its_namespace(self):
        template, _ = _managed_queue()
        props = self._escalation_alarm(template)
        assert props["Namespace"] == "MediaLake"
        assert props["Statistic"] == "Sum"
        assert props["Period"] == 60
        assert props["Threshold"] == 0
        assert props["ComparisonOperator"] == "GreaterThanThreshold"

    def test_its_dimension_set_is_exactly_what_the_escalator_emits(self):
        """CloudWatch matches an alarm to a metric by its EXACT dimension set. The
        escalator emits a (Domain, Queue) series for this alarm and a separate
        (Domain, Queue, FailurePath) series for dashboards; an alarm declared on
        any other set would watch a series that never receives a datapoint."""
        template, _ = _managed_queue()
        dims = {d["Name"]: d["Value"] for d in self._escalation_alarm(template)["Dimensions"]}
        assert set(dims) == {"Domain", "Queue"}
        assert dims["Domain"] == "assets"
        # The escalator reads FROM the DLQ, so its Queue dimension is the DLQ's name.
        assert dims["Queue"] == f"{PREFIX}-{ENV}-index-assets-dlq"

    def test_it_notifies_the_platform_topic(self):
        template, _ = _managed_queue()
        props = self._escalation_alarm(template)
        assert props["AlarmActions"], "escalation alarm has no action"

    def test_a_standalone_dlq_gets_one_too(self):
        template = _managed_dlq()
        props = self._escalation_alarm(template)
        assert {d["Name"] for d in props["Dimensions"]} == {"Domain", "Queue"}
