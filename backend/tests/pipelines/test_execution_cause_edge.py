"""The cause edge an execution carries (news-persona decomposition, story E-1).

The trigger worker stamps ``correlation_id`` (which story a run belongs to) and a
separate cause vocabulary (what started it: event id, detail type, node run,
execution). The correlation view draws an edge ONLY from a ``resolved`` cause — never
from correlation adjacency — so the three-valued ``cause_resolution`` has one
derivation, and every read path (repository, projector, search summary) must carry
the fields unchanged and derive the verdict the same way.
"""

from __future__ import annotations

import pytest
from domain.models import Execution, ExecutionStatus, derive_cause_resolution
from domain.playback_state import build_state_document
from infra.playback_mappings import STATE_MAPPING
from infra.repositories import _execution_from_item, _execution_to_item

_CAUSE = {
    "correlation_quality": "event",
    "trigger_event_id": "evt-1",
    "trigger_detail_type": "RepresentationRegistered",
    "cause_node_run_id": "run-9",
    "cause_execution_id": "exec-parent",
}


def _execution(**overrides) -> Execution:
    fields = dict(
        execution_id="exec-child",
        tenant_id="t1",
        pipeline_id="p1",
        pipeline_name="P",
        status=ExecutionStatus.RUNNING,
        correlation_id="corr-1",
        trigger_depth=2,
        **_CAUSE,
    )
    fields.update(overrides)
    return Execution(**fields)


class TestDeriveCauseResolution:
    """One derivation, three values, and nothing inferred."""

    def test_named_execution_is_resolved(self):
        assert derive_cause_resolution("exec-parent", "evt-1") == "resolved"
        # An execution id without an event id is still an edge worth drawing.
        assert derive_cause_resolution("exec-parent", None) == "resolved"

    def test_event_without_execution_is_unresolved(self):
        """A connector ingest starts a run from an event that names no execution."""
        assert derive_cause_resolution(None, "evt-1") == "unresolved"
        assert derive_cause_resolution("", "evt-1") == "unresolved"

    def test_no_vocabulary_is_none(self):
        """A manual start, or a row stamped before the vocabulary existed."""
        assert derive_cause_resolution(None, None) == "none"
        assert derive_cause_resolution("", "") == "none"

    def test_the_model_property_uses_the_same_derivation(self):
        assert _execution().cause_resolution == "resolved"
        assert _execution(cause_execution_id=None).cause_resolution == "unresolved"
        assert _execution(cause_execution_id=None, trigger_event_id=None).cause_resolution == "none"


class TestRepositoryRoundTrip:
    def test_cause_fields_round_trip(self):
        item = _execution_to_item("t1", _execution())
        for key, value in _CAUSE.items():
            assert item[key] == value
        assert item["trigger_depth"] == 2

        restored = _execution_from_item(item)
        for key, value in _CAUSE.items():
            assert getattr(restored, key) == value
        assert restored.trigger_depth == 2
        assert restored.cause_resolution == "resolved"

    def test_blank_cause_fields_are_not_written(self):
        """The trigger worker's stamp is ``if_not_exists``: a create that carries no
        cause must not pre-empt it with blanks."""
        item = _execution_to_item(
            "t1",
            _execution(
                correlation_quality=None,
                trigger_event_id=None,
                trigger_detail_type=None,
                cause_node_run_id=None,
                cause_execution_id=None,
                trigger_depth=None,
            ),
        )
        for key in (*_CAUSE, "trigger_depth"):
            assert key not in item

    def test_trigger_depth_survives_dynamodb_decimal(self):
        from decimal import Decimal

        item = _execution_to_item("t1", _execution())
        item["trigger_depth"] = Decimal("3")
        assert _execution_from_item(item).trigger_depth == 3


