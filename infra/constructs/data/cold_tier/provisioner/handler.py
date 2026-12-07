"""Cold-tier provisioner — owns the Iceberg table CloudFormation cannot own.


WHY THIS EXISTS
---------------
An Iceberg schema change on ``AWS::S3Tables::Table`` forces replacement, and
CloudFormation replaces create-before-delete, so the new table collides with the
old one ("A table with an identical name already exists in the namespace") and the
stack rolls back. Every cold-schema change then needed an operator to drop the
table by hand — on the table that, for cost facts, holds the only full copy of the
record.

Owning the table here means Create can ADOPT an existing table and Update can
evolve the schema additively in place.

WHAT THIS DELIBERATELY DOES NOT DO
----------------------------------
There is no Lake Formation code here any more. An earlier version registered this
role as a data lake administrator and granted each archiver explicit LF
permissions, on the theory that a federated catalog is LF-governed. It is not, as
configured: the catalog is created with ``IAM_ALLOWED_PRINCIPALS``, which leaves
authorization to IAM. The archiver's real problem was the SHAPE of its Glue
resource ARNs, and the LF machinery was an elaborate treatment of a symptom —
verified by running the archiver's exact MERGE as its own role with no LF grant
and no administrator in the account.

CONTRACT
--------
Invoked by the CDK ``Provider`` framework, so this returns a plain dict and lets
an exception mean FAILED. ``PhysicalResourceId`` is returned explicitly on every
path: if it ever changed between Create and Update, CloudFormation would issue a
Delete for the "replaced" resource and remove the thing we just configured.

Everything is idempotent. Custom resources are retried, and a retry that fails
because the first attempt succeeded is indistinguishable from a real failure.
"""

from __future__ import annotations

import logging
import re
import time
from typing import Any

import boto3
from botocore.exceptions import ClientError

logger = logging.getLogger()
logger.setLevel(logging.INFO)

_ATHENA_TERMINAL = frozenset({"SUCCEEDED", "FAILED", "CANCELLED"})

#: "It is already how you asked for it" is success, not failure, on Create; and
#: "it is already gone" is success on Delete.
_ALREADY_EXISTS = frozenset({"ConflictException", "AlreadyExistsException"})
_NOT_FOUND = frozenset(
    {"NotFoundException", "EntityNotFoundException", "ResourceNotFoundException"}
)


def _code(exc: ClientError) -> str:
    return exc.response.get("Error", {}).get("Code", "")


# ---------------------------------------------------------------------------
# S3 Tables: the Iceberg table
# ---------------------------------------------------------------------------


def _declared_columns(props: dict[str, Any]) -> list[dict[str, Any]]:
    """Columns as declared by the owning domain, normalised."""
    return [
        {
            "name": column["Name"],
            "type": column["Type"],
            "required": str(column.get("Required", "false")).lower() == "true",
        }
        for column in props["Columns"]
    ]


#: Glue identifiers allow ``[A-Za-z0-9_]`` only. Checked at the point a value
#: becomes SQL: every wrong form fails identically as an unattributed
#: "no viable alternative at input" parse error. Mirrors ``_GLUE_IDENTIFIER`` in
#: infra/constants/_services/cold_tier.py, which validates the same rule at synth.
_IDENTIFIER = re.compile(r"^[A-Za-z0-9_]+$")

#: A closed type vocabulary plus parameterised decimal, e.g. ``decimal(38,12)``.
_COLUMN_TYPE = re.compile(r"^[A-Za-z0-9_]+(\(\s*\d+\s*(,\s*\d+\s*)?\))?$")

#: Iceberg type names and the Hive/Athena names Glue reports for the same type.
#: The declared schema is in Iceberg names (``long``), while ``glue:GetTable``
#: reports the Athena spelling (``bigint``) for the identical column. Without this
#: the diff reads every integer column as a type CHANGE and the deploy refuses a
#: schema it just created.
_TYPE_ALIASES: tuple[frozenset[str], ...] = (
    frozenset({"long", "bigint"}),
    frozenset({"int", "integer"}),
    frozenset({"string", "varchar"}),
    frozenset({"float", "real"}),
    frozenset({"binary", "varbinary"}),
    frozenset({"timestamptz", "timestamp"}),
)


