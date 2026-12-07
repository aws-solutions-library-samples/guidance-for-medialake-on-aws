"""The node contract: what it reads, what it writes, and what it refuses.

The fake S3 stores real bytes and the WAVs are real, so the round trip through
`download_file` / `upload_file` is exercised rather than asserted about.
"""

from __future__ import annotations

import array
import io
import json
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import handler as h
import pytest
from node_middleware import NodeContractError, NodeInput

_run = h.handler.__wrapped__  # bypass the middleware envelope

RATE = 8000
BUCKET = "ml2-dev-pipeline-data"
SOURCE_KEY = "tenant/default/assets/a-1/normalized.wav"
SOURCE_URI = f"s3://{BUCKET}/{SOURCE_KEY}"


class FakeS3Client:
    """Files on disk, keyed by S3 key — the shape `download_file`/`upload_file` need."""

    def __init__(self, sources: dict[str, Path]) -> None:
        self._sources = sources
        self.uploaded: dict[str, bytes] = {}
        self.upload_args: dict[str, dict[str, Any]] = {}

    def download_file(self, bucket: str, key: str, dest: str) -> None:
        if key not in self._sources:
            raise RuntimeError(f"NoSuchKey: {key}")
        Path(dest).write_bytes(self._sources[key].read_bytes())

    def upload_file(
        self, source: str, bucket: str, key: str, ExtraArgs: dict | None = None
    ) -> None:  # noqa: N803
        # Bytes, not the path. The handler deletes its temp file straight after uploading
        # — and its whole TemporaryDirectory when it returns — so keeping a path would
        # leave the test reading a file that no longer exists. That the handler cleans up
        # this eagerly is the behaviour being relied on, not an accident.
        self.uploaded[key] = Path(source).read_bytes()
        self.upload_args[key] = ExtraArgs or {}


@dataclass
class FakeS3Helpers:
    client: Any = None
    json_writes: dict[str, Any] = field(default_factory=dict)

    def node_artifact_uri(self, instance_id: str, name: str) -> str:
        return f"s3://{BUCKET}/runs/exec-1/nodes/{instance_id}/artifacts/{name}"

    def put_json(self, uri: str, data: dict[str, Any]) -> None:
        self.json_writes[uri] = json.loads(json.dumps(data))


@dataclass
class FakeCtx:
    config: dict[str, Any] = field(default_factory=dict)
    instance_id: str = "n-channels"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    tenant_id: str = "default"
    s3: Any = None


def _tone(path: Path, *, seconds: float = 6.0, value: int = 10000) -> Path:
    frames = int(seconds * RATE)
    samples = array.array("h", [value] * frames)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(samples.tobytes())
    return path


def _ctx(tmp_path: Path, **config: Any) -> FakeCtx:
    source = _tone(tmp_path / "source.wav")
    ctx = FakeCtx(config={"audioUri": SOURCE_URI, **config})
    ctx.s3 = FakeS3Helpers(client=FakeS3Client({SOURCE_KEY: source}))
    return ctx


def _utterances() -> list[dict[str, Any]]:
    return [
        {"id": "0", "start": 0.5, "end": 2.0, "speaker_id": "SPEAKER_00"},
        {"id": "1", "start": 2.2, "end": 3.0, "speaker_id": "SPEAKER_00"},
        {"id": "2", "start": 3.5, "end": 5.0, "speaker_id": "SPEAKER_01"},
        {"id": "3", "start": 5.2, "end": 5.6, "speaker_id": ""},
    ]


def _frames(client: FakeS3Client, key: str) -> array.array:
    import io

    with wave.open(io.BytesIO(client.uploaded[key]), "rb") as handle:
        raw = handle.readframes(handle.getnframes())
    samples = array.array("h")
    samples.frombytes(raw)
    return samples


