"""How often a ``poll`` connector's worker is ticked: the ``pollIntervalMinutes`` setting.

A setting the platform acts on itself, like ``maxConcurrency`` and ``fullSyncSchedule``:
a connector type whose version declares ``poll`` may declare ``pollIntervalMinutes``
among its parameters (type, range and default are the declaration's), and the platform
schedules the worker's tick from it. A type that does not declare it is ticked every
minute.

The tick carries the interval (``{"action": "tick", "intervalSeconds": n}``) so the
worker can tell the platform how often it reports (the media timeline's
``reportInterval``), which is what keeps a source from reading as stalled between two
ticks that are minutes apart.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

#: The setting's name in a connector's settings.
POLL_INTERVAL_SETTING = "pollIntervalMinutes"
#: When a type does not declare the setting (or a stored value is unusable).
DEFAULT_POLL_INTERVAL_MINUTES = 1
#: EventBridge Scheduler's ``rate()`` granularity is minutes; a day is the ceiling here.
MIN_POLL_INTERVAL_MINUTES = 1
MAX_POLL_INTERVAL_MINUTES = 1440


def poll_interval_minutes(config: Mapping[str, Any] | None) -> int:
    """The interval to tick at, from a connector's (validated) settings."""
    value = (config or {}).get(POLL_INTERVAL_SETTING)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_POLL_INTERVAL_MINUTES
    if value != int(value) or not MIN_POLL_INTERVAL_MINUTES <= value <= MAX_POLL_INTERVAL_MINUTES:
        return DEFAULT_POLL_INTERVAL_MINUTES
    return int(value)


def tick_schedule_expression(minutes: int) -> str:
    """Scheduler's ``rate()`` expression (singular unit for one minute, as it requires)."""
    return "rate(1 minute)" if minutes == 1 else f"rate({minutes} minutes)"


def tick_input(minutes: int) -> str:
    """The tick's payload: the action, and the interval the worker reports at."""
    return json.dumps({"action": "tick", "intervalSeconds": minutes * 60})


__all__ = [
    "DEFAULT_POLL_INTERVAL_MINUTES",
    "MAX_POLL_INTERVAL_MINUTES",
    "MIN_POLL_INTERVAL_MINUTES",
    "POLL_INTERVAL_SETTING",
    "poll_interval_minutes",
    "tick_input",
    "tick_schedule_expression",
]
