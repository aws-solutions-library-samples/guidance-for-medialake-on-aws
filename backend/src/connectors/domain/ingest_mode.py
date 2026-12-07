"""How a live-source connector learns of new media: the ``ingestMode`` setting.

A setting the platform acts on itself, like ``pollIntervalMinutes``. A connector type
whose version declares ``notify`` (the remote system pushes changes to Media Lake) and
``sources`` may declare ``ingestMode`` among its parameters:

* ``poll`` (the default): the worker checks the store on every tick, each
  ``pollIntervalMinutes``;
* ``webhook``: the store calls a Media Lake endpoint when media changes, and once that
  subscription is committed the tick is only the safety sweep and repair, each
  ``reconcileIntervalMinutes``.

A type that does not declare the setting is in ``poll`` mode. This module reads the
*setting*; whether a worker actually runs in webhook mode is the worker's own rule
(its environment and its ``WEBHOOK#`` row), because a requested mode is not yet a
working subscription.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from .poll_interval import poll_interval_minutes

#: The setting's name in a connector's settings.
INGEST_MODE_SETTING = "ingestMode"
POLL = "poll"
WEBHOOK = "webhook"
INGEST_MODES = (POLL, WEBHOOK)
DEFAULT_INGEST_MODE = POLL

#: The safety sweep's interval in webhook mode (the template declares the same range).
RECONCILE_INTERVAL_SETTING = "reconcileIntervalMinutes"
DEFAULT_RECONCILE_INTERVAL_MINUTES = 5
MIN_RECONCILE_INTERVAL_MINUTES = 1
MAX_RECONCILE_INTERVAL_MINUTES = 60

#: The connector record's ``webhook.state`` values in which the worker is in webhook mode
#: ("Webhook mode"): the subscription is committed. ``activating``,
#: ``activation_failed`` and ``deactivating`` keep polling.
WEBHOOK_EFFECTIVE_STATES = frozenset({"active", "repairing", "degraded"})

IngestMode = Literal["poll", "webhook"]


def ingest_mode(config: Mapping[str, Any] | None) -> IngestMode:
    """The mode a connector's (validated) settings ask for; ``poll`` when unset or unknown."""
    value = (config or {}).get(INGEST_MODE_SETTING)
    return WEBHOOK if value == WEBHOOK else POLL


def reconcile_interval_minutes(config: Mapping[str, Any] | None) -> int:
    """The safety-sweep interval, from a connector's (validated) settings."""
    value = (config or {}).get(RECONCILE_INTERVAL_SETTING)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_RECONCILE_INTERVAL_MINUTES
    if value != int(value) or not (
        MIN_RECONCILE_INTERVAL_MINUTES <= value <= MAX_RECONCILE_INTERVAL_MINUTES
    ):
        return DEFAULT_RECONCILE_INTERVAL_MINUTES
    return int(value)


def webhook_state(connector: Mapping[str, Any] | None) -> str | None:
    """The connector record's ``webhook.state``; ``None`` when it has none."""
    webhook = (connector or {}).get("webhook")
    state = webhook.get("state") if isinstance(webhook, Mapping) else None
    return state if isinstance(state, str) else None


def tick_minutes(config: Mapping[str, Any] | None, state: str | None) -> int:
    """The worker's tick interval, from the *effective* mode, not the requested one.

    ``reconcileIntervalMinutes`` only while the record's ``webhook.state`` (``state``) is
    ``active``, ``repairing`` or ``degraded``; otherwise ``pollIntervalMinutes``. So a
    new webhook-mode connector, one still ``activating`` and one whose activation
    failed all keep polling at their own interval: only the activation commit moves the
    tick to the reconcile interval, and rollback and deactivation move it back.
    """
    if state in WEBHOOK_EFFECTIVE_STATES:
        return reconcile_interval_minutes(config)
    return poll_interval_minutes(config)


__all__ = [
    "DEFAULT_INGEST_MODE",
    "DEFAULT_RECONCILE_INTERVAL_MINUTES",
    "INGEST_MODES",
    "INGEST_MODE_SETTING",
    "MAX_RECONCILE_INTERVAL_MINUTES",
    "MIN_RECONCILE_INTERVAL_MINUTES",
    "POLL",
    "RECONCILE_INTERVAL_SETTING",
    "WEBHOOK",
    "WEBHOOK_EFFECTIVE_STATES",
    "IngestMode",
    "ingest_mode",
    "reconcile_interval_minutes",
    "tick_minutes",
    "webhook_state",
]
