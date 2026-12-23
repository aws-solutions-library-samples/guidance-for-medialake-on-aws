"""The asset snapshot an asset-sourced relationship carries, from the assets API.

``GET /assets/{asset_id}/link-snapshot?fields=…`` over the shared gateway, SigV4-signed as
``entity-service`` (``assets:read`` in its ceiling). The assets service builds the snapshot
from its own records, so this service never reads the assets index.

**Fails loudly.** A missing asset is ``None`` (the edge shows a tombstone); every other
failure raises, so the message is retried from the queue rather than projected with a stale
or empty snapshot.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger

from shared_utilities.service_urls import ServicePaths, service_url

logger = Logger()

_TIMEOUT_SECONDS = 10.0


class AssetSnapshotUnavailable(RuntimeError):
    """The assets API did not answer with a snapshot; the message should be retried."""


def fetch_link_snapshot(
    tenant_id: str, asset_id: str, fields: Iterable[str]
) -> dict[str, Any] | None:
    """``{"display": {...}, "predicates": {...}}`` for one asset, or ``None`` when it is gone.

    Raises:
        AssetSnapshotUnavailable: a transport failure, a non-2xx other than 404, or a
            malformed body.
    """
    from infra.sigv4 import signed_request  # noqa: PLC0415 - lazy (test seams)

    names = ",".join(dict.fromkeys(str(f) for f in fields))
    path = f"{quote(asset_id, safe='')}/link-snapshot"
    url = service_url(ServicePaths.ASSETS, path)
    if names:
        # The comma is encoded too: SigV4 signs the query as it is written, AWS
        # checks it with every reserved character encoded, and a bare comma made
        # a private API answer 403 INVALID_SIGNATURE. The route reads the decoded value.
        url = f"{url}?fields={quote(names, safe='')}"
    try:
        response = signed_request(
            "GET",
            url,
            headers={"X-Tenant-ID": tenant_id, "X-Source-Service": "entity-service"},
            timeout=_TIMEOUT_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 - every transport failure is a retry
        raise AssetSnapshotUnavailable(f"assets API unreachable for {asset_id}: {exc}") from exc
    if response.status_code == 404:
        return None
    if not 200 <= response.status_code < 300:
        raise AssetSnapshotUnavailable(
            f"assets API answered {response.status_code} for {asset_id}'s link snapshot"
        )
    try:
        data = (response.json() or {}).get("data")
    except ValueError:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("display"), dict):
        raise AssetSnapshotUnavailable(f"malformed link snapshot for {asset_id}")
    return {"display": data["display"], "predicates": dict(data.get("predicates") or {})}


def tombstone_display() -> dict[str, Any]:
    """The display of an asset that no longer exists."""
    return {
        "title": "",
        "subtitle": None,
        "thumbnail": None,
        "type": "",
        "tombstone": True,
        "status": "gone",
    }
