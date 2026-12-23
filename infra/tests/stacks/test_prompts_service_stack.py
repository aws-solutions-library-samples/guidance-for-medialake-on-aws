"""CDK assertion tests for PromptsServiceStack (prompts v3).

Verifies the stack creates the three DynamoDB tables (prompts, executions with its
stream, the event outbox), the API Lambda + the workers, the queues and DLQs, the
inbound EventBridge rules and schedules, the required IAM, the API deployment
trigger, and uses SSM-only refs.

"""

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from stacks.prompts_service_stack import PromptsServiceStack, PromptsServiceStackProps
from tests._consumer_routes import consumer_template


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


def _template(app: App, env: Environment) -> Template:
    stack = PromptsServiceStack(
        app,
        "Prompts-dev",
        props=PromptsServiceStackProps(
            environment="dev",
            resource_prefix="mlake",
            event_bus_name="mlake-dev-events",
        ),
        env=env,
    )
    return consumer_template(Template.from_stack(stack))


class TestTables:
    def test_creates_three_dynamodb_tables(self, app, env):
        """prompts, prompt-executions and the prompt-outbox."""
        template = _template(app, env)
        # The shared DynamoDBTable construct uses TableV2 -> AWS::DynamoDB::GlobalTable.
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 3)

    def test_executions_table_has_stream(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"StreamSpecification": Match.object_like({"StreamViewType": "NEW_AND_OLD_IMAGES"})},
        )


class TestLambdas:
    def test_creates_api_and_six_workers(self, app, env):
        """API + usage-ingest + usage-aggregate + name-history relay + bindings
        projection + purge + outbox sweep."""
        template = _template(app, env)
        resources = template.find_resources("AWS::Lambda::Function")
        app_lambdas = [
            lid
            for lid, _ in resources.items()
            if not any(x in lid for x in ("Custom", "LogRetention", "Provider", "DeployFn", "Seed"))
        ]
        assert len(app_lambdas) == 7
        for needle in ("NameHistoryRelay", "BindingsProjection", "Purge", "SweepFn"):
            assert any(needle in lid for lid in app_lambdas), needle

    def test_api_handler_is_correct(self, app, env):
        template = _template(app, env)
        template.has_resource_properties("AWS::Lambda::Function", {"Handler": "handler.handler"})

    def test_api_lambda_env_vars(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Lambda::Function",
            {
                "Environment": {
                    "Variables": Match.object_like(
                        {
                            "PROMPTS_TABLE_NAME": Match.any_value(),
                            "PROMPT_EXECUTIONS_TABLE_NAME": Match.any_value(),
                            "PLATFORM_API_BASE_URL": Match.any_value(),
                            # Retention follows the deploy configuration.
                            "PROMPT_EXECUTION_RETENTION_DAYS": "90",
                            "PROMPT_USAGE_ROLLUP_DAYS": "400",
                            "RUNTIME_DATA_BUCKET": Match.any_value(),
                            "OUTBOX_TABLE_NAME": Match.any_value(),
                            "MAX_PROMPT_PASS_COUNT": "10",
                        }
                    )
                }
            },
        )

    def test_payload_grants_stay_on_the_prompts_prefix(self, app, env):
        """The only S3 access is object get/put on ``prompts/*``: no bucket-wide, list or delete."""
        template = _template(app, env)

        def listed(value):
            return [value] if isinstance(value, (str, dict)) else list(value)

        statements = [
            st
            for pol in template.find_resources("AWS::IAM::Policy").values()
            for st in listed(pol["Properties"]["PolicyDocument"]["Statement"])
        ]
        s3_statements = [
            st for st in statements if any(a.startswith("s3:") for a in listed(st["Action"]))
        ]
        assert {st["Sid"] for st in s3_statements} == {"PromptPayloadObjects"}
        # API reads and writes (applied executions); the ingest worker only writes.
        assert sorted(sorted(listed(st["Action"])) for st in s3_statements) == [
            ["s3:GetObject", "s3:PutObject"],
            ["s3:PutObject"],
        ]
        for st in s3_statements:
            assert str(st["Resource"]).endswith("/prompts/*']]}")  # one Fn::Join, one ARN


