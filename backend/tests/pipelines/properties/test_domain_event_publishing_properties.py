"""Property-based tests for domain event publishing.

All pipeline mutations and execution status changes publish events to
central EventBridge bus with source ``media-lake.pipelines``.

"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st

# Ensure backend/src is importable
_src = str(Path(__file__).resolve().parents[3] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.events import (
    ExecutionCompleted,
    ExecutionFailed,
    ExecutionStarted,
    PipelineCreated,
    PipelineDeleted,
    PipelineUpdated,
)

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

EXPECTED_SOURCE = "media-lake.pipelines"

# All domain event classes
ALL_EVENT_CLASSES = [
    PipelineCreated,
    PipelineUpdated,
    PipelineDeleted,
    ExecutionStarted,
    ExecutionCompleted,
    ExecutionFailed,
]

# Arbitrary strings for constructor arguments
arbitrary_str = st.text(min_size=0, max_size=50)
arbitrary_int = st.integers(min_value=0, max_value=100_000)
arbitrary_str_list = st.lists(arbitrary_str, max_size=5)


def _build_event(event_cls, text_val, int_val, str_list_val):
    """Construct a domain event with arbitrary field values."""
    if event_cls is PipelineCreated:
        return PipelineCreated(
            pipeline_id=text_val,
            tenant_id=text_val,
            name=text_val,
            created_by=text_val,
        )
    elif event_cls is PipelineUpdated:
        return PipelineUpdated(
            pipeline_id=text_val,
            tenant_id=text_val,
            updated_fields=str_list_val,
            updated_by=text_val,
        )
    elif event_cls is PipelineDeleted:
        return PipelineDeleted(
            pipeline_id=text_val,
            tenant_id=text_val,
            deleted_by=text_val,
        )
    elif event_cls is ExecutionStarted:
        return ExecutionStarted(
            execution_id=text_val,
            pipeline_id=text_val,
            tenant_id=text_val,
            trigger_source=text_val,
        )
    elif event_cls is ExecutionCompleted:
        return ExecutionCompleted(
            execution_id=text_val,
            pipeline_id=text_val,
            tenant_id=text_val,
            duration_seconds=int_val,
        )
    elif event_cls is ExecutionFailed:
        return ExecutionFailed(
            execution_id=text_val,
            pipeline_id=text_val,
            tenant_id=text_val,
            error_type=text_val,
            error_message=text_val,
            failed_state_name=text_val,
        )
    else:
        raise ValueError(f"Unknown event class: {event_cls}")


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestDomainEventPublishing:
    """Domain Event Publishing."""

    # ------------------------------------------------------------------
    # source is always "media-lake.pipelines"
    # ------------------------------------------------------------------

    @settings(max_examples=100, deadline=None)
    @given(
        event_cls=st.sampled_from(ALL_EVENT_CLASSES),
        text_val=arbitrary_str,
        int_val=arbitrary_int,
        str_list_val=arbitrary_str_list,
    )
    def test_all_events_have_correct_source(self, event_cls, text_val, int_val, str_list_val):
        """

        Regardless of constructor arguments, every domain event has
        source == "media-lake.pipelines".
        """
        event = _build_event(event_cls, text_val, int_val, str_list_val)

        assert event.source == EXPECTED_SOURCE, (
            f"{event_cls.__name__}.source = {event.source!r}, expected {EXPECTED_SOURCE!r}"
        )

    # ------------------------------------------------------------------
    # detail_type is always non-empty
    # ------------------------------------------------------------------

    @settings(max_examples=100, deadline=None)
    @given(
        event_cls=st.sampled_from(ALL_EVENT_CLASSES),
        text_val=arbitrary_str,
        int_val=arbitrary_int,
        str_list_val=arbitrary_str_list,
    )
    def test_all_events_have_non_empty_detail_type(
        self, event_cls, text_val, int_val, str_list_val
    ):
        """

        Every domain event has a non-empty detail_type field.
        """
        event = _build_event(event_cls, text_val, int_val, str_list_val)

        assert isinstance(event.detail_type, str), (
            f"{event_cls.__name__}.detail_type is not a string: got {type(event.detail_type)}"
        )
        assert len(event.detail_type) > 0, f"{event_cls.__name__}.detail_type is empty"

    # ------------------------------------------------------------------
    # source field is immutable (init=False)
    # ------------------------------------------------------------------

    @settings(max_examples=100, deadline=None)
    @given(
        event_cls=st.sampled_from(ALL_EVENT_CLASSES),
        attempted_source=st.text(min_size=1, max_size=50).filter(lambda s: s != EXPECTED_SOURCE),
    )
    def test_source_cannot_be_overridden_via_constructor(self, event_cls, attempted_source):
        """

        The source field is init=False — passing a different value to
        the constructor does not change it from "media-lake.pipelines".
        """
        # Try to pass source as a keyword argument; since init=False,
        # the dataclass constructor should reject it with TypeError.
        try:
            event = event_cls(source=attempted_source)
            # If no error, source should still be the default
            assert event.source == EXPECTED_SOURCE, (
                f"{event_cls.__name__} accepted source={attempted_source!r} "
                f"via constructor, got source={event.source!r}"
            )
        except TypeError:
            # Expected: init=False means source is not a constructor param
            pass
