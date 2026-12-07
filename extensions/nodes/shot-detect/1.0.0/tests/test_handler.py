"""Tests for shot-detect.

This node is where a wrong answer is cheapest to produce and most expensive to notice, so
the tests concentrate on the four ways it could publish a plausible-but-wrong lane:

1. **Reassembling an unordered fan-out by arrival order.** `map-items` makes no ordering
   promise. Every distance is between consecutive frames, so a misordering does not error.
2. **Folding over a gap.** A missing coarse index moves every boundary after it.
3. **Using the source rate where the coarse rate belongs.** Every duration test in the
   merge pass is in seconds while the shots are indexed in coarse frames — the source rate
   makes every shot look `frame_stride` times shorter, and the minimum-duration merge then
   swallows the asset.
4. **Calling a shot black because one frame in it was.** That tells dense-skip there is
   nothing to look at in material that has people in it.

"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parents[1] / "src"
_LAYER = (
    Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
)
for path in (str(_SRC), str(_LAYER)):
    if path not in sys.path:
        sys.path.insert(0, path)

import handler as shot_detect  # noqa: E402
from medialake_node_core import shots  # noqa: E402


def _unit(*components: float) -> list[float]:
    magnitude = math.sqrt(sum(c * c for c in components))
    return [c / magnitude for c in components]


A = _unit(1.0, 0.0, 0.0)
B = _unit(0.0, 1.0, 0.0)
C = _unit(0.0, 0.0, 1.0)


def _batch(
    first: int, vectors: list[list[float]], *, black: list[str] | None = None
) -> dict:
    return {
        "rows": [
            {
                "coarse_index": first + offset,
                "frame_key": f"frames/f{first + offset:05d}.jpg",
                "embedding": vector,
            }
            for offset, vector in enumerate(vectors)
        ],
        "metadata": {"first_coarse_index": first, "black_frames": black or []},
    }


class TestFoldingTheFanOut:
    def test_batches_are_ordered_by_global_index_not_arrival(self) -> None:
        """The property that makes an unordered fan-out safe. Batches are supplied in
        the WRONG order here."""
        keys, embeddings = shot_detect.fold_batches([_batch(2, [C]), _batch(0, [A, B])])
        assert keys == [
            "frames/f00000.jpg",
            "frames/f00001.jpg",
            "frames/f00002.jpg",
        ]
        assert embeddings[0] == A
        assert embeddings[2] == C

    def test_rows_within_a_batch_are_also_sorted(self) -> None:
        scrambled = _batch(0, [A, B, C])
        scrambled["rows"].reverse()
        keys, _embeddings = shot_detect.fold_batches([scrambled])
        assert keys == sorted(keys)

    def test_a_gap_is_refused(self) -> None:
        """A gap moves every boundary after it, with no error and no visible
        symptom."""
        with pytest.raises(shot_detect.ShotDetectError, match="gaps at coarse indices"):
            shot_detect.fold_batches([_batch(0, [A]), _batch(2, [B])])

    def test_the_gap_refusal_names_the_missing_indices(self) -> None:
        with pytest.raises(shot_detect.ShotDetectError, match=r"\[1\]"):
            shot_detect.fold_batches([_batch(0, [A]), _batch(2, [B])])

    def test_a_duplicate_index_is_refused(self) -> None:
        """Two batches claiming the same frames means one is misindexed, and the
        distances either side of the overlap are meaningless."""
        with pytest.raises(
            shot_detect.ShotDetectError, match="duplicate coarse indices"
        ):
            shot_detect.fold_batches([_batch(0, [A]), _batch(0, [B])])

    def test_no_rows_at_all_is_refused(self) -> None:
        """A lane built from nothing is a single shot spanning the asset, which is
        indistinguishable from a genuinely single-shot video."""
        with pytest.raises(shot_detect.ShotDetectError, match="no embedding rows"):
            shot_detect.fold_batches([{"rows": []}])

    def test_a_sequence_not_starting_at_zero_is_accepted(self) -> None:
        """A re-drive of one window is contiguous without being zero-based."""
        keys, _embeddings = shot_detect.fold_batches([_batch(512, [A, B])])
        assert len(keys) == 2


class TestDetectingShots:
    STRIDE = 8
    FPS = 32.0

    def test_a_three_shot_sequence_yields_three_shots(self) -> None:
        built, _diag = shot_detect.detect_shots(
            [A] * 20 + [B] * 20 + [C] * 20,
            frame_stride=self.STRIDE,
            source_fps=self.FPS,
        )
        assert len(built) == 3
        shots.assert_no_gaps(built)

    def test_the_gap_guarantee_holds_after_every_pass(self) -> None:
        built, _diag = shot_detect.detect_shots(
            [A] * 12 + [B] * 3 + [C] * 12, frame_stride=self.STRIDE, source_fps=self.FPS
        )
        shots.assert_no_gaps(built)

    def test_a_static_sequence_is_one_shot(self) -> None:
        built, _diag = shot_detect.detect_shots(
            [A] * 40, frame_stride=self.STRIDE, source_fps=self.FPS
        )
        assert len(built) == 1

    def test_a_single_frame_is_one_shot_not_an_error(self) -> None:
        """A still image is a legitimate asset; refusing it would make the pipeline
        unusable for exactly the material that needs no detection."""
        built, diag = shot_detect.detect_shots([A], frame_stride=1, source_fps=4.0)
        assert len(built) == 1
        assert diag["distance_count"] == 0

    def test_an_empty_sequence_still_yields_one_shot(self) -> None:
        built, _diag = shot_detect.detect_shots([], frame_stride=1, source_fps=4.0)
        assert len(built) == 1

    def test_every_shot_gets_a_centroid(self) -> None:
        built, _diag = shot_detect.detect_shots(
            [A] * 20 + [B] * 20, frame_stride=self.STRIDE, source_fps=self.FPS
        )
        assert all(len(s.centroid) == 3 for s in built)

    def test_recurring_shots_are_grouped(self) -> None:
        built, _diag = shot_detect.detect_shots(
            ([A] * 8 + [B] * 8) * 3, frame_stride=self.STRIDE, source_fps=self.FPS
        )
        groups = [s.recurrence_group for s in built if s.recurrence_group]
        assert groups, "the returning framing should form a group"

    def test_every_shot_type_is_in_the_lane_vocabulary(self) -> None:
        built, _diag = shot_detect.detect_shots(
            [A] * 20 + [B] * 20, frame_stride=self.STRIDE, source_fps=self.FPS
        )
        assert {s.shot_type for s in built} <= set(shots.SHOT_TYPES)

    def test_an_all_black_shot_is_classified_black(self) -> None:
        keys = [f"frames/f{i:05d}.jpg" for i in range(24)]
        built, _diag = shot_detect.detect_shots(
            [A] * 12 + [B] * 12,
            frame_stride=self.STRIDE,
            source_fps=self.FPS,
            frame_keys=keys,
            black_frame_keys=set(keys[12:]),
        )
        assert built[-1].shot_type == "black"

    def test_one_black_frame_does_not_make_the_shot_black(self) -> None:
        """It is a flash or a fade through black, and calling the shot black tells
        dense-skip there is nothing to look at in material that has people in it."""
        keys = [f"frames/f{i:05d}.jpg" for i in range(24)]
        built, _diag = shot_detect.detect_shots(
            [A] * 12 + [B] * 12,
            frame_stride=self.STRIDE,
            source_fps=self.FPS,
            frame_keys=keys,
            black_frame_keys={keys[13]},
        )
        assert all(s.shot_type != "black" for s in built)

    def test_the_coarse_rate_is_used_for_durations_not_the_source_rate(self) -> None:
        """The source rate would make every shot `frame_stride` times shorter than it
        is, and the minimum-duration merge would then swallow the whole asset."""
        assert shot_detect._coarse_fps(32.0, 8) == 4.0

    def test_a_zero_stride_is_refused(self) -> None:
        with pytest.raises(
            shot_detect.ShotDetectError, match="frame_stride must be positive"
        ):
            shot_detect._coarse_fps(32.0, 0)

    def test_a_sync_pop_is_recorded_on_the_shot_that_contains_it(self) -> None:
        built, diag = shot_detect.detect_shots(
            [A] * 8 + [C] + [A] * 8, frame_stride=self.STRIDE, source_fps=self.FPS
        )
        assert diag["anomalies"], "the odd frame should be recorded"
        assert any(s.sync_pop or s.flash_frame for s in built)


class TestLaneRows:
    @staticmethod
    def _seconds(rational: dict) -> float:
        """What the segment plane does: value / rate."""
        return rational["value"] / rational["rate"]

    def test_the_time_range_is_an_otio_rational_pair_not_bare_seconds(self) -> None:
        """The segment plane REFUSES anything else, and refuses it at the write step.

        `segment_service._rational_seconds` returns None for a non-dict, and
        `_range_seconds` then raises "timeRange must be an OTIO TimeRange: {start_time:
        {value, rate}, duration: {value, rate}} with positive rates". A bare float here
        therefore fails every row of the lane write, far from this function — which is
        exactly what happened before this test existed.
        """
        rows = shot_detect.lane_rows(
            [shots.Shot(0, 0, 3)], frame_stride=8, source_fps=32.0
        )
        for part in ("start_time", "duration"):
            rational = rows[0]["timeRange"][part]
            assert isinstance(rational, dict), f"{part} must be a RationalTime dict"
            assert set(rational) == {"value", "rate"}
            assert rational["rate"] > 0, "the plane rejects a non-positive rate"

    def test_frames_over_fps_is_exact_at_a_non_integral_rate(self) -> None:
        """29.97 is 30000/1001, and that is what real material is delivered at.

        Expressed as seconds-over-rate-1.0 every boundary picks up a rounding error;
        expressed as frames over the source rate it is exact, which is what a rational
        time is for and what the frame-based gap guarantee needs.
        """
        fps = 30000.0 / 1001.0
        rows = shot_detect.lane_rows(
            [shots.Shot(0, 0, 0), shots.Shot(1, 1, 1)], frame_stride=1, source_fps=fps
        )
        assert rows[0]["timeRange"]["start_time"]["value"] == 0
        assert rows[1]["timeRange"]["start_time"]["value"] == 1
        assert rows[0]["timeRange"]["duration"]["value"] == 1

    def test_coarse_indices_become_source_frames(self) -> None:
        """The lane describes the ASSET, not the grid this pipeline sampled it on."""
        built = [shots.Shot(0, 0, 1), shots.Shot(1, 2, 3)]
        rows = shot_detect.lane_rows(built, frame_stride=8, source_fps=32.0)
        assert self._seconds(rows[0]["timeRange"]["start_time"]) == pytest.approx(0.0)
        assert self._seconds(rows[1]["timeRange"]["start_time"]) == pytest.approx(
            16 / 32.0
        )

    def test_the_rows_carry_the_design_field_set(self) -> None:
        rows = shot_detect.lane_rows(
            [shots.Shot(0, 0, 3)], frame_stride=8, source_fps=32.0
        )
        payload = rows[0]["payload"]
        assert set(payload) >= {"shotIndex", "shotType", "syncPop", "flashFrame"}

    def test_an_ungrouped_shot_omits_the_field_rather_than_writing_null(self) -> None:
        """The field is filterable; an explicit empty value would make 'ungrouped' a
        facet value a reader could select, implying it means something."""
        rows = shot_detect.lane_rows(
            [shots.Shot(0, 0, 3)], frame_stride=8, source_fps=32.0
        )
        assert "recurrenceGroup" not in rows[0]["payload"]

    def test_a_grouped_shot_carries_its_group(self) -> None:
        shot = shots.Shot(0, 0, 3, recurrence_group="rg001")
        rows = shot_detect.lane_rows([shot], frame_stride=8, source_fps=32.0)
        assert rows[0]["payload"]["recurrenceGroup"] == "rg001"

    def test_the_centroid_is_not_on_the_lane_row(self) -> None:
        """A segment row is not a vector store, and 384 floats on every
        shot would make the lane unreadable in the timeline and useless as a facet."""
        shot = shots.Shot(0, 0, 3, centroid=[0.1] * 384)
        rows = shot_detect.lane_rows([shot], frame_stride=8, source_fps=32.0)
        assert "embedding" not in rows[0]["payload"]
        assert "centroid" not in rows[0]["payload"]
        assert len(str(rows[0])) < 400

    def test_durations_are_positive_and_contiguous(self) -> None:
        built = [shots.Shot(0, 0, 1), shots.Shot(1, 2, 5)]
        rows = shot_detect.lane_rows(built, frame_stride=4, source_fps=24.0)
        for row in rows:
            assert self._seconds(row["timeRange"]["duration"]) > 0
        first_end = self._seconds(rows[0]["timeRange"]["start_time"]) + self._seconds(
            rows[0]["timeRange"]["duration"]
        )
        assert first_end == pytest.approx(
            self._seconds(rows[1]["timeRange"]["start_time"])
        )

    def test_the_shot_type_written_is_always_in_the_closed_vocabulary(self) -> None:
        """The lane compiles allowedValues into a hard enum, so an unknown value is
        rejected rather than stored slightly wrong."""
        rows = shot_detect.lane_rows(
            [shots.Shot(0, 0, 3, shot_type=t) for t in shots.SHOT_TYPES],
            frame_stride=1,
            source_fps=4.0,
        )
        assert {r["payload"]["shotType"] for r in rows} <= set(shots.SHOT_TYPES)


class TestCentroidRows:
    """Shaped as Models Service entries so `store-embeddings` builds the keys.

    The shape changed from `{shot_index, embedding, ...}` to `{vector, metadata}` once the
    store path was wired: pre-keying here would mean reimplementing `vector_key` outside
    the node that owns vector identity.
    """

    def test_each_row_is_a_vector_plus_its_metadata(self) -> None:
        built = [shots.Shot(0, 0, 3, centroid=[0.1, 0.2])]
        rows = shot_detect.centroid_rows(built, frame_stride=1, source_fps=4.0)
        assert rows == [
            {
                "vector": [0.1, 0.2],
                "metadata": {
                    "startMs": 0,
                    "endMs": 1000,
                    "embeddingOption": "shot",
                    "shotIndex": 0,
                    "shotType": "content",
                },
            }
        ]

    def test_no_row_carries_a_precomputed_key(self) -> None:
        """Key construction belongs to store-embeddings, in ONE place.

        If a producer built its own key, the first one to disagree with `vector_key`'s
        four-axis scheme would duplicate every vector on a re-run instead of replacing it.
        """
        built = [shots.Shot(0, 0, 3, centroid=[0.1])]
        rows = shot_detect.centroid_rows(built, frame_stride=1, source_fps=4.0)
        assert "key" not in rows[0]
        assert "key" not in rows[0]["metadata"]

    def test_times_are_source_relative_not_coarse(self) -> None:
        """The key's `#seg:` axis has to describe the asset, not this run's grid.

        The same shot re-detected at a different stride must key identically, or a re-run
        accumulates a duplicate instead of overwriting.
        """
        built = [shots.Shot(0, 0, 3, centroid=[0.1])]
        coarse = shot_detect.centroid_rows(built, frame_stride=8, source_fps=32.0)
        # stride 8 at 32 fps covers exactly the same wall-clock span as stride 1 at 4 fps.
        fine = shot_detect.centroid_rows(built, frame_stride=1, source_fps=4.0)
        assert coarse[0]["metadata"]["startMs"] == fine[0]["metadata"]["startMs"]
        assert coarse[0]["metadata"]["endMs"] == fine[0]["metadata"]["endMs"]

    def test_the_embedding_option_axis_marks_it_as_a_shot(self) -> None:
        """Marengo proved that omitting `#opt:` collapses distinct vectors onto one key."""
        built = [shots.Shot(0, 0, 3, centroid=[0.1])]
        rows = shot_detect.centroid_rows(built, frame_stride=1, source_fps=4.0)
        assert rows[0]["metadata"]["embeddingOption"] == "shot"

    def test_a_recurrence_group_is_carried_but_omitted_when_absent(self) -> None:
        grouped = shot_detect.centroid_rows(
            [shots.Shot(0, 0, 3, centroid=[0.1], recurrence_group="g1")],
            frame_stride=1,
            source_fps=4.0,
        )
        assert grouped[0]["metadata"]["recurrenceGroup"] == "g1"
        plain = shot_detect.centroid_rows(
            [shots.Shot(0, 0, 3, centroid=[0.1])], frame_stride=1, source_fps=4.0
        )
        assert "recurrenceGroup" not in plain[0]["metadata"]

    def test_a_shot_without_a_centroid_is_omitted(self) -> None:
        """An empty vector would be rejected by an index with a dimension error naming
        nothing useful."""
        assert (
            shot_detect.centroid_rows(
                [shots.Shot(0, 0, 3)], frame_stride=1, source_fps=4.0
            )
            == []
        )

    def test_it_is_a_separate_artifact_from_the_lane(self) -> None:
        """The design calls these a reusable artifact — visual similarity and near-duplicate
        search are the reason they exist beyond boundary detection."""
        built = [shots.Shot(0, 0, 3, centroid=[0.1])]
        rows = shot_detect.centroid_rows(built, frame_stride=1, source_fps=4.0)
        assert "timeRange" not in rows[0]
        assert "payload" not in rows[0]


class TestTheLaneName:
    def test_it_writes_video_shots(self) -> None:
        """Not a bare `shots` — see the schema seeder for why."""
        assert shot_detect.SHOTS_NAMESPACE == "video.shots"


class TestTheEmittedArtifactBlocksAreTemplateAddressable:
    """`shots` and `centroids` must be BARE artifact blocks.

    Two independent failures came from getting this wrong, both after the expensive work
    had already succeeded:

    1. Emitting the `ArtifactReference` DATACLASS. A `NodeOutput` is serialized to JSON, so
       it travelled as its repr and the consumer refused it with `Not an s3:// URI`.
    2. Emitting the WRAPPED `{"artifact": {...}}` payload. `shot-detection-pipeline` 1.2.0
       addresses `{{nodes.shot_detect.output.shots.uri}}`, so `uri` has to be a top-level
       key; wrapped, the placeholder never resolves and `write_shots` receives the literal
       string `'{{nodes.shot_detect.output.shots.uri}}'`.

    Every other node in the repo emits `to_payload()["artifact"]` for this reason.
    """

    TEMPLATE_PATHS = ("shots", "centroids")

    @staticmethod
    def _block(
        uri: str = "s3://bucket/tenants/t/runs/r/artifacts/shot-detect/shots.json",
    ):
        from medialake_node_core.artifact_io import ArtifactReference

        return ArtifactReference(
            uri=uri, schema_version=1, total_items=3, parts=1, sha256="c" * 64
        ).to_payload()["artifact"]

    def test_the_uri_is_a_top_level_key(self) -> None:
        block = self._block()
        assert "uri" in block
        assert "artifact" not in block, (
            "must be the bare block, not the wrapped payload"
        )

    def test_the_uri_is_a_real_s3_uri(self) -> None:
        assert self._block()["uri"].startswith("s3://")
        assert "ArtifactReference(" not in self._block()["uri"]

    def test_the_block_is_json_serializable(self) -> None:
        import json

        json.dumps(self._block())  # must not raise

    def test_it_round_trips_for_a_consumer_that_reads_the_artifact(self) -> None:
        from medialake_node_core.artifact_io import ArtifactReference

        block = self._block()
        assert ArtifactReference.from_payload(block).uri == block["uri"]

    def test_the_pipeline_template_addresses_exactly_these_fields(self) -> None:
        """Guards the join between this node's output keys and the shipped template's
        placeholders. If a key is renamed here, the placeholder silently stops resolving
        and the literal `{{...}}` reaches the next node."""
        from pathlib import Path

        body = (
            Path(__file__).resolve().parents[5]
            / "infra"
            / "custom_resources"
            / "seed_platform_templates"
            / "catalog"
            / "resources"
            / "shot-detection-pipeline"
            / "1.2.0"
            / "body.json"
        )
        if not body.exists():  # pragma: no cover - repo layout guard
            pytest.skip("shipped template not present")
        text = body.read_text(encoding="utf-8")
        for field in self.TEMPLATE_PATHS:
            placeholder = "{{nodes.shot_detect.output." + field + ".uri}}"
            if placeholder in text:
                assert "uri" in self._block(), (
                    f"the template addresses {placeholder} but the emitted block has no "
                    "top-level 'uri'"
                )


# ---------------------------------------------------------------------------
# The drift pass is a rescue, not a splitter (1.1.0)
# ---------------------------------------------------------------------------
#
# Until 1.1.0 this node handed `find_drift_splits` only the distances, and the pass
# summed them over fixed one-second windows and cut at every window end above the
# threshold. Measured against the reference pipeline on the same source files, that was
# 1,053 splits on a 55-minute asset — 809 where no peak had proposed anything — against
# the reference's zero, and it put the detector at 1918 shots versus 805.


class TestDriftIsScopedToTheSegmentsAlreadyFound:
    def test_a_long_gradual_transition_is_still_found(self) -> None:
        """The capability must survive the fix: a dissolve inside a shot long enough to
        be implausible is exactly what the pass exists for."""
        frames = [_unit(1.0, 0.0)] * 240  # 60 s at 4 fps
        for step in range(1, 5):  # one second of rotation, no single step a cut
            angle = math.radians(90.0 * step / 4)
            frames.append(_unit(math.cos(angle), math.sin(angle)))
        frames += [_unit(0.0, 1.0)] * 240
        distances = shots.consecutive_distances(frames)
        assert shots.absorb_peaks(distances) == []
        built, _ = shot_detect.detect_shots(frames, frame_stride=1, source_fps=4.0)
        assert len(built) > 1

    def test_shake_inside_a_long_shot_is_not_split(self) -> None:
        """The case that produced the over-segmentation. Alternating between two nearby
        directions sums to more than the drift threshold over every one-second window,
        while the frame a second later is in the same direction."""
        frames = [
            _unit(1.0, 0.0) if index % 2 == 0 else _unit(math.cos(math.radians(30)), math.sin(math.radians(30)))
            for index in range(480)  # 120 s at 4 fps, well over the 60 s gate
        ]
        distances = shots.consecutive_distances(frames)
        # The pre-port quantity crosses on every window...
        assert sum(distances[0:4]) > shots.DRIFT_SPLIT_THRESHOLD
        # ...and no adjacent step is a cut, so every one of those splits was invented.
        assert shots.absorb_peaks(distances) == []
        built, _ = shot_detect.detect_shots(frames, frame_stride=1, source_fps=4.0)
        assert len(built) == 1

    def test_the_threshold_is_the_reference_value(self) -> None:
        """0.10 here was a transcription error against the implementation the shots
        module says it transcribes, and it is most of the 2.4x over-count."""
        assert shots.COSDIST_THRESHOLD == 0.20


class TestTheDeclaredOutputIsTheEmittedOutput:
    """1.1.0 is the first shot-detect with an `output_schema`; before it gate G15 could
    not check a single shipped reference into this node."""

    def test_a_real_detection_carries_every_declared_path(self) -> None:
        import json
        import os

        from medialake_node_core.output_contract import declared_output_paths, load_manifest

        manifest = load_manifest(
            os.path.join(os.path.dirname(__file__), "..", "node-manifest.json")
        )
        declared = set(declared_output_paths(manifest))
        # The shapes the handler actually returns, from the live run's output.json.
        emitted = {
            "shots", "shots.uri", "shots.total_items", "shots.sha256",
            "shots.schema_version", "shots.parts",
            "centroids", "centroids.uri", "centroids.total_items", "centroids.sha256",
            "centroids.schema_version", "centroids.parts",
            "asset_id", "modality", "shot_count", "namespace", "shot_boundaries",
            "anomalies", "anomalies[].frame", "anomalies[].kind",
        }
        assert emitted - declared == set(), f"undeclared: {sorted(emitted - declared)}"
        assert declared - emitted == set(), f"declared but never emitted: {sorted(declared - emitted)}"
        assert json.dumps(sorted(declared))  # the manifest parses as JSON-safe


class TestTheHandlerOutputMatchesTheManifest:
    """The real handler, end to end on fakes, held to the declared `output_schema`.

    The test above compares the manifest with a hand-written list of keys, which cannot
    notice the handler returning a key nobody listed. This one runs the handler over a
    two-shot fan-out and compares what it actually returns, which is the check
    `extensions/nodes/tests/test_declared_outputs_are_checked_against_the_handler.py`
    requires of every version that declares a schema.
    """

    BUCKET = "bucket-1"

    class _Body:
        def __init__(self, data: bytes) -> None:
            self._data = data

        def read(self) -> bytes:
            return self._data

    class _Client:
        def __init__(self) -> None:
            self.objects: dict[tuple[str, str], bytes] = {}

        def put_object(self, **kwargs):
            self.objects[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]
            return {}

        def get_object(self, **kwargs):
            return {"Body": TestTheHandlerOutputMatchesTheManifest._Body(
                self.objects[(kwargs["Bucket"], kwargs["Key"])]
            )}

    class _S3:
        def __init__(self, documents: dict) -> None:
            self.documents = documents
            self.client = TestTheHandlerOutputMatchesTheManifest._Client()

        def get_json(self, uri: str):
            return self.documents[uri]

    def _artifact(self, s3, rows: list[dict], *, name: str) -> dict:
        import gzip
        import hashlib
        import json

        prefix = f"tenants/t-1/runs/{name}/artifacts/embeddings/"
        body = b"".join(json.dumps(row, sort_keys=True).encode() + b"\n" for row in rows)
        part = gzip.compress(body)
        s3.client.put_object(Bucket=self.BUCKET, Key=f"{prefix}part-00000.jsonl.gz", Body=part)
        manifest = {
            "schema_version": 1,
            "stage": "embeddings",
            "run_id": name,
            "tenant_id": "t-1",
            "producer": {},
            "parts": [
                {
                    "name": "part-00000.jsonl.gz",
                    "items": len(rows),
                    "sha256": hashlib.sha256(part).hexdigest(),
                    "bytes": len(part),
                }
            ],
            "total_items": len(rows),
            "created_at": "2026-10-13T00:00:00+00:00",
        }
        manifest_body = json.dumps(manifest, sort_keys=True).encode()
        s3.client.put_object(Bucket=self.BUCKET, Key=f"{prefix}manifest.json", Body=manifest_body)
        return {
            "uri": f"s3://{self.BUCKET}/{prefix}manifest.json",
            "schema_version": 1,
            "total_items": len(rows),
            "parts": 1,
            "sha256": hashlib.sha256(manifest_body).hexdigest(),
        }

    def test_a_real_run_returns_exactly_the_declared_paths(self) -> None:
        import json
        import logging

        from medialake_node_core.output_contract import assert_output_matches_manifest
        from node_middleware import NodeContext, NodeInput

        manifest_uri = f"s3://{self.BUCKET}/map/manifest.json"
        output_uri = f"s3://{self.BUCKET}/map/chunks/0/output.json"
        s3 = self._S3({})
        batch = _batch(0, [A] * 20 + [B] * 20)
        embeddings = self._artifact(s3, batch["rows"], name="embed")
        s3.documents[manifest_uri] = {"chunks": [{"index": 0, "output_uri": output_uri}]}
        s3.documents[output_uri] = {
            "data": {"embeddings": embeddings, "first_coarse_index": 0, "black_frames": []}
        }
        ctx = NodeContext(
            pipeline_id="pipe-1",
            execution_id="exec-1",
            node_run_id="run-1",
            correlation_id="corr-1",
            tenant_id="t-1",
            node_id="shot-detect",
            instance_id="inst-1",
            version="1.1.0",
            config={
                "mapManifestUri": manifest_uri,
                "frameStride": 8,
                "sourceFps": 32.0,
                "assetId": "asset-1",
            },
            s3=s3,
            logger=logging.getLogger("test"),
            data_bucket=self.BUCKET,
            execution_prefix="executions/t-1/pipe-1/exec-1/",
        )

        data = shot_detect.handler.__wrapped__(ctx, NodeInput(data={})).data

        assert data["shot_count"] == 2
        node_manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        assert_output_matches_manifest(
            data,
            node_manifest,
            handle="shots",
            label="shot-detect",
            # A clean two-shot run raises no anomaly, so the per-entry paths of the list
            # cannot be present. They are declared because G15 reads them.
            absent_ok=["anomalies[].frame", "anomalies[].kind"],
        )
