"""Unit tests for ConnectorTableConstruct.

Tests DynamoDB table schemas, GSI configuration, and SSM parameters.

"""

import pytest
from aws_cdk import App, RemovalPolicy, Stack, assertions

from constructs.data.connector_table import (
    ConnectorTableConstruct,
    ConnectorTableProps,
)


@pytest.fixture
def app():
    return App()


@pytest.fixture
def stack(app):
    return Stack(app, "TestStack")


@pytest.fixture
def connector_tables(stack):
    props = ConnectorTableProps(
        environment="dev",
        resource_prefix="ml2",
        removal_policy=RemovalPolicy.DESTROY,
    )
    return ConnectorTableConstruct(stack, "ConnectorTables", props)


class TestConnectorsTable:
    """Tests for the connectors DynamoDB table."""

    def test_table_has_pk_sk_keys(self, stack, connector_tables):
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

    def test_connectors_table_has_three_gsis(self, stack, connector_tables):
        template = assertions.Template.from_stack(stack)
        # Find the connectors table (has 3 GSIs)
        resources = template.find_resources(
            "AWS::DynamoDB::GlobalTable",
            {
                "Properties": {
                    "GlobalSecondaryIndexes": assertions.Match.array_with(
                        [
                            assertions.Match.object_like({"IndexName": "GSI1"}),
                            assertions.Match.object_like({"IndexName": "GSI2"}),
                            assertions.Match.object_like({"IndexName": "GSI3"}),
                        ]
                    ),
                },
            },
        )
        assert len(resources) >= 1

    def test_table_uses_pay_per_request(self, stack, connector_tables):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"BillingMode": "PAY_PER_REQUEST"},
        )

    def test_table_has_pitr(self, stack, connector_tables):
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


class TestHumanReviewTable:
    """Tests for the human review DynamoDB table."""

    def test_human_review_table_has_ttl(self, stack, connector_tables):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {"TimeToLiveSpecification": {"AttributeName": "ttl", "Enabled": True}},
        )

    def test_human_review_table_has_gsi1(self, stack, connector_tables):
        template = assertions.Template.from_stack(stack)
        # Human review table has GSI1 only
        resources = template.find_resources(
            "AWS::DynamoDB::GlobalTable",
            {
                "Properties": {
                    "TimeToLiveSpecification": assertions.Match.object_like(
                        {"AttributeName": "ttl"}
                    ),
                    "GlobalSecondaryIndexes": assertions.Match.array_with(
                        [
                            assertions.Match.object_like({"IndexName": "GSI1"}),
                        ]
                    ),
                },
            },
        )
        assert len(resources) >= 1


class TestSSMParameters:
    """Tests for SSM parameter creation."""

    def test_creates_connectors_table_name_param(self, stack, connector_tables):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/connectors/connectors-table-name",
                "Type": "String",
            },
        )

    def test_creates_connectors_table_arn_param(self, stack, connector_tables):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/connectors/connectors-table-arn",
                "Type": "String",
            },
        )

    def test_creates_human_review_table_name_param(self, stack, connector_tables):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/connectors/human-review-table-name",
                "Type": "String",
            },
        )

    def test_creates_human_review_table_arn_param(self, stack, connector_tables):
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/connectors/human-review-table-arn",
                "Type": "String",
            },
        )


class TestConstructProperties:
    """Tests for construct properties."""

    def test_connectors_table_property(self, connector_tables):
        assert connector_tables.connectors_table is not None

    def test_human_review_table_property(self, connector_tables):
        assert connector_tables.human_review_table is not None

    def test_creates_two_tables(self, stack, connector_tables):
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 2)

    def test_creates_four_ssm_params(self, stack, connector_tables):
        """4 original SSM params + 6 from DynamoDBTable (2 tables × 3 each: name, arn, gsi-names)."""
        template = assertions.Template.from_stack(stack)
        template.resource_count_is("AWS::SSM::Parameter", 10)
