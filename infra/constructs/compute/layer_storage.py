"""CDK construct for Lambda Layer storage infrastructure.

This module provides the LayerStorageConstruct which creates:
- S3 bucket for layer artifacts with versioning and lifecycle rules
- DynamoDB single-table for layer metadata tracking
- SSM parameters for cross-stack references
"""

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ResourceNames

from .._cdk import Construct


@dataclass
class LayerStorageProps:
    """Properties for LayerStorageConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix from config (e.g., "mlake")
        removal_policy: Removal policy for resources
        artifact_retention_days: Days to retain noncurrent S3 versions
        intelligent_tiering_days: Days before transitioning to Intelligent-Tiering
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    artifact_retention_days: int = 90
    intelligent_tiering_days: int = 30


class LayerStorageConstruct(Construct):
    """CDK construct for Lambda Layer storage infrastructure.

    Creates:
    - S3 bucket for versioned layer artifacts
    - DynamoDB single-table for layer metadata
    - SSM parameters for cross-stack references
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: LayerStorageProps,
    ) -> None:
        """Initialize LayerStorageConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties
        """
        super().__init__(scope, construct_id)

        self._props = props

        # Create S3 bucket for layer artifacts
        self._artifact_bucket = self._create_artifact_bucket()

        # Create DynamoDB single-table for layer metadata
        self._layer_table = self._create_layer_table()

        # Create SSM parameters for cross-stack references
        self._create_ssm_parameters()

    def _create_artifact_bucket(self) -> s3.Bucket:
        """Create S3 bucket for layer artifacts."""
        bucket = s3.Bucket(
            self,
            "LayerArtifactBucket",
            bucket_name=ResourceNames.bucket_name(
                "layer-artifacts",
                self._props.environment,
                self._props.resource_prefix,
                account_id=cdk.Stack.of(self).account,
                region=cdk.Stack.of(self).region,
            ),
            # Security: Block all public access
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            # Security: Enforce SSL
            enforce_ssl=True,
            # Enable versioning for rollback capability
            versioned=True,
            # Encryption at rest
            encryption=s3.BucketEncryption.S3_MANAGED,
            # Lifecycle rules
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="IntelligentTiering",
                    transitions=[
                        s3.Transition(
                            storage_class=s3.StorageClass.INTELLIGENT_TIERING,
                            transition_after=Duration.days(self._props.intelligent_tiering_days),
                        ),
                    ],
                ),
                s3.LifecycleRule(
                    id="NoncurrentVersionExpiration",
                    noncurrent_version_expiration=Duration.days(
                        self._props.artifact_retention_days
                    ),
                ),
            ],
            removal_policy=self._props.removal_policy,
            auto_delete_objects=self._props.removal_policy == RemovalPolicy.DESTROY,
        )

        return bucket

    def _create_layer_table(self) -> dynamodb.ITable:
        """Create DynamoDB single-table for layer metadata.

        Single-table design with:
        - PK: Partition key for entity grouping
        - SK: Sort key for entity type and ordering
        - GSI1: Architecture index for querying by architecture

        """
        from ..data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "LayerTable",
            props=DynamoDBTableProps(
                table_name="layer-registry",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                ],
                time_to_live_attribute="ttl_expiry",
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=f"/{self._props.resource_prefix}/{self._props.environment}/layers",
            ),
        )
        return table_construct.table

    def _create_ssm_parameters(self) -> None:
        """Create SSM parameters for cross-stack references."""
        resource_prefix = self._props.resource_prefix
        environment = self._props.environment

        # Bucket name parameter
        ssm.StringParameter(
            self,
            "BucketNameParam",
            parameter_name=f"/{resource_prefix}/{environment}/layers/bucket-name",
            string_value=self._artifact_bucket.bucket_name,
            description="Lambda Layer artifact bucket name",
        )

        # Bucket ARN parameter
        ssm.StringParameter(
            self,
            "BucketArnParam",
            parameter_name=f"/{resource_prefix}/{environment}/layers/bucket-arn",
            string_value=self._artifact_bucket.bucket_arn,
            description="Lambda Layer artifact bucket ARN",
        )

    @property
    def artifact_bucket(self) -> s3.IBucket:
        """Get the layer artifact S3 bucket."""
        return self._artifact_bucket

    @property
    def layer_table(self) -> dynamodb.ITable:
        """Get the layer registry DynamoDB table."""
        return self._layer_table

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        resource_prefix: str,
        environment: str,
    ) -> tuple[s3.IBucket, dynamodb.ITable]:
        """Look up layer storage resources using deterministic naming.

        Args:
            scope: CDK scope
            construct_id: Construct ID prefix
            resource_prefix: Resource prefix (e.g., "ml2")
            environment: Deployment environment
            resource_prefix: Resource prefix from config (e.g., "mlake")

        Returns:
            Tuple of (artifact_bucket, layer_table)
        """
        bucket_name = ResourceNames.bucket_name(
            "layer-artifacts",
            environment,
            resource_prefix,
            account_id=cdk.Stack.of(scope).account,
            region=cdk.Stack.of(scope).region,
        )
        bucket = s3.Bucket.from_bucket_name(
            scope,
            f"{construct_id}Bucket",
            bucket_name,
        )

        table_name = ResourceNames.table_name("layer-registry", environment, resource_prefix)
        table = dynamodb.Table.from_table_name(
            scope,
            f"{construct_id}Table",
            table_name,
        )

        return bucket, table
