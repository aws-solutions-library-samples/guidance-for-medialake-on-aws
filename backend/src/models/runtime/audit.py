"""The runtime-model audit port, shared by ``deploy_model`` and ``modelctl-api``.

Every runtime model event is written with tenant ``PLATFORM`` through the existing audit
indexer path: ``shared_utilities.events.publish_detail`` on the platform bus with source
``media-lake.models``, which the audit stack's ``AllDomainEventsRule`` indexes. The actor
is a user ID (an API caller) or a ``system`` component name (the worker, the reconcile
job), and every event carries ``location_id``, ``driver_id`` and
``driver_version``.

No module here imports an AWS SDK directly.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol

from aws_lambda_powertools import Logger

__all__ = ["AuditSink", "EventBridgeAuditSink"]

logger = Logger(child=True)


class AuditSink(Protocol):
    def emit(self, detail_type: str, detail: Mapping[str, Any]) -> None: ...


class EventBridgeAuditSink:
    """Publishes audit events where the audit indexer picks them up (tenant ``PLATFORM``)."""

    def __init__(self, *, event_bus_name: str | None = None) -> None:
        self._bus = event_bus_name

    def emit(self, detail_type: str, detail: Mapping[str, Any]) -> None:
        from shared_utilities.event_constants import EventSources  # noqa: PLC0415
        from shared_utilities.events import publish_detail  # noqa: PLC0415
        from shared_utilities.reserved_tenants import PLATFORM_TENANT_ID  # noqa: PLC0415

        event_id = publish_detail(
            EventSources.MODELS,
            detail_type,
            detail,
            tenant_id=PLATFORM_TENANT_ID,
            event_bus_name=self._bus,
        )
        if event_id is None:
            # publish_detail already logged and counted it; say which transition was lost.
            logger.error(
                "runtime model audit event not published",
                extra={"detail_type": detail_type, "deployment_id": detail.get("deployment_id")},
            )
