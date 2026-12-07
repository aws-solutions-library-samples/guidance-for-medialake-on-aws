"""Dashboard → realtime channel publishing (owned by the dashboard domain).

A dashboard layout change fans out to the acting user's personal channel
``dashboard:user:{userId}`` so their OTHER devices refresh the layout. The
payload carries only ``dashboard_id`` + ``action`` — enough for the frontend to
invalidate the right queries, with no cross-user data by construction (the
channel is per-user and the subscribe hook is gated to the channel's own user).

Previously this mapping + a bespoke fan-out Lambda lived in the notifications
``realtime`` package; it now lives in the dashboard domain and publishes a
``RealtimePublishRequested`` envelope through the shared transport, so the
transport carries no per-domain code.
"""

from __future__ import annotations

from aws_lambda_powertools import Logger

from shared_utilities.event_constants import EventSources
from shared_utilities.events import publish_realtime

logger = Logger(child=True)

DASHBOARD_LAYOUT_UPDATED = "DashboardLayoutUpdated"


def publish_layout_updated(*, tenant_id: str, user_id: str, dashboard_id: str, action: str) -> None:
    """Publish a dashboard-layout-updated realtime envelope to the user's channel.

    Best-effort: realtime notification is a side effect of a write that has
    already committed, so a publish failure must never propagate to the caller.
    ``publish_realtime`` is already fire-and-forget, but we guard here too so the
    dashboard write flow is unconditionally insulated.
    """
    if not (tenant_id and user_id and dashboard_id):
        return
    try:
        publish_realtime(
            source=EventSources.DASHBOARD,
            tenant_id=tenant_id,
            channels=[f"dashboard:user:{user_id}"],
            message_type=DASHBOARD_LAYOUT_UPDATED,
            payload={
                "type": DASHBOARD_LAYOUT_UPDATED,
                "dashboard_id": dashboard_id,
                "action": action,
            },
        )
    except Exception:  # noqa: BLE001 — never fail a committed write on a realtime push
        logger.warning(
            "Failed to publish dashboard layout realtime update",
            extra={"dashboard_id": dashboard_id, "action": action},
        )
