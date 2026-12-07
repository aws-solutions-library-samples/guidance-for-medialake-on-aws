"""Conformed cross-domain cost views — read-only, materialising nothing.

WHY THIS IS THE ONLY CROSS-DOMAIN PIECE
---------------------------------------
Every domain records the cost of what IT consumed into ITS OWN store and
publishes to ITS OWN Iceberg namespace. Answering "which agent, pipeline or
prompt is costing me the most" is inherently cross-domain, so exactly one place
is allowed to look across all of them — and it looks at the PUBLISHED exports,
never at another domain's operational store. That is what keeps this from
violating domain ownership: reading an export is reading a contract.

TWO CONSTRAINTS THAT ARE NOT NEGOTIABLE
---------------------------------------
1. READ-ONLY on every domain namespace. This construct is granted no write
   permission anywhere, so it cannot corrupt a domain's data even by accident.
2. It MATERIALISES NOTHING. The query IS the merge. A materialised copy would be
   a second source of truth for money, which reintroduces exactly the drift this
   design exists to prevent — two dashboards disagreeing and no way to say which
   is right. If dashboard latency ever demands a rollup, it must be an explicitly
   derived, rebuildable-from-source artifact with a documented refresh, never
   something a reader treats as authoritative.

Removing this later is cheap: drop the database and the saved query, and every
domain's data is untouched.

WHY A SAVED QUERY AND NOT A VIEW
--------------------------------
This was designed as an Athena view, and Athena will not allow one. Verified
against a real deployment: ``CREATE OR REPLACE VIEW`` in the conformed database
over a publisher namespace is rejected at plan time with

    CREATE VIEW statements are not yet supported for Cross-Account Glue
    DataCatalogs

because every publisher namespace lives under the FEDERATED S3 Tables catalog.
The constraint is specifically the federated reference, not this database and not
the query: a trivial view in the same database succeeds, and the full union with
its deduplication runs fine as a plain ``SELECT``. Both were confirmed by running
them.

So the conformed layer ships as an Athena NAMED QUERY — one canonical, versioned
definition that appears in the workgroup's saved queries and materialises nothing.
That keeps every invariant above. What it gives up is being addressable as
``FROM conformed.cost_facts`` by a BI tool, which is a real loss in ergonomics and
the reason this is worth revisiting if Athena lifts the restriction. The
alternative — a CTAS table refreshed on a schedule — was rejected because it is
exactly the second source of truth for money that constraint 2 forbids.

DEDUPLICATION
-------------
The union deduplicates on ``(fact_id, dimension)``. ``fact_id`` is a
deterministic hash of (tenant, unit of work, dimension), so a fact recorded twice
— by a retry, or by two domains describing the same unit of work — collapses to
one row instead of double-counting. Without that key the union would be a guess.

Note that within ONE domain the deduplication is currently redundant: each cold
table is written by a MERGE on its natural key, so a domain cannot contain the
same fact twice. It earns its place the moment a SECOND domain publishes cost
facts about the same unit of work, which is the case it was designed for and the
case that is not yet exercised.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import aws_cdk as cdk
from aws_cdk import RemovalPolicy
from aws_cdk import aws_athena as athena
from aws_cdk import aws_glue as glue
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3 as s3

from constants import ColdTier

from .._cdk import Construct

#: Columns the conformed query exposes, in order. A fixed projection rather than
#: ``SELECT *`` because the union requires every branch to agree column-for-column:
#: a domain adding a column to its own cold table must not silently change the
#: shape of the cross-domain result, and ``*`` would make that a runtime surprise
#: instead of a deliberate edit here.
CONFORMED_COLUMNS: tuple[str, ...] = (
    "tenant_id",
    "fact_id",
    "occurred_at",
    "dimension",
    "source_service",
    "provider",
    "resource_id",
    "region",
    "amount",
    "currency",
    "cost_status",
    "rate_version",
    "rate_effective_from",
    "input_tokens",
    "output_tokens",
    "vcpu_seconds",
    "gb_seconds",
    "unit_count",
)


def build_conformed_sql(*, catalog_id: str, publisher_databases: list[str], table: str) -> str:
    """The one canonical cross-domain cost query.

    Each publisher contributes one ``SELECT`` carrying a literal ``domain`` label,
    so a reader can attribute a row without joining anything. The branches are
    ``UNION ALL``, never ``UNION``: plain ``UNION`` would deduplicate on the whole
    row, which silently merges two genuinely distinct facts that happen to have
    identical values and is not the deduplication this contract specifies.

    Deduplication is an explicit ``row_number()`` over ``(fact_id, dimension)``,
    ordered by the domain label so the surviving row is deterministic rather than
    whichever branch the engine happened to read first. If two domains ever report
    DIFFERENT amounts for the same ``fact_id``, this picks one and the reconciler is
    what surfaces the disagreement — the dedup deliberately does not average, sum,
    or otherwise invent a number to paper over a contradiction.
    """
    if not publisher_databases:
        raise ValueError(
            "a conformed query with no publisher is not a query: it would return "
            "zero rows and read as 'nothing was spent'"
        )

    projection = ", ".join(CONFORMED_COLUMNS)
    # B608 is suppressed on the two statements below. Not user input, and not a
    # runtime query: this builds an Athena VIEW definition at CDK synth time.
    # `catalog_id`, `table` and every entry in `publisher_databases` are computed
    # by ColdTier (which validates each namespace segment as a Glue identifier —
    # see ColdTier.namespace), and `projection` is a module constant. There is no
    # request path into any of them.
    branches = [
        f"    SELECT '{database}' AS domain, {projection}\n"  # nosec B608
        f'    FROM "{catalog_id}"."{database}"."{table}"'
        for database in publisher_databases
    ]
    union = "\n    UNION ALL\n".join(branches)
    return (
        "-- Conformed cross-domain cost facts. Deduplicated on (fact_id, dimension).\n"  # nosec B608
        "-- Generated by the CostAnalytics construct; edit there, not here.\n"
        f"WITH published AS (\n{union}\n),\n"
        "ranked AS (\n"
        f"    SELECT domain, {projection},\n"
        "           row_number() OVER (\n"
        "               PARTITION BY fact_id, dimension ORDER BY domain\n"
        "           ) AS dedup_rank\n"
        "    FROM published\n"
        ")\n"
        f"SELECT domain, {projection}\n"
        "FROM ranked\n"
        "WHERE dedup_rank = 1"
    )


@dataclass
class CostAnalyticsProps:
    """Properties for :class:`CostAnalytics`.

    Attributes:
        environment: Deployment environment.
        resource_prefix: Naming prefix.
        publisher_databases: Glue databases the participating domains publish
            their cost facts into. Read-only sources; this construct never writes
            them.
        catalog_id: Athena/Glue catalog the publisher namespaces live under —
            ``s3tablescatalog/{bucket}`` for S3 Tables. Load-bearing: a federated
            catalog's Glue resource ARNs embed this path, and the plain
            ``database/{name}`` form grants nothing (see
            :meth:`CostAnalytics._create_reader_role`).
        table_bucket_arn: The S3 Tables bucket holding those namespaces. Reading
            an Iceberg table needs ``s3tables`` permissions in addition to Glue.
        removal_policy: Applied to the results bucket. Query results are
            regenerable, so destroying them loses nothing — unlike the domain
            namespaces, which this construct does not own and cannot delete.
    """

    environment: str
    resource_prefix: str
    publisher_databases: list[str] = field(default_factory=list)
    catalog_id: str = ""
    table_bucket_arn: str = ""
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class CostAnalytics(Construct):
    """Athena workgroup + conformed views over every domain's published facts."""

    def __init__(self, scope: Construct, construct_id: str, *, props: CostAnalyticsProps) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        stack = cdk.Stack.of(self)
        prefix = f"{props.resource_prefix}-{props.environment}"

        # Query results only. Deliberately NOT a store of cost data: nothing here
        # is authoritative, so a lifecycle expiry on it cannot lose a fact.
        self.results_bucket = s3.Bucket(
            self,
            "ResultsBucket",
            bucket_name=f"{prefix}-cost-analytics-results-{stack.account}-{stack.region}",
            encryption=s3.BucketEncryption.S3_MANAGED,
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            enforce_ssl=True,
            versioned=False,
            removal_policy=props.removal_policy,
            auto_delete_objects=props.removal_policy == RemovalPolicy.DESTROY,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="expire-query-results",
                    expiration=cdk.Duration.days(30),
                    enabled=True,
                )
            ],
        )

        self.workgroup = athena.CfnWorkGroup(
            self,
            "WorkGroup",
            name=f"{prefix}-cost-analytics",
            description=(
                "Conformed cross-domain cost views. Read-only over each domain's "
                "published Iceberg namespace; materialises nothing."
            ),
            state="ENABLED",
            # Without this, DELETING this workgroup fails the moment anything has
            # queried it: DeleteWorkGroup is non-recursive by default and refuses
            # while query executions or saved queries remain. The workgroup owns a
            # NamedQuery (see _create_conformed_query), so it is never empty after
            # a single deploy, and every query run through it is a machine-issued
            # read of already-published facts — there is no saved human work here
            # to preserve. Observed as a stack destroy that stalls on a workgroup
            # a fresh deploy creates without complaint, which is why this reads as
            # a "not a new environment" failure. Matches ColdTierTable.
            recursive_delete_option=True,
            work_group_configuration=athena.CfnWorkGroup.WorkGroupConfigurationProperty(
                enforce_work_group_configuration=True,
                publish_cloud_watch_metrics_enabled=True,
                result_configuration=athena.CfnWorkGroup.ResultConfigurationProperty(
                    output_location=f"s3://{self.results_bucket.bucket_name}/results/",
                    encryption_configuration=(
                        athena.CfnWorkGroup.EncryptionConfigurationProperty(
                            encryption_option="SSE_S3"
                        )
                    ),
                ),
            ),
        )

        # The conformed database holds VIEWS ONLY. No table in it stores a fact.
        self.database = glue.CfnDatabase(
            self,
            "Database",
            catalog_id=stack.account,
            database_input=glue.CfnDatabase.DatabaseInputProperty(
                name=f"{props.resource_prefix}_{props.environment}_cost_conformed",
                description=(
                    "Views only. Deduplicated on (fact_id, dimension) across every "
                    "domain's published cost namespace."
                ),
            ),
        )

        self.reader_role = self._create_reader_role(stack, prefix)
        self.conformed_query = self._create_conformed_query()

    def grant_cost_read(self, grantee: iam.IGrantable) -> None:
        """Let another principal run the conformed cost reads, and nothing more.

        Exists so the ``/platform/cost`` API Lambda — which runs on the
        DataPlane-owned console role, not on :attr:`reader_role` — gets exactly the
        same permission set rather than a hand-copied approximation of it. One
        definition of "what a cost reader needs" is the point: the federated Glue
        ARN shape is easy to get subtly wrong, and the failure presents as
        ``TABLE_NOT_FOUND`` for a table that plainly exists.

        Read-only, like the role itself: no ``s3tables:PutTableData``, no
        ``glue:UpdateTable``, so a caller cannot commit an Iceberg snapshot.
        """
        principal = grantee.grant_principal
        for statement in self._read_statements(cdk.Stack.of(self)):
            principal.add_to_principal_policy(statement)
        self.results_bucket.grant_read_write(grantee)
        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid="ReadReconciliationMetrics",
                # The reconciler publishes its verdict as metrics and writes no
                # table, so reading the verdict means reading CloudWatch. Takes no
                # resource ARN.
                actions=["cloudwatch:GetMetricStatistics"],
                resources=["*"],
            )
        )

    def _create_conformed_query(self) -> athena.CfnNamedQuery:
        """The conformed cross-domain query, saved into this workgroup.

        A NamedQuery rather than a view because Athena forbids a view over the
        federated S3 Tables catalog — see the module docstring for the verified
        error. Versioned here, so the definition of "all cost facts, deduplicated"
        changes only by a reviewed deploy.
        """
        named_query = athena.CfnNamedQuery(
            self,
            "ConformedCostQuery",
            database=self.database_name,
            name=f"{self._props.resource_prefix}-{self._props.environment}-conformed-cost-facts",
            description=(
                "All domains' published cost facts, deduplicated on "
                "(fact_id, dimension). Read-only; materialises nothing."
            ),
            query_string=self.conformed_sql,
            work_group=self.workgroup.name,
        )
        # Explicit, because nothing else creates one. `work_group` is passed the
        # workgroup's NAME, which is a literal string this construct composed —
        # not a CloudFormation token — so CloudFormation sees no reference between
        # the two resources and is free to create the named query first. That
        # ordering fails the deploy with "WorkGroup is not found", and it fails
        # only sometimes, which is the worst kind of ordering bug to inherit.
        named_query.node.add_dependency(self.workgroup)
        return named_query

    @property
    def conformed_sql(self) -> str:
        """The canonical conformed query text."""
        return build_conformed_sql(
            catalog_id=self._props.catalog_id,
            publisher_databases=self._props.publisher_databases,
            table=ColdTier.COST_FACTS_TABLE,
        )

    def _read_statements(self, stack: cdk.Stack) -> list[iam.PolicyStatement]:
        """Every permission a cost READER needs, and nothing more.

        Built as a list so :attr:`reader_role` and any other principal granted via
        :meth:`grant_cost_read` get the identical set. There is deliberately no
        ``glue:*Table`` mutation, no ``s3:PutObject`` on a domain bucket, and no
        write to any publisher database — so a reader cannot alter a domain's data
        even if a query is malformed or a caller is malicious.
        """
        prefix = f"{self._props.resource_prefix}-{self._props.environment}"
        statements: list[iam.PolicyStatement] = []

        statements.append(
            iam.PolicyStatement(
                sid="RunConformedQueries",
                actions=[
                    "athena:StartQueryExecution",
                    "athena:GetQueryExecution",
                    "athena:GetQueryResults",
                    "athena:GetWorkGroup",
                    "athena:GetDataCatalog",
                ],
                resources=[
                    f"arn:aws:athena:{stack.region}:{stack.account}:workgroup/"
                    f"{prefix}-cost-analytics",
                    f"arn:aws:athena:{stack.region}:{stack.account}:datacatalog/{ColdTier.CATALOG}",
                ],
            )
        )

        # THE ARN SHAPE IS LOAD-BEARING, AND IT DIFFERS PER DATABASE.
        #
        # The conformed database is an ordinary Glue database in this account, so
        # it takes the plain ``database/{name}`` form. Every PUBLISHER namespace
        # lives under the federated S3 Tables catalog, whose Glue resource ARNs
        # embed the catalog path:
        #
        #   database/s3tablescatalog/{bucket}/{namespace}
        #   table/s3tablescatalog/{bucket}/{namespace}/{table}
        #
        # Granting the plain form for a federated namespace grants nothing, and
        # the failure is deeply misleading: Athena reports it as TABLE_NOT_FOUND
        # for a table that exists and that an administrator can query in the same
        # workgroup. The real message names ``glue:GetDatabase`` on the federated
        # ARN and only appears when the query runs AS this role. The same mistake
        # cost the archiver every one of its cold writes.
        conformed = self.database_name
        catalog_id = self._props.catalog_id
        readable = [
            f"arn:aws:glue:{stack.region}:{stack.account}:catalog",
            f"arn:aws:glue:{stack.region}:{stack.account}:database/{conformed}",
            f"arn:aws:glue:{stack.region}:{stack.account}:table/{conformed}/*",
        ]
        if catalog_id:
            readable += [
                f"arn:aws:glue:{stack.region}:{stack.account}:catalog/{ColdTier.CATALOG}",
                f"arn:aws:glue:{stack.region}:{stack.account}:catalog/{catalog_id}",
            ]
        for database in self._props.publisher_databases:
            qualified = f"{catalog_id}/{database}" if catalog_id else database
            readable += [
                f"arn:aws:glue:{stack.region}:{stack.account}:database/{qualified}",
                f"arn:aws:glue:{stack.region}:{stack.account}:table/{qualified}/*",
            ]

        statements.append(
            iam.PolicyStatement(
                sid="ReadPublishedNamespaces",
                actions=[
                    "glue:GetCatalog",
                    "glue:GetDatabase",
                    "glue:GetDatabases",
                    "glue:GetTable",
                    "glue:GetTables",
                    "glue:GetPartition",
                    "glue:GetPartitions",
                ],
                resources=readable,
            )
        )

        # Glue describes the table; s3tables serves the data. Both are needed to
        # read one Iceberg row, and neither implies the other. Deliberately
        # WITHOUT PutTableData or UpdateTableMetadataLocation, so this role cannot
        # commit a snapshot even if a query were malformed — the read-only
        # guarantee in the module docstring is enforced here, not just asserted.
        if self._props.table_bucket_arn:
            bucket_arn = self._props.table_bucket_arn
            statements.append(
                iam.PolicyStatement(
                    sid="ReadColdTierBucketMetadata",
                    actions=[
                        "s3tables:GetTableBucket",
                        "s3tables:ListNamespaces",
                        "s3tables:GetNamespace",
                        "s3tables:ListTables",
                    ],
                    resources=[bucket_arn],
                )
            )
            statements.append(
                iam.PolicyStatement(
                    sid="ReadPublishedTableData",
                    actions=[
                        "s3tables:GetTable",
                        "s3tables:GetTableData",
                        "s3tables:GetTableMetadataLocation",
                    ],
                    # Table ARNs carry a UUID rather than the namespace, so
                    # ``table/*`` is the only workable pattern; the namespace
                    # condition is what confines this to the publishers.
                    resources=[f"{bucket_arn}/table/*"],
                    conditions={
                        "StringEquals": {"s3tables:namespace": self._props.publisher_databases}
                    }
                    if self._props.publisher_databases
                    else None,
                )
            )

        # The billing API takes no resource ARN — there is one bill per account,
        # so it cannot be scoped further. Read-only, and the only AWS-account-wide
        # permission this role holds.
        statements.append(
            iam.PolicyStatement(
                sid="ReadTheBill",
                actions=["ce:GetCostAndUsage"],
                resources=["*"],
            )
        )

        return statements

    def _create_reader_role(self, stack: cdk.Stack, prefix: str) -> iam.Role:
        """The role the reconciler runs as: reads every publisher, writes nothing.

        Its only writable location is its own query-results bucket, whose contents
        are regenerable.
        """
        role = iam.Role(
            self,
            "ReaderRole",
            role_name=f"{prefix}-cost-analytics-reader",
            # The reconciler runs AS this role (PlatformConsoleServiceStack passes
            # it as execution_role), so the Lambda service principal is the whole
            # requirement. It previously also trusted iam.AccountRootPrincipal(),
            # which is not "the account" but a delegation to IAM: every principal
            # in the account holding sts:AssumeRole could assume it, and it reads
            # every domain's cost namespace and holds ce:GetCostAndUsage. If an
            # operator path is ever needed, trust that operator role's ARN
            # specifically rather than the account.
            assumed_by=iam.ServicePrincipal("lambda.amazonaws.com"),
            description=(
                "Reads every domain's published cost namespace. Writes nothing "
                "except its own Athena query results."
            ),
        )
        for statement in self._read_statements(stack):
            role.add_to_policy(statement)

        # Its own results bucket is the one writable location.
        self.results_bucket.grant_read_write(role)

        # A Lambda role this construct declares assumable by lambda.amazonaws.com
        # must be able to write its own logs, and this is not cosmetic: Powertools
        # publishes metrics as EMF, which is structured lines on STDOUT that
        # CloudWatch extracts metrics from. Without log permission the function
        # still runs and returns, but emits no logs AND no metrics — so every alarm
        # watching it sits in INSUFFICIENT_DATA, which for a staleness alarm means
        # firing forever and for a drift alarm means never firing at all. Observed
        # exactly that on a live invocation: an empty log group and an empty metric
        # namespace behind a function that had returned a correct payload.
        #
        # Note there is no cloudwatch:PutMetricData here, and none is needed —
        # EMF never calls the metrics API.
        role.add_managed_policy(
            iam.ManagedPolicy.from_aws_managed_policy_name(
                "service-role/AWSLambdaBasicExecutionRole"
            )
        )
        return role

    @property
    def workgroup_name(self) -> str:
        return self.workgroup.name

    @property
    def database_name(self) -> str:
        return f"{self._props.resource_prefix}_{self._props.environment}_cost_conformed"

    def reader_environment(self, *, databases: list[str], table: str) -> dict[str, str]:
        """Environment a reader Lambda needs to query the published cost tables.

        ``databases`` is a list rather than a single name so a reader sums the SAME
        publisher set the conformed saved query unions. Passing one name would let
        the reconciler and the conformed surface answer "what did we spend"
        differently the moment a second domain starts publishing.
        """
        return {
            "COST_CATALOG": self._props.catalog_id,
            "COST_DATABASES": ",".join(databases),
            "COST_TABLE": table,
            "COST_WORKGROUP": self.workgroup_name,
        }

    @property
    def publisher_databases(self) -> list[str]:
        """The publishers this construct reads — the single source for both surfaces."""
        return list(self._props.publisher_databases)
