"""The two entity tables: shape, indexes, stream and config."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template
from pydantic import ValidationError

from config.models.yaml_models import EntitiesConfig, EntityStorageConfig, EntityTrashConfig
from constants import NeptuneGraph
from stacks.entity_service_stack import EntityServiceStack, EntityServiceStackProps
from tests._consumer_routes import consumer_template

REPO = Path(__file__).resolve().parents[3]


def _synth(entities: EntitiesConfig | None = None) -> Template:
    app = App()
    kwargs = {"entities": entities} if entities else {}
    stack = EntityServiceStack(
        app,
        "Entity-dev",
        props=EntityServiceStackProps(
            environment="dev", resource_prefix="mlake", event_bus_name="mlake-dev-events", **kwargs
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    # App-bus consumers are EventsV2 subscribers in the synth Region; the view shows each
    # as the classic rule it replaced, so routing assertions hold for both forms.
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def template() -> Template:
    return _synth()


def _tables(template: Template) -> dict[str, dict]:
    out = {}
    for logical, res in template.find_resources("AWS::DynamoDB::GlobalTable").items():
        name = str(res["Properties"].get("TableName", ""))
        for suffix in ("entities-data", "entities-control"):
            if name.endswith(f"-{suffix}"):
                out[suffix] = {"logical": logical, **res}
    return out


class TestShape:
    def test_both_tables_exist_and_the_single_table_does_not(self, template):
        tables = _tables(template)
        assert set(tables) == {"entities-data", "entities-control"}
        names = [
            str(r["Properties"].get("TableName"))
            for r in template.find_resources("AWS::DynamoDB::GlobalTable").values()
        ]
        assert not any(n.endswith("-entities") for n in names)

    def test_data_table_indexes_are_sparse_keys_only(self, template):
        props = _tables(template)["entities-data"]["Properties"]
        gsis = {g["IndexName"]: g for g in props["GlobalSecondaryIndexes"]}
        assert set(gsis) == {name for name, _, _ in NeptuneGraph.ENTITIES_DATA_INDEXES}
        for name, pk, sk in NeptuneGraph.ENTITIES_DATA_INDEXES:
            assert gsis[name]["Projection"] == {"ProjectionType": "KEYS_ONLY"}
            assert [k["AttributeName"] for k in gsis[name]["KeySchema"]] == [pk, sk]

    def test_data_table_streams_new_images_only(self, template):
        props = _tables(template)["entities-data"]["Properties"]
        assert props["StreamSpecification"] == {"StreamViewType": "NEW_IMAGE"}
        assert "TimeToLiveSpecification" not in props

    def test_control_table_has_ttl_and_no_stream(self, template):
        props = _tables(template)["entities-control"]["Properties"]
        assert props["TimeToLiveSpecification"] == {"AttributeName": "ttl", "Enabled": True}
        assert "StreamSpecification" not in props
        assert [g["IndexName"] for g in props["GlobalSecondaryIndexes"]] == ["GSI_JOB"]

    def test_no_function_still_names_the_single_table(self, template):
        for res in template.find_resources("AWS::Lambda::Function").values():
            env = res["Properties"].get("Environment", {}).get("Variables", {})
            assert "ENTITIES_TABLE_NAME" not in env


def _replica(table: dict) -> dict:
    (replica,) = table["Properties"]["Replicas"]
    return replica


class TestConfig:
    def test_defaults(self, template):
        for t in _tables(template).values():
            assert t["DeletionPolicy"] == "Delete"
            assert _replica(t).get("DeletionProtectionEnabled") is False
            assert _replica(t)["PointInTimeRecoverySpecification"]["RecoveryPeriodInDays"] == 30

    def test_operator_retention_is_honoured_outside_prod(self):
        t = _synth(
            EntitiesConfig(
                storage=EntityStorageConfig(
                    removal_policy="retain", deletion_protection=True, pitr_recovery_days=7
                )
            )
        )
        for table in _tables(t).values():
            assert table["DeletionPolicy"] == "Retain"
            assert _replica(table)["DeletionProtectionEnabled"] is True
            assert _replica(table)["PointInTimeRecoverySpecification"]["RecoveryPeriodInDays"] == 7

    @pytest.mark.parametrize(
        "bad",
        [
            {"storage": {"pitr_recovery_days": 0}},
            {"storage": {"pitr_recovery_days": 36}},
            {"storage": {"removal_policy": "keep"}},
            {"trash": {"retention_days": 0}},
            {"trash": {"retention_days": 3651}},
            {"trash": {"sweep_interval_minutes": 4}},
            {"trash": {"sweep_interval_minutes": 60, "overdue_alarm_minutes": 60}},
            {"trash": {"stuck_alarm_minutes": 14}},
            {"trash": {"retention_days": "30"}},
            {"trash": {"unknown": 1}},
            {"other": {}},
        ],
    )
    def test_invalid_settings_fail(self, bad):
        with pytest.raises(ValidationError):
            EntitiesConfig.model_validate(bad)

    def test_trash_defaults(self):
        assert EntityTrashConfig().model_dump() == {
            "auto_purge_enabled": True,
            "retention_days": 30,
            "sweep_interval_minutes": 60,
            "overdue_alarm_minutes": 120,
            "stuck_alarm_minutes": 60,
        }


def test_infra_index_constants_match_the_key_module():
    """infra cannot import the layer, so it repeats the index tuples; they must agree."""
    path = REPO / "layers" / "shared-utilities" / "python" / "shared_utilities" / "entity_keys.py"
    spec = importlib.util.spec_from_file_location("_entity_keys_for_parity", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert NeptuneGraph.ENTITIES_DATA_INDEXES == module.DATA_INDEXES
    assert NeptuneGraph.ENTITIES_CONTROL_INDEXES == module.CONTROL_INDEXES


class TestActivityRelay:
    def _fn(self, template, handler):
        for res in template.find_resources("AWS::Lambda::Function").values():
            if (
                res["Properties"].get("Handler") == handler
                and "ACTIVITY_INDEX_NAME" in res["Properties"]["Environment"]["Variables"]
            ):
                return res
        raise AssertionError(handler)

    def test_stream_mapping_is_filtered_to_activity_inserts_with_a_failure_queue(self, template):
        mappings = [
            m["Properties"]
            for m in template.find_resources("AWS::Lambda::EventSourceMapping").values()
            if "StartingPosition" in m["Properties"]
            and m["Properties"].get("FilterCriteria")
            and "ACT#" in str(m["Properties"]["FilterCriteria"])
        ]
        assert len(mappings) == 1
        mapping = mappings[0]
        assert "INSERT" in str(mapping["FilterCriteria"])
        assert mapping["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
        assert mapping["BisectBatchOnFunctionError"] is True
        assert "OnFailure" in mapping["DestinationConfig"]

    def test_relay_and_sweeper_share_the_index_and_bus(self, template):
        for handler in ("handler.handler", "sweeper.handler"):
            env = self._fn(template, handler)["Properties"]["Environment"]["Variables"]
            assert env["ACTIVITY_INDEX_NAME"] == "entity-activity-0001"
            assert "EVENT_BUS_NAME" in env and "ENTITIES_DATA_TABLE_NAME" in env

    def test_sweeper_runs_on_a_schedule(self, template):
        rules = [
            r
            for r in template.find_resources("AWS::Events::Rule").values()
            if r["Properties"].get("ScheduleExpression") == "rate(5 minutes)"
        ]
        assert rules

    def test_pending_age_alarms_exist_for_both_sinks(self, template):
        names = {
            str(a["Properties"].get("MetricName"))
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
        }
        assert {"ActivityPendingOldestAge_event", "ActivityPendingOldestAge_index"} <= names

    def test_the_cursor_key_rotates_monthly(self, template):
        schedules = list(template.find_resources("AWS::SecretsManager::RotationSchedule").values())
        cursor = [r for r in schedules if "EntityCursorKey" in str(r["Properties"]["SecretId"])]
        assert len(cursor) == 1
        assert cursor[0]["Properties"]["RotationRules"]["ScheduleExpression"] == "rate(30 days)"

    def test_only_this_account_and_its_secret_may_invoke_the_rotation(self, template):
        perms = [
            r["Properties"]
            for r in template.find_resources("AWS::Lambda::Permission").values()
            if r["Properties"].get("Principal") == "secretsmanager.amazonaws.com"
        ]
        assert len(perms) == 1
        assert perms[0]["SourceAccount"] == "123456789012"
        source_arn = perms[0]["SourceArn"]
        assert set(source_arn) == {"Ref"}
        assert source_arn["Ref"].startswith("EntityCursorKey")

    def test_api_has_the_cursor_key_and_activity_index(self, template):
        secrets = template.find_resources("AWS::SecretsManager::Secret")
        assert any("cursor" in str(s["Properties"].get("Name", "")) for s in secrets.values())
        api = next(
            r
            for r in template.find_resources("AWS::Lambda::Function").values()
            if "ENTITY_CURSOR_SECRET_ARN" in r["Properties"]["Environment"]["Variables"]
        )
        assert (
            api["Properties"]["Environment"]["Variables"]["ACTIVITY_INDEX_NAME"]
            == "entity-activity-0001"
        )


def test_activity_index_is_outside_the_search_category_pattern():
    from constants import OpenSearch as Os

    assert not Os.INDEX_ENTITY_ACTIVITY.startswith("entities-")
    mapping = Os.ENTITY_ACTIVITY_TEMPLATE_BODY["template"]["mappings"]
    assert mapping["dynamic"] is False
    assert mapping["properties"]["occurredAt"]["type"] == "date"


class TestTrashPurge:
    def _rules(self, template):
        return list(template.find_resources("AWS::Events::Rule").values())

    def test_resumer_always_runs_and_the_sweeper_follows_config(self, template):
        actions = {
            str(t.get("Input"))
            for r in self._rules(template)
            for t in r["Properties"].get("Targets", [])
            if "Input" in t
        }
        assert any("purge-resume" in a for a in actions)
        assert any("purge-sweep" in a for a in actions)

    def test_purged_entities_lose_their_activity_documents(self, template):
        assert any(
            "EntityPurged" in str(r["Properties"].get("EventPattern"))
            for r in self._rules(template)
        )

    def test_api_knows_retention_and_the_worker(self, template):
        api = next(
            r
            for r in template.find_resources("AWS::Lambda::Function").values()
            if "ENTITY_CURSOR_SECRET_ARN" in r["Properties"]["Environment"]["Variables"]
        )
        env = api["Properties"]["Environment"]["Variables"]
        assert env["ENTITY_TRASH_RETENTION_DAYS"] == "30"
        assert env["ENTITY_PURGE_FUNCTION_NAME"].endswith("-identityerasurefn")

    def test_purge_alarms(self, template):
        names = {
            str(a["Properties"].get("MetricName"))
            for a in template.find_resources("AWS::CloudWatch::Alarm").values()
        }
        assert {"PurgeJobOldestDueSeconds", "TrashOldestOverdueSeconds"} <= names
