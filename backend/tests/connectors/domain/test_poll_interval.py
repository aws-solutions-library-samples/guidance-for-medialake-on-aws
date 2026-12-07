"""``pollIntervalMinutes``: the tick's schedule expression and payload."""

from __future__ import annotations

import json

import pytest

from connectors.domain.poll_interval import (
    poll_interval_minutes,
    tick_input,
    tick_schedule_expression,
)


@pytest.mark.parametrize(
    ("config", "minutes"),
    [
        (None, 1),
        ({}, 1),
        ({"pollIntervalMinutes": 5}, 5),
        ({"pollIntervalMinutes": 5.0}, 5),
        ({"pollIntervalMinutes": 1440}, 1440),
        ({"pollIntervalMinutes": 0}, 1),
        ({"pollIntervalMinutes": 1441}, 1),
        ({"pollIntervalMinutes": 2.5}, 1),
        ({"pollIntervalMinutes": True}, 1),
        ({"pollIntervalMinutes": "5"}, 1),
    ],
)
def test_the_interval_comes_from_the_setting_or_defaults_to_a_minute(config, minutes):
    assert poll_interval_minutes(config) == minutes


def test_the_expression_uses_the_unit_scheduler_requires():
    assert tick_schedule_expression(1) == "rate(1 minute)"
    assert tick_schedule_expression(30) == "rate(30 minutes)"


def test_the_tick_carries_its_interval_in_seconds():
    assert json.loads(tick_input(5)) == {"action": "tick", "intervalSeconds": 300}
