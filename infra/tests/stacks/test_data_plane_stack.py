"""CDK tests for DataPlaneStack.

Tests that the DataPlaneStack correctly:
- Creates an EventBridge event bus
- Creates 12 DynamoDB tables with PAY_PER_REQUEST and PITR
- Creates 6 SQS queues (3 primary + 3 DLQs)
- Creates a CloudWatch alarm for the audit retry DLQ
- Publishes SSM parameters for EventBridge, DynamoDB, and SQS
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
    def test_twelve_tables_exist(self, template):
        template.resource_count_is("AWS::DynamoDB::Table", 12)

    def test_tables_use_pay_per_request(self, template):
        template.has_resource_properties(
            "AWS::DynamoDB::Table",
            {"BillingMode": "PAY_PER_REQUEST"},
        )

    def test_tables_have_pitr_enabled(self, template):
        template.has_resource_properties(
            "AWS::DynamoDB::Table",
            {"PointInTimeRecoverySpecification": {"PointInTimeRecoveryEnabled": True}},
        )


class TestSqsQueues:
    def test_six_queues_exist(self, template):
        """3 primary queues + 3 DLQs = 6 total."""
        template.resource_count_is("AWS::SQS::Queue", 6)

    def test_audit_ingest_queue_visibility_60s(self, template):
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {"VisibilityTimeout": 60},
        )

    def test_audit_retry_queue_visibility_120s(self, template):
        template.has_resource_properties(
            "AWS::SQS::Queue",
            {"VisibilityTimeout": 120},
        )


class TestCloudWatchAlarm:
    def test_audit_retry_dlq_alarm_exists(self, template):
        template.resource_count_is("AWS::CloudWatch::Alarm", 1)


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


class TestSsmParameters:
    def test_eventbus_ssm_param_exists(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": Match.string_like_regexp("eventbus/name")},
        )

    def test_audit_table_ssm_param_exists(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": Match.string_like_regexp("dynamo/audit/table-name")},
        )

    def test_audit_ingest_queue_ssm_param_exists(self, template):
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": Match.string_like_regexp("sqs/audit-ingest/url")},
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
