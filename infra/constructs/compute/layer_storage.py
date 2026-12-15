"""CDK construct for Lambda Layer storage infrastructure.

This module provides the LayerStorageConstruct which creates the DynamoDB single-table
for layer metadata tracking. Layer packages themselves live under ``layers/`` in the shared
``artifacts`` bucket (CoreStack), which this construct resolves by name.
"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_s3 as s3

from constants import ResourceNames

from .._cdk import Construct
from ..data.artifacts_bucket import ArtifactsBucketConstruct


@dataclass
class LayerStorageProps:
    """Properties for LayerStorageConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix from config (e.g., "mlake")
        removal_policy: Removal policy for resources
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class LayerStorageConstruct(Construct):
    """CDK construct for Lambda Layer storage infrastructure.

    Creates the DynamoDB single-table for layer metadata and resolves the shared
    ``artifacts`` bucket.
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

        # Layer packages go under layers/ in the shared artifacts bucket (CoreStack)
        self._artifact_bucket = ArtifactsBucketConstruct.from_name(
            self, "ArtifactsBucket", props.environment, props.resource_prefix
        )

        # Create DynamoDB single-table for layer metadata
        self._layer_table = self._create_layer_table()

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

    @property
    def artifact_bucket(self) -> s3.IBucket:
        """Get the shared artifacts bucket (layer packages live under ``layers/``)."""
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
        bucket = ArtifactsBucketConstruct.from_name(
            scope, f"{construct_id}Bucket", environment, resource_prefix
        )

        table_name = ResourceNames.table_name("layer-registry", environment, resource_prefix)
        table = dynamodb.Table.from_table_name(
            scope,
            f"{construct_id}Table",
            table_name,
        )

        return bucket, table
