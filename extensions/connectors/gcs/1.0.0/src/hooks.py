"""Google Cloud Storage notices: from a hooks-queue message to a hint (design 6.4).

A push from Pub/Sub reaches the connector as a message on its hooks queue (the webhooks
service verified the signed push token and kept seven fields): ``{"kind": "gcs.notification",
"hint": {"eventType", "bucket", "name", "generation", "overwrittenByGeneration"?,
"eventTime"?, "messageId"}, "receivedAt"}`` (``contracts/webhooks/gcs-notification``).
The shared worker looks at the object a hint names; this module only says whether a notice
asks for a look:

========================================  =============================================
Notice                                    Worker's action
========================================  =============================================
``OBJECT_FINALIZE``                       Read the object; copy it when it is new or changed.
``OBJECT_DELETE`` overwritten by a        Ignore: the finalize notice of the new generation
generation                                follows.
``OBJECT_DELETE``                         Read the object; when it is gone, report it removed.
``OBJECT_ARCHIVE``                        As delete (a bucket that keeps versions).
``OBJECT_METADATA_UPDATE``                Ignore in this version.
========================================  =============================================
"""

from __future__ import annotations

from typing import Any

from shared_utilities.copy_worker.hints import Hint

KIND = "gcs.notification"
_LOOK = frozenset({"OBJECT_FINALIZE", "OBJECT_DELETE", "OBJECT_ARCHIVE"})


def parse_hint(body: dict[str, Any]) -> Hint | None:
    """The hint a message carries, or ``None`` when it is not a well-formed notice."""
    if body.get("kind") != KIND:
        return None
    hint = body.get("hint")
    if not isinstance(hint, dict):
        return None
    event_type = hint.get("eventType")
    bucket = hint.get("bucket")
    name = hint.get("name")
    message_id = hint.get("messageId")
    if not all(isinstance(v, str) and v for v in (event_type, bucket, name, message_id)):
        return None
    overwritten = hint.get("overwrittenByGeneration")
    look = event_type in _LOOK
    if event_type == "OBJECT_DELETE" and overwritten:
        look = False
    received = body.get("receivedAt")
    return Hint(
        name=name,
        bucket=bucket,
        message_id=message_id,
        look=look,
        received_at=received if isinstance(received, str) else None,
    )
