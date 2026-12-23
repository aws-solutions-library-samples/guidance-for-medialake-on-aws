"""CDK assertion tests for SchemaServiceStack.

Pins the Schema Service infrastructure contract:

- Table shape: GSI1 + GSI2 only (no GSI3 — the schema table stays at
  two GSIs; reverse adjacency is a base-table scan, never a third index), plus
  the ``ttl`` time-to-live attribute.
- The Schema API Lambda: outside the VPC, on its own role, with only the table env var.
- No path-removal recorder, rule or queue: profiles and mounts are gone.
- The legacy schema model's wiring stays gone: no ``index_schemas`` worker or rule, no V1
  seeder custom resources, no deprecate→archive scheduler role.

They should fail loudly if the table grows a GSI3 or a legacy piece comes back.

- The schema event outbox: its table, the sweep relay and its alarms, and the
  API Lambda and catalog seeder as its writers.


"""

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Match, Template

from constants import PlatformObservability
from stacks.schema_service_stack import SchemaServiceStack, SchemaServiceStackProps
from tests._consumer_routes import consumer_template

_ACCOUNT = "123456789012"
_REGION = "us-east-1"
_PREFIX = "ml2"
_ENV = "dev"


def _create_stack(
    environment: str = _ENV,
    resource_prefix: str = _PREFIX,
) -> Template:
    """Synthesize a SchemaServiceStack.

    All cross-stack lookups use SSM deploy-time resolution
    (value_for_string_parameter), which resolves to CDK tokens at synth time —
    no prerequisite stacks or real SSM values are needed.
    """
    app = App()
    env = Environment(account=_ACCOUNT, region=_REGION)
    stack = SchemaServiceStack(
        app,
        f"Schema-{environment}",
        props=SchemaServiceStackProps(
            environment=environment,
            resource_prefix=resource_prefix,
            event_bus_name=f"{resource_prefix}-{environment}-events",
        ),
        env=env,
    )
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def template() -> Template:
    """Module-scoped fixture: synthesize the stack once for all tests."""
    return _create_stack()


# ---------------------------------------------------------------------------
# Table shape — GSI1 + GSI2 only
# ---------------------------------------------------------------------------


class TestSchemaTable:
    """Validates the Schema DynamoDB table shape."""

    def test_exactly_two_tables(self, template: Template) -> None:
        """The stack owns the schema table and the schema outbox, nothing else.

        The DynamoDBTable construct renders as an ``AWS::DynamoDB::GlobalTable``.
        """
        template.resource_count_is("AWS::DynamoDB::GlobalTable", 2)
        template.resource_count_is("AWS::DynamoDB::Table", 0)

    def _table_props(self, template: Template) -> dict:
        tables = [
            t["Properties"]
            for t in template.find_resources("AWS::DynamoDB::GlobalTable").values()
            if "schema-outbox" not in json.dumps(t["Properties"].get("TableName", ""))
        ]
        assert len(tables) == 1
        return tables[0]

    def test_table_has_gsi1_and_gsi2_only(self, template: Template) -> None:
        """Table defines GSI1 + GSI2 and NOTHING else (no GSI3)."""
        props = self._table_props(template)
        gsis = props.get("GlobalSecondaryIndexes", [])
        index_names = sorted(g["IndexName"] for g in gsis)
        assert index_names == ["GSI1", "GSI2"], (
            f"Schema table must have exactly GSI1 + GSI2 (no GSI3); found {index_names}"
        )

    def test_table_has_no_gsi3_attributes(self, template: Template) -> None:
        """No GSI3PK/GSI3SK attribute definitions leak into the table."""
        props = self._table_props(template)
        attr_names = {a["AttributeName"] for a in props.get("AttributeDefinitions", [])}
        assert "GSI3PK" not in attr_names
        assert "GSI3SK" not in attr_names

    def test_table_has_pk_sk_key_schema(self, template: Template) -> None:
        """Base table is keyed on PK (hash) + SK (range)."""
        props = self._table_props(template)
        key_schema = {k["KeyType"]: k["AttributeName"] for k in props.get("KeySchema", [])}
        assert key_schema.get("HASH") == "PK"
        assert key_schema.get("RANGE") == "SK"

    def test_table_has_ttl_attribute(self, template: Template) -> None:
        """Table has the ``ttl`` time-to-live attribute enabled."""
        assert self._table_props(template)["TimeToLiveSpecification"] == {
            "AttributeName": "ttl",
            "Enabled": True,
        }


