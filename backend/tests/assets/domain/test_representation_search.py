"""Search members and facet fields from representation technical shapes."""

from domain.representation_search import (
    active_representations,
    facet_fields,
    representation_member,
    representation_members,
)


def _rendition(rep_id, *, state="growing", playing=False, status="active", technical=None):
    return {
        "representation_id": rep_id,
        "purposes": ["proxy/viewing", "source/original"],
        "status": status,
        "technical": technical or {},
        "source_rendition": {"external_id": rep_id, "state": state, "playing": playing},
    }


_TAMS_MUXED = {
    "format": "mpegts",
    "container": "video/mp2t",
    "general": {
        "avg_bit_rate": 5_000_000,
        "max_bit_rate": 6_000_000,
        "segment_duration_seconds": 6.0,
        "duration_seconds": 3600.0,
    },
    "video": {
        "codec": "video/h264",
        "width": 1920,
        "height": 1080,
        "frame_rate": 29.97002997,
        "provider_facts": {"tams": {"flow_id": "f-1"}},
    },
    "audio": [{"codec": "audio/aac", "channels": 2, "language": "en"}],
}

#: VoD MP4: stereo plus 5.1 (the 5.1 declares a dialogue centre) plus subtitles.
_VOD_MP4 = {
    "format": "mp4",
    "general": {"duration_seconds": 120.5, "overall_bit_rate": 8_000_000, "file_size_bytes": 99},
    "video": {"codec": "video/h264", "width": 3840, "height": 2160, "frame_rate": 25.0},
    "audio": [
        {"codec": "audio/aac", "channels": 2, "language": "fr", "channel_layout": "L R"},
        {
            "codec": "audio/ac3",
            "channels": 6,
            "language": "en",
            "channels_detail": [
                {"index": 0, "position": "L", "content_source": "declared"},
                {
                    "index": 2,
                    "position": "C",
                    "content": "dialogue",
                    "content_source": "declared",
                },
            ],
        },
    ],
    "text": [{"codec": "text/vtt", "language": "fr"}],
}


class TestTheMember:
    def test_video_is_one_flat_object_and_audio_text_are_lists(self):
        member = representation_member(
            {"representation_id": "rep-1", "purposes": ["source/original"], "technical": _VOD_MP4}
        )
        assert member["video"] == {
            "codec": "video/h264",
            "width": 3840,
            "height": 2160,
            "frame_rate": 25.0,
        }
        assert [a["channels"] for a in member["audio"]] == [2, 6]
        assert member["audio"][0]["channel_layout"] == "L R"
        assert member["audio"][0]["dialogue"] is False
        assert member["audio"][1]["dialogue"] is True
        assert member["audio"][1]["channel_positions"] == ["L", "C"]
        assert member["audio"][1]["channel_contents"] == ["dialogue"]
        assert member["text"] == [{"codec": "text/vtt", "language": "fr"}]
        assert member["format"] == "mp4"
        assert member["duration_seconds"] == 120.5
        # `overall_bit_rate` stands in for a missing `avg_bit_rate`.
        assert member["avg_bit_rate"] == 8_000_000
        assert member["rendition"] is False

    def test_the_card_keys_are_kept_flat_first_then_from_the_shape(self):
        member = representation_member(
            {
                "representation_id": "rep-1",
                "purposes": ["source/original"],
                "size_bytes": 1234,
                "technical": _VOD_MP4,
            }
        )
        assert member["size_bytes"] == 1234
        assert member["technical"] == {
            "width": 3840,
            "height": 2160,
            "duration_seconds": 120.5,
            "file_size_bytes": 99,
        }
        flat = representation_member(
            {
                "representation_id": "rep-2",
                "purposes": ["proxy/viewing"],
                "technical": {"width": 640, "height": 360, "duration_seconds": 10.0},
            }
        )
        assert flat["technical"] == {"width": 640, "height": 360, "duration_seconds": 10.0}

    def test_provider_facts_are_never_copied(self):
        member = representation_member(_rendition("rep-rend-a", technical=_TAMS_MUXED))
        assert "provider_facts" not in str(member)

    def test_a_growing_rendition_has_no_duration(self):
        growing = representation_member(_rendition("rep-rend-a", technical=_TAMS_MUXED))
        assert "duration_seconds" not in growing
        assert "duration_seconds" not in growing["technical"]
        assert growing["rendition"] is True
        assert growing["rendition_state"] == "growing"
        assert growing["segment_duration_seconds"] == 6.0
        stopped = representation_member(
            _rendition("rep-rend-a", state="stopped", playing=True, technical=_TAMS_MUXED)
        )
        assert stopped["duration_seconds"] == 3600.0
        assert stopped["playing"] is True

    def test_no_technical_shape_gives_ids_and_purposes(self):
        member = representation_member(
            {"representation_id": "rep-3", "purposes": ["still/thumbnail"]}
        )
        assert member == {
            "representation_id": "rep-3",
            "purposes": ["still/thumbnail"],
            "rendition": False,
            "playing": False,
        }

    def test_an_older_video_list_reads_its_first_as_the_picture(self):
        member = representation_member(
            {"representation_id": "rep-4", "technical": {"video": [{"width": 10, "height": 20}]}}
        )
        assert member["video"] == {"width": 10, "height": 20}

    def test_mxf_one_video_four_mono_audio(self):
        technical = {
            "format": "mxf",
            "video": {"codec": "video/jpeg2000", "width": 1920, "height": 1080},
            "audio": [
                {"channels": 1, "component_id": f"comp-0000000{i}", "stream_order": i}
                for i in range(1, 5)
            ],
        }
        member = representation_member({"representation_id": "rep-5", "technical": technical})
        assert [a["component_id"] for a in member["audio"]] == [
            f"comp-0000000{i}" for i in range(1, 5)
        ]


