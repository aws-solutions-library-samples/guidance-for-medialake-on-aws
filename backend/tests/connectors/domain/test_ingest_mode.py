"""The ``ingestMode`` setting and the tick interval it selects."""

from __future__ import annotations

import pytest

from connectors.domain.ingest_mode import (
    DEFAULT_RECONCILE_INTERVAL_MINUTES,
    ingest_mode,
    reconcile_interval_minutes,
    tick_minutes,
    webhook_state,
)


@pytest.mark.parametrize(
    ("config", "mode"),
    [
        (None, "poll"),
        ({}, "poll"),
        ({"ingestMode": "poll"}, "poll"),
        ({"ingestMode": "webhook"}, "webhook"),
        ({"ingestMode": "WEBHOOK"}, "poll"),
        ({"ingestMode": True}, "poll"),
    ],
)
def test_the_mode_defaults_to_poll(config, mode):
    assert ingest_mode(config) == mode


@pytest.mark.parametrize(
    ("config", "minutes"),
    [
        ({}, DEFAULT_RECONCILE_INTERVAL_MINUTES),
        ({"reconcileIntervalMinutes": 1}, 1),
        ({"reconcileIntervalMinutes": 60}, 60),
        ({"reconcileIntervalMinutes": 61}, DEFAULT_RECONCILE_INTERVAL_MINUTES),
        ({"reconcileIntervalMinutes": 0}, DEFAULT_RECONCILE_INTERVAL_MINUTES),
        ({"reconcileIntervalMinutes": 2.5}, DEFAULT_RECONCILE_INTERVAL_MINUTES),
        ({"reconcileIntervalMinutes": True}, DEFAULT_RECONCILE_INTERVAL_MINUTES),
        ({"reconcileIntervalMinutes": "5"}, DEFAULT_RECONCILE_INTERVAL_MINUTES),
    ],
)
def test_the_reconcile_interval_is_a_whole_number_of_minutes_in_range(config, minutes):
    assert reconcile_interval_minutes(config) == minutes


CONFIG = {"ingestMode": "webhook", "pollIntervalMinutes": 3, "reconcileIntervalMinutes": 10}


def test_poll_mode_ticks_at_the_poll_interval():
    config = {"ingestMode": "poll", "pollIntervalMinutes": 3, "reconcileIntervalMinutes": 10}
    assert tick_minutes(config, None) == 3


@pytest.mark.parametrize("state", ["active", "repairing", "degraded"])
def test_a_committed_webhook_ticks_at_the_reconcile_interval(state):
    assert tick_minutes(CONFIG, state) == 10


@pytest.mark.parametrize("state", [None, "activating", "activation_failed", "deactivating"])
def test_asking_for_webhook_mode_keeps_the_poll_interval_until_the_commit(state):
    assert tick_minutes(CONFIG, state) == 3


def test_a_type_without_the_setting_ticks_as_before():
    assert tick_minutes({"pollIntervalMinutes": 2}, None) == 2
    assert tick_minutes(None, None) == 1


@pytest.mark.parametrize(
    ("record", "state"),
    [
        (None, None),
        ({}, None),
        ({"webhook": None}, None),
        ({"webhook": "active"}, None),
        ({"webhook": {}}, None),
        ({"webhook": {"state": 3}}, None),
        ({"webhook": {"state": "active", "attempt_id": "a"}}, "active"),
    ],
)
def test_the_webhook_state_is_read_from_the_record(record, state):
    assert webhook_state(record) == state