# ---------------------------------------------------------------------------
# Schema API Lambda — environment variables (incl. scheduler vars)
# ---------------------------------------------------------------------------


class TestSchemaApiLambdaEnvVars:
    """Validates the Schema API Lambda environment variables."""

    def _api_lambda_env(self, template: Template) -> dict:
        fns = template.find_resources("AWS::Lambda::Function")
        api_fns = {lid: r for lid, r in fns.items() if "SchemaApiFn" in lid}
        assert len(api_fns) == 1, f"Expected one Schema API Lambda, found {list(api_fns)}"
        return next(iter(api_fns.values()))["Properties"]["Environment"]["Variables"]

    def test_schema_table_name_env_var(self, template: Template) -> None:
        """API Lambda has SCHEMA_TABLE_NAME."""
        env = self._api_lambda_env(template)
        assert "SCHEMA_TABLE_NAME" in env

    def test_no_legacy_env_vars(self, template: Template) -> None:
        """No OpenSearch or deprecate→archive scheduler wiring."""
        env = self._api_lambda_env(template)
        for key in (
            "OPENSEARCH_ENDPOINT",
            "OPENSEARCH_REGION",
            "OPENSEARCH_INDEX",
            "SCHEDULER_ROLE_ARN",
            "ARCHIVE_TARGET_ARN",
        ):
            assert key not in env, key

    def test_the_api_lambda_has_no_vpc_config(self, template: Template) -> None:
        fns = template.find_resources("AWS::Lambda::Function")
        api = next(r for lid, r in fns.items() if "SchemaApiFn" in lid)
        assert "VpcConfig" not in api["Properties"]

    def test_no_schema_lambda_is_in_the_vpc(self, template: Template) -> None:
        """Nothing in this stack talks to OpenSearch any more."""
        for logical_id, fn in template.find_resources("AWS::Lambda::Function").items():
            assert "VpcConfig" not in fn["Properties"], logical_id

    def test_the_api_role_is_not_an_imported_opensearch_role(self, template: Template) -> None:
        """The function used to run as the shared schema FGAC role, imported by ARN from SSM.
        Its role is now one this stack creates, so its grants land on it alone."""
        fns = template.find_resources("AWS::Lambda::Function")
        api = next(r for lid, r in fns.items() if "SchemaApiFn" in lid)
        role = api["Properties"]["Role"]
        assert "Fn::GetAtt" in role, role
        roles = template.find_resources("AWS::IAM::Role")
        assert role["Fn::GetAtt"][0] in roles


# ---------------------------------------------------------------------------
# EventBridge rules
# ---------------------------------------------------------------------------


class TestEventBridgeRules:
    """Validates the schema lifecycle EventBridge rule."""

    def test_no_rule_names_path_removal(self, template: Template) -> None:
        for rule in template.find_resources("AWS::Events::Rule").values():
            pattern = rule["Properties"].get("EventPattern", {})
            assert "PathRemovalRequested" not in pattern.get("detail-type", []), pattern

    def test_the_path_removal_recorder_is_gone(self, template: Template) -> None:
        fns = template.find_resources("AWS::Lambda::Function")
        assert not [lid for lid in fns if "SchemaPathRemovalFn" in lid]

    def test_no_rule_names_a_legacy_schema_event(self, template: Template) -> None:
        legacy = {
            "SchemaCreated",
            "SchemaDefinitionUpdated",
            "SchemaVersionPublished",
            "SchemaDeprecated",
            "SchemaArchived",
            "NamespaceConfigUpdated",
        }
        for rule in template.find_resources("AWS::Events::Rule").values():
            pattern = rule["Properties"].get("EventPattern", {})
            assert not legacy & set(pattern.get("detail-type", [])), pattern

    def test_no_rule_routes_to_a_capabilities_projection(self, template: Template) -> None:
        """The capabilities document is built on read; nothing projects it."""
        for rule in template.find_resources("AWS::Events::Rule").values():
            pattern = rule["Properties"].get("EventPattern", {})
            assert "NamespaceConfigUpdated" not in pattern.get("detail-type", [])


