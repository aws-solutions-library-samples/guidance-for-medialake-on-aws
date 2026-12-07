"""The fan-out item event contract shared by the node and the trigger worker."""

from __future__ import annotations

from shared_utilities.fan_out_events import (
    FANOUT_DETAIL_TYPE,
    FANOUT_SOURCE,
    RESERVED_DETAIL_KEYS,
    fan_out_execution_name,
    fan_out_params,
    is_fan_out_event,
    sanitize_fan_out_detail,
)


def test_a_dedicated_source_never_the_async_job_one() -> None:
    assert FANOUT_SOURCE == "media-lake.fanout"
    assert FANOUT_SOURCE != "media-lake.nodes"
    assert is_fan_out_event({"source": FANOUT_SOURCE, "detail-type": FANOUT_DETAIL_TYPE})
    assert not is_fan_out_event({"source": "media-lake.nodes", "detail-type": FANOUT_DETAIL_TYPE})
    assert not is_fan_out_event(
        {"source": FANOUT_SOURCE, "detail-type": "NodeExternalJobCompleted"}
    )


def test_every_start_directive_is_removed() -> None:
    detail = {key: "x" for key in RESERVED_DETAIL_KEYS} | {"asset_id": "a", "item": {}}
    assert sanitize_fan_out_detail(detail) == {"asset_id": "a", "item": {}}
    assert {"envelope", "execution_name", "state_machine_arn_override"} <= RESERVED_DETAIL_KEYS


def test_params_carry_the_item_and_its_origin() -> None:
    params = fan_out_params(
        {"item": {"s": 1}, "topic": "t", "fan_out_index": 0, "fan_out_group_id": "g", "other": 1}
    )
    assert params == {
        "item": {"s": 1},
        "fan_out": {"topic": "t", "fan_out_group_id": "g", "fan_out_index": 0},
    }
    assert fan_out_params({"item": "not a dict"})["item"] == {}


def test_execution_name_is_per_pipeline_and_item() -> None:
    a = fan_out_execution_name("pipe-1", "g:0")
    assert a == fan_out_execution_name("pipe-1", "g:0")
    assert a != fan_out_execution_name("pipe-1", "g:1")
    assert a != fan_out_execution_name("pipe-2", "g:0")
    assert a.startswith("pipe-1-fo-") and len(a) <= 80
