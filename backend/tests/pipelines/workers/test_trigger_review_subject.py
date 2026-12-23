"""Trigger worker: review events build an envelope on the asset (B1)."""

from __future__ import annotations

import pytest

from pipelines.workers.trigger import handler as worker
from pipelines.workers.trigger.handler import _synthesize_service_event_envelope
from shared_utilities.trigger_envelope import parse_envelope

ASSET = "01a0740b905d_205c7db8dc79"
SEGMENT = {
    "kind": "asset_segment",
    "assetId": ASSET,
    "extent": {
        "kind": "time_range",
        "timeRange": {
            "start_time": {"value": 0, "rate": 1000},
            "duration": {"value": 5000, "rate": 1000},
        },
    },
}
WHOLE = {"kind": "asset", "assetId": ASSET}


def _event(detail_type: str, **detail) -> dict:
    return {
        "source": "media-lake.reviews",
        "detail-type": detail_type,
        "detail": {"pipeline_id": "p-1", "workflow_execution_id": "e-1", **detail},
    }


def _subjects(event: dict) -> list[dict]:
    envelope = _synthesize_service_event_envelope(event)
    assert envelope is not None
    parse_envelope(envelope)
    return envelope["subjects"]


@pytest.mark.parametrize(
    "detail_type", ["ReviewCreated", "ReviewChangesRequested", "ReviewSlaBreached"]
)
def test_a_review_event_with_a_subject_is_on_the_asset(detail_type):
    assert _subjects(_event(detail_type, asset_id=ASSET, ref=WHOLE)) == [WHOLE]


def test_the_decided_event_is_on_the_segment_when_the_trigger_accepts_segments(monkeypatch):
    monkeypatch.setattr(worker, "TRIGGER_SUBJECT_KINDS", frozenset({"asset", "asset_segment"}))
    assert _subjects(_event("ReviewSubjectDecided", asset_id=ASSET, ref=SEGMENT)) == [SEGMENT]


def test_the_decided_event_falls_back_to_the_asset_for_an_asset_only_trigger(monkeypatch):
    monkeypatch.setattr(worker, "TRIGGER_SUBJECT_KINDS", frozenset({"asset"}))
    assert _subjects(_event("ReviewSubjectDecided", asset_id=ASSET, ref=SEGMENT)) == [WHOLE]


@pytest.mark.parametrize(
    "detail_type",
    ["ReviewCreated", "ReviewSubjectDecided", "ReviewChangesRequested", "ReviewSlaBreached"],
)
def test_a_subjectless_review_event_is_refused(detail_type):
    # Zero or two-plus assets: W1-R leaves both fields empty.
    assert _synthesize_service_event_envelope(_event(detail_type, asset_id="", ref={})) is None
    assert _synthesize_service_event_envelope(_event(detail_type)) is None
