"""document_kind and chunk provenance in the segment projection.

Observations and chunks share one index. Without a mapped discriminator a search
cannot target one or the other, so every transcript hit would return both the
utterance and the window containing it — the same text twice, at two grains,
with no way for a profile to choose.

The chunk's ``source_segment_ids`` must also survive projection: it is the only
route from a window back to the exact utterances inside it, which is what turns a
keyword hit into in/out points.
"""

from __future__ import annotations

from workers.index_segments.logic import _build_document
from workers.index_segments.models import SegmentIndexDocument


def _tr(start_ms: int, end_ms: int) -> dict:
    return {
        "start_time": {"value": start_ms, "rate": 1000},
        "duration": {"value": end_ms - start_ms, "rate": 1000},
    }


def _observation_row(**over) -> dict:
    row = {
        "segment_id": "obs-1",
        "document_kind": "observation",
        "start_ms": 0,
        "end_ms": 5000,
        "time_range": _tr(0, 5000),
        "payload": {"label": "the winning goal", "timerange": _tr(0, 5000)},
        "created_by": "user-1",
        "created_at": "2026-01-01T00:00:00Z",
    }
    row.update(over)
    return row


def _chunk_row(**over) -> dict:
    """A COALESCED unit as `build_units` emits it, ready for projection.

    Shaped like a stored row (`segment_id` + `payload`) on purpose: the indexer has one
    projection whether a lane coalesces or emits 1:1, and a second shape for units is
    how the two drift apart.
    """
    row = {
        "segment_id": "unit-abc123",
        "start_ms": 0,
        "end_ms": 20000,
        "time_range": _tr(0, 20000),
        "source_segment_ids": ["obs-1", "obs-2", "obs-3"],
        "granularity": {
            "policy_version": 2,
            "boundary_strategy_applied": "source_aligned",
            "member_count": 3,
        },
        "phrase_text": "first line second line third line plus a little of the next unit",
        "members": [
            {"segment_id": "obs-1", "start_ms": 0, "end_ms": 7000},
            {"segment_id": "obs-2", "start_ms": 7000, "end_ms": 14000},
            {"segment_id": "obs-3", "start_ms": 14000, "end_ms": 20000},
        ],
        "payload": {"timerange": _tr(0, 20000), "label": "first line second line third line"},
        "created_by": "user-1",
        "created_at": "2026-01-01T00:00:00Z",
    }
    row.update(over)
    return row


def _doc(row: dict) -> dict:
    return _build_document(
        row=row,
        tenant_id="t1",
        asset_id="a1",
        namespace="audio.transcript",
        chunk_start=0,
        rev=3,
        asset_facets={"asset_type": "audio", "status": "active", "title": "Interview"},
        access={},
        indexed_at="2026-01-01T00:00:00Z",
    )


class TestDocumentKindIsProjected:
    """Every row this writer produces is a `segment`, whatever grain it was emitted at.

    The observation-vs-chunk discriminator is gone from the SEARCH vocabulary: a lane
    emits one grain, declared by its granularity policy, and which grain that is belongs
    to the lane at publish time rather than to a caller at query time. The assets table
    keeps its own storage discriminator for re-windowing; it is deliberately not read
    back here, so the two cannot drift into meaning each other.
    """

    def test_a_source_grain_row_is_a_segment(self):
        assert _doc(_observation_row())["document_kind"] == "segment"

    def test_a_coalesced_row_is_also_a_segment(self):
        assert _doc(_chunk_row())["document_kind"] == "segment"

    def test_the_stored_discriminator_is_not_read_back(self):
        """The projected kind does not depend on the row's own field, so a storage-side
        value can never leak into the query vocabulary."""
        row = _observation_row()
        del row["document_kind"]
        assert _doc(row)["document_kind"] == "segment"

        row = _chunk_row()
        row["document_kind"] = "something-the-assets-plane-invented"
        assert _doc(row)["document_kind"] == "segment"

    def test_the_model_defaults_to_segment(self):
        assert (
            SegmentIndexDocument(
                tenant_id="t",
                asset_id="a",
                segment_id="s",
                namespace="n",
                chunk_start_ms=0,
                chunk_rev=1,
            ).document_kind
            == "segment"
        )


