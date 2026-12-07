"""Property-based tests for IndexServiceStack.

**IndexServiceStack creates all required Lambdas**
For any environment in {dev, staging, prod}, the synthesized IndexServiceStack
CloudFormation template SHALL contain exactly 3 Lambda functions: 1 API Lambda
and 2 worker Lambdas (create, delete), all with correct environment variables
(CONFIG_TABLE_NAME, OPENSEARCH_ENDPOINT, EVENT_BUS_NAME, S3_VECTOR_BUCKET_NAME).

**EventBridge rules route events to correct workers**
For any environment in {dev, staging, prod}, the synthesized IndexServiceStack
template SHALL contain 2 EventBridge rules matching SearchIndexCreateRequested and
SearchIndexDeleteRequested with correct sources and targets. The update-index-mapping
worker and its two schema rules were deleted with the legacy schema model.

The per-tenant content index planes (one per family, ``ContentIndexReconcile``) are
covered by ``tests/test_content_index_grants.py`` and excluded from these counts.

**Bootstrap custom resource upserts baseline records**
For any environment in {dev, staging, prod}, the synthesized IndexServiceStack
template SHALL contain a custom resource with the bootstrap Lambda and a
CONFIG_TABLE_NAME property.

"""

from functools import lru_cache

from aws_cdk import App, Environment
from aws_cdk.assertions import Template
from hypothesis import given, settings
from hypothesis import strategies as st

from stacks.index_service_stack import IndexServiceStack, IndexServiceStackProps
from tests._consumer_routes import consumer_template

# Infrastructure Lambda logical ID fragments to exclude from app Lambda counts.
# These are created by CDK constructs (Provider framework, LogRetention, ApiDeployment)
# or are custom resource handlers (Bootstrap).
_INFRA_LAMBDA_FRAGMENTS = ("Custom", "LogRetention", "Provider", "DeployFn", "Bootstrap")

#: Logical-id fragment of the content index planes, which have their own tests. Their
#: functions are created through the stack's LambdaFactory, so they carry ``Reconcile``.
_CONTENT_INDEX_FRAGMENT = "ContentIndex"
_RECONCILE_FRAGMENT = "Reconcile"


@lru_cache(maxsize=4)
def _create_template(
    environment: str,
    resource_prefix: str = "ml2",
) -> Template:
    """Create an IndexServiceStack template (cached per unique config).

    The stack uses SSM deploy-time resolution (value_for_string_parameter)
    for all cross-stack lookups, which resolves to CDK tokens at synth time.
    No prerequisite stacks or actual SSM values are needed.
    """
    app = App()
    env = Environment(account="123456789012", region="us-east-1")
    event_bus_name = f"{resource_prefix}-{environment}-events"

    stack = IndexServiceStack(
        app,
        f"IndexService-{environment}",
        props=IndexServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=event_bus_name,
        ),
        env=env,
    )
    return consumer_template(Template.from_stack(stack))


def _find_app_lambdas(template: Template) -> dict[str, dict]:
    """Extract application Lambda functions, excluding CDK infrastructure Lambdas."""
    resources = template.find_resources("AWS::Lambda::Function")
    return {
        lid: res
        for lid, res in resources.items()
        if not any(
            frag in lid
            for frag in (*_INFRA_LAMBDA_FRAGMENTS, _CONTENT_INDEX_FRAGMENT, _RECONCILE_FRAGMENT)
        )
    }


def _search_index_rules(template: Template) -> dict[str, dict]:
    """The search-index management rules, without the content index planes' rules."""
    return {
        lid: res
        for lid, res in template.find_resources("AWS::Events::Rule").items()
        if _CONTENT_INDEX_FRAGMENT not in lid
    }


