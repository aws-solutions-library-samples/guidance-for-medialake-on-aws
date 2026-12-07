"""SSE event stream contract.

Typed events streamed from the runtime to the browser. Unknown/newer event
types render inert on the frontend (forward compatibility).
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class SSEEventType(str, Enum):
    """SSE event types in the stream."""

    DELTA = "delta"
    TOOL_STEP = "tool_step"
    RESPONSE_ACTION = "response_action"
    ERROR = "error"
    COMPLETION = "completion"
    KEEPALIVE = "keepalive"
    PROGRESS = "progress"


class SSEDeltaEvent(BaseModel):
    """Text delta from the model."""

    type: str = Field(default=SSEEventType.DELTA)
    text: str = Field(..., description="Token/text chunk")


class ToolStepPhase(str, Enum):
    """Tool execution lifecycle phases."""

    STARTED = "started"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"


class SSEToolStepEvent(BaseModel):
    """Tool-use lifecycle event keyed by tool-use ID."""

    type: str = Field(default=SSEEventType.TOOL_STEP)
    tool_use_id: str = Field(..., description="Unique tool-use invocation ID")
    tool_id: str = Field(..., description="Platform tool catalog ID")
    label: str = Field(..., description="Human-readable step label")
    phase: ToolStepPhase = Field(..., description="Lifecycle phase")
    detail: dict[str, Any] | None = Field(
        default=None, description="Optional phase-specific detail"
    )


class ResponseActionType(str, Enum):
    """v1 Response Action types."""

    UPDATE_SELECTION = "update_selection"
    APPLY_SEARCH_FILTER = "apply_search_filter"
    NAVIGATE = "navigate"
    SAVE_MEDIA_RESULT = "save_media_result"
    APPLY_CANVAS_CHANGE_SET = "apply_canvas_change_set"
    TRIGGER_PIPELINE = "trigger_pipeline"


class SSEResponseActionEvent(BaseModel):
    """A proposed Response Action for user review."""

    type: str = Field(default=SSEEventType.RESPONSE_ACTION)
    action_id: str = Field(..., description="Unique action proposal ID")
    action_type: ResponseActionType = Field(..., description="Action type")
    payload: dict[str, Any] = Field(..., description="Type-specific action payload")
    summary: str = Field(default="", description="Human-readable summary")


class SSEErrorEvent(BaseModel):
    """Error event."""

    type: str = Field(default=SSEEventType.ERROR)
    error_code: str = Field(..., description="Machine-readable error code")
    message: str = Field(..., description="Human-readable error message")


class SSECompletionEvent(BaseModel):
    """Turn completion event."""

    type: str = Field(default=SSEEventType.COMPLETION)
    turn_id: str = Field(..., description="Finalized turn identifier")
    model_id: str = Field(default="", description="Model used")
    usage: dict[str, int] = Field(
        default_factory=dict, description="Token usage {input_tokens, output_tokens}"
    )


class SSEKeepaliveEvent(BaseModel):
    """Keepalive to prevent stream timeout (cadence <= 30s)."""

    type: str = Field(default=SSEEventType.KEEPALIVE)
    timestamp: str = Field(..., description="ISO timestamp")
