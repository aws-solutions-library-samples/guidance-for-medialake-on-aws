"""root.matchWindow (1.6.0): a re-run that placed the interview differently reuses it.

The routed lower-third partitions the transcript with a model, so two runs over one
asset rarely agree on an interview's exact window. Without the option every new start
time minted a second interview, and every windowed asset link was added beside the old
one instead of moving: six runs over one interview could leave two Interview entities
and 8 asset has-participant links for 2 people.
"""

from __future__ import annotations

from typing import Any

import pytest
from node_middleware import NodeInput
from test_handler import (  # noqa: F401
    _LOOKUP,
    FakeHttp,
    _config,
    _ctx,
    _segment,
    _service_url,
    handler,
)

# `_service_url` is test_handler's autouse fixture; importing it applies it here too.

_WINDOW = {
    "relationshipType": "contains-interview",
    "startPath": "start_time",
    "endPath": "end_time",
    "minOverlap": 0.5,
}

#: The routed pipeline's shape: contains-interview and the asset -> person edges both
#: carry the item's window; root -> person does not.
_EDGES = [
    {
        "relationshipType": "contains-interview",
        "from": {"asset": True},
        "to": {"root": True},
        "metadataPaths": {"startTime": "start_time", "endTime": "end_time"},
    },
    {
        "relationshipType": "has-participant",
        "each": "participants",
        "to": {"lookupKey": "persona", "namePath": "name"},
        "metadata": {"evidenceModality": "voice"},
    },
    {
        "relationshipType": "has-participant",
        "from": {"asset": True},
        "each": "participants",
        "to": {"lookupKey": "persona", "namePath": "name"},
        "metadataPaths": {"speakerId": "speaker_id"},
        "itemMetadataPaths": {"startTime": "start_time", "endTime": "end_time"},
    },
]

#: Run 1's interview: 00:05:30.000-00:07:00.000. The item below (run 2) is
#: 00:05:33.682-00:07:07.543, an overlap of 0.885.
_OLD = ("00:05:30.000", "00:07:00.000")


def _root_config(**root_extra: Any) -> dict[str, Any]:
    config = _config(lookupPath="lookup", edges=_EDGES)
    config["root"] = {**config["root"], **root_extra}
    return config


def _row(rid: str, rel: str, target: str, window: tuple[str, str], **meta: Any) -> dict[str, Any]:
    return {
        "relationshipId": rid,
        "relationshipType": rel,
        "sourceId": "asset-1",
        "targetId": target,
        "targetType": "interview" if target.startswith("iv") else "person",
        "metadata": {"startTime": window[0], "endTime": window[1], **meta},
    }


def _segment_two_people() -> dict[str, Any]:
    return _segment(
        participants=[
            {"name": "Marianne Delcua", "speaker_id": "SPEAKER_07"},
            {"name": "Grant Ellis", "speaker_id": "SPEAKER_02"},
        ],
        topics=[],
        mentioned_people=[],
        locations=[],
    )


def _earlier_run(**extra_links: list[dict[str, Any]]) -> FakeHttp:
    """The asset after run 1: one interview, its window on every windowed asset link."""
    links = {
        "iv-1": [_row("rel-c1", "contains-interview", "iv-1", _OLD)],
        "p-1": [
            _row("rel-p1", "has-participant", "p-1", _OLD, speakerId="SPEAKER_07"),
            # Another interview of the same programme: not this item's, must stay.
            _row("rel-p1-other", "has-participant", "p-1", ("00:20:00.000", "00:25:00.000")),
        ],
        "p-2": [_row("rel-p2", "has-participant", "p-2", _OLD, speakerId="SPEAKER_02")],
    }
    for key, rows in extra_links.items():
        links.setdefault(key, []).extend(rows)
    return FakeHttp(
        entities=[
            {
                "entityId": "iv-1",
                "entityTypeId": "interview",
                "name": "Run one's title",
                "externalIds": {"medialake:interview": "asset-1:00:05:30.000"},
                "coreVersion": 3,
            }
        ],
        links=links,
        cardinality={"contains-interview": "one_to_many"},
    )


def _run(http: FakeHttp, config: dict[str, Any], segment: dict[str, Any] | None = None):
    data = {"items": [segment or _segment_two_people()], "chunk_index": 0, "lookup": _LOOKUP}
    return handler.__wrapped__(_ctx(http, config), NodeInput(data=data)).data


def _windows(http: FakeHttp, rel: str) -> list[tuple[str, str, str]]:
    return sorted(
        (
            e["body"]["targetEntityId"],
            e["body"]["metadata"]["startTime"],
            e["body"]["metadata"]["endTime"],
        )
        for e in http.edges
        if e["body"]["relationshipType"] == rel and "/assets/" in e["url"]
    )


