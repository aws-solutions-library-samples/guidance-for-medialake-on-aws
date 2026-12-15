"""Unit tests for the fault-injector node (1.0.0).

Run with:
    PYTHONPATH=layers/node-middleware-python/python pytest \
        extensions/nodes/fault-injector/1.0.0/tests/ -q
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handler import handler  # noqa: E402
from medialake_node_core.errors import (  # noqa: E402
    NodeContractError,
    NodeCredentialError,
    NodePermanentError,
    NodeThrottledError,
    NodeTimeoutError,
    NodeTransientError,
)
from node_middleware import NodeInput  # noqa: E402

_inject = handler.__wrapped__  # bypass the middleware envelope


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    redrive_epoch: int = 0


def _run(
    config: dict[str, Any],
    *,
    retry_attempt: int = 0,
    redrive_epoch: int = 0,
    data: dict | None = None,
):
    return _inject(
        FakeCtx(config=config, retry_attempt=retry_attempt, redrive_epoch=redrive_epoch),
        NodeInput(data=data or {"upstream": "value"}),
    )


class TestFailureRepertoire:
    @pytest.mark.parametrize(
        ("behavior", "error_type"),
        [
            ("fail_throttled", NodeThrottledError),
            ("fail_transient", NodeTransientError),
            ("fail_permanent", NodePermanentError),
            ("fail_timeout", NodeTimeoutError),
            ("fail_contract", NodeContractError),
            ("fail_credential", NodeCredentialError),
        ],
    )
    def test_each_allowlisted_failure_raises_its_error_class(
        self, behavior, error_type
    ):
        with pytest.raises(error_type, match="boom"):
            _run({"behavior": behavior, "message": "boom"})

    def test_unknown_behavior_is_rejected(self):
        """The repertoire is FIXED — anything else is a contract error."""
        with pytest.raises(NodeContractError, match="allowlisted"):
            _run({"behavior": "rm_rf_slash"})

    def test_message_is_bounded(self):
        with pytest.raises(NodeTransientError) as exc_info:
            _run({"behavior": "fail_transient", "message": "x" * 2000})
        assert len(str(exc_info.value)) <= 500


class TestSucceedPaths:
    def test_succeed_passes_input_through_with_injection_report(self):
        output = _run({"behavior": "succeed"})
        assert output.data["upstream"] == "value"
        assert output.data["fault_injection"] == {
            "behavior": "succeed",
            "attempt": 1,
            "slept_seconds": 0,
        }

    def test_succeed_on_attempt_fails_before_target_then_succeeds(self):
        config = {"behavior": "succeed_on_attempt", "succeed_on_attempt": 3}
        with pytest.raises(NodeTransientError, match="attempt 1/3"):
            _run(config, retry_attempt=0)
        with pytest.raises(NodeTransientError, match="attempt 2/3"):
            _run(config, retry_attempt=1)
        output = _run(config, retry_attempt=2)
        assert output.data["fault_injection"]["attempt"] == 3


class TestSleepBounds:
    def test_sleep_then_succeed_is_capped(self):
        with patch("handler.time.sleep") as mock_sleep:
            output = _run({"behavior": "sleep_then_succeed", "sleep_seconds": 99_999})
        mock_sleep.assert_called_once_with(110)
        assert output.data["fault_injection"]["slept_seconds"] == 110

    def test_negative_sleep_clamps_to_zero(self):
        with patch("handler.time.sleep") as mock_sleep:
            _run({"behavior": "sleep_then_succeed", "sleep_seconds": -5})
        mock_sleep.assert_called_once_with(0)

    def test_sleep_forever_idles_past_the_node_timeout(self):
        with patch("handler.time.sleep") as mock_sleep:
            _run({"behavior": "sleep_forever"})
        (idle_seconds,) = mock_sleep.call_args.args
        assert idle_seconds > 120  # the node's own timeout


class TestSucceedAfterRedrive:
    """A run that really fails first and passes after a Redrive."""

    CONFIG = {"behavior": "succeed_after_redrive", "message": "boom"}

    def test_first_run_fails_with_a_permanent_error(self):
        # Permanent, not transient: a transient error is retried by the state
        # machine inside the same execution, so the run would succeed unredriven.
        with pytest.raises(NodePermanentError, match="boom"):
            _run(self.CONFIG, redrive_epoch=0)

    def test_the_error_is_not_retryable(self):
        with pytest.raises(Exception) as exc_info:
            _run(self.CONFIG, redrive_epoch=0)
        assert not isinstance(exc_info.value, NodeTransientError)

    def test_a_retry_within_the_first_run_still_fails(self):
        with pytest.raises(NodePermanentError):
            _run(self.CONFIG, retry_attempt=2, redrive_epoch=0)

    @pytest.mark.parametrize("epoch", [1, 2])
    def test_succeeds_once_redriven(self, epoch):
        output = _run(self.CONFIG, redrive_epoch=epoch)
        assert output.data["upstream"] == "value"
        assert output.data["fault_injection"]["behavior"] == "succeed_after_redrive"
