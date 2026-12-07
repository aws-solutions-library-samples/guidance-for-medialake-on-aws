"""Cold-tier provisioner handler — the lifecycle branches that matter.

Both of the interesting ones exist because the real deploy hit them and nothing
else could: ``CreateTable`` on an existing table must ADOPT (otherwise every
rolled-back deploy needs a manual drop), and a non-additive schema change must
REFUSE (otherwise recreating the table silently deletes the only copy of the cost
history).
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from botocore.exceptions import ClientError

_HANDLER_PATH = (
    Path(__file__).resolve().parents[3]
    / "constructs"
    / "data"
    / "cold_tier"
    / "provisioner"
    / "handler.py"
)


def _load_handler():
    """Load by file path under a unique name.

    Never ``sys.path.insert`` a worker directory and ``import handler`` — that
    shadows other handlers in the same test session.
    """
    spec = importlib.util.spec_from_file_location("cold_tier_provisioner_handler", _HANDLER_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load_handler()


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Op")


class FakeS3Tables:
    def __init__(
        self,
        *,
        exists: bool = False,
        live_columns: dict[str, str] | None = None,
        live_storage_class: str | None = None,
        storage_class_error: str | None = None,
    ):
        self.created: list[dict] = []
        self.deleted: list[dict] = []
        self.maintenance: list[dict] = []
        self._exists = exists
        self._live = live_columns or {}
        # Defaults to the declared class so existing tests, which are not about
        # storage class, adopt without tripping the verification.
        self._live_storage_class = live_storage_class or "INTELLIGENT_TIERING"
        self._storage_class_error = storage_class_error

    def get_table_storage_class(self, **_kw):
        if self._storage_class_error:
            raise _client_error(self._storage_class_error)
        return {"storageClassConfiguration": {"storageClass": self._live_storage_class}}

    def create_table(self, **kwargs):
        if self._exists:
            raise _client_error("ConflictException")
        self.created.append(kwargs)

    def delete_table(self, **kwargs):
        if not self._exists and not self.created:
            raise _client_error("NotFoundException")
        self.deleted.append(kwargs)

    def put_table_maintenance_configuration(self, **kwargs):
        self.maintenance.append(kwargs)


class FakeGlue:
    """The live schema comes from GLUE, not from s3tables.

    ``s3tables:GetTable`` returns a ``metadataLocation`` pointer and no inline
    schema, so reading it there yields nothing — and the first version of the
    handler then logged "table reports no Iceberg schema" and silently skipped
    every schema change, deferring the failure to the archiver as
    ``COLUMN_NOT_FOUND``.
    """

    def __init__(self, live_columns: dict[str, str] | None = None):
        self._live = live_columns or {}

    def get_table(self, **_kw):
        return {
            "Table": {
                "StorageDescriptor": {
                    "Columns": [{"Name": n, "Type": t} for n, t in self._live.items()]
                }
            }
        }


class FakeAthena:
    def __init__(self):
        self.queries: list[str] = []
        self.contexts: list[dict] = []

    def start_query_execution(self, *, QueryString, WorkGroup, QueryExecutionContext=None):  # noqa: N803
        self.queries.append(QueryString)
        if QueryExecutionContext:
            self.contexts.append(QueryExecutionContext)
        return {"QueryExecutionId": "q-1"}

    def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
        return {"QueryExecution": {"Status": {"State": "SUCCEEDED"}}}


_TABLE_PROPS = {
    "Action": "IcebergTable",
    "TableBucketArn": "arn:aws:s3tables:us-east-1:123456789012:bucket/ml-dev-cold",
    "Namespace": "ml_dev_agents_cost",
    "TableName": "cost_facts",
    "Catalog": "s3tablescatalog/ml-dev-cold",
    "CatalogId": "123456789012:s3tablescatalog/ml-dev-cold",
    "Workgroup": "ml-dev-agents-cost-cold",
    "Columns": [
        {"Name": "tenant_id", "Type": "string", "Required": "true"},
        {"Name": "fact_id", "Type": "string", "Required": "true"},
        {"Name": "amount", "Type": "decimal(38,12)", "Required": "false"},
    ],
}

#: A live schema that already MATCHES the declaration above, derived from it rather
#: than restated, so a column added to the props does not silently turn an adopt test
#: into a schema-migration test.
_LIVE_MATCHING_SCHEMA = {column["Name"]: column["Type"] for column in _TABLE_PROPS["Columns"]}


class TestIcebergTable:
    def test_create_creates(self) -> None:
        s3tables, athena = FakeS3Tables(), FakeAthena()
        mod._handle_table("Create", dict(_TABLE_PROPS), s3tables, athena, FakeGlue())
        assert len(s3tables.created) == 1
        fields = s3tables.created[0]["metadata"]["iceberg"]["schema"]["fields"]
        assert {f["name"]: f["required"] for f in fields}["tenant_id"] is True
        assert {f["name"]: f["type"] for f in fields}["amount"] == "decimal(38,12)"

    def test_create_adopts_an_existing_table(self) -> None:
        """THE reason this is a custom resource. A rolled-back deploy, a re-run, or
        a CloudFormation replacement all leave the table behind, and failing here
        is what made every cold schema change need a manual drop."""
        live = {"tenant_id": "string", "fact_id": "string", "amount": "decimal(38,12)"}
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()
        mod._handle_table(
            "Create", dict(_TABLE_PROPS), s3tables, athena, FakeGlue(live)
        )  # must not raise
        assert s3tables.created == []
        assert athena.queries == []  # schema already matches

    def test_an_additive_change_is_applied_in_place(self) -> None:
        live = {"tenant_id": "string", "fact_id": "string"}
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()
        mod._handle_table("Update", dict(_TABLE_PROPS), s3tables, athena, FakeGlue(live))
        # ADD COLUMNS plural with parens, and the table name UNQUOTED. Every
        # other form is a parse error that reads nothing like a schema problem.
        assert len(athena.queries) == 1
        assert "ADD COLUMNS (" in athena.queries[0]
        assert "amount decimal(38,12)" in athena.queries[0]
        assert "ALTER TABLE cost_facts " in athena.queries[0]
        # Existing rows are preserved: no create, no delete.
        assert s3tables.created == [] and s3tables.deleted == []

    def test_a_dropped_column_is_refused(self) -> None:
        live = {
            "tenant_id": "string",
            "fact_id": "string",
            "amount": "decimal(38,12)",
            "legacy_col": "string",
        }
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()
        with pytest.raises(RuntimeError, match="would be dropped"):
            mod._handle_table("Update", dict(_TABLE_PROPS), s3tables, athena, FakeGlue(live))

    def test_a_changed_type_is_refused(self) -> None:
        """A type change on a money column is a data-migration decision. Silently
        recreating the table would delete the only copy of the cost history."""
        live = {"tenant_id": "string", "fact_id": "string", "amount": "double"}
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()
        with pytest.raises(RuntimeError, match="would change type"):
            mod._handle_table("Update", dict(_TABLE_PROPS), s3tables, athena, FakeGlue(live))

    def test_a_mixed_case_declared_column_matches_its_lowercase_live_column(self) -> None:
        """Glue and Athena store column identifiers in LOWERCASE.

        So a declared ``occurredAt`` comes back as ``occurredat``. Compared
        case-sensitively, the declared column read as an ADDITION and the identical
        live column as one that "would be dropped" — a breaking change, so the
        resource refused the table permanently and for no reason at all. Note the
        refusal would have been the confusing kind: both halves of the message name
        the same column.

        ``_types_equal`` already normalised case on the type side; this is the same
        normalisation on the name side. No current mapping uses a mixed-case name,
        which is why nothing was failing.
        """
        props = dict(_TABLE_PROPS)
        props["Columns"] = [
            {"Name": "tenant_id", "Type": "string", "Required": "true"},
            {"Name": "occurredAt", "Type": "string", "Required": "false"},
        ]
        live = {"tenant_id": "string", "occurredat": "string"}
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()

        mod._handle_table("Update", props, s3tables, athena, FakeGlue(live))  # must not raise

        assert athena.queries == []  # nothing to add: the schemas already match
        assert s3tables.created == [] and s3tables.deleted == []

    def test_a_genuinely_missing_column_is_still_an_addition(self) -> None:
        # The normalisation must not make every comparison succeed.
        props = dict(_TABLE_PROPS)
        props["Columns"] = [
            {"Name": "tenant_id", "Type": "string", "Required": "true"},
            {"Name": "occurredAt", "Type": "string", "Required": "false"},
        ]
        live = {"tenant_id": "string"}
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()

        mod._handle_table("Update", props, s3tables, athena, FakeGlue(live))

        assert len(athena.queries) == 1
        assert "occurredAt string" in athena.queries[0]

    def test_an_unreadable_schema_is_a_hard_error(self) -> None:
        """REGRESSION. The first version read the live schema from
        ``s3tables:GetTable``, which returns a metadataLocation pointer and no
        inline schema — so it always saw nothing, logged "table reports no Iceberg
        schema; leaving it alone", and skipped every change. The table stayed at its
        original columns and the archiver failed much later with
        ``COLUMN_NOT_FOUND``, at TTL-expiry time, against the last remaining copy of
        the record.

        Skipping is never the right answer here. Fail the deploy instead.
        """
        s3tables, athena = FakeS3Tables(exists=True), FakeAthena()
        with pytest.raises(RuntimeError, match="could not read the live schema"):
            mod._handle_table("Update", dict(_TABLE_PROPS), s3tables, athena, FakeGlue({}))

    def test_the_catalog_id_is_derived_when_absent(self) -> None:
        """REGRESSION. CatalogId was a required property, and a CloudFormation
        ROLLBACK replays the PREVIOUS properties — so the moment the property set
        changed, rollbacks failed with KeyError: 'CatalogId' and a recoverable
        failure became UPDATE_ROLLBACK_FAILED.
        """
        props = {k: v for k, v in _TABLE_PROPS.items() if k != "CatalogId"}
        live = {"tenant_id": "string", "fact_id": "string"}
        athena = FakeAthena()
        mod._handle_table("Update", props, FakeS3Tables(exists=True), athena, FakeGlue(live))
        assert athena.queries  # got far enough to issue the DDL

    def test_the_live_schema_is_read_from_glue(self) -> None:
        """Glue is the view Athena resolves against, so the diff compares like with
        like."""
        live = {"tenant_id": "string", "fact_id": "string"}
        athena = FakeAthena()
        mod._handle_table(
            "Update",
            dict(_TABLE_PROPS),
            FakeS3Tables(exists=True),
            athena,
            FakeGlue(live),
        )
        assert "ADD COLUMNS (" in athena.queries[0]

    def test_glue_type_spellings_are_not_read_as_changes(self) -> None:
        """REGRESSION. The declared schema is in Iceberg names (``long``) while
        ``glue:GetTable`` reports the Athena spelling (``bigint``) for the identical
        column. Comparing them literally made the deploy refuse a schema it had
        just created: "column 'input_tokens' would change type bigint -> long".
        """
        props = dict(_TABLE_PROPS)
        props["Columns"] = [
            {"Name": "tenant_id", "Type": "string", "Required": "true"},
            {"Name": "fact_id", "Type": "string", "Required": "true"},
            {"Name": "input_tokens", "Type": "long", "Required": "false"},
        ]
        live = {"tenant_id": "string", "fact_id": "string", "input_tokens": "bigint"}
        athena = FakeAthena()
        mod._handle_table("Update", props, FakeS3Tables(exists=True), athena, FakeGlue(live))
        assert athena.queries == []  # nothing to change

    def test_ddl_targets_the_catalog_through_the_query_context(self) -> None:
        """DDL cannot use a three-part nested-catalog name — it is a PARSE error,
        not a permission problem ("no viable alternative at input 'ALTER TABLE
        \\"s3tablescatalog/...\\"'"). The catalog and database go through
        QueryExecutionContext and the table is named bare.
        """
        live = {"tenant_id": "string", "fact_id": "string"}
        athena = FakeAthena()
        mod._handle_table(
            "Update", dict(_TABLE_PROPS), FakeS3Tables(exists=True), athena, FakeGlue(live)
        )
        assert athena.contexts == [
            {"Catalog": "s3tablescatalog/ml-dev-cold", "Database": "ml_dev_agents_cost"}
        ]
        assert "s3tablescatalog/ml-dev-cold" not in athena.queries[0]

    def test_update_creates_a_table_that_was_deleted_underneath(self) -> None:
        """REGRESSION. Update assumed the table existed and read its schema, so a
        table deleted out from under the stack made Update fail with
        ``EntityNotFoundException`` — and the stack could not roll forward or back.
        Create and Update now run the same convergence path.
        """
        s3tables, athena = FakeS3Tables(exists=False), FakeAthena()
        mod._handle_table("Update", dict(_TABLE_PROPS), s3tables, athena, FakeGlue())
        assert len(s3tables.created) == 1

    def test_delete_deletes(self) -> None:
        s3tables, athena = FakeS3Tables(exists=True), FakeAthena()
        mod._handle_table("Delete", dict(_TABLE_PROPS), s3tables, athena, FakeGlue())
        assert len(s3tables.deleted) == 1

    def test_deleting_something_already_gone_is_not_an_error(self) -> None:
        s3tables, athena = FakeS3Tables(exists=False), FakeAthena()
        mod._handle_table(
            "Delete", dict(_TABLE_PROPS), s3tables, athena, FakeGlue()
        )  # must not raise

    def test_physical_id_is_stable_across_create_and_update(self) -> None:
        """If it changed, CloudFormation would issue a Delete for the 'replaced'
        resource and remove the table we just configured."""
        live = {"tenant_id": "string", "fact_id": "string", "amount": "decimal(38,12)"}
        created = mod._handle_table(
            "Create", dict(_TABLE_PROPS), FakeS3Tables(), FakeAthena(), FakeGlue()
        )["PhysicalResourceId"]
        updated = mod._handle_table(
            "Update",
            dict(_TABLE_PROPS),
            FakeS3Tables(exists=True, live_columns=live),
            FakeAthena(),
            FakeGlue(live),
        )["PhysicalResourceId"]
        assert created == updated


_CATALOG_PROPS = {
    "Action": "GlueCatalog",
    "CatalogName": "s3tablescatalog",
    "FederatedIdentifier": "arn:aws:s3tables:us-east-1:123456789012:bucket/*",
}


class FakeCatalogGlue:
    """Glue, from the catalog action's point of view."""

    def __init__(self, *, exists: bool = False, create_raises: str = ""):
        self.created: list[dict] = []
        self.got: list[str] = []
        self._exists = exists
        self._create_raises = create_raises

    def get_catalog(self, *, CatalogId):  # noqa: N803
        self.got.append(CatalogId)
        if not self._exists:
            raise _client_error("EntityNotFoundException")
        return {"Catalog": {"Name": CatalogId}}

    def create_catalog(self, **kwargs):
        if self._create_raises:
            raise _client_error(self._create_raises)
        self.created.append(kwargs)


class TestGlueCatalog:
    """The account-level singleton, which must converge rather than assert.

    ``AWS::Glue::Catalog`` failed the whole stack when the catalog already
    existed, which is why the flag defaulted OFF — and with it off, verified in
    ``<dev-account>``, Athena could not read the cold tier at all
    (``CATALOG_NOT_FOUND``) and the schema reconcile above could not run either,
    since it evolves schema through Athena DDL.
    """

    def test_it_creates_the_catalog_when_absent(self) -> None:
        glue = FakeCatalogGlue(exists=False)
        result = mod._handle_glue_catalog("Create", _CATALOG_PROPS, glue)
        assert len(glue.created) == 1
        assert glue.created[0]["Name"] == "s3tablescatalog"
        assert result["PhysicalResourceId"] == "glue-catalog/s3tablescatalog"

    def test_it_adopts_an_existing_catalog(self) -> None:
        """The case that made the L1 unusable: another environment in the same
        account, a console "enable integration", or a rolled-back deploy."""
        glue = FakeCatalogGlue(exists=True)
        mod._handle_glue_catalog("Create", _CATALOG_PROPS, glue)
        assert glue.created == []

    def test_it_federates_s3tables_through_the_right_connection(self) -> None:
        glue = FakeCatalogGlue(exists=False)
        mod._handle_glue_catalog("Create", _CATALOG_PROPS, glue)
        federated = glue.created[0]["CatalogInput"]["FederatedCatalog"]
        assert federated["ConnectionName"] == "aws:s3tables"
        assert federated["Identifier"] == _CATALOG_PROPS["FederatedIdentifier"]

    def test_default_permissions_defer_to_iam_rather_than_granting_nothing(self) -> None:
        """REGRESSION. Both lists were once EMPTY, on the theory that an
        IAM-allow-all default would undo the per-namespace IAM scoping.

        Empty lists do not scope access — they grant nothing, and a
        Lake-Formation-governed catalog AND-s LF with IAM. Athena reported
        "Table executions not found in database ..." for a table that plainly
        existed, and only a real query against the deployed stack surfaced it.
        """
        glue = FakeCatalogGlue(exists=False)
        mod._handle_glue_catalog("Create", _CATALOG_PROPS, glue)
        catalog_input = glue.created[0]["CatalogInput"]
        for key in ("CreateDatabaseDefaultPermissions", "CreateTableDefaultPermissions"):
            grants = catalog_input[key]
            assert grants, f"{key} is empty, which grants nothing at all"
            assert grants[0]["Principal"]["DataLakePrincipalIdentifier"] == "IAM_ALLOWED_PRINCIPALS"
            assert grants[0]["Permissions"] == ["ALL"]

    def test_the_overwrite_flag_is_never_sent(self) -> None:
        """Glue validates it before recognising the catalog as an S3 Tables one
        and rejects it with "can only be used with S3 Tables catalogs", which
        failed the whole deploy."""
        glue = FakeCatalogGlue(exists=False)
        mod._handle_glue_catalog("Create", _CATALOG_PROPS, glue)
        catalog_input = glue.created[0]["CatalogInput"]
        assert not any("verwriteChild" in key for key in catalog_input)

    def test_a_lost_race_is_adopted_not_failed(self) -> None:
        """Two environments in one account can deploy at the same time. The
        resource's contract is "the catalog exists", and after the race it does."""
        glue = FakeCatalogGlue(exists=False, create_raises="AlreadyExistsException")
        result = mod._handle_glue_catalog("Create", _CATALOG_PROPS, glue)
        assert result["PhysicalResourceId"] == "glue-catalog/s3tablescatalog"

    def test_an_unexpected_create_error_still_raises(self) -> None:
        glue = FakeCatalogGlue(exists=False, create_raises="AccessDeniedException")
        with pytest.raises(ClientError):
            mod._handle_glue_catalog("Create", _CATALOG_PROPS, glue)

    def test_delete_leaves_the_shared_catalog_alone(self) -> None:
        """Deleting it when one environment is torn down would break every other
        environment's Athena access."""
        glue = FakeCatalogGlue(exists=True)
        result = mod._handle_glue_catalog("Delete", _CATALOG_PROPS, glue)
        assert glue.created == []
        assert glue.got == []  # not even read: there is nothing to decide
        assert result["PhysicalResourceId"] == "glue-catalog/s3tablescatalog"

    def test_update_converges_like_create(self) -> None:
        glue = FakeCatalogGlue(exists=False)
        mod._handle_glue_catalog("Update", _CATALOG_PROPS, glue)
        assert len(glue.created) == 1

    def test_the_action_is_routed(self) -> None:
        assert "GlueCatalog" in mod._HANDLERS


class TestStorageClassAndMaintenance:
    """Both settings exist because a fresh table does NOT default to them.

    Verified in ``<dev-account>``: the bucket default and both pre-existing cold
    tables are ``STANDARD``, and compaction is ``auto`` at 512 MB with no sort
    order — which for an unsorted table means ``binpack``.
    """

    def test_storage_class_reaches_create_table(self) -> None:
        s3t = FakeS3Tables()
        props = {**_TABLE_PROPS, "StorageClass": "INTELLIGENT_TIERING"}
        mod._handle_table("Create", props, s3t, FakeAthena(), FakeGlue())
        assert s3t.created[0]["storageClassConfiguration"] == {
            "storageClass": "INTELLIGENT_TIERING"
        }

    def test_storage_class_is_omitted_when_unset(self) -> None:
        """Absent means "let the bucket default apply", not "send an empty value"."""
        s3t = FakeS3Tables()
        mod._handle_table("Create", _TABLE_PROPS, s3t, FakeAthena(), FakeGlue())
        assert "storageClassConfiguration" not in s3t.created[0]

    def test_compaction_strategy_is_applied_on_create(self) -> None:
        s3t = FakeS3Tables()
        props = {**_TABLE_PROPS, "CompactionStrategy": "sort"}
        mod._handle_table("Create", props, s3t, FakeAthena(), FakeGlue())
        assert s3t.maintenance
        value = s3t.maintenance[0]["value"]
        assert value["status"] == "enabled"
        assert value["settings"]["icebergCompaction"]["strategy"] == "sort"

    def test_compaction_strategy_is_applied_when_adopting(self) -> None:
        """It is the one maintenance setting safe to change on a live table: it
        affects how the NEXT compaction rewrites files, not the current ones."""
        s3t = FakeS3Tables(exists=True, live_columns={"tenant_id": "string"})
        props = {**_TABLE_PROPS, "CompactionStrategy": "sort"}
        mod._handle_table("Update", props, s3t, FakeAthena(), FakeGlue({"tenant_id": "string"}))
        assert s3t.maintenance

    def test_target_file_size_is_passed_when_set(self) -> None:
        s3t = FakeS3Tables()
        props = {
            **_TABLE_PROPS,
            "CompactionStrategy": "binpack",
            "CompactionTargetFileSizeMB": "256",
        }
        mod._handle_table("Create", props, s3t, FakeAthena(), FakeGlue())
        settings = s3t.maintenance[0]["value"]["settings"]["icebergCompaction"]
        assert settings["targetFileSizeMB"] == 256

    def test_no_maintenance_call_without_a_strategy(self) -> None:
        s3t = FakeS3Tables()
        mod._handle_table("Create", _TABLE_PROPS, s3t, FakeAthena(), FakeGlue())
        assert s3t.maintenance == []

    def test_snapshot_management_is_never_touched(self) -> None:
        """S3 Tables fails snapshot management for the ENTIRE table if
        history.expire.* is set as an Iceberg property or a user tag/branch
        exists, so retention is expressed through the S3 Tables API and this
        handler stays out of it."""
        s3t = FakeS3Tables()
        props = {**_TABLE_PROPS, "CompactionStrategy": "sort"}
        mod._handle_table("Create", props, s3t, FakeAthena(), FakeGlue())
        assert all(m["type"] == "icebergCompaction" for m in s3t.maintenance)


class TestRouting:
    def test_an_unknown_action_fails_loudly(self) -> None:
        with pytest.raises(ValueError, match="unknown cold-tier provisioner action"):
            mod.handler({"RequestType": "Create", "ResourceProperties": {"Action": "nope"}})

    def test_a_failed_schema_query_raises(self) -> None:
        """A silent failure here would leave the table without the column the
        archiver is about to write."""

        class Failing(FakeAthena):
            def get_query_execution(self, *, QueryExecutionId):  # noqa: N803
                return {
                    "QueryExecution": {"Status": {"State": "FAILED", "StateChangeReason": "boom"}}
                }

        live = {"tenant_id": "string", "fact_id": "string"}
        with pytest.raises(RuntimeError, match="boom"):
            mod._handle_table(
                "Update",
                dict(_TABLE_PROPS),
                FakeS3Tables(exists=True, live_columns=live),
                Failing(),
                FakeGlue(live),
            )


class TestDdlIdentifiersAreValidated:
    """``_add_columns`` interpolates the table name and every column name/type into
    an ALTER TABLE string, and this handler's role holds Iceberg write plus Glue
    UpdateTable on the cold table.

    The everyday payoff is the error message: an identifier with a hyphen or a
    space otherwise produces Athena's "no viable alternative at input
    'ALTER TABLE ...'", which names no offending value, so an operator cannot tell
    which column is wrong.
    """

    @staticmethod
    def _props_with(columns: list[dict], table: str = "cost_facts") -> dict:
        props = dict(_TABLE_PROPS)
        props["TableName"] = table
        props["Columns"] = columns
        return props

    def test_a_hyphenated_column_name_is_refused_by_name(self) -> None:
        live = {"tenant_id": "string"}
        props = self._props_with(
            [
                {"Name": "tenant_id", "Type": "string", "Required": "true"},
                {"Name": "cost-amount", "Type": "string", "Required": "false"},
            ]
        )
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()
        with pytest.raises(RuntimeError, match="cost-amount"):
            mod._handle_table("Update", props, s3tables, athena, FakeGlue(live))
        assert athena.queries == []  # refused BEFORE any DDL was issued

    def test_a_bogus_column_type_is_refused(self) -> None:
        live = {"tenant_id": "string"}
        props = self._props_with(
            [
                {"Name": "tenant_id", "Type": "string", "Required": "true"},
                {"Name": "amount", "Type": "string); DROP TABLE x --", "Required": "false"},
            ]
        )
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()
        with pytest.raises(RuntimeError, match="not a recognised type"):
            mod._handle_table("Update", props, s3tables, athena, FakeGlue(live))
        assert athena.queries == []

    def test_a_hyphenated_table_name_is_refused(self) -> None:
        live = {"tenant_id": "string"}
        props = self._props_with(
            [
                {"Name": "tenant_id", "Type": "string", "Required": "true"},
                {"Name": "amount", "Type": "string", "Required": "false"},
            ],
            table="cost-facts",
        )
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()
        with pytest.raises(RuntimeError, match="cost-facts"):
            mod._handle_table("Update", props, s3tables, athena, FakeGlue(live))

    def test_a_parameterised_decimal_is_still_accepted(self) -> None:
        # decimal(38,12) is the type every money column uses, so the type check
        # must not be so strict that it rejects the platform's own schema.
        live = {"tenant_id": "string"}
        props = self._props_with(
            [
                {"Name": "tenant_id", "Type": "string", "Required": "true"},
                {"Name": "amount", "Type": "decimal(38,12)", "Required": "false"},
            ]
        )
        s3tables, athena = FakeS3Tables(exists=True, live_columns=live), FakeAthena()
        mod._handle_table("Update", props, s3tables, athena, FakeGlue(live))
        assert "amount decimal(38,12)" in athena.queries[0]


class TestAdoptingATableVerifiesItsStorageClass:
    """The check that makes the storage-class setting real.

    A table's storage class can only be set at CREATE — verified against the live API:
    there is ``PutTableBucketStorageClass`` for the bucket default but no
    ``PutTableStorageClass``. So without this, changing the declared class on an
    already-deployed table deploys CLEANLY and changes nothing: the adopt path keeps
    whatever the table was created with, and the environment pays STANDARD prices
    indefinitely while the config claims Intelligent-Tiering.

    An ignored configuration is worse than a rejected one, because nobody goes looking
    for it.
    """

    def test_a_mismatch_refuses_to_adopt(self) -> None:
        s3t = FakeS3Tables(exists=True, live_storage_class="STANDARD")
        props = {**_TABLE_PROPS, "StorageClass": "INTELLIGENT_TIERING"}
        with pytest.raises(RuntimeError, match="storage class"):
            mod._handle_table("Update", props, s3t, FakeAthena(), FakeGlue())

    def test_the_error_says_what_to_do_about_it(self) -> None:
        """The remedy is an operator action — delete the table so the next deploy
        creates it correctly — so the message has to name it. A warning in a Lambda log
        is not where that decision gets made."""
        s3t = FakeS3Tables(exists=True, live_storage_class="STANDARD")
        props = {**_TABLE_PROPS, "StorageClass": "INTELLIGENT_TIERING"}
        with pytest.raises(RuntimeError) as excinfo:
            mod._handle_table("Update", props, s3t, FakeAthena(), FakeGlue())
        message = str(excinfo.value)
        assert "deleted and recreated" in message
        assert "STANDARD" in message and "INTELLIGENT_TIERING" in message

    def test_a_match_adopts_normally(self) -> None:
        live = _LIVE_MATCHING_SCHEMA
        s3t = FakeS3Tables(exists=True, live_columns=live, live_storage_class="INTELLIGENT_TIERING")
        props = {**_TABLE_PROPS, "StorageClass": "INTELLIGENT_TIERING"}
        mod._handle_table("Update", props, s3t, FakeAthena(), FakeGlue(live))
        # Adopted, not recreated — and it did not raise.
        assert s3t.created == []

    def test_no_declared_class_means_no_opinion(self) -> None:
        """Absent means "let the bucket default apply", so there is nothing to verify
        and an adopt must not fail on it."""
        live = _LIVE_MATCHING_SCHEMA
        s3t = FakeS3Tables(exists=True, live_columns=live, live_storage_class="STANDARD")
        mod._handle_table("Update", dict(_TABLE_PROPS), s3t, FakeAthena(), FakeGlue(live))
        assert s3t.created == []

    def test_a_failed_check_does_not_block_the_deploy(self) -> None:
        """An older API surface or a missing permission is not evidence of a mismatch,
        and treating it as one would wedge every stack using this construct."""
        live = _LIVE_MATCHING_SCHEMA
        s3t = FakeS3Tables(
            exists=True,
            live_columns=live,
            live_storage_class="STANDARD",
            storage_class_error="AccessDeniedException",
        )
        props = {**_TABLE_PROPS, "StorageClass": "INTELLIGENT_TIERING"}
        mod._handle_table("Update", props, s3t, FakeAthena(), FakeGlue(live))
        assert s3t.created == []

    def test_a_fresh_create_is_not_verified(self) -> None:
        """Nothing to compare against, and the create call carries the class itself."""
        s3t = FakeS3Tables(live_storage_class="STANDARD")
        props = {**_TABLE_PROPS, "StorageClass": "INTELLIGENT_TIERING"}
        mod._handle_table("Create", props, s3t, FakeAthena(), FakeGlue())
        assert s3t.created[0]["storageClassConfiguration"]["storageClass"] == (
            "INTELLIGENT_TIERING"
        )
