"""``read_range``: live and ranged windows over muxed and split sources."""

from __future__ import annotations

from datetime import timedelta

import read_range as read_module
from handler import answer

from tests._store import (
    AUDIO,
    MUX,
    NOW,
    SOURCE,
    VIDEO,
    muxed_store,
    ns,
    presigned,
    segment,
    split_store,
)


def _read(worker, window, **extra):
    return answer(worker, {"action": "read_range", "sourceRef": SOURCE, "window": window, **extra})


def test_live_muxed_is_the_newest_segments_ending_at_the_store_edge(make_worker):
    result = _read(make_worker(muxed_store(count=10)), {"kind": "live", "maxSegments": 3})

    assert result["ok"] is True
    body = result["result"]
    assert body["window"] == "live"
    assert body["sourceState"] == "growing"
    assert body["edge"] == str(ns(10))
    assert body["frame"] == {"start": str(ns(7)), "end": str(ns(10))}
    assert body["warnings"] == []
    (track,) = body["tracks"]
    segments = track.pop("segments")
    assert track == {
        "trackId": "main",
        "role": "muxed",
        "topologyId": MUX,
        "container": "video/mp2t",
        "codecs": "avc1.640028,mp4a.40.2",
        "width": 1920,
        "height": 1080,
        "frameRate": 25.0,
        "bandwidth": 6_000_000,
        "segmentDuration": 6.0,
    }
    assert [s["start"] for s in segments] == [str(ns(i)) for i in (7, 8, 9)]
    assert segments[0] == {
        "id": "aaaaaaaa-00007",
        "start": str(ns(7)),
        "end": str(ns(8)),
        "offset": "0:0",
        "url": presigned("aaaaaaaa-00007"),
        "initUrl": None,
        "expiresAt": "2026-10-23T12:55:00Z",
    }


def test_live_answers_what_there_is_when_the_store_holds_fewer(make_worker):
    body = _read(make_worker(muxed_store(count=2)), {"kind": "live", "maxSegments": 900})["result"]

    assert [s["id"] for s in body["tracks"][0]["segments"]] == ["aaaaaaaa-00000", "aaaaaaaa-00001"]


def test_live_defaults_and_caps_the_segment_count(make_worker, monkeypatch):
    monkeypatch.setattr(read_module, "MAX_SEGMENTS_PER_TRACK", 4)
    body = _read(make_worker(muxed_store(count=10)), {"kind": "live"})["result"]

    assert len(body["tracks"][0]["segments"]) == 4


def test_range_answers_the_segments_covering_start_to_end(make_worker):
    # [ns(2) + 1s, ns(5)) overlaps segments 2, 3 and 4; segment 5 starts at the end.
    window = {"kind": "range", "start": str(ns(2) + 1_000_000_000), "end": str(ns(5))}

    body = _read(make_worker(muxed_store(count=10)), window)["result"]

    assert body["window"] == "range"
    assert [s["id"] for s in body["tracks"][0]["segments"]] == [
        "aaaaaaaa-00002",
        "aaaaaaaa-00003",
        "aaaaaaaa-00004",
    ]
    assert body["frame"] == {"start": str(ns(2)), "end": str(ns(5))}
    assert body["edge"] == str(ns(10))


def test_a_long_range_is_truncated_from_its_start_with_a_warning(make_worker, monkeypatch):
    monkeypatch.setattr(read_module, "MAX_SEGMENTS_PER_TRACK", 4)
    window = {"kind": "range", "start": str(ns(0)), "end": str(ns(10))}

    body = _read(make_worker(muxed_store(count=10)), window)["result"]

    assert body["warnings"] == ["RANGE_TRUNCATED"]
    assert body["frame"] == {"start": str(ns(0)), "end": str(ns(4))}


def test_a_finished_source_reads_as_complete(make_worker):
    store = muxed_store(count=3, updated=NOW - timedelta(days=3))

    body = _read(make_worker(store), {"kind": "range", "start": str(ns(0)), "end": str(ns(3))})

    assert body["result"]["sourceState"] == "complete"


def test_split_live_reads_video_and_audio_over_the_same_frame(make_worker):
    body = _read(make_worker(split_store(video=10, audio=10)), {"kind": "live", "maxSegments": 4})[
        "result"
    ]

    video, audio = body["tracks"]
    assert (video["trackId"], video["role"], video["topologyId"]) == ("video", "video", VIDEO)
    assert (audio["trackId"], audio["role"], audio["topologyId"]) == ("audio", "audio", AUDIO)
    assert video["codecs"] == "avc1.640028"
    assert (video["width"], video["height"], video["frameRate"]) == (1920, 1080, 25.0)
    assert video["bandwidth"] == 5_000_000
    assert audio["codecs"] == "mp4a.40.2"
    assert (audio["width"], audio["height"], audio["frameRate"]) == (None, None, None)
    assert audio["bandwidth"] == 128_000
    assert audio["container"] == "audio/aac"
    assert [s["start"] for s in video["segments"]] == [s["start"] for s in audio["segments"]]
    assert body["frame"] == {"start": str(ns(6)), "end": str(ns(10))}
    assert body["warnings"] == []


def test_a_short_audio_track_is_a_warning_not_a_refusal(make_worker):
    body = _read(make_worker(split_store(video=10, audio=6)), {"kind": "live", "maxSegments": 4})[
        "result"
    ]

    assert body["warnings"] == ["TRACK_PARTIAL:audio"]
    assert body["tracks"][1]["segments"] == []


def test_tracks_selects_the_essences_served(make_worker):
    body = _read(make_worker(split_store()), {"kind": "live", "maxSegments": 2}, tracks=["audio"])[
        "result"
    ]

    assert [t["trackId"] for t in body["tracks"]] == ["audio"]
    assert body["edge"] == str(ns(10))

    muxed = _read(make_worker(muxed_store()), {"kind": "live"}, tracks=["audio"])["result"]
    assert [t["trackId"] for t in muxed["tracks"]] == ["main"]  # one track carries both


def test_a_change_of_offset_between_adjacent_segments_is_carried_through(make_worker):
    store = muxed_store(count=0)
    for i in range(3):
        store.put_segment(segment(MUX, i, offset="0:0"))
    for i in range(3, 6):
        store.put_segment(segment(MUX, i, offset="-3600:0"))  # the encoder restarted

    body = _read(make_worker(store), {"kind": "live", "maxSegments": 6})["result"]

    assert [s["offset"] for s in body["tracks"][0]["segments"]] == ["0:0"] * 3 + ["-3600:0"] * 3


def test_a_repeated_reference_is_served_once(make_worker):
    store = muxed_store(count=3)
    store.put_segment(segment(MUX, 2))  # a page boundary repeated it

    body = _read(make_worker(store), {"kind": "live", "maxSegments": 10})["result"]

    assert [s["id"] for s in body["tracks"][0]["segments"]] == [
        "aaaaaaaa-00000",
        "aaaaaaaa-00001",
        "aaaaaaaa-00002",
    ]


def test_segment_urls_are_never_logged(make_worker, capsys):
    result = _read(make_worker(muxed_store(count=5)), {"kind": "live", "maxSegments": 5})

    assert result["ok"] is True
    logged = capsys.readouterr()
    assert "X-Amz-Signature" not in logged.out + logged.err
    assert "store-bucket" not in logged.out + logged.err