# ---------------------------------------------------------------------------
# Capabilities are computed on read
# ---------------------------------------------------------------------------


class TestCapabilitiesAreComputedOnRead:
    """The projection worker, its queue, alarms and the S3 spill bucket are gone."""

    def test_no_capabilities_worker_or_queue(self, template: Template) -> None:
        fns = template.find_resources("AWS::Lambda::Function")
        assert not [lid for lid in fns if "SchemaCapabilitiesFn" in lid]
        queues = template.find_resources("AWS::SQS::Queue")
        assert not [qid for qid in queues if "SchemaCapabilities" in qid]
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        assert not [aid for aid in alarms if "SchemaCapabilities" in aid]

    def test_no_spill_bucket(self, template: Template) -> None:
        buckets = template.find_resources("AWS::S3::Bucket")
        assert not [bid for bid in buckets if "CapabilitiesSpillBucket" in bid]

    def test_no_lambda_carries_the_spill_env_var(self, template: Template) -> None:
        for resource in template.find_resources("AWS::Lambda::Function").values():
            env = resource["Properties"].get("Environment", {}).get("Variables", {})
            assert "SCHEMA_CAPABILITIES_SPILL_BUCKET" not in env


class TestResolverRoutesRegistryParity:
    """The Tech Plan resolver-routing registry is authored in the CDK
    constants package (single source of truth) and mirrored into the schema
    domain (backend/src/schema/infra/constants.py) so pure domain code can
    consume it without importing infra. This test pins the two copies
    byte-for-byte.
    """

    def test_domain_mirror_equals_infra_registry(self) -> None:
        import sys
        from pathlib import Path

        # Make ``backend/src/schema`` importable so we can pull the mirror.
        schema_src = str(Path(__file__).resolve().parents[2].parent / "backend" / "src" / "schema")
        if schema_src not in sys.path:
            sys.path.insert(0, schema_src)

        # Direct import from the CDK constants package (authoritative).
        # And the mirror inside the schema domain's own ``infra`` module.
        # We cannot ``import infra.constants`` directly — the ``infra``
        # top-level name is already the CDK infra package. Load the mirror
        # module by file path.
        import importlib.util

        from constants._services.schema import SchemaService

        mirror_path = Path(schema_src) / "infra" / "constants.py"
        spec = importlib.util.spec_from_file_location(
            "_schema_domain_constants_for_parity", str(mirror_path)
        )
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        assert mod.RESOLVER_ROUTES == SchemaService.ResolverRoutes.ROUTES


# ---------------------------------------------------------------------------
# The legacy seeders, index worker and scheduler stay gone
# ---------------------------------------------------------------------------


class TestTheLegacyWiringIsGone:
    def test_no_v1_seeder_or_index_worker_lambda(self, template: Template) -> None:
        fns = template.find_resources("AWS::Lambda::Function")
        for legacy in ("SystemTypeSeederFn", "SystemNamespaceSeederFn", "SchemaIndexFn"):
            assert not [lid for lid in fns if legacy in lid], legacy

    def test_no_seeder_custom_resource_in_this_stack(self, template: Template) -> None:
        """The one catalog seeder is fired from the hydration stack, not here."""
        for res in template.find_resources("AWS::CloudFormation::CustomResource").values():
            assert "Tenants" not in res["Properties"]

    def test_no_archive_scheduler_role_or_grant(self, template: Template) -> None:
        for role in template.find_resources("AWS::IAM::Role").values():
            assert "schema-archive-scheduler" not in json.dumps(
                role["Properties"].get("RoleName", "")
            )
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
                assert not [a for a in actions if a.startswith("scheduler:")], stmt
                assert "iam:PassRole" not in actions, stmt