class TestWhatItWrites:
    def test_one_wav_per_labelled_speaker(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path)

        out = _run(ctx, NodeInput(data={"utterances": _utterances()}))

        assert out.data["num_speakers"] == 2
        assert sorted(out.data["speakers"]) == ["SPEAKER_00", "SPEAKER_01"]
        assert len(ctx.s3.client.uploaded) == 2

    def test_a_large_cast_is_written_not_refused(self, tmp_path: Path) -> None:
        """No speaker cap. A 30-voice drama gets 30 channels.

        This asserts the inverse of a test that used to live in `TestWhatItRefuses`: a cap of
        12 rejected the whole node's output on the theory that a count that high is a
        clustering fault. Two a studio episodes diarized to 18 and 19 speakers whose own
        caption files carry 14 and 18 distinct speaker labels, so the theory was wrong for
        theatrical content, and the refusal threw away a transcript that was already complete.
        """
        ctx = _ctx(tmp_path)
        many = [
            {"start": float(i) * 0.1, "end": float(i) * 0.1 + 0.05, "speaker_id": f"S{i:02d}"}
            for i in range(30)
        ]

        out = _run(ctx, NodeInput(data={"utterances": many}))

        assert out.data["num_speakers"] == 30
        assert len(ctx.s3.client.uploaded) == 30
        assert out.data["skipped_reason"] == ""

    def test_the_unlabelled_sentence_gets_no_channel(self, tmp_path: Path) -> None:
        """Its speaker is unknown, so it belongs in no one's file."""
        ctx = _ctx(tmp_path)

        out = _run(ctx, NodeInput(data={"utterances": _utterances()}))

        assert "" not in out.data["speakers"]
        assert out.data["num_speakers"] == 2

    def test_each_wav_carries_only_that_speaker(self, tmp_path: Path) -> None:
        """The assertion the whole node exists for."""
        ctx = _ctx(tmp_path)

        out = _run(ctx, NodeInput(data={"utterances": _utterances()}))

        zero = _frames(ctx.s3.client, out.data["speakers"]["SPEAKER_00"]["wav_key"])
        one = _frames(ctx.s3.client, out.data["speakers"]["SPEAKER_01"]["wav_key"])
        # 1.0 s is SPEAKER_00's; 4.0 s is SPEAKER_01's.
        assert zero[int(1.0 * RATE)] != 0 and one[int(1.0 * RATE)] == 0
        assert one[int(4.0 * RATE)] != 0 and zero[int(4.0 * RATE)] == 0

    def test_the_wavs_are_uploaded_as_audio(self, tmp_path: Path) -> None:
        """A player served application/octet-stream will not play it."""
        ctx = _ctx(tmp_path)

        out = _run(ctx, NodeInput(data={"utterances": _utterances()}))

        key = out.data["speakers"]["SPEAKER_00"]["wav_key"]
        assert ctx.s3.client.upload_args[key]["ContentType"] == "audio/wav"

    def test_the_manifest_matches_m2cv6s_shape(self, tmp_path: Path) -> None:
        """Same field names, so the two side-cars are directly comparable in a parity run
        rather than needing a translation layer."""
        ctx = _ctx(tmp_path)

        _run(ctx, NodeInput(data={"utterances": _utterances()}))

        manifest = next(
            body for uri, body in ctx.s3.json_writes.items() if uri.endswith(h.MANIFEST_NAME)
        )
        # m2cv6's own top level, with `source_audio_key` replaced by `source_audio_uri`:
        # it writes into one known output prefix so a bare key identifies the source there,
        # while a node reads whichever derivative the template points at and the bucket is
        # part of the answer.
        assert set(manifest) == {
            "channel_mode",
            "source_audio_uri",
            "sample_rate",
            "source_duration_sec",
            "num_speakers",
            "merge_gap_sec",
            "fade_ms",
            "speakers",
        }
        assert manifest["channel_mode"] == "aligned"
        assert manifest["num_speakers"] == 2
        assert manifest["merge_gap_sec"] == 0.5
        assert manifest["fade_ms"] == 10.0
        entry = manifest["speakers"]["SPEAKER_00"]
        assert set(entry) == {
            "wav_key",
            "num_sentences",
            "num_segments",
            "total_speech_sec",
        }

    def test_the_manifest_states_the_geometry_it_wrote(self, tmp_path: Path) -> None:
        """Rate and length come from the file the writer produced, so a consumer can size
        or seek a channel without downloading one to read its header."""
        ctx = _ctx(tmp_path)

        _run(ctx, NodeInput(data={"utterances": _utterances()}))

        manifest = next(
            body for uri, body in ctx.s3.json_writes.items() if uri.endswith(h.MANIFEST_NAME)
        )
        assert manifest["sample_rate"] == RATE
        assert manifest["source_duration_sec"] == 6.0
        for key, body in ctx.s3.client.uploaded.items():
            if not key.endswith(".wav"):
                continue
            with wave.open(io.BytesIO(body)) as written:
                assert written.getframerate() == manifest["sample_rate"]
                assert (
                    round(written.getnframes() / written.getframerate(), 3)
                    == manifest["source_duration_sec"]
                )

    def test_the_manifest_shows_the_merge_collapse(self, tmp_path: Path) -> None:
        """Sentence and segment counts are reported separately so the merge is visible —
        SPEAKER_00's two sentences 0.2 s apart become one segment."""
        ctx = _ctx(tmp_path)

        out = _run(ctx, NodeInput(data={"utterances": _utterances()}))

        entry = out.data["speakers"]["SPEAKER_00"]
        assert entry["num_sentences"] == 2
        assert entry["num_segments"] == 1

    def test_the_output_surface_is_total_when_nothing_is_labelled(self, tmp_path: Path) -> None:
        """Every sentence unattributed is a legitimate outcome, and a consumer must not
        get a KeyError only on that path."""
        ctx = _ctx(tmp_path)

        out = _run(
            ctx,
            NodeInput(data={"utterances": [{"start": 1.0, "end": 2.0, "speaker_id": ""}]}),
        )

        assert out.data["num_speakers"] == 0
        assert out.data["speakers"] == {}
        assert out.data["skipped_reason"]
        assert set(out.data) == {
            "channel_mode",
            "num_speakers",
            "output_bucket",
            "speaker_manifest_key",
            "speakers",
            "source_audio_uri",
            "skipped_reason",
        }
        assert not ctx.s3.client.uploaded, "no channel is written when none is labelled"


