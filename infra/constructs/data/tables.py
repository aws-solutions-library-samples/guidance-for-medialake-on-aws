"""DynamoDB table construct for Single-Table Design.

This construct provides a well-architected, reusable DynamoDB table following
AWS best practices and Single-Table Design (STD) principles:

- Generic key names (PK, SK) for entity-agnostic schema
- Flexible GSI configuration (up to 20 GSIs)
- On-demand billing by default (cost-optimized for variable workloads)
- Point-in-time recovery enabled
- Deletion protection for production
- SSM parameters for cross-stack references
- Optional TTL, streams, and encryption configuration
- Caller-supplied resource_prefix (ConfigManager fallback when omitted)

Key Design Principles:
- Access pattern-driven: Design queries first, schema second
- High-cardinality partition keys: Spread load evenly
- Composite sort keys: Enable hierarchical queries
- GSI overloading: Reuse indexes across entity types
- Sparse indexes: Only index items that need it

Basic table with default settings:
    table = DynamoDBTable(
        self, "AssetsTable",
        props=DynamoDBTableProps(
            table_name="assets",
            environment=propst.environment,
        ),
    )

Table with GSIs and encryption:
    table = DynamoDBTable(
        self, "UserDataTable",
        props=DynamoDBTableProps(
            table_name="user-data",
            environment="prod",
            global_secondary_indexes=[
                GSIConfig(
                    index_name="GSI1",
                    projection_type=ProjectionType.KEYS_ONLY
                ),
                GSIConfig(
                    index_name="GSI2",
                    partition_key_name="EntityType",
                    sort_key_name="CreatedAt",
                    projection_type=ProjectionType.INCLUDE,
                    non_key_attributes=["Status", "UpdatedAt"]
                ),
            ],
            encryption_type=EncryptionType.CUSTOMER_MANAGED,
            encryption_key=my_kms_key,
            time_to_live_attribute="ExpiresAt",
            enable_streams=True,
            stream_view_type=dynamodb.StreamViewType.NEW_AND_OLD_IMAGES,
        ),
    )

Table with additional options:
    table = DynamoDBTable(
        self, "NotificationsTable",
        props=DynamoDBTableProps(
            table_name="notifications",
            environment="dev",
            global_secondary_indexes=[
                GSIConfig(index_name="GSI1"),  # Creates GSI1PK/GSI1SK
                GSIConfig(index_name="GSI2", sort_key_name=None),  # PK-only GSI
            ],
            table_class=TableClass.STANDARD_INFREQUENT_ACCESS,
        ),
    )

Cross-stack table lookup:
    imported_table = DynamoDBTable.from_ssm_lookup(
        self, "ImportedAssetsTable",
        table_name="assets",
        environment="dev",
    )

Naming convention: {resource_prefix}-{environment}-{table_name}
Example result: mlake-dev-assets
"""

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_kms as kms
from aws_cdk import aws_ssm as ssm

from config import ConfigManager
from constants import ResourceNames

from .._cdk import Construct


class ProjectionType(StrEnum):
    """GSI projection types for controlling which attributes are copied to the index."""

    ALL = "ALL"
    KEYS_ONLY = "KEYS_ONLY"
    INCLUDE = "INCLUDE"


class TableClass(StrEnum):
    """DynamoDB table class for cost optimization."""

    STANDARD = "STANDARD"
    STANDARD_INFREQUENT_ACCESS = "STANDARD_INFREQUENT_ACCESS"


class EncryptionType(StrEnum):
    """Encryption options for the table."""

    DYNAMO_OWNED = "DYNAMO_OWNED"  # Default, no cost
    AWS_MANAGED = "AWS_MANAGED"  # AWS-managed CMK
    CUSTOMER_MANAGED = "CUSTOMER_MANAGED"  # Customer-managed CMK


