"""merge-onscreen-names 1.4.0: ``oneParticipantPerSpeaker``.

The extraction model listed SPEAKER_00 twice in one interview, once unnamed and once as a
reporter named in the transcript; the unnamed entry then took the presenter's own card, and
one voice named two people. With the setting on (the default since 1.12.0), the entry with the
strongest name evidence stays and the other name moves to ``mentioned_people``.
"""

from __future__ import annotations

import logging

import handler as h
from node_middleware import NodeContext, NodeInput


def _ctx(config: dict) -> NodeContext:
    return NodeContext(
        pipeline_id="p-1",
        execution_id="e-1",
        correlation_id="c-1",
        tenant_id="t-1",
        node_id="merge-onscreen-names",
        instance_id="n_merge01",
        version="1.12.0",
        config={"analysisPath": "", "segmentsPath": "items", "maxCardSpeakers": 0, **config},
        s3=None,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _data() -> dict:
    return {
        "items": [
            {
                "kind": "interview",
                "participants": [
                    {"name": None, "speaker_id": "SPEAKER_00"},
                    {
                        "name": "Mirjana Tajric",
                        "name_as_spoken": "MIRJANA TEIRIK",
                        "speaker_id": "SPEAKER_00",
                        "role": "Cross asset reporter",
                    },
                    {"name": "Kim Fenmore", "speaker_id": "SPEAKER_01"},
                ],
                "mentioned_people": [],
            }
        ],
        "frames": [
            {
                "speaker_id": "SPEAKER_00",
                "analysis": {"nameCard": True, "name": "Harjit Sandor"},
            }
        ],
    }


def test_one_voice_keeps_the_name_its_own_card_shows() -> None:
    out = h.handler.__wrapped__(_ctx({"oneParticipantPerSpeaker": True}), NodeInput(data=_data()))

    item = out.data["items"][0]
    assert [(p["name"], p["speaker_id"]) for p in item["participants"]] == [
        ("Harjit Sandor", "SPEAKER_00"),
        ("Kim Fenmore", "SPEAKER_01"),
    ]
    assert item["mentioned_people"] == [
        {"name": "Mirjana Tajric", "name_as_spoken": "MIRJANA TEIRIK"}
    ]
    assert out.data["participants_collapsed"] == 1


def test_a_spoken_name_beats_an_unnamed_entry() -> None:
    data = _data()
    data["frames"] = []
    out = h.handler.__wrapped__(_ctx({"oneParticipantPerSpeaker": True}), NodeInput(data=data))

    item = out.data["items"][0]
    assert [p["name"] for p in item["participants"]] == ["Mirjana Tajric", "Kim Fenmore"]
    # The dropped entry had no name, so nothing is mentioned.
    assert item["mentioned_people"] == []


def test_off_keeps_both_entries() -> None:
    # Off, main's 1.7.0: the nameless duplicate takes its speaker handle (the analysis'
    # own name for the id), so one voice is listed twice under one name.
    out = h.handler.__wrapped__(_ctx({"oneParticipantPerSpeaker": False}), NodeInput(data=_data()))

    names = [p["name"] for p in out.data["items"][0]["participants"]]
    assert names == ["Mirjana Tajric", "Mirjana Tajric", "Kim Fenmore"]
    assert out.data["participants_collapsed"] == 0
