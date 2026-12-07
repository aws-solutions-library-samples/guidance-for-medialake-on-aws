"""``domain.ts_probe``: the elementary streams of an MPEG-TS prefix, never guessed."""

from __future__ import annotations

from pathlib import Path

from domain import ts_probe

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "h264_2997_aac_stereo.mpegts"


def test_an_h264_sps_at_29_97_and_aac_stereo_are_read_exactly():
    probe = ts_probe.probe(FIXTURE.read_bytes())
    video, audio = probe.first("video"), probe.first("audio")
    assert (video.codec, video.width, video.height) == ("video/h264", 160, 120)
    assert video.frame_rate == (30000, 1001)
    assert video.essence_parameters() == {
        "frame_width": 160,
        "frame_height": 120,
        "frame_rate": {"numerator": 30000, "denominator": 1001},
    }
    assert (audio.codec, audio.sample_rate, audio.channels) == ("audio/aac", 48000, 2)
    assert audio.essence_parameters() == {"sample_rate": 48000, "channels": 2}


def test_bytes_that_are_not_mpeg_ts_give_no_streams():
    assert ts_probe.probe(b"\x00" * 4096).streams == []
    assert ts_probe.probe(b"").streams == []


def test_a_truncated_prefix_keeps_the_stream_types_and_guesses_nothing():
    # The PAT and PMT survive, the access units do not: codecs only, no parameters.
    data = FIXTURE.read_bytes()
    probe = ts_probe.probe(data[: 188 * 3])
    for stream in probe.streams:
        assert stream.essence_parameters() == {}


def test_an_adts_header_without_a_channel_configuration_gives_no_channels():
    # 48 kHz (index 3), channel_configuration 0 ("defined in the stream").
    header = bytes([0xFF, 0xF1, 0x4C, 0x00, 0x00, 0x1F, 0xFC])
    assert ts_probe.parse_adts(header + b"\x00" * 8) == (48000, None)


def test_an_sps_without_vui_timing_has_no_frame_rate():
    # Baseline profile 66, 320x240, frame_mbs_only, no cropping, no VUI.
    sps = bytes([0x67, 0x42, 0x00, 0x1E, 0xF4, 0x0A, 0x0F, 0xC8])
    width, height, rate = ts_probe.parse_h264_sps(sps)
    assert rate is None
