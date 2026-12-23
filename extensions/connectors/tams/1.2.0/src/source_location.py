"""The source asset location a TAMS Source registers as.

The platform's contract (``contracts/source-asset-location``) is the same for every
live-source connector: ``provider: source``, identity ``source://{store}/{sourceRef}``,
and an opaque locator that names the ``sourceRef``. This module is where TAMS decides
what goes in it:

* ``store`` is the TAMS API's host name — the same store reached through a re-created
  connector or integration yields the same identity, so its sources' assets are adopted
  rather than duplicated;
* ``sourceRef`` is the lower-cased Source id (a UUID), the ref the connector's sources
  API and read route already use;
* the locator's ``endpoint`` and ``flowId`` are resolution hints only: the endpoint is
  the TAMS API (never a storage URL) and the Flow id is disposable — it never
  participates in identity and is refreshed on every re-registration.

Pure: no AWS, no I/O.
"""

from __future__ import annotations

import re
from typing import Any

from shared_utilities.tams import store_host

PROVIDER = "source"

_SOURCE_ID = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def source_ref_for(source_id: str) -> str:
    """The platform ``sourceRef`` of a TAMS Source: its id, lower-cased."""
    if not isinstance(source_id, str) or _SOURCE_ID.fullmatch(source_id) is None:
        raise ValueError(f"invalid TAMS Source id: {source_id!r}")
    return source_id.lower()


def store_for(endpoint: str) -> str:
    """The store token of a TAMS API: its host name, lower-cased (the shared
    :func:`shared_utilities.tams.store_host`, so identity URIs match the probe's)."""
    return store_host(endpoint)


def source_identity_uri(endpoint: str, source_id: str) -> str:
    return f"{PROVIDER}://{store_for(endpoint)}/{source_ref_for(source_id)}"


def source_location(endpoint: str, source_id: str, flow_id: str) -> dict[str, Any]:
    """The ``storageLocation`` a Source registers with."""
    return {
        "provider": PROVIDER,
        "uri": source_identity_uri(endpoint, source_id),
        "locator": {
            "sourceRef": source_ref_for(source_id),
            "endpoint": endpoint.rstrip("/"),
            "flowId": flow_id,
        },
    }
