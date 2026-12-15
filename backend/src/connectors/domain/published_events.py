"""What a connector worker that declares ``publish_events`` may put on the platform bus.

The worker role's ``events:PutEvents`` statement is conditioned on ``events:source`` and
``events:detail-type`` (live-source): a worker can publish only its
own type's events, as ``media-lake.connectors``, never another domain's.

A version names its detail types in its template (``published_events``); the platform
accepts only names in :data:`CONNECTOR_DETAIL_TYPES`, the connector-owned ceiling, so a
template cannot grant another domain's events. A version that declares none (TAMS 1.0.0)
keeps the per-type table :data:`PUBLISHED_DETAIL_TYPES`. A type with neither gets no
statement, so declaring the capability alone grants nothing.

Pure: no AWS imports.
"""

from __future__ import annotations

from collections.abc import Sequence

from shared_utilities.event_constants import EventSources, EventTypes

__all__ = [
    "CONNECTOR_DETAIL_TYPES",
    "CONNECTOR_EVENT_SOURCE",
    "PUBLISHED_DETAIL_TYPES",
    "published_detail_types",
]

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


#: Every detail type a connector template may name in ``published_events``.
CONNECTOR_DETAIL_TYPES: frozenset[str] = frozenset(
    detail for details in PUBLISHED_DETAIL_TYPES.values() for detail in details
)


def published_detail_types(connector_type: str, declared: Sequence[str] = ()) -> tuple[str, ...]:
    """The detail types a ``connector_type`` worker may publish (``()`` for none).

    ``declared`` is the version's own ``published_events``; when it is empty the type's
    table entry applies (a version from before the template carried the list).
    """
    if declared:
        return tuple(declared)
    return PUBLISHED_DETAIL_TYPES.get(str(connector_type or "").strip().lower(), ())