class TestGranularityProvenanceIsProjected:
    def test_source_segment_ids_survive_projection(self):
        """The only route from a matched unit back to the exact source facts in it.
        Dropping it makes a unit hit unresolvable to in/out points."""
        assert _doc(_chunk_row())["source_segment_ids"] == ["obs-1", "obs-2", "obs-3"]

    def test_granularity_provenance_block_survives_projection(self):
        granularity = _doc(_chunk_row())["granularity"]
        assert granularity["policy_version"] == 2
        assert granularity["boundary_strategy_applied"] == "source_aligned"
        assert granularity["member_count"] == 3

    def test_the_phrase_surface_survives_projection(self):
        """It feeds the scoring spine, so a dropped key silently costs every
        boundary-straddling phrase match."""
        assert "next unit" in _doc(_chunk_row())["phrase_text"]

    def test_the_members_block_survives_projection(self):
        """The drill-down path from a unit hit to exact in/out points. Dropped, a
        coalesced hit can only report the unit's own span."""
        members = _doc(_chunk_row())["members"]
        assert [m["segment_id"] for m in members] == ["obs-1", "obs-2", "obs-3"]
        assert members[0]["end_ms"] == 7000

    def test_a_source_grain_row_carries_no_granularity_provenance(self):
        doc = _doc(_observation_row())
        assert "source_segment_ids" not in doc
        assert "granularity" not in doc

    def test_a_chunk_keeps_its_derived_time_range_and_ms(self):
        doc = _doc(_chunk_row())
        assert doc["start_ms"] == 0
        assert doc["end_ms"] == 20000
        assert doc["time_range"]["duration"]["value"] == 20000


class TestVersionProvenanceIsProjected:
    """The lane VERSION's stamp is projected onto every unit's document as flat
    facets — identities and names as they were at write time — beside the row facts."""

    _STAMP = {
        "origin": "pipeline",
        "actor": {"kind": "pipeline", "id": "pipe-1"},
        "producerLabel": "pegasus",
        "writerRun": {
            "executionId": "exec-1",
            "nodeRunId": "nr-1",
            "pipeline": {"kind": "pipeline", "id": "pipe-1", "nameAtWrite": "News", "version": 2},
            "node": {
                "kind": "node",
                "id": "update-asset-metadata",
                "coordinate": "update-asset-metadata@3.0.0",
                "nameAtWrite": "update-asset-metadata",
            },
        },
        "contributions": [
            {
                "role": "segmentation",
                "invocationId": "inv-1",
                "assurance": "asserted",
                "model": {
                    "kind": "model",
                    "id": "m",
                    "coordinate": "twelvelabs/pegasus1.5",
                    "nameAtWrite": "Pegasus 1.5",
                },
                "prompt": {
                    "kind": "prompt",
                    "id": "01M3",
                    "version": 4,
                    "nameAtWrite": "Pegasus News Segments",
                },
            }
        ],
        "derivedFrom": [],
        "writtenAt": "2026-10-02T21:20:30.000Z",
    }

    def test_stamp_facets_ride_beside_the_row_facts(self):
        row = {
            "segment_id": "s1",
            "time_range": {"start": 0, "end": 1},
            "payload": {"timerange": {}},
            "created_by": "nr-1",
            "created_by_type": "workflow",
            "created_at": "2026-10-02T21:20:30.000Z",
        }
        doc = _build_document(
            row=row,
            tenant_id="t1",
            asset_id="a1",
            namespace="editorial.stories",
            chunk_start=0,
            rev=3,
            asset_facets={"asset_type": "video", "status": "active", "title": "News"},
            access={},
            indexed_at="2026-01-01T00:00:00Z",
            version_provenance=self._STAMP,
        )
        prov = doc["provenance"]
        assert prov["created_by"] == "nr-1" and prov["created_by_type"] == "workflow"
        assert prov["origin"] == "pipeline" and prov["pipeline_name"] == "News"
        assert prov["prompt_ids"] == ["01M3"] and prov["prompt_names"] == ["Pegasus News Segments"]
        assert prov["model_ids"] == ["twelvelabs/pegasus1.5"]
        assert prov["producer_label"] == "pegasus" and prov["node"] == "update-asset-metadata@3.0.0"

    def test_no_stamp_keeps_the_row_facts_only(self):
        doc = _doc({"segment_id": "s1", "payload": {"timerange": {}}, "created_by": "u1"})
        assert doc["provenance"] == {"created_by": "u1"}
