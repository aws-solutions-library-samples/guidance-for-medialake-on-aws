"""The store-clock settings (1.2.0): how the store stamps media time.

``storeClock`` (``tai``, the TAMS standard, or ``utc``) and ``clockOffsetSeconds`` are the
connector's settings. The worker records them on every watched source's state row at
registration and again on every tick, because the TAMS pipelines' nodes cut the hours
and write the timeline's clock from that row.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from config import ConfigError, settings_from
from handler import answer
from shared_utilities.tams import rendition_fixtures as rf
from state import load_state

from tests._live import Publisher, muxed, registered, watch
from tests._store import PK

W = rf.W
RECONCILE = {"action": "reconcile", "sourceRef": W, "origin": "tick"}
TEMPLATE = yaml.safe_load((Path(__file__).resolve().parents[1] / "template.yaml").read_text())


def _config(**settings) -> str:
    return json.dumps({"integrationId": "int-1", **settings})


def test_the_template_declares_the_two_settings():
    params = {p["name"]: p for p in TEMPLATE["parameters"]}
    clock = params["storeClock"]
    assert clock["type"] == "select" and clock["default"] == "tai"
    assert [o["value"] for o in clock["options"]] == ["tai", "utc"]
    offset = params["clockOffsetSeconds"]
    assert (offset["type"], offset["min"], offset["max"], offset["default"]) == (
        "number",
        -86400,
        86400,
        0,
    )
    # Seconds may be a fraction: the stamps of a store trail the picture by any amount.
    assert "integer" not in offset
    # Both can be changed on a connector that exists.
    assert not {"storeClock", "clockOffsetSeconds"} & set(TEMPLATE["immutable_parameters"])


def test_the_settings_default_to_the_tams_standard():
    settings = settings_from({"integrationId": "i"})
    assert (settings.store_clock, settings.clock_kind) == ("tai", "epoch_tai")
    assert settings.clock_offset_seconds == 0.0


def test_a_utc_store_with_an_offset():
    settings = settings_from({"integrationId": "i", "storeClock": "utc", "clockOffsetSeconds": -9})
    assert (settings.clock_kind, settings.clock_offset_seconds) == ("epoch_utc", -9.0)
    assert (
        settings_from({"integrationId": "i", "clockOffsetSeconds": 2.5}).clock_offset_seconds == 2.5
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"storeClock": "gps"},
        {"storeClock": "epoch_utc"},
        {"clockOffsetSeconds": "9"},
        {"clockOffsetSeconds": True},
        {"clockOffsetSeconds": 86401},
        {"clockOffsetSeconds": -86401},
    ],
)
def test_bad_clock_settings_are_refused(bad):
    with pytest.raises(ConfigError):
        settings_from({"integrationId": "i", **bad})


def test_registration_records_the_connectors_clock(table, make_worker, clock):
    clock.now = rf.NOW
    store, source = muxed()
    watch(table, source)
    worker = make_worker(
        store, publisher=Publisher(), config=_config(storeClock="utc", clockOffsetSeconds=1.5)
    )

    assert answer(worker, {"action": "observe", "sourceRef": source})["ok"]

    state = load_state(table, PK, source)
    assert (state.clock, state.clock_offset_seconds) == ("epoch_utc", 1.5)


def test_a_tick_brings_a_changed_setting_to_a_source_already_watched(table, make_worker, clock):
    clock.now = rf.NOW
    store, _ = muxed(10)
    watch(table, W)
    registered(table, W)
    before = load_state(table, PK, W)
    assert before.clock_offset_seconds is None  # a row no 1.2.0 tick has stamped

    worker = make_worker(
        store, publisher=Publisher(), config=_config(storeClock="utc", clockOffsetSeconds=-9)
    )
    assert answer(worker, RECONCILE)["ok"]

    state = load_state(table, PK, W)
    assert (state.clock, state.clock_offset_seconds) == ("epoch_utc", -9.0)

    # And back: the row follows the setting, whatever it said before.
    assert answer(make_worker(store, publisher=Publisher()), RECONCILE)["ok"]
    state = load_state(table, PK, W)
    assert (state.clock, state.clock_offset_seconds) == ("epoch_tai", 0.0)
