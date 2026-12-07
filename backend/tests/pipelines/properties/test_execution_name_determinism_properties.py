"""Property-based tests for execution name determinism.

Same ``(pipeline_id, event)`` → same execution name; SFN rejects duplicates
within 90 days.  Different events produce different names.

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

from pipelines.workers.trigger.handler import generate_execution_name

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

pipeline_id_strategy = st.from_regex(r"pipe-[a-z0-9]{8,16}", fullmatch=True)

# Event payloads: arbitrary JSON-serialisable dicts with string keys/values
event_value_strategy = st.recursive(
    st.one_of(st.text(max_size=50), st.integers(-1000, 1000), st.booleans(), st.none()),
    lambda children: (
        st.lists(children, max_size=5)
        | st.dictionaries(st.text(min_size=1, max_size=20), children, max_size=5)
    ),
    max_leaves=10,
)
event_strategy = st.dictionaries(
    st.text(min_size=1, max_size=20),
    event_value_strategy,
    min_size=1,
    max_size=8,
)


def _event_id(event: dict) -> str | None:
    detail = event.get("detail")
    value = detail.get("event_id") if isinstance(detail, dict) else None
    return value if isinstance(value, str) and value else None


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestExecutionNameDeterminism:
    """Execution Name Determinism."""

    # ------------------------------------------------------------------
    # Same inputs always produce the same execution name
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(pipeline_id=pipeline_id_strategy, event=event_strategy)
    def test_same_inputs_produce_same_name(self, pipeline_id: str, event: dict):
        """

        For any pipeline_id and event dict, generate_execution_name()
        always returns the same string when called with the same inputs.
        """
        name_1 = generate_execution_name(pipeline_id, event)
        name_2 = generate_execution_name(pipeline_id, event)

        assert name_1 == name_2, (
            f"Execution name not deterministic: first={name_1!r}, second={name_2!r}"
        )

    # ------------------------------------------------------------------
    # Different events produce different names
    # ------------------------------------------------------------------

    @settings(max_examples=200, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        event_a=event_strategy,
        event_b=event_strategy,
    )
    def test_different_events_produce_different_names(
        self, pipeline_id: str, event_a: dict, event_b: dict
    ):
        """

        For any pipeline_id and two distinct event dicts,
        generate_execution_name() returns different strings — unless both name the
        same fact (the same ``detail.event_id``), which is one run by design.
        """
        # Only assert when events are actually different
        if event_a == event_b or (_event_id(event_a) and _event_id(event_a) == _event_id(event_b)):
            return

        name_a = generate_execution_name(pipeline_id, event_a)
        name_b = generate_execution_name(pipeline_id, event_b)

        assert name_a != name_b, (
            f"Different events produced the same execution name: "
            f"name={name_a!r}, event_a={event_a!r}, event_b={event_b!r}"
        )

    # ------------------------------------------------------------------
    # Execution name starts with pipeline_id prefix
    # ------------------------------------------------------------------

    @settings(max_examples=100, deadline=None)
    @given(pipeline_id=pipeline_id_strategy, event=event_strategy)
    def test_execution_name_starts_with_pipeline_id(self, pipeline_id: str, event: dict):
        """

        The execution name always starts with the pipeline_id,
        ensuring SFN execution names are scoped to the pipeline.
        """
        name = generate_execution_name(pipeline_id, event)

        assert name.startswith(f"{pipeline_id}-"), (
            f"Execution name does not start with pipeline_id prefix: "
            f"name={name!r}, pipeline_id={pipeline_id!r}"
        )

    # ------------------------------------------------------------------
    # An event that names itself is one run, however re-emitted
    # ------------------------------------------------------------------

    @settings(max_examples=100, deadline=None)
    @given(
        pipeline_id=pipeline_id_strategy,
        event_id=st.text(min_size=1, max_size=80),
        envelope_a=event_strategy,
        envelope_b=event_strategy,
    )
    def test_the_same_event_id_is_the_same_name(
        self, pipeline_id: str, event_id: str, envelope_a: dict, envelope_b: dict
    ):
        """A producer re-emitting one fact puts a new EventBridge ``id``/``time`` (and
        whatever else) around the same ``detail.event_id``: that must start no second
        run (rev 3.3)."""
        event_a = {**envelope_a, "detail": {"event_id": event_id, "n": 1}}
        event_b = {**envelope_b, "detail": {"event_id": event_id, "n": 2}}

        assert generate_execution_name(pipeline_id, event_a) == generate_execution_name(
            pipeline_id, event_b
        )