def _types_equal(declared: str, live: str) -> bool:
    """Whether two type spellings describe the same column type."""
    a, b = declared.strip().lower(), live.strip().lower()
    if a == b:
        return True
    return any(a in alias and b in alias for alias in _TYPE_ALIASES)


def _catalog_id(props: dict[str, Any]) -> str:
    """Federated catalog id for Glue, derived rather than passed in.

    ``{account}:{catalog}``, with the account taken from the table bucket ARN.
    Derived on purpose: it was originally a required resource property, and a
    CloudFormation ROLLBACK replays the PREVIOUS properties — so the moment the
    property set changed, rollbacks began failing with ``KeyError: 'CatalogId'``,
    which turned a recoverable failure into ``UPDATE_ROLLBACK_FAILED``. Deriving
    it means the handler can process any generation of properties.
    """
    if props.get("CatalogId"):
        return str(props["CatalogId"])
    account = props["TableBucketArn"].split(":")[4]
    return f"{account}:{props['Catalog']}"


def _live_columns(glue: Any, props: dict[str, Any]) -> dict[str, str]:
    """``{name: type}`` currently on the table, read from GLUE.

    Names are lowercased. Glue and Athena store column identifiers in lowercase,
    so a declared ``occurredAt`` comes back as ``occurredat``; comparing the two
    case-sensitively reported the declared column as an ADDITION and the identical
    live column as one that "would be dropped" — a breaking change, so
    ``_reconcile_schema`` would refuse the table permanently and for no reason.
    ``_types_equal`` already normalises case on the type side; this is the same
    normalisation on the name side.

    Glue, not ``s3tables:GetTable``. The S3 Tables API returns a
    ``metadataLocation`` pointer and no inline schema, so reading it there yields
    nothing — and an earlier version of this function then logged "table reports no
    Iceberg schema; leaving it alone" and silently skipped every schema change.
    The table stayed at its original columns and the archiver failed later with
    ``COLUMN_NOT_FOUND``, which is the silent no-op this whole resource exists to
    avoid.

    Glue is also the view Athena itself resolves against, so diffing against it
    compares like with like.
    """
    response = glue.get_table(
        CatalogId=_catalog_id(props),
        DatabaseName=props["Namespace"],
        Name=props["TableName"],
    )
    columns = (response.get("Table") or {}).get("StorageDescriptor", {}).get("Columns") or []
    return {str(column["Name"]).strip().lower(): column["Type"] for column in columns}


def _schema_diff(
    declared: list[dict[str, Any]], live: dict[str, str]
) -> tuple[list[dict[str, Any]], list[str]]:
    """``(columns to add, breaking changes)``.

    A breaking change is a removed column or a changed type. Both are refused
    rather than applied: recreating the table to satisfy them would delete the
    only full copy of the record, and for cost facts that is the money.

    Both sides are compared lowercased, because that is the only form Glue and
    Athena store — see :func:`_live_columns`.
    """
    live_by_name = {name.strip().lower(): type_ for name, type_ in live.items()}
    declared_by_name = {str(c["name"]).strip().lower(): c for c in declared}
    additions = [c for c in declared if str(c["name"]).strip().lower() not in live_by_name]
    breaking: list[str] = []
    for name, live_type in live_by_name.items():
        if name not in declared_by_name:
            breaking.append(f"column {name!r} would be dropped")
            continue
        declared_type = declared_by_name[name]["type"]
        if not _types_equal(declared_type, live_type):
            breaking.append(f"column {name!r} would change type {live_type} -> {declared_type}")
    return additions, breaking


