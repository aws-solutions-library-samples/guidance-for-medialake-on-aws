"""``ctx.state`` — the pipeline state store in the Python middleware."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from hypothesis import given, settings
from hypothesis import strategies as st
from medialake_node_core import state as st_mod
from medialake_node_core.errors import NodePermanentError, classify_error
from medialake_node_core.state import (
    DELETE,
    NO_CHANGE,
    StateAccessDenied,
    StateConflictExhausted,
    StateGroupRequired,
    StateKindMismatch,
    StateNotEnabled,
    StateRevisionConflict,
    StateStore,
    StateTooLarge,
    StateUnavailable,
)
from moto import mock_aws

REGION = "us-east-1"
TABLE = "mlake-dev-pipeline-trigger-state"
BUCKET = "mlake-dev-pipeline-data"
TENANT, PIPELINE = "tenant-a", "pipe-1"
VECTORS = Path(__file__).resolve().parents[3] / "contracts" / "pipeline-state" / "key-vectors.json"


def _block(**over: Any) -> dict[str, Any]:
    block = {
        "table": TABLE,
        "tenant_id": TENANT,
        "pipeline_id": PIPELINE,
        "partitions": 8,
        "grouped": True,
        "ns": "e1",
        "scopes": {
            "pipeline": {"ttl_days": 30, "max_bytes": 4 * 1024 * 1024},
            "step": {"ttl_days": 30, "max_bytes": 4 * 1024 * 1024},
            "execution": {"ttl_days": 2, "max_bytes": 1024 * 1024},
        },
        "slots": {
            "hour": {"name": "hour", "access": "read_write", "sensitive": False},
            "names": {"name": "names-doc", "access": "read", "sensitive": False},
            "counts": {"name": "counts", "access": "read_write", "sensitive": False},
        },
        "step": {"access": "read_write", "schema_version": 1, "sensitive": True},
        "execution": {"access": "read_write"},
        "trigger": {"access": "read"},
        "overflow_bucket": BUCKET,
        "overflow_prefix": f"pipeline-state/{TENANT}/{PIPELINE}/",
    }
    block.update(over)
    return block


@pytest.fixture
def aws():
    with mock_aws():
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
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET)
        yield ddb.Table(TABLE), s3


def _store(aws, *, group: str = "01a1d51f5cab_9b7c045a44bd", block=None, **kw) -> StateStore:
    table, s3 = aws
    return StateStore(
        _block() if block is None else block,
        run_group=group,
        ctx_tenant_id=kw.pop("tenant", TENANT),
        execution_id="exec-1",
        instance_id="n_advance",
        node_id="live-hour-advance-prepare",
        version="1.0.0",
        node_run_id=kw.pop("node_run_id", "nr-1"),
        subject_asset_ids=["01a1d51f5cab_9b7c045a44bd"],
        trigger_instance_ids=["n_trigger1"],
        table=table,
        s3_client=s3,
    )


# -- keys -------------------------------------------------------------------


def test_keys_match_the_shared_vectors():
    doc = json.loads(VECTORS.read_text())
    for v in doc["vectors"]:
        gk = st_mod.encode_group(v["group"]) if v["scope"] != "execution" else ""
        key = st_mod.state_key(
            tenant_id=v["tenant_id"],
            pipeline_id=v["pipeline_id"],
            partitions=v["partitions"],
            scope=v["scope"],
            ns=v["ns"],
            gk=gk or "_",
            instance_id=v["instance_id"],
            execution_id=v["execution_id"],
            name=v["name"],
        )
        assert gk == v["expected"]["gk"]
        assert key == {"PK": v["expected"]["PK"], "SK": v["expected"]["SK"]}
        assert (
            st_mod.overflow_key(
                v["tenant_id"], v["pipeline_id"], v["scope"], key["SK"], v["revision"], v["nonce"]
            )
            == v["expected"]["overflow_key"]
        )


# -- operations -------------------------------------------------------------


def test_put_get_delete_round_trip(aws):
    store = _store(aws)
    scope = store.pipeline()
    assert scope.get("hour") is None
    written = scope.put("hour", {"segments": [1, 2]}, expected_revision=0)
    assert written.revision == 1
    doc = scope.get("hour")
    assert doc is not None and doc.value == {"segments": [1, 2]} and doc.revision == 1
    assert doc.writer["node_run_id"] == "nr-1"
    with pytest.raises(StateRevisionConflict) as conflict:
        scope.put("hour", {}, expected_revision=0)
    assert conflict.value.found == 1
    scope.delete("hour", expected_revision=1)
    assert scope.get("hour") is None
    scope.delete("hour", expected_revision=0)  # absent + 0 succeeds
    assert [w["revision"] for w in store.writes] == [1, 0, 0]


def test_slots_map_to_document_names_and_read_slots_refuse_writes(aws):
    table, _ = aws
    store = _store(aws)
    with pytest.raises(StateAccessDenied):
        store.pipeline().put("names", {}, expected_revision=0)
    with pytest.raises(StateAccessDenied):
        store.pipeline().get("undeclared")
    store.pipeline().put("hour", {"a": 1}, expected_revision=0)
    names = [i["name"] for i in table.scan()["Items"]]
    assert names == ["hour"]


def test_update_reapplies_on_conflict(aws):
    store = _store(aws)
    scope = store.pipeline()
    scope.put("hour", {"n": 1}, expected_revision=0)
    calls = {"n": 0}

    def bump(value):
        calls["n"] += 1
        if calls["n"] == 1:
            # A concurrent writer moves the row between our read and our write.
            _store(aws, node_run_id="nr-2").pipeline().put("hour", {"n": 10}, expected_revision=1)
        return {"n": value["n"] + 1}

    doc = scope.update("hour", bump)
    assert doc is not None and doc.value == {"n": 11} and doc.revision == 3
    assert scope.update("hour", lambda v: NO_CHANGE).revision == 3
    assert scope.update("hour", lambda v: DELETE) is None
    assert scope.get("hour") is None


def test_update_gives_up_after_its_attempts(aws, monkeypatch):
    scope = _store(aws).pipeline()
    scope.put("hour", {"n": 1}, expected_revision=0)

    def always_conflict(*_a, **_k):
        raise StateRevisionConflict("pipeline", "hour", 1, 2)

    monkeypatch.setattr(scope, "put", always_conflict)
    with pytest.raises(StateConflictExhausted):
        scope.update("hour", lambda v: {"n": 2}, max_attempts=3)


def test_counters_never_conflict_and_kinds_do_not_mix(aws):
    scope = _store(aws).pipeline()
    assert scope.increment("counts", "windows") == 1
    assert scope.increment("counts", "windows", by=4) == 5
    doc = scope.get("counts")
    assert doc is not None and doc.kind == "counter" and doc.value == {"windows": 5}
    assert doc.revision == 2
    with pytest.raises(StateKindMismatch):
        scope.put("counts", {"x": 1}, expected_revision=2)
    scope.put("hour", {"x": 1}, expected_revision=0)
    with pytest.raises(StateKindMismatch):
        scope.increment("hour", "x")


def test_list_and_groups(aws):
    for i in range(3):
        _store(aws, group=f"g{i}").pipeline().put("hour", {"i": i}, expected_revision=0)
    store = _store(aws, group="g0")
    entries, _ = store.pipeline().list()
    assert [e["name"] for e in entries] == ["hour"]
    seen: list[str] = []
    cursor = None
    while True:
        groups, cursor = store.pipeline_groups(limit=1, cursor=cursor)
        seen += [g["gk"] for g in groups]
        if cursor is None:
            break
    assert sorted(seen) == ["g0", "g1", "g2"]


def test_step_and_execution_scopes(aws):
    store = _store(aws)
    store.step().put("carry", {"tail": 3}, expected_revision=0)
    store.execution().put("found", {"n": 1}, expected_revision=0)
    assert store.step().get("carry").value == {"tail": 3}
    assert store.execution().get("found").value == {"n": 1}
    other = _store(aws, group="other-group")
    assert other.step().get("carry") is None  # step state is per group
    assert other.execution().get("found").value == {"n": 1}  # execution scope has no group


def test_step_schema_change_reads_absent_and_the_next_write_replaces(aws):
    _store(aws).step().put("carry", {"v": 1}, expected_revision=0)
    newer = _store(aws, block=_block(step={"access": "read_write", "schema_version": 2}))
    scope = newer.step()
    assert scope.get("carry") is None
    doc = scope.put("carry", {"v": 2}, expected_revision=0)
    assert doc.revision == 2  # the revision continues


def test_expired_rows_read_as_absent(aws):
    table, _ = aws
    scope = _store(aws).pipeline()
    scope.put("hour", {"old": True}, expected_revision=0)
    (item,) = table.scan()["Items"]
    table.update_item(
        Key={"PK": item["PK"], "SK": item["SK"]},
        UpdateExpression="SET #t = :t",
        ExpressionAttributeNames={"#t": "ttl"},
        ExpressionAttributeValues={":t": int(time.time()) - 10},
    )
    assert scope.get("hour") is None
    assert scope.put("hour", {"new": True}, expected_revision=0).revision == 2


# -- refusals before any AWS call --------------------------------------------


def test_not_enabled_and_tenant_mismatch_and_undeclared(aws):
    with pytest.raises(StateNotEnabled):
        _store(aws, block={}).pipeline()
    with pytest.raises(StateAccessDenied):
        _store(aws, tenant="tenant-b").pipeline()
    with pytest.raises(StateAccessDenied):
        _store(aws, block=_block(execution=None)).execution()
    with pytest.raises(StateAccessDenied):
        _store(aws, block=_block(scopes={"pipeline": {"ttl_days": 1, "max_bytes": 1024}})).step()


def test_groupless_start_needs_an_explicit_group(aws):
    store = _store(aws, group="")
    with pytest.raises(StateGroupRequired):
        store.pipeline()
    store.pipeline(group="hour-asset").put("hour", {"a": 1}, expected_revision=0)
    ungrouped = _store(aws, group="", block=_block(grouped=False))
    ungrouped.pipeline().put("hour", {"shared": True}, expected_revision=0)


def test_too_large(aws):
    scope = _store(
        aws, block=_block(scopes={"pipeline": {"ttl_days": 1, "max_bytes": 1024}})
    ).pipeline()
    with pytest.raises(StateTooLarge):
        scope.put("hour", {"x": "y" * 2000}, expected_revision=0)


# -- overflow ---------------------------------------------------------------


def _big(n: int = 140_000) -> dict[str, Any]:
    return {"blob": "z" * n}


def test_overflow_round_trip_and_previous_body_deleted(aws):
    table, s3 = aws
    scope = _store(aws).pipeline()
    scope.put("hour", _big(), expected_revision=0)
    (item,) = table.scan()["Items"]
    assert "doc" not in item and item["overflow_uri"].startswith(f"s3://{BUCKET}/pipeline-state/")
    assert scope.get("hour").value == _big()
    scope.put("hour", _big(150_000), expected_revision=1)
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
    assert len(keys) == 1 and "/2-" in keys[0]
    assert scope.get("hour").value == _big(150_000)


def test_overflow_conflict_deletes_the_losers_body(aws):
    _table, s3 = aws
    scope = _store(aws).pipeline()
    scope.put("hour", _big(), expected_revision=0)
    loser = _store(aws, node_run_id="nr-loser").pipeline()
    with pytest.raises(StateRevisionConflict):
        loser.put("hour", _big(), expected_revision=0)
    keys = [o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])]
    assert len(keys) == 1 and "nr-loser" not in keys[0]


@pytest.mark.parametrize("code", ["NoSuchKey", "AccessDenied"])
def test_a_missing_body_is_reread_once(aws, code):
    _table, s3 = aws
    scope = _store(aws).pipeline()
    scope.put("hour", _big(), expected_revision=0)
    real_get = s3.get_object
    failures = {"n": 0}

    def flaky(**kwargs):
        if failures["n"] == 0:
            failures["n"] += 1
            raise ClientError({"Error": {"Code": code, "Message": "x"}}, "GetObject")
        return real_get(**kwargs)

    scope._store._s3 = MagicMock(get_object=flaky)
    assert scope.get("hour").value == _big()


@pytest.mark.parametrize(
    ("code", "error"), [("NoSuchKey", StateUnavailable), ("AccessDenied", NodePermanentError)]
)
def test_a_body_missing_twice_raises(aws, code, error):
    scope = _store(aws).pipeline()
    scope.put("hour", _big(), expected_revision=0)

    def gone(**_kwargs):
        raise ClientError({"Error": {"Code": code, "Message": "x"}}, "GetObject")

    scope._store._s3 = MagicMock(get_object=gone)
    with pytest.raises(error):
        scope.get("hour")


def test_checksum_mismatch_is_unavailable(aws):
    table, s3 = aws
    scope = _store(aws).pipeline()
    scope.put("hour", _big(), expected_revision=0)
    (item,) = table.scan()["Items"]
    bucket, _, key = item["overflow_uri"][len("s3://") :].partition("/")
    s3.put_object(Bucket=bucket, Key=key, Body=b'{"tampered": true}')
    with pytest.raises(StateUnavailable):
        scope.get("hour")


# -- trigger state and errors ------------------------------------------------


def test_trigger_state_is_read_only(aws):
    table, _ = aws
    table.put_item(
        Item={
            "PK": f"TENANT#{TENANT}#PIPE#{PIPELINE}#TRIG",
            "SK": "TS#n_trigger1#01a1d51f5cab_9b7c045a44bd",
            "status": "started",
        }
    )
    reader = _store(aws).trigger()
    assert reader.get()["status"] == "started"
    rows, _ = reader.list()
    assert len(rows) == 1
    with pytest.raises(StateAccessDenied):
        _store(aws, block=_block(trigger=None)).trigger()


@pytest.mark.parametrize(
    ("code", "counted"),
    [
        ("ProvisionedThroughputExceededException", 1),
        ("ThrottlingException", 1),
        ("RequestLimitExceeded", 1),
        ("InternalServerError", 0),
        ("ServiceUnavailable", 0),
    ],
)
def test_every_throttle_counts_as_throttled_and_a_5xx_does_not(aws, code, counted):
    """Capacity measurement uses on this metric, so an on-demand throttle must count."""
    store = _store(aws)

    def failing(**_kw):
        raise ClientError({"Error": {"Code": code, "Message": "x"}}, "GetItem")

    store._table = MagicMock(get_item=failing)
    with pytest.raises(StateUnavailable):
        store.pipeline().get("hour")
    assert store.counters.get("PipelineStateThrottled", 0) == counted


def test_throttling_is_unavailable_and_iam_denial_is_permanent(aws):
    store = _store(aws)

    def throttled(**_kw):
        raise ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
            "GetItem",
        )

    def denied(**_kw):
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "x"}}, "GetItem")

    store._table = MagicMock(get_item=throttled)
    with pytest.raises(StateUnavailable):
        store.pipeline().get("hour")
    assert store.counters["PipelineStateThrottled"] == 1
    store._table = MagicMock(get_item=denied)
    with pytest.raises(NodePermanentError):
        store.pipeline().get("hour")


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (StateRevisionConflict("pipeline", "hour", 1, 2), "NodeTransientError"),
        (StateConflictExhausted("x"), "NodeThrottledError"),
        (StateAccessDenied("x"), "NodeContractError"),
        (StateGroupRequired("x"), "NodeContractError"),
        (StateNotEnabled("x"), "NodeContractError"),
        (StateKindMismatch("x"), "NodeContractError"),
        (StateTooLarge("x"), "NodePermanentError"),
        (StateUnavailable("x"), "NodeTransientError"),
    ],
)
def test_error_classes(exc, expected):
    cls, classified = classify_error(exc)
    assert classified and cls.__name__ == expected


# -- property: commutative updates converge ----------------------------------


@settings(max_examples=15, deadline=None)
@given(st.lists(st.integers(min_value=1, max_value=50), min_size=2, max_size=6))
def test_interleaved_commutative_updates_all_apply(increments):
    with mock_aws():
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
        aws = (ddb.Table(TABLE), boto3.client("s3", region_name=REGION))
        stores = [_store(aws, node_run_id=f"nr-{i}") for i in range(len(increments))]

        def run(i: int) -> None:
            first = {"call": True}

            def fn(value):
                # Writer i+1 runs to completion between writer i's read and its
                # write, so writer i conflicts and must re-apply on the fresh value.
                if first["call"] and i + 1 < len(stores):
                    first["call"] = False
                    run(i + 1)
                return {"n": (value or {}).get("n", 0) + increments[i]}

            stores[i].pipeline().update("hour", fn, max_attempts=20)

        run(0)
        final = _store(aws).pipeline().get("hour")
        assert final is not None and final.value["n"] == sum(increments)
