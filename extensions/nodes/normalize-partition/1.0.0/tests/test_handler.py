"""Unit tests for the normalize-partition node handler (1.0.0 to 1.4.0).

What is worth pinning is the arithmetic and, more importantly, what the node
REFUSES to do. Closing a hole by extending a neighbour would be cheaper and is
wrong: it would attribute one item's content — a different story, a different
speaker — to the item before it, silently. Inserting says only "this range exists
and nothing was extracted here", which is true.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from handler import handler
from node_middleware import NodeContext, NodeInput


def _cues(n: int, step: float = 10.0) -> list[dict[str, Any]]:
    out = []
    for i in range(n):
        s, e = i * step, i * step + step - 1
        out.append(
            {
                "id": i,
                "start_time": f"00:00:{s:06.3f}"
                if s < 60
                else f"00:{int(s // 60):02d}:{s % 60:06.3f}",
                "end_time": f"00:00:{e:06.3f}"
                if e < 60
                else f"00:{int(e // 60):02d}:{e % 60:06.3f}",
                "text": f"cue {i}",
            }
        )
    return out


CUES = _cues(20)


def _ctx(config: dict[str, Any]) -> NodeContext:
    base = {
        "sourcePath": "analysis",
        "listPath": "segments",
        "startField": "start_time",
        "endField": "end_time",
        "cues": json.dumps(CUES),
        "fillWith": {"kind": "untyped", "participants": []},
    }
    base.update(config)
    return NodeContext(
        pipeline_id="p",
        execution_id="e",
        correlation_id="c",
        tenant_id="t",
        node_id="normalize-partition",
        instance_id="i",
        version="1.0.0",
        config=base,
        logger=logging.getLogger("test-normalize"),
        data_bucket="b",
        execution_prefix="p/",
    )


def _seg(a: int, b: int, **kw: Any) -> dict[str, Any]:
    return {
        "start_time": CUES[a]["start_time"],
        "end_time": CUES[b]["end_time"],
        "kind": "interview",
        **kw,
    }


def _run(segments: list[dict[str, Any]], **config: Any):
    return handler.__wrapped__(
        _ctx(config), NodeInput(data={"analysis": {"segments": segments}})
    ).data


def _span(item) -> tuple[int, int]:
    a = next(i for i, c in enumerate(CUES) if c["start_time"] == item["start_time"])
    b = next(i for i, c in enumerate(CUES) if c["end_time"] == item["end_time"])
    return a, b


def test_a_complete_partition_is_left_alone() -> None:
    d = _run([_seg(0, 9), _seg(10, 19)])
    assert d["items_out"] == 2
    assert d["gaps_filled"] == 0
    assert d["boundaries_snapped"] == 0
    assert d["coverage"] == 1.0


def test_a_hole_is_closed_by_INSERTING_never_by_extending() -> None:
    """The whole point. Extending segment 1 over cues 5-9 would claim its subject
    and its participants cover material they never touched."""
    d = _run([_seg(0, 4, subject="first"), _seg(10, 19, subject="second")])

    spans = [(_span(s), s.get("subject"), s["kind"]) for s in d["items"]]
    assert spans == [
        ((0, 4), "first", "interview"),
        ((5, 9), None, "untyped"),  # fillWith declares no subject here
        ((10, 19), "second", "interview"),
    ]
    assert d["gaps"] == [
        {
            "start_cue": 5,
            "end_cue": 9,
            "cue_count": 5,
            "start_time": CUES[5]["start_time"],
            "end_time": CUES[9]["end_time"],
        }
    ]
    assert d["coverage"] == 1.0


def test_the_filler_is_shaped_like_a_real_item() -> None:
    """A downstream step must read a filler without a special case and simply
    find nothing in it."""
    d = _run([_seg(0, 4), _seg(10, 19)])
    filler = d["items"][1]
    assert filler["kind"] == "untyped"
    assert filler["participants"] == []
    assert "start_time" in filler and "end_time" in filler


def test_a_boundary_that_is_merely_close_is_snapped_to_the_real_cue() -> None:
    """Measured failure: on two real programmes 4 of 13 and 1 of 17 boundaries
    matched no cue. A value that looks right is worse than a wrong one — and it
    made an earlier coverage measurement drop whole segments as unusable."""
    off = _seg(0, 9)
    # cue 9 really ends at 99s; 98.7 is nearest to it and to nothing else.
    off["end_time"] = "00:01:38.700"
    d = _run([off, _seg(10, 19)])
    assert d["boundaries_snapped"] == 1
    assert _span(d["items"][0]) == (0, 9)
    assert d["gaps_filled"] == 0, "snapping must not leave a phantom hole"


def test_snapping_removes_a_phantom_hole_rather_than_reporting_one() -> None:
    """This is the bug an exact-match-only measurement created: a segment whose
    boundary was off by a hair was dropped entirely, and 34 cues looked missing
    when the segment covering them was right there."""
    off = _seg(3, 14)
    off["start_time"] = "00:00:29.500"
    d = _run([_seg(0, 2), off, _seg(15, 19)])
    assert d["gaps_filled"] == 0
    assert [_span(s) for s in d["items"]] == [(0, 2), (3, 14), (15, 19)]


def test_items_out_of_order_do_not_produce_phantom_gaps() -> None:
    d = _run([_seg(10, 19), _seg(0, 9)])
    assert [_span(s) for s in d["items"]] == [(0, 9), (10, 19)]
    assert d["gaps_filled"] == 0


def test_an_overlap_trims_the_LATER_item_never_the_earlier() -> None:
    """Shortening a span the model did claim, on the strength of one it claimed
    afterwards, would be the same silent rewrite as extending over a hole."""
    d = _run([_seg(0, 9, subject="first"), _seg(7, 19, subject="second")])
    assert d["overlaps_trimmed"] == 1
    assert [(_span(s), s.get("subject")) for s in d["items"]] == [
        ((0, 9), "first"),
        ((10, 19), "second"),
    ]
    assert d["coverage"] == 1.0


def test_an_item_wholly_inside_another_is_dropped() -> None:
    d = _run([_seg(0, 19, subject="whole"), _seg(5, 8, subject="inside")])
    assert [s.get("subject") for s in d["items"]] == ["whole"]
    assert d["coverage"] == 1.0


def test_holes_at_both_ends_are_closed() -> None:
    d = _run([_seg(4, 12)])
    assert [_span(s) for s in d["items"]] == [(0, 3), (4, 12), (13, 19)]
    assert d["gaps_filled"] == 2
    assert d["gap_cue_count"] == 11


def test_an_end_before_its_start_collapses_rather_than_inventing_a_span() -> None:
    bad = _seg(5, 9)
    bad["end_time"] = CUES[2]["end_time"]
    d = _run([bad])
    a, b = _span([s for s in d["items"] if s["kind"] == "interview"][0])
    assert a == b == 5


def test_the_list_is_also_emitted_under_its_original_key() -> None:
    """So a downstream step wired to 'segments' keeps working unchanged."""
    d = _run([_seg(0, 19)])
    assert d["segments"] == d["items"]


def test_a_json_string_analysis_and_a_json_string_cue_list_are_parsed() -> None:
    payload = json.dumps({"segments": [_seg(0, 19)]})
    d = handler.__wrapped__(_ctx({}), NodeInput(data={"analysis": payload})).data
    assert d["coverage"] == 1.0


def test_a_bare_number_boundary_is_understood() -> None:
    """load-output's timeFormat is configurable, so seconds are a legal shape."""
    cues = [
        {"start_time": 0.0, "end_time": 9.0},
        {"start_time": 10.0, "end_time": 19.0},
    ]
    ctx = _ctx({"cues": json.dumps(cues)})
    d = handler.__wrapped__(
        ctx,
        NodeInput(data={"analysis": {"segments": [{"start_time": 0.0, "end_time": 19.0}]}}),
    ).data
    assert d["coverage"] == 1.0
    assert d["gaps_filled"] == 0


