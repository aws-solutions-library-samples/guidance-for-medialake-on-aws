"""CDK construct for Connector versioning infrastructure.

This module provides the ConnectorVersioningConstruct which creates:
- S3 bucket for connector artifacts with versioning and lifecycle rules
- DynamoDB single-table for version catalog metadata
- SSM parameters for cross-stack references

"""

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import Duration, RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ConnectorBuild, ResourceNames

from .._cdk import Construct


@dataclass
class ConnectorVersioningProps:
    """Properties for ConnectorVersioningConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        removal_policy: Removal policy for resources
        artifact_retention_days: Days to retain noncurrent S3 versions
        intelligent_tiering_days: Days before transitioning to Intelligent-Tiering

    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY
    artifact_retention_days: int = ConnectorBuild.DEFAULT_ARTIFACT_RETENTION_DAYS
    intelligent_tiering_days: int = ConnectorBuild.DEFAULT_INTELLIGENT_TIERING_DAYS


class ConnectorVersioningConstruct(Construct):
    """CDK construct for Connector versioning infrastructure.

    Creates:
    - S3 bucket for versioned connector artifacts
    - DynamoDB single-table for version catalog
    - SSM parameters for cross-stack references

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ConnectorVersioningProps,
    ) -> None:
        """Initialize ConnectorVersioningConstruct.

        Args:
            scope: CDK scope
            construct_id: Construct ID
            props: Configuration properties
        """
        super().__init__(scope, construct_id)

        self._props = props

        # Create S3 bucket for connector artifacts
        self._artifact_bucket = self._create_artifact_bucket()

        # Create DynamoDB single-table for version catalog
        self._version_table = self._create_version_table()

        # Create SSM parameters for cross-stack references
        self._create_ssm_parameters()

    def _create_artifact_bucket(self) -> s3.Bucket:
        """Create S3 bucket for connector artifacts."""
        bucket = s3.Bucket(
            self,
            "ConnectorArtifactBucket",
            bucket_name=ResourceNames.bucket_name(
                "connector-artifacts",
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
            # Encryption at rest (S3-managed)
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

    def _create_version_table(self) -> dynamodb.ITable:
        """Create DynamoDB single-table for version catalog.

        Single-table design with:
        - PK: Partition key for entity grouping (VERSION)
        - SK: Sort key for connector type and version (s3#1.2.3)
        - GSI1: Type index for querying by connector type and release date

        """
        from ..data.tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "VersionCatalogTable",
            props=DynamoDBTableProps(
                table_name="connector-versions",
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                ],
                removal_policy=self._props.removal_policy,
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
            parameter_name=ConnectorBuild.SSMPaths.artifact_bucket_name(
                resource_prefix, environment
            ),
            string_value=self._artifact_bucket.bucket_name,
            description="Connector artifact bucket name",
        )

        # Bucket ARN parameter
        ssm.StringParameter(
            self,
            "BucketArnParam",
            parameter_name=ConnectorBuild.SSMPaths.artifact_bucket_arn(
                resource_prefix, environment
            ),
            string_value=self._artifact_bucket.bucket_arn,
            description="Connector artifact bucket ARN",
        )

        # Table name parameter
        ssm.StringParameter(
            self,
            "TableNameParam",
            parameter_name=ConnectorBuild.SSMPaths.version_table_name(resource_prefix, environment),
            string_value=self._version_table.table_name,
            description="Connector version catalog table name",
        )

        # Table ARN parameter
        ssm.StringParameter(
            self,
            "TableArnParam",
            parameter_name=ConnectorBuild.SSMPaths.version_table_arn(resource_prefix, environment),
            string_value=self._version_table.table_arn,
            description="Connector version catalog table ARN",
        )

    @property
    def artifact_bucket(self) -> s3.IBucket:
        """Get the connector artifact S3 bucket."""
        return self._artifact_bucket

    @property
    def version_table(self) -> dynamodb.ITable:
        """Get the version catalog DynamoDB table."""
        return self._version_table

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        resource_prefix: str,
        environment: str,
    ) -> tuple[s3.IBucket, dynamodb.ITable]:
        """Look up connector versioning resources using deterministic naming.

        Args:
            scope: CDK scope
            construct_id: Construct ID prefix
            resource_prefix: Resource prefix from config (e.g., "ml2")
            environment: Deployment environment

        Returns:
            Tuple of (artifact_bucket, version_table)
        """
        bucket_name = ResourceNames.bucket_name(
            "connector-artifacts",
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

        table_name = ResourceNames.table_name("connector-versions", environment, resource_prefix)
        table = dynamodb.Table.from_table_name(
            scope,
            f"{construct_id}Table",
            table_name,
        )

        return bucket, table