class TestAMovedInterviewIsReused:
    def test_no_second_interview_and_the_run_s_title(self) -> None:
        http = _earlier_run()
        out = _run(http, _root_config(matchWindow=_WINDOW))
        assert http.creates == []
        assert out["entity_id"] == "iv-1" and out["created"] is False
        assert out["root_match"] == "window"
        assert out["root_window_overlap"] == pytest.approx(0.885, abs=0.001)
        assert http.renames == [
            {
                "entityId": "iv-1",
                "name": "Calloway candidacy crisis and polling",
                "expectedVersion": 3,
            }
        ]
        assert out["root_renamed"] is True
        assert out["name"] == "Calloway candidacy crisis and polling"

    def test_the_windowed_asset_links_move_and_no_other_link_does(self) -> None:
        http = _earlier_run()
        out = _run(http, _root_config(matchWindow=_WINDOW))
        assert sorted(d.rsplit("/", 1)[-1] for d in http.deletes) == ["rel-c1", "rel-p1", "rel-p2"]
        new = ("00:05:33.682", "00:07:07.543")
        assert _windows(http, "contains-interview") == [("iv-1", *new)]
        assert _windows(http, "has-participant") == [("p-1", *new), ("p-2", *new)]
        assert out["edges_moved"] == 3
        assert {r["relationshipId"] for r in http.links["p-1"]} >= {"rel-p1-other"}

    def test_the_rename_goes_first_then_removals_then_links(self) -> None:
        http = _earlier_run()
        _run(http, _root_config(matchWindow=_WINDOW))
        kinds = [op["type"] for op in http.batches[-1]["operations"]]
        assert kinds[0] == "updateCore"
        last_removal = max(i for i, k in enumerate(kinds) if k == "removeRelationship")
        first_link = min(i for i, k in enumerate(kinds) if k.startswith("add"))
        assert last_removal < first_link

    def test_a_second_run_on_the_same_window_writes_nothing(self) -> None:
        http = _earlier_run()
        _run(http, _root_config(matchWindow=_WINDOW))
        # Run 3 sees run 2's links (the fake keeps what was posted only in `edges`).
        http2 = FakeHttp(
            entities=[{**http.entities[0], "name": "Calloway candidacy crisis and polling"}],
            links={
                "iv-1": [
                    _row("rel-c2", "contains-interview", "iv-1", ("00:05:33.682", "00:07:07.543"))
                ],
                "p-1": [
                    _row(
                        "rel-q1",
                        "has-participant",
                        "p-1",
                        ("00:05:33.682", "00:07:07.543"),
                        speakerId="SPEAKER_07",
                    )
                ],
                "p-2": [
                    _row(
                        "rel-q2",
                        "has-participant",
                        "p-2",
                        ("00:05:33.682", "00:07:07.543"),
                        speakerId="SPEAKER_02",
                    )
                ],
            },
            cardinality={"contains-interview": "one_to_many"},
        )
        out = _run(http2, _root_config(matchWindow=_WINDOW))
        assert http2.creates == [] and http2.renames == [] and http2.deletes == []
        assert out["root_match"] == "window" and out["edges_moved"] == 0
        assert out["root_renamed"] is False


class TestWhatIsNotAMatch:
    def test_too_little_overlap_creates_a_new_interview(self) -> None:
        http = _earlier_run()
        segment = _segment_two_people()
        # 00:06:30-00:08:00 against 00:05:30-00:07:00: 30 s of 150 s, 0.2.
        segment.update(start_time="00:06:30.000", end_time="00:08:00.000")
        out = _run(http, _root_config(matchWindow=_WINDOW), segment)
        assert out["root_match"] == "created" and len(http.creates) == 1
        assert http.renames == [] and out["edges_moved"] == 0
        assert http.deletes == []

    def test_the_best_overlap_wins_among_two_earlier_interviews(self) -> None:
        http = _earlier_run(
            **{
                "iv-2": [
                    _row("rel-c9", "contains-interview", "iv-2", ("00:05:34.000", "00:07:07.000"))
                ]
            }
        )
        http.entities.append(
            {"entityId": "iv-2", "entityTypeId": "interview", "name": "Closer", "externalIds": {}}
        )
        out = _run(http, _root_config(matchWindow=_WINDOW))
        assert out["entity_id"] == "iv-2"

    def test_an_item_without_a_window_is_created_as_before(self) -> None:
        http = _earlier_run()
        segment = _segment_two_people()
        segment["end_time"] = None
        config = _root_config(matchWindow=_WINDOW)
        config["root"]["metadataPaths"] = {"description": "boundary_reason"}
        config["edges"] = [_EDGES[1]]
        out = _run(http, config, segment)
        assert out["root_match"] == "created" and len(http.creates) == 1