class TestWhatItRefuses:
    def test_a_non_s3_audio_uri(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path)
        ctx.config["audioUri"] = "/local/path.wav"

        with pytest.raises(NodeContractError, match="no s3:// audio URI"):
            _run(ctx, NodeInput(data={"utterances": _utterances()}))

    def test_a_channel_mode_m2cv6_does_not_define(self, tmp_path: Path) -> None:
        """Both of m2cv6's modes are now implemented, so this refuses only what neither is.

        Still a refusal rather than a default: silently producing aligned output for a
        caller who asked for something else publishes the wrong TIMELINE, and every
        timestamp they then compute is wrong with no error to trace it to.
        """
        ctx = _ctx(tmp_path, channelMode="concatenated")

        with pytest.raises(NodeContractError, match="is not a mode"):
            _run(ctx, NodeInput(data={"utterances": _utterances()}))

    def test_a_labelled_row_with_no_time(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path)

        with pytest.raises(NodeContractError, match="no usable start/end"):
            _run(ctx, NodeInput(data={"utterances": [{"speaker_id": "SPEAKER_00"}]}))

    def test_an_unresolved_artifact_reference(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, utterancesArtifact="{{nodes.cluster.output.utterances}}")

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data={}))

    def test_an_unresolved_whole_value_reference(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, utterancesRef="{{nodes.cluster.output.utterances}}")

        with pytest.raises(NodeContractError, match="did not resolve"):
            _run(ctx, NodeInput(data={}))


