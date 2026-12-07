"""Pipeline state keys against the shared vectors (spec pipeline-state-live-entities).

The Python and JS node middlewares assert the same file. If a vector fails here the
key of every deployed state row changed: a contract change, not a test to update.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from domain import state_keys as k

_VECTORS = Path(__file__).resolve().parents[4] / "contracts" / "pipeline-state" / "key-vectors.json"


def _doc() -> dict:
    return json.loads(_VECTORS.read_text(encoding="utf-8"))


def _vectors() -> list[dict]:
    return _doc()["vectors"]


def test_vectors_cover_the_required_group_encodings():
    groups = {v["group"]: v["expected"]["gk"] for v in _vectors() if v["scope"] == "pipeline"}
    assert groups["01a1d51f5cab_9b7c045a44bd"] == "01a1d51f5cab_9b7c045a44bd"  # raw
    assert groups["_"].startswith("~")  # hashed: can never meet the sentinel
    assert groups[""] == "_"  # the sentinel
    assert groups["a" * 129].startswith("~")
    assert groups["has#hash"].startswith("~")
    assert groups["a" * 128] == "a" * 128


@pytest.mark.parametrize("index", range(len(_vectors())))
def test_vector(index: int):
    v = _vectors()[index]
    gk = k.encode_group(v["group"]) if v["scope"] != "execution" else ""
    key = k.state_key(
        tenant_id=v["tenant_id"],
        pipeline_id=v["pipeline_id"],
        partitions=v["partitions"],
        scope=v["scope"],
        ns=v["ns"],
        gk=gk or k.SENTINEL_GROUP,
        instance_id=v["instance_id"],
        execution_id=v["execution_id"],
        name=v["name"],
    )
    expected = v["expected"]
    assert gk == expected["gk"]
    shard_input = v["execution_id"] if v["scope"] == "execution" else gk
    assert k.shard_for(shard_input, v["partitions"]) == expected["shard"]
    assert key == {"PK": expected["PK"], "SK": expected["SK"]}
    assert (
        k.overflow_key(
            v["tenant_id"], v["pipeline_id"], v["scope"], key["SK"], v["revision"], v["nonce"]
        )
        == expected["overflow_key"]
    )


def test_trigger_vector():
    t = _doc()["trigger"]
    e = t["expected"]
    assert k.trigger_pk(t["tenant_id"], t["pipeline_id"]) == e["PK"]
    assert k.trigger_sk(t["trigger_instance_id"], t["asset_id"]) == e["SK"]
    assert k.single_flight_sk(k.encode_group(t["asset_id"])) == e["single_flight_SK"]
    assert k.open_pk(t["pipeline_id"]) == e["open_pk"]
    assert k.open_sk(t["updated_at"], t["pipeline_id"]) == e["open_sk"]
    assert k.state_pks(t["tenant_id"], t["pipeline_id"], 16) == e["state_pks_16"]


def test_no_encoded_group_contains_the_separator():
    for raw in ("a#b", "#", "x" * 600, "ok-1", "_"):
        assert "#" not in k.encode_group(raw)


def test_namespace():
    assert k.namespace(3) == "e3"
    assert k.namespace(3, test=True) == "t3"
