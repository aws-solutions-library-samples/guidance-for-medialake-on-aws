"""Connector storage-root snapshots, read from the connectors API (never its table).

``GET /connectors/{id}/storage-root`` and ``GET /connectors/storage-roots`` answer the
lifecycle-event detail that describes each connector now (see the connectors route
``routes/storage_roots.py``). The assets domain applies them exactly like the events, so
a snapshot can only repair a missing or older root; it never overrides a newer one.

The tenant travels in ``X-Tenant-ID``; another tenant's connector answers 404 like an
absent one. ``GET /tenants`` (``platform.tenants:read``) is used only by the reconciler.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: The assets API's service identity (``SERVICE#asset-service``: ``connectors:read``).
API_SOURCE_SERVICE = "asset-service"
#: The reconciler's identity (``platform.tenants:read``, ``connectors:list``).
RECONCILER_SOURCE_SERVICE = "assets-roots-reconciler"


class ConnectorsUnavailable(RuntimeError):
    """The connectors API could not be reached or answered with an error."""


@dataclass(frozen=True)
class Snapshot:
    detail_type: str
    detail: dict[str, Any]


def _base_url() -> str:
    return os.environ.get("PLATFORM_API_BASE_URL", "").rstrip("/")


def _get(path: str, *, tenant_id: str, source_service: str, timeout: float) -> tuple[int, Any]:
    base = _base_url()
    if not base:
        raise ConnectorsUnavailable("PLATFORM_API_BASE_URL is not configured")
    from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy (test seams)

    try:
        response = signed_request(
            "GET",
            f"{base}{path}",
            headers={
                "X-Tenant-ID": tenant_id,
                "X-Source-Service": source_service,
                "Accept": "application/json",
            },
            timeout=timeout,
        )
    except Exception as exc:  # requests/botocore failures
        raise ConnectorsUnavailable(f"GET {path} failed: {exc}") from exc
    try:
        body = response.json() if response.content else {}
    except ValueError:
        body = {}
    return response.status_code, body


def _snapshot(item: Any) -> Snapshot | None:
    if not isinstance(item, dict):
        return None
    detail_type = str(item.get("detailType") or "")
    detail = item.get("detail")
    if not detail_type or not isinstance(detail, dict):
        return None
    return Snapshot(detail_type=detail_type, detail=detail)


def _data(body: Any) -> Any:
    return body.get("data") if isinstance(body, dict) else None


def get_snapshot(
    tenant_id: str,
    connector_id: str,
    *,
    source_service: str = API_SOURCE_SERVICE,
    # A repair happens once per missing root, and a cold connectors Lambda plus the
    # authorizer took over 3 s on a test deployment, which failed the repair it exists for.
    timeout: float = 8.0,
) -> Snapshot | None:
    """One connector's snapshot; ``None`` when the tenant has no such connector.

    Raises:
        ConnectorsUnavailable: the API failed (anything other than 200 or 404).
    """
    status, body = _get(
        f"/connectors/{quote(connector_id, safe='')}/storage-root",
        tenant_id=tenant_id,
        source_service=source_service,
        timeout=timeout,
    )
    if status == 404:
        return None
    if status != 200:
        raise ConnectorsUnavailable(f"storage-root snapshot answered {status}")
    return _snapshot(_data(body))


def get_copiers(
    tenant_id: str,
    connector_id: str,
    *,
    source_service: str = API_SOURCE_SERVICE,
    timeout: float = 8.0,
) -> dict[str, str]:
    """``copier id -> path`` for the connectors that copy into ``connector_id`` (none
    when the tenant has no such connector).

    Raises:
        ConnectorsUnavailable: the API failed (anything other than 200 or 404).
    """
    status, body = _get(
        f"/connectors/{quote(connector_id, safe='')}/copy-targets",
        tenant_id=tenant_id,
        source_service=source_service,
        timeout=timeout,
    )
    if status == 404:
        return {}
    if status != 200:
        raise ConnectorsUnavailable(f"copy-targets answered {status}")
    data = _data(body)
    copiers = data.get("copiers") if isinstance(data, dict) else None
    out: dict[str, str] = {}
    for row in copiers or []:
        if isinstance(row, dict) and isinstance(row.get("connectorId"), str):
            out[row["connectorId"]] = str(row.get("prefix") or "")
    return out


def list_snapshots(
    tenant_id: str,
    *,
    source_service: str = RECONCILER_SOURCE_SERVICE,
    timeout: float = 10.0,
) -> list[Snapshot]:
    """Every connector of the tenant (deleted ones included) as a snapshot.

    Raises:
        ConnectorsUnavailable: the API failed.
    """
    status, body = _get(
        "/connectors/storage-roots",
        tenant_id=tenant_id,
        source_service=source_service,
        timeout=timeout,
    )
    if status != 200:
        raise ConnectorsUnavailable(f"storage-roots list answered {status}")
    data = _data(body)
    items = data.get("items") if isinstance(data, dict) else data
    return [s for s in (_snapshot(i) for i in (items or [])) if s is not None]


def list_tenant_ids(*, timeout: float = 10.0) -> list[str]:
    """Every active tenant id, through ``GET /tenants?status=active``.

    Raises:
        ConnectorsUnavailable: the API failed.
    """
    status, body = _get(
        "/tenants?status=active",
        tenant_id=os.environ.get("DEFAULT_TENANT_ID", "default"),
        source_service=RECONCILER_SOURCE_SERVICE,
        timeout=timeout,
    )
    if status != 200:
        raise ConnectorsUnavailable(f"GET /tenants answered {status}: {json.dumps(body)[:200]}")
    data = _data(body)
    items = data.get("items") if isinstance(data, dict) else data
    ids = [
        str(t.get("tenantId") or t.get("tenant_id") or "")
        for t in (items or [])
        if isinstance(t, dict)
    ]
    return sorted({i for i in ids if i})