class TestHowItFindsItsInputs:
    def test_the_audio_uri_can_come_from_the_payload(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path)
        del ctx.config["audioUri"]

        out = _run(
            ctx,
            NodeInput(data={"utterances": _utterances(), "audio_uri": SOURCE_URI}),
        )

        assert out.data["num_speakers"] == 2

    def test_config_wins_over_the_payload(self, tmp_path: Path) -> None:
        """The author knows which derivative is wanted; the payload's may be the 16 kHz
        ASR copy, which is not what a listener wants."""
        ctx = _ctx(tmp_path)

        out = _run(
            ctx,
            NodeInput(data={"utterances": _utterances(), "audio_uri": "s3://other/wrong.wav"}),
        )

        assert out.data["source_audio_uri"] == SOURCE_URI

    def test_utterances_can_arrive_as_a_whole_value_reference(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, utterancesRef=_utterances())

        out = _run(ctx, NodeInput(data={}))

        assert out.data["num_speakers"] == 2

    def test_a_configurable_path(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, utterancesPath="clustering.rows")

        out = _run(ctx, NodeInput(data={"clustering": {"rows": _utterances()}}))

        assert out.data["num_speakers"] == 2


class TestTheTunables:
    def test_a_wider_merge_gap_collapses_more(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, mergeGapSeconds=5.0)

        out = _run(ctx, NodeInput(data={"utterances": _utterances()}))

        assert out.data["speakers"]["SPEAKER_00"]["num_segments"] == 1

    def test_a_zero_merge_gap_keeps_sentences_apart(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, mergeGapSeconds=0.0)

        out = _run(ctx, NodeInput(data={"utterances": _utterances()}))

        assert out.data["speakers"]["SPEAKER_00"]["num_segments"] == 2

    def test_the_fade_is_recorded_in_the_manifest(self, tmp_path: Path) -> None:
        """So a listener who hears a click can tell whether a fade was applied at all."""
        ctx = _ctx(tmp_path, fadeMs=25.0)

        _run(ctx, NodeInput(data={"utterances": _utterances()}))

        manifest = next(
            body for uri, body in ctx.s3.json_writes.items() if uri.endswith(h.MANIFEST_NAME)
        )
        assert manifest["fade_ms"] == 25.0


class TestCompactModeEndToEnd:
    """The node in compact mode: shorter files, and a time_map in the manifest."""

    def test_the_manifest_carries_a_time_map_per_speaker(self, tmp_path: Path) -> None:
        """Without it the compact audio is unrelatable to the transcript."""
        ctx = _ctx(tmp_path, channelMode="compact")
        out = _run(ctx, NodeInput(data={"utterances": _utterances()}))

        manifest = next(iter(ctx.s3.json_writes.values()))
        assert manifest["channel_mode"] == "compact"
        assert manifest["compact_gap_sec"] == 0.1
        for speaker in manifest["speakers"].values():
            assert speaker["time_map"], "a compact channel with no map cannot be aligned"
            for entry in speaker["time_map"]:
                assert set(entry) == {
                    "original_start",
                    "original_end",
                    "compact_start",
                    "compact_end",
                }
        assert out.data["channel_mode"] == "compact"

    def test_aligned_mode_publishes_no_time_map(self, tmp_path: Path) -> None:
        """In aligned mode the map would be the identity, and publishing one would imply
        a translation is needed where none is."""
        ctx = _ctx(tmp_path)
        _run(ctx, NodeInput(data={"utterances": _utterances()}))

        manifest = next(iter(ctx.s3.json_writes.values()))
        assert "compact_gap_sec" not in manifest
        for speaker in manifest["speakers"].values():
            assert "time_map" not in speaker

    def test_the_compact_duration_is_reported_and_is_shorter(self, tmp_path: Path) -> None:
        ctx = _ctx(tmp_path, channelMode="compact")
        _run(ctx, NodeInput(data={"utterances": _utterances()}))

        manifest = next(iter(ctx.s3.json_writes.values()))
        for speaker in manifest["speakers"].values():
            assert 0.0 < speaker["compact_duration_sec"] <= manifest["source_duration_sec"]

    def test_a_negative_compact_gap_is_refused_even_in_aligned_mode(self, tmp_path: Path) -> None:
        """Read in both modes so a mis-set value fails now rather than lying dormant
        until someone switches to compact."""
        ctx = _ctx(tmp_path, compactGapSeconds=-0.5)

        with pytest.raises(NodeContractError, match="negative"):
            _run(ctx, NodeInput(data={"utterances": _utterances()}))