class TestIndexServiceStackLambdas:
    """IndexServiceStack creates all required Lambdas."""

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_creates_exactly_three_app_lambdas(self, environment: str):
        """For any environment, the stack creates exactly 3 application Lambda functions."""
        template = _create_template(environment)

        app_lambdas = _find_app_lambdas(template)
        assert len(app_lambdas) == 3, (
            f"Expected exactly 3 app Lambda functions for env={environment}, "
            f"got {len(app_lambdas)}: {list(app_lambdas.keys())}"
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_all_app_lambdas_have_config_table_name(self, environment: str):
        """For any environment, all app Lambdas have CONFIG_TABLE_NAME env var."""
        template = _create_template(environment)

        for lid, res in _find_app_lambdas(template).items():
            env_vars = res.get("Properties", {}).get("Environment", {}).get("Variables", {})
            assert "CONFIG_TABLE_NAME" in env_vars, (
                f"Lambda {lid} missing CONFIG_TABLE_NAME for env={environment}"
            )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_all_app_lambdas_have_opensearch_endpoint(self, environment: str):
        """For any environment, all app Lambdas have OPENSEARCH_ENDPOINT env var."""
        template = _create_template(environment)

        for lid, res in _find_app_lambdas(template).items():
            env_vars = res.get("Properties", {}).get("Environment", {}).get("Variables", {})
            assert "OPENSEARCH_ENDPOINT" in env_vars, (
                f"Lambda {lid} missing OPENSEARCH_ENDPOINT for env={environment}"
            )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_all_app_lambdas_have_event_bus_name(self, environment: str):
        """For any environment, all app Lambdas have EVENT_BUS_NAME env var."""
        template = _create_template(environment)

        for lid, res in _find_app_lambdas(template).items():
            env_vars = res.get("Properties", {}).get("Environment", {}).get("Variables", {})
            assert "EVENT_BUS_NAME" in env_vars, (
                f"Lambda {lid} missing EVENT_BUS_NAME for env={environment}"
            )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_all_app_lambdas_have_s3_vector_bucket_name(self, environment: str):
        """For any environment, all app Lambdas have S3_VECTOR_BUCKET_NAME env var."""
        template = _create_template(environment)

        for lid, res in _find_app_lambdas(template).items():
            env_vars = res.get("Properties", {}).get("Environment", {}).get("Variables", {})
            assert "S3_VECTOR_BUCKET_NAME" in env_vars, (
                f"Lambda {lid} missing S3_VECTOR_BUCKET_NAME for env={environment}"
            )


class TestIndexServiceStackEventBridgeRules:
    """EventBridge rules route events to correct workers."""

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_creates_exactly_two_eventbridge_rules(self, environment: str):
        """For any environment, the stack creates exactly 2 EventBridge rules:
        create/delete index requests. No schema rule."""
        template = _create_template(environment)

        assert len(_search_index_rules(template)) == 2

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_has_create_requested_rule(self, environment: str):
        """For any environment, a rule matches SearchIndexCreateRequested from media-lake.indexes."""
        template = _create_template(environment)

        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": {
                    "source": ["media-lake.indexes"],
                    "detail-type": ["SearchIndexCreateRequested"],
                },
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_has_delete_requested_rule(self, environment: str):
        """For any environment, a rule matches SearchIndexDeleteRequested from media-lake.indexes."""
        template = _create_template(environment)

        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "EventPattern": {
                    "source": ["media-lake.indexes"],
                    "detail-type": ["SearchIndexDeleteRequested"],
                },
            },
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_no_rule_subscribes_to_the_schema_service(self, environment: str):
        """The mapping-drift consumer is gone; only the content index planes
        follow block publishes."""
        template = _create_template(environment)
        for rule in _search_index_rules(template).values():
            pattern = rule["Properties"].get("EventPattern", {})
            assert "media-lake.schema" not in pattern.get("source", []), pattern

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_all_rules_have_lambda_targets(self, environment: str):
        """For any environment, every EventBridge rule targets a Lambda function."""
        template = _create_template(environment)

        template_json = template.to_json()
        resources = template_json.get("Resources", {})
        rules = [res for res in resources.values() if res.get("Type") == "AWS::Events::Rule"]
        for rule in rules:
            targets = rule.get("Properties", {}).get("Targets", [])
            assert len(targets) >= 1, f"EventBridge rule has no targets for env={environment}"
            for target in targets:
                assert "Arn" in target, f"EventBridge rule target missing Arn for env={environment}"