def test_an_unresolved_cue_reference_fails_loudly() -> None:
    """Nothing validates alias references at deploy time, and an unresolved one
    passes downstream as a literal string — so snapping against nothing must not
    look like success."""
    with pytest.raises(ValueError, match="unresolved"):
        _run([_seg(0, 19)], cues="{{nodes.load_output.output.transcript}}")


def test_a_missing_list_fails_loudly() -> None:
    with pytest.raises(ValueError, match="no list at sourcePath"):
        handler.__wrapped__(_ctx({}), NodeInput(data={"analysis": {"segments": []}}))


def test_a_cue_list_with_no_usable_rows_fails_loudly() -> None:
    with pytest.raises(ValueError, match="no usable rows"):
        _run([_seg(0, 19)], cues=json.dumps([{"nope": 1}]))


def test_the_node_names_no_domain() -> None:
    """Driven by declared field names, like load-output. A story list with
    different field names must work with configuration alone."""
    cues = [
        {"from": "00:00:00.000", "to": "00:00:05.000"},
        {"from": "00:00:05.000", "to": "00:00:10.000"},
        {"from": "00:00:10.000", "to": "00:00:15.000"},
    ]
    ctx = _ctx(
        {
            "cues": json.dumps(cues),
            "sourcePath": "",
            "listPath": "stories",
            "startField": "from",
            "endField": "to",
            "fillWith": {"headline": ""},
        }
    )
    d = handler.__wrapped__(
        ctx,
        NodeInput(data={"stories": [{"from": "00:00:00.000", "to": "00:00:05.000"}]}),
    ).data
    assert d["gaps_filled"] == 1
    assert d["items"][1] == {
        "headline": "",
        "from": "00:00:05.000",
        "to": "00:00:15.000",
        "_inserted": True,
    }


