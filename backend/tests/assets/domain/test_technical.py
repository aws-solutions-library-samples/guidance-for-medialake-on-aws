"""The technical shape every representation carries."""

from __future__ import annotations

import pytest
from domain.provider_facts import ProviderFactsInvalid
from domain.technical import VIDEO_LIST_MESSAGE, TechnicalInvalid, validate_technical

FLOW_V = "86430d89-0000-4000-8000-000000000001"
FLOW_A = "f5e4ac2e-0000-4000-8000-000000000002"
SOURCE = "482b43f7-0000-4000-8000-000000000003"
COMP = "comp-5d0e1a2b"


def _tams(flow_id: str, **data) -> dict:
    return {"provider": "tams", "schema": "tams.flow/1", "data": {"flow_id": flow_id, **data}}


def _muxed() -> dict:
    """The user's muxed store rendition (worked example 1)."""
    return {
        "format": "mpegts",
        "container": "video/mp2t",
        "general": {
            "avg_bit_rate": 5711200,
            "max_bit_rate": 5929880,
            "segment_duration_seconds": 7,
            "video_track_count": 1,
            "audio_track_count": 1,
            "text_track_count": 0,
        },
        "video": {
            "codec": "video/h264",
            "width": 1920,
            "height": 1080,
            "frame_rate": 29.97,
            "frame_rate_rational": {"numerator": 2997, "denominator": 100},
            "track_id": FLOW_V,
            "stream_order": 1,
            "component_id": COMP,
            "provider_facts": _tams(FLOW_V, source_id=SOURCE, scope="member", depth=1),
        },
        "audio": [
            {
                "codec": "audio/aac",
                "sampling_rate": 48000,
                "channels": 2,
                "track_id": FLOW_A,
                "stream_order": 0,
                "component_id": COMP,
                "provider_facts": _tams(FLOW_A, scope="member"),
            }
        ],
    }


def test_the_muxed_store_rendition_is_valid_and_returned_whole():
    block = _muxed()
    out = validate_technical(block, {COMP})
    assert out["video"]["frame_rate_rational"] == {"numerator": 2997, "denominator": 100}
    assert out["audio"][0]["channels"] == 2
    assert out["video"]["provider_facts"]["schema"] == "tams.flow/1"
    assert out["format"] == "mpegts"


def test_unknown_keys_stay_untouched_at_every_level():
    block = {
        "source_uri": "s3://b/k",
        "analyzed_at": "2026-01-01T00:00:00Z",
        "general": {"format": "MPEG-4", "overall_bit_rate": 1, "x_tool": {"a": 1}},
        "video": {"format": "AVC", "format_profile": "High@L4", "codec_id": "avc1"},
        "audio": [{"format": "AAC", "title": "Main", "x_other": [1, 2]}],
        "text": [{"format": "Timed Text", "codec_id": "tx3g"}],
    }
    assert validate_technical(block) == block


def test_a_video_list_is_refused():
    with pytest.raises(TechnicalInvalid) as exc:
        validate_technical({"video": [{"width": 1920}]})
    assert str(exc.value) == VIDEO_LIST_MESSAGE
    assert exc.value.field == "technical.video"


@pytest.mark.parametrize(
    ("block", "field"),
    (
        ({"video": {"width": 0}}, "technical.video.width"),
        ({"video": {"codec": "H264"}}, "technical.video.codec"),
        ({"audio": [{"sampling_rate": 1_000_000}]}, "technical.audio[0].sampling_rate"),
        ({"audio": [{"language": "english!"}]}, "technical.audio[0].language"),
        (
            {"general": {"segment_duration_seconds": 0}},
            "technical.general.segment_duration_seconds",
        ),
        (
            {"video": {"frame_rate_rational": {"numerator": 0}}},
            "technical.video.frame_rate_rational.numerator",
        ),
        ({"audio": {"codec": "audio/aac"}}, "technical.audio"),
        ({"video": "1080p"}, "technical.video"),
    ),
)
def test_a_bad_entry_is_refused_naming_its_field(block, field):
    with pytest.raises(TechnicalInvalid) as exc:
        validate_technical(block)
    assert exc.value.field == field


def test_at_most_32_audio_entries():
    with pytest.raises(TechnicalInvalid):
        validate_technical({"audio": [{} for _ in range(33)]})


def test_track_ids_are_unique_within_audio():
    with pytest.raises(TechnicalInvalid, match="track_id"):
        validate_technical({"audio": [{"track_id": "1"}, {"track_id": "1"}]})


def test_component_and_stream_order_are_unique_within_text():
    with pytest.raises(TechnicalInvalid, match="stream_order"):
        validate_technical(
            {
                "text": [
                    {"component_id": COMP, "stream_order": 3},
                    {"component_id": COMP, "stream_order": 3},
                ]
            },
            {COMP},
        )


def test_a_component_id_must_name_a_component_of_the_representation():
    with pytest.raises(TechnicalInvalid) as exc:
        validate_technical({"video": {"component_id": "comp-00000000"}}, {COMP})
    assert exc.value.field == "technical.video.component_id"


def test_component_ids_are_read_only_when_an_entry_names_one():
    calls: list[int] = []

    def read() -> list[str]:
        calls.append(1)
        return [COMP]

    validate_technical({"video": {"width": 1920}}, read)
    assert calls == []
    validate_technical({"video": {"component_id": COMP}}, read)
    assert calls == [1]


def test_channels_detail_from_declared_positions():
    block = {
        "audio": [
            {
                "channels": 2,
                "channels_detail": [
                    {"index": 0, "position": "L", "content_source": "declared"},
                    {"index": 1, "position": "R", "content_source": "declared"},
                ],
            }
        ]
    }
    assert validate_technical(block) == block


@pytest.mark.parametrize(
    "detail",
    (
        [{"index": 0, "content_source": "declared"}, {"index": 0, "content_source": "declared"}],
        [{"index": 2, "content_source": "declared"}],
        [{"index": i, "content_source": "declared"} for i in range(3)],
        [{"index": 0, "content": "speech", "content_source": "declared"}],
        [{"index": 0}],
    ),
)
def test_bad_channels_detail_is_refused(detail):
    with pytest.raises(TechnicalInvalid):
        validate_technical({"audio": [{"channels": 2, "channels_detail": detail}]})


def test_entry_provider_facts_are_validated_and_normalised_by_the_registry():
    block = {"video": {"provider_facts": _tams(FLOW_V, scope="member", read_only=None)}}
    out = validate_technical(block)
    assert out["video"]["provider_facts"] == _tams(FLOW_V, scope="member")


def test_unregistered_provider_facts_are_refused():
    with pytest.raises(ProviderFactsInvalid):
        validate_technical(
            {
                "video": {
                    "provider_facts": {"provider": "hls", "schema": "hls.variant/1", "data": {}}
                }
            }
        )


def test_rendition_only_facts_are_refused_on_a_track():
    with pytest.raises(ProviderFactsInvalid):
        validate_technical({"audio": [{"provider_facts": _tams(FLOW_A, origin_flow_id=FLOW_V)}]})


def test_none_and_empty_blocks():
    assert validate_technical(None) == {}
    assert validate_technical({}) == {}
    assert validate_technical({"format": None}) == {"format": None}
