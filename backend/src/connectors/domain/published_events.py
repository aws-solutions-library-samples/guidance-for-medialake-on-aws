"""What a connector worker that declares ``publish_events`` may put on the platform bus.

The worker role's ``events:PutEvents`` statement is conditioned on ``events:source`` and
``events:detail-type`` (live-source): a worker can publish only its
own type's events, as ``media-lake.connectors``, never another domain's. The detail types
are per connector type; a type that is not listed gets no statement, so declaring the
capability alone grants nothing.

Pure: no AWS imports.
"""

from __future__ import annotations

from shared_utilities.event_constants import EventSources, EventTypes

__all__ = ["CONNECTOR_EVENT_SOURCE", "PUBLISHED_DETAIL_TYPES", "published_detail_types"]

#: The ``Source`` of every event a connector worker publishes.
CONNECTOR_EVENT_SOURCE = EventSources.CONNECTORS

#: Connector type -> the detail types its worker publishes.
PUBLISHED_DETAIL_TYPES: dict[str, tuple[str, ...]] = {
    # The TAMS store events and the connector's three observations (TAMS 1.0.0).
    "tams": (
        EventTypes.TAMS_FLOW_SEGMENTS_ADDED,
        EventTypes.TAMS_FLOW_SEGMENTS_DELETED,
        EventTypes.TAMS_FLOW_CREATED,
        EventTypes.TAMS_FLOW_UPDATED,
        EventTypes.TAMS_FLOW_DELETED,
        EventTypes.TAMS_SOURCE_CREATED,
        EventTypes.TAMS_SOURCE_UPDATED,
        EventTypes.TAMS_SOURCE_DELETED,
        EventTypes.TAMS_SOURCE_WATCHED,
        EventTypes.TAMS_SOURCE_IDLE,
        EventTypes.TAMS_RENDITIONS_REFRESH_DUE,
    ),
}


def published_detail_types(connector_type: str) -> tuple[str, ...]:
    """The detail types a ``connector_type`` worker may publish (``()`` for none)."""
    return PUBLISHED_DETAIL_TYPES.get(str(connector_type or "").strip().lower(), ())
