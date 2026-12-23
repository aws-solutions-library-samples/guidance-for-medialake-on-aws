"""An interview lane row carries the interview's subject as the block's `headline`.

The lane's rows used to hold the partition's `boundary_reason` as `label` and nothing else
(`participants` too, in the two lower-third pipelines, but that is a loose key the card does not
draw). The item also has a `subject`, a one-line statement of what the interview is about, and
the `editorial.interviews` block names a `headline` field for it. The writer that feeds each
pipeline's interview lane copies the subject across.

What stays out, and why: the item's `participants` hold names, roles and organisations, but the
block's `interviewer`, `interviewees` and `intervieweeTitles` ask for a split by who asked and
who answered, and the extraction does not say that (a role is free text such as `presenter`).
`topics` and `locations` have no matching field either: the block's `topicCategory` is an enum
the extraction's free-text category does not map onto, and `locationsReportedFrom` means where a
segment was filmed, which a mentioned place is not.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.templates.lower_third_chain import load

_REPO = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO / "extensions/templates/resources/pipelines"
_FIXTURE = Path(__file__).parent / "fixtures" / "sample_show_ep07_run_1_3_0.json"

#: Every pipeline that writes an interview lane, at its newest version.
_WRITERS = [
    "news-interview-extraction-pipeline",
    "news-interview-lower-third-live-pipeline",
    "news-interview-lower-third-pipeline",
    "news-interview-lower-third-routed-pipeline",
    "news-persona-diarization-async-pipeline",
    "news-persona-native-diarization-async-pipeline",
]


def _feeder_spec(pipeline: str) -> dict:
    """The `segmentItems` spec of the node whose `segment_items` the interview lane writes."""
    body = json.loads((_PIPELINES / pipeline / "1.1.0" / "body.json").read_text())
    labels = {n["instanceId"]: n for n in body["nodes"]}
    lane = next(n for n in body["nodes"] if n["label"] == "Interview Lane")
    feeders = [
        labels[e["source"]]
        for e in body["edges"]
        if e["target"] == lane["instanceId"]
        and labels[e["source"]]["nodeType"] == "normalize-partition"
    ]
    assert len(feeders) == 1, pipeline
    return feeders[0]["configuration"]["segmentItems"]


@pytest.mark.parametrize("pipeline", _WRITERS)
def test_each_interview_row_carries_its_subject_as_the_headline(pipeline: str) -> None:
    items = json.loads(_FIXTURE.read_text())["items"]
    interviews = [i for i in items if i["kind"] == "interview"]
    assert interviews

    rows = load("normalize-partition", "1.0.0")._segment_items(
        items, _feeder_spec(pipeline), "start_time", "end_time"
    )

    assert len(rows) == len(interviews)
    for item, row in zip(interviews, rows, strict=True):
        assert row["payload"]["label"] == item["boundary_reason"]
        assert row["payload"]["headline"] == item["subject"]


def test_the_lower_third_lanes_still_carry_the_participants() -> None:
    items = json.loads(_FIXTURE.read_text())["items"]
    for pipeline in (
        "news-interview-lower-third-pipeline",
        "news-interview-lower-third-routed-pipeline",
    ):
        rows = load("normalize-partition", "1.0.0")._segment_items(
            items, _feeder_spec(pipeline), "start_time", "end_time"
        )
        assert all("participants" in row["payload"] for row in rows), pipeline


def test_the_block_names_the_headline() -> None:
    body = json.loads(
        (
            _REPO
            / "extensions/templates/resources/schemas/interview-segment-schema/1.0.0/body.json"
        ).read_text()
    )
    assert "headline" in {f["name"] for f in body["fields"]}
