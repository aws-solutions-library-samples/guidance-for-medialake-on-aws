"""DynamoDB table construct for notification system.

Single-table design supporting:
- Notifications (PK=USER#{userId}, SK=NOTIF#{timestamp}#{id})
- Connections (PK=CONN#{connectionId}, SK=META)
- User-Connection mappings (PK=USER#{userId}, SK=CONN#{connectionId})
- Preferences (PK=USER#{userId}, SK=PREF#notifications)

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb

from constants import Notifications, ResourceNames

from .._cdk import Construct


@dataclass
class NotificationTableProps:
    """Properties for NotificationTable construct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix from config (e.g., "mlake")
        removal_policy: Removal policy for the table (default: DESTROY)
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class NotificationTable(Construct):
    """DynamoDB table for notification system with single-table design.

    This construct creates a DynamoDB table with:
    - Partition key (PK) and sort key (SK) for flexible access patterns
    - GSI1 for type-based queries (GSI1PK, GSI1SK)
    - TTL attribute for automatic expiration
    - SSM parameters for cross-stack references

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: NotificationTableProps,
    ) -> None:
        super().__init__(scope, construct_id)

        from .tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "Table",
            props=DynamoDBTableProps(
                table_name=Notifications.TABLE_NAME,
                environment=props.environment,
                resource_prefix=props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(index_name="GSI1"),
                ],
                time_to_live_attribute="ttl",
                removal_policy=props.removal_policy,
                ssm_path_prefix=f"/{props.resource_prefix}/{props.environment}/notifications",
            ),
        )
        self._table = table_construct.table

        # Store environment and prefix for SSM paths
        self._environment = props.environment
        self._resource_prefix = props.resource_prefix

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        environment: str,
        resource_prefix: str,
    ) -> dynamodb.ITable:
        """Look up the notifications table using deterministic naming.

        This method allows other stacks to reference the table without
        creating a direct dependency.

        Args:
            scope: CDK construct scope
            construct_id: Unique identifier for the imported table
            resource_prefix: Resource prefix (e.g., "ml2")
            environment: Deployment environment (dev, staging, prod)
            resource_prefix: Resource prefix from config (e.g., "mlake")

        Returns:
            The imported DynamoDB table interface
        """
        table_name_value = ResourceNames.table_name(
            Notifications.TABLE_NAME, environment, resource_prefix
        )

        return dynamodb.Table.from_table_name(scope, construct_id, table_name_value)

    @property
    def table(self) -> dynamodb.ITable:
        """Returns the DynamoDB table interface."""
        return self._table

    @property
    def table_arn(self) -> str:
        """Returns the table ARN."""
        return self._table.table_arn

    @property
    def table_name(self) -> str:
        """Returns the table name."""
        return self._table.table_name
