"""Self-contained EventBridge audit emitter for the custom authorizer.

Every authorization decision — permit or deny —
is emitted onto the standard EventBridge audit bus so the audit service
ingests it (its ``AllDomainEventsRule`` matches ``source = media-lake.*``).

The authorizer is a ``Code.from_asset()`` bundle and **cannot import the shared
Lambda layer** (import isolation — same constraint as ``permissions.py`` and
``avp_client.py``). So this module keeps a **self-contained** ``boto3`` EventBridge
``put_events`` call and a local copy of the canonical source/detail-type strings
that also live in ``shared_utilities.event_constants`` (``EventSources.AUTH`` /
``EventTypes.AUTHORIZATION_DECISION``) — the two copies MUST stay in sync.

Emission is **fire-and-forget**: any failure is swallowed (logged at warning)
so an audit-publish error can never change the authorization outcome or add
latency to the hot path. The decision itself remains fail-closed; only
the audit side-channel is best-effort.

The EventBridge client is built at import, on its own ``boto3`` session, so it exists
before the first request (the handler imports this module during the Lambda init, as it
builds its ``AVPClient`` there too). The audit runs on the handler's audit thread
beside the request's first DynamoDB read, and the default ``boto3`` session is not safe
to build clients from on two threads at once; a separate session is never shared. If
the import-time build fails, the first audit builds the client under a lock.

**EventsV2.** When ``EVENT_BUS_ARN`` names an EventsV2 bus the decision goes there
through the ``eventbridgev2`` client, as every other publisher does
(``shared_utilities.events``). A decision is telemetry, so each one is its own event
group: grouping by principal or tenant would let one undeliverable record hold back
every later decision for that principal. The dedup key binds source, detail type
and event id, matching the shared publisher. Without ``EVENT_BUS_ARN``, or if the V2
client is unavailable, the classic path runs unchanged. The V2 client is built the
same way as the classic one: at import on its own session, else once under the lock.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger

logger = Logger(child=True)

# Canonical strings — kept in sync with shared_utilities.event_constants
# (EventSources.AUTH / EventTypes.AUTHORIZATION_DECISION). The authorizer bundle
# cannot import the layer, so these are self-contained copies.
EVENT_SOURCE_AUTH = "media-lake.auth"
DETAIL_TYPE_AUTHORIZATION_DECISION = "AuthorizationDecision"

_client_lock = threading.Lock()


def _new_client() -> Any:
    """An EventBridge client on its own session (never the default session, which the
    request thread uses for its DynamoDB resource)."""
    return boto3.session.Session().client("events")


def _import_client() -> Any:
    try:
        return _new_client()
    except Exception as exc:  # noqa: BLE001 — audit is best-effort; retried on first use
        logger.warning(
            "Audit EventBridge client not built at import; building it on first use",
            extra={"error": str(exc)},
        )
        return None


_events_client: Any = _import_client()


def _new_v2_client() -> Any:
    """An EventsV2 client on its own session (botocore >= 1.44), for the same reason."""
    return boto3.session.Session().client("eventbridgev2")


def _import_v2_client() -> Any:
    if ":event-busv2/" not in os.environ.get("EVENT_BUS_ARN", ""):
        return None
    try:
        return _new_v2_client()
    except Exception as exc:  # noqa: BLE001 — audit is best-effort; retried on first use
        logger.warning(
            "Audit EventsV2 client not built at import; building it on first use",
            extra={"error": str(exc)},
        )
        return None


_events_v2_client: Any = _import_v2_client()


def _get_client() -> Any:
    """The EventBridge client: the one built at import, else built once under a lock."""
    global _events_client
    client = _events_client
    if client is None:
        with _client_lock:
            if _events_client is None:
                _events_client = _new_client()
            client = _events_client
    return client


def _get_v2_client() -> Any:
    """The EventsV2 client: the one built at import, else built once under a lock."""
    global _events_v2_client
    client = _events_v2_client
    if client is None:
        with _client_lock:
            if _events_v2_client is None:
                _events_v2_client = _new_v2_client()
            client = _events_v2_client
    return client


def _put_v2(bus_arn: str, payload: dict[str, Any], event_id: str) -> bool:
    """Publish to EventsV2. ``True`` = accepted (or deduplicated)."""
    tenant = str(payload.get("tenant_id") or "_")
    response = _get_v2_client().put_events(
        EventBusArn=bus_arn,
        Entries=[
            {
                "Source": EVENT_SOURCE_AUTH,
                "DetailType": DETAIL_TYPE_AUTHORIZATION_DECISION,
                "Detail": json.dumps(payload, default=str),
                "SystemMetadata": {
                    "EventGroupId": f"{tenant}:event:{event_id}"[:128],
                    "DeduplicationId": hashlib.sha256(
                        f"{EVENT_SOURCE_AUTH}|{DETAIL_TYPE_AUTHORIZATION_DECISION}|{event_id}".encode()
                    ).hexdigest(),
                },
            }
        ],
    )
    entries = response.get("Entries") if isinstance(response, dict) else None
    return not (isinstance(entries, list) and entries and entries[0].get("ErrorCode"))


def emit_authorization_decision(detail: dict[str, Any]) -> str | None:
    """Publish an authorization-decision audit event (fire-and-forget).

    Builds the standard event envelope the audit worker expects
    (``event_id``, ``tenant_id``, ``correlation_id``, ``timestamp``,
    ``performed_by``) around the supplied ``detail`` and emits it to the bus
    named by ``EVENT_BUS_NAME``. Never raises — a missing bus name or any
    ``put_events`` failure is logged and swallowed so the authorization
    decision and the request path are unaffected.

    Args:
        detail: Decision detail — expected keys include ``decision``,
            ``reasons``, ``principal_id``, ``principal_type``, ``action``,
            ``resource``, ``tenant_id``, ``performed_by``, ``correlation_id``,
            ``duration_ms``, and ``severity``.

    Returns:
        The generated event ID on success, or ``None`` if emission was
        suppressed (no bus configured) or failed.
    """
    bus = os.environ.get("EVENT_BUS_NAME", "")
    bus_arn = os.environ.get("EVENT_BUS_ARN", "")
    v2 = bus_arn if ":event-busv2/" in bus_arn else ""
    if not bus and not v2:
        # No bus configured (e.g. local/test) — nothing to emit. Not an error:
        # audit emission is a best-effort side-channel.
        logger.debug("EVENT_BUS_NAME not set; skipping audit emission")
        return None

    event_id = str(uuid.uuid4())
    payload = dict(detail)
    # Envelope fields the audit worker / validate_event_detail require.
    payload.setdefault("event_id", event_id)
    payload.setdefault("timestamp", datetime.now(UTC).isoformat().replace("+00:00", "Z"))

    if v2:
        try:
            if _put_v2(v2, payload, str(payload["event_id"])):
                return payload.get("event_id", event_id)
            logger.warning(
                "EventsV2 rejected the authorization-decision audit event (swallowed)",
                extra={"correlation_id": detail.get("correlation_id")},
            )
            return None
        except Exception as exc:  # noqa: BLE001 — fire-and-forget, must never raise
            if not bus:
                logger.warning(
                    "Failed to emit authorization-decision audit event (swallowed)",
                    extra={"error": str(exc), "correlation_id": detail.get("correlation_id")},
                )
                return None
            # No V2 client here (old botocore) or the endpoint failed: fall back to
            # classic, which the bridge-era bus still serves.
            logger.warning(
                "EventsV2 publish failed; using the classic bus", extra={"error": str(exc)}
            )

    try:
        _get_client().put_events(
            Entries=[
                {
                    "Source": EVENT_SOURCE_AUTH,
                    "DetailType": DETAIL_TYPE_AUTHORIZATION_DECISION,
                    "Detail": json.dumps(payload, default=str),
                    "EventBusName": bus,
                }
            ]
        )
        return payload.get("event_id", event_id)
    except Exception as exc:  # noqa: BLE001 — fire-and-forget, must never raise
        logger.warning(
            "Failed to emit authorization-decision audit event (swallowed)",
            extra={"error": str(exc), "correlation_id": detail.get("correlation_id")},
        )
        return None
