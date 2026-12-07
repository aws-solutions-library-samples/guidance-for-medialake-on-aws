"""CDK assertion tests for CollectionsServiceStack.

The invariants worth asserting in infrastructure (they are invisible in unit
tests and expensive to discover after a deploy):

* The stream filter targets ``SK = META#CORE`` — the authoritative core-row sort
  key. If this drifts the search projection silently stops updating.
* The cleanup rule subscribes to **purge** events only. Routing
  ``AssetSoftDeletedToTrash`` here would delete membership for a *recoverable*
  asset, which decision 9.2 explicitly rejects.
* Every worker has a DLQ, and the rule evaluator has both a schedule and a
  change-driven rule.
"""

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template

from stacks.collections_service_stack import (
    CollectionsServiceStack,
    CollectionsServiceStackProps,
)
from stacks.core_stack import CoreStack, CoreStackProps
from tests._consumer_routes import consumer_template


@pytest.fixture
def app():
    return App()


@pytest.fixture
def env():
    return Environment(account="123456789012", region="us-east-1")


def _create_stack(
    app: App,
    env: Environment,
    environment: str = "dev",
    resource_prefix: str = "mlake",
) -> CollectionsServiceStack:
    CoreStack(
        app,
        f"Core-{environment}",
        props=CoreStackProps(environment=environment, resource_prefix=resource_prefix),
        env=env,
    )
    return CollectionsServiceStack(
        app,
        f"Collections-{environment}",
        props=CollectionsServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )


@pytest.fixture
def template(app, env) -> Template:
    return consumer_template(Template.from_stack(_create_stack(app, env)))


class TestLambdas:
    def test_four_lambdas_exist(self, template):
        """api + indexer + cleanup + evaluator + purge sweep."""
        resources = template.find_resources("AWS::Lambda::Function")
        descriptions = [r["Properties"].get("Description", "") for r in resources.values()]
        joined = " | ".join(descriptions)
        assert "Collections Service API" in joined
        assert "Collections indexer" in joined
        assert "Collections cleanup" in joined
        assert "Collections rule evaluator" in joined
        assert "Collections purge sweep" in joined

    def test_every_lambda_gets_the_table_name(self, template):
        """Each *service* Lambda receives the table name.

        Matched on the exact descriptions this stack sets, so the API-deployment
        helper Lambda (a custom-resource utility that also mentions the stack)
        is not swept in.
        """
        wanted = (
            "Collections Service API",
            "Collections indexer",
            "Collections cleanup",
            "Collections rule evaluator",
            "Collections purge sweep",
        )
        resources = template.find_resources("AWS::Lambda::Function")
        matched = 0
        for fn in resources.values():
            description = str(fn["Properties"].get("Description", ""))
            if not any(description.startswith(w) for w in wanted):
                continue
            matched += 1
            env = fn["Properties"].get("Environment", {}).get("Variables", {})
            assert "COLLECTIONS_TABLE_NAME" in env, description
        assert matched == len(wanted), f"expected {len(wanted)} service Lambdas, saw {matched}"

    def test_search_backed_workers_get_opensearch_env(self, template):
        resources = template.find_resources("AWS::Lambda::Function")
        for fn in resources.values():
            description = str(fn["Properties"].get("Description", ""))
            if "indexer" in description or "rule evaluator" in description:
                env = fn["Properties"]["Environment"]["Variables"]
                assert "OPENSEARCH_ENDPOINT" in env
                assert env["OPENSEARCH_COLLECTION_INDEX"] == "collections-0001"


class TestStreamProjection:
    def test_event_source_mapping_filters_core_rows(self, template):
        """The filter must target META#CORE — the authoritative core-row SK."""
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        assert mappings, "no DynamoDB event source mapping created"
        patterns = str(mappings)
        assert "META#CORE" in patterns

    def test_event_source_reports_partial_batch_failures(self, template):
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        assert any(
            m["Properties"].get("FunctionResponseTypes") == ["ReportBatchItemFailures"]
            for m in mappings.values()
        )

    def test_event_source_has_a_dlq(self, template):
        mappings = template.find_resources("AWS::Lambda::EventSourceMapping")
        assert any("DestinationConfig" in m["Properties"] for m in mappings.values())


class TestCleanupRule:
    def test_cleanup_subscribes_to_purge_events(self, template):
        rules = template.find_resources("AWS::Events::Rule")
        detail_types: set[str] = set()
        for rule in rules.values():
            pattern = rule["Properties"].get("EventPattern") or {}
            for value in pattern.get("detail-type", []) or []:
                detail_types.add(str(value))
        assert "AssetPermanentlyDeleted" in detail_types
        assert "ObjectDeleted" in detail_types

    def test_cleanup_does_not_subscribe_to_trash(self, template):
        """Decision 9.2 — trashing is reversible, so membership must survive it."""
        rules = template.find_resources("AWS::Events::Rule")
        detail_types: set[str] = set()
        for rule in rules.values():
            pattern = rule["Properties"].get("EventPattern") or {}
            for value in pattern.get("detail-type", []) or []:
                detail_types.add(str(value))
        assert "AssetSoftDeletedToTrash" not in detail_types
        assert "AssetMovedToTrash" not in detail_types


