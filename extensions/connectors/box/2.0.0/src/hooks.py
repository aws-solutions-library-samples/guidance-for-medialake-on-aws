"""Box webhook hints: look at what a webhook named.

A Box webhook delivery reaches the connector as a message on its hooks queue (the webhooks
service verified the delivery's signature and kept only ids). The message is
``{"kind": "box.notification", "hint": {"trigger", "eventId", "createdAt", "sourceType",
"sourceId", "webhookId"}, ...}``, ``hint`` being the only part read here. The hint is never
trusted for what it says: it is a reason to ask Box what the file or folder is now and judge
that, exactly as for an item named by the change list (:mod:`changes`), under the same
``sequence_id`` rule (a snapshot no newer than the one already applied is skipped), so a
repeated, late or forged-in-content hint cannot make the worker copy or remove anything
Box does not confirm.

What is dropped without a look-up, and never retried:

* a message that is not a ``box.notification`` with a well-formed hint;
* a hint whose ``webhookId`` is not one of this connector's Box webhooks (its folders'
  ``SOURCESTATE#`` rows name them): the endpoint is this connector's, but the signing keys
  are the Box app's, so the webhook is what says whose notification it is;
* a hint seen before (Box's event id, kept for the life of the container) and a second hint
  about the same item in one batch;
* every hint while the connector is paused (the change list is read from the saved
  position on resume, so nothing is lost) or being deleted.

``WEBHOOK.DELETED`` and ``NO_ACTIVE_SESSION`` name no item: they ask the worker to check its
webhooks now. A failed look-up is a batch item failure, so only that message is retried.
"""

from __future__ import annotations

import json
import logging
from collections import OrderedDict
from typing import Any

import box_webhooks
import changes
import facts
from box_errors import BoxSignInLost
from state import now_iso
from walker import KIND_FOLDER

logger = logging.getLogger(__name__)

KIND = "box.notification"
#: Triggers that name no file or folder: the webhook itself needs a look.
REPAIR_TRIGGERS = frozenset({"WEBHOOK.DELETED", "NO_ACTIVE_SESSION"})
#: How many event ids a container remembers (a retry of one event is a few seconds apart).
SEEN_EVENTS = 2000

_seen: OrderedDict[str, None] = OrderedDict()


def forget_seen() -> None:
    """Empty the container's memory of event ids (tests)."""
    _seen.clear()


def _remember(event_id: str) -> None:
    _seen[event_id] = None
    while len(_seen) > SEEN_EVENTS:
        _seen.popitem(last=False)


def is_sqs_event(event: Any) -> bool:
    records = event.get("Records") if isinstance(event, dict) else None
    return (
        isinstance(records, list)
        and bool(records)
        and all(isinstance(r, dict) and r.get("eventSource") == "aws:sqs" for r in records)
    )


def _hint(record: dict[str, Any]) -> dict[str, Any] | None:
    """The hint a record carries, or ``None`` when it is not a well-formed Box notification."""
    try:
        body = json.loads(record.get("body") or "")
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("kind") != KIND:
        return None
    hint = body.get("hint")
    if not isinstance(hint, dict):
        return None
    trigger = hint.get("trigger")
    event_id = hint.get("eventId")
    if not isinstance(trigger, str) or not isinstance(event_id, str) or not event_id:
        return None
    webhook_id = hint.get("webhookId")
    received = body.get("receivedAt")
    out: dict[str, Any] = {
        "trigger": trigger,
        "event_id": event_id,
        "webhook_id": webhook_id if isinstance(webhook_id, str) else None,
        "received_at": received if isinstance(received, str) else None,
        "type": None,
        "id": None,
    }
    if trigger in REPAIR_TRIGGERS:
        return out
    source_id = hint.get("sourceId")
    source_type = hint.get("sourceType")
    if (
        not isinstance(source_id, str)
        or not source_id.isdigit()
        or source_type not in ("file", "folder")
    ):
        return None
    if source_type == "folder" and source_id == "0":
        return None  # Box has no webhook on the root, so no notification names it
    out["type"], out["id"] = source_type, source_id
    return out


def handle_batch(worker: Any, event: dict[str, Any]) -> dict[str, Any]:
    """Look up each hinted item once. A hint that cannot be used is dropped (it is not
    retried: it will never be usable); a look-up that fails is a batch item failure."""
    settings = worker.settings()
    failures: list[dict[str, str]] = []
    if worker.rows.closing(worker.now()) or worker.hooks_paused():
        return {"batchItemFailures": failures}
    ctx = worker.ctx(settings)
    own = box_webhooks.own_ids(ctx.rows)
    seen: set[tuple[str, str]] = set()
    accepted: list[str] = []
    looked_up: list[str] = []
    repair = False
    for record in event["Records"]:
        hint = _hint(record)
        if hint is None:
            logger.warning("Hint dropped: not a Box notification")
            continue
        if hint["webhook_id"] not in own:
            logger.warning("Hint dropped: not one of this connector's webhooks")
            continue
        if hint["event_id"] in _seen:
            continue
        accepted.append(hint["received_at"] or now_iso(worker.now()))
        if hint["trigger"] in REPAIR_TRIGGERS:
            repair = True
            _remember(hint["event_id"])
            continue
        item = (hint["type"], hint["id"])
        if item in seen:
            _remember(hint["event_id"])
            continue
        seen.add(item)
        try:
            if hint["type"] == "file":
                changes.look_up_file(ctx, hint["id"])
                looked_up.append(hint["id"])
            else:
                changes.look_up_folder(
                    ctx,
                    hint["id"],
                    lambda kind, folders: worker._start_walk(ctx, kind or KIND_FOLDER, folders),
                )
        except BoxSignInLost:
            failures.append({"itemIdentifier": record.get("messageId", "")})
            continue
        except Exception as exc:  # noqa: BLE001 — only this hint is retried
            logger.warning("Hint not applied", extra={"error_type": type(exc).__name__})
            failures.append({"itemIdentifier": record.get("messageId", "")})
            continue
        _remember(hint["event_id"])
    if looked_up:
        # A rename, move, trash or restore of a file whose asset is known reaches the asset
        # now; a failure leaves the FACTS# marker for the report function and the check.
        facts.report_now(ctx, worker.platform, looked_up)
    if accepted:
        box_webhooks.mark_delivery(ctx.rows, max(accepted))
    if repair:
        try:
            worker.check_webhooks(ctx)
        except Exception as exc:  # noqa: BLE001 — the next safety check does it
            logger.warning("Webhook check not done", extra={"error_type": type(exc).__name__})
    return {"batchItemFailures": failures}
