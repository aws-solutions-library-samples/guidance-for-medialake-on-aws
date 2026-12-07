"""A segment document carries its lane's payload under
``metadata.{namespace}`` and mirrors only the display projection to the top level.

Why this shape: a query addresses a lane field at ``metadata.{namespace}.{field}``, the
path Schema generates for each published segment block and ``apply_block_mapping`` adds to
the segment projection. A hand-maintained promotion list (the former ``PAYLOAD_FIELDS``)
could not serve a tenant-authored lane and once stopped every lane indexing on one missing
dataclass attribute; there is nothing left here to forget.

Also pins the direct-invoke REBUILD form of the handler, which is how the index is
re-projected after the mapping change (segment documents are a projection, so no
data is lost by rebuilding them).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from workers.index_segments import handler as h
from workers.index_segments.logic import _build_document
from workers.index_segments.models import DISPLAY_FIELDS, SegmentIndexDocument


def _tr(start_ms: int, end_ms: int) -> dict:
    return {
        "start_time": {"value": start_ms, "rate": 1000},
        "duration": {"value": end_ms - start_ms, "rate": 1000},
    }


def _row(**payload) -> dict:
    return {
        "segment_id": "seg-1",
        "start_ms": 1000,
        "end_ms": 4000,
        "time_range": _tr(1000, 4000),
        "payload": {"timerange": _tr(1000, 4000), **payload},
        "created_by": "u1",
        "created_at": "2026-01-01T00:00:00Z",
    }


def _doc(namespace: str, row: dict) -> dict:
    return _build_document(
        tenant_id="t",
        asset_id="a",
        namespace=namespace,
        chunk_start=0,
        rev=3,
        row=row,
        asset_facets={"asset_type": "video", "status": "active", "title": "Clip"},
        access={},
        indexed_at="2026-01-01T00:00:00Z",
    )


def test_a_seeded_lane_rides_metadata_namespace_whole():
    doc = _doc(
        "video.shots",
        _row(shotIndex=7, shotType="static", syncPop=False, recurrenceGroup="g1", label="shot 7"),
    )
    assert doc["metadata"] == {
        "video.shots": {
            "shotIndex": 7,
            "shotType": "static",
            "syncPop": False,
            "recurrenceGroup": "g1",
            "label": "shot 7",
        }
    }
    # No lane column at the top level — a query addresses metadata.video.shots.shotType.
    for lane_column in ("shotIndex", "shotType", "syncPop", "recurrenceGroup"):
        assert lane_column not in doc, lane_column


def test_a_tenant_lane_needs_no_code_change():
    """The whole point: a field nobody in this repo has heard of is indexed at its
    namespace path, ready for the block mapping to make it queryable."""
    doc = _doc("acme.annotations", _row(mood="tense", reviewerScore=4.5, label="scene 2"))
    assert doc["metadata"] == {
        "acme.annotations": {"mood": "tense", "reviewerScore": 4.5, "label": "scene 2"}
    }


def test_display_projection_is_mirrored_and_only_that():
    doc = _doc(
        "audio.transcript",
        _row(label="hello", notes="n", speaker="speaker_0", confidence=0.9, language="en"),
    )
    assert doc["label"] == "hello"
    assert doc["notes"] == "n"
    assert doc["speaker"] == "speaker_0"
    assert doc["confidence"] == 0.9
    assert "language" not in doc
    assert doc["metadata"]["audio.transcript"]["language"] == "en"
    assert set(DISPLAY_FIELDS) == {"label", "notes", "speaker", "confidence"}


def test_timerange_is_not_repeated_under_metadata():
    doc = _doc("audio.transcript", _row(label="x"))
    assert "timerange" not in doc["metadata"]["audio.transcript"]
    assert doc["start_ms"] == 1000 and doc["end_ms"] == 4000


def test_an_empty_payload_writes_no_metadata_block():
    doc = _doc("audio.transcript", _row())
    assert "metadata" not in doc or doc["metadata"] == {}


def test_no_promotion_allow_list_remains():
    import workers.index_segments.models as models

    assert not hasattr(models, "PAYLOAD_FIELDS")
    from dataclasses import fields

    assert "language" not in {f.name for f in fields(SegmentIndexDocument)}


# ---------------------------------------------------------------------------
# Direct-invoke rebuild
# ---------------------------------------------------------------------------


def test_rebuild_reindexes_each_named_asset_and_reports_per_asset_failures(monkeypatch):
    calls: list[tuple[str, str]] = []

    def fake_reindex(tenant_id, asset_id):
        calls.append((tenant_id, asset_id))
        if asset_id == "bad":
            raise RuntimeError("boom")
        return 3

    monkeypatch.setattr(h.logic, "reindex_asset", fake_reindex)
    monkeypatch.setattr(h.logic, "begin_batch", lambda: None)
    out = h._rebuild({"tenant_id": "t1", "asset_ids": ["a1", "bad", "a2"]})
    assert calls == [("t1", "a1"), ("t1", "bad"), ("t1", "a2")]
    assert out == {"tenant_id": "t1", "assets": 3, "documents": 6, "failed_asset_ids": ["bad"]}


def test_rebuild_rejects_a_malformed_or_oversized_request():
    with pytest.raises(ValueError):
        h._rebuild({"asset_ids": ["a"]})
    with pytest.raises(ValueError):
        h._rebuild({"tenant_id": "t", "asset_ids": "a"})
    with pytest.raises(ValueError):
        h._rebuild(
            {"tenant_id": "t", "asset_ids": ["a"] * (h.MAX_REINDEX_ASSETS_PER_INVOCATION + 1)}
        )


def test_handler_routes_a_reindex_event_and_leaves_stream_batches_alone(monkeypatch):
    monkeypatch.setattr(h, "_rebuild", lambda req: {"ok": req["tenant_id"]})
    processed = {}

    def fake_process_partial_response(**kwargs):
        processed["called"] = True
        return {"batchItemFailures": []}

    monkeypatch.setattr(h, "process_partial_response", fake_process_partial_response)
    monkeypatch.setattr(h.logic, "begin_batch", lambda: None)
    ctx = MagicMock()
    with patch.object(h, "background_middleware", lambda *a, **k: lambda f: f):
        assert h.handler.__wrapped__({"reindex": {"tenant_id": "t"}}, ctx) == {"ok": "t"}  # type: ignore[attr-defined]
        assert h.handler.__wrapped__({"Records": []}, ctx) == {"batchItemFailures": []}  # type: ignore[attr-defined]
    assert processed["called"] is True