# ---------------------------------------------------------------------------
# Absorbed voices: a clip played into a conversation
# ---------------------------------------------------------------------------


def _voiced(n: int, voices: list[str]) -> list[dict[str, Any]]:
    """Cue list with a speaker per cue."""
    cues = _cues(n)
    for i, c in enumerate(cues):
        c["speaker_id"] = voices[i]
    return cues


def _run_voiced(cues, segments, **config):
    cfg = {"cues": json.dumps(cues), **config}
    ctx = _ctx(cfg)
    return handler.__wrapped__(ctx, NodeInput(data={"analysis": {"segments": segments}})).data


def _s(cues, a: int, b: int, **kw: Any) -> dict[str, Any]:
    return {
        "start_time": cues[a]["start_time"],
        "end_time": cues[b]["end_time"],
        "kind": "interview",
        **kw,
    }


def _p(*ids: str) -> list[dict[str, str]]:
    return [{"speaker_id": i} for i in ids]


def test_a_voice_inside_the_span_but_not_declared_is_reported() -> None:
    """The measured case: a guest's clip and the presenter naming him one cue
    earlier sat inside a segment whose participants were the two people
    conversing, so he never reached the graph."""
    cues = _voiced(10, ["A", "A", "B", "A", "C", "C", "C", "C", "A", "B"])
    d = _run_voiced(cues, [_s(cues, 0, 9, participants=_p("A", "B"))])

    assert d["absorbed_count"] == 1
    a = d["absorbed_speakers"][0]
    assert a["speaker_id"] == "C"
    assert (a["start_cue"], a["end_cue"], a["cue_count"]) == (4, 7, 4)
    assert a["declared_speakers"] == ["A", "B"]
    assert a["item_index"] == 0


def test_an_item_with_no_declared_participants_is_not_flagged() -> None:
    """A monologue is not absorbing a voice, it simply is not a conversation.
    Flagging every monologue's speaker would bury the real finding in noise."""
    cues = _voiced(10, ["A"] * 10)
    d = _run_voiced(cues, [_s(cues, 0, 9, kind="monologue", participants=[])])
    assert d["absorbed_count"] == 0


