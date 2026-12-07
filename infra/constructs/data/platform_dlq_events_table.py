"""CDK construct for the platform failed-message store.

Every message that reaches a dead-letter queue lands here, escalated on arrival.
Before this table, all 27 dead-letter queues in the platform had zero consumers: a
message that exhausted its retries sat in a queue for 14 days and then expired,
leaving no record it had ever existed and no way to recover it. The table is what
turns "work was silently lost" into "work is sitting in an inbox, attributed to a
tenant, with the payload still attached".

One table serves every domain. That is a deliberate reversal of the two per-service
stores it replaces (``connector-human-review`` and ``pipe-dlq-messages``): a
per-service store means a per-service inbox, a per-service replay path and a
per-service UI, and the reason 20 of the 22 domains had none of those is that
nobody was going to build them 22 times.

Key schema (see ``shared_utilities.dlq_events`` for the authoritative builders):

- ``PK  = TENANT#{tenantId}`` or ``PLATFORM`` when the message carries no tenant
- ``SK  = DLQEVENT#{domain}#{failureClass}#{dedupeHash}``

The sort key is **deterministic**, derived from what failed rather than from the
message id. A redelivery of the same failure converges onto the same item and
increments its attempt count instead of creating a second row. Without that, one
bad batch of 400 identical failures reads as 400 problems.

Three access patterns, three indexes — the inbox is unusable without all of them:

- ``GSI1PK = STATUS#{status}`` / ``GSI1SK = {firstSeenAt}`` — the default inbox:
  every tenant's items in one status, oldest first (a tenant scope is a filter).
  Status is part of the partition key, so a status transition **must** rewrite
  ``GSI1PK``; the repository does this.
- ``GSI2PK = DOMAIN#{domain}`` / ``GSI2SK = {firstSeenAt}`` — platform-wide triage
  across tenants, which is how an operator answers "is this one tenant or is the
  entities indexer broken for everyone".
- ``GSI3PK = GROUP#{domain}#{errorCode}`` / ``GSI3SK = {firstSeenAt}`` — collapsed
  failure groups. This is the index that makes the inbox legible: 44 rows of
  ``ASSET_NOT_FOUND`` is one problem and should be one row with one bulk action.

TTL is 90 days on ``ttl``. A dead-letter message is evidence, but it is evidence
with a shelf life — past a quarter, an unactioned failure is a data-retention
liability rather than a recovery opportunity.

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from constants import PlatformObservability, ResourceNames

from .._cdk import Construct

#: The table's global secondary indexes, named once so the definition and the grant
#: cannot disagree. A grant that omits an index does not fail at synth or at deploy —
#: it fails on the first query, as an ``AccessDeniedException`` in a Lambda log.
GLOBAL_INDEX_NAMES = ("GSI1", "GSI2", "GSI3")


@dataclass
class PlatformDlqEventsTableProps:
    """Properties for :class:`PlatformDlqEventsTable`.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix from config (e.g. ``ml2``).
        removal_policy: Removal policy for the table.
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class PlatformDlqEventsTable(Construct):
    """The platform failed-message store, plus its cross-stack SSM parameters.

    Owned by ``DataPlaneStack`` because it is stateful and outlives any single
    service. The escalator worker and the observability API both reach it by name
    from SSM rather than by construct reference, so neither becomes a build-time
    dependency of the data tier.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PlatformDlqEventsTableProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self._table = self._create_table()
        self._create_ssm_parameters()

    def _create_table(self) -> dynamodb.ITable:
        """Create the table via the shared ``DynamoDBTable`` construct.

        Delegating means the table inherits the platform defaults — on-demand
        billing, point-in-time recovery, AWS-managed encryption, production
        deletion protection and the ``{prefix}-{env}-{name}`` naming convention —
        rather than restating them and drifting from the other 30 tables.
        """
        from .tables import DynamoDBTable, DynamoDBTableProps, GSIConfig

        table_construct = DynamoDBTable(
            self,
            "DlqEventsTable",
            props=DynamoDBTableProps(
                table_name=PlatformObservability.DLQ_EVENTS_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                global_secondary_indexes=[
                    # GSI1 — inbox: every tenant's items in a given status, oldest first.
                    # GSI2 — platform-wide per-domain triage across tenants.
                    # GSI3 — collapsed failure groups, the default inbox view.
                    GSIConfig(index_name=name)
                    for name in GLOBAL_INDEX_NAMES
                ],
                time_to_live_attribute="ttl",
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=None,  # Use the default dynamodb path.
            ),
        )
        return table_construct.table

    def _create_ssm_parameters(self) -> None:
        """Publish name and ARN under the observability paths.

        Both are needed rather than just the name: the escalator resolves the table
        by name at runtime, while stacks that grant access to it need the ARN at
        synth time without importing this construct.
        """
        environment = self._props.environment
        prefix = self._props.resource_prefix

        ssm.StringParameter(
            self,
            "DlqEventsTableNameParam",
            parameter_name=PlatformObservability.SSMPaths.dlq_events_table_name(
                prefix, environment
            ),
            string_value=self._table.table_name,
            description="Platform failed-message store table name",
        )
        ssm.StringParameter(
            self,
            "DlqEventsTableArnParam",
            parameter_name=PlatformObservability.SSMPaths.dlq_events_table_arn(prefix, environment),
            string_value=self._table.table_arn,
            description="Platform failed-message store table ARN",
        )

    @property
    def table(self) -> dynamodb.ITable:
        """The failed-message store table."""
        return self._table

    @property
    def table_name(self) -> str:
        return self._table.table_name

    @property
    def table_arn(self) -> str:
        return self._table.table_arn

    @staticmethod
    def from_ssm_lookup(
        scope: Construct,
        construct_id: str,
        *,
        environment: str,
        resource_prefix: str,
    ) -> dynamodb.ITable:
        """Import the table by deterministic name, for stacks that only grant access.

        Uses the naming convention rather than an SSM read because a deploy-time SSM
        value cannot be used to derive the index ARNs a grant needs.

        ``from_table_attributes`` with ``global_indexes`` rather than
        ``from_table_name``: CDK only adds ``{tableArn}/index/*`` to a grant when the
        imported table declares it has indexes, and ``from_table_name`` cannot know
        that, so it silently grants table-level access only. Every read this table
        exists to serve goes through GSI1, GSI2 or GSI3 — so the inbox returned
        ``AccessDeniedException`` on ``dynamodb:Query`` against
        ``{table}/index/GSI1`` for its default view, on a deployment whose synth and
        deploy both succeeded. The index names are the ones declared in
        :meth:`_create_table`; a test asserts the two lists match.
        """
        return dynamodb.Table.from_table_attributes(
            scope,
            construct_id,
            table_name=ResourceNames.table_name(
                PlatformObservability.DLQ_EVENTS_TABLE, environment, resource_prefix
            ),
            global_indexes=list(GLOBAL_INDEX_NAMES),
        )
