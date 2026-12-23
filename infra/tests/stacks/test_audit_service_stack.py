"""CDK tests for AuditServiceStack.

Tests that the AuditServiceStack correctly:
- Creates 4 Lambda functions (worker, retry, deprovision, API)
- Creates SQS event source mappings for worker and retry
- Creates the EventBridge rule for domain events
- Creates API Gateway deployment custom resource

There is no purge schedule: expired records leave DynamoDB via native TTL
(``expires_at``), and the searchable index ages out via ISM.
"""

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.audit_service_stack import AuditServiceStack, AuditServiceStackProps
from stacks.core_stack import CoreStack, CoreStackProps
from stacks.data_plane_stack import DataPlaneStack, DataPlaneStackProps


def _create_stack(
    environment: str = "dev",
    resource_prefix: str = "mlake",
    **audit_props,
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
    DataPlaneStack(
        app,
        f"DataPlane-{environment}",
        props=DataPlaneStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            core=core,
        ),
        env=env,
    )
    stack = AuditServiceStack(
        app,
        f"Audit-{environment}",
        props=AuditServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
            **audit_props,
        ),
        env=env,
    )
    return Template.from_stack(stack)


@pytest.fixture(scope="module")
def template():
    """Module-scoped fixture: synthesize the stack once for all tests."""
    return _create_stack()


class TestLambdaFunctions:
    def test_four_lambda_functions_created(self, template):
        # Count only application Lambdas (exclude custom resource Lambdas)
        resources = template.find_resources("AWS::Lambda::Function")
        app_lambdas = [
            lid
            for lid, res in resources.items()
            if "Custom" not in lid and "LogRetention" not in lid and "Provider" not in lid
        ]
        assert len(app_lambdas) >= 4

    def test_worker_lambda_has_sqs_event_source(self, template):
        template.has_resource(
            "AWS::Lambda::EventSourceMapping",
            {
                "Properties": Match.object_like({"BatchSize": 10}),
            },
        )

    def test_retry_worker_has_sqs_event_source(self, template):
        template.has_resource(
            "AWS::Lambda::EventSourceMapping",
            {
                "Properties": Match.object_like({"BatchSize": 5}),
            },
        )


class TestEventBridgeRule:
    def test_all_domain_events_rule_exists(self, template):
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like({"source": [{"prefix": "media-lake."}]}),
            },
        )

    def test_no_purge_schedule_remains(self, template):
        """DynamoDB native TTL replaced the daily purge Scan; a scheduled rule
        reappearing here means the purge worker came back."""
        for rule in template.find_resources("AWS::Events::Rule").values():
            assert "ScheduleExpression" not in rule["Properties"]


class TestApiGateway:
    def test_api_deployment_custom_resource_exists(self, template):
        # The createDeployment provider is shared platform-wide (ApiStack hosts it);
        # a service stack only carries a trigger custom resource pointing at it.
        triggers = template.find_resources("AWS::CloudFormation::CustomResource")
        assert triggers, "audit stack must trigger an API Gateway deployment"


def _consumer_ceilings(template, function_fragment: str) -> list[int | None]:
    """MaximumConcurrency of every SQS mapping whose target function id contains the fragment."""
    out: list[int | None] = []
    for mapping in template.find_resources("AWS::Lambda::EventSourceMapping").values():
        target = str(mapping["Properties"].get("FunctionName"))
        if function_fragment in target:
            scaling = mapping["Properties"].get("ScalingConfig") or {}
            out.append(scaling.get("MaximumConcurrency"))
    return out


class TestQueueConsumerCeiling:
    """An unbounded SQS consumer scales until it owns the account's Lambda pool.

    On a 38-asset bulk ingest the lineage projector reached 707 concurrent executions,
    the audit worker 410 and the playback writer 171 of the account's 1000, which
    throttled the Models Service control plane into 500s on synchronous calls and failed
    two diarizations. These consumers are asynchronous fan-in work: the queue is the
    right place for the wait.
    """

    def test_audit_worker_is_bounded(self, template):
        ceilings = _consumer_ceilings(template, "AuditWorkerFn")
        assert ceilings, "no event source mapping found for AuditWorkerFn"
        assert ceilings == [40] * len(ceilings)


class TestArchiveQueueRedrive:
    def test_throttled_receives_of_the_single_flight_archiver_do_not_dead_letter(self, template):
        """The archiver runs at reserved concurrency 1 and the SQS poller runs
        several batches at once, so throttled receives are routine; each counts
        toward maxReceiveCount. At the default 3 a busy period sent good audit
        events to the DLQ."""
        from constants import ColdTier

        queues = template.find_resources(
            "AWS::SQS::Queue",
            {"Properties": {"QueueName": Match.string_like_regexp("audit-archive$")}},
        )
        assert len(queues) == 1
        (queue,) = queues.values()
        redrive = queue["Properties"]["RedrivePolicy"]
        assert redrive["maxReceiveCount"] == ColdTier.AUDIT_ARCHIVE_MAX_RECEIVE_COUNT == 20


class TestDeprovisionPublish:
    def test_deprovision_role_can_publish_tenant_data_erased(self, template):
        """The erasure ack (TenantDataErased) needs PutEvents on the app bus."""
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [
                            Match.object_like(
                                {
                                    "Action": "events:PutEvents",
                                    "Effect": "Allow",
                                    "Resource": Match.object_like(
                                        {
                                            "Fn::Join": Match.array_with(
                                                [
                                                    Match.array_with(
                                                        [
                                                            Match.string_like_regexp(
                                                                "event-bus/mlake-dev-events"
                                                            )
                                                        ]
                                                    )
                                                ]
                                            )
                                        }
                                    ),
                                }
                            )
                        ]
                    )
                }
            },
        )
