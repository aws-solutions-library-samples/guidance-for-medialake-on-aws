"""The backend's tool-name limit matches the installed Converse model."""

from __future__ import annotations

import sys
from pathlib import Path

import botocore.session

_AGENTS_SRC = Path(__file__).resolve().parents[3] / "src" / "agents"
if str(_AGENTS_SRC) not in sys.path:
    sys.path.insert(0, str(_AGENTS_SRC))

from domain.models import TOOL_NAME_MAX_LENGTH, TOOL_NAME_PATTERN  # noqa: E402


def test_tool_name_limit_matches_bedrock_runtime_IC5():
    shape = (
        botocore.session.get_session().get_service_model("bedrock-runtime").shape_for("ToolName")
    )
    assert shape.metadata["max"] == TOOL_NAME_MAX_LENGTH
    assert shape.metadata["min"] == 1
    assert shape.metadata["pattern"] == TOOL_NAME_PATTERN
