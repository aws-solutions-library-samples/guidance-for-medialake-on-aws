"""CDK construct for Pipelines Service — Pipeline Executions DynamoDB table.

Creates:
- Executions single-table (execution records, step details, step cache, circuit breakers)
- GSI1: tenant+status (GSI1PK=TENANT#{tenantId}, GSI1SK=STATUS#{status}#TIME#{time})
- GSI2: pipeline+time (GSI2PK=PIPELINE#{pipelineId}, GSI2SK=TIME#{time})
- GSI3: circuit breaker (GSI3PK=CIRCUIT#{env}#{nodeType}, GSI3SK=STEP#{stepId})
- TTL enabled (attribute: ttl)
- DynamoDB Streams (NEW_AND_OLD_IMAGES) for OpenSearch indexing
- On-demand billing, PITR, deletion protection
- SSM parameters for cross-stack references

Key schema:
- PK: TENANT#{tenantId}, SK: EXEC#{executionId}              — Execution record
- PK: TENANT#{tenantId}, SK: EXEC#{id}#STEP#{stepId}         — Step detail
- PK: WF#{pipelineId}#STEP#{stepId}, SK: HASH#{hash}         — Step cache (V1.1)
- PK: CIRCUIT#{env}#{nodeType}#{stepId}, SK: STATE            — Circuit breaker (V1.1)

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from constants import PipelinesService, ResourceNames

from .._cdk import Construct


@dataclass
class PipelineExecutionTableProps:
    """Properties for PipelineExecutionTableConstruct.

    Attributes:
        environment: Deployment environment (dev, staging, prod)
        resource_prefix: Resource prefix (e.g., "ml2")
        resource_prefix: Resource prefix from config (e.g., "mlake")
        removal_policy: Removal policy for resources
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class PipelineExecutionTableConstruct(Construct):
    """CDK construct for Pipelines Service — Pipeline Executions DynamoDB table.

    Single-table design for executions with:
    - GSI1: tenant+status queries
    - GSI2: pipeline+time queries
    - GSI3: circuit breaker lookups (V1.1)
    - TTL for automatic execution record expiration
    - DynamoDB Streams: NEW_AND_OLD_IMAGES for OpenSearch indexing

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PipelineExecutionTableProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self._table = self._create_table()
        self._create_ssm_parameters()

    def _create_table(self) -> dynamodb.ITable:
        """Create the pipeline executions single-table."""
        from .tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "ExecutionsTable",
            props=DynamoDBTableProps(
                table_name=PipelinesService.EXECUTIONS_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    # GSI1 is the sparse node-run join: step rows that
                    # carry a node_run_id enter it (GSI1PK=TENANT#{t}#NODERUN#
                    # {id}) so created_by_run_id → owning execution resolves in
                    # one query. GSI2 (pipeline+time) and GSI3 (circuit) were
                    # declared but never populated by ANY write path — retired
                    # (greenfield redeploys remove any
                    # dependency-verification burden).
                    GSIConfig(index_name="GSI1"),
                ],
                time_to_live_attribute="ttl",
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
            "ExecutionsTableNameParam",
            parameter_name=PipelinesService.SSMPaths.executions_table_name(lp, env),
            string_value=self._table.table_name,
        )
        ssm.StringParameter(
            self,
            "ExecutionsTableArnParam",
            parameter_name=PipelinesService.SSMPaths.executions_table_arn(lp, env),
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
        resource_prefix: str,
        environment: str,
    ) -> dynamodb.ITable:
        """Look up the executions table using deterministic naming."""
        table_name_value = ResourceNames.table_name(
            PipelinesService.EXECUTIONS_TABLE, environment, resource_prefix
        )
        return dynamodb.Table.from_table_name(scope, construct_id, table_name_value)