def test_a_filler_inserted_over_a_hole_is_never_flagged() -> None:
    cues = _voiced(10, ["A", "A", "B", "C", "C", "C", "C", "C", "A", "B"])
    d = _run_voiced(cues, [_s(cues, 0, 2, participants=_p("A", "B"))])
    assert d["gaps_filled"] == 1
    assert d["absorbed_count"] == 0, "the filler declares no participants"


def test_every_declared_voice_present_reports_nothing() -> None:
    cues = _voiced(6, ["A", "B", "A", "B", "A", "B"])
    d = _run_voiced(cues, [_s(cues, 0, 5, participants=_p("A", "B"))])
    assert d["absorbed_speakers"] == []


def test_several_absorbed_voices_are_each_reported_with_their_own_range() -> None:
    cues = _voiced(8, ["A", "C", "C", "A", "B", "D", "A", "B"])
    d = _run_voiced(cues, [_s(cues, 0, 7, participants=_p("A", "B"))])
    assert [(x["speaker_id"], x["cue_count"]) for x in d["absorbed_speakers"]] == [
        ("C", 2),
        ("D", 1),
    ]


def test_the_cue_count_distinguishes_a_clip_from_a_one_cue_blip() -> None:
    """Both are reported — suppressing the short one would be a judgement — but
    the count is what lets the caller tell a played-in excerpt from an ASR
    mislabel on a single cue."""
    cues = _voiced(10, ["A", "B", "X", "A", "C", "C", "C", "C", "A", "B"])
    d = _run_voiced(cues, [_s(cues, 0, 9, participants=_p("A", "B"))])
    counts = {x["speaker_id"]: x["cue_count"] for x in d["absorbed_speakers"]}
    assert counts == {"X": 1, "C": 4}


def test_the_item_is_never_split_on_this_signal() -> None:
    """Where a clip begins and whether it deserves its own item is a judgement.
    Splitting here would also break the partition just guaranteed."""
    cues = _voiced(10, ["A", "A", "B", "A", "C", "C", "C", "C", "A", "B"])
    d = _run_voiced(cues, [_s(cues, 0, 9, participants=_p("A", "B"))])
    assert d["items_out"] == 1
    assert d["coverage"] == 1.0
    assert _span(d["items"][0]) == (0, 9)


def test_the_speaker_fields_are_declared_not_assumed() -> None:
    """Same genericity as the rest of the node: a different producer's field
    names work by configuration alone."""
    cues = _cues(6)
    for i, v in enumerate(["a", "a", "z", "a", "b", "b"]):
        cues[i]["voice"] = v
    d = _run_voiced(
        cues,
        [_s(cues, 0, 5, cast=[{"who": "a"}, {"who": "b"}])],
        speakerField="voice",
        participantsPath="cast",
        participantSpeakerField="who",
    )
    assert [(x["speaker_id"], x["cue_count"]) for x in d["absorbed_speakers"]] == [("z", 1)]


# ---------------------------------------------------------------------------
# 1.1.0 — `segmentItems`: the write-ready timeline projection
# ---------------------------------------------------------------------------
#
# These pin the three things that can break silently. The lane is written by a
# separate node from a payload key, so a wrong shape here does not raise: it
# produces an empty or mis-timed lane and the run still reports success.


def test_without_the_config_the_output_is_unchanged() -> None:
    """Absent `segmentItems`, 1.1.0 must be indistinguishable from 1.0.0.

    This is what makes the version a MINOR rather than a MAJOR, so it is pinned
    rather than assumed.
    """
    d = _run([_seg(0, 9), _seg(10, 19)])
    assert "segment_items" not in d
    assert "segment_item_count" not in d


def test_the_range_is_seconds_in_otio_pairs_not_the_cue_representation() -> None:
    """``{value, rate}`` in SECONDS, parsed through the node's own converter.

    Snapping writes the cue's OWN representation back into the item — a timecode
    string on a WebVTT-shaped cue list. A float cast over that yields nothing and
    the lane comes out empty, with no error anywhere: the consuming node is handed
    a list it considers legitimately empty.
    """
    d = _run([_seg(0, 9)], segmentItems={"onlyWhen": {"path": "kind", "equals": ["interview"]}})
    rows = d["segment_items"]
    assert len(rows) == 1
    tr = rows[0]["timeRange"]
    # cue 0 starts at 0s; cue 9 ends at 99s (10s step, end = start + step - 1)
    assert tr["start_time"] == {"value": 0.0, "rate": 1}
    assert tr["duration"] == {"value": 99.0, "rate": 1}
    assert d["segment_item_count"] == 1


