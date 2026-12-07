"""merge-onscreen-names 1.5.0: ``exclusiveCardNames``.

On a test deployment an anchor with no spoken name took a guest's card that was on screen once in
the anchor's turn, while the guest spoke that name and showed the card ten times. Both
voices then carried the guest's name and became one person. With the setting on (the
default since 1.12.0), a nameless participant skips a card another speaker owns and
takes the next free one, or stays unnamed. Off, the binding is 1.7.0's.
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


def _card(speaker: str, name: str) -> dict:
    return {"speaker_id": speaker, "analysis": {"nameCard": True, "name": name}}


def _data(*, presenter_cards: list[str]) -> dict:
    return {
        "items": [
            {
                "kind": "interview",
                # The nameless presenter is listed first, as the model listed it.
                "participants": [
                    {"name": None, "speaker_id": "SPEAKER_00", "role": "presenter"},
                    {"name": "John Taylor", "speaker_id": "SPEAKER_02"},
                ],
                "mentioned_people": [],
            }
        ],
        "frames": [
            *[_card("SPEAKER_00", n) for n in presenter_cards],
            *[_card("SPEAKER_02", "John Taylor") for _ in range(10)],
        ],
    }


def _names(out) -> list[tuple[str | None, str]]:
    return [(p.get("name"), p["speaker_id"]) for p in out.data["items"][0]["participants"]]


def test_a_nameless_voice_skips_a_card_another_speaker_speaks_and_takes_the_next() -> None:
    data = _data(presenter_cards=["John Taylor", "John Taylor", "MARIANNE DELCUA"])
    out = h.handler.__wrapped__(_ctx({"exclusiveCardNames": True}), NodeInput(data=data))

    # 1.6.0: the all-caps card name is title-cased.
    assert _names(out) == [("Marianne Delcua", "SPEAKER_00"), ("John Taylor", "SPEAKER_02")]
    assert out.data["cards_withheld"] == 0


def test_a_nameless_voice_with_only_owned_cards_stays_unnamed() -> None:
    data = _data(presenter_cards=["John Taylor"])
    out = h.handler.__wrapped__(_ctx({"exclusiveCardNames": True}), NodeInput(data=data))

    assert _names(out) == [(None, "SPEAKER_00"), ("John Taylor", "SPEAKER_02")]
    # 1.12.0: the card names a person already known on another speaker id, which is
    # main's guarded nameless refusal; cards_withheld counts only what ownership alone
    # withheld.
    assert out.data["merge_counts"]["nameless_refused"] == 1
    assert out.data["cards_withheld"] == 0


def test_a_card_resembling_another_speakers_bound_name_is_owned() -> None:
    # The guest spoke "Lee Brogan" and their card promoted it; the anchor's one frame
    # read the card a little differently.
    data = {
        "items": [
            {
                "kind": "interview",
                "participants": [
                    {"name": None, "speaker_id": "SPEAKER_01", "role": "anchor"},
                    {"name": "Lee Brogan", "speaker_id": "SPEAKER_06"},
                ],
            }
        ],
        "frames": [
            _card("SPEAKER_01", "Leigh Brogen"),
            _card("SPEAKER_06", "Leign Brogen"),
            _card("SPEAKER_06", "Leign Brogen"),
        ],
    }
    out = h.handler.__wrapped__(
        _ctx({"exclusiveCardNames": True, "namePromoteThreshold": 0.55}), NodeInput(data=data)
    )

    assert _names(out) == [(None, "SPEAKER_01"), ("Leign Brogen", "SPEAKER_06")]


def test_a_card_another_nameless_voice_showed_more_often_is_theirs() -> None:
    data = {
        "items": [
            {
                "kind": "interview",
                "participants": [
                    {"name": None, "speaker_id": "SPEAKER_00"},
                    {"name": None, "speaker_id": "SPEAKER_01"},
                ],
            }
        ],
        "frames": [
            _card("SPEAKER_00", "Emma Grendon"),
            *[_card("SPEAKER_01", "Emma Grendon") for _ in range(5)],
        ],
    }
    out = h.handler.__wrapped__(_ctx({"exclusiveCardNames": True}), NodeInput(data=data))

    assert _names(out) == [(None, "SPEAKER_00"), ("Emma Grendon", "SPEAKER_01")]
