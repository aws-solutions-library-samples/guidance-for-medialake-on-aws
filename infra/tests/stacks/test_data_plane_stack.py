"""CDK tests for DataPlaneStack.

Tests that the DataPlaneStack correctly:
- Creates an EventBridge event bus
- Creates DynamoDB GlobalTables with PAY_PER_REQUEST and PITR
- Publishes SSM parameters for EventBridge
(The audit tables and queues moved to AuditServiceStack; see test_audit_service_stack.py.)
"""

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.core_stack import CoreStack, CoreStackProps
from stacks.data_plane_stack import DataPlaneStack, DataPlaneStackProps


def _create_stack(
    environment: str = "dev",
    resource_prefix: str = "mlake",
) -> Template:
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    core = CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
        ),
        env=env,
    )
    stack = DataPlaneStack(
        app,
        f"DataPlane-{environment}",
        props=DataPlaneStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            core=core,
        ),
        env=env,
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template():
    """Module-scoped fixture: synthesize the stack once for all tests."""
    return _create_stack()


class TestEventBridge:
    def test_event_bus_exists(self, template):
        template.has_resource_properties(
            "AWS::Events::EventBus",
            {"Name": Match.string_like_regexp("events")},
        )


class TestDynamoDbTables:
    """The data plane's tables are GlobalTables; every one is on-demand with PITR."""

    def test_tables_use_pay_per_request(self, template):
        tables = template.find_resources("AWS::DynamoDB::GlobalTable")
        assert tables
        for logical_id, table in tables.items():
            assert table["Properties"]["BillingMode"] == "PAY_PER_REQUEST", logical_id

    def test_tables_have_pitr_enabled_except_the_rewritten_health_snapshot(self, template):
        """Health snapshots are overwritten every cycle, so only they run without PITR."""
        tables = template.find_resources("AWS::DynamoDB::GlobalTable")
        assert tables
        for logical_id, table in tables.items():
            enabled = [
                r["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"]
                for r in table["Properties"]["Replicas"]
            ]
            expected = "HealthSnapshot" not in logical_id
            assert all(e is expected for e in enabled), logical_id


class TestPublishFailedAlarm:
    """Layer 0 of the durable handoff. A rejected PutEvents entry never exists
    downstream, so no queue or DLQ can show it; this is the only alarm that can."""

    def _alarm(self, template):
        alarms = template.find_resources(
            "AWS::CloudWatch::Alarm",
            {"Properties": {"MetricName": "PublishFailed"}},
        )
        assert len(alarms) == 1, alarms
        return next(iter(alarms.values()))["Properties"]

    def test_it_watches_the_undimensioned_series_the_publisher_emits(self, template):
        """``shared_utilities.events`` writes ``[[], [Source, DetailType]]``; an
        alarm matches one exact dimension set, so it must be the empty one. The
        per-queue escalation alarm missed for a year on exactly this."""
        props = self._alarm(template)
        assert props["Namespace"] == "MediaLake/Events"
        assert "Dimensions" not in props

    def test_any_failure_in_a_minute_alarms(self, template):
        props = self._alarm(template)
        assert props["Statistic"] == "Sum"
        assert props["Period"] == 60
        assert props["Threshold"] == 0
        assert props["ComparisonOperator"] == "GreaterThanThreshold"
        assert props["EvaluationPeriods"] == 1
        assert props["TreatMissingData"] == "notBreaching"

    def test_it_publishes_to_the_platform_topic(self, template):
        assert self._alarm(template)["AlarmActions"]

    def test_the_description_tells_an_operator_where_to_look(self, template):
        description = self._alarm(template)["AlarmDescription"]
        assert "does not exist downstream" in description
        assert "Source" in description and "DetailType" in description