def test_only_matching_items_are_projected() -> None:
    """The partition covers the whole programme; a lane must carry one kind only.

    Without the filter every studio link, monologue and inserted hole becomes a
    marker, which is worse than no lane: the bar would claim structure that the
    extraction never asserted.
    """
    d = _run(
        [_seg(0, 4), _seg(5, 9, kind="studio_link"), _seg(10, 19)],
        segmentItems={"onlyWhen": {"path": "kind", "equals": ["interview"]}},
    )
    assert d["segment_item_count"] == 2
    starts = [r["timeRange"]["start_time"]["value"] for r in d["segment_items"]]
    assert starts == [0.0, 100.0]


def test_no_match_is_an_empty_list_not_a_failure() -> None:
    """An asset with no interviews is a legitimate outcome.

    The node must hand back ``[]`` and let the writing step's ``skipIfEmpty``
    record the no-op. Raising here would fail a run whose only fact is that this
    programme has no interviews in it.
    """
    d = _run(
        [_seg(0, 9, kind="studio_link")],
        segmentItems={"onlyWhen": {"path": "kind", "equals": ["interview"]}},
    )
    assert d["segment_items"] == []
    assert d["segment_item_count"] == 0


def test_the_label_and_extra_payload_fields_ride_along() -> None:
    """`labelPath` becomes the marker text; `payloadPaths` carries the rest.

    Empty values are dropped rather than written: a marker labelled "" is a
    marker a user cannot identify, and an empty string would pass a required
    check that a missing key correctly fails.
    """
    d = _run(
        [
            _seg(0, 9, boundary_reason="Interview with A on B", note="x"),
            _seg(10, 19, boundary_reason="", note=""),
        ],
        segmentItems={
            "labelPath": "boundary_reason",
            "payloadPaths": {"notes": "note"},
        },
    )
    first, second = d["segment_items"]
    assert first["payload"] == {"label": "Interview with A on B", "notes": "x"}
    assert second["payload"] == {}


def test_the_projection_uses_the_snapped_boundaries() -> None:
    """The lane and the entity must agree on where the interview begins.

    The interview entity's mint key is built on the SNAPPED start
    (`{assetId}:{start_time}`), so a projection that used the model's raw claim
    would place the marker somewhere the entity does not think it is. Here the
    claim is deliberately off-cue and the row must carry the snapped value.
    """
    off_cue = dict(_seg(1, 9))
    off_cue["start_time"] = "00:00:12.500"  # between cue 1 (10s) and cue 2 (20s)
    d = _run([_seg(0, 0), off_cue], segmentItems={"labelPath": "kind"})
    starts = [r["timeRange"]["start_time"]["value"] for r in d["segment_items"]]
    assert 12.5 not in starts
    assert 10.0 in starts


# ---------------------------------------------------------------------------
# 1.2.0 — payloadPath (whole-object payload) and skipInserted (sparse timelines)
# ---------------------------------------------------------------------------


def test_payload_path_copies_the_metadata_object_whole_dropping_empties() -> None:
    d = _run(
        [
            _seg(
                0, 9, metadata={"headline": "Budget", "storyType": "report", "people": [], "x": ""}
            ),
            _seg(10, 19, metadata={"headline": "Weather"}),
        ],
        segmentItems={"payloadPath": "metadata", "labelPath": "metadata.headline"},
    )
    assert [r["payload"] for r in d["segment_items"]] == [
        {"headline": "Budget", "storyType": "report", "label": "Budget"},
        {"headline": "Weather", "label": "Weather"},
    ]


