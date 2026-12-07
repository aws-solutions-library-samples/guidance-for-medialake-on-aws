"""The asset-facet staleness fix.

**Staleness (a confirmed defect).** The projection denormalises `asset_title`,
`asset_status` and `asset_type` onto every segment document, but nothing refreshed
them: renaming an asset left stale titles on its segments, and moving it to trash
left its segments searchable and marked active. The trigger that fixes it now lives
in `test_index_segments_stream_trigger.py` (META#CORE records);
this file covers what the DOCUMENT must carry.
"""

from __future__ import annotations

from workers.index_segments.logic import _build_document


def _facets(**over):
    facets = {"asset_type": "audio", "status": "active", "title": "Interview"}
    facets.update(over)
    return facets


def _doc(row=None, facets=None):
    return _build_document(
        row=row
        or {
            "segment_id": "obs-1",
            "document_kind": "observation",
            "start_ms": 0,
            "end_ms": 1000,
            "payload": {"label": "hello"},
        },
        tenant_id="t1",
        asset_id="a1",
        namespace="audio.transcript",
        chunk_start=0,
        rev=1,
        asset_facets=(facets if facets is not None else _facets()),
        access={},
        indexed_at="2026-01-01T00:00:00Z",
    )


class TestNoLatestVersionFlag:
    def test_the_document_carries_no_latest_version_flag(self):
        """Versions live inside one asset, so a segment document has no such flag."""
        assert "is_latest_version" not in _doc()