class TestRemovedRenditions:
    def test_removed_renditions_are_dropped_and_other_reps_kept(self):
        reps = [
            _rendition("rep-rend-a"),
            _rendition("rep-rend-b", status="removed"),
            {"representation_id": "rep-x", "status": "removed"},
        ]
        ids = [r["representation_id"] for r in active_representations(reps)]
        assert ids == ["rep-rend-a", "rep-x"]
        assert len(representation_members(active_representations(reps))) == 2


class TestFacetFields:
    def test_split_tams_source_with_two_audio_languages(self):
        video = _rendition(
            "rep-rend-v",
            playing=True,
            technical={
                "format": "mpegts",
                "general": {"max_bit_rate": 4_000_000},
                "video": {"codec": "video/h264", "width": 1280, "height": 720, "frame_rate": 50},
            },
        )
        audio = _rendition(
            "rep-rend-a",
            technical={
                "format": "mpegts",
                "general": {"avg_bit_rate": 128_000},
                "audio": [
                    {"codec": "audio/aac", "channels": 2, "language": "en"},
                    {"codec": "audio/aac", "channels": 2, "language": "fr"},
                ],
            },
        )
        fields = facet_fields([video, audio])
        assert fields == {
            "rendition_formats": ["mpegts"],
            "rendition_codecs": ["audio/aac", "video/h264"],
            "rendition_resolutions": ["1280x720"],
            "rendition_frame_rates": ["50"],
            "rendition_channels": [2],
            "rendition_bit_rates": [128_000, 4_000_000],
            "rendition_count": 2,
            "audio_dialogue": None,
        }

    def test_frame_rate_has_three_decimals(self):
        fields = facet_fields([_rendition("rep-rend-a", technical=_TAMS_MUXED)])
        assert fields["rendition_frame_rates"] == ["29.97"]
        assert fields["rendition_bit_rates"] == [5_000_000]

    def test_files_do_not_fill_the_rendition_facets_but_do_declare_dialogue(self):
        fields = facet_fields([{"representation_id": "rep-1", "technical": _VOD_MP4}])
        assert fields["rendition_count"] == 0
        assert fields["rendition_codecs"] == []
        assert fields["audio_dialogue"] is True


def test_a_files_original_audio_channels_feed_the_channels_facet():
    """Files and live sources get the same channels filter (seen on a test deployment: a 5.1 MP4 was
    not found by Rendition channels 6). A proxy's downmix does not count."""
    original = {
        "representation_id": "rep-1",
        "purposes": ["source/original"],
        "technical": {
            "audio": [
                {"codec": "audio/aac", "channels": 2, "language": "en"},
                {"codec": "audio/aac", "channels": 6, "language": "fr"},
            ]
        },
    }
    proxy = {
        "representation_id": "rep-2",
        "purposes": ["proxy/audio"],
        "technical": {"audio": [{"codec": "audio/mpeg", "channels": 1}]},
    }
    fields = facet_fields([_as_dynamodb(original), proxy])
    assert fields["rendition_channels"] == [2, 6]
    assert fields["rendition_count"] == 0
    assert fields["rendition_codecs"] == []


def _as_dynamodb(value):
    """What the indexer reads from the table: every number a ``Decimal``."""
    from decimal import Decimal

    if isinstance(value, dict):
        return {k: _as_dynamodb(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_as_dynamodb(v) for v in value]
    if isinstance(value, int | float) and not isinstance(value, bool):
        return Decimal(str(value))
    return value


def test_numbers_read_from_dynamodb_reach_the_facets_and_members():
    """Seen on a test deployment: resolution, frame rate, channels and bit rate facets were empty."""
    rep = _as_dynamodb(_rendition("r-1", playing=True, technical=_TAMS_MUXED))
    facets = facet_fields([rep])
    assert facets["rendition_resolutions"] == ["1920x1080"]
    assert facets["rendition_frame_rates"]
    assert facets["rendition_channels"] == [2]
    assert facets["rendition_bit_rates"] == [5_000_000]
    member = representation_member(rep)
    assert member["video"]["width"] == 1920 and member["video"]["height"] == 1080
    assert member["audio"][0]["channels"] == 2
