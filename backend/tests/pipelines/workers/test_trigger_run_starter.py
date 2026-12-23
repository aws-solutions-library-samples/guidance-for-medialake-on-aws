"""Who started a run: which starts name a person, and that the name is on the execution row
before the run starts (design: pipeline-run-as). The authorizer decides whose collections a
node reaches from this row, so a wrong or late value is an access bug, not a display one.
"""

from __future__ import annotations

from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

from pipelines.workers.trigger import handler as h

TABLE = "trigger-run-starter-executions"
API_START = {"source": "media-lake.pipelines", "detail-type": "PipelineTriggerRequested"}
ASSET_EVENT = {"source": "media-lake.assets", "detail-type": "AssetCreated"}


def _starter(event, detail, parent=""):
    return h._recorded_run_starter(event, detail, parent_execution_id=parent)


class TestWhichStartsNameAPerson:
    def test_a_manual_run_names_the_caller(self):
        assert _starter(API_START, {"triggered_by": "u1"}) == "u1"

    def test_an_agent_run_names_the_user_it_runs_for(self):
        assert _starter(API_START, {"initiator_user_id": "u2", "triggered_by": "x"}) == "u2"

    def test_a_run_group_and_a_rerun_name_the_person_on_any_event(self):
        assert _starter(ASSET_EVENT, {"run_group_id": "g1", "triggered_by": "u3"}) == "u3"
        assert _starter(ASSET_EVENT, {"re_driven_from": "e0", "triggered_by": "u4"}) == "u4"

    def test_an_asset_event_names_nobody_even_when_it_carries_the_field(self):
        assert _starter(ASSET_EVENT, {"triggered_by": "u1", "initiator_user_id": "u1"}) == ""

    def test_a_child_of_an_invoke_pipeline_step_names_nobody(self):
        assert _starter(API_START, {"triggered_by": "u1"}, parent="parent-exec") == ""

    def test_an_api_start_with_no_user_names_nobody(self):
        assert _starter(API_START, {"triggered_by": "  "}) == ""
        assert _starter(API_START, {}) == ""


def _table():
    ddb = boto3.resource("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName=TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )
    return ddb.Table(TABLE)


def _row(table, execution_id="e1"):
    return table.get_item(Key={"PK": "TENANT#t1", "SK": f"EXEC#{execution_id}"}).get("Item", {})


class TestTheRowWrite:
    @patch("pipelines.workers.trigger.handler.EXECUTIONS_TABLE", TABLE)
    def test_it_writes_the_starter_and_the_identity_keys(self):
        with mock_aws():
            table = _table()
            h._record_run_starter("t1", "e1", "p1", "u1")
            row = _row(table)
            assert row["started_by_user_id"] == "u1"
            assert (row["pipeline_id"], row["tenant_id"], row["execution_id"]) == ("p1", "t1", "e1")

    @patch("pipelines.workers.trigger.handler.EXECUTIONS_TABLE", TABLE)
    def test_a_redelivery_cannot_replace_the_starter(self):
        with mock_aws():
            table = _table()
            h._record_run_starter("t1", "e1", "p1", "u1")
            h._record_run_starter("t1", "e1", "p1", "someone-else")
            assert _row(table)["started_by_user_id"] == "u1"

    @patch("pipelines.workers.trigger.handler.EXECUTIONS_TABLE", TABLE)
    def test_the_later_stamp_keeps_the_starter(self):
        with mock_aws():
            table = _table()
            h._record_run_starter("t1", "e1", "p1", "u1")
            h._stamp_execution_attributes("t1", "e1", "p1", correlation_id="c")
            row = _row(table)
            assert row["started_by_user_id"] == "u1" and row["correlation_id"] == "c"

    @patch("pipelines.workers.trigger.handler.EXECUTIONS_TABLE", "")
    def test_no_table_is_an_error_not_a_silent_skip(self):
        with pytest.raises(RuntimeError):
            h._record_run_starter("t1", "e1", "p1", "u1")


def test_the_starter_is_recorded_before_the_start_and_inside_its_failure_handling():
    """Read from the source: the write sits in the same ``try`` as ``_start_execution`` and
    before it, so a failed write releases admission and never leaves a started run with no
    starter on its row."""
    import inspect

    source = inspect.getsource(h._process_record)
    record = source.index("_record_run_starter(")
    start = source.index("execution_arn = _start_execution(")
    guard = source.rindex("try:", 0, record)
    assert record < start
    assert "try:" not in source[guard + 4 : start]