class TestReleaseFlagReadFailedAlarm:
    """A service that cannot read release flags answers each flag's default and tells its
    caller nothing. This alarm is the only place a broken reader shows."""

    def _alarm(self, template):
        alarms = template.find_resources(
            "AWS::CloudWatch::Alarm",
            {"Properties": {"MetricName": "ReadFailed"}},
        )
        assert len(alarms) == 1, alarms
        return next(iter(alarms.values()))["Properties"]

    def test_it_watches_the_undimensioned_series_the_reader_emits(self, template):
        """``shared_utilities.release_flags`` writes ``[[], [Service]]``; an alarm matches
        one exact dimension set, so it must be the empty one."""
        props = self._alarm(template)
        assert props["Namespace"] == "MediaLake/ReleaseFlags"
        assert "Dimensions" not in props

    def test_it_matches_the_names_the_reader_writes(self):
        """The reader lives in the shared layer and cannot import infra constants, so the
        two spellings are pinned to each other here."""
        import re
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[3]
            / "layers/shared-utilities/python/shared_utilities/release_flags.py"
        ).read_text()
        namespace = re.search(r'^READ_FAILED_NAMESPACE = "([^"]+)"', source, re.MULTILINE)
        metric = re.search(r'^READ_FAILED_METRIC = "([^"]+)"', source, re.MULTILINE)
        assert namespace and namespace.group(1) == "MediaLake/ReleaseFlags"
        assert metric and metric.group(1) == "ReadFailed"

    def test_a_lone_failed_read_does_not_alarm_but_a_broken_reader_does(self, template):
        """One slow answer is harmless: the reader keeps its last good values. A reader
        that fails for ten minutes is broken. More than 3 failures in each of two
        5-minute periods in a row."""
        props = self._alarm(template)
        assert props["Statistic"] == "Sum"
        assert props["Period"] == 300
        assert props["Threshold"] == 3
        assert props["ComparisonOperator"] == "GreaterThanThreshold"
        assert props["EvaluationPeriods"] == 2
        assert props["DatapointsToAlarm"] == 2
        assert props["TreatMissingData"] == "notBreaching"

    def test_it_publishes_to_the_platform_topic(self, template):
        assert self._alarm(template)["AlarmActions"]

    def test_the_description_tells_an_operator_where_to_look(self, template):
        description = self._alarm(template)["AlarmDescription"]
        assert "default" in description
        assert "Service" in description
        assert "PLATFORM_API_BASE_URL" in description


class TestSsmParameters:
    def test_eventbus_ssm_param_exists(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": Match.string_like_regexp("eventbus/name")},
        )


class TestSearchKbSupplementalBucket:
    """The multimodal storage destination shared by every tenant's Bedrock KB."""

    def _bucket(self, template):
        buckets = template.find_resources("AWS::S3::Bucket")
        matching = [
            b["Properties"] for rid, b in buckets.items() if "SearchKbSupplementalBucket" in rid
        ]
        assert len(matching) == 1, "expected exactly one KB supplemental bucket"
        return matching[0]

    def test_it_is_private_and_encrypted(self, template):
        props = self._bucket(template)
        pab = props["PublicAccessBlockConfiguration"]
        assert all(pab[k] for k in pab)
        algo = props["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]
        assert algo["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "AES256"

    def test_it_has_no_expiry_rule(self, template):
        """Bedrock's `aws/` prefix holds the KB's served content; expiring it breaks the KB.
        Transient data is Bedrock's to delete and the provider-delete path purges the rest."""
        rules = self._bucket(template)["LifecycleConfiguration"]["Rules"]
        assert not any("ExpirationInDays" in r for r in rules)

    def test_its_name_is_published_to_ssm(self, template):
        params = template.find_resources("AWS::SSM::Parameter")
        names = {p["Properties"]["Name"] for p in params.values()}
        assert any(n.endswith("/search/kb-supplemental-bucket-name") for n in names)

    def test_the_proxy_mirror_bucket_is_separate_and_published(self, template):
        """Bedrock refuses a data source in the supplemental bucket, so the mirror is its own."""
        buckets = template.find_resources("AWS::S3::Bucket")
        assert any("SearchKbSourceBucket" in rid for rid in buckets)
        params = template.find_resources("AWS::SSM::Parameter")
        names = {p["Properties"]["Name"] for p in params.values()}
        assert any(n.endswith("/search/kb-source-bucket-name") for n in names)
