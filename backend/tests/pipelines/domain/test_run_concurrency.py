"""The in-flight limit a pipeline deploys with (``domain.run_concurrency``)."""

from __future__ import annotations

import pytest
from domain.run_concurrency import (
    effective_max_concurrent,
    esm_maximum_concurrency,
    trigger_node_cap,
)


class TestTriggerNodeCap:
    @pytest.mark.parametrize(
        ("configuration", "cap"),
        [
            ({}, None),
            (None, None),
            ({"max_concurrent_executions": 0}, None),  # schedule-trigger: "no limit"
            ({"max_concurrent_executions": -3}, None),
            ({"max_concurrent_executions": "x"}, None),
            ({"max_concurrent_executions": True}, None),
            ({"max_concurrent_executions": 5}, 5),
            ({"max_concurrent_executions": "7"}, 7),  # the canvas stores numbers as text
            ({"max_concurrent_executions": 7.0}, 7),
        ],
    )
    def test_reads_only_a_positive_number(self, configuration, cap):
        assert trigger_node_cap(configuration) == cap


class TestEffectiveMaxConcurrent:
    def test_the_pipeline_setting_is_the_limit(self):
        # The defect: this used to be the first trigger's value or 40, never the setting.
        assert effective_max_concurrent(10, [None]) == 10

    def test_a_trigger_cap_can_only_lower_it(self):
        assert effective_max_concurrent(10, [3]) == 3
        assert effective_max_concurrent(10, [50]) == 10

    def test_the_tightest_of_several_triggers_wins(self):
        assert effective_max_concurrent(40, [None, 12, 8]) == 8

    def test_no_triggers(self):
        assert effective_max_concurrent(40, []) == 40

    def test_clamped_to_what_can_be_enforced(self):
        assert effective_max_concurrent(5000, []) == 1000
        assert effective_max_concurrent(0, []) == 1


class TestEsmMaximumConcurrency:
    @pytest.mark.parametrize(
        ("limit", "cap"), [(1, 2), (2, 2), (40, 40), (1000, 1000), (1001, 1000)]
    )
    def test_clamped_to_what_aws_accepts(self, limit, cap):
        assert esm_maximum_concurrency(limit) == cap