@dataclass
class GSIConfig:
    """Configuration for a Global Secondary Index.

    Follows Single-Table Design conventions with generic key names.

    Attributes:
        index_name: Name of the GSI (e.g., "GSI1", "GSI2")
        partition_key_name: Partition key attribute name (default: "{index_name}PK")
        sort_key_name: Sort key attribute name (default: "{index_name}SK", None to disable)
        partition_key_type: Partition key attribute type (default: STRING)
        sort_key_type: Sort key attribute type (default: STRING; use NUMBER for numeric range keys)
        projection_type: What attributes to project (default: ALL)
        non_key_attributes: Attributes to include when projection_type is INCLUDE
    """

    index_name: str
    partition_key_name: str | None = None
    sort_key_name: str | None = None
    partition_key_type: dynamodb.AttributeType = dynamodb.AttributeType.STRING
    sort_key_type: dynamodb.AttributeType = dynamodb.AttributeType.STRING
    projection_type: ProjectionType = ProjectionType.ALL
    non_key_attributes: list[str] | None = None

    def __post_init__(self) -> None:
        """Set default key names based on index name if not provided."""
        if self.partition_key_name is None:
            self.partition_key_name = f"{self.index_name}PK"
        if self.sort_key_name is None:
            self.sort_key_name = f"{self.index_name}SK"

        # Validate non_key_attributes only used with INCLUDE projection
        if self.non_key_attributes and self.projection_type != ProjectionType.INCLUDE:
            raise ValueError(
                f"non_key_attributes can only be specified when projection_type is INCLUDE, "
                f"got {self.projection_type}"
            )

        if self.projection_type == ProjectionType.INCLUDE and not self.non_key_attributes:
            raise ValueError("non_key_attributes must be specified when projection_type is INCLUDE")


@dataclass
class DynamoDBTableProps:
    """Properties for DynamoDBTable construct.

    Attributes:
        table_name: Logical name for the table (e.g., "assets", "notifications")
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Naming prefix for the physical table name and SSM path.
            Pass the same prefix the owning stack was constructed with so tables
            and every other resource in the stack share one prefix. When omitted
            (None), falls back to ConfigManager's deployment.resource_prefix.
        global_secondary_indexes: List of GSI configurations (max 20)
        time_to_live_attribute: TTL attribute name (default: None, disabled)
        enable_streams: Enable DynamoDB Streams (default: False)
        stream_view_type: Stream view type when streams enabled
        table_class: Table class for cost optimization (default: STANDARD)
        encryption_type: Encryption type (default: AWS_MANAGED)
        encryption_key: KMS key for CUSTOMER_MANAGED encryption
        deletion_protection: Enable deletion protection (default: True for prod)
        point_in_time_recovery: Enable PITR (default: True)
        pitr_max_recovery_days: Max days for PITR recovery window (default: 30, max: 35)
        removal_policy: CDK removal policy (default: RETAIN)
        contributor_insights: Enable CloudWatch Contributor Insights
        ssm_path_prefix: Custom SSM path prefix (default: /{resource_prefix}/{environment}/dynamodb)
        partition_key_name: Base table partition key name (default: "PK")
        partition_key_type: Base table partition key type (default: STRING)
        sort_key_name: Base table sort key name (default: "SK"; None for a partition-key-only table)
        sort_key_type: Base table sort key type (default: STRING)
    """

    table_name: str
    environment: str
    resource_prefix: str | None = None
    global_secondary_indexes: list[GSIConfig] = field(default_factory=list)
    time_to_live_attribute: str | None = None
    enable_streams: bool = False
    stream_view_type: dynamodb.StreamViewType | None = None
    table_class: TableClass = TableClass.STANDARD
    encryption_type: EncryptionType = EncryptionType.AWS_MANAGED
    encryption_key: kms.IKey | None = None
    deletion_protection: bool | None = None  # Auto-set based on environment
    point_in_time_recovery: bool = True
    pitr_max_recovery_days: int = 30  # Default 30 days, max 35 per AWS limits
    removal_policy: RemovalPolicy = RemovalPolicy.RETAIN
    #: Use ``removal_policy`` exactly as given. Without it, RETAIN is downgraded to
    #: DESTROY outside prod; set it when the policy comes from operator config.
    honor_removal_policy: bool = False
    contributor_insights: bool = False
    ssm_path_prefix: str | None = None
    # Base-table key schema. Defaults follow Single-Table Design (generic PK/SK).
    # Override for entity-specific tables, e.g. partition_key_name="uploadId" with
    # sort_key_name=None for a partition-key-only table.
    partition_key_name: str = "PK"
    partition_key_type: dynamodb.AttributeType = dynamodb.AttributeType.STRING
    sort_key_name: str | None = "SK"
    sort_key_type: dynamodb.AttributeType = dynamodb.AttributeType.STRING

    # Loaded from ConfigManager (cached) — only used when resource_prefix is None
    _config_manager: ConfigManager | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        """Validate props and set defaults."""
        # Resolve resource_prefix: an explicit caller value wins; ConfigManager
        # is the fallback so the prefix has exactly one source per table.
        if self.resource_prefix is None:
            self._load_config()

        # Validate GSI count (DynamoDB limit is 20)
        if len(self.global_secondary_indexes) > 20:
            raise ValueError(f"Maximum 20 GSIs allowed, got {len(self.global_secondary_indexes)}")

        # Validate unique GSI names
        gsi_names = [gsi.index_name for gsi in self.global_secondary_indexes]
        if len(gsi_names) != len(set(gsi_names)):
            raise ValueError("GSI names must be unique")

        # Auto-enable deletion protection for production
        if self.deletion_protection is None:
            self.deletion_protection = self.environment in ("prod", "production")

        # Auto-set removal policy: RETAIN for production, DESTROY for non-production
        if (
            not self.honor_removal_policy
            and self.removal_policy == RemovalPolicy.RETAIN
            and self.environment not in ("prod", "production")
        ):
            self.removal_policy = RemovalPolicy.DESTROY

        # Validate encryption key provided for customer-managed encryption
        if self.encryption_type == EncryptionType.CUSTOMER_MANAGED and not self.encryption_key:
            raise ValueError(
                "encryption_key must be provided when encryption_type is CUSTOMER_MANAGED"
            )

        # Validate PITR max recovery days (AWS limit is 35 days)
        if self.pitr_max_recovery_days < 1 or self.pitr_max_recovery_days > 35:
            raise ValueError(
                f"pitr_max_recovery_days must be between 1 and 35, got {self.pitr_max_recovery_days}"
            )

        # Validate stream_view_type when streams enabled
        if self.enable_streams and not self.stream_view_type:
            self.stream_view_type = dynamodb.StreamViewType.NEW_AND_OLD_IMAGES

    def _load_config(self) -> None:
        """Resolve resource_prefix from ConfigManager (fallback path only)."""
        if self._config_manager is None:
            self._config_manager = ConfigManager(project_root=Path(__file__).parent.parent.parent)
        config = self._config_manager.get_config(self.environment)
        self.resource_prefix = config.deployment.resource_prefix


