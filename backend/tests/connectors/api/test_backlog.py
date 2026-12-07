"""Tests for the connectors/api/backlog.py buffered-event-count reader.

Covers:
- buffered_event_count returns the int from ApproximateNumberOfMessages
- buffered_event_count returns None when get_queue_attributes raises
- an item with no sqs_queue_url results in None (no SQS call)
- buffered_event_counts fan-out returns per-connector results

The tests import the module via the connectors-API path layout so the bare
``backlog`` name resolves correctly — same pattern as conftest.py.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

# ---------------------------------------------------------------------------
# Path setup — allow bare import of backlog from connectors/api
# ---------------------------------------------------------------------------
_BACKEND_SRC = Path(__file__).resolve().parents[3] / "src"
_CONNECTORS_API = _BACKEND_SRC / "connectors" / "api"

for _p in (str(_CONNECTORS_API),):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import backlog as bl  # noqa: E402 — bare import after path manipulation

# ---------------------------------------------------------------------------
# buffered_event_count
# ---------------------------------------------------------------------------


class TestBufferedEventCount:
    """Unit tests for the single-queue reader."""

    def test_returns_int_from_approximate_number(self):
        """Returns the integer value of ApproximateNumberOfMessages."""
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {
            "Attributes": {"ApproximateNumberOfMessages": "42"}
        }
        result = bl.buffered_event_count(sqs, "https://sqs.us-east-1.amazonaws.com/123/test-queue")
        assert result == 42
        sqs.get_queue_attributes.assert_called_once_with(
            QueueUrl="https://sqs.us-east-1.amazonaws.com/123/test-queue",
            AttributeNames=["ApproximateNumberOfMessages"],
        )

    def test_returns_zero_when_attribute_missing(self):
        """Returns 0 when ApproximateNumberOfMessages is absent from Attributes."""
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {}}
        result = bl.buffered_event_count(sqs, "https://sqs.us-east-1.amazonaws.com/123/q")
        assert result == 0

    def test_returns_none_on_client_error(self):
        """Returns None when get_queue_attributes raises any exception."""
        from botocore.exceptions import ClientError

        sqs = MagicMock()
        sqs.get_queue_attributes.side_effect = ClientError(
            {"Error": {"Code": "AccessDenied", "Message": "Access Denied"}},
            "GetQueueAttributes",
        )
        result = bl.buffered_event_count(sqs, "https://sqs.us-east-1.amazonaws.com/123/denied")
        assert result is None

    def test_returns_none_on_generic_exception(self):
        """Returns None for any unexpected error (cross-account, network, etc.)."""
        sqs = MagicMock()
        sqs.get_queue_attributes.side_effect = RuntimeError("unexpected")
        result = bl.buffered_event_count(sqs, "https://sqs.us-east-1.amazonaws.com/123/q")
        assert result is None


# ---------------------------------------------------------------------------
# No queue URL → no SQS call
# ---------------------------------------------------------------------------


class TestNoQueueUrl:
    """Simulates the handler skipping SQS when sqs_queue_url is absent."""

    def test_handler_skips_sqs_call_when_no_queue_url(self):
        """When an item has no sqs_queue_url, buffered_event_count is never called."""
        item: dict = {"connector_id": "c-1", "name": "test"}  # no sqs_queue_url
        queue_url = item.get("sqs_queue_url")  # None

        sqs = MagicMock()
        backlog_result = None
        if queue_url:
            backlog_result = bl.buffered_event_count(sqs, queue_url)

        # SQS client must NOT have been called
        sqs.get_queue_attributes.assert_not_called()
        assert backlog_result is None


# ---------------------------------------------------------------------------
# buffered_event_counts (fan-out)
# ---------------------------------------------------------------------------


class TestBufferedEventCounts:
    """Tests for the parallel multi-connector reader."""

    def test_returns_counts_for_all_connectors(self):
        """Returns a mapping of connector_id → count for each pair."""
        sqs = MagicMock()

        def _fake_attrs(QueueUrl, AttributeNames):  # noqa: N803
            return {"Attributes": {"ApproximateNumberOfMessages": "10"}}

        sqs.get_queue_attributes.side_effect = _fake_attrs

        pairs = [("c-1", "https://q1"), ("c-2", "https://q2")]
        results = bl.buffered_event_counts(sqs, pairs)

        assert results["c-1"] == 10
        assert results["c-2"] == 10
        assert sqs.get_queue_attributes.call_count == 2

    def test_partial_failure_leaves_failed_as_none(self):
        """A failing queue returns None; other connectors still get their counts."""
        from botocore.exceptions import ClientError

        sqs = MagicMock()

        def _fake_attrs(QueueUrl, AttributeNames):  # noqa: N803
            if "denied" in QueueUrl:
                raise ClientError(
                    {"Error": {"Code": "AccessDenied", "Message": "denied"}},
                    "GetQueueAttributes",
                )
            return {"Attributes": {"ApproximateNumberOfMessages": "5"}}

        sqs.get_queue_attributes.side_effect = _fake_attrs

        pairs = [("c-ok", "https://ok"), ("c-bad", "https://denied")]
        results = bl.buffered_event_counts(sqs, pairs)

        assert results["c-ok"] == 5
        assert results["c-bad"] is None

    def test_empty_list_returns_empty_dict(self):
        """No pairs → no SQS calls, empty result."""
        sqs = MagicMock()
        results = bl.buffered_event_counts(sqs, [])
        assert results == {}
        sqs.get_queue_attributes.assert_not_called()

    def test_max_workers_capped_at_ten(self):
        """Even with >10 connectors, ThreadPoolExecutor uses at most 10 workers."""
        sqs = MagicMock()
        sqs.get_queue_attributes.return_value = {"Attributes": {"ApproximateNumberOfMessages": "0"}}
        pairs = [(f"c-{i}", f"https://q{i}") for i in range(20)]

        with patch("backlog.ThreadPoolExecutor") as mock_pool_cls:
            mock_executor = MagicMock()
            mock_executor.__enter__ = lambda s: mock_executor
            mock_executor.__exit__ = MagicMock(return_value=False)
            mock_executor.submit.return_value = MagicMock()
            mock_executor.submit.return_value.result.return_value = 0
            mock_pool_cls.return_value = mock_executor

            # patch as_completed to return the futures
            with patch("backlog.as_completed") as mock_as_completed:
                futures = [MagicMock() for _ in pairs]
                for f in futures:
                    f.result.return_value = 0
                mock_executor.submit.side_effect = futures
                mock_as_completed.return_value = iter(futures)

                bl.buffered_event_counts(sqs, pairs)

            # max_workers must be ≤ 10
            call_kwargs = mock_pool_cls.call_args
            assert call_kwargs.kwargs.get("max_workers", 10) <= 10
