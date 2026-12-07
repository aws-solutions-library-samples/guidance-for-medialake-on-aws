"""Event gateway for the Schema Service: record with the write, publish after the commit.

Every schema event goes through the domain's transactional outbox
(``shared_utilities.outbox``, table ``{prefix}-{env}-schema-outbox``):

1. :func:`record` envelopes the event NOW (its ``event_id`` is fixed from here on) and
   returns an :class:`~shared_utilities.outbox.OutboxEntry`;
2. the repository adds the entry's row to the SAME ``TransactWriteItems`` as the record
   it announces (``RecordRepository(..., outbox=[entry])``), so a committed change can
   never lose its event and an uncommitted one never announces;
3. :func:`publish_recorded` publishes the committed entries and clears their rows. What
   the bus does not accept stays for the ``schema/workers/outbox_sweep`` relay, which
   republishes it with the same ``event_id`` (EventsV2 deduplicates the repeat).

Before this, every route committed and then called a fire-and-forget ``publish_event``:
a ``PutEvents`` failure was a log line and a metric, and the consumers (entity type
catalog, search mapping, segment eligibility, path removal) never heard of the change.

Every event carries its ``source``/``detail_type`` from the shared registry
(``shared_utilities.event_constants``); this gateway never hardcodes them.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

from shared_utilities.events import validate_event_detail
from shared_utilities.outbox import OutboxEntry, entry_for, publish_and_clear

logger = logging.getLogger(__name__)


def record(event: Any) -> OutboxEntry:
    """Envelope a schema domain event for the outbox. Pure: writes nothing.

    The envelope is the one ``publish_event`` used to add (request tenant only when the
    event carries none, correlation id, actor). An envelope missing a required field is
    a warning, not a refusal, as it was before the outbox.
    """
    entry = entry_for(event)
    missing = validate_event_detail(json.loads(entry.event.detail_json))
    if missing:
        logger.warning(
            "Schema event %s missing envelope fields %s (recording anyway)",
            getattr(event, "detail_type", "?"),
            missing,
        )
    return entry


def publish_recorded(entries: Sequence[OutboxEntry]) -> int:
    """Publish committed entries and clear their rows. Never raises.

    Returns how many the bus did not accept; those stay in the outbox for the sweep.
    """
    return publish_and_clear(list(entries))


__all__ = ["OutboxEntry", "publish_recorded", "record"]
