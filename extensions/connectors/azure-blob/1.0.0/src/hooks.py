"""Azure Blob notices: from a hooks-queue message to a hint (design 7.4, E3).

A delivery from Event Grid reaches the connector as a message on its hooks queue (the webhooks
service verified the delivery's key and kept eight fields): ``{"kind": "azure.notification",
"hint": {"eventType", "url", "eTag"?, "sequencer"?, "eventTime"?, "eventId", "blobType"?,
"contentLength"?}, "receivedAt"}`` (``contracts/webhooks/azure-notification``). The shared
worker looks at the blob a hint names; this module only says which blob that is and whether
the notice asks for a look:

========================================  =============================================
Notice                                    Worker's action
========================================  =============================================
``Microsoft.Storage.BlobCreated``         Read the blob; copy it when it is new or changed.
``Microsoft.Storage.BlobDeleted``         Read the blob; when it is gone, report it removed.
anything else (a rename, a tier change)   Ignore in this version (counted as an arrival).
========================================  =============================================

The blob's name is everything after the container in ``url``
(``https://{account}.blob.core.windows.net/{container}/{name}``), taken as it is: Event Grid
does not percent-encode it. Seen on a real account: the names ``name with spaces.png``,
``hash#percent%plus+and&.png``, ``literal%20not-a-space.png`` and
``question?equals=semi;colon.png`` each arrived as written. The hint's "place" is
``{account}/{container}``: the shared worker drops a hint whose place is not this connector's.
A URL that is not a blob address on the public blob endpoint is not a hint.
"""

from __future__ import annotations

import re
from typing import Any

import config as cfg
from shared_utilities.copy_worker.hints import Hint

KIND = "azure.notification"
BLOB_CREATED = "Microsoft.Storage.BlobCreated"
BLOB_DELETED = "Microsoft.Storage.BlobDeleted"
_LOOK = frozenset({BLOB_CREATED, BLOB_DELETED})
_SUFFIX = ".blob.core.windows.net"


_SCHEME = "https://"
_ACCOUNT = re.compile(r"^[a-z0-9]{3,24}$")
_CONTAINER = re.compile(r"^[a-z0-9]([a-z0-9-]{1,61}[a-z0-9])$")


def blob_address(url: str) -> tuple[str, str, str] | None:
    """``(account, container, name)`` of a blob URL, or ``None`` when it is not one.

    The URL is read as text, never as a URL: everything after the container's ``/`` is the
    name. Parsed as a URL, a ``#`` or a ``?`` in a name would cut the name short and a
    ``%20`` would become a space.
    """
    if not url.startswith(_SCHEME):
        return None
    host, slash, path = url[len(_SCHEME) :].partition("/")
    host = host.lower()
    if not slash or not host.endswith(_SUFFIX):
        return None
    account = host[: -len(_SUFFIX)]
    container, slash, name = path.partition("/")
    if not _ACCOUNT.match(account) or not _CONTAINER.match(container) or not slash or not name:
        return None
    return account, container, name


def parse_hint(body: dict[str, Any]) -> Hint | None:
    """The hint a message carries, or ``None`` when it is not a well-formed notice."""
    if body.get("kind") != KIND:
        return None
    hint = body.get("hint")
    if not isinstance(hint, dict):
        return None
    event_type = hint.get("eventType")
    url = hint.get("url")
    event_id = hint.get("eventId")
    if not all(isinstance(v, str) and v for v in (event_type, url, event_id)):
        return None
    address = blob_address(url)
    if address is None:
        return None
    account, container, name = address
    received = body.get("receivedAt")
    return Hint(
        name=name,
        bucket=cfg.source_of(account, container),
        message_id=event_id,
        look=event_type in _LOOK,
        received_at=received if isinstance(received, str) else None,
    )
