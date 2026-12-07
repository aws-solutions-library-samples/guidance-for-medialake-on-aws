"""Tests for the provisioner's readiness gate and transient-error retries.

The provisioner custom resource can fire while a freshly-created VPC
OpenSearch domain still resets TLS handshakes. These tests pin the two
behaviors that close that race:

1. ``retry_with_backoff`` retries ONLY transport-level errors, with
   exponential backoff, bounded by attempts and a deadline.
2. ``wait_for_cluster_ready`` polls cluster health until the domain is
   usable (green/yellow) and raises ``ClusterNotReadyError`` when the
   deadline passes.
"""

import time
from unittest.mock import MagicMock, patch

import pytest
from opensearchpy.exceptions import ConnectionError as OsConnectionError
from opensearchpy.exceptions import RequestError

from constructs.data.opensearch.provisioner import resilience
from constructs.data.opensearch.provisioner.resilience import (
    ClusterNotReadyError,
    retry_with_backoff,
    wait_for_cluster_ready,
)


def _transient() -> OsConnectionError:
    """A transport-level error like the TLS handshake EOF seen in the wild."""
    return OsConnectionError("N/A", "UNEXPECTED_EOF_WHILE_READING", Exception("ssl eof"))


def _far_deadline() -> float:
    return time.monotonic() + 3600.0


class TestRetryWithBackoff:
    def test_returns_result_on_first_success_without_sleeping(self):
        op = MagicMock(return_value="ok")
        with patch.object(resilience.time, "sleep") as fake_sleep:
            result = retry_with_backoff(op, description="step", deadline=_far_deadline())

        assert result == "ok"
        op.assert_called_once()
        fake_sleep.assert_not_called()

    def test_retries_transient_errors_then_succeeds(self):
        op = MagicMock(side_effect=[_transient(), _transient(), "ok"])
        with patch.object(resilience.time, "sleep") as fake_sleep:
            result = retry_with_backoff(
                op, description="step", deadline=_far_deadline(), base_delay=1.0
            )

        assert result == "ok"
        assert op.call_count == 3
        assert fake_sleep.call_count == 2

    def test_backoff_delays_grow_exponentially(self):
        op = MagicMock(side_effect=[_transient(), _transient(), _transient(), "ok"])
        with patch.object(resilience.time, "sleep") as fake_sleep:
            retry_with_backoff(op, description="step", deadline=_far_deadline(), base_delay=1.0)

        delays = [call.args[0] for call in fake_sleep.call_args_list]
        # Jitter adds up to +25%, so assert bands rather than exact values.
        assert 1.0 <= delays[0] <= 1.25
        assert 2.0 <= delays[1] <= 2.5
        assert 4.0 <= delays[2] <= 5.0

    def test_does_not_retry_application_errors(self):
        """A 4xx/5xx API response is a real misconfiguration — fail fast."""
        op = MagicMock(side_effect=RequestError(400, "illegal_argument_exception", {}))
        with (
            patch.object(resilience.time, "sleep") as fake_sleep,
            pytest.raises(RequestError),
        ):
            retry_with_backoff(op, description="step", deadline=_far_deadline())

        op.assert_called_once()
        fake_sleep.assert_not_called()

    def test_raises_last_error_after_max_attempts(self):
        op = MagicMock(side_effect=_transient())
        with patch.object(resilience.time, "sleep"), pytest.raises(OsConnectionError):
            retry_with_backoff(op, description="step", deadline=_far_deadline(), max_attempts=3)

        assert op.call_count == 3

    def test_deadline_exhaustion_stops_retries(self):
        op = MagicMock(side_effect=_transient())
        past_deadline = time.monotonic() - 1.0
        with (
            patch.object(resilience.time, "sleep") as fake_sleep,
            pytest.raises(OsConnectionError),
        ):
            retry_with_backoff(op, description="step", deadline=past_deadline)

        op.assert_called_once()
        fake_sleep.assert_not_called()


class TestWaitForClusterReady:
    def test_returns_health_when_usable(self):
        client = MagicMock()
        client.cluster.health.return_value = {"status": "yellow"}

        health = wait_for_cluster_ready(client, deadline=_far_deadline())

        assert health == {"status": "yellow"}
        client.cluster.health.assert_called_once()

    def test_polls_through_transient_errors_until_reachable(self):
        """The TLS-handshake-reset window must delay provisioning, not fail it."""
        client = MagicMock()
        client.cluster.health.side_effect = [
            _transient(),
            _transient(),
            {"status": "green"},
        ]
        with patch.object(resilience.time, "sleep") as fake_sleep:
            health = wait_for_cluster_ready(client, deadline=_far_deadline())

        assert health == {"status": "green"}
        assert client.cluster.health.call_count == 3
        assert fake_sleep.call_count == 2

    def test_red_status_keeps_polling_until_usable(self):
        client = MagicMock()
        client.cluster.health.side_effect = [{"status": "red"}, {"status": "yellow"}]
        with patch.object(resilience.time, "sleep"):
            health = wait_for_cluster_ready(client, deadline=_far_deadline())

        assert health == {"status": "yellow"}
        assert client.cluster.health.call_count == 2

    def test_raises_cluster_not_ready_when_deadline_passes(self):
        client = MagicMock()
        client.cluster.health.side_effect = _transient()
        past_deadline = time.monotonic() - 1.0
        with patch.object(resilience.time, "sleep"), pytest.raises(ClusterNotReadyError):
            wait_for_cluster_ready(client, deadline=past_deadline)

        client.cluster.health.assert_called_once()

    def test_non_transient_errors_propagate_immediately(self):
        client = MagicMock()
        client.cluster.health.side_effect = RequestError(403, "security_exception", {})

        with pytest.raises(RequestError):
            wait_for_cluster_ready(client, deadline=_far_deadline())