def _run_athena(
    client: Any,
    *,
    sql: str,
    workgroup: str,
    catalog: str | None = None,
    database: str | None = None,
    timeout_s: float = 120.0,
) -> None:
    kwargs: dict[str, Any] = {"QueryString": sql, "WorkGroup": workgroup}
    if catalog and database:
        # DDL against a federated catalog MUST go through QueryExecutionContext.
        # A three-part name is a parse error, not a permission problem:
        # `ALTER TABLE "s3tablescatalog/{bucket}"."{ns}"."{tbl}"` fails with
        # "no viable alternative at input 'ALTER TABLE ...'".
        kwargs["QueryExecutionContext"] = {"Catalog": catalog, "Database": database}
    started = client.start_query_execution(**kwargs)
    execution_id = started["QueryExecutionId"]
    deadline = time.monotonic() + timeout_s
    while True:
        status = client.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"][
            "Status"
        ]
        state = status["State"]
        if state in _ATHENA_TERMINAL:
            if state != "SUCCEEDED":
                raise RuntimeError(
                    f"schema evolution query {execution_id} ended {state}: "
                    f"{status.get('StateChangeReason', 'no reason given')}"
                )
            return
        if time.monotonic() >= deadline:
            raise RuntimeError(f"schema evolution query {execution_id} still {state}")
        time.sleep(2)


def _add_columns(athena: Any, props: dict[str, Any], additions: list[dict[str, Any]]) -> None:
    """Evolve the schema additively through Athena DDL.

    The syntax is narrow and was established empirically, because every wrong form
    fails identically with "no viable alternative at input 'ALTER TABLE ...'" —
    a parse error, which reads nothing like the schema problem it actually is:

    * the table name must be UNQUOTED. ``ALTER TABLE "executions"`` is rejected.
    * the catalog and database come from ``QueryExecutionContext``. A two- or
      three-part name is rejected, quoted or not.
    * it is ``ADD COLUMNS (...)`` PLURAL with parentheses. ``ADD COLUMN x type``
      singular is rejected.

    Athena/Iceberg owns metadata correctness here; this only issues the DDL. Every
    existing row is preserved and reads back NULL for the new column.

    Every identifier is validated at the point it becomes SQL. Two reasons, and the
    first is the everyday one: an identifier carrying a hyphen, a space or a quote
    produces exactly the unattributed parse error described above, naming no
    offending value, so an operator cannot see which column is wrong. The second is
    that these properties arrive through a CloudFormation custom resource while this
    handler's role holds Iceberg write and Glue UpdateTable on the cold table —
    string-built DDL on that role should not accept arbitrary text even though every
    current caller passes repository constants.
    """
    for column in additions:
        name, type_name = str(column["name"]), str(column["type"])
        if not _IDENTIFIER.fullmatch(name):
            raise RuntimeError(
                f"column name {name!r} is not a legal Glue identifier "
                "([A-Za-z0-9_] only) and cannot be interpolated into DDL"
            )
        if not _COLUMN_TYPE.fullmatch(type_name):
            raise RuntimeError(
                f"column type {type_name!r} for {name!r} is not a recognised type "
                "spelling and cannot be interpolated into DDL"
            )
    table = str(props["TableName"])
    if not _IDENTIFIER.fullmatch(table):
        raise RuntimeError(
            f"table name {table!r} is not a legal Glue identifier "
            "([A-Za-z0-9_] only) and cannot be interpolated into DDL"
        )

    columns = ", ".join(f"{c['name']} {c['type']}" for c in additions)
    _run_athena(
        athena,
        sql=f"ALTER TABLE {table} ADD COLUMNS ({columns})",  # nosec B608 — validated above
        workgroup=props["Workgroup"],
        catalog=props["Catalog"],
        database=props["Namespace"],
    )
    logger.info("Added columns: %s", [c["name"] for c in additions])