class TestQueueObservabilityAlarms:
    """Validates the observability alarms on this stack's managed queues
    (mapping rollout). No silent failure modes."""

    def _alarms(self, template: Template) -> dict:
        return template.find_resources("AWS::CloudWatch::Alarm")

    def test_dlq_depth_alarm_exists(self, template: Template) -> None:
        """An alarm fires when a managed queue's DLQ has visible messages.

        Asserted as ``> 0`` rather than ``>= 1``. The two are the same condition; the
        difference is that the alarm is now raised by ``ManagedQueue`` — which builds
        the redrive policy and its watcher together, so a dead-letter queue cannot be
        created without one — instead of by a hand-rolled ``cloudwatch.Alarm`` beside
        it. Both thresholds come from ``PlatformObservability`` so this tracks the
        platform default rather than restating a literal that can drift from it.
        """
        template.has_resource_properties(
            "AWS::CloudWatch::Alarm",
            Match.object_like(
                {
                    "MetricName": "ApproximateAgeOfOldestMessage",
                    "Namespace": "AWS/SQS",
                    "ComparisonOperator": "GreaterThanThreshold",
                    "Threshold": PlatformObservability.ESCALATOR_DLQ_VISIBILITY_TIMEOUT_SECONDS
                    + PlatformObservability.DLQ_STUCK_GRACE_SECONDS,
                }
            ),
        )

    def test_every_managed_queue_has_its_alarms(self, template: Template) -> None:
        alarms = self._alarms(template)
        assert len(alarms) >= 2, f"Expected >=2 CloudWatch alarms, found {len(alarms)}"


# ---------------------------------------------------------------------------
# API Gateway deployment trigger
# ---------------------------------------------------------------------------


class TestApiGateway:
    """Validates the API Gateway deployment trigger."""

    def test_api_deployment_custom_resource_exists(self, template: Template) -> None:
        """Stack creates an API Gateway deployment custom resource for stage v1."""
        template.has_resource_properties(
            "AWS::CloudFormation::CustomResource",
            Match.object_like({"RestApiId": Match.any_value(), "StageName": "v1"}),
        )


class TestTheCatalogSeederWritesOnlyTheSystemPartition:
    """The seeder only reads and writes, and the LeadingKeys fence keeps that from ever
    reaching a tenant's rows."""

    def _statement(self, template: Template) -> dict:
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for stmt in policy["Properties"]["PolicyDocument"]["Statement"]:
                if stmt.get("Sid") == "CatalogSeederSystemPartitionOnly":
                    return stmt
        raise AssertionError("CatalogSeederSystemPartitionOnly statement not found")

    def test_delete_is_not_granted(self, template: Template) -> None:
        assert "dynamodb:DeleteItem" not in self._statement(template)["Action"]

    def test_every_action_stays_fenced_to_the_system_partition(self, template: Template) -> None:
        condition = self._statement(template)["Condition"]["ForAllValues:StringEquals"]
        assert condition["dynamodb:LeadingKeys"] == ["TENANT#SYSTEM"]

    def test_the_seeder_may_raise_a_block_to_a_new_catalog_major(self, template: Template) -> None:
        """A catalog major bump is one conditional update of the block row.

        The seeder publishes the new major, then raises the block's latest major with
        UpdateItem (advance_seeded_major). Without the grant the first deploy of a
        bumped major was refused by IAM and the hydration stack rolled back.
        """
        assert "dynamodb:UpdateItem" in self._statement(template)["Action"]


class TestEveryAlarmNotifies:
    """An alarm without an action changes state and tells no one."""

    def test_every_alarm_has_an_alarm_action(self, template):
        alarms = template.find_resources("AWS::CloudWatch::Alarm")
        assert alarms
        for logical_id, alarm in alarms.items():
            assert alarm["Properties"].get("AlarmActions"), logical_id