class TestAnExactMatchStillMovesItsWindow:
    def test_same_start_new_end_moves_the_links_and_keeps_the_title_when_unchanged(self) -> None:
        http = _earlier_run()
        http.entities[0]["name"] = "Calloway candidacy crisis and polling"
        http.entities[0]["externalIds"] = {"medialake:interview": "asset-1:00:05:30.000"}
        segment = _segment_two_people()
        segment["start_time"] = "00:05:30.000"
        out = _run(http, _root_config(matchWindow=_WINDOW), segment)
        assert out["root_match"] == "exact"
        assert http.renames == [] and out["root_renamed"] is False
        assert out["edges_moved"] == 3
        assert _windows(http, "contains-interview") == [("iv-1", "00:05:30.000", "00:07:07.543")]


class TestOff:
    def test_without_the_option_a_moved_start_is_a_new_interview_as_in_1_3_2(self) -> None:
        http = _earlier_run()
        out = _run(http, _root_config())
        assert len(http.creates) == 1
        assert "root_match" not in out and "edges_moved" not in out
        assert http.renames == []


class TestValidation:
    @pytest.mark.parametrize(
        "bad",
        [
            "contains-interview",
            {**_WINDOW, "minOverlap": 0.4},
            {**_WINDOW, "minOverlap": 1},
            {**_WINDOW, "minOverlap": True},
            {k: v for k, v in _WINDOW.items() if k != "startPath"},
            {**_WINDOW, "relationshipType": "  "},
        ],
    )
    def test_a_malformed_option_fails_before_any_call(self, bad: Any) -> None:
        http = _earlier_run()
        with pytest.raises(ValueError, match="matchWindow"):
            _run(http, _root_config(matchWindow=bad))
        assert http.gets == [] and http.batches == []

    def test_it_needs_the_asset(self) -> None:
        http = _earlier_run()
        config = _root_config(matchWindow=_WINDOW)
        config["assetId"] = ""
        with pytest.raises(ValueError, match="assetId"):
            _run(http, config)

    def test_the_default_floor_is_one_half(self) -> None:
        http = _earlier_run()
        out = _run(
            http, _root_config(matchWindow={k: v for k, v in _WINDOW.items() if k != "minOverlap"})
        )
        assert out["root_match"] == "window"


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ((0, 10), (0, 10), 1.0),
        ((0, 10), (5, 15), 1 / 3),
        ((0, 10), (10, 20), 0.0),
        ((0, 10), (20, 30), 0.0),
        ((0, 0), (0, 10), 0.0),
    ],
)
def test_overlap(a, b, expected) -> None:
    assert handler.__wrapped__.__globals__["_overlap"](a, b) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("00:05:33.682", 333.682),
        ("05:33", 333.0),
        ("12.5", 12.5),
        (7, 7.0),
        ("x", None),
        ("", None),
        (None, None),
        (True, None),
    ],
)
def test_seconds(text, seconds) -> None:
    assert handler.__wrapped__.__globals__["_seconds"](text) == seconds


def test_a_frame_timed_asset_link_moves_nothing() -> None:
    """Only planned links that carry the item's window move. An on-screen card's link is
    timed by its frame, so it never takes away the person's earlier interview-window link."""
    http = _earlier_run(**{"p-9": [_row("rel-p9", "has-participant", "p-9", _OLD)]})
    config = _root_config(matchWindow=_WINDOW)
    config["edges"] = [
        *_EDGES,
        {
            "relationshipType": "has-participant",
            "from": {"asset": True},
            "each": "on_screen_speakers",
            "to": {"lookupKey": "mentionedPersona", "namePath": "name"},
            "metadataPaths": {"startTime": "time"},
        },
    ]
    segment = _segment_two_people()
    segment["on_screen_speakers"] = [{"name": "Nadine Castellan", "time": "00:06:00.000"}]
    out = _run(http, config, segment)
    assert "rel-p9" in {r["relationshipId"] for r in http.links["p-9"]}
    assert out["edges_moved"] == 3


