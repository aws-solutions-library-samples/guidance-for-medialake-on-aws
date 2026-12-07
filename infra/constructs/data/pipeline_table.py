"""CDK construct for Pipelines Service — Pipelines DynamoDB table.

Creates:
- Pipelines single-table (pipeline records, version snapshots, DLQ messages, templates)
- GSI2 for name uniqueness (GSI2PK=TENANT#{tenantId}#NAME, GSI2SK=name) and each
  user's run-group list (GSI2PK=TENANT#{tenantId}#USER#{userId}#RUNGROUPS,
  GSI2SK={createdAt}#{runGroupId})
- DynamoDB Streams (NEW_AND_OLD_IMAGES) for OpenSearch indexing
- On-demand billing, PITR, deletion protection
- SSM parameters for cross-stack references

Key schema:
- PK: TENANT#{tenantId}
- SK: PIPELINE#{pipelineId}          — Pipeline record
- SK: PIPELINE#{id}#VERSION#{n}      — Version snapshot
- SK: DLQ#{messageId}                — DLQ message
- SK: TEMPLATE#{templateId}          — Template snapshot

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from constants import PipelinesService, ResourceNames

from .._cdk import Construct


@dataclass
class PipelineTableProps:
    """Properties for PipelineTableConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix from config (e.g., "mlake")
        removal_policy: Removal policy for resources
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class PipelineTableConstruct(Construct):
    """CDK construct for Pipelines Service — Pipelines DynamoDB table.

    Single-table design for pipelines with:
    - GSI2: Name uniqueness (GSI2PK=TENANT#{tenantId}#NAME, GSI2SK=name) and the
      user's run-group list (GSI2PK=TENANT#{tenantId}#USER#{userId}#RUNGROUPS)
    - DynamoDB Streams: NEW_AND_OLD_IMAGES for OpenSearch indexing
    - On-demand billing, PITR, deletion protection

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PipelineTableProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self._table = self._create_table()
        self._create_ssm_parameters()

    def _create_table(self) -> dynamodb.ITable:
        """Create the pipelines single-table."""
        from .tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "PipelinesTable",
            props=DynamoDBTableProps(
                table_name=PipelinesService.PIPELINES_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI2"),
                ],
                enable_streams=True,
                stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=None,  # Use default dynamodb path
            ),
        )
        return table_construct.table

    def _create_ssm_parameters(self) -> None:
        """Create SSM parameters for cross-stack references."""
        env = self._props.environment
        lp = self._props.resource_prefix

        ssm.StringParameter(
            self,
            "PipelinesTableNameParam",
            parameter_name=PipelinesService.SSMPaths.pipelines_table_name(lp, env),
            string_value=self._table.table_name,
        )
        ssm.StringParameter(
            self,
            "PipelinesTableArnParam",
            parameter_name=PipelinesService.SSMPaths.pipelines_table_arn(lp, env),
            string_value=self._table.table_arn,
        )

    @property
    def table(self) -> dynamodb.ITable:
        """Returns the DynamoDB table interface."""
        return self._table

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
    ) -> dynamodb.ITable:
        """Look up the pipelines table using deterministic naming."""
        table_name_value = ResourceNames.table_name(
            PipelinesService.PIPELINES_TABLE, environment, resource_prefix
        )
        return dynamodb.Table.from_table_name(scope, construct_id, table_name_value)
