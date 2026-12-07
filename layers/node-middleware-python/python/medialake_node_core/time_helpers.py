"""Time helpers injected onto :class:`NodeContext`.

A thin facade over :mod:`datetime` and :mod:`time` so handler code can
call ``ctx.time.now_utc()`` / ``ctx.time.sleep(1.0)`` symmetrically with
the other helpers, and tests can replace the helper with a fake.

Behaviour:

* ``ctx.time`` is one of the mandatory utility helpers on
  :class:`NodeContext`.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

__all__ = ["TimeHelpers"]


class TimeHelpers:
    """Time utilities exposed to node handlers."""

    @staticmethod
    def now_utc() -> datetime:
        """Return the current time as a timezone-aware UTC datetime."""
        return datetime.now(tz=UTC)

    @staticmethod
    def epoch_seconds() -> int:
        """Return the current POSIX timestamp, truncated to an integer."""
        return int(time.time())

    @staticmethod
    def sleep(seconds: float) -> None:
        """Sleep for ``seconds`` seconds (thin wrapper over :func:`time.sleep`)."""
        time.sleep(seconds)