def _create_table(client: Any, props: dict[str, Any]) -> None:
    """Create the Iceberg table, with its storage class.

    STORAGE CLASS IS SET HERE OR NEVER
    ----------------------------------
    ``storageClassConfiguration`` is **immutable after creation** — there is no
    ``PutTableStorageClass``. A table created ``STANDARD`` can only become
    Intelligent-Tiering by being recreated, so getting it right at create time is
    the whole game. Verified in ``<dev-account>``: both pre-existing cold tables
    are ``STANDARD``, and the only way to move them is to drop and recreate.

    It is passed here rather than on ``AWS::S3Tables::Table`` because this handler
    already owns creation through boto3, so it does not depend on the CFN L1
    exposing the property.

    NOTE: no partition spec. ``CreateTable`` accepts only ``schema``/``schemaV2``,
    and Athena's Iceberg DDL supports only ADD/DROP/CHANGE COLUMN — it has no
    partition evolution. Partitioning is therefore applied by the Spark writer
    (``ALTER TABLE ... ADD PARTITION FIELD``), which is the only engine in this
    design that can express it. See the implementation plan.
    """
    kwargs: dict[str, Any] = {
        "tableBucketARN": props["TableBucketArn"],
        "namespace": props["Namespace"],
        "name": props["TableName"],
        "format": "ICEBERG",
        "metadata": {
            "iceberg": {
                "schema": {
                    "fields": [
                        {"name": c["name"], "type": c["type"], "required": c["required"]}
                        for c in _declared_columns(props)
                    ]
                }
            }
        },
    }
    storage_class = props.get("StorageClass")
    if storage_class:
        kwargs["storageClassConfiguration"] = {"storageClass": storage_class}
    client.create_table(**kwargs)


def _apply_maintenance(client: Any, props: dict[str, Any]) -> None:
    """Set the compaction strategy, which is NOT what a new table defaults to.

    A fresh table gets ``strategy: auto`` at 512 MB, and ``auto`` resolves to
    ``binpack`` for a table with no sort order — verified on both pre-existing
    tables in ``<dev-account>``. Binpack packs files by size and ignores the
    columns queries actually filter on.

    Applied on every converge rather than only at create, because it is the one
    maintenance setting that is safe to change on a live table: it affects how the
    NEXT compaction rewrites files, not what the current ones contain.

    Deliberately does NOT touch snapshot management. S3 Tables fails snapshot
    management for the ENTIRE table if ``history.expire.max-snapshot-age-ms`` or
    ``history.expire.min-snapshots-to-keep`` are set as Iceberg table properties,
    or if any user tag or branch exists — so retention is expressed through the S3
    Tables API and never as a table property.
    """
    strategy = props.get("CompactionStrategy")
    if not strategy:
        return
    settings: dict[str, Any] = {"strategy": strategy}
    target_mb = props.get("CompactionTargetFileSizeMB")
    if target_mb:
        settings["targetFileSizeMB"] = int(target_mb)
    client.put_table_maintenance_configuration(
        tableBucketARN=props["TableBucketArn"],
        namespace=props["Namespace"],
        name=props["TableName"],
        type="icebergCompaction",
        value={"status": "enabled", "settings": {"icebergCompaction": settings}},
    )
    logger.info(
        "Set compaction on %s.%s to %s",
        props["Namespace"],
        props["TableName"],
        settings,
    )


def _ensure_table(s3tables: Any, athena: Any, glue: Any, props: dict[str, Any]) -> None:
    """Make the table match the declaration, whatever state it is in now.

    Create and Update run the SAME path, because the difference between them is
    CloudFormation's bookkeeping rather than anything about reality:

    * table absent → create it. This covers Create, and also an Update where the
      table was deleted out from under the stack (an earlier version raised
      ``EntityNotFoundException`` from the schema read and left the stack stuck).
    * table present → adopt it and reconcile the schema. This covers a re-run, a
      rolled-back deploy, and a genuine schema change.

    Converging rather than asserting is the whole reason this is a custom resource.
    """
    try:
        _create_table(s3tables, props)
        logger.info("Created %s.%s", props["Namespace"], props["TableName"])
        _apply_maintenance(s3tables, props)
        return
    except ClientError as exc:
        if _code(exc) not in _ALREADY_EXISTS:
            raise
    logger.info("Table %s.%s already exists; adopting it", props["Namespace"], props["TableName"])
    _verify_storage_class(s3tables, props)
    _apply_maintenance(s3tables, props)
    _reconcile_schema(glue, athena, props)


