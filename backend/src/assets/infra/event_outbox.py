"""Publish the events an asset command recorded in its own transaction.

``AssetRepository.apply_lifecycle`` writes each event's outbox row with the change
(``shared_utilities.outbox``). After the commit the route or worker calls
:func:`publish_committed`: the recorded events are published as recorded (same
``event_id``) and their rows cleared. Whatever the bus did not accept stays in the
outbox for the sweeper (``workers/outbox_sweep``), so this never raises.
"""

from __future__ import annotations

from typing import Any

from shared_utilities.outbox import publish_and_clear


def publish_committed(result: Any) -> int:
    """Publish ``result.outbox`` (a ``TrashResult``); returns how many await the sweeper."""
    return publish_and_clear(list(getattr(result, "outbox", None) or []))
