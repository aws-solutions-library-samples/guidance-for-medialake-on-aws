"""CDK construct — the cross-container cache for composed observability payloads.

**What it is.** One DynamoDB item per rendered payload per window, so the several
requests that make up one Platform Observability page load can share a composition
instead of each computing it.

**Why it is needed.** The composer already had a 30-second in-process cache and it was
effectively never hitting. Measured on the deployed stack, a single page load issued
five requests and every one of them was a cold start — five containers, five empty
caches, five identical compositions. A per-container cache cannot dedupe concurrent
requests, and with ``provisioned_concurrency.categories.api`` at 0 there is no warm container to
land on.

**Why a cache and not a snapshot archive.** This deliberately does *not* revive the
scheduled prober that ``services.health_service`` rejected on cost. A
full composition requests on the order of 1,400 CloudWatch metrics; at $0.01 per 1,000,
a 60-second schedule is roughly $600/month and a 5-minute schedule roughly $120/month,
billed whether or not anyone has the page open. Filled on demand instead, it costs in
proportion to real use — and *less* than the status quo, because concurrent readers stop
each buying their own CloudWatch read.

Key schema (single partition; the item count is bounded by kinds x windows, under 20):

- ``PK`` = ``SNAPSHOT``
- ``SK`` = ``{kind}#{window}`` — e.g. ``TIMELINE#24h``
- ``payload`` — gzipped, base64-encoded JSON (the 24h timeline measured 55 KB raw, so
  compression is what keeps a 30-day window clear of the 400 KB item ceiling)
- ``computed_at`` — epoch seconds; the reader's staleness clock
- ``lease_until`` — epoch seconds, present only while a writer holds the refresh lease,
  which is what makes revalidation single-flight
- ``ttl`` — one hour, so a window nobody visits reaps itself

No GSIs. Every read is a point read on a key the caller already knows, and a secondary
index on a table of twenty cache entries would be cost and surface area for nothing.

"""

from dataclasses import dataclass

from aws_cdk import RemovalPolicy
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_ssm as ssm

from constants import PlatformObservability, ResourceNames

from .._cdk import Construct


@dataclass
class PlatformHealthSnapshotTableProps:
    """Properties for :class:`PlatformHealthSnapshotTable`.

    Attributes:
        environment: Deployment environment (dev, staging, prod).
        resource_prefix: Resource prefix from config (e.g. ``ml2``).
        removal_policy: Removal policy for the table.
    """

    environment: str
    resource_prefix: str
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class PlatformHealthSnapshotTable(Construct):
    """The composed-payload cache, plus its cross-stack SSM parameters.

    Owned by ``DataPlaneStack`` alongside the failed-message store, following the same
    rule: stateful resources live in the data tier, and consumers reach them by
    deterministic name rather than by construct reference.

    Unlike that store, everything here is derived and disposable — it can be emptied at
    any moment and the only consequence is that the next page load is as slow as it used
    to be. That is why it carries no point-in-time recovery concern of its own and why
    the API treats it as strictly optional.

    """

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: PlatformHealthSnapshotTableProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props

        self._table = self._create_table()
        self._create_ssm_parameters()

    def _create_table(self) -> dynamodb.ITable:
        """Create the table via the shared ``DynamoDBTable`` construct.

        Delegating means it inherits the platform defaults — on-demand billing,
        AWS-managed encryption, the ``{prefix}-{env}-{name}`` naming convention — rather
        than restating them and drifting from the other tables.

        Point-in-time recovery is switched off deliberately, and it is the one default
        worth overriding here: PITR exists to recover data you cannot recompute, and
        every byte in this table is a cache of something CloudWatch still holds. Paying
        continuous backup for a disposable hour-long cache would be spending money to
        protect nothing.
        """
        from .tables import DynamoDBTable, DynamoDBTableProps

        table_construct = DynamoDBTable(
            self,
            "HealthSnapshotTable",
            props=DynamoDBTableProps(
                table_name=PlatformObservability.HEALTH_SNAPSHOT_TABLE,
                environment=self._props.environment,
                resource_prefix=self._props.resource_prefix,
                # No GSIs: every read is a point read on a known key.
                time_to_live_attribute="ttl",
                point_in_time_recovery=False,
                removal_policy=self._props.removal_policy,
                ssm_path_prefix=None,  # Use the default dynamodb path.
            ),
        )
        return table_construct.table

    def _create_ssm_parameters(self) -> None:
        """Publish name and ARN under the observability paths, mirroring the DLQ store."""
        environment = self._props.environment
        prefix = self._props.resource_prefix

        ssm.StringParameter(
            self,
            "HealthSnapshotTableNameParam",
            parameter_name=PlatformObservability.SSMPaths.health_snapshot_table_name(
                prefix, environment
            ),
            string_value=self._table.table_name,
            description="Platform observability composed-payload cache table name",
        )
        ssm.StringParameter(
            self,
            "HealthSnapshotTableArnParam",
            parameter_name=PlatformObservability.SSMPaths.health_snapshot_table_arn(
                prefix, environment
            ),
            string_value=self._table.table_arn,
            description="Platform observability composed-payload cache table ARN",
        )

    @property
    def table(self) -> dynamodb.ITable:
        """The composed-payload cache table."""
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

        ``from_table_name`` is sufficient here, unlike the failed-message store: that
        one needed ``from_table_attributes`` with ``global_indexes`` because CDK omits
        ``{tableArn}/index/*`` from a grant on a table that does not declare indexes,
        and every read it serves goes through a GSI. This table has no indexes, so a
        table-level grant is exactly the whole grant.
        """
        return dynamodb.Table.from_table_name(
            scope,
            construct_id,
            ResourceNames.table_name(
                PlatformObservability.HEALTH_SNAPSHOT_TABLE, environment, resource_prefix
            ),
        )
