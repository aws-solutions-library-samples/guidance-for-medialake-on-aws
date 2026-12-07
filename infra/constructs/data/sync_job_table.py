"""CDK construct for Sync Job DynamoDB table.

Creates a DynamoDB table for tracking sync job state, progress,
and S3 Batch Operations metadata.

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from constants import ConnectorService, ResourceNames

from .._cdk import Construct


@dataclass
class SyncJobTableProps:
    """Properties for SyncJobTableConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix from config (e.g., "mlake")
        removal_policy: Removal policy for resources
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class SyncJobTableConstruct(Construct):
    """CDK construct for Sync Job DynamoDB table.

    Key schema:
    - PK: jobId (String)
    - GSI1: connectorId (PK) + createTime (SK) for listing jobs per connector

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: SyncJobTableProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self._table = self._create_table()
        self._create_ssm_parameters()

    def _create_table(self) -> dynamodb.ITable:
        """Create the sync job table."""
        from .tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "SyncJobTable",
            props=DynamoDBTableProps(
                table_name=ConnectorService.SYNC_JOB_TABLE,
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
        env = self._props.environment
        lp = self._props.resource_prefix

        ssm.StringParameter(
            self,
            "SyncJobTableNameParam",
            parameter_name=ConnectorService.SSMPaths.sync_job_table_name(lp, env),
            string_value=self._table.table_name,
        )
        ssm.StringParameter(
            self,
            "SyncJobTableArnParam",
            parameter_name=ConnectorService.SSMPaths.sync_job_table_arn(lp, env),
            string_value=self._table.table_arn,
        )

    @property
    def table(self) -> dynamodb.ITable:
        return self._table

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
    ) -> dynamodb.ITable:
        """Look up sync job table using deterministic naming."""
        table_name_value = ResourceNames.table_name(
            ConnectorService.SYNC_JOB_TABLE, environment, resource_prefix
        )
        return dynamodb.Table.from_table_name(
            scope, f"{construct_id}SyncJobTable", table_name_value
        )
