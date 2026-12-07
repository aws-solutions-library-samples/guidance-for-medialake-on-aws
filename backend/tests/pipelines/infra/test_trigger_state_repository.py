"""Trigger-state repository: optimistic revision is what serialises racing deliveries."""

from __future__ import annotations

import boto3
import pytest
from domain.trigger_conditions import Observation, TriggerState, TriggerStatus
from infra.trigger_state_repository import RevisionConflict, TriggerStateRepository
from moto import mock_aws

REGION = "us-east-1"
TABLE = "mlake-dev-pipeline-trigger-state"


def _make_table():
    ddb = boto3.resource("dynamodb", region_name=REGION)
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
    return ddb


def _state(**over) -> TriggerState:
    base = {
        "tenant_id": "t-1",
        "pipeline_id": "pipe-1",
        "trigger_instance_id": "n_t",
        "asset_id": "a-1",
        "fingerprint": "fp",
    }
    return TriggerState(**{**base, **over})


@mock_aws
def test_get_returns_fresh_pending_state_when_absent():
    ddb = _make_table()
    repo = TriggerStateRepository(TABLE, dynamodb_resource=ddb)
    s = repo.get("t-1", "pipe-1", "n_t", "a-1", fingerprint="fp")
    assert s.status is TriggerStatus.PENDING
    assert s.revision == 0
    assert s.observed == {}


@mock_aws
def test_put_then_get_round_trips_every_field():
    ddb = _make_table()
    repo = TriggerStateRepository(TABLE, dynamodb_resource=ddb)
    s = _state(
        observed={
            "proxy": Observation(id="rep-1", version=2, content_hash="h", derived_from="src")
        },
        status=TriggerStatus.ELIGIBLE,
        generation="g" * 64,
        execution_name="pipe-1-a-1-gggggggggggggggg",
        attempts=1,
    )
    written = repo.put(s, now_epoch=1_700_000_000)
    assert written.revision == 1
    back = repo.get("t-1", "pipe-1", "n_t", "a-1", fingerprint="fp")
    assert back.revision == 1
    assert back.status is TriggerStatus.ELIGIBLE
    assert back.observed["proxy"] == s.observed["proxy"]
    assert back.execution_name == s.execution_name
    item = ddb.Table(TABLE).get_item(Key=repo.key(s))["Item"]
    assert item["ttl"] == 1_700_000_000 + 90 * 24 * 3600
    assert item["type"] == "TRIGGER_STATE"


@mock_aws
def test_first_write_refuses_when_row_already_exists():
    """Two deliveries both read 'absent' (revision 0); only one may create."""
    ddb = _make_table()
    repo = TriggerStateRepository(TABLE, dynamodb_resource=ddb)
    repo.put(_state(), now_epoch=1)
    with pytest.raises(RevisionConflict):
        repo.put(_state(), now_epoch=1)  # still revision 0 → attribute_not_exists fails


@mock_aws
def test_stale_revision_is_refused():
    ddb = _make_table()
    repo = TriggerStateRepository(TABLE, dynamodb_resource=ddb)
    v1 = repo.put(_state(), now_epoch=1)  # revision 1
    repo.put(v1, now_epoch=2)  # revision 2
    with pytest.raises(RevisionConflict):
        repo.put(v1, now_epoch=3)  # v1 still says revision 1 → refused


@mock_aws
def test_requires_table_name():
    with pytest.raises(ValueError):
        TriggerStateRepository("")


def test_key_names_the_pipeline_in_the_partition():
    """LeadingKeys conditions only on the partition key, so it must name the pipeline."""
    assert TriggerStateRepository.key_for("t-1", "pipe-1", "n_t", "a-1") == {
        "PK": "TENANT#t-1#PIPE#pipe-1#TRIG",
        "SK": "TS#n_t#a-1",
    }


