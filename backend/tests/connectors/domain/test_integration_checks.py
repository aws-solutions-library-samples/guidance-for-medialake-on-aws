"""When a declared integration check is due on a connector create or update."""

from __future__ import annotations

import pytest

from connectors.domain.declaration import declaration_of
from connectors.domain.integration_checks import due_checks

_DECLARATION = declaration_of(
    {
        "parameters": [
            {"name": "readId", "type": "integration_reference", "label": "Read"},
            {"name": "writeId", "type": "integration_reference", "label": "Write"},
            {"name": "writeOn", "type": "boolean", "label": "On", "default": False},
            {"name": "poll", "type": "number", "label": "Poll", "default": 1},
        ],
        "capabilities": ["poll"],
        "integration_checks": [
            {
                "parameter": "writeId",
                "purpose": "write",
                "required_when": {"field": "writeOn", "equals": True},
                "distinct_from": "readId",
                "same_endpoint_as": "readId",
            }
        ],
    },
    strict=True,
)


def _due(before, after):
    return [
        (d.field, d.error_code, d.integration_id, d.refusal, d.expect)
        for d in due_checks(_DECLARATION, before, after)
    ]


PROBE = {"purpose": "write", "sameEndpointAs": "r"}


def test_create_with_the_switch_on_and_no_value_is_missing():
    assert _due(None, {"readId": "r", "writeOn": True}) == [
        ("writeId", "WRITE_INTEGRATION_INVALID", None, "MISSING", None)
    ]


def test_create_with_the_switch_off_and_no_value_is_nothing():
    assert _due(None, {"readId": "r", "writeOn": False}) == []


def test_create_with_a_value_runs_the_probe_even_with_the_switch_off():
    assert _due(None, {"readId": "r", "writeId": "w", "writeOn": False}) == [
        ("writeId", "WRITE_INTEGRATION_INVALID", "w", None, PROBE)
    ]


def test_the_same_integration_is_refused_without_a_probe():
    assert _due(None, {"readId": "r", "writeId": " r ", "writeOn": True}) == [
        ("writeId", "WRITE_INTEGRATION_INVALID", "r", "SAME_INTEGRATION", None)
    ]


def test_turning_the_switch_on_with_an_unchanged_value_runs_the_probe():
    before = {"readId": "r", "writeId": "w", "writeOn": False}
    after = {**before, "writeOn": True}
    assert _due(before, after) == [("writeId", "WRITE_INTEGRATION_INVALID", "w", None, PROBE)]


def test_turning_the_switch_on_without_a_value_is_missing():
    before = {"readId": "r", "writeOn": False}
    assert _due(before, {**before, "writeOn": True})[0][3] == "MISSING"


def test_a_changed_value_with_the_switch_off_runs_the_probe():
    before = {"readId": "r", "writeId": "w1", "writeOn": False}
    assert _due(before, {**before, "writeId": "w2"}) == [
        ("writeId", "WRITE_INTEGRATION_INVALID", "w2", None, PROBE)
    ]


def test_an_unrelated_change_runs_nothing():
    before = {"readId": "r", "writeId": "w", "writeOn": True, "poll": 1}
    assert _due(before, {**before, "poll": 5}) == []


def test_clearing_the_value_with_the_switch_off_is_nothing():
    before = {"readId": "r", "writeId": "w", "writeOn": True}
    assert _due(before, {"readId": "r", "writeOn": False}) == []


def test_clearing_the_value_with_the_switch_on_is_missing():
    before = {"readId": "r", "writeId": "w", "writeOn": True}
    assert _due(before, {"readId": "r", "writeOn": True})[0][3] == "MISSING"


def test_a_value_unchanged_and_already_required_runs_nothing():
    before = {"readId": "r", "writeId": "w", "writeOn": True}
    assert _due(before, dict(before)) == []


@pytest.mark.parametrize("equals", (1, "true"))
def test_required_when_is_strict_equality(equals):
    # True does not equal 1 or "true" for required_when, as for visible_when.
    assert _due(None, {"readId": "r", "writeOn": equals}) == []


def test_without_a_read_integration_the_expectation_has_no_same_endpoint():
    assert _due(None, {"writeId": "w"})[0][4] == {"purpose": "write"}


# A write integration checked twice, once per purpose (TAMS 1.0.0: cut writeback needs
# read, write and delete; webhook mode needs read and write).
_TWO_PURPOSES = declaration_of(
    {
        "parameters": [
            {"name": "readId", "type": "integration_reference", "label": "Read"},
            {"name": "writeId", "type": "integration_reference", "label": "Write"},
            {"name": "writeOn", "type": "boolean", "label": "On", "default": False},
            {
                "name": "mode",
                "type": "select",
                "label": "Mode",
                "default": "poll",
                "options": [
                    {"value": "poll", "label": "Poll"},
                    {"value": "webhook", "label": "Hook"},
                ],
            },
        ],
        "capabilities": ["poll", "notify", "sources"],
        "integration_checks": [
            {
                "parameter": "writeId",
                "purpose": "write",
                "required_when": {"field": "writeOn", "equals": True},
                "distinct_from": "readId",
                "same_endpoint_as": "readId",
            },
            {
                "parameter": "writeId",
                "purpose": "webhook",
                "required_when": {"field": "mode", "equals": "webhook"},
                "distinct_from": "readId",
                "same_endpoint_as": "readId",
            },
        ],
    },
    strict=True,
)


def _due_two(before, after):
    return [
        (d.check.purpose, d.error_code, d.integration_id, d.refusal, d.expect)
        for d in due_checks(_TWO_PURPOSES, before, after)
    ]


def test_webhook_mode_alone_runs_only_the_webhook_probe():
    # A webhook-only integration (read and write) must not meet the writeback check.
    assert _due_two(None, {"readId": "r", "writeId": "w", "mode": "webhook"}) == [
        (
            "webhook",
            "WRITE_INTEGRATION_INVALID",
            "w",
            None,
            {"purpose": "webhook", "sameEndpointAs": "r"},
        )
    ]


def test_writeback_alone_runs_only_the_write_probe():
    assert _due_two(None, {"readId": "r", "writeId": "w", "writeOn": True}) == [
        ("write", "WRITE_INTEGRATION_INVALID", "w", None, PROBE)
    ]


def test_both_on_runs_both_probes_in_declaration_order():
    after = {"readId": "r", "writeId": "w", "writeOn": True, "mode": "webhook"}
    assert [row[0] for row in _due_two(None, after)] == ["write", "webhook"]


def test_neither_on_runs_nothing_even_with_a_value():
    assert _due_two(None, {"readId": "r", "writeId": "w", "mode": "poll"}) == []


def test_switching_to_webhook_with_no_value_is_missing():
    before = {"readId": "r", "mode": "poll"}
    assert _due_two(before, {**before, "mode": "webhook"}) == [
        ("webhook", "WRITE_INTEGRATION_INVALID", None, "MISSING", None)
    ]


def test_switching_to_webhook_with_an_unchanged_value_runs_the_webhook_probe():
    before = {"readId": "r", "writeId": "w", "writeOn": True, "mode": "poll"}
    assert [row[0] for row in _due_two(before, {**before, "mode": "webhook"})] == ["webhook"]


def test_webhook_mode_with_the_read_integration_is_refused_without_a_probe():
    assert _due_two(None, {"readId": "r", "writeId": "r", "mode": "webhook"}) == [
        ("webhook", "WRITE_INTEGRATION_INVALID", "r", "SAME_INTEGRATION", None)
    ]
