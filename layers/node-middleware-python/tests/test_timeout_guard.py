"""Unit tests for the ``SIGALRM``-based timeout guard and error.json path.

Covers:
    * Unhandled exceptions write ``error.json`` under the execution
      prefix and surface a structured failure to the SFN Catch block.
    * When a node approaches the Lambda deadline, the middleware
      fires its ``SIGALRM``-backed timeout guard, writes ``error.json``
      (with ``NodeTimeout`` classification), and returns gracefully
      rather than letting the runtime kill the Lambda.

These tests exercise both the direct ``_TimeoutGuard`` helper (by raising
``SIGALRM`` manually while the guard is installed) and the end-to-end
decorator path (by raising from inside a handler and verifying the SFN
response + error.json). The ``sys.platform`` degrade-to-noop path is
covered separately by patching ``signal`` to simulate a platform without
``SIGALRM``.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
from typing import Any
from unittest.mock import patch

import pytest
from medialake_node_core.errors import error_class_by_name
from node_middleware import (
    NodeContext,
    NodeExecutionError,
    NodeInput,
    NodePermanentError,
    NodeTimeoutError,
    node_handler,
)
from node_middleware.decorator import (
    _TIMEOUT_SAFETY_MARGIN_MS,
    _TimeoutGuard,
    _TimeoutGuardError,
)

from .conftest import DATA_BUCKET, EXECUTION_ID, INSTANCE_ID, PIPELINE_ID, TENANT_ID, seed_input

_ERROR_KEY = f"executions/{TENANT_ID}/{PIPELINE_ID}/{EXECUTION_ID}/nodes/{INSTANCE_ID}/error.json"


def _read_error_json(s3_client: Any) -> dict[str, Any]:
    resp = s3_client.get_object(Bucket=DATA_BUCKET, Key=_ERROR_KEY)
    return json.loads(resp["Body"].read())


def _skip_if_no_sigalrm() -> None:
    if not hasattr(signal, "SIGALRM") or not hasattr(signal, "alarm"):
        pytest.skip("SIGALRM not available on this platform")


# ---------------------------------------------------------------------------
# _TimeoutGuard — direct context-manager behaviour
# ---------------------------------------------------------------------------


class TestTimeoutGuardDirect:
    """Low-level tests against the ``_TimeoutGuard`` context manager."""

    def test_none_remaining_is_noop(self) -> None:
        """``remaining_ms=None`` (no Lambda context) installs no alarm."""
        guard = _TimeoutGuard(remaining_ms=None, logger_instance=logging.getLogger("t"))
        with guard:
            pass
        assert guard._installed is False

    def test_alarm_scheduled_from_remaining_ms(self) -> None:
        """The alarm is scheduled at ``(remaining_ms - margin) // 1000`` where the
        margin is ADAPTIVE: 25% of the remaining budget clamped to [5s, 30s].

        We don't actually wait for the alarm to fire here — the raw
        ``signal.alarm(n)`` call is patched so we can assert the scheduled
        deadline without blocking the test.
        """
        _skip_if_no_sigalrm()
        scheduled: list[int] = []
        # Install a no-op signal handler so our patched ``signal.alarm``
        # doesn't accidentally fire before ``__exit__`` cancels it.
        with patch.object(signal, "alarm", side_effect=scheduled.append):
            guard = _TimeoutGuard(
                remaining_ms=_TIMEOUT_SAFETY_MARGIN_MS + 45_000,
                logger_instance=logging.getLogger("t"),
            )
            with guard:
                pass
        # 75_000 ms remaining → margin 75_000//4 = 18_750 → 56 s alarm.
        # __exit__ calls ``signal.alarm(0)`` to cancel, so we expect two calls.
        assert scheduled[0] == 56
        assert scheduled[-1] == 0

    def test_margin_is_proportional_for_short_api_budget(self) -> None:
        """API-profile regression: a 35s Lambda must NOT alarm ~4s in.

        The flat 30s margin killed attempt 0 of every service-calling API node
        mid-HTTP-call (after the server-side write landed), so the SFN retry
        duplicated the side effect. 35_000 ms → margin 8_750 → 26 s alarm.
        """
        _skip_if_no_sigalrm()
        scheduled: list[int] = []
        with patch.object(signal, "alarm", side_effect=scheduled.append):
            with _TimeoutGuard(remaining_ms=35_000, logger_instance=logging.getLogger("t")):
                pass
        assert scheduled[0] == 26

    def test_margin_capped_at_thirty_seconds_for_long_budgets(self) -> None:
        """BACKGROUND/HEAVY keep the classic 30s margin (300_000 → 270 s alarm)."""
        _skip_if_no_sigalrm()
        scheduled: list[int] = []
        with patch.object(signal, "alarm", side_effect=scheduled.append):
            with _TimeoutGuard(remaining_ms=300_000, logger_instance=logging.getLogger("t")):
                pass
        assert scheduled[0] == 270

    def test_margin_floor_is_five_seconds(self) -> None:
        """A tiny budget still reserves 5s to write error.json (12_000 → 7 s)."""
        _skip_if_no_sigalrm()
        scheduled: list[int] = []
        with patch.object(signal, "alarm", side_effect=scheduled.append):
            with _TimeoutGuard(remaining_ms=12_000, logger_instance=logging.getLogger("t")):
                pass
        assert scheduled[0] == 7

    def test_alarm_firing_raises_timeout_guard_error(self) -> None:
        """When SIGALRM fires inside the guard, ``_TimeoutGuardError`` propagates."""
        _skip_if_no_sigalrm()
        guard = _TimeoutGuard(
            remaining_ms=_TIMEOUT_SAFETY_MARGIN_MS + 1_000,
            logger_instance=logging.getLogger("t"),
        )
        with pytest.raises(_TimeoutGuardError):
            with guard:
                # Deliver SIGALRM synchronously — the handler the guard
                # installed will raise.
                signal.raise_signal(signal.SIGALRM)

    def test_previous_handler_restored_on_exit(self) -> None:
        """The prior SIGALRM handler is restored when the guard exits."""
        _skip_if_no_sigalrm()
        sentinel_calls: list[int] = []

        def previous(signum: int, frame: Any) -> None:
            sentinel_calls.append(signum)

        old = signal.signal(signal.SIGALRM, previous)
        try:
            guard = _TimeoutGuard(
                remaining_ms=_TIMEOUT_SAFETY_MARGIN_MS + 1_000,
                logger_instance=logging.getLogger("t"),
            )
            with guard:
                assert signal.getsignal(signal.SIGALRM) is not previous
            # After exit the previous handler is back in place.
            assert signal.getsignal(signal.SIGALRM) is previous
        finally:
            signal.signal(signal.SIGALRM, old)

    def test_guard_degrades_to_noop_on_non_posix(self) -> None:
        """When ``signal.SIGALRM`` is unavailable the guard silently no-ops."""

        class _FakeSignalModule:
            # No SIGALRM, no alarm attribute.
            pass

        with patch.dict(sys.modules, {"signal": _FakeSignalModule()}):
            guard = _TimeoutGuard(
                remaining_ms=60_000,
                logger_instance=logging.getLogger("t"),
            )
            with guard:
                pass
            assert guard._installed is False


# ---------------------------------------------------------------------------
# Decorator path — error.json on unhandled exceptions
# ---------------------------------------------------------------------------


class TestErrorJsonOnException:
    """Unhandled exceptions write ``error.json`` and re-raise class-named."""

    def test_runtime_error_writes_error_json(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise RuntimeError("kaboom")

        with pytest.raises(NodeExecutionError, match="kaboom"):
            execute(base_event, lambda_context)

        error_body = _read_error_json(s3_client)
        # Contract shape: {class, message, context, classified}.
        assert error_body["class"] == "NodeExecutionError"
        assert error_body["message"] == "kaboom"
        assert error_body["classified"] is False
        assert error_body["context"]["original_error"] == "RuntimeError"
        # Legacy fields retained additively.
        assert error_body["class"] == "NodeExecutionError"
        assert error_body["message"] == "kaboom"
        assert error_body["context"]["correlation_id"]
        assert error_body["context"]["instance_id"] == INSTANCE_ID

    def test_timeout_error_is_classified_retryable(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
    ) -> None:
        """A user-raised :class:`TimeoutError` classifies to ``NodeTimeoutError``."""
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise TimeoutError("upstream slow")

        with pytest.raises(NodeTimeoutError, match="upstream slow"):
            execute(base_event, lambda_context)

        error_body = _read_error_json(s3_client)
        assert error_body["class"] == "NodeTimeoutError"
        assert error_body["classified"] is True
        assert error_class_by_name(error_body["class"]).retryable is True

    def test_value_error_is_classified_non_retryable(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise ValueError("bad input")

        with pytest.raises(NodePermanentError, match="bad input"):
            execute(base_event, lambda_context)

        error_body = _read_error_json(s3_client)
        assert error_body["class"] == "NodePermanentError"
        assert error_body["classified"] is True
        assert error_class_by_name(error_body["class"]).retryable is False


# ---------------------------------------------------------------------------
# Decorator path — SIGALRM timeout guard
# ---------------------------------------------------------------------------


class TestTimeoutGuardEndToEnd:
    """**When the timeout guard fires, the decorator writes error.json."""

    def test_timeout_guard_produces_node_timeout_error(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
    ) -> None:
        """Simulate the guard firing by raising ``_TimeoutGuardError`` from the user function.

        We don't actually install a real SIGALRM here — the ``_TimeoutGuard``
        context manager is tested separately above. Raising the same
        exception type the guard raises exercises the decorator's
        ``except _TimeoutGuardError`` branch and proves that the
        ``NodeTimeout`` error contract is what lands on SFN and in
        error.json.
        """
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            raise _TimeoutGuardError(
                f"Node approaching Lambda timeout (< {_TIMEOUT_SAFETY_MARGIN_MS // 1000}s remaining)",
            )

        with pytest.raises(NodeTimeoutError, match="approaching Lambda timeout"):
            execute(base_event, lambda_context)

        # error.json captures the contract classification.
        error_body = _read_error_json(s3_client)
        assert error_body["class"] == "NodeTimeoutError"
        assert error_body["classified"] is True
        assert error_body["class"] == "NodeTimeoutError"
        assert error_class_by_name(error_body["class"]).retryable is True

    def test_real_sigalrm_firing_produces_node_timeout_error(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
    ) -> None:
        """Install a real SIGALRM guard and deliver the signal synchronously.

        The handler sleeps on a deliberate barrier that we'll interrupt
        by raising ``SIGALRM`` directly. This is the closest we can get
        to an end-to-end validation of the guard without actually waiting
        for a real alarm.
        """
        _skip_if_no_sigalrm()
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            # Fire the alarm the guard registered by delivering the signal
            # ourselves. Because the guard's SIGALRM handler raises
            # ``_TimeoutGuardError``, this behaves exactly like the alarm
            # firing mid-execution.
            signal.raise_signal(signal.SIGALRM)
            return {"should_never_see": True}

        with pytest.raises(NodeTimeoutError):
            execute(base_event, lambda_context)

        error_body = _read_error_json(s3_client)
        assert error_body["class"] == "NodeTimeoutError"
        assert error_class_by_name(error_body["class"]).retryable is True


# ---------------------------------------------------------------------------
# Decorator path — no Lambda context (no timeout guard installed)
# ---------------------------------------------------------------------------


class TestNoLambdaContext:
    """When ``get_remaining_time_in_millis`` is unavailable, the handler still runs."""

    def test_plain_object_lambda_context_no_timeout(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
    ) -> None:
        seed_input(s3_client)

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"ok": True}

        # Pass an object without the deadline method — the decorator
        # must skip installing the guard and continue normally.
        result = execute(base_event, object())
        assert result["status"] == "completed"

    def test_lambda_context_that_raises_in_deadline_method(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
    ) -> None:
        """If ``get_remaining_time_in_millis`` raises, treat it as missing."""
        seed_input(s3_client)

        class _BadContext:
            def get_remaining_time_in_millis(self) -> int:
                raise RuntimeError("deadline API broken")

        @node_handler
        def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
            return {"ok": True}

        result = execute(base_event, _BadContext())
        assert result["status"] == "completed"


# ---------------------------------------------------------------------------
# Decorator path — deadline cancels after a successful run
# ---------------------------------------------------------------------------


class TestAlarmCancelled:
    """The SIGALRM alarm is cancelled on the success path so warm reinvocations don't die."""

    def test_alarm_cancelled_on_success(
        self,
        s3_client: Any,
        base_event: dict[str, Any],
        lambda_context,
    ) -> None:
        _skip_if_no_sigalrm()
        seed_input(s3_client)

        alarms: list[int] = []
        real_alarm = signal.alarm

        def tracking_alarm(seconds: int) -> int:
            alarms.append(seconds)
            return real_alarm(seconds)

        with patch.object(signal, "alarm", side_effect=tracking_alarm):

            @node_handler
            def execute(ctx: NodeContext, inputs: NodeInput) -> dict[str, Any]:
                return {"ok": True}

            result = execute(base_event, lambda_context)

        assert result["status"] == "completed"
        # The last call is ``alarm(0)`` which cancels any pending timer.
        assert alarms[-1] == 0
