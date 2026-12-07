"""The one closed attribution shape shared by the asset, segment and entity planes."""

from __future__ import annotations

from shared_utilities.generation_attribution import (
    event_generated_by,
    model_id_of,
    normalize_generated_by,
    project_generated_by,
)


class TestNormalize:
    def test_camel_and_snake_normalise_to_snake(self):
        assert normalize_generated_by({"promptId": "p", "promptVersion": "3"}) == {
            "prompt_id": "p",
            "prompt_version": 3,
        }
        assert normalize_generated_by({"prompt_id": "p", "prompt_version": 3}) == {
            "prompt_id": "p",
            "prompt_version": 3,
        }

    def test_invocation_id_is_kept(self):
        """The asset plane's private copy dropped it — the join to the compiled prompt."""
        assert normalize_generated_by({"invocationId": "inv-1"}) == {"invocation_id": "inv-1"}

    def test_hop_fields_are_kept(self):
        assert normalize_generated_by(
            {"hops": 2, "sourceStep": "analyze", "sourceNodeRunId": "nr-1"}
        ) == {"hops": 2, "source_step": "analyze", "source_node_run_id": "nr-1"}

    def test_closed_shape_drops_unknown_nested_and_empty(self):
        assert normalize_generated_by(
            {"promptId": "p", "payload": "x", "providerId": {"a": 1}, "modelId": ""}
        ) == {"prompt_id": "p"}

    def test_bad_integers_are_dropped_not_raised(self):
        assert normalize_generated_by({"promptId": "p", "promptVersion": "v3", "hops": True}) == {
            "prompt_id": "p"
        }

    def test_non_mapping_is_empty(self):
        assert normalize_generated_by(None) == {}
        assert normalize_generated_by(["x"]) == {}


class TestProjections:
    def test_wire_projection_is_camel(self):
        assert project_generated_by({"prompt_id": "p", "invocation_id": "i"}) == {
            "promptId": "p",
            "invocationId": "i",
        }

    def test_empty_projects_to_none(self):
        assert project_generated_by({}) is None
        assert event_generated_by(None) is None

    def test_event_block_is_the_stored_shape(self):
        assert event_generated_by({"promptId": "p"}) == {"prompt_id": "p"}

    def test_model_id_of(self):
        assert model_id_of({"modelId": "m"}) == "m"
        assert model_id_of({}, "fallback") == "fallback"


class TestBounds:
    def test_out_of_range_integers_are_dropped(self):
        """Contract: prompt_version >= 1, hops >= 0."""
        assert normalize_generated_by({"promptId": "p", "promptVersion": 0, "hops": -1}) == {
            "prompt_id": "p"
        }

    def test_over_long_identifier_is_dropped_not_truncated(self):
        from shared_utilities.generation_attribution import MAX_FIELD_LENGTH

        block = {"promptId": "p" * (MAX_FIELD_LENGTH + 1), "modelId": "m"}
        assert normalize_generated_by(block) == {"model_id": "m"}
        at_limit = {"promptId": "p" * MAX_FIELD_LENGTH}
        assert normalize_generated_by(at_limit) == {"prompt_id": "p" * MAX_FIELD_LENGTH}


class TestRunAttribution:
    def test_a_run_may_record_attribution(self):
        from shared_utilities.generation_attribution import run_attribution

        assert run_attribution({"promptId": "p"}, "nr-1") == {"prompt_id": "p"}

    def test_no_run_records_nothing(self):
        from shared_utilities.generation_attribution import run_attribution

        assert run_attribution({"promptId": "p"}, None) == {}
        assert run_attribution({"promptId": "p"}, "") == {}