def _verify_storage_class(s3tables: Any, props: dict[str, Any]) -> None:
    """Refuse to adopt a table whose storage class is not the declared one.

    A table's storage class can only be set at CREATE — the API has
    ``put-table-bucket-storage-class`` for the bucket default but no
    ``put-table-storage-class``, so there is no way to change one in place. Verified
    against the live API rather than assumed.

    Which means that without this check, flipping the declared class on an
    already-deployed table deploys cleanly and changes NOTHING: the adopt path
    silently keeps whatever the table was created with, and the environment pays
    STANDARD prices indefinitely while the config claims Intelligent-Tiering. A
    configuration that is ignored is worse than one that is rejected, because nobody
    goes looking for it.

    Fails rather than warns because the remedy is an operator action — delete the table
    so the next deploy creates it correctly — and a warning in a Lambda log is not
    where that decision gets made. Safe to be strict here: these exports are
    reproducible from their source domains, which is why the migration story is
    "recreate" rather than "convert".
    """
    declared = props.get("StorageClass")
    if not declared:
        return
    try:
        live = (
            s3tables.get_table_storage_class(
                tableBucketARN=props["TableBucketArn"],
                namespace=props["Namespace"],
                name=props["TableName"],
            )
            .get("storageClassConfiguration", {})
            .get("storageClass")
        )
    except ClientError as exc:
        # Never block a deploy because the CHECK failed. An older API surface or a
        # missing permission is not evidence of a mismatch, and treating it as one
        # would wedge every stack that uses this construct.
        logger.warning(
            "Could not read the storage class of %s.%s (%s); skipping verification",
            props["Namespace"],
            props["TableName"],
            _code(exc),
        )
        return

    if live and live != declared:
        raise RuntimeError(
            f"Table {props['Namespace']}.{props['TableName']} exists with storage class "
            f"{live!r} but is declared as {declared!r}. A table's storage class cannot "
            "be changed in place — there is no PutTableStorageClass — so the table must "
            "be deleted and recreated. These exports are reproducible from their source "
            "domains, so deleting this table loses no durable record: delete it, then "
            "redeploy."
        )
    logger.info(
        "Storage class of %s.%s is %s, as declared",
        props["Namespace"],
        props["TableName"],
        live,
    )


def _handle_table(
    request_type: str, props: dict[str, Any], s3tables: Any, athena: Any, glue: Any
) -> dict[str, Any]:
    physical_id = (
        f"iceberg-table/{props['TableBucketArn']}/{props['Namespace']}/{props['TableName']}"
    )

    if request_type in ("Create", "Update"):
        _ensure_table(s3tables, athena, glue, props)
        return {"PhysicalResourceId": physical_id}

    # Delete. CloudFormation does not call this at all under a RETAIN deletion
    # policy, which is how a production cold table is protected.
    try:
        s3tables.delete_table(
            tableBucketARN=props["TableBucketArn"],
            namespace=props["Namespace"],
            name=props["TableName"],
        )
        logger.info("Deleted %s.%s", props["Namespace"], props["TableName"])
    except ClientError as exc:
        if _code(exc) in _NOT_FOUND:
            logger.info("Table %s.%s already gone", props["Namespace"], props["TableName"])
        else:
            raise
    return {"PhysicalResourceId": physical_id}


