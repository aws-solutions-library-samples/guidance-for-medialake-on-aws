"""One domain's cold tier: its namespace, its Iceberg table, its Athena workgroup.

Instantiated INSIDE the owning domain's stack. The table bucket underneath is
shared (``ColdTierBucket`` in ``DataPlaneStack``, infra rule 7), but everything
with domain semantics is created and owned here, and the writer grant is scoped so
one domain's archiver cannot write, alter or drop another domain's table.

WHY THE SCHEMA IS NOT DECLARED IN THIS FILE
-------------------------------------------
It comes from the domain's own dependency-free ``cold_mappings`` module, the same
module its archiver Lambda imports. Declaring it twice would mean a drift between
the table CDK creates and the columns the archiver writes — and that drift is not
a deploy error, it is an Athena "column not found" hours later at TTL-expiry time,
against the last remaining copy of the record.

WHY THE WRITER GRANT IS NAMESPACE-SCOPED VIA A CONDITION
--------------------------------------------------------
S3 Tables table ARNs are ``bucket/{bucket}/table/{table-uuid}`` — the namespace is
NOT in the ARN path, so a resource ARN alone cannot express "only this domain's
tables". The ``s3tables:namespace`` condition key is how that is expressed, and
without it the only workable resource pattern is ``table/*``, which would grant
every domain write access to every other domain's cold data. The condition is
therefore load-bearing, not defensive.

WHY A WORKGROUP PER DOMAIN
--------------------------
The workgroup pins the query-result location, and each one points at its own prefix
of the shared ``reports`` bucket (``athena-cold/{domain}/{purpose}/``). A shared
workgroup would put one domain's query results under a prefix every other domain's
archiver can read. The isolation is the prefix grant, not a bucket: every grant here
is limited to the domain's own prefix, never the whole bucket. A workgroup per domain
also makes the Athena spend of each domain's tiering separately visible, which is the
point of the exercise.

PREREQUISITE THIS CONSTRUCT DOES NOT CREATE
-------------------------------------------
Athena can only reach S3 Tables once the account has the ``s3tablescatalog``
federated Glue catalog registered. That is an account-level singleton, so it is
created at most once — see ``ColdTierBucket``'s ``register_glue_catalog`` option —
and this construct deliberately does not attempt it, because a second attempt in
an account that already has it fails the whole deploy.
"""

from __future__ import annotations

from dataclasses import dataclass

import aws_cdk as cdk
from aws_cdk import CustomResource, RemovalPolicy
from aws_cdk import aws_athena as athena
from aws_cdk import aws_iam as iam
from aws_cdk import aws_s3tables as s3tables

from constants import ColdTier, Reports

from .._cdk import Construct
from .reports_bucket import grant_reports_prefix

#: Athena/Trino type -> Iceberg type. Total for the types the cold schemas use,
#: and deliberately NOT a permissive fallback: an unmapped type raises at synth
#: time, which is the only place the mistake is cheap to fix.
_ICEBERG_TYPES: dict[str, str] = {
    "varchar": "string",
    "string": "string",
    "boolean": "boolean",
    "int": "int",
    "integer": "int",
    "smallint": "int",
    "tinyint": "int",
    "bigint": "long",
    "real": "float",
    "double": "double",
    "varbinary": "binary",
    # Real temporal types, usable since the cold tier is written by Spark rather
    # than by Athena. See _UNBINDABLE_TYPES below for the history.
    "timestamp": "timestamp",
    "date": "date",
}

#: Refused by :func:`athena_type_to_iceberg` for an ATHENA-written table. Both are
#: perfectly good Iceberg types; neither can be written by a MERGE that binds
#: every value as ``CAST(? AS <type>)`` from a string parameter. Kept as a named
#: set rather than simply omitted from the table above so the error can say why,
#: instead of reading as "nobody has added this type yet".
_UNBINDABLE_TYPES = frozenset({"timestamp", "date"})

#: Engines that write a cold table, and whether they can bind a real temporal
#: type. This is a property of the WRITER, not of Iceberg or of S3 Tables — which
#: is why the guard below is parameterised rather than global.
_TEMPORAL_CAPABLE_WRITERS = frozenset({"spark"})