class TestStateDocumentProjection:
    """The projector writes what the search summary reads (strict mapping)."""

    @staticmethod
    def _project(item: dict) -> dict:
        return build_state_document(
            item,
            root_execution_id="exec-root",
            root_resolution_status="resolved",
            projected_at="2026-01-01T00:00:00Z",
            projection_revision=1,
        )

    def test_cause_fields_and_verdict_are_projected(self):
        doc = self._project(
            {
                "execution_id": "exec-child",
                "correlation_id": "corr-1",
                "trigger_depth": "2",
                **_CAUSE,
            }
        )
        for key, value in _CAUSE.items():
            assert doc[key] == value
        assert doc["cause_resolution"] == "resolved"
        assert doc["trigger_depth"] == 2
        assert isinstance(doc["trigger_depth"], int)

    def test_a_row_without_the_vocabulary_projects_none_explicitly(self):
        """Never absent: a historical row says "none" so a reader does not infer."""
        doc = self._project({"execution_id": "exec-old"})
        assert doc["cause_resolution"] == "none"
        for key in (*_CAUSE, "trigger_depth"):
            assert key not in doc

    def test_event_started_without_a_parent_is_unresolved(self):
        doc = self._project({"execution_id": "e", "trigger_event_id": "evt-1"})
        assert doc["cause_resolution"] == "unresolved"

    @pytest.mark.parametrize("field", [*_CAUSE, "cause_resolution", "trigger_depth"])
    def test_every_projected_cause_field_is_in_the_strict_mapping(self, field):
        """The state index is strict-mapped: an unregistered field rejects the write."""
        props = STATE_MAPPING["mappings"]["properties"]
        assert field in props
        expected = "integer" if field == "trigger_depth" else "keyword"
        assert props[field]["type"] == expected


class TestFanOutGroupProjection:
    """The fan-out group id rides the row → state document → search, under the strict mapping."""

    def test_projected_and_mapped(self):
        from infra.playback_mappings import STATE_MAPPING

        doc = build_state_document(
            {"execution_id": "e-1", "fan_out_group_id": "fo_abc"},
            root_execution_id="e-1",
            root_resolution_status="resolved",
            projected_at="2026-01-01T00:00:00Z",
            projection_revision=1,
        )
        assert doc["fan_out_group_id"] == "fo_abc"
        assert STATE_MAPPING["mappings"]["properties"]["fan_out_group_id"] == {"type": "keyword"}

    def test_absent_for_an_ordinary_run(self):
        doc = build_state_document(
            {"execution_id": "e-1"},
            root_execution_id="e-1",
            root_resolution_status="resolved",
            projected_at="2026-01-01T00:00:00Z",
            projection_revision=1,
        )
        assert "fan_out_group_id" not in doc

    def test_the_row_round_trips(self):
        from infra.repositories import _execution_from_item, _execution_to_item

        execution = _execution()
        execution.fan_out_group_id = "fo_abc"
        item = _execution_to_item("t1", execution)
        assert item["fan_out_group_id"] == "fo_abc"
        assert _execution_from_item(item).fan_out_group_id == "fo_abc"


class TestSubjectNameProjection:
    """The file a run worked on rides the row → state document → search, under the
    strict mapping, so a list of one pipeline's runs can be told apart by file."""

    def test_projected_and_mapped(self):
        from infra.playback_mappings import STATE_MAPPING

        doc = build_state_document(
            {"execution_id": "e-1", "subject_name": "hap.mov"},
            root_execution_id="e-1",
            root_resolution_status="resolved",
            projected_at="2026-01-01T00:00:00Z",
            projection_revision=1,
        )
        assert doc["subject_name"] == "hap.mov"
        # `text` for the search box, `.keyword` for the substring match on a name.
        mapped = STATE_MAPPING["mappings"]["properties"]["subject_name"]
        assert mapped["type"] == "text"
        assert mapped["fields"]["keyword"]["type"] == "keyword"

    def test_absent_for_a_run_no_file_started(self):
        """Strict mapping: an absent name is left out, never null-padded."""
        doc = build_state_document(
            {"execution_id": "e-1"},
            root_execution_id="e-1",
            root_resolution_status="resolved",
            projected_at="2026-01-01T00:00:00Z",
            projection_revision=1,
        )
        assert "subject_name" not in doc

    def test_the_row_round_trips(self):
        from infra.repositories import _execution_from_item, _execution_to_item

        execution = _execution()
        execution.subject_name = "hap.mov"
        item = _execution_to_item("t1", execution)
        assert item["subject_name"] == "hap.mov"
        assert _execution_from_item(item).subject_name == "hap.mov"
        # Sparse: a run with no name writes no attribute.
        assert "subject_name" not in _execution_to_item("t1", _execution())

    def test_the_run_chain_node_carries_it(self):
        from domain.correlation import _NODE_FIELDS

        assert "subject_name" in _NODE_FIELDS
