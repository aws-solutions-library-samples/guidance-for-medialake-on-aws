"""A pipeline's lineage, and how a run's search document carries it."""

from __future__ import annotations

from domain.pipeline_lineage import TEMPLATE_LINEAGE_PREFIX, pipeline_lineage_id
from domain.playback_state import build_state_document
from infra.playback_mappings import STATE_MAPPING


def _project(item: dict) -> dict:
    return build_state_document(
        item,
        root_execution_id="e-1",
        root_resolution_status="resolved",
        projected_at="2026-01-01T00:00:00Z",
        projection_revision=1,
    )


class TestPipelineLineageId:
    def test_an_installed_pipeline_is_its_template(self):
        assert pipeline_lineage_id("pipe-1", "default-video-pipeline") == (
            "template:default-video-pipeline"
        )

    def test_two_incarnations_of_one_template_share_a_lineage(self):
        """Installed again, a default pipeline has a new id and the same lineage."""
        first = pipeline_lineage_id("3d02e6f2", "default-video-pipeline")
        second = pipeline_lineage_id("9a41c0de", "default-video-pipeline")
        assert first == second

    def test_a_hand_made_pipeline_is_itself(self):
        assert pipeline_lineage_id("pipe-1", None) == "pipe-1"
        assert pipeline_lineage_id("pipe-1", "") == "pipe-1"

    def test_a_template_lineage_cannot_be_mistaken_for_a_pipeline_id(self):
        # Pipeline ids are UUIDs or ULIDs: no colon.
        assert ":" in TEMPLATE_LINEAGE_PREFIX


class TestLineageOnTheRunDocument:
    def test_the_rows_lineage_is_projected(self):
        doc = _project(
            {
                "execution_id": "e-1",
                "pipeline_id": "pipe-1",
                "pipeline_lineage_id": "template:default-video-pipeline",
            }
        )
        assert doc["pipeline_lineage_id"] == "template:default-video-pipeline"

    def test_a_row_without_one_falls_back_to_its_pipeline(self):
        """Every run must land in a group of the pipeline filter."""
        doc = _project({"execution_id": "e-1", "pipeline_id": "pipe-1"})
        assert doc["pipeline_lineage_id"] == "pipe-1"

    def test_the_field_is_a_keyword_in_the_strict_mapping(self):
        assert STATE_MAPPING["mappings"]["properties"]["pipeline_lineage_id"] == {"type": "keyword"}
