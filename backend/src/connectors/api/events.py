"""Event publishing utilities for the Connector Service.

``EventPublisher`` is a thin adapter over ``shared_utilities.events.publish_detail``
that keeps the connector handlers' calling convention and camelCase envelope.

"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from aws_lambda_powertools import Logger
from shared_utilities.events import publish_detail

logger = Logger(child=True)


class EventSources:
    """Event source identifiers."""

    CONNECTOR_SERVICE = "media-lake.connectors"
    CONNECTORS = CONNECTOR_SERVICE  # Alias for convenience


class EventPublisher:
    """Thin adapter over :func:`shared_utilities.events.publish_detail`.

    Kept for its calling convention (explicit ``tenant_id`` /
    ``correlation_id`` / ``performed_by`` arguments) and for the camelCase
    ``version: 2.0`` envelope connector consumers already read
    (``eventId``, ``tenantId``, ``correlationId``, ``performedBy``). The
    platform snake_case envelope is stamped by the shared publisher with the
    SAME values, so this class no longer carries a second implementation of
    the envelope or of the EventBridge call: a rejected entry is
    logged, counted and reported as ``None`` by the shared path.
    """

    def __init__(
        self,
        event_bus_name: str,
        events_client: Any = None,
    ) -> None:
        """Initialize event publisher.

        Args:
            event_bus_name: EventBridge event bus name (required)
            events_client: Optional boto3 events client (for testing)
        """
        self.event_bus_name = event_bus_name
        self._client = events_client

    def publish(
        self,
        source: str,
        detail_type: str,
        tenant_id: str,
        correlation_id: str,
        performed_by: str,
        detail: dict[str, Any],
    ) -> str:
        """Publish an event to EventBridge.

        Args:
            source: Event source (e.g., "media-lake.connectors")
            detail_type: Event type (e.g., "ConnectorCreated")
            tenant_id: Tenant ID for the event
            correlation_id: Request correlation ID
            performed_by: User or system that triggered the event
            detail: Event-specific detail payload

        Returns:
            Event ID assigned to the event. Publishing is best-effort: a
            failed or rejected entry is logged and counted by the shared
            publisher and the id is still returned for the caller's response.
        """
        event_id = str(uuid.uuid4())
        timestamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")

        enriched = {
            "version": "2.0",
            "eventId": event_id,
            "tenantId": tenant_id,
            "correlationId": correlation_id,
            "timestamp": timestamp,
            "performedBy": performed_by,
            **detail,
            # Platform envelope, same values as the camelCase keys above so
            # the shared publisher keeps them rather than minting new ones.
            "event_id": event_id,
            "correlation_id": correlation_id,
            "performed_by": performed_by,
        }
        if (
            publish_detail(
                source,
                detail_type,
                enriched,
                tenant_id=tenant_id,
                event_bus_name=self.event_bus_name,
                client=self._client,
            )
            is None
        ):
            logger.warning(
                "Failed to publish event",
                extra={"detail_type": detail_type, "event_id": event_id},
            )
        return event_id