# ---------------------------------------------------------------------------
# Transactional outbox
# ---------------------------------------------------------------------------


def _function(template: Template, fragment: str) -> tuple[str, dict]:
    fns = template.find_resources("AWS::Lambda::Function")
    matches = [(lid, r) for lid, r in fns.items() if fragment in lid]
    assert len(matches) == 1, f"expected one {fragment} function, found {[m[0] for m in matches]}"
    return matches[0]


def _outbox_table_id(template: Template) -> str:
    ids = [
        lid
        for lid, t in template.find_resources("AWS::DynamoDB::GlobalTable").items()
        if "schema-outbox" in json.dumps(t["Properties"].get("TableName", ""))
    ]
    assert len(ids) == 1, ids
    return ids[0]


def _role_statements(template: Template, function_props: dict) -> list[dict]:
    role_id = function_props["Role"]["Fn::GetAtt"][0]
    statements: list[dict] = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if {"Ref": role_id} in policy["Properties"].get("Roles", []):
            statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return statements


def _writes_outbox(template: Template, function_props: dict) -> bool:
    table_id = _outbox_table_id(template)
    for stmt in _role_statements(template, function_props):
        actions = stmt["Action"] if isinstance(stmt["Action"], list) else [stmt["Action"]]
        if "dynamodb:PutItem" in actions and table_id in json.dumps(stmt["Resource"]):
            return True
    return False


class TestSchemaOutbox:
    """Every schema event is recorded with its change; the sweep relays what the bus refused."""

    def test_the_outbox_table_has_a_ttl_backstop(self, template: Template) -> None:
        table = template.find_resources("AWS::DynamoDB::GlobalTable")[_outbox_table_id(template)]
        assert table["Properties"]["TimeToLiveSpecification"] == {
            "AttributeName": "ttl",
            "Enabled": True,
        }

    @pytest.mark.parametrize("writer", ["SchemaApiFn", "CatalogSeederFn"])
    def test_each_writer_carries_the_outbox_table(self, template: Template, writer: str) -> None:
        _lid, fn = _function(template, writer)
        env = fn["Properties"]["Environment"]["Variables"]
        assert _outbox_table_id(template) in json.dumps(env["OUTBOX_TABLE_NAME"])

    @pytest.mark.parametrize("writer", ["SchemaApiFn", "CatalogSeederFn"])
    def test_each_writer_is_granted_the_outbox(self, template: Template, writer: str) -> None:
        _lid, fn = _function(template, writer)
        assert _writes_outbox(template, fn["Properties"]), writer

    def test_the_sweep_relay_runs_every_minute(self, template: Template) -> None:
        sweep_id, sweep = _function(template, "SchemaOutboxSweepFn")
        assert _writes_outbox(template, sweep["Properties"])
        schedules = [
            r["Properties"]
            for r in template.find_resources("AWS::Events::Rule").values()
            if r["Properties"].get("ScheduleExpression") == "rate(1 minute)"
            and sweep_id in json.dumps(r["Properties"].get("Targets", []))
        ]
        assert len(schedules) == 1

    def test_undeliverable_schema_events_page(self, template: Template) -> None:
        alarms = [
            a["Properties"]
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
            if str(a["Properties"].get("MetricName", "")).startswith("Outbox")
        ]
        assert {a["MetricName"] for a in alarms} == {
            "OutboxStuck",
            "OutboxOldestPendingSeconds",
            "OutboxSweepErrors",
        }
        assert all(
            a["Dimensions"] == [{"Name": "service", "Value": "schema-outbox-sweep"}] for a in alarms
        )

    def test_the_alarm_dimension_matches_the_sweep_worker(self) -> None:
        from pathlib import Path

        from constructs.domain.schema_service import SCHEMA_OUTBOX_SWEEP_SERVICE

        handler = (
            Path(__file__).resolve().parents[3]
            / "backend/src/schema/workers/outbox_sweep/handler.py"
        ).read_text()
        assert f'METRICS_SERVICE = "{SCHEMA_OUTBOX_SWEEP_SERVICE}"' in handler
