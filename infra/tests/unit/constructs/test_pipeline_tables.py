"""CDK tests for Pipeline table constructs.

Tests that both PipelineTableConstruct and PipelineExecutionTableConstruct
create expected DynamoDB resources, GSIs, streams, and SSM parameters.

"""

from __future__ import annotations

import pytest
from aws_cdk import App, RemovalPolicy, Stack, assertions

from constructs.data.pipeline_execution_table import (
    PipelineExecutionTableConstruct,
    PipelineExecutionTableProps,
)
from constructs.data.pipeline_table import (
    PipelineTableConstruct,
    PipelineTableProps,
)

# Static, test-only naming inputs. Deliberately NOT read from the real deploy
# config / ConfigManager so these assertions stay valid regardless of the
# deployed resource prefix; the same values feed both the construct and the
# expected SSM paths.
TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def app():
    return App()


@pytest.fixture
def stack(app):
    return Stack(app, "TestStack")


@pytest.fixture
def pipeline_table(stack):
    props = PipelineTableProps(
        environment=TEST_ENVIRONMENT,
        resource_prefix=TEST_RESOURCE_PREFIX,
        removal_policy=RemovalPolicy.DESTROY,
    )
    return PipelineTableConstruct(stack, "PipelineTable", props)


@pytest.fixture
def execution_table(stack):
    props = PipelineExecutionTableProps(
        environment=TEST_ENVIRONMENT,
        resource_prefix=TEST_RESOURCE_PREFIX,
        removal_policy=RemovalPolicy.DESTROY,
    )
    return PipelineExecutionTableConstruct(stack, "ExecutionTable", props)


# ---------------------------------------------------------------------------
# Pipeline Table Tests
# ---------------------------------------------------------------------------


class TestPipelineTable:
    def test_table_has_pk_sk_keys(self, stack, pipeline_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            assertions.Match.object_like(
                {
                    "KeySchema": [
                        {"AttributeName": "PK", "KeyType": "HASH"},
                        {"AttributeName": "SK", "KeyType": "RANGE"},
                    ],
                }
            ),
        )

    def test_table_has_gsi2(self, stack, pipeline_table):
        template = assertions.Template.from_stack(stack)
        resources = template.find_resources(
            "AWS::DynamoDB::GlobalTable",
            {
                "Properties": {
                    "GlobalSecondaryIndexes": assertions.Match.array_with(
                        [assertions.Match.object_like({"IndexName": "GSI2"})],
                    ),
                },
            },
        )
        assert len(resources) >= 1

    def test_table_uses_pay_per_request(self, stack, pipeline_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"BillingMode": "PAY_PER_REQUEST"},
        )

    def test_table_has_pitr(self, stack, pipeline_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "Replicas": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "PointInTimeRecoverySpecification": {
                                    "PointInTimeRecoveryEnabled": True
                                }
                            }
                        )
                    ]
                )
            },
        )

    def test_table_has_streams(self, stack, pipeline_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"StreamSpecification": {"StreamViewType": "NEW_AND_OLD_IMAGES"}},
        )

    def test_table_property_not_none(self, pipeline_table):
        assert pipeline_table.table is not None


class TestPipelineTableSSM:
    def test_creates_table_name_param(self, stack, pipeline_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/pipelines/pipelines-table-name",
                "Type": "String",
            },
        )

    def test_creates_table_arn_param(self, stack, pipeline_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/pipelines/pipelines-table-arn",
                "Type": "String",
            },
        )


# ---------------------------------------------------------------------------
# Execution Table Tests
# ---------------------------------------------------------------------------


class TestExecutionTable:
    def test_table_has_pk_sk_keys(self, stack, execution_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            assertions.Match.object_like(
                {
                    "KeySchema": [
                        {"AttributeName": "PK", "KeyType": "HASH"},
                        {"AttributeName": "SK", "KeyType": "RANGE"},
                    ],
                }
            ),
        )

    def test_table_has_only_the_noderun_join_gsi(self, stack, execution_table):
        """GSI1 is the sparse node-run join. GSI2 (pipeline+time) and
        GSI3 (circuit) were declared but never populated by any write path —
        retired."""
        template = assertions.Template.from_stack(stack)
        resources = template.find_resources(
            "AWS::DynamoDB::GlobalTable",
            {
                "Properties": {
                    "GlobalSecondaryIndexes": assertions.Match.array_with(
                        [assertions.Match.object_like({"IndexName": "GSI1"})]
                    ),
                },
            },
        )
        assert len(resources) >= 1
        # The dead indexes are genuinely gone.
        for table in resources.values():
            gsi_names = [gsi["IndexName"] for gsi in table["Properties"]["GlobalSecondaryIndexes"]]
            assert gsi_names == ["GSI1"]

    def test_table_has_ttl(self, stack, execution_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"TimeToLiveSpecification": {"AttributeName": "ttl", "Enabled": True}},
        )

    def test_table_has_streams(self, stack, execution_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"StreamSpecification": {"StreamViewType": "NEW_AND_OLD_IMAGES"}},
        )

    def test_table_uses_pay_per_request(self, stack, execution_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"BillingMode": "PAY_PER_REQUEST"},
        )

    def test_table_property_not_none(self, execution_table):
        assert execution_table.table is not None


class TestExecutionTableSSM:
    def test_creates_table_name_param(self, stack, execution_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/pipelines/executions-table-name",
                "Type": "String",
            },
        )

    def test_creates_table_arn_param(self, stack, execution_table):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/pipelines/executions-table-arn",
                "Type": "String",
            },
        )
