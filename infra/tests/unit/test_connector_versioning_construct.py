"""Unit tests for ConnectorVersioningConstruct.

Tests S3 bucket configuration, DynamoDB table schema, and SSM parameter creation.

"""

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack, assertions

from constructs.domain.connector_versioning import (
    ConnectorVersioningConstruct,
    ConnectorVersioningProps,
)


@pytest.fixture
def app():
    """Create CDK app for testing."""
    return App()


@pytest.fixture
def stack(app):
    """Create CDK stack for testing.

    An explicit ``env`` is required, not incidental: every S3 bucket name is
    account- and region-qualified because the S3 namespace is GLOBAL, so a stack
    with no account cannot name one. Without this the fixture built a construct
    whose bucket name silently dropped both qualifiers, and these tests then
    asserted a name no deployment ever creates.
    """
    return Stack(
        app,
        "TestStack",
        env=Environment(account="123456789012", region="us-east-1"),
    )


@pytest.fixture
def connector_versioning(stack):
    """Create ConnectorVersioningConstruct for testing."""
    props = ConnectorVersioningProps(
        environment="dev",
        resource_prefix="ml2",
        removal_policy=RemovalPolicy.DESTROY,
        artifact_retention_days=90,
        intelligent_tiering_days=30,
    )
    return ConnectorVersioningConstruct(stack, "ConnectorVersioning", props)


class TestS3BucketConfiguration:
    """Tests for S3 bucket configuration."""

    def test_bucket_has_versioning_enabled(self, stack, connector_versioning):
        """S3 bucket has versioning enabled for rollback capability."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "VersioningConfiguration": {"Status": "Enabled"},
            },
        )

    def test_bucket_blocks_public_access(self, stack, connector_versioning):
        """S3 bucket blocks all public access."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "PublicAccessBlockConfiguration": {
                    "BlockPublicAcls": True,
                    "BlockPublicPolicy": True,
                    "IgnorePublicAcls": True,
                    "RestrictPublicBuckets": True,
                },
            },
        )

    def test_bucket_has_encryption(self, stack, connector_versioning):
        """S3 bucket has encryption enabled."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "BucketEncryption": {
                    "ServerSideEncryptionConfiguration": assertions.Match.any_value(),
                },
            },
        )

    def test_bucket_has_lifecycle_rules(self, stack, connector_versioning):
        """S3 bucket has lifecycle rules configured."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "LifecycleConfiguration": {
                    "Rules": assertions.Match.any_value(),
                },
            },
        )


class TestDynamoDBTableSchema:
    """Tests for DynamoDB table schema."""

    def test_table_has_pk_sk_keys(self, stack, connector_versioning):
        """DynamoDB table has PK and SK keys for single-table design."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "KeySchema": [
                    {"AttributeName": "PK", "KeyType": "HASH"},
                    {"AttributeName": "SK", "KeyType": "RANGE"},
                ],
            },
        )

    def test_table_has_gsi1(self, stack, connector_versioning):
        """DynamoDB table has GSI1 for type queries."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "GlobalSecondaryIndexes": assertions.Match.array_with(
                    [
                        assertions.Match.object_like(
                            {
                                "IndexName": "GSI1",
                                "KeySchema": [
                                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                                ],
                            }
                        ),
                    ]
                ),
            },
        )

    def test_table_has_pay_per_request_billing(self, stack, connector_versioning):
        """DynamoDB table uses PAY_PER_REQUEST billing."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "BillingMode": "PAY_PER_REQUEST",
            },
        )

    def test_table_has_point_in_time_recovery(self, stack, connector_versioning):
        """DynamoDB table has point-in-time recovery enabled."""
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


class TestSSMParameters:
    """Tests for SSM parameter creation."""

    def test_creates_bucket_name_parameter(self, stack, connector_versioning):
        """Creates SSM parameter for bucket name."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/connectors/artifact-bucket-name",
                "Type": "String",
            },
        )

    def test_creates_bucket_arn_parameter(self, stack, connector_versioning):
        """Creates SSM parameter for bucket ARN."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/connectors/artifact-bucket-arn",
                "Type": "String",
            },
        )

    def test_creates_table_name_parameter(self, stack, connector_versioning):
        """Creates SSM parameter for table name."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/connectors/version-table-name",
                "Type": "String",
            },
        )

    def test_creates_table_arn_parameter(self, stack, connector_versioning):
        """Creates SSM parameter for table ARN."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": "/ml2/dev/connectors/version-table-arn",
                "Type": "String",
            },
        )


class TestConstructProperties:
    """Tests for construct properties."""

    def test_artifact_bucket_property(self, connector_versioning):
        """artifact_bucket property returns bucket."""
        assert connector_versioning.artifact_bucket is not None

    def test_version_table_property(self, connector_versioning):
        """version_table property returns table."""
        assert connector_versioning.version_table is not None