#: S3 Tables storage classes. Immutable per table once created.
_STORAGE_CLASSES = frozenset({"STANDARD", "INTELLIGENT_TIERING"})

#: S3 Tables compaction strategies.
_COMPACTION_STRATEGIES = frozenset({"auto", "binpack", "sort", "z-order"})

#: Strategies that need a sort order declared in the Iceberg table properties.
#: Selecting one without a sort order silently behaves like ``binpack``, so it is
#: refused rather than accepted-and-ignored.
_SORT_REQUIRING_STRATEGIES = frozenset({"sort", "z-order"})

#: Partition granularities the Spark writer knows how to express.
_PARTITION_GRANULARITIES = frozenset({"hour", "day", "month"})


def athena_type_to_iceberg(athena_type: str, *, writer: str = "athena") -> str:
    """Convert one Athena column type to its Iceberg equivalent.

    ``decimal(p,s)`` passes through unchanged — Iceberg spells it the same way,
    and it is the type every money column uses, so silently degrading it to
    ``double`` here would reintroduce binary-float rounding into the one place
    that must not have it.

    ``timestamp`` and ``date`` depend on ``writer``:

    * ``athena`` (the default, and what the cost-fact and execution exports use)
      REFUSES them. Those tables are written through ``AthenaIcebergColdStore``,
      which binds every value as ``CAST(? AS <type>)`` from a string parameter —
      and Trino's CAST from VARCHAR accepts only ``YYYY-MM-DD HH:MM:SS``,
      rejecting both the ``T`` separator and the ``+00:00`` offset that
      ``datetime.isoformat()`` produces. Such a column would deploy cleanly and
      then fail every archival MERGE at TTL-expiry time, on the last remaining
      copy of the record.
    * ``spark`` ALLOWS them. Spark writes native temporal types, so the binding
      problem does not arise. Athena can still read the column; it truncates to
      millisecond precision, which the invocation contract normalises for.

    Parameterising rather than lifting the restriction outright is deliberate: the
    guard is still correct for every existing table, and lifting it globally would
    let an Athena-written table declare a column that breaks its own writer.
    """
    normalised = athena_type.strip().lower()
    if normalised.startswith("decimal("):
        return normalised
    if normalised.startswith("varchar("):
        return "string"
    if normalised in _UNBINDABLE_TYPES and writer not in _TEMPORAL_CAPABLE_WRITERS:
        raise ValueError(
            f"Athena type {athena_type!r} cannot be written by the cold-tier MERGE, "
            "which binds values as CAST(? AS type) from a string: Trino's CAST from "
            "VARCHAR rejects the 'T' separator and the '+00:00' offset that "
            "datetime.isoformat() produces. Declare 'varchar' and store the ISO-8601 "
            f"string, or declare writer='spark' if this table is written by Spark "
            f"(got writer={writer!r})."
        )
    mapped = _ICEBERG_TYPES.get(normalised)
    if mapped is None:
        raise ValueError(
            f"no Iceberg equivalent declared for Athena type {athena_type!r}; "
            "add it to _ICEBERG_TYPES rather than guessing at deploy time"
        )
    return mapped


