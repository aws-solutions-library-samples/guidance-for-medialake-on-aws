"""merge-onscreen-names 1.12.4: a guest named on the presenter's voice is not the presenter.

Diarization merged a reporter's answers into the anchor's speaker id in one interview of
a news programme, and the analysis named that id after the reporter there and left the
anchor out of the item. The anchor's handle read as two people, so she went unnamed, and
the interview's only participant became the reporter on the anchor's voice. The shape is
reproduced here with neutral names.
"""

from __future__ import annotations

from test_clip_voices import _parts, _Programme, _run


def _programme(named_items: int = 7) -> tuple[_Programme, int]:
    """Presenter S00 is named "Ada Presenter" in ``named_items`` interviews with a guest
    on a voice of their own; in the last, the guest's answers are on S00 and the
    analysis named S00 after her."""
    p = _Programme()
    guests = ("S02", "S03", "S04", "S05", "S06", "S07", "S08", "S09")
    for n in range(named_items):
        guest = guests[n]
        p.interview(
            ("S00", 25), (guest, 50), ("S00", 15), (guest, 40),
            names={"S00": "Ada Presenter", guest: f"Guest Number{n}"},
        )  # fmt: skip
    merged = p.interview(
        ("S00", 60), ("S00", 45), ("S00", 50),
        names={"S00": "Vera Reporter"},
    )  # fmt: skip
    return p, merged


def test_the_guest_on_the_presenters_voice_becomes_a_mention() -> None:
    p, merged = _programme()
    out = _run(p, [])

    assert _parts(out, merged) == {"S00": "Ada Presenter"}
    [entry] = out["items"][merged]["participants"]
    assert entry["name_origin"] == "presenter"
    assert "role" not in entry and "name_as_spoken" not in entry
    [mention] = [
        m for m in out["items"][merged]["mentioned_people"] if m["name"] == "Vera Reporter"
    ]
    assert mention["reason"] == "presenter_voice"
    assert mention["moved_from"] == "participants"
    assert out["presenter_voices"] == [
        {"item": merged, "speaker_id": "S00", "name": "Vera Reporter", "presenter": "Ada Presenter"}
    ]
    assert out["merge_counts"]["presenter_voices_settled"] == 1
    handle = out["speaker_handles"]["S00"]
    assert handle["status"] == "resolved"
    assert handle["name"] == "Ada Presenter"
    assert handle["contradicted_items"] == [merged]
    # The interviews that named the presenter are unchanged.
    for index in range(merged):
        assert _parts(out, index)["S00"] == "Ada Presenter"


def test_a_tie_names_nobody() -> None:
    p = _Programme()
    for n, name in enumerate(("Ada Presenter", "Ada Presenter", "Vera Reporter", "Vera Reporter")):
        guest = f"S1{n}"
        p.interview(
            ("S00", 25), (guest, 50), ("S00", 15), (guest, 40),
            names={"S00": name, guest: f"Guest Number{n}"},
        )  # fmt: skip
    out = _run(p, [])

    assert out["speaker_handles"]["S00"]["status"] == "ambiguous"
    assert out["presenter_voices"] == []
    assert [_parts(out, i)["S00"] for i in range(4)] == [
        "Ada Presenter",
        "Ada Presenter",
        "Vera Reporter",
        "Vera Reporter",
    ]


def test_a_minority_below_the_presenter_share_is_left_alone() -> None:
    p = _Programme()
    names = ("Ada Presenter", "Ada Presenter", "Ada Presenter", "Vera Reporter", "Cal Anchor")
    for n, name in enumerate(names):
        guest = f"S1{n}"
        p.interview(
            ("S00", 25), (guest, 50), ("S00", 15), (guest, 40),
            names={"S00": name, guest: f"Guest Number{n}"},
        )  # fmt: skip
    # 3 of 5 is 0.6, the default share; a 0.7 share refuses it.
    out = _run(p, [], presenterMinShare=0.7)

    assert out["speaker_handles"]["S00"]["status"] == "ambiguous"
    assert out["presenter_voices"] == []
    assert _parts(out, 3)["S00"] == "Vera Reporter"