class TestItemsWithoutARoot:
    """A programme frame (root.onlyWhen) has no root to match, but its timed asset
    mentions moved with the partition too. Found re-running a dev asset: a sign-off's
    mention of a place was written once per window the model chose."""

    _FRAME_EDGE = {
        "relationshipType": "mentions",
        "from": {"asset": True},
        "each": "locations",
        "to": {"lookupKey": "location", "namePath": "name"},
        "itemMetadataPaths": {"startTime": "start_time", "endTime": "end_time"},
    }

    def _config(self) -> dict[str, Any]:
        config = _root_config(
            matchWindow=_WINDOW, onlyWhen={"path": "kind", "equals": ["interview"]}
        )
        config["edges"] = [self._FRAME_EDGE]
        config.pop("onlyWhen", None)  # the preset's node-level gate would skip the frame
        return config

    def _frame(self) -> dict[str, Any]:
        return _segment(
            kind="programme_frame",
            start_time="00:01:04.722",
            end_time="00:01:09.542",
            participants=[],
            locations=[{"name": "Pennsylvania"}],
        )

    def _http(self, *rows: dict[str, Any]) -> FakeHttp:
        return FakeHttp(links={"l-1": list(rows)})

    def _mention(self, rid: str, window: tuple[str, str], actor: str | None = "pipe-1"):
        row = _row(rid, "mentions", "l-1", window)
        if actor is not None:
            row["provenance"] = {"actor": {"id": actor, "kind": "pipeline"}}
        return row

    def test_an_overlapping_earlier_window_of_this_pipeline_moves(self) -> None:
        http = self._http(self._mention("rel-m1", ("00:01:02.821", "00:01:09.542")))
        out = _run(http, self._config(), self._frame())
        assert out["root_skipped"] is True and out["edges_moved"] == 1
        assert [d.rsplit("/", 1)[-1] for d in http.deletes] == ["rel-m1"]
        assert _windows(http, "mentions") == [("l-1", "00:01:04.722", "00:01:09.542")]

    def test_another_producer_s_link_is_not_this_item_s(self) -> None:
        http = self._http(self._mention("rel-m1", ("00:01:02.821", "00:01:09.542"), "pipe-OTHER"))
        out = _run(http, self._config(), self._frame())
        assert out["edges_moved"] == 0 and http.deletes == []

    def test_a_link_without_provenance_counts_as_this_pipeline_s(self) -> None:
        http = self._http(self._mention("rel-m1", ("00:01:02.821", "00:01:09.542"), None))
        assert _run(http, self._config(), self._frame())["edges_moved"] == 1

    def test_a_window_overlapping_by_half_or_less_stays(self) -> None:
        # 00:01:00-00:01:06 against 00:01:04.722-00:01:09.542: 1.278 s of 9.542 s.
        http = self._http(self._mention("rel-m1", ("00:01:00.000", "00:01:06.000")))
        out = _run(http, self._config(), self._frame())
        assert out["edges_moved"] == 0 and http.deletes == []

    def test_the_same_window_is_already_there_and_nothing_moves(self) -> None:
        http = self._http(self._mention("rel-m1", ("00:01:04.722", "00:01:09.542")))
        out = _run(http, self._config(), self._frame())
        assert out["edges_moved"] == 0 and http.deletes == [] and http.edges == []


class TestAShortItemAtTheOldStartDoesNotTakeTheInterview:
    """Found in the dev bulk re-run: this run put a 20 s item at the earlier interview's
    start time and gave the rest of that interview to the next item. The short item
    matched by external id (same start), the long one by window, both renamed the root,
    and one chunk failed on VERSION_CONFLICT."""

    def _short(self) -> dict[str, Any]:
        return {**_segment_two_people(), "start_time": "00:05:30.000", "end_time": "00:05:50.000"}

    def _long(self) -> dict[str, Any]:
        return {**_segment_two_people(), "start_time": "00:05:50.000", "end_time": "00:07:00.000"}

    def test_the_short_item_gets_its_own_interview(self) -> None:
        http = _earlier_run()
        out = _run(http, _root_config(matchWindow=_WINDOW), self._short())
        assert out["root_match"] == "created"
        assert out["entity_id"] != "iv-1"
        (created,) = [c for c in http.creates if c.get("entityTypeId") == "interview"]
        assert created["externalIds"]["medialake:interview"] != "asset-1:00:05:30.000"
        assert not out.get("root_renamed")

    def test_the_long_item_keeps_the_interview(self) -> None:
        out = _run(_earlier_run(), _root_config(matchWindow=_WINDOW), self._long())
        assert (out["root_match"], out["entity_id"]) == ("window", "iv-1")

    def test_a_rerun_of_the_short_item_finds_its_own_interview(self) -> None:
        http = _earlier_run()
        first = _run(http, _root_config(matchWindow=_WINDOW), self._short())
        # The service would now find the created interview by its external id.
        (created,) = [c for c in http.creates if c.get("entityTypeId") == "interview"]
        http.entities.append({**created, "entityId": first["entity_id"], "coreVersion": 1})
        again = _run(http, _root_config(matchWindow=_WINDOW), self._short())
        assert (again["root_match"], again["entity_id"]) == ("exact", first["entity_id"])

    def test_the_same_start_and_most_of_the_window_is_still_exact(self) -> None:
        item = {**_segment_two_people(), "start_time": "00:05:30.000", "end_time": "00:06:55.000"}
        out = _run(_earlier_run(), _root_config(matchWindow=_WINDOW), item)
        assert (out["root_match"], out["entity_id"]) == ("exact", "iv-1")