@dataclass
class ColdTierTableProps:
    """Properties for :class:`ColdTierTable`.

    Attributes:
        environment: Deployment environment.
        resource_prefix: Naming prefix.
        domain: Owning domain, e.g. ``agents``. Drives the namespace and the
            workgroup name, so it is the domain's identity in the cold tier.
        table_name: Iceberg table inside the namespace.
        column_types: ``{column: athena_type}`` from the domain's
            ``cold_mappings`` module. Never redeclared inline.
        key_columns: The natural key. Marked ``required`` in the Iceberg schema,
            because a NULL in a MERGE predicate matches nothing and would make
            every stream redelivery append instead of update.
        table_bucket_arn: The shared cold-tier table bucket.
        removal_policy: Applied to the namespace and table. For
            cost facts the table is the ONLY full copy of the record — see
            ``ColdTierBucket``.
    """

    environment: str
    resource_prefix: str
    domain: str
    table_name: str
    column_types: dict[str, str]
    key_columns: tuple[str, ...]
    table_bucket_arn: str
    #: Service token for the shared cold-tier provisioner, resolved from SSM. It
    #: owns the Iceberg table and the Lake Formation grant, neither of which
    #: CloudFormation can express — see.
    provisioner_service_token: str
    #: What kind of record this namespace holds. Part of the namespace name so a
    #: domain can tier cost facts and executions without the conformed cost union
    #: having to filter executions back out.
    purpose: str = "cost"
    #: Which engine writes this table. ``athena`` is the historical path
    #: (``AthenaIcebergColdStore``); ``spark`` is the batched Glue writer. It gates
    #: whether real temporal column types are allowed — see
    #: :func:`athena_type_to_iceberg`.
    writer: str = "athena"
    #: S3 Tables storage class. ``INTELLIGENT_TIERING`` moves files
    #: Frequent → Infrequent (30 days unaccessed) → Archive Instant Access (90
    #: days) at millisecond latency with no retrieval fees, and confines compaction
    #: cost to the Frequent tier.
    #:
    #: **Immutable after creation** — verified against the live API: there is
    #: ``PutTableBucketStorageClass`` for the bucket default but no
    #: ``PutTableStorageClass``. A table created STANDARD can only change by being
    #: recreated, so this is one of the few props where getting it wrong is expensive.
    #:
    #: Defaults to ``INTELLIGENT_TIERING`` rather than ``STANDARD`` because that is
    #: the access pattern of every table this construct creates: a cold export is
    #: written once and read rarely, which is exactly what auto-tiering is for, and no
    #: caller has a reason to prefer paying Frequent rates for data nobody reads.
    #: Defaulting to STANDARD meant each domain had to remember a prop, and two
    #: tables were created before anyone did.
    #:
    #: ``_verify_storage_class`` in the provisioner refuses to ADOPT a table whose
    #: live class differs from this, so a table created under the old default fails
    #: its next deploy with instructions rather than silently keeping STANDARD while
    #: the config claims otherwise.
    storage_class: str = "INTELLIGENT_TIERING"
    #: Compaction strategy. A new table defaults to ``auto``, which resolves to
    #: ``binpack`` when no sort order is declared — packing by file size and
    #: ignoring the columns queries filter on. ``sort`` and ``z-order`` additionally
    #: require a sort order, which only the Spark writer can declare.
    compaction_strategy: str | None = None
    #: Target compacted file size, 64–512 MB. S3 Tables defaults to 512.
    compaction_target_file_size_mb: int | None = None
    #: Partition granularity for the write path: ``hour`` | ``day`` | ``month``.
    #:
    #: Recorded here but NOT applied by this construct, because nothing it can call
    #: is able to: ``s3tables:CreateTable`` accepts only a schema, and Athena's
    #: Iceberg DDL has no partition evolution (only ADD/DROP/CHANGE COLUMN). The
    #: Spark writer applies it with ``ALTER TABLE ... ADD PARTITION FIELD``, which
    #: is the only engine in this design that can express it.
    partition_granularity: str | None = None
    removal_policy: RemovalPolicy = RemovalPolicy.DESTROY


