"""CDK construct for Connector Service DynamoDB tables.

Creates:
- Connectors single-table (connectors, sync history, events)
- Human Review table (DLQ escalation)
- SSM parameters for cross-stack references

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from constants import ConnectorService, ResourceNames

from .._cdk import Construct


@dataclass
class ConnectorTableProps:
    """Properties for ConnectorTableConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix from config (e.g., "mlake")
        removal_policy: Removal policy for resources
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class ConnectorTableConstruct(Construct):
    """CDK construct for Connector Service DynamoDB tables.

    Single-table design for connectors with GSIs for:
    - GSI1: Tenant listing (GSI1PK=TENANT#{tenantId}, GSI1SK=CONNECTOR#{id})
    - GSI2: Status filtering (GSI2PK=TENANT#{tenantId}#STATUS#{status}, GSI2SK=CONNECTOR#{id})
    - GSI3: Type filtering (GSI3PK=TENANT#{tenantId}#TYPE#{type}, GSI3SK=CONNECTOR#{id})

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ConnectorTableProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self._connectors_table = self._create_connectors_table()
        self._human_review_table = self._create_human_review_table()
        self._create_ssm_parameters()

    def _create_connectors_table(self) -> dynamodb.ITable:
        """Create the connectors single-table.

        Key schema:
        - PK: TENANT#{tenantId}#CONNECTOR#{connectorId}
        - SK: INFO | SYNC#{timestamp} | EVENT#{timestamp}#{eventId}
        """
        from .tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "ConnectorsTable",
            props=DynamoDBTableProps(
                table_name=ConnectorService.CONNECTORS_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                    GSIConfig(index_name="GSI2"),
                    GSIConfig(index_name="GSI3"),
                ],
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=None,  # Use default dynamodb path
            ),
        )
        return table_construct.table

    def _create_human_review_table(self) -> dynamodb.ITable:
        """Create the human review message container table.

        Key schema:
        - PK: TENANT#{tenantId}#CONNECTOR#{connectorId}
        - SK: HUMAN_REVIEW#{timestamp}#{messageId}
        - GSI1: Query by tenant (GSI1PK=TENANT#{tenantId})
        - TTL: 90 days
        """
        from .tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "HumanReviewTable",
            props=DynamoDBTableProps(
                table_name=ConnectorService.HUMAN_REVIEW_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                ],
                time_to_live_attribute="ttl",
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
            "ConnectorsTableNameParam",
            parameter_name=ConnectorService.SSMPaths.connectors_table_name(lp, env),
            string_value=self._connectors_table.table_name,
        )
        ssm.StringParameter(
            self,
            "ConnectorsTableArnParam",
            parameter_name=ConnectorService.SSMPaths.connectors_table_arn(lp, env),
            string_value=self._connectors_table.table_arn,
        )
        ssm.StringParameter(
            self,
            "HumanReviewTableNameParam",
            parameter_name=ConnectorService.SSMPaths.human_review_table_name(lp, env),
            string_value=self._human_review_table.table_name,
        )
        ssm.StringParameter(
            self,
            "HumanReviewTableArnParam",
            parameter_name=ConnectorService.SSMPaths.human_review_table_arn(lp, env),
            string_value=self._human_review_table.table_arn,
        )

    @property
    def connectors_table(self) -> dynamodb.ITable:
        return self._connectors_table

    @property
    def human_review_table(self) -> dynamodb.ITable:
        return self._human_review_table

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
    ) -> tuple[dynamodb.ITable, dynamodb.ITable]:
        """Look up tables using deterministic naming."""
        connectors_name = ResourceNames.table_name(
            ConnectorService.CONNECTORS_TABLE, environment, resource_prefix
        )
        connectors_table = dynamodb.Table.from_table_name(
            scope,
            f"{construct_id}ConnectorsTable",
            connectors_name,
        )

        hr_name = ResourceNames.table_name(
            ConnectorService.HUMAN_REVIEW_TABLE, environment, resource_prefix
        )
        human_review_table = dynamodb.Table.from_table_name(
            scope,
            f"{construct_id}HumanReviewTable",
            hr_name,
        )

        return connectors_table, human_review_table
