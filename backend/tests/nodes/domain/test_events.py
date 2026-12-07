"""Unit tests for domain events — NodeCreated, NodeUpdated, NodeDeprecated.

Verifies dataclass construction, source/detail_type defaults, and field assignment.

"""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from nodes.domain.events import NodeCreated, NodeDeprecated, NodeUpdated

# ---------------------------------------------------------------------------
# NodeCreated
# ---------------------------------------------------------------------------


class TestNodeCreated:
    def test_source_default(self):
        event = NodeCreated()
        assert event.source == "media-lake.nodes"

    def test_detail_type_default(self):
        event = NodeCreated()
        assert event.detail_type == "NodeCreated"

    def test_fields_set_correctly(self):
        event = NodeCreated(
            node_id="image-generation",
            version="1.0.0",
            category="content_analysis",
            tenant_id="t-123",
        )
        assert event.node_id == "image-generation"
        assert event.version == "1.0.0"
        assert event.category == "content_analysis"
        assert event.tenant_id == "t-123"
        assert event.source == "media-lake.nodes"
        assert event.detail_type == "NodeCreated"

    def test_default_field_values(self):
        event = NodeCreated()
        assert event.node_id == ""
        assert event.version == ""
        assert event.category == ""
        assert event.tenant_id == ""


# ---------------------------------------------------------------------------
# NodeUpdated
# ---------------------------------------------------------------------------


class TestNodeUpdated:
    def test_source_default(self):
        event = NodeUpdated()
        assert event.source == "media-lake.nodes"

    def test_detail_type_default(self):
        event = NodeUpdated()
        assert event.detail_type == "NodeUpdated"

    def test_fields_set_correctly(self):
        event = NodeUpdated(
            node_id="send-email",
            version="2.1.0",
            category="media_processing",
            tenant_id="t-456",
        )
        assert event.node_id == "send-email"
        assert event.version == "2.1.0"
        assert event.category == "media_processing"
        assert event.tenant_id == "t-456"
        assert event.source == "media-lake.nodes"
        assert event.detail_type == "NodeUpdated"

    def test_default_field_values(self):
        event = NodeUpdated()
        assert event.node_id == ""
        assert event.version == ""
        assert event.category == ""
        assert event.tenant_id == ""


# ---------------------------------------------------------------------------
# NodeDeprecated
# ---------------------------------------------------------------------------


class TestNodeDeprecated:
    def test_source_default(self):
        event = NodeDeprecated()
        assert event.source == "media-lake.nodes"

    def test_detail_type_default(self):
        event = NodeDeprecated()
        assert event.detail_type == "NodeDeprecated"

    def test_fields_set_correctly(self):
        event = NodeDeprecated(
            node_id="legacy-transform",
            deprecation_message="Use transform-v2 instead",
            tenant_id="t-789",
        )
        assert event.node_id == "legacy-transform"
        assert event.deprecation_message == "Use transform-v2 instead"
        assert event.tenant_id == "t-789"
        assert event.source == "media-lake.nodes"
        assert event.detail_type == "NodeDeprecated"

    def test_default_field_values(self):
        event = NodeDeprecated()
        assert event.node_id == ""
        assert event.deprecation_message == ""
        assert event.tenant_id == ""