@mock_aws
def test_open_index_attributes_follow_the_status():
    """A row with a start still to make is in the sparse OPEN index; a started row is not."""
    from domain.state_keys import open_pk

    ddb = _make_table()
    repo = TriggerStateRepository(TABLE, dynamodb_resource=ddb)
    pending = repo.put(_state(status=TriggerStatus.ELIGIBLE), now_epoch=1)
    item = ddb.Table(TABLE).get_item(Key=repo.key(pending))["Item"]
    assert item["open_pk"] == open_pk("pipe-1")
    assert item["open_sk"].endswith("#pipe-1")
    assert item["open_sk"].startswith(item["updated_at"])

    from dataclasses import replace

    repo.put(replace(pending, status=TriggerStatus.STARTED), now_epoch=2)
    item = ddb.Table(TABLE).get_item(Key=repo.key(pending))["Item"]
    assert "open_pk" not in item
    assert "open_sk" not in item


@mock_aws
def test_single_flight_row_is_claimed_once_per_revision():
    ddb = _make_table()
    repo = TriggerStateRepository(TABLE, dynamodb_resource=ddb)
    row = repo.get_single_flight("t-1", "pipe-1", "hour-1")
    assert row.revision == 0
    claimed = repo.put_single_flight(
        "t-1", "pipe-1", row, execution_name="exec-a", now_epoch=1_000, hold_budget_seconds=600
    )
    assert claimed.revision == 1
    with pytest.raises(RevisionConflict):
        repo.put_single_flight(
            "t-1", "pipe-1", row, execution_name="exec-b", now_epoch=1_001, hold_budget_seconds=600
        )
    back = repo.get_single_flight("t-1", "pipe-1", "hour-1")
    assert back.execution_name == "exec-a"
    assert back.started_at == 1_000
    item = ddb.Table(TABLE).get_item(Key={"PK": "TENANT#t-1#PIPE#pipe-1#TRIG", "SK": "SF#hour-1"})[
        "Item"
    ]
    assert item["ttl"] == 1_000 + 600 + 24 * 3600
    assert item["type"] == "SINGLE_FLIGHT"


@mock_aws
def test_single_flight_waiter_is_set_conditionally_and_kept_or_cleared_on_claim():
    ddb = _make_table()
    repo = TriggerStateRepository(TABLE, dynamodb_resource=ddb)
    row = repo.put_single_flight(
        "t-1",
        "pipe-1",
        repo.get_single_flight("t-1", "pipe-1", "hour-1"),
        execution_name="exec-a",
        now_epoch=1_000,
        hold_budget_seconds=600,
    )
    with pytest.raises(RevisionConflict):
        repo.set_waiter(
            "t-1",
            "pipe-1",
            repo.get_single_flight("t-1", "pipe-1", "absent"),
            waiter_execution="exec-b",
            waiter_sticky=False,
        )
    waited = repo.set_waiter("t-1", "pipe-1", row, waiter_execution="exec-b", waiter_sticky=True)
    assert waited.revision == row.revision + 1
    with pytest.raises(RevisionConflict):
        repo.set_waiter("t-1", "pipe-1", row, waiter_execution="exec-c", waiter_sticky=False)
    back = repo.get_single_flight("t-1", "pipe-1", "hour-1")
    assert (back.waiter_execution, back.waiter_sticky, back.revision) == ("exec-b", True, 2)
    # A claim that keeps the waiter carries it; one without drops it.
    kept = repo.put_single_flight(
        "t-1",
        "pipe-1",
        back,
        execution_name="exec-c",
        now_epoch=1_100,
        hold_budget_seconds=600,
        waiter_execution="exec-b",
        waiter_sticky=True,
    )
    assert repo.get_single_flight("t-1", "pipe-1", "hour-1").waiter_execution == "exec-b"
    repo.put_single_flight(
        "t-1", "pipe-1", kept, execution_name="exec-b", now_epoch=1_200, hold_budget_seconds=600
    )
    assert repo.get_single_flight("t-1", "pipe-1", "hour-1").waiter_execution == ""
    cleared = repo.get_single_flight("t-1", "pipe-1", "hour-1")
    repo.set_waiter("t-1", "pipe-1", cleared, waiter_execution="exec-d", waiter_sticky=False)
    repo.set_waiter(
        "t-1",
        "pipe-1",
        repo.get_single_flight("t-1", "pipe-1", "hour-1"),
        waiter_execution="",
        waiter_sticky=False,
    )
    assert repo.get_single_flight("t-1", "pipe-1", "hour-1").waiter_execution == ""