class TestQueues:
    def test_creates_queue_and_dlq(self, app, env):
        """The usage queue pair, plus the usage-aggregate stream failure destination.

        That third queue is a STANDALONE ManagedDeadLetterQueue: its producer is the
        executions-table stream event-source mapping, which has no source queue to
        pair with. Without it a batch that exhausts its retries is dropped silently
        and the aggregated usage under-counts with nothing to replay.

        The fourth is the name-history relay's DLQ (prompts-table stream): a
        dropped batch there is a rename nobody downstream ever hears about.

        The fifth holds EventsV2 delivery-failure records for the stack's
        subscribers (``app_bus_rule``), which have no source queue either.

        The sixth and seventh are the bindings-projection queue pair, fed by ``PipelinePromptBindingsChanged``.
        """
        template = _template(app, env)
        template.resource_count_is("AWS::SQS::Queue", 7)


class TestEventRules:
    def test_creates_two_bus_rules_and_two_schedules(self, app, env):
        """ModelInvoked and PipelinePromptBindingsChanged on the bus; the outbox
        sweep (every minute) and the purge (daily) on a schedule."""
        template = _template(app, env)
        template.resource_count_is("AWS::Events::Rule", 4)
        template.has_resource_properties("AWS::Events::Rule", {"ScheduleExpression": "rate(1 day)"})
        template.has_resource_properties(
            "AWS::Events::Rule", {"ScheduleExpression": "rate(1 minute)"}
        )

    def test_no_dead_prompt_executed_rule(self, app, env):
        """No code ever published ``PromptExecuted``; the rule is gone."""
        template = _template(app, env)
        rules = template.find_resources("AWS::Events::Rule")
        assert not any(
            "PromptExecuted" in str(r.get("Properties", {}).get("EventPattern", {}))
            for r in rules.values()
        )

    def test_bindings_changed_rule_pattern(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.pipelines"],
                        "detail-type": ["PipelinePromptBindingsChanged"],
                    }
                )
            },
        )

    def test_model_invoked_rule_filters_prompt_id(self, app, env):
        """Only ModelInvoked events carrying a prompt id reach the usage queue.

        Both spellings are admitted on purpose: the Models Service is TypeScript
        and publishes camelCase ``promptId``, while the ingest worker reads either,
        so a publisher-side rename cannot silently zero out usage. This assertion
        still expected the pre-``$or`` snake_case-only shape.
        """
        template = _template(app, env)
        # The Models Service (TypeScript) publishes camelCase ``promptId``; the
        # rule admits snake_case too so a publisher-side change cannot silently
        # zero out usage. Both spellings must stay in the pattern.
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": Match.object_like(
                    {
                        "source": ["media-lake.models"],
                        "detail-type": ["ModelInvoked"],
                        "detail": {
                            "$or": [
                                {"promptId": [{"exists": True}]},
                                {"prompt_id": [{"exists": True}]},
                            ]
                        },
                    }
                )
            },
        )


class TestIAM:
    def test_api_can_put_events(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [Match.object_like({"Action": "events:PutEvents", "Effect": "Allow"})]
                    )
                }
            },
        )

    def test_api_can_invoke_cross_service(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [Match.object_like({"Action": "execute-api:Invoke", "Effect": "Allow"})]
                    )
                }
            },
        )


class TestApiDeployment:
    def test_api_deployment_trigger_exists(self, app, env):
        template = _template(app, env)
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            Match.object_like({"RestApiId": Match.any_value(), "StageName": "v1"}),
        )


class TestSSMOnly:
    def test_no_cfn_imports(self, app, env):
        template = _template(app, env)
        _assert_no_import_value(template.to_json())


def _assert_no_import_value(obj, path=""):
    if isinstance(obj, dict):
        assert "Fn::ImportValue" not in obj, f"Found Fn::ImportValue at {path} — use SSM"
        for key, value in obj.items():
            _assert_no_import_value(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            _assert_no_import_value(item, f"{path}[{i}]")
