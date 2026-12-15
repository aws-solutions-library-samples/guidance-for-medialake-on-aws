"""CDK construct for Connector versioning infrastructure.

This module provides the ConnectorVersioningConstruct which creates:
- DynamoDB single-table for version catalog metadata
- SSM parameters for cross-stack references

Connector packages live under ``connectors/`` in the shared ``artifacts`` bucket (CoreStack),
which this construct resolves by name.

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_ssm as ssm

from constants import ConnectorBuild, ResourceNames

from .._cdk import Construct
from ..data.artifacts_bucket import ArtifactsBucketConstruct


@dataclass
class ConnectorVersioningProps:
    """Properties for ConnectorVersioningConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        removal_policy: Removal policy for resources

    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class ConnectorVersioningConstruct(Construct):
    """CDK construct for Connector versioning infrastructure.

    Creates:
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

        # Connector packages go under connectors/ in the shared artifacts bucket (CoreStack)
        self._artifact_bucket = ArtifactsBucketConstruct.from_name(
            self, "ArtifactsBucket", props.environment, props.resource_prefix
        )

        # Create DynamoDB single-table for version catalog
        self._version_table = self._create_version_table()

        # Create SSM parameters for cross-stack references
        self._create_ssm_parameters()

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
        """Get the shared artifacts bucket (connector packages live under ``connectors/``)."""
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
        bucket = ArtifactsBucketConstruct.from_name(
            scope, f"{construct_id}Bucket", environment, resource_prefix
        )

        table_name = ResourceNames.table_name("connector-versions", environment, resource_prefix)
        table = dynamodb.Table.from_table_name(
            scope,
            f"{construct_id}Table",
            table_name,
        )

        return bucket, table
