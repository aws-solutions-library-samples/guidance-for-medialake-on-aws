"""Tests for ``face-plan``.

Pins the four things that would silently produce a wrong answer:

* **Frames are ordered by the PARSED index**, not by S3 listing order. Lexicographic
  order agrees with numeric order only while the zero-padding holds, and a manifest
  whose ordering disagreed with the timeline would attribute every crop to the wrong
  second of video.
* **Chunking is by window**, so a 7,200-frame programme is ~240 windows rather than
  7,200 Map items (which exceeds the iteration ceiling).
* **Skipped frames are packed out**, not left as holes — otherwise the dense-skip saving
  is spent on half-empty grids and costs the same number of calls.
* **No frames is an error**, because "no frames extracted" and "an asset with no faces"
  must not look the same downstream.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import MAX_FRAMES, handler
from node_middleware.faces import GRID_MAX_CELLS

BUCKET = "mlake-dev-pipeline-data"
PREFIX = "executions/t-1/p-1/e-1/frames/"


class FakeS3Client:
    """In-memory S3 that lists like the real one and stores real bytes."""

    def __init__(self, keys: list[str]) -> None:
        self.keys = list(keys)
        self.objects: dict[str, bytes] = {}
        self.puts: list[str] = []

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
        prefix = kwargs.get("Prefix") or ""
        matching = [key for key in self.keys if key.startswith(prefix)]
        return {
            "Contents": [{"Key": key, "Size": 1024} for key in matching],
            "IsTruncated": False,
        }

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        self.puts.append(Key)
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        return {"Body": _Bytes(self.objects[Key])}


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "face-plan"
    instance_id: str = "n_face_plan"
    version: str = "1.0.0"
    node_run_id: str = "nr-1"
    config: dict = field(default_factory=dict)
    s3: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = BUCKET
    execution_prefix: str = "executions/t-1/p-1/e-1/"


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)


def _keys(count: int, *, start: int = 1) -> list[str]:
    return [f"{PREFIX}frame_{index:07d}.jpg" for index in range(start, start + count)]


def _ctx(client: FakeS3Client, **config: Any) -> FakeNodeContext:
    merged = {"assetId": "asset-1", "framesPrefix": f"s3://{BUCKET}/{PREFIX}"}
    merged.update(config)
    return FakeNodeContext(
        config=merged, s3=FakeS3Helpers(client=client), logger=MagicMock()
    )


def _frames_artifact(client: FakeS3Client) -> list[dict[str, Any]]:
    """The rows written to the frames artifact, read back out of the fake S3."""
    manifest_key = next(key for key in client.puts if key.endswith("manifest.json"))
    manifest = json.loads(client.objects[manifest_key])
    prefix = manifest_key[: -len("manifest.json")]
    rows: list[dict[str, Any]] = []
    for part in manifest["parts"]:
        decoded = gzip.decompress(client.objects[prefix + part["name"]]).decode("utf-8")
        rows.extend(json.loads(line) for line in decoded.splitlines() if line.strip())
    return rows


class TestFrameManifest:
    def test_frames_are_listed_and_written_as_an_artifact(self):
        client = FakeS3Client(_keys(5))
        result = handler.__wrapped__(_ctx(client), FakeNodeInput())

        assert result.data["frame_count"] == 5
        rows = _frames_artifact(client)
        assert [row["frame_index"] for row in rows] == [1, 2, 3, 4, 5]
        assert result.data["frames"]["total_items"] == 5

    def test_frames_are_ordered_by_the_parsed_index_not_by_listing_order(self):
        """S3 returns lexicographic order, which agrees with numeric order only while
        the zero-padding holds. A mis-ordered manifest would put every crop on the wrong
        second of video."""
        client = FakeS3Client(
            [
                f"{PREFIX}frame_0000010.jpg",
                f"{PREFIX}frame_0000002.jpg",
                f"{PREFIX}frame_0000001.jpg",
            ]
        )
        handler.__wrapped__(_ctx(client), FakeNodeInput())
        assert [row["frame_index"] for row in _frames_artifact(client)] == [1, 2, 10]

    def test_timestamps_come_from_ordinal_position_not_the_parsed_number(self):
        """A gap in the sequence must not shift every subsequent timestamp."""
        client = FakeS3Client(
            [f"{PREFIX}frame_0000001.jpg", f"{PREFIX}frame_0000005.jpg"]
        )
        handler.__wrapped__(_ctx(client, frameIntervalSec=2), FakeNodeInput())
        rows = _frames_artifact(client)
        assert [row["timestamp_ms"] for row in rows] == [0, 2000]

    def test_non_frame_objects_are_ignored(self):
        client = FakeS3Client([*_keys(2), f"{PREFIX}manifest.txt", f"{PREFIX}notes.md"])
        result = handler.__wrapped__(_ctx(client), FakeNodeInput())
        assert result.data["frame_count"] == 2

    def test_no_frames_is_a_named_error(self):
        """ "No frames extracted" and "an asset with no faces" must not look the same
        downstream, and the message names the MediaConvert rule that usually caused it."""
        client = FakeS3Client([])
        with pytest.raises(ValueError, match="no frames found"):
            handler.__wrapped__(_ctx(client), FakeNodeInput())

    def test_too_many_frames_is_refused(self):
        client = FakeS3Client(_keys(3))
        client.list_objects_v2 = lambda **_: {  # type: ignore[method-assign]
            "Contents": [
                {"Key": f"{PREFIX}frame_{index:07d}.jpg", "Size": 1}
                for index in range(MAX_FRAMES + 1)
            ],
            "IsTruncated": False,
        }
        with pytest.raises(ValueError, match="planning cap"):
            handler.__wrapped__(_ctx(client), FakeNodeInput())


class TestWindows:
    def test_windows_are_bounded_by_the_grid_size(self):
        client = FakeS3Client(_keys(70))
        result = handler.__wrapped__(_ctx(client), FakeNodeInput())
        windows = result.data["windows"]
        assert all(len(w["frame_indices"]) <= GRID_MAX_CELLS for w in windows)
        assert sum(len(w["frame_indices"]) for w in windows) == 70

    def test_a_two_hour_programme_is_windows_not_frames(self):
        """7,200 Map items would exceed the iteration ceiling; ~240 windows do not."""
        client = FakeS3Client(_keys(7200))
        result = handler.__wrapped__(_ctx(client), FakeNodeInput())
        assert result.data["window_count"] == 240

    def test_every_window_carries_what_face_detect_needs(self):
        client = FakeS3Client(_keys(3))
        result = handler.__wrapped__(_ctx(client), FakeNodeInput())
        window = result.data["windows"][0]
        assert window["asset_id"] == "asset-1"
        assert window["bucket"] == BUCKET
        assert len(window["frame_keys"]) == len(window["frame_indices"]) == 3
        assert window["frames_artifact"]["uri"]
        assert window["window_index"] == 0

    def test_frame_keys_and_indices_stay_aligned(self):
        client = FakeS3Client(_keys(4))
        result = handler.__wrapped__(_ctx(client), FakeNodeInput())
        window = result.data["windows"][0]
        for index, key in zip(
            window["frame_indices"], window["frame_keys"], strict=True
        ):
            assert f"{index:07d}" in key

    def test_a_window_size_over_the_grid_bound_is_refused(self):
        client = FakeS3Client(_keys(5))
        with pytest.raises(ValueError, match="grid bound"):
            handler.__wrapped__(
                _ctx(client, framesPerWindow=GRID_MAX_CELLS + 1), FakeNodeInput()
            )


class TestDenseSkip:
    def test_with_no_shot_data_nothing_is_skipped(self):
        """Skipping on no information trades recall for cost without knowing the rate."""
        client = FakeS3Client(_keys(20))
        result = handler.__wrapped__(_ctx(client), FakeNodeInput())
        assert result.data["skipped_frames"] == 0
        assert sum(len(w["frame_indices"]) for w in result.data["windows"]) == 20

    def test_shot_data_skips_the_tail_of_each_shot(self):
        client = FakeS3Client(_keys(20))
        result = handler.__wrapped__(
            _ctx(client, shotBoundaries="0,10", keepFramesPerShot=2), FakeNodeInput()
        )
        assert result.data["skipped_frames"] > 0
        planned = {
            index for w in result.data["windows"] for index in w["frame_indices"]
        }
        assert len(planned) == 20 - result.data["skipped_frames"]

    def test_skipped_frames_are_packed_out_rather_than_left_as_holes(self):
        """Otherwise the saving is spent on half-empty grids and costs the same calls."""
        client = FakeS3Client(_keys(20))
        result = handler.__wrapped__(
            _ctx(client, shotBoundaries="0", keepFramesPerShot=3, framesPerWindow=2),
            FakeNodeInput(),
        )
        sizes = [len(w["frame_indices"]) for w in result.data["windows"]]
        assert all(size == 2 for size in sizes[:-1])

    def test_the_frames_artifact_still_holds_every_frame(self):
        """Skipping is a probing decision, not a manifest one: a later stage resolving a
        frame index to a key must find every frame, including the unprobed ones."""
        client = FakeS3Client(_keys(20))
        handler.__wrapped__(
            _ctx(client, shotBoundaries="0", keepFramesPerShot=2), FakeNodeInput()
        )
        assert len(_frames_artifact(client)) == 20

    def test_a_non_integer_shot_boundary_is_refused(self):
        client = FakeS3Client(_keys(5))
        with pytest.raises(ValueError, match="non-integer frame index"):
            handler.__wrapped__(_ctx(client, shotBoundaries="0,abc"), FakeNodeInput())


class TestConfiguration:
    def test_asset_id_falls_back_to_the_event(self):
        client = FakeS3Client(_keys(2))
        ctx = _ctx(client)
        ctx.config.pop("assetId")
        result = handler.__wrapped__(
            ctx, FakeNodeInput(data={"detail": {"asset_id": "asset-from-event"}})
        )
        assert result.data["asset_id"] == "asset-from-event"

    def test_a_missing_asset_id_is_refused(self):
        client = FakeS3Client(_keys(2))
        ctx = _ctx(client)
        ctx.config.pop("assetId")
        with pytest.raises(ValueError, match="Missing asset_id"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_a_missing_frames_prefix_is_refused(self):
        """No default: guessing a prefix would list something, find no frames, and
        report an empty asset."""
        client = FakeS3Client(_keys(2))
        ctx = _ctx(client)
        ctx.config.pop("framesPrefix")
        with pytest.raises(ValueError, match="Missing frame prefix"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_the_prefix_may_be_wired_from_the_upstream_step(self):
        client = FakeS3Client(_keys(2))
        ctx = _ctx(client)
        ctx.config.pop("framesPrefix")
        result = handler.__wrapped__(
            ctx, FakeNodeInput(data={"frames_prefix": f"s3://{BUCKET}/{PREFIX}"})
        )
        assert result.data["frame_count"] == 2

    @pytest.mark.parametrize("interval", [0.1, 0, 11])
    def test_an_out_of_range_interval_is_refused(self, interval):
        client = FakeS3Client(_keys(2))
        with pytest.raises(ValueError, match="frameIntervalSec"):
            handler.__wrapped__(
                _ctx(client, frameIntervalSec=interval), FakeNodeInput()
            )

    def test_the_artifact_lands_under_the_run_prefix_not_the_execution_prefix(self):
        """Artifacts carry their own retention clock and erasure enumerates by RUN, so
        they live under tenants/{tenant}/runs/{run}/ rather than under executions/."""
        client = FakeS3Client(_keys(2))
        handler.__wrapped__(_ctx(client), FakeNodeInput())
        assert all(
            key.startswith("tenants/t-1/runs/nr-1/artifacts/frames/")
            for key in client.puts
        )


class TestTheFramePrefixComesFromWhatTheProducerActuallyEmits:
    """``mediaconvert-proxy-finalize`` publishes a ``frame_manifest``, not a prefix.

    Without this resolution path nothing in the platform can be wired to this node: the
    shipped frame producer reports the frames as a list of per-frame URIs and has no
    prefix field, so every template would need a prefix invented for it by hand.
    """

    @staticmethod
    def _manifest_input(keys: list[str], *, bucket: str = BUCKET) -> FakeNodeInput:
        return FakeNodeInput(
            data={
                "frame_manifest": {
                    "version": "1.0",
                    "total_frames": len(keys),
                    "frames": [
                        {"index": index, "s3_uri": f"s3://{bucket}/{key}"}
                        for index, key in enumerate(keys)
                    ],
                }
            }
        )

    def _ctx_without_prefix(
        self, client: FakeS3Client, **config: Any
    ) -> FakeNodeContext:
        merged = {"assetId": "asset-1"}
        merged.update(config)
        return FakeNodeContext(
            config=merged, s3=FakeS3Helpers(client=client), logger=MagicMock()
        )

    def test_the_prefix_is_derived_from_the_manifest_and_the_frames_are_listed(self):
        keys = _keys(4)
        client = FakeS3Client(keys)
        result = handler.__wrapped__(
            self._ctx_without_prefix(client), self._manifest_input(keys)
        )
        assert result.data["frame_count"] == 4
        assert [row["frame_index"] for row in _frames_artifact(client)] == [1, 2, 3, 4]

    def test_an_explicit_prefix_still_wins(self):
        """Config over inference, so an operator can point the node somewhere else."""
        keys = _keys(2)
        client = FakeS3Client(keys)
        result = handler.__wrapped__(
            self._ctx_without_prefix(client, framesPrefix=f"s3://{BUCKET}/{PREFIX}"),
            self._manifest_input(["other/frame_0000001.jpg"]),
        )
        assert result.data["frame_count"] == 2

    def test_a_manifest_spanning_two_prefixes_is_refused(self):
        """Only one prefix is listed, so the frames under the others would be planned out
        of the timeline with no error — a silently shorter video."""
        client = FakeS3Client(_keys(2))
        with pytest.raises(ValueError, match="more than one prefix"):
            handler.__wrapped__(
                self._ctx_without_prefix(client),
                self._manifest_input(
                    [f"{PREFIX}frame_0000001.jpg", "elsewhere/frame_0000002.jpg"]
                ),
            )

    def test_no_prefix_and_no_manifest_names_all_three_ways_in(self):
        client = FakeS3Client([])
        with pytest.raises(ValueError, match="framesPrefix"):
            handler.__wrapped__(self._ctx_without_prefix(client), FakeNodeInput())

    def test_the_message_points_at_the_producer_that_emits_a_manifest(self):
        client = FakeS3Client([])
        with pytest.raises(ValueError) as excinfo:
            handler.__wrapped__(self._ctx_without_prefix(client), FakeNodeInput())
        assert "frameUris" in str(excinfo.value)
        assert "mediaconvert-proxy-finalize" in str(excinfo.value)


class TestAStillIsAOneFrameTimeline:
    """``frameUris`` is the only expression of a frame set S3 cannot enumerate.

    A photograph's key carries no frame number, and the listing path filters on four or
    more digits before the extension — so ``portrait.jpg`` is invisible to it. This is not
    a shortcut around the listing; it is the image case.
    """

    def _ctx(self, client: FakeS3Client, uris: Any, **config: Any) -> FakeNodeContext:
        merged: dict[str, Any] = {"assetId": "asset-1", "frameUris": uris}
        merged.update(config)
        return FakeNodeContext(
            config=merged, s3=FakeS3Helpers(client=client), logger=MagicMock()
        )

    def test_one_named_object_becomes_one_frame_at_time_zero(self):
        client = FakeS3Client([])
        result = handler.__wrapped__(
            self._ctx(client, [f"s3://{BUCKET}/derived/tenants/t-1/portrait.webp"]),
            FakeNodeInput(),
        )

        assert result.data["frame_count"] == 1
        assert result.data["window_count"] == 1
        rows = _frames_artifact(client)
        assert rows[0]["frame_index"] == 0
        assert rows[0]["timestamp_ms"] == 0
        assert rows[0]["key"] == "derived/tenants/t-1/portrait.webp"

    def test_the_window_carries_the_named_bucket(self):
        """face-detect reads every frame in a window from ONE bucket, so the window has to
        carry the bucket the URIs named rather than the node's own data bucket."""
        client = FakeS3Client([])
        result = handler.__wrapped__(
            self._ctx(client, ["s3://some-derived-bucket/tenants/t-1/portrait.webp"]),
            FakeNodeInput(),
        )
        assert result.data["windows"][0]["bucket"] == "some-derived-bucket"

    def test_the_listing_path_is_not_used_at_all(self):
        """The point of the branch: a key with no frame number would list to nothing."""
        client = FakeS3Client(["derived/tenants/t-1/portrait.webp"])
        handler.__wrapped__(
            self._ctx(client, [f"s3://{BUCKET}/derived/tenants/t-1/portrait.webp"]),
            FakeNodeInput(),
        )
        # A listing would have filtered the key out and raised "no frames found".

    def test_several_named_objects_are_timestamped_by_position(self):
        client = FakeS3Client([])
        result = handler.__wrapped__(
            self._ctx(
                client,
                [
                    f"s3://{BUCKET}/a.jpg",
                    f"s3://{BUCKET}/b.jpg",
                    f"s3://{BUCKET}/c.jpg",
                ],
                frameIntervalSec=2,
            ),
            FakeNodeInput(),
        )
        assert result.data["frame_count"] == 3
        assert [row["timestamp_ms"] for row in _frames_artifact(client)] == [
            0,
            2000,
            4000,
        ]

    def test_two_buckets_are_refused(self):
        client = FakeS3Client([])
        with pytest.raises(ValueError, match="spans two buckets"):
            handler.__wrapped__(
                self._ctx(client, ["s3://bucket-a/one.jpg", "s3://bucket-b/two.jpg"]),
                FakeNodeInput(),
            )

    def test_a_repeated_key_is_refused(self):
        """The same picture at two timestamps would be tracked as a person who
        reappeared, which is the signal recurrence is derived from."""
        client = FakeS3Client([])
        with pytest.raises(ValueError, match="repeats a key"):
            handler.__wrapped__(
                self._ctx(client, [f"s3://{BUCKET}/one.jpg", f"s3://{BUCKET}/one.jpg"]),
                FakeNodeInput(),
            )

    def test_an_incomplete_uri_is_refused(self):
        client = FakeS3Client([])
        with pytest.raises(ValueError, match="complete s3://bucket/key"):
            handler.__wrapped__(
                self._ctx(client, ["s3://bucket-with-no-key"]), FakeNodeInput()
            )

    def test_an_empty_list_is_refused_rather_than_falling_back_to_listing(self):
        """An empty list is a caller that meant to name frames and named none. Falling
        through to the prefix path would report whatever happened to be there."""
        client = FakeS3Client([])
        with pytest.raises(ValueError, match="framesPrefix"):
            handler.__wrapped__(self._ctx(client, []), FakeNodeInput())

    def test_a_comma_separated_string_is_accepted(self):
        """The canvas renders this field as text in some contexts."""
        client = FakeS3Client([])
        result = handler.__wrapped__(
            self._ctx(client, f"s3://{BUCKET}/a.jpg, s3://{BUCKET}/b.jpg"),
            FakeNodeInput(),
        )
        assert result.data["frame_count"] == 2

    def test_a_non_list_is_refused(self):
        client = FakeS3Client([])
        with pytest.raises(ValueError, match="must be a list"):
            handler.__wrapped__(
                self._ctx(client, {"uri": "s3://b/a.jpg"}), FakeNodeInput()
            )