class TestBootstrapCustomResource:
    """Bootstrap custom resource upserts baseline records.

    For any environment in {dev, staging, prod}, the synthesized template
    SHALL contain a custom resource with the bootstrap Lambda and a
    CONFIG_TABLE_NAME property.

    """

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_template_contains_custom_resource(self, environment: str):
        """For any environment, the template contains at least one CloudFormation CustomResource."""
        template = _create_template(environment)

        resources = template.find_resources("AWS::CloudFormation::CustomResource")
        assert len(resources) >= 1, (
            f"Expected at least 1 AWS::CloudFormation::CustomResource for env={environment}, "
            f"got {len(resources)}"
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_custom_resource_has_config_table_name(self, environment: str):
        """For any environment, the custom resource has a CONFIG_TABLE_NAME property."""
        template = _create_template(environment)

        resources = template.find_resources("AWS::CloudFormation::CustomResource")
        has_config_table = False
        for lid, res in resources.items():
            props = res.get("Properties", {})
            if "CONFIG_TABLE_NAME" in props:
                has_config_table = True
                break

        assert has_config_table, (
            f"No CustomResource with CONFIG_TABLE_NAME property found for env={environment}. "
            f"Custom resources: {list(resources.keys())}"
        )

    @settings(max_examples=3, deadline=60000)
    @given(environment=st.sampled_from(["dev", "staging", "prod"]))
    def test_bootstrap_lambda_exists(self, environment: str):
        """For any environment, a Lambda function with 'Bootstrap' in its logical ID exists."""
        template = _create_template(environment)

        all_lambdas = template.find_resources("AWS::Lambda::Function")
        bootstrap_lambdas = {lid: res for lid, res in all_lambdas.items() if "Bootstrap" in lid}
        assert len(bootstrap_lambdas) >= 1, (
            f"Expected at least 1 Lambda with 'Bootstrap' in logical ID for env={environment}, "
            f"found none. All Lambda IDs: {list(all_lambdas.keys())}"
        )


class TestHealthProbePermissions:
    """``GET /indexes/health`` probes the config table with ``describe_table``.

    Without the grant the domain reported ``error`` on a healthy deployment: the probe
    asked for a permission the hand-written action list never included, and the
    post-deploy smoke check was what surfaced it. ``DescribeTable`` is metadata only —
    it reads no item, so it grants no access to configuration data.

    The grant is scoped to the API function alone, because it is the only one serving a
    health route. These tests pin both halves: that it exists, and that it did not get
    folded into the shared worker policy on the way in.
    """

    @staticmethod
    def _statements(template: Template) -> list[tuple[str, dict]]:
        return [
            (logical_id, statement)
            for logical_id, policy in template.find_resources("AWS::IAM::Policy").items()
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]
        ]

    def test_describe_table_is_granted(self):
        template = _create_template("dev")
        granted = [
            logical_id
            for logical_id, statement in self._statements(template)
            if "dynamodb:DescribeTable" in str(statement.get("Action"))
        ]
        assert granted, "no role holds dynamodb:DescribeTable — /indexes/health will 403"

    def test_only_the_api_role_holds_it_not_the_workers(self):
        """The workers have no health route, so they must not inherit the permission.

        Adding it to the shared ``config_policy`` would have been the smaller diff and
        would have granted it to all four functions.
        """
        template = _create_template("dev")
        holders = {
            logical_id
            for logical_id, statement in self._statements(template)
            if "dynamodb:DescribeTable" in str(statement.get("Action"))
        }
        assert holders, "no role holds dynamodb:DescribeTable"
        for logical_id in holders:
            assert "Api" in logical_id, (
                f"{logical_id} holds DescribeTable but is not the API role; the grant "
                "was widened beyond the function that serves the health route"
            )

    def test_it_is_scoped_to_the_table_and_not_wildcarded(self):
        template = _create_template("dev")
        for _logical_id, statement in self._statements(template):
            if "dynamodb:DescribeTable" not in str(statement.get("Action")):
                continue
            resources = statement.get("Resource")
            resources = resources if isinstance(resources, list) else [resources]
            assert resources
            assert "*" not in resources, "DescribeTable must not be granted on *"
