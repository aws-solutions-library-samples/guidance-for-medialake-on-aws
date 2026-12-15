"""The cold-tier substrate: one shared table bucket, per-domain namespaces.

What is worth testing here is not that CDK emits resources, but the three things
that are quietly load-bearing and would each fail late and confusingly:

* the Athena to Iceberg type mapping, because a silent degrade of ``decimal`` to
  ``double`` puts binary-float rounding into the money column;
* the account-level Glue catalog defaulting OFF, because defaulting it on makes
  the second environment in any account undeployable;
* key columns being validated against the declared schema at synth time.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk.assertions import Template

from constants import ColdTier
from constructs.data.cold_tier_bucket import ColdTierBucket, ColdTierBucketProps
from constructs.data.cold_tier_table import (
    ColdTierTable,
    ColdTierTableProps,
    athena_type_to_iceberg,
)

PREFIX = "ml2"
ENVIRONMENT = "dev"
_ARN = f"arn:aws:s3tables:us-east-1:123456789012:bucket/{PREFIX}-{ENVIRONMENT}-cold"
_TOKEN = "arn:aws:lambda:us-east-1:123456789012:function:cold-tier-provisioner"


def _stack() -> Stack:
    return Stack(
        App(),
        "TestColdTier",
        env=Environment(account="123456789012", region="us-east-1"),
    )


class TestTypeMapping:
    @pytest.mark.parametrize(
        ("athena", "iceberg"),
        [
            ("varchar", "string"),
            ("varchar(64)", "string"),
            ("bigint", "long"),
            ("int", "int"),
            ("boolean", "boolean"),
            ("double", "double"),
        ],
    )
    def test_maps_the_declared_types(self, athena: str, iceberg: str) -> None:
        assert athena_type_to_iceberg(athena) == iceberg

    @pytest.mark.parametrize("unwritable", ["timestamp", "TIMESTAMP", " date ", "date"])
    def test_a_type_the_merge_cannot_write_is_refused(self, unwritable: str) -> None:
        """Legal Iceberg types, refused because they cannot be WRITTEN here.

        The archiver goes through ``AthenaIcebergColdStore``, which binds every
        value as ``CAST(? AS <type>)`` from a string parameter, and Trino's CAST
        from VARCHAR accepts only ``YYYY-MM-DD HH:MM:SS`` — it rejects both the
        ``T`` separator and the ``+00:00`` offset that ``isoformat()`` produces.

        Such a column would deploy cleanly and then fail every archival MERGE at
        TTL-expiry time, against the last remaining copy of the record. Refused at
        synth so the failure cannot reach that point. Every timestamp in the
        platform is stored as varchar, which is why nothing regressed here.
        """
        with pytest.raises(ValueError, match="cannot be written by the cold-tier MERGE"):
            athena_type_to_iceberg(unwritable)

    def test_the_refusal_says_what_to_declare_instead(self) -> None:
        with pytest.raises(ValueError, match="varchar"):
            athena_type_to_iceberg("timestamp")

    @pytest.mark.parametrize("spec", ["decimal(38,12)", "decimal(38,6)", "DECIMAL(10,2)"])
    def test_decimal_passes_through_at_full_precision(self, spec: str) -> None:
        """Never degraded to double. Binary floating point cannot represent a
        decimal price exactly, and a total that is off by a cent with no
        explanation is the exact failure this avoids.
        """
        assert athena_type_to_iceberg(spec) == spec.lower()

    def test_a_spark_written_table_may_declare_real_temporal_types(self) -> None:
        """The refusal above is a property of the ATHENA writer, not of Iceberg.

        Spark writes native temporal types, so the CAST-from-VARCHAR problem does
        not arise. Parameterising rather than lifting the restriction keeps the
        guard correct for every existing Athena-written table.
        """
        assert athena_type_to_iceberg("timestamp", writer="spark") == "timestamp"
        assert athena_type_to_iceberg("date", writer="spark") == "date"

    def test_the_refusal_still_applies_to_an_athena_written_table(self) -> None:
        with pytest.raises(ValueError, match="cannot be written by the cold-tier MERGE"):
            athena_type_to_iceberg("timestamp", writer="athena")

    def test_the_refusal_names_the_writer_escape_hatch(self) -> None:
        with pytest.raises(ValueError, match="writer='spark'"):
            athena_type_to_iceberg("timestamp")

    def test_an_unmapped_type_fails_at_synth_not_at_deploy(self) -> None:
        with pytest.raises(ValueError, match="no Iceberg equivalent"):
            athena_type_to_iceberg("hyperloglog")


class TestStorageClassAndCompactionValidation:
    """Synth-time refusals, because storage class cannot be fixed by a later
    deploy: it is immutable once the table exists."""

    def _props(self, **overrides: object) -> ColdTierTableProps:
        base: dict = {
            "environment": ENVIRONMENT,
            "resource_prefix": PREFIX,
            "domain": "models",
            "purpose": "invocations",
            "table_name": "invocations",
            "column_types": {"tenant_id": "varchar", "invocation_id": "varchar"},
            "key_columns": ("tenant_id", "invocation_id"),
            "table_bucket_arn": _ARN,
            "provisioner_service_token": _TOKEN,
            "removal_policy": RemovalPolicy.DESTROY,
        }
        base.update(overrides)
        return ColdTierTableProps(**base)  # type: ignore[arg-type]

    def test_intelligent_tiering_is_accepted(self) -> None:
        stack = _stack()
        ColdTierTable(stack, "Cold", props=self._props(storage_class="INTELLIGENT_TIERING"))
        resource = next(
            iter(Template.from_stack(stack).find_resources("Custom::ColdTierIcebergTable").values())
        )
        assert resource["Properties"]["StorageClass"] == "INTELLIGENT_TIERING"

    def test_an_unknown_storage_class_is_refused_at_synth(self) -> None:
        with pytest.raises(ValueError, match="IMMUTABLE after the table is created"):
            ColdTierTable(_stack(), "Cold", props=self._props(storage_class="GLACIER"))

    def test_an_unknown_compaction_strategy_is_refused(self) -> None:
        with pytest.raises(ValueError, match="compaction_strategy"):
            ColdTierTable(_stack(), "Cold", props=self._props(compaction_strategy="nope"))

    def test_sort_compaction_requires_the_spark_writer(self) -> None:
        """``sort`` and ``z-order`` need a sort order in the Iceberg table
        properties, and only Spark can declare one. Accepting it silently would
        behave like binpack while claiming to sort."""
        with pytest.raises(ValueError, match="only the Spark writer"):
            ColdTierTable(_stack(), "Cold", props=self._props(compaction_strategy="sort"))

    def test_sort_compaction_is_allowed_for_a_spark_written_table(self) -> None:
        stack = _stack()
        ColdTierTable(
            stack,
            "Cold",
            props=self._props(writer="spark", compaction_strategy="sort"),
        )
        resource = next(
            iter(Template.from_stack(stack).find_resources("Custom::ColdTierIcebergTable").values())
        )
        assert resource["Properties"]["CompactionStrategy"] == "sort"

    @pytest.mark.parametrize("size", [63, 513, 0])
    def test_a_target_file_size_outside_the_supported_range_is_refused(self, size: int) -> None:
        with pytest.raises(ValueError, match="between 64 and 512"):
            ColdTierTable(
                _stack(),
                "Cold",
                props=self._props(
                    writer="spark",
                    compaction_strategy="binpack",
                    compaction_target_file_size_mb=size,
                ),
            )

    def test_an_unknown_partition_granularity_is_refused(self) -> None:
        with pytest.raises(ValueError, match="partition_granularity"):
            ColdTierTable(_stack(), "Cold", props=self._props(partition_granularity="fortnight"))

    def test_partition_granularity_is_not_sent_to_the_provisioner(self) -> None:
        """Nothing the provisioner can call is able to apply it: CreateTable takes
        only a schema, and Athena's Iceberg DDL has no partition evolution. The
        Spark writer applies it instead, so sending it here would imply an effect
        that does not happen.
        """
        stack = _stack()
        ColdTierTable(stack, "Cold", props=self._props(writer="spark", partition_granularity="day"))
        resource = next(
            iter(Template.from_stack(stack).find_resources("Custom::ColdTierIcebergTable").values())
        )
        assert "PartitionGranularity" not in resource["Properties"]


class TestKeyColumnValidation:
    def test_a_key_column_absent_from_the_schema_is_rejected(self) -> None:
        """The MERGE predicate would reference a column the table does not have,
        and the failure would surface on the first archive rather than at synth.
        """
        with pytest.raises(ValueError, match="key_columns not present"):
            ColdTierTable(
                _stack(),
                "Cold",
                props=ColdTierTableProps(
                    environment=ENVIRONMENT,
                    resource_prefix=PREFIX,
                    domain="agents",
                    table_name="cost_facts",
                    column_types={"tenant_id": "varchar"},
                    key_columns=("tenant_id", "fact_id"),
                    table_bucket_arn=_ARN,
                    provisioner_service_token=_TOKEN,
                ),
            )


class TestNamespaceAndTable:
    @pytest.fixture(scope="class")
    def template(self) -> Template:
        stack = _stack()
        ColdTierTable(
            stack,
            "Cold",
            props=ColdTierTableProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                domain="agents",
                purpose="cost",
                table_name="cost_facts",
                column_types={
                    "tenant_id": "varchar",
                    "fact_id": "varchar",
                    "amount": "decimal(38,12)",
                },
                key_columns=("tenant_id", "fact_id"),
                table_bucket_arn=_ARN,
                provisioner_service_token=_TOKEN,
                removal_policy=RemovalPolicy.DESTROY,
            ),
        )
        return Template.from_stack(stack)

    def test_the_namespace_is_domain_and_purpose_scoped(self, template: Template) -> None:
        template.has_resource_properties(
            "AWS::S3Tables::Namespace",
            {"Namespace": f"{PREFIX}_{ENVIRONMENT}_agents_cost"},
        )

    def test_the_table_is_a_custom_resource_not_the_l1(self, template: Template) -> None:
        """A schema change on ``AWS::S3Tables::Table`` forces replacement, and
        CloudFormation replaces create-before-delete, so the new table collides
        with the old one and the stack rolls back. Owning it in a custom resource
        is what lets Create adopt and Update evolve additively.
        """
        assert template.find_resources("AWS::S3Tables::Table") == {}
        tables = template.find_resources("Custom::ColdTierIcebergTable")
        assert len(tables) == 1

    def test_the_table_declares_its_schema_to_the_provisioner(self, template: Template) -> None:
        props = next(iter(template.find_resources("Custom::ColdTierIcebergTable").values()))[
            "Properties"
        ]
        by_name = {c["Name"]: c for c in props["Columns"]}
        # Money is decimal, never double.
        assert by_name["amount"]["Type"] == "decimal(38,12)"
        # Key columns are required: a NULL in a MERGE predicate matches nothing
        # and would append on every redelivery.
        assert by_name["tenant_id"]["Required"] == "true"
        assert by_name["amount"]["Required"] == "false"

    def test_the_table_waits_for_its_namespace(self, template: Template) -> None:
        """Creating a table in a namespace that does not exist yet fails, and
        CloudFormation cannot infer the ordering from a string name.
        """
        tables = template.find_resources("Custom::ColdTierIcebergTable")
        assert next(iter(tables.values())).get("DependsOn")

    def test_money_survives_the_round_trip_as_decimal(self, template: Template) -> None:
        props = next(iter(template.find_resources("Custom::ColdTierIcebergTable").values()))[
            "Properties"
        ]
        types = {c["Name"]: c["Type"] for c in props["Columns"]}
        assert types["amount"] == "decimal(38,12)"

    def test_the_workgroup_deletes_recursively(self, template: Template) -> None:
        """Without this, deleting a workgroup that accumulated query executions
        fails and the whole stack destroy stalls."""
        template.has_resource_properties("AWS::Athena::WorkGroup", {"RecursiveDeleteOption": True})

    def test_no_bucket_is_created(self, template: Template) -> None:
        """Cold DATA lives in S3 Tables and query results under the shared reports
        bucket, so the construct creates no plain bucket at all."""
        assert template.find_resources("AWS::S3::Bucket") == {}

    def test_the_workgroup_writes_to_its_own_prefix_of_the_reports_bucket(
        self, template: Template
    ) -> None:
        workgroup = next(iter(template.find_resources("AWS::Athena::WorkGroup").values()))
        location = workgroup["Properties"]["WorkGroupConfiguration"]["ResultConfiguration"][
            "OutputLocation"
        ]
        assert location.startswith("s3://")
        assert location.endswith("-reports-1234567-us-east-1/athena-cold/agents/cost/")


class TestTableBucket:
    def test_the_glue_catalog_can_be_opted_out_of(self) -> None:
        """For accounts where the S3 Tables integration is managed out of band.

        This used to be the DEFAULT, because the catalog is an account-level
        singleton and ``AWS::Glue::Catalog`` fails the stack when it already
        exists — so defaulting it on made the second environment in any account
        undeployable. The resource is now idempotent (adopt-or-create), so the
        default flipped and this is the explicit escape hatch.
        """
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                register_glue_catalog=False,
            ),
        )
        template = Template.from_stack(stack)
        assert template.find_resources("AWS::Glue::Catalog") == {}
        assert template.find_resources("Custom::ColdTierGlueCatalog") == {}

    def test_it_can_be_registered_explicitly(self) -> None:
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                register_glue_catalog=True,
            ),
        )
        template = Template.from_stack(stack)
        # No AWS::Glue::Catalog L1 any more: the catalog is an account singleton
        # and the L1 fails the stack when it already exists, which is what forced
        # the flag to default off. It is now an idempotent custom resource.
        assert template.find_resources("AWS::Glue::Catalog") == {}
        catalogs = template.find_resources("Custom::ColdTierGlueCatalog")
        assert len(catalogs) == 1
        props = next(iter(catalogs.values()))["Properties"]
        assert props["CatalogName"] == "s3tablescatalog"
        assert props["Action"] == "GlueCatalog"

    def test_it_is_registered_by_default(self) -> None:
        """The default flipped ON once the resource became idempotent.

        While it was an ``AWS::Glue::Catalog``, defaulting on made the second
        environment in any account undeployable. Leaving it off has a verified
        cost: in ``<dev-account>`` there was no catalog, so every Athena query
        against the cold tier failed ``CATALOG_NOT_FOUND`` and the provisioner's
        Athena-DDL schema reconcile could not run either.
        """
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
        )
        template = Template.from_stack(stack)
        assert len(template.find_resources("Custom::ColdTierGlueCatalog")) == 1

    def test_the_catalog_is_retained_not_deleted_with_the_stack(self) -> None:
        """It is shared by every environment in the account.

        Deleting it when one environment is torn down would break the others'
        Athena access.
        """
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                register_glue_catalog=True,
            ),
        )
        resource = next(
            iter(Template.from_stack(stack).find_resources("Custom::ColdTierGlueCatalog").values())
        )
        assert resource["DeletionPolicy"] == "Retain"

    def test_the_catalog_permissions_live_in_the_handler(self) -> None:
        """The LF default permissions moved from template properties to the
        handler when the L1 became a custom resource.

        Their content is asserted behaviourally in
        ``test_cold_tier_provisioner_handler.py::TestGlueCatalog`` — this only
        pins that the template no longer carries them, so a reader looking for
        them is sent to the right place.
        """
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                register_glue_catalog=True,
            ),
        )
        props = next(
            iter(Template.from_stack(stack).find_resources("Custom::ColdTierGlueCatalog").values())
        )["Properties"]
        assert "CreateDatabaseDefaultPermissions" not in props
        assert "CreateTableDefaultPermissions" not in props

    def test_unreferenced_file_removal_is_enabled(self) -> None:
        """Iceberg MERGE rewrites data files and this tier is fed by an
        at-least-once stream consumer, so orphaned files accumulate steadily.
        """
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
        )
        Template.from_stack(stack).has_resource_properties(
            "AWS::S3Tables::TableBucket",
            {
                "TableBucketName": f"{PREFIX}-{ENVIRONMENT}-cold",
                "UnreferencedFileRemoval": {"Status": "Enabled"},
            },
        )

    def test_the_provisioner_is_always_created(self) -> None:
        """It owns the Iceberg table in EVERY environment, so gating it behind the
        account-singleton catalog flag would leave the domain stacks reading a
        service token nobody publishes — and a clean-account deploy then fails
        while building the changeset, with "Unable to fetch parameters" and no
        failed resource to point at.
        """
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
        )
        template = Template.from_stack(stack)
        assert template.find_resources("AWS::Glue::Catalog") == {}
        # The provisioner Lambda itself exists regardless of the catalog flag...
        assert template.find_resources("AWS::Lambda::Function")
        # ...and its service token is published, which is the part the domain
        # stacks read. Asserted on the exact path, since "some SSM parameter
        # exists" is true of this construct either way.
        template.has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": ColdTier.SSMPaths.provisioner_service_token(PREFIX, ENVIRONMENT)},
        )

    def test_no_lake_formation_resources_are_created(self) -> None:
        """An earlier version registered this role as a data lake ADMINISTRATOR and
        granted every archiver explicit LF permissions. Neither was needed: the
        federated catalog is created with IAM_ALLOWED_PRINCIPALS, so authorization
        is IAM's. The archiver's real problem was the SHAPE of its Glue ARNs, and
        the LF machinery was an elaborate treatment of a symptom.

        Verified by running the archiver's exact MERGE as its own role with no LF
        grant and no administrator in the account.
        """
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                register_glue_catalog=True,
            ),
        )
        template = Template.from_stack(stack)
        assert template.find_resources("Custom::ColdTierLakeFormationAdmin") == {}
        assert template.find_resources("AWS::LakeFormation::PrincipalPermissions") == {}
        for policy in template.find_resources("AWS::IAM::Policy").values():
            actions = str(policy["Properties"]["PolicyDocument"]["Statement"])
            assert "lakeformation:PutDataLakeSettings" not in actions
            assert "lakeformation:GrantPermissions" not in actions

    def test_the_service_token_is_published_for_domain_stacks(self) -> None:
        """Domain stacks resolve it from SSM rather than taking a CloudFormation
        export on the data plane."""
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(environment=ENVIRONMENT, resource_prefix=PREFIX),
        )
        Template.from_stack(stack).has_resource_properties(
            "AWS::SSM::Parameter",
            {"Name": f"/{PREFIX}/{ENVIRONMENT}/cold-tier/provisioner-service-token"},
        )


class TestNamespaceNaming:
    """The namespace is a contract three separate things must agree on, and it is
    also a Glue identifier — a character set narrower than this platform's usual
    resource naming.
    """

    def test_composes_the_documented_shape(self) -> None:
        assert (
            ColdTier.namespace(PREFIX, ENVIRONMENT, "agents")
            == f"{PREFIX}_{ENVIRONMENT}_agents_cost"
        )
        assert (
            ColdTier.namespace(PREFIX, ENVIRONMENT, "pipelines", "exec")
            == f"{PREFIX}_{ENVIRONMENT}_pipelines_exec"
        )

    @pytest.mark.parametrize(
        "parts",
        [
            ("ml2-dev", ENVIRONMENT, "agents", "cost"),  # hyphenated prefix
            (PREFIX, ENVIRONMENT, "cost-facts", "cost"),  # hyphenated domain
            (PREFIX, ENVIRONMENT, "agents", "cost.v2"),  # dotted purpose
            (PREFIX, "", "agents", "cost"),  # empty segment
        ],
    )
    def test_rejects_anything_glue_will_not_accept(self, parts: tuple[str, ...]) -> None:
        """Caught here rather than at CREATE NAMESPACE time.

        The namespace is created inside a custom resource, so an illegal name
        surfaces as an opaque changeset failure with no failed resource to point
        at — the same class of failure this construct's other tests exist to
        prevent.
        """
        with pytest.raises(ValueError, match="not a legal Glue identifier"):
            ColdTier.namespace(*parts)


class TestForgettingKeepsTheDataRatherThanDeletingIt:
    """Only a docstring used to protect this bucket: the props default was
    ``DESTROY``, and this bucket holds the ONLY full copy of every domain's cost
    facts — the hot DynamoDB rows expire by TTL once they are archived here. A
    caller that omitted the policy therefore signed up to delete the chargeback
    audit trail, and nothing would have told them."""

    def test_the_default_retains(self) -> None:
        props = ColdTierBucketProps(environment=ENVIRONMENT, resource_prefix=PREFIX)
        assert props.removal_policy is RemovalPolicy.RETAIN

    def test_destroy_is_still_available_when_asked_for(self) -> None:
        props = ColdTierBucketProps(
            environment=ENVIRONMENT,
            resource_prefix=PREFIX,
            removal_policy=RemovalPolicy.DESTROY,
        )
        assert props.removal_policy is RemovalPolicy.DESTROY


class TestTheProvisionerCanActuallyCreateTheCatalog:
    """The grant that a fresh account needs and an existing one hides.

    ``CreateCatalog`` for a FEDERATED catalog names the ``aws:s3tables`` connection in its
    input, and Glue treats supplying it as a pass-through: without
    ``glue:PassConnection`` the call fails with AccessDeniedException naming
    *PassConnection*, not CreateCatalog — so the CreateCatalog grant looks sufficient right
    up until it is exercised.

    It cannot surface in an environment that already has the catalog, because the
    provisioner adopts and never calls CreateCatalog. That is exactly how this reached a
    first fresh deploy: measured there, on a dev account.
    """

    @staticmethod
    def _statements(template: Template) -> list[dict]:
        statements: list[dict] = []
        for policy in template.find_resources("AWS::IAM::Policy").values():
            statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
        return statements

    def test_it_can_pass_the_s3tables_connection(self) -> None:
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                register_glue_catalog=True,
            ),
        )
        statements = self._statements(Template.from_stack(stack))
        passing = [s for s in statements if "glue:PassConnection" in str(s.get("Action", ""))]
        assert passing, "the provisioner cannot create a federated catalog without this"

    def test_the_grant_is_scoped_to_that_one_connection(self) -> None:
        """This role has no business passing any other connection to Glue."""
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                register_glue_catalog=True,
            ),
        )
        statements = self._statements(Template.from_stack(stack))
        for statement in statements:
            if "glue:PassConnection" not in str(statement.get("Action", "")):
                continue
            resources = json.dumps(statement["Resource"])
            assert "connection/aws:s3tables" in resources
            assert resources != '"*"'
            assert "connection/*" not in resources


class TestEveryApiCallTheProvisionerMakesIsGranted:
    """The provisioner's code and its IAM policy must not drift apart.

    Two permissions were missing on the first fresh deploy, and both failed in a way that
    did not name the code making the call:

    * ``glue:PassConnection`` — needed because CreateCatalog for a FEDERATED catalog names
      the ``aws:s3tables`` connection in its input, so Glue authorizes it as a pass-through.
    * ``s3tables:PutTableStorageClass`` — needed because passing
      ``storageClassConfiguration`` to CreateTable is authorized as the SETTER, not as
      CreateTable.

    Neither appears anywhere in the handler as a method name, which is exactly why reading
    the code did not reveal them. So this asserts the mapping from the calls the handler
    actually makes to the actions the role actually holds, and any new call has to either be
    granted or be added to the exceptions below with a reason.
    """

    #: ``boto3 method name -> IAM action`` for every call the handler makes.
    _CALL_TO_ACTION = {
        "create_table": "s3tables:CreateTable",
        "delete_table": "s3tables:DeleteTable",
        "get_table_storage_class": "s3tables:GetTableStorageClass",
        "put_table_maintenance_configuration": "s3tables:PutTableMaintenanceConfiguration",
        "create_catalog": "glue:CreateCatalog",
        "get_catalog": "glue:GetCatalog",
        "get_table": "glue:GetTable",
        "start_query_execution": "athena:StartQueryExecution",
        "get_query_execution": "athena:GetQueryExecution",
    }

    #: Actions required by an API call but NOT named by any method — the trap above.
    _IMPLIED = {
        "glue:PassConnection": "CreateCatalog names the aws:s3tables connection",
        "s3tables:PutTableStorageClass": "CreateTable carries storageClassConfiguration",
    }

    @staticmethod
    def _granted() -> set[str]:
        stack = _stack()
        ColdTierBucket(
            stack,
            "ColdBucket",
            props=ColdTierBucketProps(
                environment=ENVIRONMENT,
                resource_prefix=PREFIX,
                register_glue_catalog=True,
            ),
        )
        template = Template.from_stack(stack)
        actions: set[str] = set()
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                raw = statement.get("Action", [])
                for action in [raw] if isinstance(raw, str) else raw:
                    if isinstance(action, str):
                        actions.add(action)
        return actions

    @staticmethod
    def _handler_calls() -> set[str]:
        source = (
            Path(__file__).resolve().parents[3]
            / "constructs"
            / "data"
            / "cold_tier"
            / "provisioner"
            / "handler.py"
        ).read_text()
        return {
            method
            for method in TestEveryApiCallTheProvisionerMakesIsGranted._CALL_TO_ACTION
            if f"{method}(" in source
        }

    def test_every_call_the_handler_makes_has_its_action_granted(self) -> None:
        granted = self._granted()
        for method in self._handler_calls():
            action = self._CALL_TO_ACTION[method]
            assert action in granted, f"handler calls {method}() but {action} is not granted"

    def test_the_implied_actions_are_granted(self) -> None:
        """The ones no method name reveals. Both cost a failed deploy to discover."""
        granted = self._granted()
        for action, why in self._IMPLIED.items():
            assert action in granted, f"{action} missing — needed because {why}"

    def test_the_mapping_covers_every_call_in_the_handler(self) -> None:
        """So a call added later cannot slip past this test by not being listed."""
        source = (
            Path(__file__).resolve().parents[3]
            / "constructs"
            / "data"
            / "cold_tier"
            / "provisioner"
            / "handler.py"
        ).read_text()
        called = set(
            re.findall(
                r"\b(create_table|delete_table|get_table|put_table_[a-z_]+|"
                r"get_table_[a-z_]+|create_catalog|get_catalog|create_namespace|"
                r"delete_namespace|get_namespace|start_query_execution|"
                r"get_query_execution|get_query_results|update_table)\(",
                source,
            )
        )
        unmapped = called - set(self._CALL_TO_ACTION)
        assert not unmapped, (
            f"handler calls {sorted(unmapped)} with no action mapped; add them to "
            "_CALL_TO_ACTION and grant the action"
        )