class ColdTierTable(Construct):
    """A domain's Iceberg namespace + table + Athena workgroup for cold writes."""

    def __init__(self, scope: Construct, construct_id: str, *, props: ColdTierTableProps) -> None:
        super().__init__(scope, construct_id)
        missing = set(props.key_columns) - set(props.column_types)
        if missing:
            raise ValueError(
                f"key_columns not present in column_types: {sorted(missing)} — "
                "the MERGE predicate would reference a column the table does not have"
            )
        # Validated at SYNTH, which is the only place these are cheap to fix. A bad
        # storage class is the expensive one: it cannot be changed after the table
        # exists, so a typo that reached deploy would need the table recreated.
        if props.storage_class not in _STORAGE_CLASSES:
            raise ValueError(
                f"storage_class {props.storage_class!r} is not one of "
                f"{sorted(_STORAGE_CLASSES)}; it is IMMUTABLE after the table is "
                "created, so this cannot be corrected by a later deploy"
            )
        if props.compaction_strategy is not None:
            if props.compaction_strategy not in _COMPACTION_STRATEGIES:
                raise ValueError(
                    f"compaction_strategy {props.compaction_strategy!r} is not one of "
                    f"{sorted(_COMPACTION_STRATEGIES)}"
                )
            if props.compaction_strategy in _SORT_REQUIRING_STRATEGIES and props.writer != "spark":
                raise ValueError(
                    f"compaction_strategy {props.compaction_strategy!r} needs a sort order "
                    "declared in the Iceberg table properties, and only the Spark writer "
                    f"can declare one (got writer={props.writer!r})"
                )
        if props.compaction_target_file_size_mb is not None and not (
            64 <= props.compaction_target_file_size_mb <= 512
        ):
            raise ValueError(
                "compaction_target_file_size_mb must be between 64 and 512 "
                f"(got {props.compaction_target_file_size_mb})"
            )
        if (
            props.partition_granularity is not None
            and props.partition_granularity not in _PARTITION_GRANULARITIES
        ):
            raise ValueError(
                f"partition_granularity {props.partition_granularity!r} is not one of "
                f"{sorted(_PARTITION_GRANULARITIES)}"
            )
        self._props = props
        stack = cdk.Stack.of(self)
        self.namespace_name = ColdTier.namespace(
            props.resource_prefix, props.environment, props.domain, props.purpose
        )
        self.workgroup_name = ColdTier.workgroup(
            props.resource_prefix, props.environment, props.domain, props.purpose
        )
        self.catalog_id = ColdTier.catalog_id(props.resource_prefix, props.environment)
        self._table_bucket_name = ColdTier.table_bucket_name(
            props.resource_prefix, props.environment
        )

        self.namespace = s3tables.CfnNamespace(
            self,
            "Namespace",
            namespace=self.namespace_name,
            table_bucket_arn=props.table_bucket_arn,
        )
        self.namespace.apply_removal_policy(props.removal_policy)

        # Athena results go to this domain's prefix of the shared reports bucket,
        # resolved by name: DataPlaneStack owns the bucket and this stack deploys after it.
        self._results_bucket_name = Reports.bucket_name(
            props.resource_prefix, props.environment, stack.account, stack.region
        )
        self.results_prefix = Reports.athena_cold_domain_prefix(props.domain, props.purpose)
        self.workgroup = self._create_workgroup(props)

        # The Iceberg table is a CUSTOM RESOURCE, not AWS::S3Tables::Table.
        #
        # A schema change on the L1 forces replacement, and CloudFormation
        # replaces create-before-delete, so the new table collides with the old
        # one ("A table with an identical name already exists in the namespace")
        # and the stack rolls back. Every cold-schema change then needed an
        # operator to drop the table by hand — on the table that, for cost facts,
        # holds the only full copy of the record.
        #
        # Owning it here means Create adopts an existing table and Update evolves
        # the schema additively in place. See
        self.table = CustomResource(
            self,
            # Deliberately NOT "Table". This replaced an ``AWS::S3Tables::Table``
            # at that construct id, and CloudFormation refuses to change a
            # resource's TYPE on the same logical id ("Update of resource type is
            # not permitted"). A new id makes it a create-plus-delete instead.
            #
            # That is safe here because an S3 Tables table's physical id is a
            # UUID-bearing ARN rather than namespace+name, so the old resource's
            # delete targets the old table specifically and cannot reach the one
            # this resource creates. A resource whose physical id were the name
            # would need the L1 retained in a prior release before swapping.
            "IcebergTable",
            service_token=props.provisioner_service_token,
            resource_type="Custom::ColdTierIcebergTable",
            removal_policy=props.removal_policy,
            properties={
                "Action": "IcebergTable",
                "TableBucketArn": props.table_bucket_arn,
                "Namespace": self.namespace_name,
                "TableName": props.table_name,
                "Catalog": self.catalog_id,
                # Federated catalog id for the Glue read that resolves the LIVE
                # schema. Glue is the authoritative view — the S3 Tables API
                # returns only a metadata pointer.
                "CatalogId": f"{stack.account}:{self.catalog_id}",
                "Workgroup": self.workgroup_name,
                "Columns": [
                    {
                        "Name": column,
                        "Type": athena_type_to_iceberg(athena_type, writer=props.writer),
                        # The key columns are required; a NULL in a MERGE
                        # predicate matches nothing and would append on every
                        # redelivery.
                        "Required": "true" if column in props.key_columns else "false",
                    }
                    for column, athena_type in props.column_types.items()
                ],
                # Immutable after creation, so it is sent on every converge and
                # only ever consumed by the create branch.
                "StorageClass": props.storage_class,
                **(
                    {"CompactionStrategy": props.compaction_strategy}
                    if props.compaction_strategy
                    else {}
                ),
                **(
                    {"CompactionTargetFileSizeMB": str(props.compaction_target_file_size_mb)}
                    if props.compaction_target_file_size_mb
                    else {}
                ),
            },
        )
        self.table.node.add_dependency(self.namespace)
        self.table.node.add_dependency(self.workgroup)

    # ------------------------------------------------------------------
    # Resources
    # ------------------------------------------------------------------

    def _create_workgroup(self, props: ColdTierTableProps) -> athena.CfnWorkGroup:
        return athena.CfnWorkGroup(
            self,
            "WorkGroup",
            name=self.workgroup_name,
            description=(
                f"Cold-tier writes for the {props.domain} domain. Iceberg MERGE "
                f"into {self.namespace_name}.{props.table_name}."
            ),
            state="ENABLED",
            # Without this, deleting a workgroup that has accumulated query
            # executions fails and the whole stack destroy stalls. Every query
            # here is a machine-issued MERGE or ALTER, so there is no saved work
            # to preserve.
            recursive_delete_option=True,
            work_group_configuration=athena.CfnWorkGroup.WorkGroupConfigurationProperty(
                # Enforced so a caller cannot redirect results somewhere this
                # domain does not own.
                enforce_work_group_configuration=True,
                publish_cloud_watch_metrics_enabled=True,
                result_configuration=athena.CfnWorkGroup.ResultConfigurationProperty(
                    output_location=f"s3://{self._results_bucket_name}/{self.results_prefix}",
                    encryption_configuration=(
                        athena.CfnWorkGroup.EncryptionConfigurationProperty(
                            encryption_option="SSE_S3"
                        )
                    ),
                ),
            ),
        )

    # ------------------------------------------------------------------
    # Grants
    # ------------------------------------------------------------------

    @property
    def sid_suffix(self) -> str:
        """The namespace as an alphanumeric Sid suffix, e.g. ``Ml2DevAgentsCost``."""
        return "".join(part[:1].upper() + part[1:] for part in self.namespace_name.split("_"))

    def _grant_results_prefix(self, grantee: iam.IGrantable, suffix: str) -> None:
        """Athena's result location for this domain: its prefix only, never the bucket."""
        grant_reports_prefix(
            grantee,
            bucket_name=self._results_bucket_name,
            prefix=self.results_prefix,
            sid=f"ColdTierResults{suffix}",
        )

    def grant_writer(self, grantee: iam.IGrantable) -> None:
        """Let ``grantee`` MERGE into this domain's table and nothing else.

        Every resource here is scoped to this domain: its workgroup, its results
        prefix, its namespace. The ``s3tables:namespace`` condition is what makes
        the table statement domain-scoped at all — see the module docstring.

        No Lake Formation grant is needed. The federated catalog is created with
        ``IAM_ALLOWED_PRINCIPALS``, which leaves authorization to IAM — verified
        by running the archiver's exact MERGE as this role with no LF grant in
        place and no data lake administrator in the account.
        """
        stack = cdk.Stack.of(self)
        principal = grantee.grant_principal
        # One role may hold writer grants on two tables (the agents
        # deprovision subscriber), and IAM needs every Sid in a policy unique.
        suffix = self.sid_suffix

        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"RunColdTierMerge{suffix}",
                actions=[
                    "athena:StartQueryExecution",
                    "athena:GetQueryExecution",
                    "athena:GetQueryResults",
                    "athena:GetWorkGroup",
                    "athena:GetDataCatalog",
                ],
                resources=[
                    f"arn:aws:athena:{stack.region}:{stack.account}:workgroup/"
                    f"{self.workgroup_name}",
                    f"arn:aws:athena:{stack.region}:{stack.account}:datacatalog/{ColdTier.CATALOG}",
                ],
            )
        )

        # Glue catalog access for the federated S3 Tables catalog.
        #
        # THE ARN SHAPE IS THE WHOLE POINT. For a federated catalog the Glue
        # resource ARNs embed the catalog path:
        #
        #   database/s3tablescatalog/{bucket}/{namespace}
        #   table/s3tablescatalog/{bucket}/{namespace}/{table}
        #
        # not the plain ``database/{namespace}`` that a non-federated catalog
        # uses. Granting only the plain form was the actual cause of the archiver
        # failing every cold write, and it was invisible for a long time because
        # Athena reports the resulting authorization failure as
        # ``TABLE_NOT_FOUND`` — for a table that plainly exists and that an
        # administrator can query in the same workgroup. The real message
        # ("not authorized to perform: glue:GetDatabase on resource:
        # arn:aws:glue:...:database/s3tablescatalog/{bucket}/{namespace}") only
        # appears when the query is run AS the archiver's role.
        #
        # Read-only here: the table is created by the provisioner, never by the
        # archiver, so no Create/DeleteTable is granted and a bug in the worker
        # cannot reshape the schema of the money record.
        catalog_resources = [
            f"arn:aws:glue:{stack.region}:{stack.account}:catalog",
            f"arn:aws:glue:{stack.region}:{stack.account}:catalog/{ColdTier.CATALOG}",
            f"arn:aws:glue:{stack.region}:{stack.account}:catalog/{self.catalog_id}",
            f"arn:aws:glue:{stack.region}:{stack.account}:database/{self.catalog_id}/"
            f"{self.namespace_name}",
            f"arn:aws:glue:{stack.region}:{stack.account}:table/{self.catalog_id}/"
            f"{self.namespace_name}/*",
        ]
        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"ReadColdTierCatalog{suffix}",
                actions=[
                    "glue:GetCatalog",
                    "glue:GetDatabase",
                    "glue:GetDatabases",
                    "glue:GetTable",
                    "glue:GetTables",
                    "glue:GetPartition",
                    "glue:GetPartitions",
                ],
                resources=catalog_resources,
            )
        )
        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"CommitColdTierSnapshot{suffix}",
                # An Iceberg MERGE commits a new metadata pointer, which Glue
                # sees as UpdateTable. Separate statement because it is the one
                # WRITE the archiver needs, and it should be obvious.
                actions=["glue:UpdateTable"],
                # The SAME resource list, including the bare catalog and the
                # intermediate ``catalog/s3tablescatalog``. The federated write
                # path authorizes UpdateTable against a CHAIN of catalog
                # resources, not against the table alone — granting it only on
                # the table ARN fails with "not authorized ... on resource:
                # arn:aws:glue:...:catalog", and granting it on the bare catalog
                # alone then fails on ``catalog/s3tablescatalog``. Verified by
                # running the MERGE as this role with each variant.
                resources=catalog_resources,
            )
        )

        bucket_arn = (
            f"arn:aws:s3tables:{stack.region}:{stack.account}:bucket/{self._table_bucket_name}"
        )
        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"ReadColdTierBucketMetadata{suffix}",
                actions=[
                    "s3tables:GetTableBucket",
                    "s3tables:ListNamespaces",
                    "s3tables:GetNamespace",
                    "s3tables:ListTables",
                ],
                resources=[bucket_arn],
            )
        )
        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"MergeIntoOwnNamespaceOnly{suffix}",
                actions=[
                    "s3tables:GetTable",
                    "s3tables:GetTableData",
                    "s3tables:PutTableData",
                    "s3tables:GetTableMetadataLocation",
                    "s3tables:UpdateTableMetadataLocation",
                ],
                # table/* is the only workable resource pattern (table ARNs carry
                # a UUID, not the namespace), so the namespace condition is what
                # actually confines this to one domain.
                resources=[f"{bucket_arn}/table/*"],
                conditions={"StringEquals": {"s3tables:namespace": self.namespace_name}},
            )
        )

        self._grant_results_prefix(grantee, suffix)

    def grant_reader(self, grantee: iam.IGrantable) -> None:
        """Let ``grantee`` SELECT from this domain's table and nothing else.

        The read-only counterpart of :meth:`grant_writer`: the same domain-scoped
        workgroup, catalog and namespace condition, minus every write
        (``glue:UpdateTable``, ``s3tables:PutTableData``,
        ``s3tables:UpdateTableMetadataLocation``). The results prefix stays
        read/write because Athena writes the query result there, and the caller
        reads it back.
        """
        stack = cdk.Stack.of(self)
        principal = grantee.grant_principal
        suffix = self.sid_suffix

        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"RunColdTierSelect{suffix}",
                actions=[
                    "athena:StartQueryExecution",
                    "athena:GetQueryExecution",
                    "athena:GetQueryResults",
                    "athena:GetWorkGroup",
                    "athena:GetDataCatalog",
                ],
                resources=[
                    f"arn:aws:athena:{stack.region}:{stack.account}:workgroup/"
                    f"{self.workgroup_name}",
                    f"arn:aws:athena:{stack.region}:{stack.account}:datacatalog/{ColdTier.CATALOG}",
                ],
            )
        )
        # Federated-catalog ARN shape: see grant_writer for why it embeds the
        # catalog path.
        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"ReadColdTierCatalogOnly{suffix}",
                actions=[
                    "glue:GetCatalog",
                    "glue:GetDatabase",
                    "glue:GetDatabases",
                    "glue:GetTable",
                    "glue:GetTables",
                    "glue:GetPartition",
                    "glue:GetPartitions",
                ],
                resources=[
                    f"arn:aws:glue:{stack.region}:{stack.account}:catalog",
                    f"arn:aws:glue:{stack.region}:{stack.account}:catalog/{ColdTier.CATALOG}",
                    f"arn:aws:glue:{stack.region}:{stack.account}:catalog/{self.catalog_id}",
                    f"arn:aws:glue:{stack.region}:{stack.account}:database/{self.catalog_id}/"
                    f"{self.namespace_name}",
                    f"arn:aws:glue:{stack.region}:{stack.account}:table/{self.catalog_id}/"
                    f"{self.namespace_name}/*",
                ],
            )
        )
        bucket_arn = (
            f"arn:aws:s3tables:{stack.region}:{stack.account}:bucket/{self._table_bucket_name}"
        )
        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"ReadColdTierBucketMetadataOnly{suffix}",
                actions=[
                    "s3tables:GetTableBucket",
                    "s3tables:ListNamespaces",
                    "s3tables:GetNamespace",
                    "s3tables:ListTables",
                ],
                resources=[bucket_arn],
            )
        )
        principal.add_to_principal_policy(
            iam.PolicyStatement(
                sid=f"SelectFromOwnNamespaceOnly{suffix}",
                actions=[
                    "s3tables:GetTable",
                    "s3tables:GetTableData",
                    "s3tables:GetTableMetadataLocation",
                ],
                resources=[f"{bucket_arn}/table/*"],
                conditions={"StringEquals": {"s3tables:namespace": self.namespace_name}},
            )
        )
        self._grant_results_prefix(grantee, suffix)

    # ------------------------------------------------------------------
    # Environment
    # ------------------------------------------------------------------

    def writer_environment(self, *, prefix: str) -> dict[str, str]:
        """Environment variables an archiver Lambda needs to reach this table.

        ``prefix`` namespaces the variables (``COST_`` for cost facts, ``''`` for
        the pipelines executions archiver) so one Lambda could in principle write
        two cold tables without the names colliding.
        """
        return {
            f"{prefix}COLD_CATALOG": self.catalog_id,
            f"{prefix}COLD_NAMESPACE": self.namespace_name,
            f"{prefix}COLD_DATABASE": self.namespace_name,
            f"{prefix}COLD_TABLE": self._props.table_name,
            f"{prefix}COLD_WORKGROUP": self.workgroup_name,
        }
