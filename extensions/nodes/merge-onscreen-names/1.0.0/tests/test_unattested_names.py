"""merge-onscreen-names 1.12.1: ``withdrawUnattestedNames``.

On a news programme the analysis labelled an anchor's voice "Harris debate clip" in one
interview: no ``name_as_spoken``, no cue saying it, no card resembling it. Kept, it made
the anchor's speaker id ambiguous, so her name never reached that interview, and the
label was minted as a Person. With the setting on (the default), such a name is cleared
before the presenter pre-pass and the voice is named like any other nameless one.
"""

from __future__ import annotations

import json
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
        version="1.12.2",
        config={"analysisPath": "", "segmentsPath": "items", "maxCardSpeakers": 0, **config},
        s3=None,
        logger=logging.getLogger("test"),
        data_bucket="data-bucket",
        execution_prefix="executions/t-1/p-1/e-1/",
        derived_bucket="derived-bucket",
    )


def _cue(start: str, end: str, speaker: str, text: str) -> dict:
    return {"start_time": start, "end_time": end, "speaker_id": speaker, "text": text}


#: The anchor (SPEAKER_01) is named "Haylee Brons" in two interviews; in the third the
#: analysis wrote a label for her voice. The guest (SPEAKER_02) has an unspoken,
#: card-backed name; SPEAKER_03's name is spoken.
_CUES = [
    _cue("00:00:01.000", "00:00:05.000", "SPEAKER_01", "I'm Haylee Brons, welcome."),
    _cue("00:00:06.000", "00:00:20.000", "SPEAKER_03", "Thanks. As Dale Hendry said, rates."),
    _cue("00:01:01.000", "00:01:05.000", "SPEAKER_01", "Back to the markets."),
    _cue("00:01:06.000", "00:01:20.000", "SPEAKER_02", "Equities rallied on the open."),
    _cue("00:02:01.000", "00:02:05.000", "SPEAKER_01", "And the debate last night."),
    _cue("00:02:06.000", "00:02:20.000", "SPEAKER_04", "It was a rough night for him."),
]


def _item(start: str, end: str, participants: list[dict]) -> dict:
    return {
        "kind": "interview",
        "start_time": start,
        "end_time": end,
        "participants": participants,
        "mentioned_people": [],
    }


def _data() -> dict:
    return {
        "items": [
            _item(
                "00:00:01.000",
                "00:00:20.000",
                [
                    {
                        "name": "Haylee Brons",
                        "name_as_spoken": "Haylee Brons",
                        "speaker_id": "SPEAKER_01",
                    },
                    {"name": "Dale Hendry", "name_as_spoken": None, "speaker_id": "SPEAKER_03"},
                ],
            ),
            _item(
                "00:01:01.000",
                "00:01:20.000",
                [
                    {
                        "name": "Haylee Brons",
                        "name_as_spoken": "Haylee Brons",
                        "speaker_id": "SPEAKER_01",
                    },
                    {"name": "Ronali Varek", "name_as_spoken": None, "speaker_id": "SPEAKER_02"},
                ],
            ),
            _item(
                "00:02:01.000",
                "00:02:20.000",
                [
                    {
                        "name": "Hendry debate clip",
                        "name_as_spoken": None,
                        "speaker_id": "SPEAKER_01",
                    },
                    {"name": None, "speaker_id": "SPEAKER_04"},
                ],
            ),
        ],
        "frames": [
            {
                "speaker_id": "SPEAKER_02",
                "time": 70.0,
                "analysis": {"nameCard": True, "name": "RONALI VAREK"},
            }
        ],
    }


def _run(config: dict, *, cues: list[dict] | None = _CUES) -> dict:
    extra = {"frameTimeField": "time"}
    if cues is not None:
        extra["cues"] = json.dumps(cues)
    return h.handler.__wrapped__(_ctx({**extra, **config}), NodeInput(data=_data())).data


def _names(out: dict, index: int) -> list[tuple[str | None, str]]:
    return [(p.get("name"), p["speaker_id"]) for p in out["items"][index]["participants"]]


def test_an_unattested_label_is_withdrawn_and_the_voice_takes_its_own_name() -> None:
    out = _run({})

    assert out["unattested_names"] == [
        {"item": 2, "speaker_id": "SPEAKER_01", "name": "Hendry debate clip"}
    ]
    assert out["merge_counts"]["unattested_names_withdrawn"] == 1
    assert ("Haylee Brons", "SPEAKER_01") in _names(out, 2)
    assert out["speaker_handles"]["SPEAKER_01"]["status"] == "resolved"


def test_spoken_and_card_backed_names_are_kept() -> None:
    out = _run({})

    # Spoken in a cue (no name_as_spoken), and backed by a card (never spoken).
    assert ("Dale Hendry", "SPEAKER_03") in _names(out, 0)
    assert ("Ronali Varek", "SPEAKER_02") in _names(out, 1)


def test_off_or_without_cues_keeps_1_12_0s_output() -> None:
    # 1.12.4's presenter-voice settlement would also replace the label (the anchor is
    # named on SPEAKER_01 in the other items), so it is off here with the rest.
    off = {"settlePresenterVoices": False}
    for out in (_run({"withdrawUnattestedNames": False, **off}), _run(off, cues=None)):
        assert "unattested_names" not in out
        assert "unattested_names_withdrawn" not in out["merge_counts"]
        assert ("Hendry debate clip", "SPEAKER_01") in _names(out, 2)


def test_without_cues_the_presenters_voice_is_still_settled() -> None:
    """1.12.4: the label on the anchor's voice is the minority name of a presenter's
    speaker id, so it is settled to the anchor without cues too."""
    out = _run({}, cues=None)
    assert ("Haylee Brons", "SPEAKER_01") in _names(out, 2)
    assert {
        "item": 2,
        "speaker_id": "SPEAKER_01",
        "name": "Hendry debate clip",
        "presenter": "Haylee Brons",
    } in out["presenter_voices"]
