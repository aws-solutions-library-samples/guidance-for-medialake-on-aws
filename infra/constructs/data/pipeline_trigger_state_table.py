"""CDK construct for Pipelines Service — trigger and pipeline state table.

Holds two kinds of rows (spec pipeline-state-live-entities), each in a
per-pipeline partition so IAM ``dynamodb:LeadingKeys`` can confine every role to
its own rows:

- **trigger rows** — one per ``(pipeline, trigger instance, asset)`` holding what an
  ``asset-conditions-trigger`` has observed, whether the asset may start and the
  start lease, plus the single-flight gate rows. Written only by the per-pipeline
  trigger Lambdas (the tenant trigger role, story A1-4) and repaired by the
  trigger reconciler.
- **pipeline state rows** — the documents a pipeline's steps keep across runs
  (``ctx.state`` in the node middleware), written by the pipeline's own node role.

Why its own table
-----------------
The obvious home was the executions table. Two things ruled it out: the execution
stream consumers (dispatcher, archiver) accept ``EXEC#`` sort keys only and would
have to learn to skip a new prefix, and — the real reason — the trigger worker's
role would then need write access to the table that holds execution rows. A
dedicated table lets the trigger role be granted exactly its bookkeeping and
nothing a node or the processor owns.

Key schema (builders in ``backend/src/pipelines/domain/state_keys.py``)
----------------------------------------------------------------------
- PK ``TENANT#{tenantId}#PIPE#{pipelineId}#TRIG``: SK ``TS#{triggerInstanceId}#{assetId}``
  (compound trigger) and ``SF#{group}`` (single flight).
- PK ``TENANT#{tenantId}#PIPE#{pipelineId}#STATE#{shard}``: SK ``PS#…`` (pipeline
  scope), ``SS#…`` (step scope), ``XS#…`` (execution scope).
- TTL attribute ``ttl``: 90 days from the last observation for trigger rows, the
  scope's ``ttlDays`` for state rows.
- GSI ``OPEN`` (``open_pk``/``open_sk``, projection ALL), sparse: only trigger rows
  that still have a start to make carry the attributes, so the reconciler queries
  open rows in eight shards instead of scanning a table that also holds node state.
- No streams.

CloudFormation owns this table, so it is NOT registered with the runtime
resource registry. TTL reaps rows; pipeline delete and tenant erasure delete a
pipeline's partitions (``infra/pipeline_state_repository.py``).

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from constants import PipelinesService, ResourceNames

from .._cdk import Construct


@dataclass
class PipelineTriggerStateTableProps:
    """Properties for :class:`PipelineTriggerStateTableConstruct`."""

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class PipelineTriggerStateTableConstruct(Construct):
    """Compound-trigger state table + SSM parameters."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PipelineTriggerStateTableProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._table = self._create_table()
        self._create_ssm_parameters()

    def _create_table(self) -> dynamodb.ITable:
        from .tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "TriggerStateTable",
            props=DynamoDBTableProps(
                table_name=PipelinesService.TRIGGER_STATE_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    GSIConfig(
                        index_name=PipelinesService.TRIGGER_STATE_OPEN_INDEX,
                        partition_key_name="open_pk",
                        sort_key_name="open_sk",
                    ),
                ],
                time_to_live_attribute="ttl",
                enable_streams=False,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=None,
            ),
        )
        return table_construct.table

    def _create_ssm_parameters(self) -> None:
        env = self._props.environment
        lp = self._props.resource_prefix
        ssm.StringParameter(
            self,
            "TriggerStateTableNameParam",
            parameter_name=PipelinesService.SSMPaths.trigger_state_table_name(lp, env),
            string_value=self._table.table_name,
        )
        ssm.StringParameter(
            self,
            "TriggerStateTableArnParam",
            parameter_name=PipelinesService.SSMPaths.trigger_state_table_arn(lp, env),
            string_value=self._table.table_arn,
        )

    @property
    def table(self) -> dynamodb.ITable:
        return self._table

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        resource_prefix: str,
        environment: str,
    ) -> dynamodb.ITable:
        """Look up the table using deterministic naming."""
        table_name_value = ResourceNames.table_name(
            PipelinesService.TRIGGER_STATE_TABLE, environment, resource_prefix
        )
        return dynamodb.Table.from_table_name(scope, construct_id, table_name_value)
