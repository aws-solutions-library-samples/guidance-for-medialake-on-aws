"""Unit tests for LayerStorageConstruct.

Tests S3 bucket configuration, DynamoDB table schema, and SSM parameter creation.
"""

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack, assertions

from constructs.compute.layer_storage import LayerStorageConstruct, LayerStorageProps

# Static, test-only naming inputs (decoupled from the real deploy config) so the
# expected SSM paths derive from the same prefix the construct receives.
TEST_RESOURCE_PREFIX = "ml2"
TEST_ENVIRONMENT = "dev"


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
def layer_storage(stack):
    """Create LayerStorageConstruct for testing."""
    props = LayerStorageProps(
        environment=TEST_ENVIRONMENT,
        resource_prefix=TEST_RESOURCE_PREFIX,
        removal_policy=RemovalPolicy.DESTROY,
        artifact_retention_days=90,
        intelligent_tiering_days=30,
    )
    return LayerStorageConstruct(stack, "LayerStorage", props)


class TestS3BucketConfiguration:
    """Tests for S3 bucket configuration."""

    def test_bucket_has_versioning_enabled(self, stack, layer_storage):
        """S3 bucket has versioning enabled."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::S3::Bucket",
            {
                "VersioningConfiguration": {"Status": "Enabled"},
            },
        )

    def test_bucket_blocks_public_access(self, stack, layer_storage):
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

    def test_bucket_has_encryption(self, stack, layer_storage):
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

    def test_bucket_has_lifecycle_rules(self, stack, layer_storage):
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

    def test_table_has_pk_sk_keys(self, stack, layer_storage):
        """DynamoDB table has PK and SK keys."""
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

    def test_table_has_gsi1(self, stack, layer_storage):
        """DynamoDB table has GSI1 for architecture queries."""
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

    def test_table_has_pay_per_request_billing(self, stack, layer_storage):
        """DynamoDB table uses PAY_PER_REQUEST billing."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "BillingMode": "PAY_PER_REQUEST",
            },
        )

    def test_table_has_point_in_time_recovery(self, stack, layer_storage):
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

    def test_table_has_ttl_attribute(self, stack, layer_storage):
        """DynamoDB table has TTL attribute configured."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::DynamoDB::GlobalTable",
            {
                "TimeToLiveSpecification": {
                    "AttributeName": "ttl_expiry",
                    "Enabled": True,
                },
            },
        )


class TestSSMParameters:
    """Tests for SSM parameter creation."""

    def test_creates_bucket_name_parameter(self, stack, layer_storage):
        """Creates SSM parameter for bucket name."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/layers/bucket-name",
                "Type": "String",
            },
        )

    def test_creates_bucket_arn_parameter(self, stack, layer_storage):
        """Creates SSM parameter for bucket ARN."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/layers/bucket-arn",
                "Type": "String",
            },
        )

    def test_creates_table_name_parameter(self, stack, layer_storage):
        """Creates SSM parameter for table name."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/layers/table-name",
                "Type": "String",
            },
        )

    def test_creates_table_arn_parameter(self, stack, layer_storage):
        """Creates SSM parameter for table ARN."""
        template = assertions.Template.from_stack(stack)
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {
                "Name": f"/{TEST_RESOURCE_PREFIX}/{TEST_ENVIRONMENT}/layers/table-arn",
                "Type": "String",
            },
        )


class TestConstructProperties:
    """Tests for construct properties."""

    def test_artifact_bucket_property(self, layer_storage):
        """artifact_bucket property returns bucket."""
        assert layer_storage.artifact_bucket is not None

    def test_layer_table_property(self, layer_storage):
        """layer_table property returns table."""
        assert layer_storage.layer_table is not None