def _reconcile_schema(glue: Any, athena: Any, props: dict[str, Any]) -> None:
    """Bring the live schema up to the declared one, or refuse.

    An unreadable schema is a hard error, not a skip. Skipping leaves the table at
    whatever columns it happens to have and defers the failure to the archiver,
    which then reports ``COLUMN_NOT_FOUND`` at TTL-expiry time against the last
    remaining copy of the record.
    """
    live = _live_columns(glue, props)
    if not live:
        raise RuntimeError(
            "could not read the live schema for "
            f"{props['Namespace']}.{props['TableName']}; refusing to guess, because "
            "silently skipping the change would defer the failure to the archiver"
        )
    additions, breaking = _schema_diff(_declared_columns(props), live)
    if breaking:
        raise RuntimeError(
            "refusing a non-additive cold-tier schema change, because applying it "
            "would require recreating the table and the cold tier is the only full "
            f"copy of the record: {'; '.join(breaking)}"
        )
    if additions:
        _add_columns(athena, props, additions)
    else:
        logger.info("Schema already matches the declaration")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _handle_glue_catalog(request_type: str, props: dict[str, Any], glue: Any) -> dict[str, Any]:
    """Ensure the account's ``s3tablescatalog`` federated catalog exists.

    WHY THIS IS A CUSTOM RESOURCE AND NOT ``AWS::Glue::Catalog``
    -----------------------------------------------------------
    The catalog is an account-level SINGLETON, and the L1 fails the whole stack
    when it already exists — from a console "enable integration", from another
    Media Lake environment in the same account, or from a rolled-back deploy that
    left it behind. That made the flag default OFF, which in turn meant Athena
    could not read the cold tier at all in a fresh environment *and* the schema
    reconcile below could not run, because it evolves schema through Athena DDL.
    Verified in ``<dev-account>``: ``glue get-catalogs`` returned an empty list
    and every Athena query failed with ``CATALOG_NOT_FOUND``.

    Converging instead of asserting makes the resource safe to deploy everywhere:
    the first environment in an account creates the catalog, every other one
    adopts it.

    DELETE IS A DELIBERATE NO-OP
    ---------------------------
    The catalog is shared by every environment in the account. Deleting it when
    one environment is torn down would break the others' Athena access, so a
    Delete only forgets the resource. Reclaiming it is a deliberate account-level
    operation, not a side effect of removing a stack.
    """
    physical_id = f"glue-catalog/{props['CatalogName']}"

    if request_type == "Delete":
        logger.info(
            "Leaving Glue catalog %s in place: it is an account-level singleton "
            "shared by every environment",
            props["CatalogName"],
        )
        return {"PhysicalResourceId": physical_id}

    name = props["CatalogName"]
    try:
        glue.get_catalog(CatalogId=name)
        logger.info("Glue catalog %s already exists; adopting it", name)
        return {"PhysicalResourceId": physical_id}
    except ClientError as exc:
        if _code(exc) not in _NOT_FOUND:
            raise

    iam_allowed = [
        {
            "Permissions": ["ALL"],
            "Principal": {"DataLakePrincipalIdentifier": "IAM_ALLOWED_PRINCIPALS"},
        }
    ]
    try:
        glue.create_catalog(
            Name=name,
            CatalogInput={
                "Description": "Federates S3 Tables into the Glue catalog for Athena",
                "FederatedCatalog": {
                    "ConnectionName": "aws:s3tables",
                    "Identifier": props["FederatedIdentifier"],
                },
                # Both lists must be NON-EMPTY. A federated catalog is Lake
                # Formation-governed and LF is AND-ed with IAM, so empty defaults
                # do not "scope" access — they grant nothing, and Athena reports
                # "Table not found" for a table that plainly exists. Deferring to
                # IAM is what makes the per-namespace writer scoping the single
                # source of truth.
                "CreateDatabaseDefaultPermissions": iam_allowed,
                "CreateTableDefaultPermissions": iam_allowed,
                # NOTE: overwriteChildResourcePermissionsWithDefault is
                # deliberately NOT passed. Glue validates it before recognising
                # the catalog as an S3 Tables one and rejects it with
                # "can only be used with S3 Tables catalogs".
            },
        )
        logger.info("Created Glue catalog %s", name)
    except ClientError as exc:
        # Lost a race with a parallel deploy in the same account. Adopting is the
        # correct outcome, not a failure: the resource's contract is "the catalog
        # exists", and it now does.
        if _code(exc) not in _ALREADY_EXISTS:
            raise
        logger.info("Glue catalog %s was created concurrently; adopting it", name)

    return {"PhysicalResourceId": physical_id}


_HANDLERS = {"IcebergTable", "GlueCatalog"}


def handler(event: dict[str, Any], _context: Any = None) -> dict[str, Any]:
    """Route one custom-resource event to its action."""
    request_type = event["RequestType"]
    props = event["ResourceProperties"]
    action = props.get("Action")
    logger.info("%s %s", request_type, action)

    if action not in _HANDLERS:
        raise ValueError(f"unknown cold-tier provisioner action {action!r}")

    if action == "GlueCatalog":
        return _handle_glue_catalog(request_type, props, boto3.client("glue"))

    return _handle_table(
        request_type,
        props,
        boto3.client("s3tables"),
        boto3.client("athena"),
        boto3.client("glue"),
    )