class DynamoDBTable(Construct):
    """DynamoDB table construct for Single-Table Design.

    Creates a DynamoDB TableV2 with:
    - Generic PK/SK keys for flexible entity storage
    - Configurable GSIs with standard naming conventions
    - On-demand billing (cost-optimized for variable workloads)
    - Point-in-time recovery enabled by default
    - Deletion protection for production environments
    - SSM parameters for cross-stack references

    Single-Table Design Key Patterns:
    - PK: Entity prefix + ID (e.g., "USER#123", "ORG#456")
    - SK: Relationship/type prefix + ID (e.g., "PROFILE", "ORDER#789")
    - GSI1PK/GSI1SK: Overloaded for different entity access patterns
    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: DynamoDBTableProps,
    ) -> None:
        super().__init__(scope, construct_id)

        self._props = props
        self._environment = props.environment
        self._resource_prefix = props.resource_prefix

        # Build encryption configuration
        encryption = self._build_encryption(props)

        # Build GSI configurations
        gsi_props = self._build_gsi_props(props.global_secondary_indexes)

        # Determine stream configuration
        dynamo_stream = props.stream_view_type if props.enable_streams else None

        # Create the TableV2
        self._table = dynamodb.TableV2(
            self,
            "Table",
            table_name=ResourceNames.table_name(
                props.table_name, props.environment, props.resource_prefix
            ),
            partition_key=dynamodb.Attribute(
                name=props.partition_key_name,
                type=props.partition_key_type,
            ),
            sort_key=(
                dynamodb.Attribute(
                    name=props.sort_key_name,
                    type=props.sort_key_type,
                )
                if props.sort_key_name
                else None
            ),
            billing=dynamodb.Billing.on_demand(),
            removal_policy=props.removal_policy,
            deletion_protection=props.deletion_protection,
            point_in_time_recovery_specification=dynamodb.PointInTimeRecoverySpecification(
                point_in_time_recovery_enabled=props.point_in_time_recovery,
                # Only set when PITR is on; CloudFormation rejects a period without it.
                recovery_period_in_days=(
                    props.pitr_max_recovery_days if props.point_in_time_recovery else None
                ),
            ),
            time_to_live_attribute=props.time_to_live_attribute,
            dynamo_stream=dynamo_stream,
            table_class=self._map_table_class(props.table_class),
            encryption=encryption,
            global_secondary_indexes=gsi_props if gsi_props else None,
            contributor_insights_specification=(
                dynamodb.ContributorInsightsSpecification(enabled=True)
                if props.contributor_insights
                else None
            ),
        )

        # Store GSI attribute names for reference
        self._gsi_attributes = self._collect_gsi_attributes(props.global_secondary_indexes)

        # Create SSM parameters
        self._create_ssm_parameters(props)

    def _build_encryption(self, props: DynamoDBTableProps) -> dynamodb.TableEncryptionV2:
        """Build encryption configuration based on props."""
        if props.encryption_type == EncryptionType.AWS_MANAGED:
            return dynamodb.TableEncryptionV2.aws_managed_key()
        elif props.encryption_type == EncryptionType.CUSTOMER_MANAGED:
            if props.encryption_key is None:
                return dynamodb.TableEncryptionV2.dynamo_owned_key()
            return dynamodb.TableEncryptionV2.customer_managed_key(props.encryption_key)
        else:
            return dynamodb.TableEncryptionV2.dynamo_owned_key()

    def _build_gsi_props(
        self, gsi_configs: list[GSIConfig]
    ) -> list[dynamodb.GlobalSecondaryIndexPropsV2]:
        """Build GSI props from configurations."""
        gsi_props = []

        for gsi in gsi_configs:
            # Build projection
            projection_type = self._map_projection_type(gsi.projection_type)

            gsi_prop = dynamodb.GlobalSecondaryIndexPropsV2(
                index_name=gsi.index_name,
                partition_key=dynamodb.Attribute(
                    name=gsi.partition_key_name or gsi.index_name + "PK",
                    type=gsi.partition_key_type,
                ),
                sort_key=(
                    dynamodb.Attribute(
                        name=gsi.sort_key_name,
                        type=gsi.sort_key_type,
                    )
                    if gsi.sort_key_name
                    else None
                ),
                projection_type=projection_type,
                non_key_attributes=gsi.non_key_attributes,
            )
            gsi_props.append(gsi_prop)

        return gsi_props

    def _map_projection_type(self, projection: ProjectionType) -> dynamodb.ProjectionType:
        """Map our ProjectionType enum to CDK ProjectionType."""
        mapping = {
            ProjectionType.ALL: dynamodb.ProjectionType.ALL,
            ProjectionType.KEYS_ONLY: dynamodb.ProjectionType.KEYS_ONLY,
            ProjectionType.INCLUDE: dynamodb.ProjectionType.INCLUDE,
        }
        return mapping[projection]

    def _map_table_class(self, table_class: TableClass) -> dynamodb.TableClass:
        """Map our TableClass enum to CDK TableClass."""
        mapping = {
            TableClass.STANDARD: dynamodb.TableClass.STANDARD,
            TableClass.STANDARD_INFREQUENT_ACCESS: dynamodb.TableClass.STANDARD_INFREQUENT_ACCESS,
        }
        return mapping[table_class]

    def _collect_gsi_attributes(self, gsi_configs: list[GSIConfig]) -> set[str]:
        """Collect all GSI attribute names for reference."""
        attributes: set[str] = set()
        for gsi in gsi_configs:
            if gsi.partition_key_name:
                attributes.add(gsi.partition_key_name)
            if gsi.sort_key_name:
                attributes.add(gsi.sort_key_name)
        return attributes

    def _get_ssm_path_prefix(self, props: DynamoDBTableProps) -> str:
        """Get SSM path prefix for this table."""
        return (
            props.ssm_path_prefix
            or f"/{props.resource_prefix}/{props.environment}/dynamodb/{props.table_name}"
        )

    def _create_ssm_parameters(self, props: DynamoDBTableProps) -> None:
        """Create SSM parameters for cross-stack references."""
        ssm_prefix = self._get_ssm_path_prefix(props)

        ssm.StringParameter(
            self,
            "TableNameParameter",
            parameter_name=f"{ssm_prefix}/table-name",
            string_value=self._table.table_name,
            description=f"DynamoDB table name for {props.table_name}",
        )

        ssm.StringParameter(
            self,
            "TableArnParameter",
            parameter_name=f"{ssm_prefix}/table-arn",
            string_value=self._table.table_arn,
            description=f"DynamoDB table ARN for {props.table_name}",
        )

        # Store GSI names for reference
        if props.global_secondary_indexes:
            gsi_names = ",".join(gsi.index_name for gsi in props.global_secondary_indexes)
            ssm.StringParameter(
                self,
                "GSIListParameter",
                parameter_name=f"{ssm_prefix}/gsi-names",
                string_value=gsi_names,
                description=f"Comma-separated list of GSI names for {props.table_name}",
            )

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        table_name: str,
        environment: str,
        ssm_path_prefix: str | None = None,  # noqa: ARG004
        resource_prefix: str | None = None,
    ) -> dynamodb.ITable:
        """Look up the table using deterministic naming without SSM dependency.

        Args:
            scope: CDK construct scope
            construct_id: Unique identifier for the imported table
            table_name: Logical table name used during creation
            environment: Deployment environment (dev, staging, prod)
            ssm_path_prefix: Unused, kept for backward compatibility
            resource_prefix: Naming prefix used when the table was created.
                Falls back to ConfigManager's deployment.resource_prefix.

        Returns:
            The imported DynamoDB table interface
        """
        if resource_prefix is None:
            # Load config to get resource_prefix
            config_manager = ConfigManager(project_root=Path(__file__).parent.parent.parent)
            config = config_manager.get_config(environment)
            resource_prefix = config.deployment.resource_prefix

        table_name_value = ResourceNames.table_name(table_name, environment, resource_prefix)

        return dynamodb.Table.from_table_name(scope, construct_id, table_name_value)

    @staticmethod
    def from_table_attributes(
        scope: Construct,
        construct_id: str,
        table_name: str,
        table_arn: str,
        gsi_names: list[str] | None = None,
    ) -> dynamodb.ITable:
        """Import table from known attributes.

        Use this when you have the table name and ARN directly.

        Args:
            scope: CDK construct scope
            construct_id: Unique identifier for the imported table
            table_name: Physical table name
            table_arn: Table ARN
            gsi_names: List of GSI names (for grant methods)

        Returns:
            The imported DynamoDB table interface
        """
        return dynamodb.Table.from_table_attributes(
            scope,
            construct_id,
            table_name=table_name,
            table_arn=table_arn,
            global_indexes=gsi_names,
        )

    def add_gsi(
        self,
        index_name: str,
        partition_key_name: str | None = None,
        sort_key_name: str | None = None,
        projection_type: ProjectionType = ProjectionType.ALL,
        non_key_attributes: list[str] | None = None,
    ) -> None:
        """Add a GSI after table creation.

        Note: This is useful for adding GSIs dynamically, but prefer
        defining all GSIs in props for better visibility.

        Args:
            index_name: Name of the GSI
            partition_key_name: Partition key name (default: {index_name}PK)
            sort_key_name: Sort key name (default: {index_name}SK)
            projection_type: Projection type
            non_key_attributes: Attributes to include for INCLUDE projection
        """
        pk_name = partition_key_name or f"{index_name}PK"
        sk_name = sort_key_name or f"{index_name}SK"

        self._table.add_global_secondary_index(
            index_name=index_name,
            partition_key=dynamodb.Attribute(
                name=pk_name,
                type=dynamodb.AttributeType.STRING,
            ),
            sort_key=(
                dynamodb.Attribute(
                    name=sk_name,
                    type=dynamodb.AttributeType.STRING,
                )
                if sk_name
                else None
            ),
            projection_type=self._map_projection_type(projection_type),
            non_key_attributes=non_key_attributes,
        )

        # Update tracked attributes
        self._gsi_attributes.add(pk_name)
        if sk_name:
            self._gsi_attributes.add(sk_name)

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

    @property
    def table_stream_arn(self) -> str | None:
        """Returns the table stream ARN if streams are enabled."""
        return self._table.table_stream_arn

    @property
    def gsi_attributes(self) -> set[str]:
        """Returns the set of all GSI attribute names."""
        return self._gsi_attributes.copy()

    @property
    def environment(self) -> str:
        """Returns the deployment environment."""
        return self._environment
