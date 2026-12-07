"""Capture the events a route publishes through the transactional outbox."""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import MagicMock, patch


@contextmanager
def capture_committed(target: str):
    """Patch ``<module>.publish_committed``; the yielded mock is called once per event.

    So a test reads ``mock.call_args_list`` exactly as it read ``publish_event``'s.
    """
    calls = MagicMock()

    def _publish(result):
        for event in getattr(result, "events", None) or []:
            calls(event)
        return 0

    with patch(target, side_effect=_publish):
        yield calls
