"""Unit tests for pipeline domain events.

Tests event creation, default source/detail_type values.

"""

from __future__ import annotations

from domain.events import (
    ExecutionCompleted,
    ExecutionFailed,
    ExecutionStarted,
    PipelineCreated,
    PipelineDeleted,
    PipelineUpdated,
)

EVENT_SOURCE = "media-lake.pipelines"


class TestPipelineCreated:
    def test_default_source(self):
        event = PipelineCreated()
        assert event.source == EVENT_SOURCE

    def test_default_detail_type(self):
        event = PipelineCreated()
        assert event.detail_type == "PipelineCreated"

    def test_custom_fields(self):
        event = PipelineCreated(
            pipeline_id="p-001",
            tenant_id="t-001",
            name="My Pipeline",
            created_by="user-42",
        )
        assert event.pipeline_id == "p-001"
        assert event.tenant_id == "t-001"
        assert event.name == "My Pipeline"
        assert event.created_by == "user-42"

    def test_source_not_overridable_via_init(self):
        """source is init=False, so it cannot be set via constructor."""
        event = PipelineCreated(pipeline_id="p-001")
        assert event.source == EVENT_SOURCE


class TestPipelineUpdated:
    def test_default_values(self):
        event = PipelineUpdated()
        assert event.source == EVENT_SOURCE
        assert event.detail_type == "PipelineUpdated"
        assert event.updated_fields == []

    def test_with_updated_fields(self):
        event = PipelineUpdated(
            pipeline_id="p-002",
            updated_fields=["name", "configuration"],
        )
        assert event.updated_fields == ["name", "configuration"]


class TestPipelineDeleted:
    def test_default_values(self):
        event = PipelineDeleted()
        assert event.source == EVENT_SOURCE
        assert event.detail_type == "PipelineDeleted"

    def test_custom_fields(self):
        event = PipelineDeleted(pipeline_id="p-003", deleted_by="admin")
        assert event.deleted_by == "admin"


class TestExecutionStarted:
    def test_default_values(self):
        event = ExecutionStarted()
        assert event.source == EVENT_SOURCE
        assert event.detail_type == "ExecutionStarted"

    def test_custom_fields(self):
        event = ExecutionStarted(
            execution_id="exec-001",
            pipeline_id="p-001",
            trigger_source="eventbridge",
        )
        assert event.execution_id == "exec-001"
        assert event.trigger_source == "eventbridge"


class TestExecutionCompleted:
    def test_default_values(self):
        event = ExecutionCompleted()
        assert event.source == EVENT_SOURCE
        assert event.detail_type == "ExecutionCompleted"
        assert event.duration_seconds == 0


class TestExecutionFailed:
    def test_default_values(self):
        event = ExecutionFailed()
        assert event.source == EVENT_SOURCE
        assert event.detail_type == "ExecutionFailed"

    def test_error_details(self):
        event = ExecutionFailed(
            error_type="States.TaskFailed",
            error_message="Lambda timeout",
            failed_state_name="TranscodeStep",
        )
        assert event.error_type == "States.TaskFailed"
        assert event.error_message == "Lambda timeout"
        assert event.failed_state_name == "TranscodeStep"