def test_skip_inserted_leaves_the_fillers_out_of_a_sparse_timeline() -> None:
    d = _run(
        [_seg(0, 4, metadata={"headline": "a"}), _seg(10, 12, metadata={"headline": "b"})],
        segmentItems={"payloadPath": "metadata", "skipInserted": True},
    )
    assert d["gaps_filled"] == 2  # the partition itself is still repaired and reported
    assert [r["payload"]["headline"] for r in d["segment_items"]] == ["a", "b"]


def test_fillers_are_rows_by_default() -> None:
    d = _run([_seg(0, 4), _seg(10, 19)], segmentItems={})
    assert d["segment_item_count"] == 3


# --- 1.3.0: allowEmpty ------------------------------------------------------


def test_an_empty_list_fails_without_allow_empty() -> None:
    with pytest.raises(ValueError, match="no list at sourcePath"):
        _run([])


def test_allow_empty_turns_an_empty_list_into_an_empty_partition() -> None:
    """A cooking demo has no songs; the run must finish with nothing written."""
    d = _run([], allowEmpty=True, segmentItems={})
    assert d["items"] == []
    assert d["segments"] == []
    assert d["segment_items"] == []
    assert d["segment_item_count"] == 0
    assert d["items_in"] == 0 and d["items_out"] == 0
    assert d["gaps"] == [] and d["gaps_filled"] == 0
    assert d["cue_count"] == len(CUES)


def test_allow_empty_also_covers_an_absent_list() -> None:
    d = handler.__wrapped__(
        _ctx({"allowEmpty": True}), NodeInput(data={"analysis": {"other": []}})
    ).data
    assert d["items"] == []
    assert "segment_items" not in d


def test_allow_empty_still_refuses_a_value_that_is_not_a_list() -> None:
    with pytest.raises(ValueError, match="no list at sourcePath"):
        handler.__wrapped__(
            _ctx({"allowEmpty": True}),
            NodeInput(data={"analysis": {"segments": "nope"}}),
        )


def test_allow_empty_leaves_a_real_partition_unchanged() -> None:
    assert _run([_seg(0, 9), _seg(10, 19)], allowEmpty=True) == _run([_seg(0, 9), _seg(10, 19)])


# --- 1.4.0: allowNoCues -----------------------------------------------------


def test_an_empty_cue_list_fails_without_allow_no_cues() -> None:
    with pytest.raises(ValueError, match="no usable rows"):
        _run([_seg(0, 9)], cues="[]")


def test_allow_no_cues_passes_the_items_through_in_order_unsnapped() -> None:
    """A b-roll clip has no speech: the set the model names must still come through."""
    late = {"start_time": "00:01:00.500", "end_time": "00:01:30.000", "kind": "b"}
    early = {"start_time": "00:00:02.250", "end_time": "00:00:40.000", "kind": "a"}
    d = _run([late, early], cues="[]", allowNoCues=True, segmentItems={})
    assert [i["kind"] for i in d["items"]] == ["a", "b"]
    assert d["items"][0]["start_time"] == "00:00:02.250"
    assert d["boundaries_snapped"] == 0 and d["gaps_filled"] == 0 and d["gaps"] == []
    assert d["cue_count"] == 0
    assert d["segments"] == d["items"]
    assert [r["timeRange"]["start_time"]["value"] for r in d["segment_items"]] == [2.25, 60.5]
    assert d["segment_items"][0]["timeRange"]["duration"]["value"] == pytest.approx(37.75)


def test_allow_no_cues_with_allow_empty_and_no_items_is_an_empty_partition() -> None:
    d = _run([], cues="[]", allowNoCues=True, allowEmpty=True, segmentItems={})
    assert d["items"] == [] and d["segment_items"] == [] and d["cue_count"] == 0


def test_allow_no_cues_still_refuses_unreadable_cue_rows() -> None:
    with pytest.raises(ValueError, match="no usable rows"):
        _run([_seg(0, 9)], cues=json.dumps([{"nope": 1}]), allowNoCues=True)


def test_allow_no_cues_leaves_a_real_transcript_unchanged() -> None:
    segs = [_seg(0, 9), _seg(12, 19)]
    assert _run(segs, allowNoCues=True) == _run(segs)
