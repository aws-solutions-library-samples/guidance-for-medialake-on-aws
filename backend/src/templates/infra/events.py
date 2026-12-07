"""EventBridge publishing wrapper for the Templates Service.

Thin adapter over ``shared_utilities.publish_event`` (fire-and-forget; reads
``EVENT_BUS_NAME`` from the environment and injects the standard envelope).

"""

from __future__ import annotations

from typing import Any

from shared_utilities.events import publish_event


def publish(event: Any) -> str | None:
    """Publish a templates domain event to the platform bus (fire-and-forget)."""
    return publish_event(event)
