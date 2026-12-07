"""Transcript stems cut from the growing ADTS audio."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest.mock import MagicMock

import handler as h
import pytest
import stems

RATE = 48000
FRAME_MS = 1024 * 1000 / RATE  # 21.333 ms


def _frame(payload: int = 9) -> bytes:
    """A minimal ADTS frame: a 7-byte header (no CRC) carrying its own length."""
    length = 7 + payload
    header = bytes(
        [
            0xFF,
            0xF1,  # MPEG-4, layer 0, no CRC
            0x4C,  # AAC LC, 48 kHz
            0x80 | ((length >> 11) & 0x03),
            (length >> 3) & 0xFF,
            ((length & 0x07) << 5) | 0x1F,
            0xFC,  # one raw data block
        ]
    )
    return header + b"\x00" * payload


def _write_seconds(path: Path, seconds: float, *, partial: bool = False) -> None:
    """Append enough frames for ``seconds`` of audio (plus the priming frame)."""
    have = path.stat().st_size // 16 if path.exists() else 0
    want = int(seconds * 1000 / FRAME_MS) + 1
    with path.open("ab") as f:
        for _ in range(max(0, want - have)):
            f.write(_frame())
        if partial:
            f.write(_frame()[:5])  # a frame still being written


@pytest.fixture
def cutter(tmp_path, monkeypatch):
    monkeypatch.setattr(stems, "remux_to_m4a", lambda _ff, src, out: shutil.copy(src, out))
    return stems.StemCutter(
        tmp_path, chunk_seconds=15, lead_seconds=2, tail_seconds=2, rate=RATE, ffmpeg="ffmpeg"
    )


def test_frames_are_indexed_as_the_file_grows(tmp_path):
    path = tmp_path / "audio.aac"
    _write_seconds(path, 1.0, partial=True)
    index = stems.AdtsIndex(path)
    index.refresh()
    assert index.frames == 47  # 1 s = 46.875 frames, + priming; the partial one is not counted
    with path.open("ab") as f:
        f.write(_frame()[5:])  # the rest of the partial frame
    index.refresh()
    assert index.frames == 48


def test_lost_sync_is_an_error(tmp_path):
    path = tmp_path / "audio.aac"
    path.write_bytes(_frame() + b"\x00" * 16)
    with pytest.raises(ValueError, match="sync"):
        stems.AdtsIndex(path).refresh()


def test_a_stem_waits_for_its_tail_then_covers_slice_plus_padding(tmp_path, cutter):
    path = tmp_path / "audio.aac"
    _write_seconds(path, 16.5)
    assert cutter.ready() == []  # needs 15 s + 2 s of tail
    _write_seconds(path, 17.1)
    [stem] = cutter.ready()
    assert (stem.index, stem.slice_start_ms, stem.slice_end_ms, stem.final) == (0, 0, 15000, False)
    assert stem.offset_ms == 0
    # 17 s of audio, cut on whole frames.
    assert abs(stem.path.stat().st_size // 16 * FRAME_MS - 17000) < FRAME_MS * 2
    assert cutter.ready() == []  # nothing new


def test_the_next_stem_starts_its_lead_before_the_slice(tmp_path, cutter):
    path = tmp_path / "audio.aac"
    _write_seconds(path, 32.5)
    first, second = cutter.ready()
    assert (second.slice_start_ms, second.slice_end_ms) == (15000, 30000)
    assert 13000 - FRAME_MS <= second.offset_ms <= 13000 + FRAME_MS
    # 2 s lead + 15 s + 2 s tail
    assert abs(second.path.stat().st_size // 16 * FRAME_MS - 19000) < FRAME_MS * 2


def test_final_cuts_the_rest_with_a_short_last_slice(tmp_path, cutter):
    path = tmp_path / "audio.aac"
    _write_seconds(path, 40.0)
    got = cutter.ready()
    assert [s.index for s in got] == [0, 1]  # stem 1 needs 32 s of the 40 s written
    got = got + cutter.ready(final=True)
    assert [s.index for s in got] == [0, 1, 2]
    last = got[-1]
    assert last.final is True and last.slice_start_ms == 30000
    assert 39900 <= last.slice_end_ms <= 40100


def test_no_audio_means_no_stems(tmp_path, cutter):
    assert cutter.ready() == [] and cutter.ready(final=True) == []


class _S3:
    def __init__(self):
        self.client = MagicMock()

    def node_artifact_uri(self, instance_id, name):
        return f"s3://data/x/nodes/{instance_id}/{name}"


class _Ctx:
    tenant_id, pipeline_id, execution_id, instance_id = "t", "p-1", "e-1", "n_stream"
    node_run_id = correlation_id = ""

    def __init__(self):
        self.s3, self.logger = _S3(), MagicMock()


def test_stems_are_announced_on_their_own_topic(tmp_path, cutter, monkeypatch):
    monkeypatch.setenv("EVENT_BUS_NAME", "bus")
    _write_seconds(tmp_path / "audio.aac", 17.5)
    pub = h._StemPublisher(_Ctx(), "ast-1", "up-1", 1, cutter=cutter, topic="tx")
    pub._events = MagicMock()
    pub._events.put_events.return_value = {"FailedEntryCount": 0, "Entries": [{}]}

    pub.publish_new(tmp_path)

    [record] = pub.published
    assert record["audio_uri"].endswith("/n_stream/transcript/1/stem_00000.m4a")
    assert (record["slice_start_ms"], record["slice_end_ms"]) == (0, 15000)
    detail = json.loads(pub._events.put_events.call_args.kwargs["Entries"][0]["Detail"])
    assert detail["topic"] == "tx" and detail["asset_id"] == "ast-1"
    assert detail["fan_out_item_id"] == "fo_e-1:n_stream:transcript:1:0"
    assert detail["item"]["offset_ms"] == 0 and detail["item"]["final"] is False


def test_a_stem_failure_stops_the_stems_but_not_the_encode(tmp_path):
    pub = MagicMock(failed="")
    pub.publish_new.side_effect = RuntimeError("remux failed")
    log = MagicMock()
    assert h._publish_stems(pub, tmp_path, log) is pub
    assert pub.failed == "remux failed"
    log.error.assert_called_once()
    h._publish_stems(pub, tmp_path, log)  # stopped: not called again
    assert pub.publish_new.call_count == 1


def test_transcript_settings_are_clamped():
    t = h._transcript_settings({})
    assert (t.enabled, t.chunk_seconds, t.padding_seconds, t.topic) == (
        True,
        15,
        2.0,
        "streaming-transcript-chunks",
    )
    t = h._transcript_settings({"transcript_chunk_seconds": 1, "transcript_padding_seconds": 9})
    assert (t.chunk_seconds, t.padding_seconds) == (5, 5.0)
    assert h._transcript_settings({"transcript_stems": "false"}).enabled is False
