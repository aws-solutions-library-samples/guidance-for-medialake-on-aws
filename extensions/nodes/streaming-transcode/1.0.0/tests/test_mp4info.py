"""Track durations read from the MP4 index, for padding short video."""

from __future__ import annotations

import struct

import mp4info


def _box(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(body), kind) + body


def _mvhd(timescale: int, duration: int, version: int = 0) -> bytes:
    if version == 1:
        times = struct.pack(">QQIQ", 0, 0, timescale, duration)
    else:
        times = struct.pack(">IIII", 0, 0, timescale, duration)
    return _box(b"mvhd", bytes([version, 0, 0, 0]) + times + b"\0" * 80)


def _trak(handler: bytes, duration: int, version: int = 0) -> bytes:
    if version == 1:
        times = struct.pack(">QQIIQ", 0, 0, 1, 0, duration)
    else:
        times = struct.pack(">IIIII", 0, 0, 1, 0, duration)
    tkhd = _box(b"tkhd", bytes([version, 0, 0, 3]) + times + b"\0" * 60)
    hdlr = _box(b"hdlr", b"\0" * 4 + b"\0" * 4 + handler + b"\0" * 12 + b"name\0")
    return _box(b"trak", tkhd + _box(b"mdia", _box(b"mdhd", b"\0" * 24) + hdlr))


def _file(moov_body: bytes, *, moov_first: bool = True) -> bytes:
    ftyp = _box(b"ftyp", b"isom\0\0\x02\0isomiso2")
    mdat = _box(b"mdat", b"\0" * 1000)
    moov = _box(b"moov", moov_body)
    return ftyp + (moov + mdat if moov_first else mdat + moov)


def _reader(data: bytes):
    calls: list[tuple[int, int]] = []

    def read(offset: int, size: int) -> bytes:
        calls.append((offset, size))
        return data[offset : offset + size]

    return read, calls


def test_video_shorter_than_audio_is_measured():
    data = _file(_mvhd(1000, 26000) + _trak(b"vide", 20000) + _trak(b"soun", 26000))
    read, _ = _reader(data)
    durations = mp4info.read_durations(read)
    assert (durations.video_seconds, durations.audio_seconds) == (20.0, 26.0)
    assert durations.video_shortfall() == 6.0


def test_64_bit_boxes_are_read():
    data = _file(_mvhd(600, 6000, version=1) + _trak(b"soun", 6000, 1) + _trak(b"vide", 3000, 1))
    read, _ = _reader(data)
    assert mp4info.read_durations(read) == mp4info.TrackDurations(5.0, 10.0)


def test_video_longer_than_audio_needs_no_padding():
    data = _file(_mvhd(1000, 10000) + _trak(b"vide", 10000) + _trak(b"soun", 9000))
    read, _ = _reader(data)
    assert mp4info.read_durations(read).video_shortfall() == 0.0


def test_no_audio_needs_no_padding():
    data = _file(_mvhd(1000, 10000) + _trak(b"vide", 10000))
    read, _ = _reader(data)
    assert mp4info.read_durations(read) == mp4info.TrackDurations(10.0, None)
    assert mp4info.read_durations(read).video_shortfall() == 0.0


def test_reading_stops_at_the_media_data():
    """An index after the media data is never chased: that read would wait for the end of
    the upload."""
    data = _file(_mvhd(1000, 10000) + _trak(b"vide", 5000), moov_first=False)
    read, calls = _reader(data)
    assert mp4info.read_durations(read) == mp4info.TrackDurations(None, None)
    assert max(offset for offset, _ in calls) < data.index(b"mdat")


def test_a_fragmented_source_has_no_durations():
    data = _file(_mvhd(1000, 0) + _trak(b"vide", 0) + _trak(b"soun", 0xFFFFFFFF))
    read, _ = _reader(data)
    assert mp4info.read_durations(read) == mp4info.TrackDurations(None, None)


def test_a_truncated_source_has_no_durations():
    read, _ = _reader(b"\0\0\0")
    assert mp4info.read_durations(read) == mp4info.TrackDurations(None, None)
