"""Store webhook deliveries, one per subscribed event, shaped as the TAMS sample sends them.

Built from the sample's publishing code (v6.2.0): the delivery body is
``{event_timestamp, event_type, event}`` (``functions/webhooks_delivery/app.py:65-74``),
``event_timestamp`` is the EventBridge event's RFC 3339 ``time`` (line 69), and the request
carries ``Content-Type: application/json`` and the ``api_key_name: api_key_value`` header
(lines 48-50).
"""

from __future__ import annotations

import json

FLOW_ID = "2f3c1a8e-6b4d-4e2a-9f1c-0a1b2c3d4e5f"
SOURCE_ID = "7a9e0b1c-2d3e-4f50-8a6b-c7d8e9f0a1b2"
EVENT_TIMESTAMP = "2026-11-09T12:00:00Z"
TIMERANGE = "[1730000000:0_1730000002:0)"


def _flow(tags: int = 3) -> dict:
    """A whole Flow document as ``flows/updated`` carries it (``api_flows/app.py:243-246``)."""
    return {
        "id": FLOW_ID,
        "source_id": SOURCE_ID,
        "format": "urn:x-nmos:format:video",
        "codec": "video/h264",
        "label": "Example News live",
        "container": "video/mp2t",
        "tags": {f"tag-{i:03d}": f"value-{i:03d}-" + "x" * 40 for i in range(tags)},
        "essence_parameters": {
            "frame_width": 1920,
            "frame_height": 1080,
            "frame_rate": {"numerator": 25, "denominator": 1},
        },
        "created": "2026-11-01T09:00:00Z",
        "metadata_updated": "2026-11-09T11:59:00Z",
        "segments_updated": "2026-11-09T11:59:58Z",
    }


#: ``event`` member per subscribed type (table; the two ``created`` events
#: from the live-source).
EVENTS: dict[str, dict] = {
    # One segment per registration call; with ``accept_get_urls: []`` no get_urls.
    "flows/segments_added": {
        "flow_id": FLOW_ID,
        "segments": [
            {
                "object_id": "obj-000123",
                "timerange": TIMERANGE,
                "ts_offset": "0:0",
                "last_duration": "2:0",
            }
        ],
    },
    # One per deleted segment, from the sequential delete loop.
    "flows/segments_deleted": {"flow_id": FLOW_ID, "timerange": TIMERANGE},
    # The whole Flow, as for ``flows/updated`` (``api_flows/app.py`` publishes the
    # created document under ``flow`` as well).
    "flows/created": {"flow": _flow()},
    # The whole Flow, here with 100 tags: the largest body the store sends.
    "flows/updated": {"flow": _flow(tags=100)},
    "flows/deleted": {"flow_id": FLOW_ID},
    "sources/created": {
        "source": {
            "id": SOURCE_ID,
            "format": "urn:x-nmos:format:multi",
            "label": "Example News",
            "created": "2026-11-01T09:00:00Z",
        }
    },
    "sources/updated": {
        "source": {
            "id": SOURCE_ID,
            "format": "urn:x-nmos:format:multi",
            "label": "Example News",
            "tags": {"channel": "customer-live-channel"},
            "created": "2026-11-01T09:00:00Z",
        }
    },
    "sources/deleted": {"source_id": SOURCE_ID},
}


def delivery(event_type: str, *, event: dict | None = None, **extra) -> bytes:
    body = {
        "event_timestamp": EVENT_TIMESTAMP,
        "event_type": event_type,
        "event": EVENTS[event_type] if event is None else event,
        **extra,
    }
    return json.dumps(body).encode()
