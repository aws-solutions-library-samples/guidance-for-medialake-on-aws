"""Tests for ``face-detect``.

The grid is the pipeline's whole cost story and also its main failure mode, so the tests
concentrate there:

* **The truncation guard.** ``DetectFaces`` returns at most the 100 largest faces per
  image and does **not** report when it truncated — the count is the only signal. A grid
  returning at or above the watermark is re-processed at half density, recursively, so a
  crowd scene costs more calls instead of silently losing faces. Without this the failure
  is invisible: an asset with 40 people in frame reports the 100 biggest and nobody
  knows.
* **Boxes are un-mapped and attributed by centre**, so a detection ends up on the frame
  it actually came from. A face straddling a cell boundary otherwise gets credited to the
  neighbouring frame, and the crop cut from it is of a different second of video.
* **The imaging layer's absence raises**, because a node that quietly skipped detection
  reports an asset with no faces in it.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import GRID_TRUNCATION_WATERMARK, handler

BUCKET = "mlake-dev-pipeline-data"


class FakeImage:
    """Stands in for a pyvips image: only width/height/bands are ever read."""

    def __init__(self, width: int = 1920, height: int = 1080, tag: str = "") -> None:
        self.width = width
        self.height = height
        self.bands = 3
        self.tag = tag

    def resize(self, scale: float, **_kw: Any) -> FakeImage:
        return FakeImage(int(self.width * scale), int(self.height * scale), self.tag)

    def insert(self, other: FakeImage, x: int, y: int) -> FakeImage:
        return self

    def crop(self, *_args: Any) -> FakeImage:
        return self


class FakeImaging:
    """A stub for the imaging module the layer provides."""

    CROP_JPEG_QUALITY = 95

    def __init__(self) -> None:
        self.encoded = 0

    def decode(self, body: bytes) -> FakeImage:
        return FakeImage(tag=body.decode("utf-8", errors="ignore"))

    def encode_jpeg(self, image: FakeImage, *, quality: int = 90) -> bytes:
        self.encoded += 1
        return b"jpeg-bytes"

    def compose_grid(
        self, images: list[FakeImage], plan: Any, w: int, h: int
    ) -> FakeImage:
        return FakeImage(w, h)

    def dhash(self, image: FakeImage, *, side: int = 8) -> str:
        return "0" * (side * side // 4)

    def crop(self, image: FakeImage, box: dict, *, padding: float = 0.25) -> FakeImage:
        return image


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.puts: list[str] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        return {"Body": _Bytes(self.objects.get(Key, Key.encode("utf-8")))}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        self.puts.append(Key)
        return {}


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


class FakeRekognition:
    """Returns a canned face list per call, so a test can script truncation."""

    def __init__(self, responses: list[list[dict]]) -> None:
        self.responses = list(responses)
        self.calls = 0

    def detect_faces(self, **_kwargs: Any) -> dict:
        self.calls += 1
        faces = self.responses.pop(0) if self.responses else []
        return {"FaceDetails": faces}


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "face-detect"
    instance_id: str = "n_face_detect"
    version: str = "1.0.0"
    node_run_id: str = "nr-1"
    config: dict = field(default_factory=dict)
    s3: Any = None
    http: Any = None
    logger: Any = None
    rekognition: Any = None
    data_bucket: str = BUCKET


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)


def _face(left: float = 0.1, top: float = 0.1, size: float = 0.05) -> dict:
    return {
        "BoundingBox": {"Left": left, "Top": top, "Width": size, "Height": size},
        "Confidence": 99.0,
        "Pose": {"Yaw": 0.0, "Pitch": 0.0, "Roll": 0.0},
        "Quality": {"Sharpness": 50.0, "Brightness": 50.0},
    }


def _window(frame_count: int = 4) -> dict:
    return {
        "window_index": 0,
        "asset_id": "asset-1",
        "bucket": BUCKET,
        "frame_indices": list(range(1, frame_count + 1)),
        "frame_keys": [
            f"frames/frame_{index:07d}.jpg" for index in range(1, frame_count + 1)
        ],
        "frame_interval_sec": 1.0,
    }


def _run(
    responses: list[list[dict]],
    *,
    window: dict | None = None,
    imaging=None,
    monkeypatch=None,
):
    client = FakeS3Client()
    rekognition = FakeRekognition(responses)
    ctx = FakeNodeContext(
        config={},
        s3=FakeS3Helpers(client=client),
        logger=MagicMock(),
        rekognition=rekognition,
    )
    stub = imaging or FakeImaging()
    monkeypatch.setattr("handler._load_imaging", lambda: stub)
    result = handler.__wrapped__(
        ctx, FakeNodeInput(data={"window": window or _window()})
    )
    return result, client, rekognition


def _artifact_rows(client: FakeS3Client) -> list[dict[str, Any]]:
    manifest_key = next(key for key in client.puts if key.endswith("manifest.json"))
    manifest = json.loads(client.objects[manifest_key])
    prefix = manifest_key[: -len("manifest.json")]
    rows: list[dict[str, Any]] = []
    for part in manifest["parts"]:
        decoded = gzip.decompress(client.objects[prefix + part["name"]]).decode("utf-8")
        rows.extend(json.loads(line) for line in decoded.splitlines() if line.strip())
    return rows


class TestGridDetection:
    def test_one_grid_call_covers_the_whole_window(self, monkeypatch):
        """This is the cost story: 30 frames per call instead of 30 calls."""
        result, _client, rekognition = _run([[_face()]], monkeypatch=monkeypatch)
        assert rekognition.calls == 1
        assert result.data["detect_calls"] == 1
        assert result.data["frame_count"] == 4

    def test_detections_and_frame_hashes_share_the_artifact(self, monkeypatch):
        """The hash is computed while the frame is already decoded; recomputing it in
        face-track would mean re-reading every frame."""
        _result, client, _rek = _run([[_face()]], monkeypatch=monkeypatch)
        rows = _artifact_rows(client)
        assert sum(1 for row in rows if "frame_hash" in row) == 4
        assert sum(1 for row in rows if "box" in row) == 1

    def test_a_detection_carries_pose_and_quality_but_no_threshold_is_applied(
        self, monkeypatch
    ):
        """Quality rides along and is never gated here: absolute quality gates are the
        measured fairness liability, so ranking happens later and relatively."""
        _result, client, _rek = _run([[_face()]], monkeypatch=monkeypatch)
        detection = next(row for row in _artifact_rows(client) if "box" in row)
        assert detection["yaw"] == 0.0
        assert detection["sharpness"] == 50.0
        assert detection["brightness"] == 50.0

    def test_a_detection_is_attributed_to_the_frame_its_centre_falls_in(
        self, monkeypatch
    ):
        """Un-mapping is what stops a crop being cut from the wrong second of video."""
        # A face in the top-left quadrant of a 2x2 grid belongs to the first frame.
        result, client, _rek = _run(
            [[_face(left=0.05, top=0.05)]], monkeypatch=monkeypatch
        )
        detection = next(row for row in _artifact_rows(client) if "box" in row)
        assert detection["frame_index"] == 1
        assert result.data["detection_count"] == 1

    def test_a_detection_outside_every_cell_is_dropped_with_a_warning(
        self, monkeypatch
    ):
        """It cannot be attributed to a frame, and guessing would put a crop on the
        wrong second of video."""
        result, _client, _rek = _run(
            [
                [
                    {
                        "BoundingBox": {
                            "Left": 5.0,
                            "Top": 5.0,
                            "Width": 0.01,
                            "Height": 0.01,
                        }
                    }
                ]
            ],
            monkeypatch=monkeypatch,
        )
        assert result.data["detection_count"] == 0


class TestTruncationGuard:
    def test_a_grid_at_the_watermark_is_re_processed_at_half_density(self, monkeypatch):
        """Rekognition does not say when it truncated at 100 faces — the count is the
        only signal — so the window is split and re-detected."""
        crowded = [
            _face(left=0.01 * index) for index in range(GRID_TRUNCATION_WATERMARK)
        ]
        result, _client, rekognition = _run(
            [crowded, [_face()], [_face()]], monkeypatch=monkeypatch
        )
        assert result.data["truncation_retries"] == 1
        # One crowded grid, then the two halves.
        assert rekognition.calls == 3

    def test_the_retry_count_is_surfaced_not_just_logged(self, monkeypatch):
        """The cost metric uses it to find content whose crowding drives cost, and a Map
        result is the only place a per-window number aggregates without reading every
        artifact."""
        crowded = [
            _face(left=0.01 * index) for index in range(GRID_TRUNCATION_WATERMARK)
        ]
        result, _client, _rek = _run(
            [crowded, [_face()], [_face()]], monkeypatch=monkeypatch
        )
        assert "truncation_retries" in result.data

    def test_recursion_terminates_at_a_single_frame(self, monkeypatch):
        """A single frame cannot be halved, so a permanently crowded window degrades to
        per-frame calls rather than recursing forever."""
        crowded = [
            _face(left=0.01 * index) for index in range(GRID_TRUNCATION_WATERMARK)
        ]
        result, _client, rekognition = _run(
            [crowded] * 20, window=_window(4), monkeypatch=monkeypatch
        )
        # 1 grid + 2 halves + 4 singles, and the singles are not split again.
        assert rekognition.calls == 7
        assert result.data["truncation_retries"] == 3

    def test_a_grid_below_the_watermark_is_not_re_processed(self, monkeypatch):
        faces = [
            _face(left=0.01 * index) for index in range(GRID_TRUNCATION_WATERMARK - 1)
        ]
        result, _client, rekognition = _run([faces], monkeypatch=monkeypatch)
        assert result.data["truncation_retries"] == 0
        assert rekognition.calls == 1


class TestWindowValidation:
    def test_a_window_missing_fields_is_refused_by_name(self, monkeypatch):
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
            rekognition=FakeRekognition([]),
        )
        monkeypatch.setattr("handler._load_imaging", lambda: FakeImaging())
        with pytest.raises(ValueError, match="missing"):
            handler.__wrapped__(ctx, FakeNodeInput(data={"window": {"asset_id": "a"}}))

    def test_mismatched_keys_and_indices_are_refused(self, monkeypatch):
        window = _window(3)
        window["frame_indices"] = [1, 2]
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
            rekognition=FakeRekognition([]),
        )
        monkeypatch.setattr("handler._load_imaging", lambda: FakeImaging())
        with pytest.raises(
            ValueError, match="attribute detections to the wrong frames"
        ):
            handler.__wrapped__(ctx, FakeNodeInput(data={"window": window}))

    def test_a_missing_imaging_layer_raises(self):
        """A node that silently skipped detection would report an asset with no faces
        in it, which is indistinguishable from a correct result on a landscape shot."""
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
            rekognition=FakeRekognition([]),
        )
        with pytest.raises(RuntimeError, match="imaging-python"):
            handler.__wrapped__(ctx, FakeNodeInput(data={"window": _window()}))


class TestArtifactIsolation:
    def test_concurrent_windows_write_under_distinct_prefixes(self, monkeypatch):
        """Two Map iterations writing the same stage under the same run would otherwise
        overwrite each other's manifest, and the Map result would reference one window's
        parts N times."""
        first, client_a, _ = _run(
            [[_face()]], window=_window(2), monkeypatch=monkeypatch
        )
        window_b = _window(2)
        window_b["window_index"] = 1
        second, client_b, _ = _run(
            [[_face()]], window=window_b, monkeypatch=monkeypatch
        )
        assert first.data["detections"]["uri"] != second.data["detections"]["uri"]
        assert "/w00000/" in first.data["detections"]["uri"]
        assert "/w00001/" in second.data["detections"]["uri"]

    def test_the_artifact_lands_under_the_run_prefix(self, monkeypatch):
        _result, client, _rek = _run([[_face()]], monkeypatch=monkeypatch)
        assert all(
            key.startswith("tenants/t-1/runs/nr-1/artifacts/detect/")
            for key in client.puts
        )


class TestTheWindowComesOutOfTheMapChunk:
    """A ``map-items`` chunk document nests the window inside ``items``.

    This is the wire the shipped templates use, and reading the document as if it were the
    window itself found no ``asset_id`` — so every fan-out invocation failed. The tests
    below are what that costs if it regresses.
    """

    def _run_with_data(self, data: dict, monkeypatch) -> Any:
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
            rekognition=FakeRekognition([[]]),
        )
        monkeypatch.setattr("handler._load_imaging", lambda: FakeImaging())
        return handler.__wrapped__(ctx, FakeNodeInput(data=data))

    def test_a_chunk_document_resolves_to_its_single_window(self, monkeypatch):
        result = self._run_with_data(
            {
                "map_run_id": "mr-1",
                "chunk_index": 3,
                "chunk_id": "ck-3",
                "chunk_key": "chunk-3[3-3]",
                "item_range": [3, 3],
                "items": [_window(2)],
            },
            monkeypatch,
        )
        assert result.data["asset_id"] == "asset-1"
        assert result.data["frame_count"] == 2

    def test_an_explicit_window_key_still_wins(self, monkeypatch):
        result = self._run_with_data({"window": _window(3)}, monkeypatch)
        assert result.data["frame_count"] == 3

    def test_a_direct_single_window_payload_still_works(self, monkeypatch):
        result = self._run_with_data(_window(1), monkeypatch)
        assert result.data["frame_count"] == 1

    def test_a_chunk_of_two_windows_is_refused_not_partly_processed(self, monkeypatch):
        """This node detects one window per invocation — grid packing, truncation retry and
        the per-window artifact key are all built around it. Processing the first and
        dropping the second would read downstream as an asset with fewer faces in it, and
        the message has to name the setting that caused it."""
        with pytest.raises(ValueError) as excinfo:
            self._run_with_data({"items": [_window(1), _window(2)]}, monkeypatch)
        assert "chunk_size: 1" in str(excinfo.value)

    def test_an_empty_chunk_is_refused(self, monkeypatch):
        with pytest.raises(ValueError, match="carries 0 windows"):
            self._run_with_data({"items": []}, monkeypatch)

    def test_a_chunk_whose_item_is_not_an_object_falls_through_to_the_missing_field_error(
        self, monkeypatch
    ):
        with pytest.raises(ValueError, match="is missing"):
            self._run_with_data({"items": ["not-a-window"]}, monkeypatch)
