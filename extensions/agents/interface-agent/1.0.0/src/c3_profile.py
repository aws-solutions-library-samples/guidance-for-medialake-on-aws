"""C3: the AG-UI constrained profile and Media Lake message parts.

The runtime streams only the events C3 allows, and Media Lake's rich content
travels as ``CUSTOM`` events named ``ml.part`` whose value is a part envelope
``{ id, type, version, payload }``. ``check_event`` refuses anything else
before it reaches the browser. ``renderable`` turns a part the browser cannot
show (an unknown type, an unsupported major version, or the reserved
``a2ui.surface``) into the unsupported-content fallback.
"""

from __future__ import annotations

from typing import Any

ALLOWED_EVENTS = frozenset(
    {
        "RUN_STARTED",
        "RUN_FINISHED",
        "RUN_ERROR",
        "STEP_STARTED",
        "STEP_FINISHED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_END",
        "TOOL_CALL_RESULT",
        # Reasoning events are display only, never canonical history.
        "REASONING_START",
        "REASONING_MESSAGE_START",
        "REASONING_MESSAGE_CONTENT",
        "REASONING_MESSAGE_END",
        "REASONING_END",
        "CUSTOM",
    }
)
ML_PART = "ml.part"

#: Each part type's required payload fields, version 1 (C3 part_types; the
#: per-part schemas in contracts/agent-message-parts). ``a2ui.surface`` is
#: reserved and always renders the fallback.
PART_FIELDS: dict[str, tuple[str, ...]] = {
    "text": ("text",),
    "tool.call": ("toolCallId", "toolId", "gatewayToolName"),
    "tool.result": ("toolCallId", "status"),
    "media.asset": ("assetId", "title", "mediaType"),
    "media.asset.collection": ("title", "assetIds"),
    "media.transcript": ("assetId", "language", "segments"),
    "media.timeline.range": ("assetId", "start", "end"),
    "media.citation": ("sourceType", "sourceId", "title"),
    "media.search.results": ("query", "total", "items"),
    "media.action": ("actionId", "uiActionKey", "mode", "arguments"),
    "media.approval": (
        "interruptId",
        "actionId",
        "summary",
        "effectClass",
        "resources",
        "url",
        "expiresAt",
    ),
    "media.consent": ("interruptId", "attemptId", "connectionId", "provider", "scopes", "url"),
    "media.input": ("interruptId", "message", "responseSchema", "url", "expiresAt"),
    "media.progress": ("label",),
    "media.error": ("code", "message"),
    "media.generated": ("jobId", "jobStatus", "toolCallId", "sourceAssetIds"),
}
SUPPORTED_MAJOR = 1
RESERVED = frozenset({"a2ui.surface"})
FALLBACK_TEXT = "This content can't be shown here."


class ProfileViolation(ValueError):
    """An event or part outside the C3 profile; it is never streamed."""


def part(
    part_type: str, payload: dict[str, Any], *, part_id: str, version: str = "1.0.0"
) -> dict[str, Any]:
    """Build a part envelope, refusing a known type with a required field missing."""
    required = PART_FIELDS.get(part_type)
    if required is not None:
        missing = [name for name in required if name not in payload]
        if missing:
            raise ProfileViolation(f"{part_type} part is missing {', '.join(missing)}")
    return {"id": part_id, "type": part_type, "version": version, "payload": dict(payload)}


#: The keepalive's CUSTOM name (Gap 5; heartbeat.py), carrying an empty value.
HEARTBEAT = "medialake.heartbeat"


def ml_part_event(envelope: dict[str, Any]) -> dict[str, Any]:
    """The AG-UI CUSTOM event that carries a part."""
    return {"type": "CUSTOM", "name": ML_PART, "value": envelope}


def check_event(event: dict[str, Any]) -> dict[str, Any]:
    """Refuse an AG-UI event outside the constrained profile."""
    event_type = event.get("type")
    if event_type not in ALLOWED_EVENTS:
        raise ProfileViolation(f"AG-UI event {event_type} is outside the C3 profile")
    # C3 amendment, 4): the keepalive is the one other name.
    if event_type == "CUSTOM" and event.get("name") not in (ML_PART, HEARTBEAT):
        raise ProfileViolation("the only CUSTOM events are ml.part and medialake.heartbeat")
    return event


def _major(version: str) -> int:
    try:
        return int(str(version).split(".", 1)[0])
    except ValueError:
        return -1


def renderable(envelope: dict[str, Any]) -> dict[str, Any]:
    """The part itself, or the unsupported-content fallback."""
    part_type = envelope.get("type", "")
    if (
        part_type in RESERVED
        or part_type not in PART_FIELDS
        or _major(envelope.get("version", "")) != SUPPORTED_MAJOR
    ):
        return {
            "id": envelope.get("id", ""),
            "type": "text",
            "version": "1.0.0",
            "payload": {"text": FALLBACK_TEXT, "format": "plain"},
        }
    return envelope
