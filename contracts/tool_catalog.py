"""Platform tool catalog entry schema.

Each tool has an id, description, input schema, execution mechanism, and
required permissions. This is the single tool registry — pipelines constrain
against it, skills bind from it, nothing defines tools elsewhere.
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ToolExecutionMechanism(str, Enum):
    """How a tool is dispatched at runtime."""

    IN_RUNTIME = "in_runtime"
    MCP = "mcp"
    MODELS_SERVICE = "models_service"
    GATEWAY = "gateway"


class ToolCategory(str, Enum):
    """Tool categories for filtering."""

    ASSET_OPERATIONS = "asset_operations"
    MODELS_INVOCATION = "models_invocation"
    WEB_BROWSING = "web_browsing"
    OBSERVABILITY = "observability"
    CANVAS = "canvas"
    PIPELINE = "pipeline"


class ToolCatalogEntry(BaseModel):
    """A single entry in the platform tool catalog.

    Schema version: 1.0.0
    """

    schema_version: str = Field(default="1.0.0", description="Contract schema version")
    tool_id: str = Field(..., description="Unique tool identifier")
    name: str = Field(..., description="Human-readable tool name")
    description: str = Field(..., description="What the tool does")
    category: ToolCategory = Field(..., description="Functional category")
    execution_mechanism: ToolExecutionMechanism = Field(
        ..., description="How the tool executes"
    )
    input_schema: dict[str, Any] = Field(
        default_factory=dict,
        description="JSON Schema for tool input parameters",
    )
    required_permissions: list[str] = Field(
        default_factory=list,
        description="Platform permissions needed to use this tool",
    )
    read_only: bool = Field(
        default=True,
        description="True = read/compute only; mutations require Response Actions",
    )
    # Assignment guard: if set, only principals with this permission can assign
    # this tool directly or via a skill that binds it.
    assignment_guard: str | None = Field(
        default=None,
        description="Permission required to assign this tool to an agent",
    )