class TestRuleEvaluatorTriggers:
    def test_scheduled_sweep_exists(self, template):
        rules = template.find_resources("AWS::Events::Rule")
        assert any("ScheduleExpression" in r["Properties"] for r in rules.values()), (
            "no scheduled rule found"
        )

    def test_change_driven_rule_exists(self, template):
        rules = template.find_resources("AWS::Events::Rule")
        detail_types: set[str] = set()
        for rule in rules.values():
            pattern = rule["Properties"].get("EventPattern") or {}
            for value in pattern.get("detail-type", []) or []:
                detail_types.add(str(value))
        assert "AssetMetadataUpdated" in detail_types

    def test_evaluation_interval_is_fifteen_minutes(self, template):
        rules = template.find_resources("AWS::Events::Rule")
        schedules = {
            r["Properties"].get("ScheduleExpression")
            for r in rules.values()
            if "ScheduleExpression" in r["Properties"]
        }
        assert "rate(15 minutes)" in schedules


class TestQueues:
    def test_dead_letter_queues_exist_for_each_worker(self, template):
        """Every worker gets a DLQ — a dropped failure is an invisible one."""
        queues = template.find_resources("AWS::SQS::Queue")
        names = str(queues)
        assert "collections-indexer-dlq" in names
        assert "collections-cleanup-dlq" in names
        assert "collections-rules-dlq" in names
        assert "collections-purge-dlq" in names


class TestApiSurface:
    def test_collection_types_resource_is_created(self, template):
        resources = template.find_resources("AWS::ApiGateway::Resource")
        path_parts = {r["Properties"].get("PathPart") for r in resources.values()}
        assert "collection-types" in path_parts
        assert "{typeId}" in path_parts

    def test_collection_types_methods_use_the_custom_authorizer(self, template):
        methods = template.find_resources("AWS::ApiGateway::Method")
        custom = [
            m for m in methods.values() if m["Properties"].get("AuthorizationType") == "CUSTOM"
        ]
        assert custom, "no CUSTOM-authorized methods found"
        for method in custom:
            assert "AuthorizerId" in method["Properties"]

    def test_api_deployment_trigger_exists(self, template):
        # The trigger is a custom resource; assert at least one exists.
        assert template.find_resources("AWS::CloudFormation::CustomResource") or (
            template.find_resources("Custom::ApiDeploymentTrigger")
        )


class TestNoCrossStackRefs:
    def test_stack_has_no_cross_stack_imports(self, template):
        """Shared values must come from SSM, not Fn::ImportValue."""
        body = str(template.to_json())
        assert "Fn::ImportValue" not in body


class TestOpenSearchLeastPrivilege:
    """Search access comes from the FGAC category role, not a wildcard policy.

    An inline ``es:ESHttp*`` on ``"*"`` would grant every index in the domain to
    two Lambdas that need one projection each.
    """

    def test_no_wildcard_opensearch_policy(self, template):
        policies = template.find_resources("AWS::IAM::Policy")
        for policy in policies.values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = statement.get("Action") or []
                if isinstance(actions, str):
                    actions = [actions]
                if not any(str(a).startswith("es:") for a in actions):
                    continue
                resources = statement.get("Resource")
                assert resources != "*", "es: actions granted on '*' — use the FGAC category role"
                if isinstance(resources, list):
                    assert "*" not in resources, (
                        "es: actions granted on '*' — use the FGAC category role"
                    )

    def test_search_workers_use_an_imported_execution_role(self, template):
        """The indexer/evaluator run as the SHARED collections category role.

        Asserted structurally: an imported role renders as a resolved ARN string,
        not an ``Fn::GetAtt`` on a role this stack creates — and both workers must
        use the same one, since that is the role DataPlaneStack FGAC-maps.
        """
        functions = template.find_resources("AWS::Lambda::Function")
        roles = [
            fn["Properties"].get("Role")
            for fn in functions.values()
            if str(fn["Properties"].get("Description", "")).startswith(
                ("Collections indexer", "Collections rule evaluator")
            )
        ]
        assert len(roles) == 2
        for role in roles:
            assert role is not None
            # A stack-created role would be {"Fn::GetAtt": ["<Role>", "Arn"]}.
            if isinstance(role, dict):
                assert "Fn::GetAtt" not in role, "expected an imported role, not a local one"
        assert roles[0] == roles[1], "both search workers must share the category role"


class TestEveryAlarmNotifies:
    """An alarm without an action changes state and tells no one."""

    def test_every_alarm_has_an_alarm_action(self, template):
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        assert alarms
        for logical_id, alarm in alarms.items():
            assert alarm["Properties"].get("AlarmActions"), logical_id
