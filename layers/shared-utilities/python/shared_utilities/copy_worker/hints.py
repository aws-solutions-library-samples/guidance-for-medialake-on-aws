"""Hints: an event from the customer's cloud says "look at this object", nothing more.

A delivery reaches the connector as a message on its hooks queue (the webhooks service
verified its proof and kept only a few fields). A provider turns the message body into a
:class:`Hint`; this module decides what a worker does with it. The hint is never trusted for
what it says: the worker asks the store what the object is *now* and judges that with the
one rule (:func:`~.objects.consider`), so a repeated, late or false hint cannot make the
worker copy or remove anything the store does not confirm.

What is dropped without a look-up, and never retried:

* a message the provider cannot read as a hint;
* a hint that names another bucket or container than this connector's own;
* a hint seen before (the sender's message id, kept for the life of the container), and a
  second hint about the same object in one batch;
* every hint while the connector is paused (a resume starts one full check, so nothing
  is lost) or being deleted.

A hint of an event type the worker ignores (a metadata change, a delete that an overwrite
caused: the new version's notice follows) is counted as an arrival but looks at nothing.
A failed look-up is a batch item failure, so only that message is retried.
"""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .errors import SignInLost
from .objects import Ctx, consider
from .state import now_iso

logger = logging.getLogger(__name__)

#: How many message ids a container remembers (a retry of one is a few seconds apart).
SEEN_MESSAGES = 2000

_seen: OrderedDict[str, None] = OrderedDict()


@dataclass(frozen=True)
class Hint:
    """One notice, as a provider read it. ``look`` is false for a notice that names an
    object but needs no look-up."""

    name: str
    bucket: str
    message_id: str
    look: bool = True
    received_at: str | None = None


#: ``parse(body) -> Hint | None``: a provider's reading of one hooks-queue message body.
ParseHint = Callable[[dict[str, Any]], "Hint | None"]


def forget_seen() -> None:
    """Empty the container's memory of message ids (tests)."""
    _seen.clear()


def _remember(message_id: str) -> None:
    _seen[message_id] = None
    while len(_seen) > SEEN_MESSAGES:
        _seen.popitem(last=False)


def is_sqs_event(event: Any) -> bool:
    records = event.get("Records") if isinstance(event, dict) else None
    return (
        isinstance(records, list)
        and bool(records)
        and all(isinstance(r, dict) and r.get("eventSource") == "aws:sqs" for r in records)
    )


def handle_batch(worker: Any, event: dict[str, Any], parse: ParseHint) -> dict[str, Any]:
    """Look at each hinted object once. ``worker`` is the control worker (its ``settings``,
    ``rows``, ``ctx`` and ``now``)."""
    failures: list[dict[str, str]] = []
    settings = worker.settings()
    if worker.rows.closing(worker.now()) or worker.rows.paused():
        return {"batchItemFailures": failures}
    ctx: Ctx = worker.ctx(settings)
    seen: set[str] = set()
    arrived: list[str] = []
    looked_up: list[str] = []
    for record in event["Records"]:
        try:
            body = json.loads(record.get("body") or "")
        except ValueError:
            body = None
        hint = parse(body) if isinstance(body, dict) else None
        if hint is None:
            logger.warning("Hint dropped: not a notice of this store")
            continue
        if hint.bucket != settings.source:
            logger.warning("Hint dropped: not this connector's bucket")
            continue
        if hint.message_id in _seen:
            continue
        arrived.append(hint.received_at or now_iso(worker.now()))
        if not hint.look or hint.name in seen:
            _remember(hint.message_id)
            continue
        seen.add(hint.name)
        try:
            consider(ctx, hint.name, ctx.store.describe(hint.name))
        except SignInLost:
            failures.append({"itemIdentifier": record.get("messageId", "")})
            continue
        except Exception as exc:
            logger.warning("Hint not applied", extra={"error_type": type(exc).__name__})
            failures.append({"itemIdentifier": record.get("messageId", "")})
            continue
        looked_up.append(hint.name)
        _remember(hint.message_id)
    if arrived:
        stamp = max(arrived)
        worker.rows.update_stream({"last_hint_at": stamp})
    return {"batchItemFailures": failures}
