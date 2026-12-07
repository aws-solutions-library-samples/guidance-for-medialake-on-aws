"""Unit tests for the canonical node/step status vocabulary."""

from __future__ import annotations

import pytest
from domain.models import NodeStatus, normalize_node_status


class TestCanonicalEnum:
    def test_has_full_eight_state_node_vocabulary(self) -> None:
        assert {s.value for s in NodeStatus} == {
            "pending",
            "running",
            "succeeded",
            "failed",
            "skipped",
            "timed_out",
            "aborted",
            "reused",
        }


class TestNormalizeNodeStatus:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            # canonical is idempotent
            ("pending", NodeStatus.PENDING),
            ("running", NodeStatus.RUNNING),
            ("succeeded", NodeStatus.SUCCEEDED),
            ("reused", NodeStatus.REUSED),
            # SFN task-state event names
            ("TaskSucceeded", NodeStatus.SUCCEEDED),
            ("TaskFailed", NodeStatus.FAILED),
            ("TaskStateEntered", NodeStatus.RUNNING),
            ("TaskTimedOut", NodeStatus.TIMED_OUT),
            # SFN execution lifecycle
            ("ExecutionSucceeded", NodeStatus.SUCCEEDED),
            ("ExecutionAborted", NodeStatus.ABORTED),
            # legacy / WebSocket dialects
            ("COMPLETED", NodeStatus.SUCCEEDED),
            ("SUCCESS", NodeStatus.SUCCEEDED),
            ("ERROR", NodeStatus.FAILED),
            ("CANCELLED", NodeStatus.ABORTED),
            ("CACHED", NodeStatus.REUSED),
            ("NOT_STARTED", NodeStatus.PENDING),
        ],
    )
    def test_maps_dialects_to_canonical(self, raw: str, expected: NodeStatus) -> None:
        assert normalize_node_status(raw) == expected

    def test_reused_flag_restamps_succeeded(self) -> None:
        assert normalize_node_status("SUCCEEDED", reused=True) == NodeStatus.REUSED
        # reused flag only affects a success; a failure stays failed
        assert normalize_node_status("FAILED", reused=True) == NodeStatus.FAILED

    def test_case_and_separator_insensitive(self) -> None:
        assert normalize_node_status("timed-out") == NodeStatus.TIMED_OUT
        assert normalize_node_status("  Running  ") == NodeStatus.RUNNING

    def test_unrecognized_raises(self) -> None:
        with pytest.raises(ValueError, match="Unrecognized node status"):
            normalize_node_status("banana")

    def test_empty_raises(self) -> None:
        with pytest.raises(ValueError):
            normalize_node_status("")
