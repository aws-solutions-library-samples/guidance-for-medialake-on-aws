"""Read a namespace's write mode from the Schema Service, for deploy-time advice.

A compound trigger's metadata condition waits for a namespace to reach
``production``. If a tenant governs that namespace (``writeMode`` ``gated`` or
``review``), every producer write lands as a CANDIDATE instead — the condition is
satisfied only when a human (or the gate) promotes it, which is a very different
latency than the author of the pipeline probably expects (a known limitation). The
deploy warns; it does not refuse, because governance is the tenant's deliberate
choice and the trigger handles promotion correctly.

Advisory only, so every failure shape is "unknown" (``None``), never a refusal.
The endpoint is the same one the assets write path resolves policy from
(``GET /schemas/blocks/by-namespace/{ns}/config``), so the answer here is the
answer the write will get.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from shared_utilities.service_urls import base_url_configured, get_base_url

from .sigv4_http import signed_get

logger = logging.getLogger(__name__)

#: Write modes whose writes land as candidates rather than production.
GOVERNED_WRITE_MODES = frozenset({"gated", "review"})

_TIMEOUT_SECONDS = 5.0


def namespace_write_mode(tenant_id: str, namespace: str) -> str | None:
    """``direct`` / ``gated`` / ``review`` for the tenant's namespace, or ``None``.

    ``None`` means the answer could not be established (no base URL, network or
    server error, unexpected body) — callers must treat it as "no advice", not
    as ungoverned. An authoritative 404 is ungoverned → ``direct``.
    """
    if not base_url_configured():
        return None
    url = f"{get_base_url()}/schemas/blocks/by-namespace/{quote(namespace, safe='')}/config"
    try:
        resp = signed_get(url, tenant_id=tenant_id, timeout=_TIMEOUT_SECONDS)
    except Exception:  # noqa: BLE001 — advisory read; any failure is "unknown"
        logger.warning(
            "Namespace governance lookup failed", extra={"namespace": namespace}, exc_info=True
        )
        return None
    if resp.status_code == 404:
        return "direct"
    if resp.status_code != 200:
        return None
    try:
        data = (resp.json() or {}).get("data")
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    promotion = data.get("promotionPolicy")
    if promotion is None:
        return "direct"
    if not isinstance(promotion, dict):
        return None
    mode = promotion.get("writeMode", "direct")
    return mode if isinstance(mode, str) and mode else "direct"
